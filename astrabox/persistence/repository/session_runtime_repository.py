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
    tuple_,
    union_all,
    update,
)
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.common.utils.errors import APIError
from astrabox.config.settings import get_settings, validate_environment_name
from astrabox.core.model import SessionState
from astrabox.core.service.orchestrator.engine.interaction_contract import public_interaction_view
from astrabox.core.service.orchestrator.engine.runtime import RUNTIME_PROTOCOL_INCOMPATIBLE
from astrabox.persistence.sql import (
    execute,
    fetch_all,
    fetch_one,
    fetch_value,
    from_iso,
    to_iso,
    transaction,
)
from astrabox.persistence.provider import get_persistence
from astrabox.persistence.sql.statements import (
    TimestampAfter, insert_if_absent, insert_if_absent_primary_key,
)
from astrabox.seams.persistence_coordination import SessionNotice
from astrabox.persistence.sql.models.agents import Agent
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


def _row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: (to_iso(value) if isinstance(value, datetime) else value) for key, value in row.items()}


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

    # -- inputs ------------------------------------------------------------

    async def accept_input(
        self,
        *,
        session_id: str,
        input_id: str,
        client_message_id: str,
        content: str,
        content_blocks: list[dict[str, Any]] | None,
        owner_user_id: str | None,
        author_user_id: str | None,
        source: str | None,
        attachments: Sequence[tuple[str, str]] = (),
        attachment_owner: str | None = None,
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
            eligible = select(_SESSIONS.c.session_id).where(
                _SESSIONS.c.session_id == session_id, *_accepting(owner_user_id),
            ).exists()
            if not await insert_if_absent(
                conn, _INPUTS,
                {"input_id": input_id, "session_id": session_id,
                 "client_message_id": client_message_id, "author_user_id": author_user_id,
                 "source": source, "content": content, "content_blocks": content_blocks},
                index_columns=["session_id", "client_message_id"], where=eligible,
            ):
                return None
            now = datetime.now(timezone.utc)
            for ordinal, (attachment_id, kind) in enumerate(attachments):
                bound = await conn.execute(update(_ATTACHMENTS).where(
                    _ATTACHMENTS.c.attachment_id == attachment_id, _ATTACHMENTS.c.session_id.is_(None),
                    _ATTACHMENTS.c.owner_user_id == attachment_owner, _ATTACHMENTS.c.expires_at > now,
                ).values(session_id=session_id, input_id=input_id, ordinal=ordinal, kind=kind, expires_at=None))
                if bound.rowcount != 1:
                    raise APIError(
                        code="INPUT_ATTACHMENT_UNAVAILABLE", status_code=409,
                        message="An attachment expired or was already sent; upload it again",
                    )
            await conn.execute(
                update(_SESSIONS).where(_SESSIONS.c.session_id == session_id)
                .values(updated_at=func.now(), last_user_activity_at=func.now())
            )
            row = (await conn.execute(
                select(_INPUTS).where(_INPUTS.c.input_id == input_id)
            )).mappings().one()
            await get_persistence().coordination.notify(
                conn, SessionNotice(session_id=session_id, kind="input", seq=0),
            )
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
            .values(state="failed", failure=failure)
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
        self, session_id: str, interaction_id: str, *, answer: dict[str, Any], answered_by: str
    ) -> bool:
        """Store a person's answer to an open interaction for the reader to hand over.

        ``False`` when the interaction is not open or already has an answer.
        """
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
            await conn.execute(
                update(_SESSIONS).where(_SESSIONS.c.session_id == session_id)
                .values(last_user_activity_at=func.now())
            )
            await get_persistence().coordination.notify(
                conn, SessionNotice(session_id=session_id, kind="answer", seq=0),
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
        self, session_id: str, *, kind: str, target: str | None, requested_by: str | None
    ) -> str | None:
        """Record a control for the session's live reader; ``None`` when no reader is live.

        Without a live reader nothing is running, so there is nothing to steer.
        """
        control_id = str(uuid.uuid4())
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
            await get_persistence().coordination.notify(
                conn, SessionNotice(session_id=session_id, kind="control", seq=0),
            )
            return control_id

        return await transaction(write)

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
        ready = and_(
            _SESSIONS.c.deleted.is_(False),
            _SESSIONS.c.state == SessionState.READY.value,
            or_(runtime_live, inputs_waiting),
        )
        # An ended conversation still holding inputs needs a reader to fail them.
        ended_holding = and_(
            _SESSIONS.c.state.in_((SessionState.TERMINATED.value, SessionState.DELETED.value)),
            select(_INPUTS.c.input_id)
            .where(_INPUTS.c.session_id == _SESSIONS.c.session_id, _INPUTS.c.state.in_(_OPEN_INPUT_STATES))
            .exists(),
        )
        rows = await fetch_all(
            select(_SESSIONS.c.session_id)
            .where(
                _SESSIONS.c.environment_name == self.environment_name,
                _reader_protocol_eligible(),
                ~reader_live, ~_WORKSPACE_OWN, or_(ready, responses_open, ended_holding),
            )
            .limit(limit)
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

        async def write(conn: AsyncConnection) -> bool:
            held = await conn.execute(
                update(_READERS)
                .where(*_holds(lease))
                .values(expires_at=TimestampAfter(func.now(), ttl_s))
            )
            if held.rowcount == 0:
                return False
            sid = lease.session_id
            if any(isinstance(fact, MessagePosition) for fact in batch.facts):
                # A replay must retain an older native position even when its
                # materialized column did not exist when the output was stored.
                await self._index_recorded_messages(sid, connection=conn)
            assigned_orders: dict[tuple[str, str], int] = {}
            for fact in batch.facts:
                assigned = await _apply(conn, sid, fact)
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
                row = (await conn.execute(select(_INTERACTIONS).where(
                    _INTERACTIONS.c.session_id == sid,
                    _INTERACTIONS.c.interaction_id == fact.interaction_id,
                ))).mappings().one()
                data = public_interaction_view({
                    **row["contract"], "status": row["status"], "answer": row["answer"],
                })
                output[fact.output_seq] = OutputPart(
                    fact.output_seq, str(row["response_id"]),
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
                if batch.output or batch.facts or batch.status is not None:
                    # Subscribers in other processes re-read when this commits:
                    # followers read the log through ``seq``; a batch of facts
                    # alone (an interaction closed, a status changed) carries 0.
                    last = max((part.seq for part in batch.output), default=0)
                    if (await conn.execute(statement)).rowcount > 0:
                        await get_persistence().coordination.notify(
                            conn, SessionNotice(session_id=sid, kind="output", seq=last),
                        )
                else:
                    await conn.execute(statement)
                if batch.protocol_error is not None:
                    await get_persistence().coordination.notify(
                        conn, SessionNotice(session_id=sid, kind="session", seq=0),
                    )
            return True

        if not batch:
            return await self.renew_reader(lease, ttl_s=ttl_s)
        return await transaction(write)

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
        response_body = select(_OUTPUT.c.seq).where(
            _OUTPUT.c.session_id == _RESPONSES.c.session_id,
            _OUTPUT.c.response_id == _RESPONSES.c.response_id,
            native_content,
        ).exists()
        missing_input = select(_INPUTS.c.input_id).where(
            _INPUTS.c.session_id == session_id, _INPUTS.c.conversation_order.is_(None),
            or_(_INPUTS.c.source == IMPORTED_SOURCE, input_marker, input_boundary),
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
                _INPUTS.c.input_id, _INPUTS.c.conversation_order, _INPUTS.c.import_record,
            ).where(_INPUTS.c.session_id == session_id))).mappings().all()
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
            for table, key, rows, positions in (
                (_INPUTS, "input_id", inputs, {**anchors, **consumed, **observed["input"]}),
                (_RESPONSES, "response_id", responses, {**bodies, **observed["response"]}),
            ):
                values = []
                for row in rows:
                    if row["conversation_order"] is not None:
                        continue
                    record = row["import_record"]
                    position = int(record["position"]) if record is not None else positions.get(row[key])
                    if position is not None:
                        values.append({"_message_id": row[key], "_position": int(position)})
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
        open_responses = _views(
            await fetch_all(
                select(_RESPONSES)
                .where(_RESPONSES.c.session_id == session_id, _RESPONSES.c.status != "ended")
                .order_by(_RESPONSES.c.seq)
            )
        )
        last_ended = _view(
            await fetch_one(
                select(_RESPONSES)
                .where(
                    _RESPONSES.c.session_id == session_id,
                    _RESPONSES.c.status == "ended",
                    _RESPONSES.c.origin != IMPORTED_ORIGIN,
                )
                .order_by(_RESPONSES.c.seq.desc())
                .limit(1)
            )
        )
        interactions = _views(
            await fetch_all(
                select(_INTERACTIONS)
                .where(_INTERACTIONS.c.session_id == session_id, _INTERACTIONS.c.status == "open")
                .order_by(_INTERACTIONS.c.opened_at)
            )
        )
        held_inputs = _views(
            await fetch_all(
                select(_INPUTS)
                .where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.state.in_(_OPEN_INPUT_STATES),
                )
                .order_by(_INPUTS.c.seq)
            )
        )
        return {
            "open_responses": open_responses,
            "last_response": last_ended,
            "open_interactions": interactions,
            "held_inputs": held_inputs,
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
                select(_RESPONSES).where(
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
                .order_by(_INTERACTIONS.c.opened_at)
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
            for entry in entries:
                at = from_iso(entry.created_at)
                if entry.role == "user":
                    input_id = str(uuid.uuid4())
                    await conn.execute(
                        insert(_INPUTS).values(
                            input_id=input_id,
                            session_id=session_id,
                            client_message_id=f"{IMPORTED_SOURCE}:{entry.source_id}",
                            source=IMPORTED_SOURCE,
                            state=IMPORTED_STATE,
                            content=entry.content,
                            content_blocks=entry.content_blocks,
                            import_record=entry.record,
                            conversation_order=int(entry.record["position"]),
                            created_at=at,
                        )
                    )
                    imported_inputs[entry.source_id] = input_id
                    continue
                response_id = f"{IMPORTED_ORIGIN}:{entry.source_id}"
                await conn.execute(
                    insert(_RESPONSES).values(
                        session_id=session_id,
                        response_id=response_id,
                        origin=IMPORTED_ORIGIN,
                        status="ended",
                        outcome=entry.outcome,
                        import_record=entry.record,
                        conversation_order=int(entry.record["position"]),
                        started_at=at,
                        ended_at=at,
                    )
                )
                parent_input = imported_inputs.get(str(entry.parent_source_id or ""))
                if parent_input is not None:
                    await conn.execute(
                        insert(_RESPONSE_INPUTS).values(
                            session_id=session_id, response_id=response_id, input_id=parent_input
                        )
                    )
                    await conn.execute(
                        update(_INPUTS)
                        .where(_INPUTS.c.input_id == parent_input)
                        .values(response_id=response_id)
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


async def _apply(conn: AsyncConnection, session_id: str, fact: Fact) -> int | None:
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
        closed = (await conn.execute(
            select(_INTERACTIONS.c.response_id).where(*closing).with_for_update()
        )).first()
        if closed is not None:
            await conn.execute(
                update(_INTERACTIONS).where(*closing)
                .values(status=fact.status, closed_at=func.now())
            )
            still_open = (
                select(_INTERACTIONS.c.interaction_id)
                .where(
                    _INTERACTIONS.c.session_id == session_id,
                    _INTERACTIONS.c.response_id == closed.response_id,
                    _INTERACTIONS.c.status == "open",
                )
                .exists()
            )
            await conn.execute(
                update(_RESPONSES)
                .where(
                    _RESPONSES.c.session_id == session_id,
                    _RESPONSES.c.response_id == closed.response_id,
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
            await conn.execute(
                update(_INPUTS)
                .where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.input_id.in_(list(fact.input_ids)),
                    _INPUTS.c.state.in_(_OPEN_INPUT_STATES),
                )
                .values(state="failed", failure=fact.failure)
            )
    elif isinstance(fact, InputsCancelled):
        if fact.input_ids:
            # Only inputs no response has taken: a response that started
            # answers what it took, and its own end says how it ended.
            await conn.execute(
                update(_INPUTS)
                .where(
                    _INPUTS.c.session_id == session_id,
                    _INPUTS.c.input_id.in_(list(fact.input_ids)),
                    _INPUTS.c.state.in_(_UNANSWERED_INPUT_STATES),
                    _INPUTS.c.response_id.is_(None),
                )
                .values(state="cancelled", failure=fact.failure)
            )
    else:  # pragma: no cover - the union is closed
        raise TypeError(f"unknown fact {fact!r}")
