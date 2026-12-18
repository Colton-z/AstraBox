"""Persistence for what happens inside a session: inputs, runtime facts and output.

Four writers, each with its own statements:

* The send path accepts an input and enqueues its notice in one transaction
  (:meth:`SessionRuntimeRepository.accept_input`) and records what became of
  handing it to the runtime.
* The session's reader holds a lease (:meth:`SessionRuntimeRepository.claim_reader`)
  and records everything the runtime reported in one transaction per batch
  (:meth:`SessionRuntimeRepository.record`). The transaction first checks the
  lease generation, so a reader that lost its lease writes nothing.
* An operator imports another system's history before the conversation starts
  (:meth:`SessionRuntimeRepository.import_history`); it writes inputs and
  responses no runtime handles, and never the output log.
* History fills missing display positions from immutable output facts; the
  follow stream and session view only read. Source messages are never rewritten.

Rows are returned as dicts keyed by column name with times as ISO-8601 strings.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    and_,
    bindparam,
    case,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    tuple_,
    union,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.config.settings import get_settings, validate_environment_name
from astrabox.core.model import SessionState
from astrabox.core.service.orchestrator.engine.interaction_contract import public_interaction_view
from astrabox.core.service.orchestrator.engine.runtime import RUNTIME_PROTOCOL_INCOMPATIBLE
from astrabox.persistence.sql import (
    autocommit,
    execute,
    fetch_all,
    fetch_one,
    fetch_value,
    from_iso,
    to_iso,
    transaction,
)
from astrabox.persistence.provider import get_persistence
from astrabox.persistence.repository.input_attachment_repository import release_transit_bytes
from astrabox.persistence.sql.statements import (
    TimestampAfter, insert_if_absent, insert_if_absent_primary_key,
)
from astrabox.seams.persistence_coordination import SessionNotice
from astrabox.persistence.sql.models.agents import Agent
from astrabox.persistence.sql.models.channels import ChannelInbound
from astrabox.persistence.sql.models.sessions import (
    InputAttachment,
    Session,
    SessionControl,
    SessionInput,
    SessionInteraction,
    SessionOutput,
    SessionReader,
    SessionResponse,
    SessionResponseInput,
)

logger = get_logger(__name__)


class ChannelInputRecalled(Exception):
    """The channel withdrew an input before the Session accepted it."""


class ChannelContextRecalled(Exception):
    """A quoted message was withdrawn while the input was being assembled."""


_SESSIONS = Session.__table__
_AGENTS = Agent.__table__
_INPUTS = SessionInput.__table__
_RESPONSES = SessionResponse.__table__
_RESPONSE_INPUTS = SessionResponseInput.__table__
_INTERACTIONS = SessionInteraction.__table__
_ATTACHMENTS = InputAttachment.__table__
#: An Assistant workspace's own Sessions, which prepare its box and take no
#: messages. They have nothing for a reader: one would only attach to the
#: workspace's box behind the workspace's lifecycle, as when a pause is
#: releasing it.
_WORKSPACE_OWN = and_(
    _SESSIONS.c.hidden.is_(True),
    _SESSIONS.c.owner_type.is_not_distinct_from("assistant_workspace"),
)
_OUTPUT = SessionOutput.__table__
_READERS = SessionReader.__table__
_CONTROLS = SessionControl.__table__

_OPEN_INPUT_STATES = ("pending", "delivered")
#: Inputs a runtime may still answer: the open ones, and those it durably
#: holds that no response has taken yet.
_UNANSWERED_INPUT_STATES = (*_OPEN_INPUT_STATES, "admitted")

#: How a message imported from another system's history is marked: the
#: ``source`` and ``state`` of an imported user message and the ``origin`` of
#: an imported reply (see :meth:`SessionRuntimeRepository.import_history`).
IMPORTED_SOURCE = "import"
IMPORTED_STATE = "imported"
IMPORTED_ORIGIN = "import"


_TIME_JSON_KEYS = frozenset({
    "started_at",
    "ended_at",
    "opened_at",
    "answered_at",
    "closed_at",
    "created_at",
    "delivered_at",
    "admitted_at",
})


def response_status_time() -> ColumnElement[datetime]:
    """Time of the most recent lifecycle transition, including a wait or resume."""
    transition = (
        select(func.max(func.coalesce(_INTERACTIONS.c.closed_at, _INTERACTIONS.c.opened_at)))
        .where(
            _INTERACTIONS.c.session_id == _RESPONSES.c.session_id,
            _INTERACTIONS.c.response_id == _RESPONSES.c.response_id,
        )
        .correlate(_RESPONSES)
        .scalar_subquery()
    )
    return func.coalesce(_RESPONSES.c.ended_at, transition, _RESPONSES.c.started_at)


def _row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: (to_iso(value) if isinstance(value, datetime) else value) for key, value in row.items()}


def _normalize_pg_row(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    normalized: dict[str, Any] = {}
    for key, value in row.items():
        if key in _TIME_JSON_KEYS and isinstance(value, str):
            normalized[key] = to_iso(from_iso(value))
        else:
            normalized[key] = value
    return normalized


def _normalize_pg_rows(rows: Any) -> list[dict[str, Any]]:
    if not rows:
        return []
    return [item for item in (_normalize_pg_row(r) for r in rows) if item is not None]


def _view(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return None if row is None else _row(row)


def _views(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [view for view in map(_view, rows) if view is not None]


# --------------------------------------------------------------------------
# What a reader records
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReaderLease:
    """The right to read one session's runtime and record its facts."""

    session_id: str
    owner: str
    generation: int


@dataclass(frozen=True, slots=True)
class OutputPart:
    seq: int
    response_id: str | None
    part: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ResponseStart:
    response_id: str
    origin: str
    input_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MessagePosition:
    kind: Literal["input", "response"]
    message_id: str
    output_seq: int


@dataclass(frozen=True, slots=True)
class ResponseEnd:
    response_id: str
    outcome: str
    native_reason: str | None = None
    usage: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    #: Operator evidence about the engine process the response failed with
    #: (``SessionResponse.diagnostic``).
    diagnostic: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class InteractionOpen:
    response_id: str
    interaction_id: str
    contract: dict[str, Any]


@dataclass(frozen=True, slots=True)
class InteractionClose:
    interaction_id: str
    status: Literal["answered", "withdrawn", "expired"]
    output_seq: int | None = None


@dataclass(frozen=True, slots=True)
class InputsAdmitted:
    input_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InputsFailed:
    """Inputs nothing will answer, with the reason the page shows."""

    input_ids: tuple[str, ...]
    failure: dict[str, Any]


@dataclass(frozen=True, slots=True)
class InputsCancelled:
    """Inputs withdrawn before any response took them, with the notice the page shows."""

    input_ids: tuple[str, ...]
    failure: dict[str, Any]


Fact = (
    ResponseStart | ResponseEnd | MessagePosition | InteractionOpen | InteractionClose
    | InputsAdmitted | InputsFailed | InputsCancelled
)


@dataclass(slots=True)
class FactBatch:
    """What a reader read since its last commit, in the order it happened.

    ``output`` is the browser parts, already numbered. ``facts`` are the
    runtime's state changes, applied in order. ``cursor`` is where the runtime's
    event stream resumes after everything in the batch; ``status`` is the
    runtime's own status after it, when it changed.
    """

    output: list[OutputPart] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    cursor: dict[str, Any] | None = None
    status: str | None = None
    #: The runtime's background tasks after the batch, recorded with ``status``.
    background_tasks: list[dict[str, str | None]] | None = None
    protocol_error: str | None = None

    def __bool__(self) -> bool:
        return bool(self.output or self.facts or self.cursor is not None or self.status is not None
                    or self.protocol_error is not None)


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One message imported from another system's history, ready to store.

    ``record`` is stored as the row's ``import_record``. A user message
    carries ``content`` and ``content_blocks``; a reply carries ``outcome``
    (``None`` when the source recorded no ending) and its parts in ``record``.
    """

    source_id: str
    role: Literal["user", "assistant"]
    created_at: str
    record: dict[str, Any]
    content: str = ""
    content_blocks: list[dict[str, Any]] | None = None
    outcome: str | None = None
    parent_source_id: str | None = None


class SessionRuntimeRepository:
    def __init__(self, *, environment_name: str | None = None) -> None:
        self.environment_name = validate_environment_name(
            get_settings().environment_name if environment_name is None else environment_name
        )
        self._indexed_clean_sessions: set[str] = set()
        self._releases: set[asyncio.Task[None]] = set()

    # -- inputs ------------------------------------------------------------

    @staticmethod
    def _pg_notice_channel() -> str | None:
        channel = getattr(get_persistence().coordination, "_channel", None)
        return channel if isinstance(channel, str) and channel else None

    async def _emit_notice(
        self,
        conn: AsyncConnection,
        notice: SessionNotice,
        *,
        channel: str | None = None,
    ) -> None:
        ch = channel if channel is not None else self._pg_notice_channel()
        if conn.dialect.name == "postgresql" and ch is not None:
            payload = f"{notice.kind}:{notice.seq}:{notice.session_id}"
            await conn.execute(select(func.pg_notify(ch, payload)))
            return
        await get_persistence().coordination.notify(conn, notice)

    async def accept_input(
        self,
        *,
        session_id: str,
        input_id: str,
        client_message_id: str,
        content: str,
        owner_user_id: str | None,
        author_user_id: str | None,
        source: str | None,
        attachments: Sequence[tuple[str, str]] = (),
        attachment_owner: str | None = None,
        lock_runtime: bool = False,
        channel_context_ids: Sequence[str] = (),
    ) -> tuple[dict[str, Any], bool] | None:
        """Accept one input and enqueue its notice in the same transaction.

        ``owner_user_id``, when given, must own the session. Returns the stored
        input and whether this call created it (``False`` when the same
        ``client_message_id`` was accepted before), or ``None`` when no live,
        owned session can take input.

        A created input takes its ``attachments``, ``(attachment_id, kind)``
        of files ``attachment_owner`` staged, in the same transaction; if one has expired or another input
        took it, nothing is accepted. A repeated ``client_message_id`` takes
        none: the first acceptance took its own.
        """
        async def accept(conn: AsyncConnection) -> dict[str, Any] | None:
            is_pg = conn.dialect.name == "postgresql"
            if lock_runtime and is_pg:
                lock_name = f"astrabox:{self.environment_name}:session.runtime:{session_id}"
                await conn.execute(
                    select(func.pg_advisory_xact_lock(func.hashtextextended(lock_name, 0)))
                )
            if source == "channel":
                # Serialize acceptance with the recall write. If acceptance
                # wins, the recall handler can see the input and notify the
                # agent. If deletion wins, no input or files are committed.
                inbound = ChannelInbound.__table__.c
                relevant = and_(inbound.item_id == client_message_id, inbound.session_id == session_id)
                if channel_context_ids:
                    relevant = or_(relevant, inbound.item_id.in_(channel_context_ids))
                items = await conn.execute(
                    select(inbound.item_id, inbound.recall_event_id)
                    .where(relevant).order_by(inbound.item_id).with_for_update()
                )
                withdrawn = {row.item_id for row in items if row.recall_event_id is not None}
                if client_message_id in withdrawn:
                    raise ChannelInputRecalled
                if withdrawn:
                    raise ChannelContextRecalled
            eligible = select(_SESSIONS.c.session_id).where(
                _SESSIONS.c.session_id == session_id, *_accepting(owner_user_id),
            ).exists()
            inserted_row: dict[str, Any] | None = None
            if is_pg:
                ins = (
                    pg_insert(_INPUTS)
                    .from_select(
                        [
                            "input_id",
                            "session_id",
                            "client_message_id",
                            "author_user_id",
                            "source",
                            "content",
                        ],
                        select(
                            literal(input_id, type_=_INPUTS.c.input_id.type),
                            literal(session_id, type_=_INPUTS.c.session_id.type),
                            literal(client_message_id, type_=_INPUTS.c.client_message_id.type),
                            literal(author_user_id, type_=_INPUTS.c.author_user_id.type),
                            literal(source, type_=_INPUTS.c.source.type),
                            literal(content, type_=_INPUTS.c.content.type),
                        ).where(eligible),
                    )
                    .on_conflict_do_nothing(index_elements=["session_id", "client_message_id"])
                    .returning(*_INPUTS.c)
                )
                row_map = (await conn.execute(ins)).mappings().first()
                if row_map is None:
                    return None
                inserted_row = dict(row_map)
            else:
                if not await insert_if_absent(
                    conn, _INPUTS,
                    {"input_id": input_id, "session_id": session_id,
                     "client_message_id": client_message_id, "author_user_id": author_user_id,
                     "source": source, "content": content},
                    index_columns=["session_id", "client_message_id"], where=eligible,
                ):
                    return None
            if attachments:
                now = datetime.now(timezone.utc)
                att_ids = [att_id for att_id, _kind in attachments]
                ordinal_case = case(
                    {att_id: ordinal for ordinal, (att_id, _kind) in enumerate(attachments)},
                    value=_ATTACHMENTS.c.attachment_id,
                )
                kind_case = case(
                    {att_id: kind for att_id, kind in attachments},
                    value=_ATTACHMENTS.c.attachment_id,
                )
                bound = await conn.execute(
                    update(_ATTACHMENTS)
                    .where(
                        _ATTACHMENTS.c.attachment_id.in_(att_ids),
                        _ATTACHMENTS.c.session_id.is_(None),
                        _ATTACHMENTS.c.owner_user_id == attachment_owner,
                        _ATTACHMENTS.c.expires_at > now,
                    )
                    .values(
                        session_id=session_id,
                        input_id=input_id,
                        ordinal=ordinal_case,
                        kind=kind_case,
                        expires_at=None,
                    )
                )
                if bound.rowcount != len(attachments):
                    raise APIError(
                        code="INPUT_ATTACHMENT_UNAVAILABLE", status_code=409,
                        message="An attachment expired or was already sent; upload it again",
                    )
            channel = self._pg_notice_channel() if is_pg else None
            if is_pg and channel is not None:
                await conn.execute(
                    update(_SESSIONS)
                    .where(_SESSIONS.c.session_id == session_id)
                    .values(updated_at=func.now(), last_user_activity_at=func.now())
                    .returning(func.pg_notify(channel, f"input:0:{session_id}"))
                )
            else:
                await conn.execute(
                    update(_SESSIONS).where(_SESSIONS.c.session_id == session_id)
                    .values(updated_at=func.now(), last_user_activity_at=func.now())
                )
                await get_persistence().coordination.notify(
                    conn, SessionNotice(session_id=session_id, kind="input", seq=0),
                )
            if inserted_row is not None:
                return inserted_row
            row = (await conn.execute(
                select(_INPUTS).where(_INPUTS.c.input_id == input_id)
            )).mappings().one()
            return dict(row)

        accepted = await transaction(accept)
        if accepted is not None:
            return _row(accepted), True
        existing = _view(
            await fetch_one(
                select(_INPUTS)
                .join(_SESSIONS, _SESSIONS.c.session_id == _INPUTS.c.session_id)
                .where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.client_message_id == client_message_id,
                    *_accepting(owner_user_id),
                )
            )
        )
        return (existing, False) if existing is not None else None

    async def mark_delivered(self, input_ids: Sequence[str]) -> None:
        """The runtime received these inputs."""
        if not input_ids:
            return
        await execute(
            update(_INPUTS)
            .where(_INPUTS.c.input_id.in_(list(input_ids)), _INPUTS.c.state == "pending")
            .values(state="delivered", delivered_at=func.now())
        )

    async def mark_failed(self, input_id: str, failure: dict[str, Any]) -> None:
        """The runtime refused the input, or it could not be handed to one."""
        await execute(
            update(_INPUTS)
            .where(_INPUTS.c.input_id == input_id, _INPUTS.c.state.in_(_OPEN_INPUT_STATES))
            .values(
                state="failed",
                failure=failure,
                conversation_order=func.coalesce(
                    _INPUTS.c.conversation_order,
                    _current_output_order_subquery(_INPUTS.c.session_id),
                ),
            )
        )

    async def open_input_ids(self, session_id: str) -> list[str]:
        """Inputs the platform holds that no runtime has admitted, in acceptance order."""
        rows = await fetch_all(
            select(_INPUTS.c.input_id)
            .where(_INPUTS.c.session_id == session_id, _INPUTS.c.state.in_(_OPEN_INPUT_STATES))
            .order_by(_INPUTS.c.seq)
        )
        return [str(row["input_id"]) for row in rows]

    async def queued_input_ids(self, session_id: str) -> list[str]:
        """Inputs a runtime received that no response has taken yet, in acceptance order."""
        rows = await fetch_all(
            select(_INPUTS.c.input_id)
            .where(
                _INPUTS.c.session_id == session_id,
                _INPUTS.c.state.in_(("delivered", "admitted")),
                _INPUTS.c.response_id.is_(None),
            )
            .order_by(_INPUTS.c.seq)
        )
        return [str(row["input_id"]) for row in rows]

    async def undelivered_inputs(self, session_id: str) -> list[dict[str, Any]]:
        """Inputs the platform still holds for a runtime, in acceptance order."""
        has_attachments = exists().where(
            _ATTACHMENTS.c.session_id == _INPUTS.c.session_id,
            _ATTACHMENTS.c.input_id == _INPUTS.c.input_id,
        ).label("has_attachments")
        return _views(
            await fetch_all(
                select(_INPUTS, has_attachments)
                .where(_INPUTS.c.session_id == session_id, _INPUTS.c.state == "pending")
                .order_by(_INPUTS.c.seq)
            )
        )

    async def reclaim_unadmitted(self, session_id: str) -> int:
        """Take back every input a lost runtime received but never durably held.

        The replacement runtime gets them again; inputs the lost runtime had
        admitted live in its transcript and are not sent twice.
        """
        return await execute(
            update(_INPUTS)
            .where(_INPUTS.c.session_id == session_id, _INPUTS.c.state == "delivered")
            .values(state="pending", delivered_at=None)
        )

    async def reclaim_unadmitted_and_has_pending(self, session_id: str) -> bool:
        """Reclaim undelivered inputs from a lost runtime and report if any are pending."""

        _fallback = object()

        async def _pg(conn: AsyncConnection) -> bool | object:
            if not conn.dialect.update_returning:
                return _fallback
            reclaimed = (
                update(_INPUTS)
                .where(_INPUTS.c.session_id == session_id, _INPUTS.c.state == "delivered")
                .values(state="pending", delivered_at=None)
                .returning(_INPUTS.c.input_id)
                .cte("reclaimed")
            )
            row = (
                await conn.execute(
                    select(
                        or_(
                            exists().where(_INPUTS.c.session_id == session_id, _INPUTS.c.state == "pending"),
                            exists().select_from(reclaimed),
                        )
                    )
                )
            ).first()
            return bool(row[0]) if row is not None else False

        fast = await autocommit(_pg)
        if fast is not _fallback:
            return bool(fast)

        async def _mysql(conn: AsyncConnection) -> bool:
            await conn.execute(
                update(_INPUTS)
                .where(_INPUTS.c.session_id == session_id, _INPUTS.c.state == "delivered")
                .values(state="pending", delivered_at=None)
            )
            row = (
                await conn.execute(
                    select(exists().where(_INPUTS.c.session_id == session_id, _INPUTS.c.state == "pending"))
                )
            ).first()
            return bool(row[0]) if row is not None else False

        return await transaction(_mysql)

    async def get_input(self, session_id: str, input_id: str) -> dict[str, Any] | None:
        return _view(
            await fetch_one(
                select(_INPUTS).where(_INPUTS.c.session_id == session_id, _INPUTS.c.input_id == input_id)
            )
        )

    async def input_for_client_message(self, session_id: str, client_message_id: str) -> dict[str, Any] | None:
        """The input accepted under the sender's own ``client_message_id``, if any."""
        return _view(
            await fetch_one(
                select(_INPUTS).where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.client_message_id == client_message_id,
                )
            )
        )

    # -- answers and interrupts --------------------------------------------

    async def request_answer(
        self,
        session_id: str,
        interaction_id: str,
        *,
        answer: dict[str, Any],
        answered_by: str,
        permission_mode: str | None = None,
    ) -> bool:
        """Store a person's answer to an open interaction for the reader to hand over.

        ``False`` when the interaction is not open or already has an answer.
        """
        channel = self._pg_notice_channel()
        if channel is not None:
            pg_stmt = text(
                """
                WITH ans AS (
                    UPDATE session_interactions
                    SET answer = CAST(:answer_json AS jsonb),
                        answered_by = :answered_by,
                        answered_at = now()
                    WHERE session_id = :sid
                      AND interaction_id = :iid
                      AND status = 'open'
                      AND answer IS NULL
                    RETURNING session_id
                ),
                sess AS (
                    UPDATE sessions
                    SET last_user_activity_at = now(),
                        permission_mode = COALESCE(CAST(:pmode AS text), permission_mode),
                        updated_at = CASE WHEN CAST(:pmode AS text) IS NOT NULL THEN now() ELSE updated_at END
                    WHERE session_id IN (SELECT session_id FROM ans)
                    RETURNING 1
                )
                SELECT EXISTS(SELECT 1 FROM ans) AS ok,
                       CASE WHEN EXISTS(SELECT 1 FROM ans)
                            THEN pg_notify(:chan, :notice)
                       END,
                       CASE WHEN EXISTS(SELECT 1 FROM ans) AND CAST(:pmode AS text) IS NOT NULL
                            THEN pg_notify(:chan, :perm_notice)
                       END
                """
            )

            async def write_pg(conn: AsyncConnection) -> bool | None:
                if conn.dialect.name != "postgresql":
                    return None
                row = (
                    await conn.execute(
                        pg_stmt,
                        {
                            "answer_json": json.dumps(answer),
                            "answered_by": answered_by,
                            "sid": session_id,
                            "iid": interaction_id,
                            "pmode": permission_mode,
                            "chan": channel,
                            "notice": f"answer:0:{session_id}",
                            "perm_notice": f"permission:0:{session_id}",
                        },
                    )
                ).first()
                return bool(row and row[0])

            pg_done = await autocommit(write_pg)
            if pg_done is not None:
                return pg_done

        statement = (
            update(_INTERACTIONS)
            .where(
                _INTERACTIONS.c.session_id == session_id,
                _INTERACTIONS.c.interaction_id == interaction_id,
                _INTERACTIONS.c.status == "open",
                _INTERACTIONS.c.answer.is_(None),
            )
            .values(answer=answer, answered_by=answered_by, answered_at=func.now())
        )

        async def write(conn: AsyncConnection) -> bool:
            if (await conn.execute(statement)).rowcount == 0:
                return False
            sess_values: dict[str, Any] = {"last_user_activity_at": func.now()}
            if permission_mode:
                sess_values["permission_mode"] = permission_mode
                sess_values["updated_at"] = func.now()
            await conn.execute(
                update(_SESSIONS).where(_SESSIONS.c.session_id == session_id)
                .values(**sess_values)
            )
            await self._emit_notice(
                conn, SessionNotice(session_id=session_id, kind="answer", seq=0),
            )
            if permission_mode:
                await self._emit_notice(
                    conn, SessionNotice(session_id=session_id, kind="permission", seq=0),
                )
            return True

        return await transaction(write)

    async def pending_answers(self, session_id: str) -> list[dict[str, Any]]:
        """Open interactions with an answer the runtime has not taken yet."""
        return _views(
            await fetch_all(
                select(_INTERACTIONS)
                .where(
                    _INTERACTIONS.c.session_id == session_id,
                    _INTERACTIONS.c.status == "open",
                    _INTERACTIONS.c.answer.isnot(None),
                )
                .order_by(_INTERACTIONS.c.answered_at)
            )
        )

    async def request_control(
        self,
        session_id: str,
        *,
        kind: str,
        target: str | None,
        requested_by: str | None,
        touch_user_activity: bool = False,
    ) -> str | None:
        """Record a control for the session's live reader; ``None`` when no reader is live.

        Without a live reader nothing is running, so there is nothing to steer.
        """
        control_id = str(uuid.uuid4())
        channel = self._pg_notice_channel()
        if channel is not None:
            pg_stmt = text(
                """
                WITH ins AS (
                    INSERT INTO session_controls (
                        control_id, session_id, kind, target, reader_generation, requested_by
                    )
                    SELECT :cid, session_id, :kind, CAST(:target AS text), generation, CAST(:req_by AS text)
                    FROM session_readers
                    WHERE session_id = :sid AND expires_at > now()
                    RETURNING session_id
                ),
                sess AS (
                    UPDATE sessions
                    SET last_user_activity_at = now()
                    WHERE :touch AND session_id IN (SELECT session_id FROM ins)
                    RETURNING 1
                )
                SELECT EXISTS(SELECT 1 FROM ins) AS ok,
                       CASE WHEN EXISTS(SELECT 1 FROM ins)
                            THEN pg_notify(:chan, :notice)
                       END
                """
            )

            async def write_pg(conn: AsyncConnection) -> bool | None:
                if conn.dialect.name != "postgresql":
                    return None
                row = (
                    await conn.execute(
                        pg_stmt,
                        {
                            "cid": control_id,
                            "kind": kind,
                            "target": target,
                            "req_by": requested_by,
                            "sid": session_id,
                            "touch": bool(touch_user_activity),
                            "chan": channel,
                            "notice": f"control:0:{session_id}",
                        },
                    )
                ).first()
                return bool(row and row[0])

            pg_done = await autocommit(write_pg)
            if pg_done is not None:
                return control_id if pg_done else None

        live = select(
            literal(control_id, type_=_CONTROLS.c.control_id.type).label("control_id"),
            _READERS.c.session_id,
            literal(kind, type_=_CONTROLS.c.kind.type).label("kind"),
            literal(target, type_=_CONTROLS.c.target.type).label("target"),
            _READERS.c.generation.label("reader_generation"),
            literal(requested_by, type_=_CONTROLS.c.requested_by.type).label("requested_by"),
        ).where(_READERS.c.session_id == session_id, _READERS.c.expires_at > func.now())
        statement = insert(_CONTROLS).from_select(
            ["control_id", "session_id", "kind", "target", "reader_generation", "requested_by"],
            live,
        )

        async def write(conn: AsyncConnection) -> str | None:
            if (await conn.execute(statement)).rowcount == 0:
                return None
            if touch_user_activity:
                await conn.execute(
                    update(_SESSIONS)
                    .where(_SESSIONS.c.session_id == session_id)
                    .values(last_user_activity_at=func.now())
                )
            await self._emit_notice(
                conn, SessionNotice(session_id=session_id, kind="control", seq=0),
            )
            return control_id

        return await transaction(write)

    async def request_interrupt(
        self, session_id: str, *, requested_by: str | None
    ) -> tuple[str, list[str]]:
        """Record user activity and interrupt the open response, or report open inputs / idle.

        Returns ``("accepted", [])``, ``("no_reader", [])``,
        ``("pending_inputs", input_ids)``, or ``("idle", [])``.
        """
        control_id = str(uuid.uuid4())
        channel = self._pg_notice_channel()
        if channel is not None:
            pg_stmt = text(
                """
                WITH sess AS (
                    UPDATE sessions
                    SET last_user_activity_at = now()
                    WHERE session_id = :sid
                ),
                has_resp AS (
                    SELECT EXISTS(
                        SELECT 1 FROM session_responses
                        WHERE session_id = :sid AND status <> 'ended'
                    ) AS open_resp
                ),
                ins AS (
                    INSERT INTO session_controls (
                        control_id, session_id, kind, target, reader_generation, requested_by
                    )
                    SELECT :cid, r.session_id, 'interrupt', NULL, r.generation, CAST(:req_by AS text)
                    FROM session_readers r
                    CROSS JOIN has_resp h
                    WHERE h.open_resp
                      AND r.session_id = :sid
                      AND r.expires_at > now()
                    RETURNING session_id
                ),
                held AS (
                    SELECT array_agg(input_id ORDER BY seq) AS ids
                    FROM session_inputs
                    WHERE session_id = :sid
                      AND state IN ('pending', 'delivered')
                      AND NOT (SELECT open_resp FROM has_resp)
                )
                SELECT (SELECT open_resp FROM has_resp) AS open_resp,
                       EXISTS(SELECT 1 FROM ins) AS signaled,
                       (SELECT ids FROM held) AS held_ids,
                       CASE WHEN EXISTS(SELECT 1 FROM ins)
                            THEN pg_notify(:chan, :notice)
                       END
                """
            )

            async def write_pg(conn: AsyncConnection) -> tuple[str, list[str]] | None:
                if conn.dialect.name != "postgresql":
                    return None
                row = (
                    await conn.execute(
                        pg_stmt,
                        {
                            "sid": session_id,
                            "cid": control_id,
                            "req_by": requested_by,
                            "chan": channel,
                            "notice": f"control:0:{session_id}",
                        },
                    )
                ).first()
                assert row is not None
                open_resp, signaled, held_ids, _ = row
                if open_resp:
                    return ("accepted" if signaled else "no_reader", [])
                if held_ids:
                    return ("pending_inputs", [str(item) for item in held_ids])
                return ("idle", [])

            pg_outcome = await autocommit(write_pg)
            if pg_outcome is not None:
                return pg_outcome

        await execute(
            update(_SESSIONS)
            .where(_SESSIONS.c.session_id == session_id)
            .values(last_user_activity_at=func.now())
        )
        if await self.open_response_ids(session_id):
            ctrl = await self.request_control(
                session_id, kind="interrupt", target=None, requested_by=requested_by,
            )
            return ("accepted" if ctrl is not None else "no_reader", [])
        held = await self.open_input_ids(session_id)
        if held:
            return ("pending_inputs", held)
        return ("idle", [])

    async def pending_controls(self, lease: ReaderLease) -> list[dict[str, Any]]:
        """Controls the lease's reader generation has yet to apply, oldest first."""
        return _views(
            await fetch_all(
                select(_CONTROLS)
                .where(
                    _CONTROLS.c.session_id == lease.session_id,
                    _CONTROLS.c.state == "pending",
                    _CONTROLS.c.reader_generation == lease.generation,
                )
                .order_by(_CONTROLS.c.requested_at)
            )
        )

    async def request_control_for_reader(
        self, session_id: str, *, kind: str, target: str | None, requested_by: str | None
    ) -> tuple[str, bool]:
        """Record a control for the live reader, or for the next one when none is live.

        Returns the control's id and whether a reader is live. A control for
        the next reader is stamped with the generation its claim will take:
        the readers row is locked while it is written, so a claim waits and
        then takes exactly that generation, which applies its controls before
        it delivers anything.
        """
        control_id = str(uuid.uuid4())

        async def write(conn: AsyncConnection) -> tuple[str, bool]:
            row = (await conn.execute(
                select(_READERS.c.generation, (_READERS.c.expires_at > func.now()).label("live"))
                .where(_READERS.c.session_id == session_id)
                .with_for_update()
            )).mappings().first()
            live = bool(row and row["live"])
            generation = int(row["generation"]) + (0 if live else 1) if row else 1
            await conn.execute(insert(_CONTROLS).values(
                control_id=control_id, session_id=session_id, kind=kind, target=target,
                reader_generation=generation, requested_by=requested_by,
            ))
            if live:
                await get_persistence().coordination.notify(
                    conn, SessionNotice(session_id=session_id, kind="control", seq=0),
                )
            return control_id, live

        return await transaction(write)

    async def get_control(self, session_id: str, control_id: str) -> dict[str, Any] | None:
        return _view(
            await fetch_one(
                select(_CONTROLS.c.state, _CONTROLS.c.error).where(
                    _CONTROLS.c.session_id == session_id, _CONTROLS.c.control_id == control_id
                )
            )
        )

    async def settle_control(self, control_id: str, *, state: str, error: str | None = None) -> None:
        channel = self._pg_notice_channel()
        if channel is not None:
            async def write_pg(conn: AsyncConnection) -> bool:
                if conn.dialect.name != "postgresql":
                    return False
                await conn.execute(
                    text(
                        """
                        WITH upd AS (
                            UPDATE session_controls
                            SET state = :state, error = CAST(:error AS text), applied_at = now()
                            WHERE control_id = :cid AND state = 'pending'
                            RETURNING session_id
                        )
                        SELECT CASE WHEN EXISTS(SELECT 1 FROM upd)
                                    THEN pg_notify(:chan, 'control:1:' || (SELECT session_id FROM upd LIMIT 1))
                               END
                        """
                    ),
                    {"state": state, "error": error, "cid": control_id, "chan": channel},
                )
                return True

            if await autocommit(write_pg):
                return

        await execute(
            update(_CONTROLS)
            .where(_CONTROLS.c.control_id == control_id, _CONTROLS.c.state == "pending")
            .values(state=state, error=error, applied_at=func.now())
        )

    async def expire_controls(self, session_id: str, *, before_generation: int) -> None:
        """Expire what earlier reader generations never applied."""
        await execute(
            update(_CONTROLS)
            .where(
                _CONTROLS.c.session_id == session_id,
                _CONTROLS.c.state == "pending",
                _CONTROLS.c.reader_generation < before_generation,
            )
            .values(state="expired")
        )

    # -- the reader lease --------------------------------------------------

    async def claim_reader(self, session_id: str, *, owner: str, ttl_s: float) -> ReaderLease | None:
        """Take the session's reader lease when it is free, expired or held by ``owner``.

        Every claim starts a new generation, so commits by a previous holder
        that is still running are refused from this point on. A workspace's
        own Session gets no lease (``_WORKSPACE_OWN``).
        """
        async def claim_pg(conn: AsyncConnection) -> tuple[bool, int | None]:
            if conn.dialect.name != "postgresql":
                return False, None
            ttl_us = int(ttl_s * 1_000_000)
            row = (
                await conn.execute(
                    text(
                        """
                        WITH eligible AS (
                            SELECT session_id
                            FROM sessions
                            WHERE session_id = :sid
                              AND environment_name = :env
                              AND NOT (hidden IS TRUE AND owner_type IS NOT DISTINCT FROM 'assistant_workspace')
                              AND (
                                  deleted IS TRUE
                                  OR archived_at IS NOT NULL
                                  OR state IN ('terminated', 'deleted')
                                  OR COALESCE(recovery_reason, '') <> :proto
                              )
                        ),
                        upserted AS (
                            INSERT INTO session_readers (session_id, owner, generation, expires_at)
                            SELECT session_id, :owner, 1, now() + (:ttl_us * INTERVAL '1 microsecond')
                            FROM eligible
                            ON CONFLICT (session_id) DO UPDATE
                                SET owner = EXCLUDED.owner,
                                    generation = session_readers.generation + 1,
                                    expires_at = EXCLUDED.expires_at
                                WHERE session_readers.expires_at < now()
                                   OR session_readers.owner = EXCLUDED.owner
                            RETURNING generation
                        )
                        SELECT generation FROM upserted
                        """
                    ),
                    {
                        "sid": session_id,
                        "env": self.environment_name,
                        "proto": RUNTIME_PROTOCOL_INCOMPATIBLE,
                        "owner": owner,
                        "ttl_us": ttl_us,
                    },
                )
            ).first()
            return True, (int(row[0]) if row is not None else None)

        used_pg, generation = await autocommit(claim_pg)
        if used_pg:
            return (
                ReaderLease(session_id=session_id, owner=owner, generation=generation)
                if generation is not None
                else None
            )

        async def claim(conn: AsyncConnection) -> ReaderLease | None:
            eligible = await conn.scalar(
                select(_SESSIONS.c.session_id).where(
                    _SESSIONS.c.session_id == session_id,
                    _SESSIONS.c.environment_name == self.environment_name,
                    ~_WORKSPACE_OWN,
                    _reader_protocol_eligible(),
                )
            )
            if eligible is None:
                return None
            # Seed the missing row without changing an existing incarnation.
            # The conditional update owns the row through the generation read.
            await conn.execute(insert_if_absent_primary_key(
                conn, _READERS,
                {"session_id": session_id, "owner": owner, "generation": 0,
                 "expires_at": TimestampAfter(func.now(), ttl_s)},
            ))
            result = await conn.execute(
                update(_READERS)
                .where(
                    _READERS.c.session_id == session_id,
                    or_(_READERS.c.expires_at < func.now(), _READERS.c.owner == owner),
                )
                .values(owner=owner, generation=_READERS.c.generation + 1,
                        expires_at=TimestampAfter(func.now(), ttl_s))
            )
            if result.rowcount == 0:
                return None
            generation = (await conn.execute(
                select(_READERS.c.generation).where(_READERS.c.session_id == session_id)
            )).scalar_one()
            return ReaderLease(session_id=session_id, owner=owner, generation=int(generation))

        return await transaction(claim)

    async def renew_reader(self, lease: ReaderLease, *, ttl_s: float) -> bool:
        """Extend the lease; ``False`` when another reader has taken it."""
        return (
            await execute(
                update(_READERS)
                .where(*_holds(lease))
                .values(expires_at=TimestampAfter(func.now(), ttl_s))
            )
            > 0
        )

    async def release_reader(self, lease: ReaderLease) -> None:
        """Give the lease up now, so another process may read the session at once."""
        await execute(update(_READERS).where(*_holds(lease)).values(expires_at=func.now()))

    async def reader_owner(self, session_id: str) -> str | None:
        """The process holding a live lease on the session's reader, if any."""
        value = await fetch_value(
            select(_READERS.c.owner).where(
                _READERS.c.session_id == session_id, _READERS.c.expires_at > func.now()
            )
        )
        return str(value) if value else None

    async def sessions_needing_readers(self, *, limit: int = 200) -> list[str]:
        """Sessions with no live reader lease that need one.

        A ready session needs one for a runtime to read (a bound, available,
        unparked box) or for inputs still in platform custody (including
        delivered inputs awaiting admission). A parked or lost box then wakes
        or is replaced. Any session needs one while responses are
        recorded open, so the reader can end what an ended runtime took with
        it, and an ended conversation needs one while it still holds inputs,
        so the reader can fail them. A workspace's own Sessions never need one
        (``_WORKSPACE_OWN``).
        """
        reader_live = (
            select(_READERS.c.session_id)
            .where(_READERS.c.session_id == _SESSIONS.c.session_id, _READERS.c.expires_at > func.now())
            .exists()
        )
        inputs_waiting = (
            select(_INPUTS.c.input_id)
            .where(_INPUTS.c.session_id == _SESSIONS.c.session_id, _INPUTS.c.state.in_(_OPEN_INPUT_STATES))
            .exists()
        )
        runtime_live = and_(
            func.coalesce(_SESSIONS.c.sandbox_id, "") != "",
            _SESSIONS.c.runtime_unavailable.is_(False),
            _SESSIONS.c.sandbox_parked_at.is_(None),
        )
        responses_open = (
            select(_RESPONSES.c.response_id)
            .where(_RESPONSES.c.session_id == _SESSIONS.c.session_id, _RESPONSES.c.status != "ended")
            .exists()
        )
        ready_live_branch = select(_SESSIONS.c.session_id).where(
            _SESSIONS.c.environment_name == self.environment_name,
            _reader_protocol_eligible(),
            ~_WORKSPACE_OWN,
            ~reader_live,
            _SESSIONS.c.deleted.is_(False),
            _SESSIONS.c.state == SessionState.READY.value,
            runtime_live,
        )
        open_inputs_branch = select(_SESSIONS.c.session_id).where(
            _SESSIONS.c.environment_name == self.environment_name,
            _reader_protocol_eligible(),
            ~_WORKSPACE_OWN,
            ~reader_live,
            inputs_waiting,
            or_(
                and_(_SESSIONS.c.deleted.is_(False), _SESSIONS.c.state == SessionState.READY.value),
                _SESSIONS.c.state.in_((SessionState.TERMINATED.value, SessionState.DELETED.value)),
            ),
        )
        open_responses_branch = select(_SESSIONS.c.session_id).where(
            _SESSIONS.c.environment_name == self.environment_name,
            _reader_protocol_eligible(),
            ~_WORKSPACE_OWN,
            ~reader_live,
            responses_open,
        )
        rows = await fetch_all(
            union(ready_live_branch, open_inputs_branch, open_responses_branch).limit(limit)
        )
        return [str(row["session_id"]) for row in rows]

    async def resume_point(self, session_id: str) -> tuple[int, dict[str, Any] | None]:
        """The last stored output ``seq`` (0 for none) and the cursor committed with it."""
        row = await fetch_one(
            select(
                select(func.coalesce(func.max(_OUTPUT.c.seq), 0))
                .where(_OUTPUT.c.session_id == session_id)
                .scalar_subquery()
                .label("seq"),
                _SESSIONS.c.reader_cursor,
            ).where(_SESSIONS.c.session_id == session_id)
        )
        if row is None:
            return 0, None
        return int(row["seq"]), row["reader_cursor"]

    # -- recording ---------------------------------------------------------

    async def record(self, lease: ReaderLease, batch: FactBatch, *, ttl_s: float) -> bool:
        """Commit one batch under the reader lease; ``False`` when the lease is lost.

        The lease check also renews it, and holds the lease row until commit,
        so a claim by another reader waits for this batch rather than reading
        a resume point it is about to change.
        """
        if not batch:
            return await self.renew_reader(lease, ttl_s=ttl_s)

        sid = lease.session_id
        channel = self._pg_notice_channel()
        if not batch.facts and batch.protocol_error is None and channel is not None:
            output_rows = sorted(
                {part.seq: part for part in batch.output}.values(),
                key=lambda part: part.seq,
            )
            if batch.output:
                batch.output[:] = output_rows
            last_seq = max((part.seq for part in output_rows), default=0)
            notify_output = bool(output_rows)
            notify_session = batch.status is not None
            has_cursor = batch.cursor is not None
            has_status = batch.status is not None
            has_output = bool(output_rows)
            ctes: list[str] = [
                """
                lease_upd AS (
                    UPDATE session_readers
                    SET expires_at = now() + (:ttl_us * INTERVAL '1 microsecond')
                    WHERE session_id = :sid
                      AND owner = :owner
                      AND generation = :gen
                    RETURNING session_id
                )
                """
            ]
            params: dict[str, Any] = {
                "ttl_us": int(ttl_s * 1_000_000),
                "sid": sid,
                "owner": lease.owner,
                "gen": lease.generation,
                "notify_output": notify_output,
                "notify_session": notify_session,
                "chan": channel,
                "output_notice": f"output:{last_seq}:{sid}",
                "session_notice": f"session:0:{sid}",
            }
            if has_output:
                ctes.append(
                    """
                    out_ins AS (
                        INSERT INTO session_output (session_id, seq, response_id, part)
                        SELECT lease_upd.session_id, x.seq, x.response_id, x.part
                        FROM lease_upd
                        CROSS JOIN jsonb_to_recordset(CAST(:out_json AS jsonb))
                            AS x(seq bigint, response_id text, part jsonb)
                    )
                    """
                )
                params["out_json"] = json.dumps(
                    [
                        {
                            "seq": part.seq,
                            "response_id": part.response_id,
                            "part": part.part,
                        }
                        for part in output_rows
                    ]
                )
            set_clauses: list[str] = []
            if has_cursor:
                set_clauses.append("reader_cursor = CAST(:cursor_json AS jsonb)")
                params["cursor_json"] = json.dumps(batch.cursor)
            if has_status:
                set_clauses.append("runtime_status = :status")
                set_clauses.append("runtime_status_at = now()")
                set_clauses.append("runtime_background_tasks = CAST(:bg_json AS jsonb)")
                params["status"] = batch.status
                params["bg_json"] = json.dumps(batch.background_tasks or [])
            if has_output:
                set_clauses.append("last_output_at = now()")
            if set_clauses:
                ctes.append(
                    f"""
                    sess_upd AS (
                        UPDATE sessions
                        SET {', '.join(set_clauses)}
                        WHERE session_id IN (SELECT session_id FROM lease_upd)
                    )
                    """
                )
            fast_sql = text(
                "WITH "
                + ", ".join(ctes)
                + " SELECT EXISTS(SELECT 1 FROM lease_upd) AS held,"
                " CASE WHEN EXISTS(SELECT 1 FROM lease_upd) AND :notify_output"
                " THEN pg_notify(:chan, :output_notice) END,"
                " CASE WHEN EXISTS(SELECT 1 FROM lease_upd) AND :notify_session"
                " THEN pg_notify(:chan, :session_notice) END"
            )

            async def write_fast_pg(conn: AsyncConnection) -> bool | None:
                if conn.dialect.name != "postgresql":
                    return None
                row = (await conn.execute(fast_sql, params)).first()
                return bool(row and row[0])

            fast_done = await autocommit(write_fast_pg)
            if fast_done is not None:
                return fast_done

        async def write(conn: AsyncConnection) -> bool:
            held = await conn.execute(
                update(_READERS)
                .where(*_holds(lease))
                .values(expires_at=TimestampAfter(func.now(), ttl_s))
            )
            if held.rowcount == 0:
                return False
            if any(isinstance(fact, MessagePosition) for fact in batch.facts):
                # A replay must retain an older native position even when its
                # materialized column did not exist when the output was stored.
                await self._index_recorded_messages(sid, connection=conn)
            assigned_orders: dict[tuple[str, str], int] = {}
            closed_interactions: dict[str, tuple[str, dict[str, Any], str, Any]] = {}
            positioned_inputs = {
                fact.message_id
                for fact in batch.facts
                if isinstance(fact, MessagePosition) and fact.kind == "input"
            }
            for fact in batch.facts:
                assigned = await _apply(
                    conn,
                    sid,
                    fact,
                    closed_interactions=closed_interactions,
                    positioned_inputs=positioned_inputs,
                )
                if isinstance(fact, MessagePosition) and assigned is not None:
                    assigned_orders[(fact.kind, fact.message_id)] = assigned
            output = {part.seq: part for part in batch.output}
            for fact in batch.facts:
                if isinstance(fact, MessagePosition):
                    order = assigned_orders.get((fact.kind, fact.message_id))
                    if order is None:
                        table = _INPUTS if fact.kind == "input" else _RESPONSES
                        identity = table.c.input_id if fact.kind == "input" else table.c.response_id
                        order = (await conn.execute(
                            select(table.c.conversation_order).where(
                                table.c.session_id == sid, identity == fact.message_id,
                            )
                        )).scalar_one()
                    output[fact.output_seq] = OutputPart(
                        fact.output_seq, None,
                        {"type": "data-message-order", "transient": True, "data": {
                            "kind": fact.kind, "id": fact.message_id, "order": order,
                        }},
                    )
                    continue
                if not isinstance(fact, InteractionClose) or fact.output_seq is None:
                    continue
                cached_row = closed_interactions.get(fact.interaction_id)
                if cached_row is not None:
                    resp_id, contract, status, answer_val = cached_row
                else:
                    row = (await conn.execute(select(_INTERACTIONS).where(
                        _INTERACTIONS.c.session_id == sid,
                        _INTERACTIONS.c.interaction_id == fact.interaction_id,
                    ))).mappings().one()
                    resp_id = str(row["response_id"])
                    contract = row["contract"]
                    status = row["status"]
                    answer_val = row["answer"]
                data = public_interaction_view({
                    **contract, "status": status, "answer": answer_val,
                })
                output[fact.output_seq] = OutputPart(
                    fact.output_seq, resp_id,
                    {"type": "data-interaction", "id": fact.interaction_id, "data": data},
                )
            batch.output[:] = sorted(output.values(), key=lambda part: part.seq)
            if batch.output:
                await conn.execute(
                    insert(_OUTPUT),
                    [
                        {"session_id": sid, "seq": part.seq, "response_id": part.response_id, "part": part.part}
                        for part in batch.output
                    ],
                )
            session_values: dict[str, Any] = {}
            if batch.protocol_error is not None:
                session_values.update(
                    recovery_reason=RUNTIME_PROTOCOL_INCOMPATIBLE, last_error=batch.protocol_error,
                )
            if batch.cursor is not None:
                session_values["reader_cursor"] = batch.cursor
            if batch.status is not None:
                session_values["runtime_status"] = batch.status
                session_values["runtime_status_at"] = func.now()
                session_values["runtime_background_tasks"] = batch.background_tasks or []
            if batch.output:
                session_values["last_output_at"] = func.now()
            if any(isinstance(fact, ResponseEnd) for fact in batch.facts):
                session_values["updated_at"] = func.now()
            if session_values:
                statement = update(_SESSIONS).where(_SESSIONS.c.session_id == sid).values(**session_values)
                notify_output = bool(batch.output)
                notify_session = batch.status is not None or batch.protocol_error is not None
                last = max((part.seq for part in batch.output), default=0)
                if (notify_output or notify_session) and conn.dialect.name == "postgresql" and channel is not None:
                    ret_cols: list[Any] = []
                    if notify_output:
                        ret_cols.append(func.pg_notify(channel, f"output:{last}:{sid}"))
                    if notify_session:
                        ret_cols.append(func.pg_notify(channel, f"session:0:{sid}"))
                    await conn.execute(statement.returning(*ret_cols))
                elif notify_output or notify_session:
                    if (await conn.execute(statement)).rowcount > 0:
                        if notify_output:
                            await self._emit_notice(
                                conn, SessionNotice(session_id=sid, kind="output", seq=last), channel=channel,
                            )
                        if notify_session:
                            await self._emit_notice(
                                conn, SessionNotice(session_id=sid, kind="session", seq=0), channel=channel,
                            )
                else:
                    await conn.execute(statement)
            return True

        held = await transaction(write)
        if held:
            self._release_transit_bytes(sid, batch.facts)
        return held

    def _release_transit_bytes(self, session_id: str, facts: Sequence[Fact]) -> None:
        """Drop the stored bytes of files whose inputs the runtime now holds, off the reader's path.

        A failed or withdrawn input keeps its files' bytes: it may have failed
        before the workspace had them, and sending it again needs them.
        """
        input_ids = [
            input_id for fact in facts if isinstance(fact, InputsAdmitted) for input_id in fact.input_ids
        ]
        if not input_ids:
            return
        task = asyncio.get_running_loop().create_task(
            self._release(session_id, input_ids), context=contextvars.Context(),
        )
        self._releases.add(task)
        task.add_done_callback(self._releases.discard)

    @staticmethod
    async def _release(session_id: str, input_ids: list[str]) -> None:
        try:
            await release_transit_bytes(session_id, input_ids)
        except Exception:
            logger.exception(
                "stored attachment bytes of session=%s inputs=%s stay until the Session is deleted",
                session_id, input_ids,
            )

    # -- reads -------------------------------------------------------------

    async def read_output(self, session_id: str, *, after_seq: int, limit: int = 500) -> list[dict[str, Any]]:
        """Output after ``after_seq``, in order: what a reconnecting follower missed."""
        return _views(
            await fetch_all(
                select(_OUTPUT.c.seq, _OUTPUT.c.response_id, _OUTPUT.c.part)
                .where(_OUTPUT.c.session_id == session_id, _OUTPUT.c.seq > after_seq)
                .order_by(_OUTPUT.c.seq)
                .limit(limit)
            )
        )

    async def output_for_responses(
        self, session_id: str, response_ids: Sequence[str], *, through_seq: int | None = None
    ) -> list[dict[str, Any]]:
        """Every part of these responses, in order, through ``through_seq`` when given."""
        if not response_ids:
            return []
        conditions: list[ColumnElement[bool]] = [
            _OUTPUT.c.session_id == session_id,
            _OUTPUT.c.response_id.in_(list(response_ids)),
        ]
        if through_seq is not None:
            conditions.append(_OUTPUT.c.seq <= through_seq)
        return _views(
            await fetch_all(
                select(_OUTPUT.c.seq, _OUTPUT.c.response_id, _OUTPUT.c.part).where(*conditions).order_by(_OUTPUT.c.seq)
            )
        )

    async def response_interactions(self, session_id: str, response_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Current interaction settlements for the responses on a history page."""
        if not response_ids:
            return []
        return _views(await fetch_all(
            select(_INTERACTIONS.c.interaction_id, _INTERACTIONS.c.status, _INTERACTIONS.c.answer).where(
                _INTERACTIONS.c.session_id == session_id,
                _INTERACTIONS.c.response_id.in_(list(response_ids)),
            )
        ))

    async def approval_answers(self, session_id: str, response_ids: Sequence[str]) -> list[dict[str, Any]]:
        """The answers people gave to these responses' interactions, by interaction.

        The output log holds what the runtime asked; what the person decided is
        recorded on the interaction. An answer to an interaction that expired
        before the runtime took it never took effect and is left out.
        """
        if not response_ids:
            return []
        return _views(
            await fetch_all(
                select(_INTERACTIONS.c.interaction_id, _INTERACTIONS.c.answer).where(
                    _INTERACTIONS.c.session_id == session_id,
                    _INTERACTIONS.c.response_id.in_(list(response_ids)),
                    _INTERACTIONS.c.answer.isnot(None),
                    _INTERACTIONS.c.status.in_(("open", "answered")),
                )
            )
        )

    async def response_output_tail(
        self, session_id: str, response_id: str, *, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        """A response's last ``limit`` parts, in order, and how many parts it has."""
        of_response = and_(_OUTPUT.c.session_id == session_id, _OUTPUT.c.response_id == response_id)
        total = await fetch_value(select(func.count()).select_from(_OUTPUT).where(of_response))
        newest = _views(
            await fetch_all(
                select(_OUTPUT.c.seq, _OUTPUT.c.response_id, _OUTPUT.c.part, _OUTPUT.c.created_at)
                .where(of_response)
                .order_by(_OUTPUT.c.seq.desc())
                .limit(limit)
            )
        )
        return list(reversed(newest)), int(total or 0)

    async def response_diagnostics(self, session_id: str, response_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """The recorded diagnostic of each of ``response_ids`` that has one, by response id."""
        if not response_ids:
            return {}
        rows = await fetch_all(
            select(_RESPONSES.c.response_id, _RESPONSES.c.diagnostic).where(
                _RESPONSES.c.session_id == session_id,
                _RESPONSES.c.response_id.in_(list(response_ids)),
                _RESPONSES.c.diagnostic.is_not(None),
            )
        )
        return {str(row["response_id"]): dict(row["diagnostic"]) for row in rows}

    async def _index_recorded_messages(
        self, session_id: str, *, connection: AsyncConnection | None = None,
    ) -> None:
        """Fill missing display positions from the shared immutable output log.

        Providers install the schema, not the meaning of native receipts.
        History can index an older record on any relational provider. The
        reader row serializes this with ``record``; only absent positions are
        written, never source messages, clocks, custody or response state.
        """
        if session_id in self._indexed_clean_sessions:
            return
        part_type = _OUTPUT.c.part["type"].as_string()
        structural = ("start", "message-metadata", "data-input-consumed")
        native_content = and_(
            part_type.not_in(structural),
            _OUTPUT.c.part["transient"].as_boolean().is_not(True),
        )
        input_marker = select(_OUTPUT.c.seq).where(
            _OUTPUT.c.session_id == _INPUTS.c.session_id,
            _OUTPUT.c.response_id.is_(None),
            part_type == "data-message-order",
            _OUTPUT.c.part["data"]["kind"].as_string() == "input",
            _OUTPUT.c.part["data"]["id"].as_string() == _INPUTS.c.input_id,
        ).exists()
        input_boundary = select(_OUTPUT.c.seq).where(
            _OUTPUT.c.session_id == _INPUTS.c.session_id,
            _OUTPUT.c.response_id == _INPUTS.c.response_id,
        ).exists()
        input_failed = select(_OUTPUT.c.seq).where(
            _OUTPUT.c.session_id == _INPUTS.c.session_id,
            _OUTPUT.c.response_id.is_(None),
            part_type == "data-input-failed",
            _OUTPUT.c.part["data"]["input_id"].as_string() == _INPUTS.c.input_id,
        ).exists()
        response_body = select(_OUTPUT.c.seq).where(
            _OUTPUT.c.session_id == _RESPONSES.c.session_id,
            _OUTPUT.c.response_id == _RESPONSES.c.response_id,
            native_content,
        ).exists()
        missing_input = select(_INPUTS.c.input_id).where(
            _INPUTS.c.session_id == session_id, _INPUTS.c.conversation_order.is_(None),
            or_(
                _INPUTS.c.source == IMPORTED_SOURCE,
                _INPUTS.c.state.in_(("failed", "cancelled")),
                input_marker,
                input_boundary,
                input_failed,
            ),
        ).exists()
        missing_response = select(_RESPONSES.c.response_id).where(
            _RESPONSES.c.session_id == session_id, _RESPONSES.c.conversation_order.is_(None),
            or_(_RESPONSES.c.origin == IMPORTED_ORIGIN, response_body),
        ).exists()
        query = select(or_(missing_input, missing_response))
        missing = (
            await fetch_value(query) if connection is None
            else (await connection.execute(query)).scalar_one()
        )
        if not missing:
            if len(self._indexed_clean_sessions) >= 4096:
                self._indexed_clean_sessions.clear()
            self._indexed_clean_sessions.add(session_id)
            return

        async def write(conn: AsyncConnection) -> None:
            await conn.execute(select(_READERS.c.session_id).where(
                _READERS.c.session_id == session_id,
            ).with_for_update())
            inputs = (await conn.execute(select(
                _INPUTS.c.input_id, _INPUTS.c.state, _INPUTS.c.conversation_order, _INPUTS.c.import_record,
            ).where(_INPUTS.c.session_id == session_id).order_by(_INPUTS.c.seq))).mappings().all()
            responses = (await conn.execute(select(
                _RESPONSES.c.response_id, _RESPONSES.c.conversation_order, _RESPONSES.c.import_record,
            ).where(_RESPONSES.c.session_id == session_id))).mappings().all()
            boundaries = dict((await conn.execute(select(
                _OUTPUT.c.response_id, (func.min(_OUTPUT.c.seq) * 2).label("position"),
            ).where(
                _OUTPUT.c.session_id == session_id, _OUTPUT.c.response_id.is_not(None),
            ).group_by(_OUTPUT.c.response_id))).all())
            bodies = dict((await conn.execute(select(
                _OUTPUT.c.response_id, (func.min(_OUTPUT.c.seq) * 2).label("position"),
            ).where(
                _OUTPUT.c.session_id == session_id, _OUTPUT.c.response_id.is_not(None),
                native_content,
            ).group_by(_OUTPUT.c.response_id))).all())
            native_input_id = _OUTPUT.c.part["data"]["inputId"].as_string()
            consumed = dict((await conn.execute(select(
                native_input_id, (func.min(_OUTPUT.c.seq) * 2).label("position"),
            ).where(
                _OUTPUT.c.session_id == session_id, part_type == "data-input-consumed",
            ).group_by(native_input_id))).all())
            failed_input_id = _OUTPUT.c.part["data"]["input_id"].as_string()
            failed = dict((await conn.execute(select(
                failed_input_id, (func.min(_OUTPUT.c.seq) * 2).label("position"),
            ).where(
                _OUTPUT.c.session_id == session_id,
                _OUTPUT.c.response_id.is_(None),
                part_type == "data-input-failed",
            ).group_by(failed_input_id))).all())
            max_output_order = int((await conn.execute(
                select(func.coalesce(func.max(_OUTPUT.c.seq), 0) * 2).where(
                    _OUTPUT.c.session_id == session_id,
                )
            )).scalar_one())
            observed: dict[str, dict[str, int]] = {"input": {}, "response": {}}
            markers = await conn.execute(select(_OUTPUT.c.part).where(
                _OUTPUT.c.session_id == session_id, _OUTPUT.c.response_id.is_(None),
                part_type == "data-message-order",
            ).order_by(_OUTPUT.c.seq))
            for marker in markers.scalars():
                data = marker["data"]
                lane = observed[data["kind"]]
                identity, position = str(data["id"]), int(data["order"])
                lane[identity] = min(lane.get(identity, position), position)
            anchors: dict[str, int] = {}
            links = await conn.execute(select(
                _RESPONSE_INPUTS.c.input_id, _RESPONSE_INPUTS.c.response_id,
            ).where(_RESPONSE_INPUTS.c.session_id == session_id))
            for input_id, response_id in links:
                boundary = boundaries.get(response_id)
                if boundary is not None:
                    position = int(boundary) - 1
                    anchors[input_id] = min(anchors.get(input_id, position), position)
            input_positions = {**failed, **anchors, **consumed, **observed["input"]}
            resolved_input_orders: list[int | None] = []
            input_values: list[dict[str, Any]] = []
            for row in inputs:
                if row["conversation_order"] is not None:
                    resolved_input_orders.append(int(row["conversation_order"]))
                    continue
                record = row["import_record"]
                position = (
                    int(record["position"])
                    if record is not None
                    else input_positions.get(row["input_id"])
                )
                resolved_input_orders.append(int(position) if position is not None else None)
                if position is not None:
                    input_values.append({"_message_id": row["input_id"], "_position": int(position)})
            for idx, row in enumerate(inputs):
                if resolved_input_orders[idx] is not None or row["state"] not in ("failed", "cancelled"):
                    continue
                prev_order = next(
                    (
                        resolved_input_orders[j]
                        for j in range(idx - 1, -1, -1)
                        if inputs[j]["import_record"] is None and resolved_input_orders[j] is not None
                    ),
                    None,
                )
                next_order = next(
                    (
                        resolved_input_orders[j]
                        for j in range(idx + 1, len(inputs))
                        if inputs[j]["import_record"] is None and resolved_input_orders[j] is not None
                    ),
                    None,
                )
                if next_order is not None:
                    anchor = max(prev_order or 0, next_order - 1) if next_order > 0 else 0
                else:
                    anchor = max(prev_order or 0, max_output_order)
                resolved_input_orders[idx] = anchor
                input_values.append({"_message_id": row["input_id"], "_position": anchor})
            response_positions = {**bodies, **observed["response"]}
            response_values: list[dict[str, Any]] = []
            for row in responses:
                if row["conversation_order"] is not None:
                    continue
                record = row["import_record"]
                position = (
                    int(record["position"])
                    if record is not None
                    else response_positions.get(row["response_id"])
                )
                if position is not None:
                    response_values.append({"_message_id": row["response_id"], "_position": int(position)})
            for table, key, values in (
                (_INPUTS, "input_id", input_values),
                (_RESPONSES, "response_id", response_values),
            ):
                if values:
                    await conn.execute(update(table).where(
                        table.c.session_id == session_id,
                        table.c[key] == bindparam("_message_id"),
                        table.c.conversation_order.is_(None),
                    ).values(conversation_order=bindparam("_position")), values)

        if connection is None:
            await transaction(write)
        else:
            await write(connection)
        if len(self._indexed_clean_sessions) >= 4096:
            self._indexed_clean_sessions.clear()
        self._indexed_clean_sessions.add(session_id)

    async def history_page(
        self, session_id: str, *, before: tuple[int, int, int, int] | None, limit: int,
        through_seq: int | None = None,
    ) -> dict[str, Any]:
        """One page in native conversation order, returned oldest first.

        Imported history keeps its declared source order before native output.
        Inputs not yet observed by the engine stay at the queued tail, ordered
        by acceptance sequence. Native positions share the output log's clock;
        receipt timestamps do not decide conversation order. ``through_seq``
        pins a paged read before later native observations.
        """
        await self._index_recorded_messages(session_id)

        def entry(table: Any, kind: int, imported: ColumnElement[bool]) -> Any:
            order = table.c.conversation_order
            observed = order.is_not(None)
            if through_seq is not None:
                observed = and_(observed, or_(imported, order <= through_seq * 2))
            return select(
                case((imported, 0), (observed, 1), else_=2).label("phase"),
                case((observed, order), else_=table.c.seq).label("position"),
                literal(kind).label("kind"),
                table.c.seq.label("seq"),
            ).where(table.c.session_id == session_id)

        entries = union_all(
            entry(_INPUTS, 0, _INPUTS.c.source == IMPORTED_SOURCE),
            entry(_RESPONSES, 1, _RESPONSES.c.origin == IMPORTED_ORIGIN),
        ).subquery("entries")
        position = tuple_(entries.c.phase, entries.c.position, entries.c.kind, entries.c.seq)
        query = select(entries)
        if before is not None:
            query = query.where(position < tuple_(*(literal(value) for value in before)))
        rows = await fetch_all(query.order_by(*(entries.c[key].desc() for key in ("phase", "position", "kind", "seq"))).limit(limit + 1))
        has_more = len(rows) > limit
        rows = list(reversed(rows[:limit]))
        input_seqs = [int(row["seq"]) for row in rows if row["kind"] == 0]
        response_seqs = [int(row["seq"]) for row in rows if row["kind"] == 1]
        if input_seqs and response_seqs:
            raw_inputs, raw_responses = await asyncio.gather(
                fetch_all(
                    select(_INPUTS)
                    .where(_INPUTS.c.session_id == session_id, _INPUTS.c.seq.in_(input_seqs))
                    .order_by(_INPUTS.c.seq)
                ),
                fetch_all(
                    select(_RESPONSES)
                    .where(_RESPONSES.c.session_id == session_id, _RESPONSES.c.seq.in_(response_seqs))
                    .order_by(_RESPONSES.c.seq)
                ),
            )
            inputs = _views(raw_inputs)
            responses = _views(raw_responses)
        else:
            inputs = (
                _views(
                    await fetch_all(
                        select(_INPUTS)
                        .where(_INPUTS.c.session_id == session_id, _INPUTS.c.seq.in_(input_seqs))
                        .order_by(_INPUTS.c.seq)
                    )
                )
                if input_seqs
                else []
            )
            responses = (
                _views(
                    await fetch_all(
                        select(_RESPONSES)
                        .where(_RESPONSES.c.session_id == session_id, _RESPONSES.c.seq.in_(response_seqs))
                        .order_by(_RESPONSES.c.seq)
                    )
                )
                if response_seqs
                else []
            )
        links = (
            await fetch_all(
                select(_RESPONSE_INPUTS.c.response_id, _RESPONSE_INPUTS.c.input_id).where(
                    _RESPONSE_INPUTS.c.session_id == session_id,
                    _RESPONSE_INPUTS.c.response_id.in_([r["response_id"] for r in responses]),
                )
            )
            if responses
            else []
        )
        oldest = rows[0] if rows else None
        return {
            "entries": [{"kind": "input" if r["kind"] == 0 else "response", "seq": int(r["seq"])} for r in rows],
            "inputs": inputs,
            "responses": responses,
            "links": links,
            "has_more": has_more,
            "before": tuple(int(oldest[key]) for key in ("phase", "position", "kind", "seq")) if has_more and oldest else None,
        }

    async def activity(self, session_id: str) -> dict[str, Any]:
        """What the session view shows about the runtime right now.

        The open responses, the open interactions, the last ended response, and
        the inputs the platform still holds or failed to hand over.
        """
        _seq, snapshot = await self._activity_snapshot(session_id, include_seq=False)
        return snapshot

    async def activity_snapshot(self, session_id: str) -> tuple[int, dict[str, Any]]:
        """Read the output sequence watermark and activity summary together."""
        return await self._activity_snapshot(session_id, include_seq=True)

    async def _activity_snapshot(
        self, session_id: str, *, include_seq: bool
    ) -> tuple[int, dict[str, Any]]:
        seq_col = (
            "COALESCE((SELECT max(seq) FROM session_output WHERE session_id = :sid), 0) AS output_seq,"
            if include_seq
            else "0 AS output_seq,"
        )
        pg_stmt = text(
            f"""
            SELECT
                {seq_col}
                COALESCE(
                    (
                        SELECT jsonb_agg(to_jsonb(r) ORDER BY r.seq)
                        FROM (
                            SELECT * FROM session_responses
                            WHERE session_id = :sid AND status <> 'ended'
                            ORDER BY seq
                        ) r
                    ),
                    '[]'::jsonb
                ) AS open_responses,
                (
                    SELECT to_jsonb(r)
                    FROM (
                        SELECT * FROM session_responses
                        WHERE session_id = :sid AND status = 'ended' AND origin <> :imported
                        ORDER BY seq DESC
                        LIMIT 1
                    ) r
                ) AS last_response,
                COALESCE(
                    (
                        SELECT jsonb_agg(to_jsonb(i) ORDER BY i.opened_at)
                        FROM (
                            SELECT * FROM session_interactions
                            WHERE session_id = :sid AND status = 'open'
                            ORDER BY opened_at
                        ) i
                    ),
                    '[]'::jsonb
                ) AS open_interactions,
                COALESCE(
                    (
                        SELECT jsonb_agg(to_jsonb(inp) ORDER BY inp.seq)
                        FROM (
                            SELECT * FROM session_inputs
                            WHERE session_id = :sid AND state IN ('pending', 'delivered')
                            ORDER BY seq
                        ) inp
                    ),
                    '[]'::jsonb
                ) AS held_inputs
            """
        )

        async def fetch_pg(conn: AsyncConnection) -> tuple[int, dict[str, Any]] | None:
            if conn.dialect.name != "postgresql":
                return None
            row = (
                await conn.execute(pg_stmt, {"sid": session_id, "imported": IMPORTED_ORIGIN})
            ).mappings().one()
            return int(row["output_seq"] or 0), {
                "open_responses": _normalize_pg_rows(row["open_responses"]),
                "last_response": _normalize_pg_row(row["last_response"]),
                "open_interactions": _normalize_pg_rows(row["open_interactions"]),
                "held_inputs": _normalize_pg_rows(row["held_inputs"]),
            }

        pg_result = await autocommit(fetch_pg)
        if pg_result is not None:
            return pg_result

        coros: list[Any] = [
            fetch_all(
                select(_RESPONSES)
                .where(_RESPONSES.c.session_id == session_id, _RESPONSES.c.status != "ended")
                .order_by(_RESPONSES.c.seq)
            ),
            fetch_one(
                select(_RESPONSES)
                .where(
                    _RESPONSES.c.session_id == session_id,
                    _RESPONSES.c.status == "ended",
                    _RESPONSES.c.origin != IMPORTED_ORIGIN,
                )
                .order_by(_RESPONSES.c.seq.desc())
                .limit(1)
            ),
            fetch_all(
                select(_INTERACTIONS)
                .where(_INTERACTIONS.c.session_id == session_id, _INTERACTIONS.c.status == "open")
                .order_by(_INTERACTIONS.c.opened_at)
            ),
            fetch_all(
                select(_INPUTS)
                .where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.state.in_(_OPEN_INPUT_STATES),
                )
                .order_by(_INPUTS.c.seq)
            ),
        ]
        if include_seq:
            coros.append(self.resume_point(session_id))
        results = await asyncio.gather(*coros)
        output_seq = int(results[4][0]) if include_seq else 0
        return output_seq, {
            "open_responses": _views(results[0]),
            "last_response": _view(results[1]),
            "open_interactions": _views(results[2]),
            "held_inputs": _views(results[3]),
        }

    async def open_response_ids(self, session_id: str) -> list[str]:
        rows = await fetch_all(
            select(_RESPONSES.c.response_id).where(
                _RESPONSES.c.session_id == session_id, _RESPONSES.c.status != "ended"
            )
        )
        return [str(row["response_id"]) for row in rows]

    async def open_interaction_ids(self, session_id: str) -> list[str]:
        rows = await fetch_all(
            select(_INTERACTIONS.c.interaction_id).where(
                _INTERACTIONS.c.session_id == session_id, _INTERACTIONS.c.status == "open"
            )
        )
        return [str(row["interaction_id"]) for row in rows]

    async def get_interaction(self, session_id: str, interaction_id: str) -> dict[str, Any] | None:
        return _view(
            await fetch_one(
                select(_INTERACTIONS).where(
                    _INTERACTIONS.c.session_id == session_id,
                    _INTERACTIONS.c.interaction_id == interaction_id,
                )
            )
        )

    async def get_response(self, session_id: str, response_id: str) -> dict[str, Any] | None:
        return _view(
            await fetch_one(
                select(_RESPONSES, response_status_time().label("status_at")).where(
                    _RESPONSES.c.session_id == session_id, _RESPONSES.c.response_id == response_id
                )
            )
        )

    async def response_for_input(self, session_id: str, input_id: str) -> dict[str, Any] | None:
        """The response that answers an input, once one has started."""
        return _view(
            await fetch_one(
                select(_RESPONSES)
                .join(
                    _RESPONSE_INPUTS,
                    and_(
                        _RESPONSE_INPUTS.c.session_id == _RESPONSES.c.session_id,
                        _RESPONSE_INPUTS.c.response_id == _RESPONSES.c.response_id,
                    ),
                )
                .where(_RESPONSE_INPUTS.c.session_id == session_id, _RESPONSE_INPUTS.c.input_id == input_id)
            )
        )

    async def get_inputs_by_ids(
        self, pairs: Sequence[tuple[str, str]]
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Batch fetch inputs keyed by ``(session_id, input_id)``."""
        distinct = list(dict.fromkeys((str(sid), str(iid)) for sid, iid in pairs if sid and iid))
        if not distinct:
            return {}
        rows = await fetch_all(
            select(_INPUTS).where(
                tuple_(_INPUTS.c.session_id, _INPUTS.c.input_id).in_(distinct)
            )
        )
        return {
            (str(row["session_id"]), str(row["input_id"])): _row(row)
            for row in rows
        }

    async def responses_by_input_ids(
        self, pairs: Sequence[tuple[str, str]]
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Batch fetch responses answering ``(session_id, input_id)`` pairs."""
        distinct = list(dict.fromkeys((str(sid), str(iid)) for sid, iid in pairs if sid and iid))
        if not distinct:
            return {}
        rows = await fetch_all(
            select(_RESPONSES, response_status_time().label("status_at"),
                   _RESPONSE_INPUTS.c.input_id.label("_matched_input_id"))
            .join(
                _RESPONSE_INPUTS,
                and_(
                    _RESPONSE_INPUTS.c.session_id == _RESPONSES.c.session_id,
                    _RESPONSE_INPUTS.c.response_id == _RESPONSES.c.response_id,
                ),
            )
            .where(
                tuple_(_RESPONSE_INPUTS.c.session_id, _RESPONSE_INPUTS.c.input_id).in_(distinct)
            )
        )
        result: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            matched_input_id = str(row.get("_matched_input_id") or "")
            cleaned = {
                key: (to_iso(value) if isinstance(value, datetime) else value)
                for key, value in row.items()
                if key != "_matched_input_id"
            }
            result[(str(cleaned["session_id"]), matched_input_id)] = cleaned
        return result

    async def response_client_message_ids(
        self, session_id: str, response_id: str
    ) -> list[str]:
        """Return distinct ``client_message_id`` values answered by one response."""
        rows = await fetch_all(
            select(_INPUTS.c.client_message_id)
            .join(
                _RESPONSE_INPUTS,
                and_(
                    _RESPONSE_INPUTS.c.session_id == _INPUTS.c.session_id,
                    _RESPONSE_INPUTS.c.input_id == _INPUTS.c.input_id,
                ),
            )
            .where(
                _RESPONSE_INPUTS.c.session_id == session_id,
                _RESPONSE_INPUTS.c.response_id == response_id,
            )
            .order_by(_INPUTS.c.seq.asc())
        )
        return list(
            dict.fromkeys(
                str(row.get("client_message_id") or "").strip()
                for row in rows
                if str(row.get("client_message_id") or "").strip()
            )
        )

    async def input_by_client_message_id(
        self, session_id: str, client_message_id: str
    ) -> dict[str, Any] | None:
        """The input a caller sent under its own id (an A2A task, an artifact's run)."""
        return _view(
            await fetch_one(
                select(_INPUTS).where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.client_message_id == client_message_id,
                )
            )
        )

    async def input_ids_by_client_message_ids(
        self, session_id: str, client_message_ids: Sequence[str]
    ) -> dict[str, str]:
        """Each caller id that names an input of the session, with that input's id."""
        if not client_message_ids:
            return {}
        rows = await fetch_all(
            select(_INPUTS.c.client_message_id, _INPUTS.c.input_id).where(
                _INPUTS.c.session_id == session_id,
                _INPUTS.c.client_message_id.in_(list(client_message_ids)),
            )
        )
        return {str(row["client_message_id"]): str(row["input_id"]) for row in rows}

    async def inputs_for_response(self, session_id: str, response_id: str) -> list[dict[str, Any]]:
        """The inputs a response answers, in acceptance order."""
        return _views(
            await fetch_all(
                select(_INPUTS)
                .join(
                    _RESPONSE_INPUTS,
                    and_(
                        _RESPONSE_INPUTS.c.session_id == _INPUTS.c.session_id,
                        _RESPONSE_INPUTS.c.input_id == _INPUTS.c.input_id,
                    ),
                )
                .where(
                    _RESPONSE_INPUTS.c.session_id == session_id,
                    _RESPONSE_INPUTS.c.response_id == response_id,
                )
                .order_by(_INPUTS.c.seq)
            )
        )

    async def response_ordinal(self, session_id: str, response_id: str) -> int | None:
        """Where a response stands among the conversation's own responses, 1 for the first.

        Responses count in the order they started; imported history is not the
        conversation's own and does not count. ``None`` when there is no such
        response.
        """
        started = (
            select(_RESPONSES.c.seq)
            .where(_RESPONSES.c.session_id == session_id, _RESPONSES.c.response_id == response_id)
            .scalar_subquery()
        )
        position = await fetch_value(
            select(func.count())
            .select_from(_RESPONSES)
            .where(
                _RESPONSES.c.session_id == session_id,
                _RESPONSES.c.origin != IMPORTED_ORIGIN,
                _RESPONSES.c.seq <= started,
            )
        )
        return int(position) if position else None

    async def open_interactions_for_response(
        self, session_id: str, response_id: str
    ) -> list[dict[str, Any]]:
        """The interactions a response is waiting on, oldest first."""
        return _views(
            await fetch_all(
                select(_INTERACTIONS)
                .where(
                    _INTERACTIONS.c.session_id == session_id,
                    _INTERACTIONS.c.response_id == response_id,
                    _INTERACTIONS.c.status == "open",
                )
                .order_by(_INTERACTIONS.c.opened_at, _INTERACTIONS.c.interaction_id)
            )
        )

    # -- imported history --------------------------------------------------

    async def imported_history(self, session_id: str) -> list[dict[str, Any]]:
        """The session's imported messages in the order they were imported.

        Each is ``{"role", "record"}``, ``record`` being what
        :meth:`import_history` stored.
        """
        inputs = await fetch_all(
            select(_INPUTS.c.import_record).where(
                _INPUTS.c.session_id == session_id, _INPUTS.c.source == IMPORTED_SOURCE
            )
        )
        replies = await fetch_all(
            select(_RESPONSES.c.import_record).where(
                _RESPONSES.c.session_id == session_id, _RESPONSES.c.origin == IMPORTED_ORIGIN
            )
        )
        rows = [{"role": "user", "record": row["import_record"]} for row in inputs]
        rows += [{"role": "assistant", "record": row["import_record"]} for row in replies]
        return sorted(rows, key=lambda row: int(row["record"]["position"]))

    async def import_history(self, session_id: str, entries: Sequence[HistoryEntry]) -> bool:
        """Store messages imported from another system's history, in one transaction.

        A user message becomes an ``imported`` input, never handed to a
        runtime; a reply becomes an ended response whose parts live in its
        ``import_record``. A reply answers the imported user message its
        ``parent_source_id`` names. Both keep the source's declared order and
        original timestamp. Returns ``False``, storing
        nothing, when the conversation already has a message of its own:
        history cannot be placed before messages it has ordered.
        """

        self._indexed_clean_sessions.discard(session_id)

        async def write(conn: AsyncConnection) -> bool:
            own_input = (
                select(_INPUTS.c.input_id)
                .where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.source.is_distinct_from(IMPORTED_SOURCE),
                )
                .exists()
            )
            own_response = (
                select(_RESPONSES.c.response_id)
                .where(_RESPONSES.c.session_id == session_id, _RESPONSES.c.origin != IMPORTED_ORIGIN)
                .exists()
            )
            if (await conn.execute(select(or_(own_input, own_response)))).scalar():
                return False
            imported_inputs = {
                str(row.import_record["source_id"]): str(row.input_id)
                for row in await conn.execute(
                    select(_INPUTS.c.input_id, _INPUTS.c.import_record).where(
                        _INPUTS.c.session_id == session_id, _INPUTS.c.source == IMPORTED_SOURCE
                    )
                )
            }
            input_rows: list[dict[str, Any]] = []
            response_rows: list[dict[str, Any]] = []
            response_input_rows: list[dict[str, Any]] = []
            response_by_input: dict[str, str] = {}
            for entry in entries:
                at = from_iso(entry.created_at)
                if entry.role == "user":
                    input_id = str(uuid.uuid4())
                    input_rows.append(
                        {
                            "input_id": input_id,
                            "session_id": session_id,
                            "client_message_id": f"{IMPORTED_SOURCE}:{entry.source_id}",
                            "source": IMPORTED_SOURCE,
                            "state": IMPORTED_STATE,
                            "content": entry.content,
                            "content_blocks": entry.content_blocks,
                            "import_record": entry.record,
                            "conversation_order": int(entry.record["position"]),
                            "created_at": at,
                        }
                    )
                    imported_inputs[entry.source_id] = input_id
                    continue
                response_id = f"{IMPORTED_ORIGIN}:{entry.source_id}"
                response_rows.append(
                    {
                        "session_id": session_id,
                        "response_id": response_id,
                        "origin": IMPORTED_ORIGIN,
                        "status": "ended",
                        "outcome": entry.outcome,
                        "import_record": entry.record,
                        "conversation_order": int(entry.record["position"]),
                        "started_at": at,
                        "ended_at": at,
                    }
                )
                parent_input = imported_inputs.get(str(entry.parent_source_id or ""))
                if parent_input is not None:
                    response_input_rows.append(
                        {"session_id": session_id, "response_id": response_id, "input_id": parent_input}
                    )
                    response_by_input[parent_input] = response_id
            if input_rows:
                await conn.execute(insert(_INPUTS), input_rows)
            if response_rows:
                await conn.execute(insert(_RESPONSES), response_rows)
            if response_input_rows:
                await conn.execute(insert(_RESPONSE_INPUTS), response_input_rows)
            if response_by_input:
                await conn.execute(
                    update(_INPUTS)
                    .where(_INPUTS.c.input_id.in_(list(response_by_input)))
                    .values(
                        response_id=case(response_by_input, value=_INPUTS.c.input_id)
                    )
                )
            return True

        return await transaction(write)


def _accepting(owner_user_id: str | None) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = [
        _SESSIONS.c.deleted.is_(False),
        _SESSIONS.c.state.notin_((SessionState.TERMINATED.value, SessionState.DELETED.value)),
        func.coalesce(_SESSIONS.c.recovery_reason, "") != RUNTIME_PROTOCOL_INCOMPATIBLE,
        # A deleted Agent's conversations keep their history and take nothing new.
        ~exists().where(_AGENTS.c.agent_id == _SESSIONS.c.agent_id, _AGENTS.c.state != "ACTIVE"),
    ]
    if owner_user_id is not None:
        conditions.append(_SESSIONS.c.user_id == owner_user_id)
    return conditions


def _reader_protocol_eligible() -> ColumnElement[bool]:
    """Blocked readers need an operator; ended sessions still drain their held inputs."""
    return or_(
        _SESSIONS.c.deleted.is_(True),
        _SESSIONS.c.archived_at.is_not(None),
        _SESSIONS.c.state.in_((SessionState.TERMINATED.value, SessionState.DELETED.value)),
        func.coalesce(_SESSIONS.c.recovery_reason, "") != RUNTIME_PROTOCOL_INCOMPATIBLE,
    )


def _holds(lease: ReaderLease) -> list[ColumnElement[bool]]:
    return [
        _READERS.c.session_id == lease.session_id,
        _READERS.c.owner == lease.owner,
        _READERS.c.generation == lease.generation,
    ]


def _current_output_order_subquery(session_id_expr: Any) -> Any:
    return (
        select(func.coalesce(func.max(_OUTPUT.c.seq), 0) * 2)
        .where(_OUTPUT.c.session_id == session_id_expr)
        .scalar_subquery()
    )


async def _anchor_terminal_inputs(
    conn: AsyncConnection,
    session_id: str,
    input_ids: Sequence[str],
    *,
    terminal_state: str,
    positioned_inputs: set[str] | None,
) -> None:
    unpositioned = [
        input_id
        for input_id in input_ids
        if positioned_inputs is None or input_id not in positioned_inputs
    ]
    if not unpositioned:
        return
    await conn.execute(
        update(_INPUTS)
        .where(
            _INPUTS.c.session_id == session_id,
            _INPUTS.c.input_id.in_(unpositioned),
            _INPUTS.c.state == terminal_state,
            _INPUTS.c.conversation_order.is_(None),
        )
        .values(conversation_order=_current_output_order_subquery(session_id))
    )


async def _apply(
    conn: AsyncConnection,
    session_id: str,
    fact: Fact,
    *,
    closed_interactions: dict[str, tuple[str, dict[str, Any], str, Any]] | None = None,
    positioned_inputs: set[str] | None = None,
) -> int | None:
    if isinstance(fact, ResponseStart):
        await conn.execute(insert_if_absent_primary_key(
            conn, _RESPONSES,
            {"session_id": session_id, "response_id": fact.response_id,
             "origin": fact.origin, "status": "running"},
        ))
        if fact.input_ids:
            await conn.execute(insert_if_absent_primary_key(
                conn, _RESPONSE_INPUTS,
                [{"session_id": session_id, "response_id": fact.response_id, "input_id": input_id}
                 for input_id in fact.input_ids],
            ))
            await conn.execute(
                update(_INPUTS)
                .where(_INPUTS.c.session_id == session_id, _INPUTS.c.input_id.in_(list(fact.input_ids)))
                .values(response_id=fact.response_id)
            )
    elif isinstance(fact, MessagePosition):
        table = _INPUTS if fact.kind == "input" else _RESPONSES
        identity = table.c.input_id if fact.kind == "input" else table.c.response_id
        order = fact.output_seq * 2
        res = await conn.execute(
            update(table)
            .where(
                table.c.session_id == session_id,
                identity == fact.message_id,
                table.c.conversation_order.is_(None),
            )
            .values(conversation_order=order)
        )
        return order if res.rowcount > 0 else None
    elif isinstance(fact, ResponseEnd):
        await conn.execute(
            update(_RESPONSES)
            .where(
                _RESPONSES.c.session_id == session_id,
                _RESPONSES.c.response_id == fact.response_id,
                _RESPONSES.c.status != "ended",
            )
            .values(
                status="ended",
                outcome=fact.outcome,
                native_reason=fact.native_reason,
                usage=fact.usage,
                error=fact.error,
                diagnostic=fact.diagnostic,
                ended_at=func.now(),
            )
        )
        await conn.execute(
            update(_INTERACTIONS)
            .where(
                _INTERACTIONS.c.session_id == session_id,
                _INTERACTIONS.c.response_id == fact.response_id,
                _INTERACTIONS.c.status == "open",
            )
            .values(status="withdrawn", closed_at=func.now())
        )
    elif isinstance(fact, InteractionOpen):
        await conn.execute(insert_if_absent_primary_key(
            conn, _INTERACTIONS,
            {"session_id": session_id, "interaction_id": fact.interaction_id,
             "response_id": fact.response_id, "contract": fact.contract, "status": "open"},
        ))
        await conn.execute(
            update(_RESPONSES)
            .where(
                _RESPONSES.c.session_id == session_id,
                _RESPONSES.c.response_id == fact.response_id,
                _RESPONSES.c.status == "running",
            )
            .values(status="waiting")
        )
    elif isinstance(fact, InteractionClose):
        closing = [
            _INTERACTIONS.c.session_id == session_id,
            _INTERACTIONS.c.interaction_id == fact.interaction_id,
            _INTERACTIONS.c.status == "open",
        ]
        closed_response_id: Any | None = None
        if conn.dialect.update_returning:
            upd_row = (
                await conn.execute(
                    update(_INTERACTIONS)
                    .where(*closing)
                    .values(status=fact.status, closed_at=func.now())
                    .returning(
                        _INTERACTIONS.c.response_id,
                        _INTERACTIONS.c.contract,
                        _INTERACTIONS.c.status,
                        _INTERACTIONS.c.answer,
                    )
                )
            ).mappings().first()
            if upd_row is not None:
                closed_response_id = upd_row["response_id"]
                if closed_interactions is not None:
                    closed_interactions[fact.interaction_id] = (
                        str(upd_row["response_id"]),
                        upd_row["contract"],
                        upd_row["status"],
                        upd_row["answer"],
                    )
        else:
            closed = (await conn.execute(
                select(_INTERACTIONS.c.response_id).where(*closing).with_for_update()
            )).first()
            if closed is not None:
                await conn.execute(
                    update(_INTERACTIONS).where(*closing)
                    .values(status=fact.status, closed_at=func.now())
                )
                closed_response_id = closed.response_id
        if closed_response_id is not None:
            still_open = (
                select(_INTERACTIONS.c.interaction_id)
                .where(
                    _INTERACTIONS.c.session_id == session_id,
                    _INTERACTIONS.c.response_id == closed_response_id,
                    _INTERACTIONS.c.status == "open",
                )
                .exists()
            )
            await conn.execute(
                update(_RESPONSES)
                .where(
                    _RESPONSES.c.session_id == session_id,
                    _RESPONSES.c.response_id == closed_response_id,
                    _RESPONSES.c.status == "waiting",
                    ~still_open,
                )
                .values(status="running")
            )
    elif isinstance(fact, InputsAdmitted):
        if fact.input_ids:
            await conn.execute(
                update(_INPUTS)
                .where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.input_id.in_(list(fact.input_ids)),
                    _INPUTS.c.state.in_(_OPEN_INPUT_STATES),
                )
                .values(state="admitted", admitted_at=func.now())
            )
    elif isinstance(fact, InputsFailed):
        if fact.input_ids:
            input_ids = list(fact.input_ids)
            await conn.execute(
                update(_INPUTS)
                .where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.input_id.in_(input_ids),
                    _INPUTS.c.state.in_(_OPEN_INPUT_STATES),
                )
                .values(state="failed", failure=fact.failure)
            )
            await _anchor_terminal_inputs(
                conn,
                session_id,
                input_ids,
                terminal_state="failed",
                positioned_inputs=positioned_inputs,
            )
    elif isinstance(fact, InputsCancelled):
        if fact.input_ids:
            input_ids = list(fact.input_ids)
            # Only inputs no response has taken: a response that started
            # answers what it took, and its own end says how it ended.
            await conn.execute(
                update(_INPUTS)
                .where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.input_id.in_(input_ids),
                    _INPUTS.c.state.in_(_UNANSWERED_INPUT_STATES),
                    _INPUTS.c.response_id.is_(None),
                )
                .values(state="cancelled", failure=fact.failure)
            )
            await _anchor_terminal_inputs(
                conn,
                session_id,
                input_ids,
                terminal_state="cancelled",
                positioned_inputs=positioned_inputs,
            )
    else:  # pragma: no cover - the union is closed
        raise TypeError(f"unknown fact {fact!r}")
