"""The labels the platform writes over a response's folded work.

A process summary is never part of the conversation the runtime sees, so it
lives beside the output log in ``process_summaries``, keyed by the response it
describes. The row is also the generation claim: :meth:`ProcessSummaryRepository.claim`
inserts it, and a row that already exists means another writer holds or
finished the label.

A writer that dies leaves its row ``generating``; the row carries
``expires_at``, and :meth:`ProcessSummaryRepository.read` reports a claim past
it as ``failed``, which a retry may reopen. A reader therefore sees a failure it
can retry instead of work that nothing is doing.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, case, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.common.logger.logger_factory import get_logger
from astrabox.persistence.sql import autocommit, execute, fetch_all, transaction
from astrabox.persistence.sql.models.sessions import ProcessSummary
from astrabox.persistence.sql.statements import TimestampAfter, insert_if_absent_primary_key

logger = get_logger(__name__)

_SUMMARIES = ProcessSummary.__table__
_FALLBACK = object()

#: How long a generation claim lasts. A label is one short completion; a claim
#: still open after this lost its writer.
CLAIM_LEASE_S = 60

_EXPIRED_ERROR = "process summary generation expired"


def _lease_end() -> Any:
    return TimestampAfter(func.now(), CLAIM_LEASE_S)


def _expired() -> Any:
    return and_(_SUMMARIES.c.status == "generating", _SUMMARIES.c.expires_at < func.now())


class ProcessSummaryRepository:
    async def claim(
        self,
        session_id: str,
        response_id: str,
        *,
        through_seq: int,
        response_completed: bool,
        retry_failed: bool = False,
    ) -> str | None:
        """Take the generation claim for one response's label, in one transaction.

        Returns the claim token, which :meth:`finish` must present, or ``None``
        when the row exists and is not reopened. ``retry_failed`` reopens a
        label that failed, or whose writer's claim expired; a completed label
        is never reopened.
        """
        token = uuid.uuid4().hex
        values = {
            "status": "generating",
            "claim_token": token,
            "through_seq": int(through_seq),
            "response_completed": bool(response_completed),
            "summary": None,
            "error": None,
            "expires_at": _lease_end(),
        }
        identity = and_(
            _SUMMARIES.c.session_id == session_id, _SUMMARIES.c.response_id == response_id,
        )

        async def _pg_claim(conn: AsyncConnection) -> str | None | object:
            if not conn.dialect.insert_returning:
                return _FALLBACK
            base = pg_insert(_SUMMARIES).values(
                session_id=session_id, response_id=response_id, **values
            )
            if retry_failed:
                stmt = base.on_conflict_do_update(
                    index_elements=["session_id", "response_id"],
                    set_={**values, "updated_at": func.now()},
                    where=or_(_SUMMARIES.c.status == "failed", _expired()),
                )
            else:
                stmt = base.on_conflict_do_nothing(index_elements=["session_id", "response_id"])
            row = (await conn.execute(stmt.returning(_SUMMARIES.c.claim_token))).first()
            return str(row[0]) if row is not None else None

        fast = await autocommit(_pg_claim)
        if fast is not _FALLBACK:
            return str(fast) if fast is not None else None

        async def claim(conn: AsyncConnection) -> str | None:
            # PK ensure preserves an existing token and avoids upgrading a
            # duplicate ordinary INSERT's shared lock on MySQL.
            await conn.execute(insert_if_absent_primary_key(
                conn, _SUMMARIES,
                {"session_id": session_id, "response_id": response_id, **values},
            ))
            current = (await conn.execute(
                select(_SUMMARIES.c.claim_token).where(identity).with_for_update()
            )).scalar_one()
            if current == token:
                return token
            if not retry_failed:
                return None
            changed = await conn.execute(
                update(_SUMMARIES)
                .where(identity, or_(_SUMMARIES.c.status == "failed", _expired()))
                .values(**values, updated_at=func.now())
            )
            return token if changed.rowcount == 1 else None

        return await transaction(claim)

    async def finish(
        self,
        session_id: str,
        response_id: str,
        *,
        claim_token: str,
        status: str,
        summary: str | None,
        error: str | None,
    ) -> bool:
        """Record the outcome of the claim ``claim_token`` names; ``False`` when the row holds another claim.

        A writer whose claim expired and was reopened by a retry finds another
        token on the row and writes nothing: the retry's outcome stands.
        """
        written = await execute(
            update(_SUMMARIES)
            .where(
                _SUMMARIES.c.session_id == session_id,
                _SUMMARIES.c.response_id == response_id,
                _SUMMARIES.c.status == "generating",
                _SUMMARIES.c.claim_token == claim_token,
            )
            .values(status=status, summary=summary, error=error, expires_at=None, updated_at=func.now())
        )
        if written != 1:
            logger.warning(
                "process summary outcome discarded: claim no longer current session=%s response=%s",
                session_id,
                response_id,
            )
        return written == 1

    async def read(self, session_id: str, response_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """The stored label of each response that has one.

        A claim past its expiry reads as ``failed``.
        """
        if not response_ids:
            return {}
        expired = _expired()
        rows = await fetch_all(
            select(
                _SUMMARIES.c.response_id,
                case((expired, literal("failed")), else_=_SUMMARIES.c.status).label("status"),
                _SUMMARIES.c.summary,
                case((expired, literal(_EXPIRED_ERROR)), else_=_SUMMARIES.c.error).label("error"),
                _SUMMARIES.c.through_seq,
                _SUMMARIES.c.response_completed,
            ).where(
                _SUMMARIES.c.session_id == session_id,
                _SUMMARIES.c.response_id.in_(list(response_ids)),
            )
        )
        return {str(row.pop("response_id")): row for row in rows}
