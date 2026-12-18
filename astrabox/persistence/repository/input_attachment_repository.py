"""Files a message carries: staged by the endpoint that took them, then owned by an input.

See :class:`~astrabox.persistence.sql.models.sessions.InputAttachment`. Binding
happens inside :meth:`SessionRuntimeRepository.accept_input`, so a staged file
becomes an input's in the same transaction that accepts the input.

A file's bytes are written and read one :data:`CHUNK_BYTES` piece per
statement, so no statement carries more than a piece whatever the file's size
and whichever database holds it. They stay only while the file is on its way:
:func:`release_transit_bytes` drops them once the runtime holds the input.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.persistence.sql import execute, fetch_all, fetch_one, fetch_value, to_iso, transaction
from astrabox.persistence.sql.models.sessions import InputAttachment, InputAttachmentChunk, SessionInput

_ATTACHMENTS = InputAttachment.__table__
_CHUNKS = InputAttachmentChunk.__table__
_INPUTS = SessionInput.__table__
#: The states in which an input may still be delivered, and needs its files' bytes.
_OPEN_INPUT_STATES = ("pending", "delivered")

#: Bytes in one stored piece of a file: far below the smallest single-statement
#: limit a supported database ships with (MySQL's ``max_allowed_packet``).
CHUNK_BYTES = 1024 * 1024
#: Expired staged files removed by one staging call; the rest wait for the next.
_PURGE_BATCH = 100
#: Chunks one release transaction deletes: 16 MiB.
_RELEASE_CHUNKS = 16


def _view(row: Any) -> dict[str, Any]:
    return {key: (to_iso(value) if isinstance(value, datetime) else value) for key, value in dict(row).items()}


async def release_transit_bytes(session_id: str, input_ids: Sequence[str]) -> None:
    """Drop the bytes of these inputs' files, now that the workspace has them.

    Runs after the batch that recorded the runtime holding the inputs, a few
    chunks per transaction so a large file holds no lock for long. An input
    still open keeps its files, since a redelivery writes them again, and a
    file sent inside the message keeps its bytes for history. Bytes this does
    not reach stay until their Session is deleted.
    """
    if not input_ids:
        return
    files = await fetch_all(
        select(_ATTACHMENTS.c.attachment_id, _ATTACHMENTS.c.size)
        .select_from(_ATTACHMENTS.join(_INPUTS, and_(
            _INPUTS.c.session_id == _ATTACHMENTS.c.session_id, _INPUTS.c.input_id == _ATTACHMENTS.c.input_id,
        )))
        .where(
            _ATTACHMENTS.c.session_id == session_id,
            _ATTACHMENTS.c.input_id.in_(list(input_ids)),
            _ATTACHMENTS.c.sent_inline.is_(False),
            _INPUTS.c.state.not_in(_OPEN_INPUT_STATES),
        )
    )
    for file in files:
        chunks = max(1, -(-int(file["size"]) // CHUNK_BYTES))
        for first in range(0, chunks, _RELEASE_CHUNKS):
            await execute(delete(_CHUNKS).where(
                _CHUNKS.c.attachment_id == file["attachment_id"],
                _CHUNKS.c.seq >= first,
                _CHUNKS.c.seq < first + _RELEASE_CHUNKS,
            ))


class InputAttachmentRepository:
    async def stage(
        self, *, owner_user_id: str, scope: str, name: str, media_type: str, data: bytes, ttl: timedelta,
    ) -> dict[str, Any]:
        """Keep one file for ``owner_user_id`` until ``ttl`` passes or an input takes it."""
        entry = {"owner_user_id": owner_user_id, "scope": scope, "name": name,
                 "media_type": media_type, "data": data, "ttl": ttl}
        return (await self.stage_many([entry]))[0]

    async def stage_many(self, entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep each file for its owner until its ``ttl`` passes or an input takes it.

        Returns the files' descriptions once every byte of every file is
        stored. Nobody can name a file before then, so the rows written first
        are never taken half-written; a failure removes them, and expiry
        removes what a crash left. Staged files nothing took are removed here,
        a batch at a time, so no process has to sweep for them.
        """
        if not entries:
            return []
        now = datetime.now(timezone.utc)
        rows = [
            {
                "attachment_id": uuid.uuid4().hex,
                "owner_user_id": item["owner_user_id"],
                "scope": item["scope"],
                "name": item["name"],
                "media_type": item["media_type"],
                "size": len(item["data"]),
                "expires_at": now + item["ttl"],
            }
            for item in entries
        ]

        async def describe(conn: AsyncConnection) -> None:
            expired = select(_ATTACHMENTS.c.attachment_id).where(
                _ATTACHMENTS.c.session_id.is_(None), _ATTACHMENTS.c.expires_at < now,
            ).limit(_PURGE_BATCH)
            ids = [value for (value,) in (await conn.execute(expired)).all()]
            if ids:
                await conn.execute(delete(_ATTACHMENTS).where(
                    _ATTACHMENTS.c.attachment_id.in_(ids), _ATTACHMENTS.c.session_id.is_(None),
                ))
            await conn.execute(insert(_ATTACHMENTS), rows)

        await transaction(describe)
        try:
            for row, item in zip(rows, entries, strict=True):
                data = item["data"]
                for seq, offset in enumerate(range(0, len(data), CHUNK_BYTES)):
                    await execute(insert(_CHUNKS).values(
                        attachment_id=row["attachment_id"], seq=seq, data=data[offset:offset + CHUNK_BYTES],
                    ))
        except BaseException:
            await execute(delete(_ATTACHMENTS).where(
                _ATTACHMENTS.c.attachment_id.in_([row["attachment_id"] for row in rows]),
                _ATTACHMENTS.c.session_id.is_(None),
            ))
            raise
        return [row | {"expires_at": to_iso(row["expires_at"])} for row in rows]

    async def discard_staged(self, attachment_ids: Sequence[str], *, owner_user_id: str, scope: str) -> None:
        """Drop only this attempt's unused files, even if acceptance committed before a failure."""
        if attachment_ids:
            await execute(delete(_ATTACHMENTS).where(
                _ATTACHMENTS.c.attachment_id.in_(attachment_ids),
                _ATTACHMENTS.c.owner_user_id == owner_user_id,
                _ATTACHMENTS.c.scope == scope,
                _ATTACHMENTS.c.session_id.is_(None),
                _ATTACHMENTS.c.input_id.is_(None),
            ))

    async def staged(
        self, attachment_ids: Sequence[str], *, owner_user_id: str, scope: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """The caller's own unexpired staged files among ``attachment_ids``.

        ``scope``, when given, narrows them to the files one endpoint staged.
        """
        if not attachment_ids:
            return {}
        conditions = [
            _ATTACHMENTS.c.attachment_id.in_(list(attachment_ids)), _ATTACHMENTS.c.owner_user_id == owner_user_id,
            _ATTACHMENTS.c.session_id.is_(None), _ATTACHMENTS.c.expires_at > datetime.now(timezone.utc),
        ]
        if scope is not None:
            conditions.append(_ATTACHMENTS.c.scope == scope)
        rows = await fetch_all(select(_ATTACHMENTS).where(*conditions))
        return {str(row["attachment_id"]): _view(row) for row in rows}

    async def staged_file(self, attachment_id: str, *, owner_user_id: str, scope: str) -> dict[str, Any] | None:
        return (await self.staged([attachment_id], owner_user_id=owner_user_id, scope=scope)).get(attachment_id)

    async def for_input(self, session_id: str, input_id: str) -> list[dict[str, Any]]:
        """An input's files in the order it sent them."""
        rows = await fetch_all(select(_ATTACHMENTS).where(
            _ATTACHMENTS.c.session_id == session_id, _ATTACHMENTS.c.input_id == input_id,
        ).order_by(_ATTACHMENTS.c.ordinal))
        return [_view(row) for row in rows]

    async def described_for_inputs(self, session_id: str, input_ids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
        """Each input's files, as history names them."""
        if not input_ids:
            return {}
        rows = await fetch_all(select(_ATTACHMENTS).where(
            _ATTACHMENTS.c.session_id == session_id, _ATTACHMENTS.c.input_id.in_(list(input_ids)),
        ).order_by(_ATTACHMENTS.c.input_id, _ATTACHMENTS.c.ordinal))
        found: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            found.setdefault(str(row["input_id"]), []).append(_view(row))
        return found

    async def bound_file(self, session_id: str, attachment_id: str) -> dict[str, Any] | None:
        row = await fetch_one(select(_ATTACHMENTS).where(
            _ATTACHMENTS.c.session_id == session_id, _ATTACHMENTS.c.attachment_id == attachment_id,
        ))
        return None if row is None else _view(row)

    async def stored(self, row: Mapping[str, Any]) -> bool:
        """Whether the bytes of the file ``row`` describes are still in the store."""
        if not row["size"]:
            return True
        return await fetch_value(select(_CHUNKS.c.seq).where(
            _CHUNKS.c.attachment_id == row["attachment_id"], _CHUNKS.c.seq == 0,
        )) is not None

    async def read(self, attachment_id: str) -> AsyncIterator[bytes]:
        """The file's bytes, one stored piece at a time; raises if they are gone or incomplete."""
        size = await fetch_value(select(_ATTACHMENTS.c.size).where(_ATTACHMENTS.c.attachment_id == attachment_id))
        if size is None:
            raise LookupError(f"attachment {attachment_id} is not stored")
        seq = read = 0
        while read < size:
            piece = await fetch_value(select(_CHUNKS.c.data).where(
                _CHUNKS.c.attachment_id == attachment_id, _CHUNKS.c.seq == seq,
            ))
            if piece is None:
                raise LookupError(f"attachment {attachment_id} has {read} of its {size} bytes stored")
            read += len(piece)
            seq += 1
            yield bytes(piece)
        if read != size:
            raise LookupError(f"attachment {attachment_id} has {read} bytes stored, not {size}")

    async def read_all(self, attachment_id: str) -> bytes:
        return b"".join([piece async for piece in self.read(attachment_id)])

    async def mark_sent_inline(self, attachment_ids: Sequence[str]) -> None:
        """Record that these files also went to the engine inside their message, so they keep their bytes."""
        if attachment_ids:
            await execute(update(_ATTACHMENTS).where(
                _ATTACHMENTS.c.attachment_id.in_(list(attachment_ids)),
            ).values(sent_inline=True))
