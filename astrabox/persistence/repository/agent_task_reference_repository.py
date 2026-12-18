"""A2A tasks: every message of a caller's conversations with an Agent.

A task is one Session input. A message sent through A2A also has a
reservation here, which keeps its messageId, request and sender; the
reservation's id is then the task's id, and the input's id otherwise.
Execution remains in the Session journal.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, func, literal, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql import ColumnElement

from astrabox.persistence.repository.session_runtime_repository import response_status_time
from astrabox.persistence.sql import autocommit, execute, fetch_all, fetch_one, fetch_value, to_iso, transaction
from astrabox.persistence.sql.models.platform import AgentTaskReference
from astrabox.persistence.sql.models.sessions import (
    Session, SessionInput, SessionInteraction, SessionOutput, SessionResponse,
)
from astrabox.persistence.sql.statements import insert_if_absent

_REFERENCES = AgentTaskReference.__table__
_SESSIONS = Session.__table__
_INPUTS = SessionInput.__table__
_RESPONSES = SessionResponse.__table__
_OUTPUT = SessionOutput.__table__
_INTERACTIONS = SessionInteraction.__table__
_INPUT_KEY = and_(
    _INPUTS.c.session_id == _REFERENCES.c.session_id,
    _INPUTS.c.client_message_id == _REFERENCES.c.reference_id,
)
#: The A2A reservation an input was sent under, when it came through A2A.
_SENT_UNDER = and_(_INPUT_KEY, _REFERENCES.c.kind == "task")
#: A task's id: its A2A reservation's id, or the input's own id when the
#: message came from the console, the REST API or the CLI.
_TASK_ID = func.coalesce(_REFERENCES.c.reference_id, _INPUTS.c.input_id)
_ANSWER = and_(
    _RESPONSES.c.session_id == _INPUTS.c.session_id,
    _RESPONSES.c.response_id == _INPUTS.c.response_id,
)
_TASKS = (
    _INPUTS.join(_SESSIONS, _SESSIONS.c.session_id == _INPUTS.c.session_id)
    .outerjoin(_REFERENCES, _SENT_UNDER)
    .outerjoin(_RESPONSES, _ANSWER)
)
_STATUS_AT = func.coalesce(response_status_time(), _INPUTS.c.created_at)
_TASK_COLUMNS = (
    _TASK_ID.label("id"),
    _INPUTS.c.input_id,
    _INPUTS.c.session_id,
    _SESSIONS.c.agent_id,
    _INPUTS.c.client_message_id,
    _INPUTS.c.created_at,
    _REFERENCES.c.message_id,
    _REFERENCES.c.context_id,
    _REFERENCES.c.request_data,
    _REFERENCES.c.origin,
)
_FALLBACK = object()

#: The columns a reservation may set; the rest belong to the store.
_RESERVED_FIELDS = (
    "reference_id",
    "kind",
    "agent_id",
    "user_id",
    "org_id",
    "context_id",
    "message_id",
    "task_id",
    "fingerprint",
    "origin",
    "request_data",
)


def _view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {**row, "created_at": to_iso(row["created_at"])}


def _task_state() -> ColumnElement[str]:
    """Filter on the same lifecycle facts as AgentA2AService._task before paging."""
    from astrabox.core.service.orchestrator.agent.a2a_task_outcome import REJECTED, TASK_OUTCOME_CARD
    from astrabox.core.service.orchestrator.engine.interaction_contract import PRESENTATION_TOOL_APPROVAL
    from astrabox.core.service.orchestrator.tool_cards import CARD_PART_TYPE

    reported = (
        select(_OUTPUT.c.part["data"]["state"].as_string())
        .where(
            _OUTPUT.c.session_id == _RESPONSES.c.session_id,
            _OUTPUT.c.response_id == _RESPONSES.c.response_id,
            _OUTPUT.c.part["type"].as_string() == CARD_PART_TYPE,
            _OUTPUT.c.part["data"]["kind"].as_string() == TASK_OUTCOME_CARD,
        )
        .order_by(_OUTPUT.c.seq.desc()).limit(1).correlate(_RESPONSES).scalar_subquery()
    )
    presentation = (
        select(_INTERACTIONS.c.contract["presentation"].as_string())
        .where(
            _INTERACTIONS.c.session_id == _RESPONSES.c.session_id,
            _INTERACTIONS.c.response_id == _RESPONSES.c.response_id,
            _INTERACTIONS.c.status == "open",
        )
        .order_by(_INTERACTIONS.c.opened_at, _INTERACTIONS.c.interaction_id)
        .limit(1).correlate(_RESPONSES).scalar_subquery()
    )
    return case(
        (_RESPONSES.c.status == "ended", case(
            (_RESPONSES.c.outcome == "completed", case(
                (reported == REJECTED, REJECTED), else_="TASK_STATE_COMPLETED",
            )),
            (_RESPONSES.c.outcome == "cancelled", "TASK_STATE_CANCELED"),
            else_="TASK_STATE_FAILED",
        )),
        (_RESPONSES.c.status == "waiting", case(
            (presentation == PRESENTATION_TOOL_APPROVAL, "TASK_STATE_AUTH_REQUIRED"),
            (presentation.is_not(None), "TASK_STATE_INPUT_REQUIRED"),
            else_="TASK_STATE_WORKING",
        )),
        (_RESPONSES.c.response_id.is_not(None), "TASK_STATE_WORKING"),
        (_INPUTS.c.state == "cancelled", "TASK_STATE_CANCELED"),
        (_INPUTS.c.state == "failed", "TASK_STATE_FAILED"),
        else_="TASK_STATE_SUBMITTED",
    )


def _conversations_of(*, user_id: str, org_id: str, agent_id: str = "") -> list[ColumnElement[bool]]:
    """The caller's live conversations with Agents (one Agent's, when named)."""
    conditions = [
        _SESSIONS.c.user_id == user_id,
        _SESSIONS.c.org_id == org_id,
        _SESSIONS.c.session_kind == "agent_chat",
        _SESSIONS.c.deleted.is_(False),
    ]
    if agent_id:
        conditions.append(_SESSIONS.c.agent_id == agent_id)
    return conditions


def _tasks_of(
    *, user_id: str, org_id: str, agent_id: str, session_ids: list[str] | None = None,
    status: str = "", since: datetime | None = None,
) -> list[ColumnElement[bool]]:
    conditions = [
        *_conversations_of(user_id=user_id, org_id=org_id, agent_id=agent_id),
        # An imported message was never handed to the Agent.
        _INPUTS.c.state != "imported",
    ]
    if session_ids is not None:
        conditions.append(_INPUTS.c.session_id.in_(session_ids))
    if status:
        conditions.append(_task_state() == status)
    if since is not None:
        conditions.append(_STATUS_AT >= since)
    return conditions


def _task_view(row: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """One task row: an input of the caller's conversation and, if sent through A2A, its reservation."""
    return {
        **row,
        # The console's own message id stands for the A2A messageId.
        "message_id": row["message_id"] or row["client_message_id"],
        "created_at": to_iso(row["created_at"]),
        **fields,
    }


class AgentTaskReferenceRepository:
    async def reserve(self, reference: dict[str, Any]) -> dict[str, Any]:
        """Store ``reference`` unless its id is taken; the stored row either way.

        The id is deterministic, so the caller compares the returned row with
        its request to tell a retry from a different request reusing the id.
        """
        values = {key: reference[key] for key in _RESERVED_FIELDS if key in reference}

        async def _pg_reserve(conn: AsyncConnection) -> dict[str, Any] | None | object:
            if not conn.dialect.insert_returning:
                return _FALLBACK
            row = (
                await conn.execute(
                    pg_insert(_REFERENCES)
                    .values(**values)
                    .on_conflict_do_nothing(index_elements=["reference_id"])
                    .returning(*_REFERENCES.c)
                )
            ).mappings().first()
            return dict(row) if row is not None else None

        async def reserve(conn: AsyncConnection) -> dict[str, Any] | None:
            await insert_if_absent(conn, _REFERENCES, values, index_columns=["reference_id"])
            # Read-only confirmation must not upgrade a duplicate's shared lock.
            result = await conn.execute(
                select(_REFERENCES)
                .where(_REFERENCES.c.reference_id == values["reference_id"])
                .with_for_update(read=True)
            )
            row = result.mappings().first()
            return dict(row) if row is not None else None

        fast = await autocommit(_pg_reserve)
        if fast is not _FALLBACK:
            row_dict = fast if fast is not None else await fetch_one(
                select(_REFERENCES).where(_REFERENCES.c.reference_id == values["reference_id"])
            )
            stored = _view(row_dict)  # type: ignore[arg-type]
        else:
            stored = _view(await transaction(reserve))
        if stored is None:
            raise RuntimeError("reserved Agent task reference is missing")
        return stored

    async def get(self, reference_id: str) -> dict[str, Any] | None:
        return _view(
            await fetch_one(
                select(_REFERENCES).where(_REFERENCES.c.reference_id == reference_id)
            )
        )

    async def bind_session(self, reference_id: str, session_id: str) -> None:
        """Bind the reference to ``session_id``; the first binding wins.

        Raises ``RuntimeError`` when the reference is bound to another
        conversation, or does not exist.
        """
        bound = await execute(
            update(_REFERENCES)
            .where(
                _REFERENCES.c.reference_id == reference_id,
                or_(
                    _REFERENCES.c.session_id.is_(None),
                    _REFERENCES.c.session_id == session_id,
                ),
            )
            .values(session_id=session_id)
        )
        if bound != 1:
            raise RuntimeError("Agent task reference has conflicting Session bindings")

    async def session_contexts(
        self, *, user_id: str, org_id: str, session_ids: list[str],
    ) -> dict[str, str]:
        """Each conversation's A2A context id: the one a client named it by, else its own id.

        A client that sends to a new context gets a conversation bound to that
        context; every other conversation is addressed by its Session id.
        """
        ids = list(dict.fromkeys(session_ids))
        contexts = dict(zip(ids, ids, strict=True))
        if ids:
            rows = await fetch_all(
                select(_REFERENCES.c.session_id, _REFERENCES.c.context_id)
                .where(
                    _REFERENCES.c.session_id.in_(ids),
                    _REFERENCES.c.kind == "context",
                    _REFERENCES.c.user_id == user_id,
                    _REFERENCES.c.org_id == org_id,
                )
                # The newest binding wins.
                .order_by(_REFERENCES.c.created_at, _REFERENCES.c.reference_id)
            )
            contexts.update({str(row["session_id"]): str(row["context_id"]) for row in rows})
        return contexts

    async def tasks(
        self, *, user_id: str, org_id: str, task_ids: list[str], agent_id: str = "",
    ) -> dict[str, dict[str, Any]]:
        """The caller's tasks among ``task_ids``, by id, with their context ids.

        An A2A task is found from its reservation even before its message
        reaches the conversation; it then has no ``input_id``.
        """
        ids = list(dict.fromkeys(task_id for task_id in task_ids if task_id))
        if not ids:
            return {}
        reserved = (
            select(
                _REFERENCES.c.reference_id.label("id"), _INPUTS.c.input_id, _REFERENCES.c.session_id,
                _SESSIONS.c.agent_id, _INPUTS.c.client_message_id,
                _REFERENCES.c.created_at, _REFERENCES.c.message_id, _REFERENCES.c.context_id,
                _REFERENCES.c.request_data, _REFERENCES.c.origin,
            )
            .select_from(
                _REFERENCES.join(_SESSIONS, _SESSIONS.c.session_id == _REFERENCES.c.session_id)
                .outerjoin(_INPUTS, _INPUT_KEY)
            )
            .where(
                _REFERENCES.c.reference_id.in_(ids),
                _REFERENCES.c.kind == "task",
                _REFERENCES.c.user_id == user_id,
                _REFERENCES.c.org_id == org_id,
                *_conversations_of(user_id=user_id, org_id=org_id, agent_id=agent_id),
            )
        )
        sent_directly = (
            select(*_TASK_COLUMNS)
            .select_from(_INPUTS.join(_SESSIONS, _SESSIONS.c.session_id == _INPUTS.c.session_id)
                         .outerjoin(_REFERENCES, _SENT_UNDER))
            .where(
                _INPUTS.c.input_id.in_(ids),
                # An input sent through A2A is known by its reservation's id only.
                _REFERENCES.c.reference_id.is_(None),
                *_tasks_of(user_id=user_id, org_id=org_id, agent_id=agent_id),
            )
        )
        found = [*await fetch_all(reserved), *await fetch_all(sent_directly)]
        return {
            str(row["id"]): row for row in await self._with_contexts(found, user_id=user_id, org_id=org_id)
        }

    async def _with_contexts(
        self, rows: list[dict[str, Any]], *, user_id: str, org_id: str,
    ) -> list[dict[str, Any]]:
        contexts = await self.session_contexts(
            user_id=user_id, org_id=org_id,
            session_ids=[str(row["session_id"]) for row in rows if not row["context_id"]],
        )
        return [
            _task_view(row, context_id=row["context_id"] or contexts[str(row["session_id"])])
            for row in rows
        ]

    async def context_input_ids(
        self, *, session_id: str, origin: tuple[str, str] | None = None,
    ) -> set[str]:
        """Inputs of the caller's conversation that cancelling one of its tasks may interrupt.

        The caller's own messages are all of them; a conversation acting for
        it (``origin``) may interrupt only the messages it sent.
        """
        statement = select(_INPUTS.c.input_id, _REFERENCES.c.origin).select_from(
            _INPUTS.outerjoin(_REFERENCES, _SENT_UNDER)
        ).where(_INPUTS.c.session_id == session_id)
        return {
            str(row["input_id"]) for row in await fetch_all(statement)
            if origin is None or (
                (row["origin"] or {}).get("kind"), (row["origin"] or {}).get("id")
            ) == origin
        }

    async def list_tasks(
        self, *, user_id: str, org_id: str, agent_id: str, limit: int,
        session_ids: list[str] | None = None, status: str = "", since: datetime | None = None,
        after: tuple[datetime, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Page every message of the caller's conversations with the Agent by status time."""
        statement = (
            select(*_TASK_COLUMNS, _STATUS_AT.label("status_at"))
            .select_from(_TASKS)
            .where(*_tasks_of(
                user_id=user_id, org_id=org_id, agent_id=agent_id,
                session_ids=session_ids, status=status, since=since,
            ))
        )
        if after is not None:
            statement = statement.where(
                tuple_(_STATUS_AT, _TASK_ID) < tuple_(
                    literal(after[0], type_=_INPUTS.c.created_at.type),
                    literal(after[1], type_=_INPUTS.c.input_id.type),
                )
            )
        rows = await fetch_all(statement.order_by(_STATUS_AT.desc(), _TASK_ID.desc()).limit(limit))
        return [
            {**row, "status_at": to_iso(row["status_at"])}
            for row in await self._with_contexts(rows, user_id=user_id, org_id=org_id)
        ]

    async def count_tasks(
        self, *, user_id: str, org_id: str, agent_id: str, session_ids: list[str] | None = None,
        status: str = "", since: datetime | None = None,
    ) -> int:
        """Count the same filtered set before applying the cursor."""
        return int(await fetch_value(
            select(func.count()).select_from(_TASKS).where(*_tasks_of(
                user_id=user_id, org_id=org_id, agent_id=agent_id,
                session_ids=session_ids, status=status, since=since,
            ))
        ) or 0)
