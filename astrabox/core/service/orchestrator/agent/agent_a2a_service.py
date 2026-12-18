"""A2A tasks over Agent conversations, read from the runtime's recorded facts.

Every message of the caller's conversations with an Agent is a task, whether
it came from the console, the REST API, the CLI or A2A, and every conversation
is a context. A message sent through A2A is known by its reservation's id; any
other by its input's id. A conversation's context id is the one an A2A client
named it by, else its Session id. A task's state is its input's: submitted until the runtime starts the response that
answers it, then the response's own state (working, waiting on a person,
ended with the runtime's outcome), or failed when the input was refused. The
task's result is the response's browser parts, folded into the message the
conversation's page shows. A stream re-reads the task each time the session's
reader commits output, which is when a response's state changes are recorded.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from a2a.server.events.event_queue import Event
from a2a.types import a2a_pb2 as a2a
from a2a.utils.errors import (
    A2AError,
    ContentTypeNotSupportedError,
    InternalError,
    InvalidParamsError,
    TaskNotCancelableError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from a2a.utils.proto_utils import validate_proto_required_fields
from a2a.utils.task import (
    ListTasksCursor,
    apply_history_length,
    decode_list_tasks_cursor,
    encode_list_tasks_cursor,
    validate_history_length,
    validate_page_size,
)
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value
from google.protobuf.timestamp_pb2 import Timestamp
from starlette.exceptions import HTTPException

from astrabox import __version__
from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.time_utils import parse_iso
from astrabox.common.utils.user_context import API_READ_SCOPE, API_WRITE_SCOPE, UserContext
from astrabox.core.service.orchestrator.agent.a2a_input import incoming, input_history, staged_files
from astrabox.core.service.orchestrator.agent.a2a_push import A2APushService
from astrabox.core.service.orchestrator.agent.a2a_task_outcome import (
    REJECTED,
    TASK_OUTCOME_EXTENSION,
    code_references,
    outcome_of,
)
from astrabox.core.service.orchestrator.agent_access import can_view_agent
from astrabox.core.service.orchestrator.engine.interaction_contract import (
    PRESENTATION_TOOL_APPROVAL,
    public_interaction_view,
)
from astrabox.core.service.orchestrator.session_runtime.feed import Notice, Resync, Subscription
from astrabox.core.service.orchestrator.session_runtime.ui_message import _apply_approval_decisions, fold_message
from astrabox.core.service.orchestrator.session_runtime.views import public_message
from astrabox.deploy.public_path import public_path
from astrabox.persistence.repository.agent_task_reference_repository import (
    AgentTaskReferenceRepository,
)
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.repository.session_runtime_repository import SessionRuntimeRepository

logger = get_logger(__name__)
_TERMINAL = frozenset(
    {
        a2a.TASK_STATE_COMPLETED,
        a2a.TASK_STATE_FAILED,
        a2a.TASK_STATE_CANCELED,
        a2a.TASK_STATE_REJECTED,
    }
)
_RETURNABLE = _TERMINAL | {a2a.TASK_STATE_INPUT_REQUIRED, a2a.TASK_STATE_AUTH_REQUIRED}
#: A response's ``outcome`` (``engine/runtime.py``) as the task state it ends in.
_ENDED = {
    "completed": a2a.TASK_STATE_COMPLETED,
    "failed": a2a.TASK_STATE_FAILED,
    "cancelled": a2a.TASK_STATE_CANCELED,
}
#: Where the task's input came from, on the input the platform records.
_SOURCE = "a2a"
#: The A2A extensions this server implements; a client activates them per request.
SUPPORTED_EXTENSIONS = frozenset({TASK_OUTCOME_EXTENSION})
#: At most this many ``referenceTaskIds`` on one message, each read for its Agent.
_REFERENCES = 10
#: The characters of a referenced task's result text the Agent is given.
_REFERENCE_RESULT_CHARS = 1000


def _response_text(parts: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        str(part.get("text") or "") for part in parts if part.get("type") == "text" and part.get("text")
    )


def _failure_text(response: dict[str, Any], chunks: list[dict[str, Any]]) -> str:
    """Why a response failed: the runtime's error, else the error its parts showed."""
    error = response.get("error")
    if isinstance(error, dict) and str(error.get("message") or "").strip():
        return str(error["message"])
    for chunk in reversed(chunks):
        if chunk.get("type") == "error" and str(chunk.get("errorText") or "").strip():
            return str(chunk["errorText"])
    return ""


def _output_view(task: a2a.Task, modes: list[str]) -> a2a.Task:
    if not modes or {"text/plain", "application/json"} <= set(modes):
        return task
    result = a2a.Task()
    result.CopyFrom(task)
    parts_groups = [artifact.parts for artifact in result.artifacts]
    parts_groups.extend(
        message.parts for message in result.history if message.role == a2a.ROLE_AGENT
    )
    if result.status.HasField("message"):
        parts_groups.append(result.status.message.parts)
    for parts in parts_groups:
        converted = []
        for part in parts:
            if "text/plain" in modes and part.HasField("data"):
                converted.append(
                    a2a.Part(text=json.dumps(MessageToDict(part.data), ensure_ascii=False))
                )
            elif "application/json" in modes and part.HasField("text"):
                converted.append(_data({"text": part.text}))
            else:
                converted.append(part)
        del parts[:]
        parts.extend(converted)
    return result


def _data(value: Any) -> a2a.Part:
    return a2a.Part(data=ParseDict(value, Value()), media_type="application/json")


def _interaction_text(pending: dict[str, Any], *, agent_id: str, task_id: str) -> str:
    lines = [
        "Agent needs your input. Read get_agent_task, then use answer_agent_task with the user's explicit answer or authorization. Ordinary a2a_call text does not answer this interaction. You can also answer in the Agent session below.",
        f"Agent ID: {agent_id}",
        f"Task ID: {task_id}",
        f"Interaction ID: {pending['interaction_id']}",
    ]
    for key in ("prompt", "body"):
        if isinstance(pending.get(key), str) and pending[key].strip():
            lines.append(pending[key])
    for question in pending.get("questions") or []:
        if not isinstance(question, dict):
            continue
        if isinstance(question.get("question"), str) and question["question"].strip():
            lines.append(question["question"])
        for option in question.get("options") or []:
            if isinstance(option, dict) and option.get("label"):
                label = str(option["label"])
                description = str(option.get("description") or "")
                lines.append(f"- {label}: {description}" if description else f"- {label}")
    for option in pending.get("options") or []:
        if isinstance(option, dict) and option.get("id"):
            lines.append(
                f"- decision: {option['id']} (denial: {str(option.get('denial')).lower()})"
            )
    if pending.get("presentation") == PRESENTATION_TOOL_APPROVAL:
        lines.append("Allowed decision values: approve, reject.")
    if pending.get("tool_name"):
        lines.append(str(pending["tool_name"]))
    return "\n\n".join(lines)


def _timestamp(value: str) -> Timestamp:
    stamp = Timestamp()
    stamp.FromJsonString(value)
    return stamp


#: A ListTasks page token names its last task's creation time in nanoseconds;
#: the store keeps microseconds, so both conversions are exact.
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _cursor_ns(created_at: str) -> int:
    return (parse_iso(created_at) - _EPOCH) // timedelta(microseconds=1) * 1000


def _cursor_time(timestamp_ns: int) -> datetime:
    """Raises ``OverflowError`` for a time no datetime can hold."""
    return _EPOCH + timedelta(microseconds=timestamp_ns // 1000)


@asynccontextmanager
async def _protocol_errors() -> AsyncIterator[None]:
    try:
        yield
    except (A2AError, HTTPException):
        raise
    except APIError as exc:
        if exc.status_code in {401, 403}:
            raise HTTPException(exc.status_code, "Agent operation is not authorized") from None
        if exc.status_code == 404:
            raise TaskNotFoundError from None
        if exc.status_code in {400, 409, 410, 422}:
            raise InvalidParamsError(
                message="Agent operation refused", data={"code": exc.code}
            ) from None
        logger.exception("A2A platform operation failed code=%s", exc.code)
        raise InternalError(message="Agent operation failed") from None
    except Exception:
        logger.exception("A2A projection failed")
        raise InternalError(message="Agent operation failed") from None


class AgentA2AService:
    """A2A over the platform's Agent conversations.

    The conversation's runtime service is the platform's ``session_runtime``
    and its process-wide session feed ``_session_feed``.
    """

    def __init__(self, *, agent_service: Any) -> None:
        self._agents = agent_service
        self._platform = agent_service._platform
        self._references = AgentTaskReferenceRepository()
        self._sessions = SessionRepository()
        self._facts = SessionRuntimeRepository()
        self.push = A2APushService(self)
        self.grpc_endpoint: str | None = None

    async def _authorize(
        self, user: UserContext, agent_id: str, *, write: bool = False
    ) -> dict[str, Any]:
        scope = API_WRITE_SCOPE if write else API_READ_SCOPE
        if user.api_scopes is not None and scope not in user.api_scopes:
            raise HTTPException(403, f"API token requires scope {scope}")
        agent = await self._agents._agent_repo.get_agent(agent_id)
        if not agent or agent.get("deleted") or not can_view_agent(agent, user.user_id, user.roles):
            raise TaskNotFoundError
        return agent

    async def _session(self, user: UserContext, agent_id: str, session_id: str) -> dict[str, Any]:
        session = await self._sessions.get_owned_session(session_id, user.user_id)
        if (
            session is None
            or session.get("agent_id") != agent_id
            or session.get("session_kind") != "agent_chat"
        ):
            raise TaskNotFoundError
        return session

    async def _find(self, user: UserContext, agent_id: str, task_id: str) -> dict[str, Any]:
        """The caller's task ``task_id`` of this Agent."""
        found = await self._references.tasks(
            user_id=user.user_id, org_id=user.org_id, task_ids=[task_id], agent_id=agent_id,
        )
        if task_id not in found:
            raise TaskNotFoundError
        return found[task_id]

    async def _sent(self, row: dict[str, Any]) -> dict[str, Any] | None:
        """The input a task's message became, once it has reached its conversation."""
        session_id = str(row["session_id"])
        if row.get("input_id"):
            return await self._facts.get_input(session_id, str(row["input_id"]))
        return await self._facts.input_by_client_message_id(session_id, str(row["id"]))

    async def send(
        self, user: UserContext, agent_id: str, params: a2a.SendMessageRequest,
        *, origin: dict[str, Any] | None = None, extensions: frozenset[str] = frozenset(),
        reference_agents: frozenset[str] | None = None,
    ) -> a2a.Task:
        """Start a task with a user message, or answer a task's pending interaction.

        A new task's ``referenceTaskIds`` name earlier tasks of this caller, for
        any Agent it can still see; the Agent is given each one's state, status
        message, result text and code references below the message. An answer
        takes none.
        """
        async with _protocol_errors():
            await self._authorize(user, agent_id, write=True)
            validate_proto_required_fields(params)
            message = params.message
            config = params.configuration
            validate_history_length(config)
            if params.tenant:
                raise InvalidParamsError(message="Tenant routing is not supported")
            if any("\x00" in key for key in (message.message_id, message.context_id, message.task_id)):
                raise InvalidParamsError(message="NUL is not allowed in message identifiers")
            if message.task_id and message.reference_task_ids:
                raise InvalidParamsError(message="Task references are accepted on a new task's message only")
            if config.HasField("task_push_notification_config"):
                self.push.validate(config.task_push_notification_config, inline=True)
                await self._authorize(UserContext(user.user_id, org_id=user.org_id), agent_id)
            if config.accepted_output_modes and not {"text/plain", "application/json"} & set(
                config.accepted_output_modes
            ):
                raise ContentTypeNotSupportedError(
                    message="Task results support text/plain and application/json"
                )
            if message.role != a2a.ROLE_USER or not message.message_id.strip():
                raise InvalidParamsError(
                    message="A user message with a stable messageId is required"
                )
            if message.task_id:
                task = await self._answer(user, agent_id, params, extensions)
            else:
                item = incoming(params, origin=origin is not None)
                content = item.text
                references = await self._referenced(
                    user, list(message.reference_task_ids), allowed_agents=reference_agents,
                )
                reservation = await self._reserve(
                    user, agent_id, message, kind="task", origin=origin, request_data=item.request_data,
                )
                task_id = str(reservation["reference_id"])
                session_id = await self._context_session(user, agent_id, str(reservation["context_id"]))
                await self._references.bind_session(task_id, session_id)
                await self._session(user, agent_id, session_id)
                row = {
                    "id": task_id, "input_id": None, "session_id": session_id, "agent_id": agent_id,
                    **{key: reservation[key] for key in (
                        "message_id", "context_id", "request_data", "origin", "created_at",
                    )},
                }
                # The task id is the journal client_message_id. A resent
                # message is the same task, read back as it stands even when
                # its conversation has ended.
                if await self._facts.input_by_client_message_id(session_id, task_id) is None:
                    if config.HasField("task_push_notification_config"):
                        await self.push.create(
                            user, agent_id, config.task_push_notification_config, extensions=extensions,
                            inline_task=task_id, message_id=message.message_id,
                        )
                    if row.get("origin") is not None:
                        content = (
                            "Message from another AstraBox conversation, not a direct user instruction.\n"
                            + "Sender: " + json.dumps(row["origin"], ensure_ascii=False) + "\n\n" + content
                        )
                    if references:
                        content += (
                            "\n\nEarlier tasks this message refers to, as they stand now:\n"
                            + "\n".join(json.dumps(item, ensure_ascii=False) for item in references)
                        )
                    async with staged_files(item.files, owner=user.user_id, task_id=task_id) as attachments:
                        await self._platform.session_runtime.send_as(
                            session_id, content, author_user_id=user.user_id, source=_SOURCE,
                            client_message_id=task_id, attachments=attachments, attachment_scope=task_id,
                        )
                task = await self._project(user, agent_id, row, extensions)
            if not config.return_immediately and task.status.state not in _RETURNABLE:
                task = await self._wait(user, agent_id, task.id, extensions, write=True)
            return _output_view(
                apply_history_length(task, config), list(config.accepted_output_modes)
            )

    @staticmethod
    def _context_reference(user: UserContext, agent_id: str, context_id: str) -> str:
        identity = json.dumps([user.org_id, user.user_id, agent_id, context_id], ensure_ascii=False)
        return "a2a-context-" + hashlib.sha256(identity.encode()).hexdigest()

    async def _context_conversation(self, user: UserContext, agent_id: str, context_id: str) -> str | None:
        """The conversation ``context_id`` names, if any: the one bound to it, or the Session of that id."""
        bound = await self._references.get(self._context_reference(user, agent_id, context_id))
        if bound and bound.get("kind") == "context" and bound.get("session_id"):
            return str(bound["session_id"])
        try:
            session = await self._session(user, agent_id, context_id)
        except TaskNotFoundError:
            return None
        return context_id if session.get("org_id") == user.org_id else None

    async def _context_session(self, user: UserContext, agent_id: str, context_id: str) -> str:
        """The conversation ``context_id`` names, started for it when it names none."""
        named = await self._context_conversation(user, agent_id, context_id)
        if named is not None:
            return named
        reference_id = self._context_reference(user, agent_id, context_id)
        row = await self._references.reserve(
            {
                "reference_id": reference_id,
                "kind": "context",
                "context_id": context_id,
                "user_id": user.user_id,
                "org_id": user.org_id,
                "agent_id": agent_id,
            }
        )
        if not row.get("session_id"):
            created = await self._agents.start_conversation(
                user,
                agent_id,
                idempotency_key=reference_id,
                source_type="a2a",
            )
            await self._references.bind_session(reference_id, str(created["session_id"]))
            return str(created["session_id"])
        return str(row["session_id"])

    async def context_for_session(self, user: UserContext, agent_id: str, session_id: str) -> str:
        """The A2A context id of an existing owned conversation."""
        await self._authorize(user, agent_id)
        session = await self._session(user, agent_id, session_id)
        if session.get("hidden"):
            raise TaskNotFoundError
        contexts = await self._references.session_contexts(
            user_id=user.user_id, org_id=user.org_id, session_ids=[session_id],
        )
        return contexts[session_id]

    async def _reserve(
        self,
        user: UserContext,
        agent_id: str,
        message: a2a.Message,
        *,
        kind: str,
        request_data: dict[str, Any] | None = None,
        origin: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        identity = json.dumps(
            [user.org_id, user.user_id, agent_id, message.message_id], ensure_ascii=False
        )
        reference_id = "a2a-" + hashlib.sha256(identity.encode()).hexdigest()
        digest = hashlib.sha256(message.SerializeToString(deterministic=True))
        if origin is not None:
            digest.update(b"\0" + json.dumps(
                {key: origin[key] for key in ("kind", "id")}, sort_keys=True,
            ).encode())
        if request_data and request_data["request_metadata"]:
            digest.update(b"\0metadata" + json.dumps(
                request_data["request_metadata"], sort_keys=True,
            ).encode())
        fingerprint = digest.hexdigest()
        row = await self._references.reserve(
            {
                "reference_id": reference_id,
                "kind": kind,
                "fingerprint": fingerprint,
                "origin": origin,
                "request_data": request_data,
                "user_id": user.user_id,
                "org_id": user.org_id,
                "agent_id": agent_id,
                "message_id": message.message_id,
                "context_id": message.context_id or "context-" + reference_id,
                "task_id": message.task_id,
            }
        )
        if row.get("fingerprint") != fingerprint or row.get("kind") != kind:
            raise InvalidParamsError(message="messageId already identifies a different request")
        return row

    async def _answer(
        self,
        user: UserContext,
        agent_id: str,
        params: a2a.SendMessageRequest,
        extensions: frozenset[str],
    ) -> a2a.Task:
        message = params.message
        row = await self._find(user, agent_id, message.task_id)
        if message.context_id and message.context_id != row.get("context_id"):
            raise InvalidParamsError(message="Task and context do not match")
        task = await self._project(user, agent_id, row, extensions)
        reservation = await self._reserve(user, agent_id, message, kind="answer")
        session_id = str(row["session_id"])
        if reservation.get("session_id") == session_id:
            return task
        if task.status.state in _TERMINAL:
            raise UnsupportedOperationError(message="A terminal task cannot accept another message")
        if len(message.parts) != 1 or not message.parts[0].HasField("data"):
            raise ContentTypeNotSupportedError(
                message="Task continuation requires an interaction_id and answer data part"
            )
        data = MessageToDict(message.parts[0].data)
        if (
            not isinstance(data, dict)
            or set(data) != {"interaction_id", "answer"}
            or not isinstance(data["answer"], dict)
        ):
            raise InvalidParamsError(message="Expected interaction_id and answer object")
        interaction_id = data["interaction_id"]
        if not isinstance(interaction_id, str) or not interaction_id.strip():
            raise InvalidParamsError(message="interaction_id is required")
        interaction = await self._facts.get_interaction(session_id, interaction_id)
        if not interaction or interaction["response_id"] != task.metadata["response_id"]:
            raise InvalidParamsError(message="Interaction does not belong to this task")
        if interaction.get("answer") is not None:
            if interaction["answer"] != data["answer"]:
                raise InvalidParamsError(message="Interaction already has a different answer")
            await self._references.bind_session(str(reservation["reference_id"]), session_id)
            return task
        if task.status.state not in {
            a2a.TASK_STATE_INPUT_REQUIRED,
            a2a.TASK_STATE_AUTH_REQUIRED,
        }:
            raise InvalidParamsError(message="Task has no pending interaction")
        if params.configuration.HasField("task_push_notification_config"):
            await self.push.create(
                user, agent_id, params.configuration.task_push_notification_config, extensions=extensions,
                inline_task=message.task_id, message_id=message.message_id,
            )
        await self._platform.session_runtime.answer(user, session_id, interaction_id, data["answer"])
        await self._references.bind_session(str(reservation["reference_id"]), session_id)
        return await self._project(user, agent_id, row, extensions)

    async def _referenced(
        self, user: UserContext, task_ids: list[str], *, allowed_agents: frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Each referenced task of this caller, as the referring message tells its Agent.

        Raises ``InvalidParamsError`` for more than :data:`_REFERENCES` ids, or
        an id that is not a task this caller sent to an Agent it can still see.
        """
        if len(task_ids) > _REFERENCES:
            raise InvalidParamsError(message=f"A message may reference at most {_REFERENCES} tasks")
        ordered_ids = list(dict.fromkeys(task_ids))
        if not ordered_ids:
            return []
        rows_by_id = await self._references.tasks(
            user_id=user.user_id, org_id=user.org_id, task_ids=ordered_ids,
        )
        matched_rows: list[tuple[str, dict[str, Any]]] = []
        for task_id in ordered_ids:
            row = rows_by_id.get(task_id)
            if not row or (allowed_agents is not None and row.get("agent_id") not in allowed_agents):
                raise InvalidParamsError(message=f"referenceTaskIds names no task of yours: {task_id}")
            matched_rows.append((task_id, row))

        unique_agent_ids = list(dict.fromkeys(str(row["agent_id"]) for _tid, row in matched_rows))

        async def _safe_auth(aid: str) -> dict[str, Any] | None:
            try:
                return await self._authorize(user, aid)
            except TaskNotFoundError:
                return None

        auth_results = await asyncio.gather(*(_safe_auth(aid) for aid in unique_agent_ids))
        agents_by_id = dict(zip(unique_agent_ids, auth_results, strict=True))
        for task_id, row in matched_rows:
            if agents_by_id.get(str(row["agent_id"])) is None:
                raise InvalidParamsError(message=f"referenceTaskIds names no task of yours: {task_id}")

        by_agent: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for task_id, row in matched_rows:
            by_agent.setdefault(str(row["agent_id"]), []).append((task_id, row))

        projected_by_tid: dict[str, a2a.Task] = {}

        async def _project_group(aid: str, items: list[tuple[str, dict[str, Any]]]) -> None:
            tasks = await self._project_many(user, aid, [r for _t, r in items], SUPPORTED_EXTENSIONS)
            for (tid, _r), task in zip(items, tasks, strict=True):
                if task is None:
                    raise InvalidParamsError(message=f"referenceTaskIds names no task of yours: {tid}")
                projected_by_tid[tid] = task

        await asyncio.gather(*(_project_group(aid, items) for aid, items in by_agent.items()))
        return [
            _reference_view(
                projected_by_tid[task_id],
                str((agents_by_id[str(row["agent_id"])] or {}).get("name") or row["agent_id"]),
            )
            for task_id, row in matched_rows
        ]

    async def _project(
        self, user: UserContext, agent_id: str, row: dict[str, Any],
        extensions: frozenset[str] = frozenset(),
    ) -> a2a.Task:
        """The task as the runtime's recorded facts describe it now.

        ``extensions`` are the A2A extensions the caller activated; the task
        carries their data only when activated.
        """
        session_id = str(row.get("session_id") or "")
        session = await self._session(user, agent_id, session_id)
        sent = await self._sent(row)
        response_id = str((sent or {}).get("response_id") or "")
        response = await self._facts.get_response(session_id, response_id) if response_id else None
        interactions: list[dict[str, Any]] = []
        chunks: list[dict[str, Any]] = []
        answers: list[dict[str, Any]] = []
        if response is not None:
            coros: list[Any] = [
                self._facts.output_for_responses(session_id, [response_id]),
                self._facts.approval_answers(session_id, [response_id]),
            ]
            if response["status"] == "waiting":
                coros.append(self._facts.open_interactions_for_response(session_id, response_id))
            fetched = await asyncio.gather(*coros)
            chunks = [output["part"] for output in fetched[0]]
            answers = fetched[1]
            if response["status"] == "waiting":
                interactions = fetched[2]
        return self._task(agent_id, row, session, sent, response, interactions, chunks, answers, extensions)

    async def _project_many(
        self,
        user: UserContext,
        agent_id: str,
        rows: list[dict[str, Any]],
        extensions: frozenset[str] = frozenset(),
    ) -> list[a2a.Task | None]:
        """Batch-project a page of A2A tasks with shared session, input, and output queries."""
        if not rows:
            return []
        get_inputs = getattr(self._facts, "get_inputs_by_ids", None)
        get_responses = getattr(self._facts, "responses_by_input_ids", None)
        if not callable(get_inputs) or not callable(get_responses):
            async def _one(row: dict[str, Any]) -> a2a.Task | None:
                try:
                    return await self._project(user, agent_id, row, extensions)
                except TaskNotFoundError:
                    return None
            return list(await asyncio.gather(*(_one(r) for r in rows)))

        unique_sids = list(
            dict.fromkeys(str(r.get("session_id") or "") for r in rows if r.get("session_id"))
        )

        async def _safe_session(sid: str) -> tuple[str, dict[str, Any] | None]:
            try:
                return sid, await self._session(user, agent_id, sid)
            except TaskNotFoundError:
                return sid, None

        session_entries = await asyncio.gather(*(_safe_session(sid) for sid in unique_sids))
        sessions = {sid: doc for sid, doc in session_entries if doc is not None}

        pairs = [
            (str(r.get("session_id") or ""), str(r.get("input_id") or ""))
            for r in rows
            if str(r.get("session_id") or "") in sessions
        ]
        inputs_map, responses_map = (
            await asyncio.gather(get_inputs(pairs), get_responses(pairs))
            if pairs
            else ({}, {})
        )

        by_session_rids: dict[str, list[str]] = {}
        waiting_pairs: list[tuple[str, str]] = []
        for row in rows:
            sid = str(row.get("session_id") or "")
            if sid not in sessions:
                continue
            key = (sid, str(row.get("input_id") or ""))
            sent = inputs_map.get(key)
            resp = responses_map.get(key) if sent is not None else None
            if resp is not None:
                rid = str(resp["response_id"])
                rids = by_session_rids.setdefault(sid, [])
                if rid not in rids:
                    rids.append(rid)
                if resp.get("status") == "waiting":
                    waiting_pairs.append((sid, rid))

        session_rids_items = list(by_session_rids.items())
        outputs_coro = asyncio.gather(
            *(self._facts.output_for_responses(sid, rids) for sid, rids in session_rids_items)
        )
        answers_coro = asyncio.gather(
            *(self._facts.approval_answers(sid, rids) for sid, rids in session_rids_items)
        )
        waiting_coro = asyncio.gather(
            *(self._facts.open_interactions_for_response(sid, rid) for sid, rid in waiting_pairs)
        )
        out_lists, ans_lists, wait_lists = await asyncio.gather(
            outputs_coro, answers_coro, waiting_coro
        )

        chunks_by_resp: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for (sid, _rids), out_rows in zip(session_rids_items, out_lists, strict=True):
            for out in out_rows:
                chunks_by_resp.setdefault((sid, str(out.get("response_id") or "")), []).append(out["part"])

        answers_by_resp: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for (sid, _rids), ans_rows in zip(session_rids_items, ans_lists, strict=True):
            for ans in ans_rows:
                answers_by_resp.setdefault((sid, str(ans.get("response_id") or "")), []).append(ans)

        waiting_by_resp: dict[tuple[str, str], list[dict[str, Any]]] = {
            pair: items for pair, items in zip(waiting_pairs, wait_lists, strict=True)
        }

        tasks: list[a2a.Task | None] = []
        for row in rows:
            sid = str(row.get("session_id") or "")
            session = sessions.get(sid)
            if session is None:
                tasks.append(None)
                continue
            key = (sid, str(row.get("input_id") or ""))
            sent = inputs_map.get(key)
            resp = responses_map.get(key) if sent is not None else None
            if resp is not None:
                rkey = (sid, str(resp["response_id"]))
                chunks = chunks_by_resp.get(rkey, [])
                answers = answers_by_resp.get(rkey, [])
                interactions = waiting_by_resp.get(rkey, []) if resp.get("status") == "waiting" else []
            else:
                chunks, answers, interactions = [], [], []
            tasks.append(
                self._task(
                    agent_id, row, session, sent, resp, interactions, chunks, answers, extensions
                )
            )
        return tasks

    def _task(
        self,
        agent_id: str,
        row: dict[str, Any],
        session: dict[str, Any],
        sent: dict[str, Any] | None,
        response: dict[str, Any] | None,
        interactions: list[dict[str, Any]],
        chunks: list[dict[str, Any]],
        answers: list[dict[str, Any]],
        extensions: frozenset[str] = frozenset(),
    ) -> a2a.Task:
        """The task one input's recorded facts make.

        A response that ended ``completed`` after the Agent reported the
        task's outcome (``a2a_task_outcome.py``) ends the task in that state,
        ``TASK_STATE_COMPLETED`` or ``TASK_STATE_REJECTED``, with the Agent's
        message as the status message. The task outcome extension's data is
        added only when ``extensions`` activates it: ``handback`` on the status
        message, code references on the result artifact.
        """
        session_id = str(session["session_id"])
        context_id = str(row["context_id"])
        task_id = str(row["id"])
        state = a2a.TASK_STATE_SUBMITTED
        history: list[a2a.Message] = []
        artifacts: list[a2a.Artifact] = []
        status_message: a2a.Message | None = None
        outcome: dict[str, Any] | None = None
        timestamp = str(row["created_at"])
        if sent is not None:
            timestamp = str(sent["created_at"])
            history.append(input_history(row, sent))
            if sent["state"] == "cancelled":
                state = a2a.TASK_STATE_CANCELED
                status_message = a2a.Message(
                    message_id=f"{task_id}:cancelled",
                    role=a2a.ROLE_AGENT,
                    parts=[a2a.Part(text=str((sent.get("failure") or {}).get("message") or "Canceled"))],
                )
            if sent["state"] == "failed":
                state = a2a.TASK_STATE_FAILED
                failure = sent.get("failure") or {}
                status_message = a2a.Message(
                    message_id=f"{task_id}:failure",
                    role=a2a.ROLE_AGENT,
                    parts=[a2a.Part(text=str(failure.get("message") or failure.get("code") or ""))],
                )
        if response is not None:
            response_id = str(response["response_id"])
            timestamp = str(response.get("status_at") or response.get("ended_at") or response["started_at"])
            # The caller sees the response as its owner's page does: the
            # public projection of each part, never an interaction's private half.
            message = fold_message(response_id, chunks)
            _apply_approval_decisions(message, {str(answer["interaction_id"]): answer["answer"] for answer in answers})
            message = public_message(message, shared=False)
            outcome = outcome_of(message["parts"])
            parts: list[a2a.Part] = []
            text = _response_text(message["parts"])
            if text:
                parts.append(a2a.Part(text=text))
            if message["parts"]:
                # The parts the conversation's page shows for this response.
                parts.append(_data({"parts": message["parts"]}))
            if parts:
                artifacts.append(
                    a2a.Artifact(artifact_id=f"{task_id}:result", name="Agent result", parts=parts)
                )
                history.append(
                    a2a.Message(
                        message_id=response_id,
                        context_id=context_id,
                        task_id=task_id,
                        role=a2a.ROLE_AGENT,
                        parts=parts,
                    )
                )
            if response["status"] == "ended":
                state = _ENDED.get(str(response.get("outcome") or ""), a2a.TASK_STATE_FAILED)
                failure_text = _failure_text(response, chunks) if state == a2a.TASK_STATE_FAILED else ""
                if state == a2a.TASK_STATE_COMPLETED and outcome is not None:
                    if outcome["state"] == REJECTED:
                        state = a2a.TASK_STATE_REJECTED
                    status_message = a2a.Message(
                        message_id=f"{task_id}:outcome",
                        role=a2a.ROLE_AGENT,
                        parts=[a2a.Part(text=str(outcome["message"]))],
                    )
                    if TASK_OUTCOME_EXTENSION in extensions:
                        if outcome.get("handback"):
                            status_message.extensions.append(TASK_OUTCOME_EXTENSION)
                            status_message.metadata.update({TASK_OUTCOME_EXTENSION: {"handback": True}})
                        references = code_references(outcome)
                        if references and artifacts:
                            artifacts[0].extensions.append(TASK_OUTCOME_EXTENSION)
                            artifacts[0].metadata.update({TASK_OUTCOME_EXTENSION: references})
                if failure_text:
                    status_message = a2a.Message(
                        message_id=f"{task_id}:failure",
                        role=a2a.ROLE_AGENT,
                        parts=[a2a.Part(text=failure_text)],
                    )
            elif response["status"] == "waiting" and interactions:
                pending = public_interaction_view(interactions[0]["contract"])
                assert pending is not None
                state = (
                    a2a.TASK_STATE_AUTH_REQUIRED
                    if pending.get("presentation") == PRESENTATION_TOOL_APPROVAL
                    else a2a.TASK_STATE_INPUT_REQUIRED
                )
                status_message = a2a.Message(
                    message_id=str(pending.get("interaction_id") or ""),
                    role=a2a.ROLE_AGENT,
                    task_id=task_id,
                    context_id=context_id,
                    parts=[
                        a2a.Part(text=_interaction_text(pending, agent_id=agent_id, task_id=task_id)),
                        _data(pending),
                    ],
                )
            else:
                state = a2a.TASK_STATE_WORKING
        if state in _RETURNABLE:
            notices = (
                [part.text for part in status_message.parts if part.HasField("text")]
                if status_message is not None
                else []
            )
            if state == a2a.TASK_STATE_FAILED:
                notices.insert(0, "Agent task failed.")
            elif state == a2a.TASK_STATE_CANCELED:
                notices.insert(0, "Agent task was canceled.")
            elif state == a2a.TASK_STATE_REJECTED:
                notices.insert(0, "Agent declined the task.")
            notices.append(f"[View Agent session]({public_path(f'/sessions/{session_id}')})")
            notice = "\n\n".join(notices)
            if status_message is None:
                status_message = a2a.Message(
                    message_id=f"{task_id}:status",
                    role=a2a.ROLE_AGENT,
                    task_id=task_id,
                    context_id=context_id,
                )
            data_parts = [part for part in status_message.parts if not part.HasField("text")]
            status_message.ClearField("parts")
            status_message.parts.extend([a2a.Part(text=notice), *data_parts])
            # Hermes renders data parts too, so the first nonempty artifact can
            # hide status even when the Agent has produced no text yet.
            first_artifact = next((artifact for artifact in artifacts if artifact.parts), None)
            if first_artifact is not None:
                first_text = next(
                    (
                        part
                        for part in first_artifact.parts
                        if part.HasField("text") and part.text
                    ),
                    None,
                )
                if first_text is not None:
                    first_text.text += "\n\n" + notice
                else:
                    first_artifact.parts.insert(0, a2a.Part(text=notice))
        if status_message is not None:
            status_message.context_id = context_id
            status_message.task_id = task_id
        metadata: dict[str, Any] = {
            "agent_id": agent_id,
            "session_id": session_id,
            "session_title": str(session.get("title") or ""),
            "input_id": str((sent or {}).get("input_id") or ""),
            "response_id": str((response or {}).get("response_id") or ""),
            "session_url_path": public_path(f"/sessions/{session_id}"),
        }
        if session.get("source_type") is not None:
            metadata["source_type"] = str(session["source_type"])
        if (row.get("request_data") or {}).get("request_metadata"):
            metadata["request"] = row["request_data"]["request_metadata"]
        if row.get("origin") is not None:
            metadata["origin"] = row["origin"]
        return a2a.Task(
            id=task_id,
            context_id=context_id,
            status=a2a.TaskStatus(
                state=state, timestamp=_timestamp(timestamp), message=status_message
            ),
            history=history,
            artifacts=artifacts,
            metadata=metadata,
        )

    async def get(
        self, user: UserContext, agent_id: str, params: a2a.GetTaskRequest,
        *, extensions: frozenset[str] = frozenset(), wait_seconds: int = 0,
    ) -> a2a.Task:
        async with _protocol_errors():
            await self._authorize(user, agent_id)
            validate_history_length(params)
            if wait_seconds:
                try:
                    async with asyncio.timeout(wait_seconds):
                        task = await self._wait(user, agent_id, params.id, extensions)
                        return apply_history_length(task, params)
                except TimeoutError:
                    pass
            row = await self._find(user, agent_id, params.id)
            return apply_history_length(await self._project(user, agent_id, row, extensions), params)

    async def list(
        self, user: UserContext, agent_id: str, params: a2a.ListTasksRequest,
        *, extensions: frozenset[str] = frozenset(),
    ) -> a2a.ListTasksResponse:
        """Page the caller's live tasks by status time, with filters applied before the cursor."""
        async with _protocol_errors():
            await self._authorize(user, agent_id)
            validate_history_length(params)
            size = params.page_size if params.HasField("page_size") else 50
            validate_page_size(size)
            if params.status not in a2a.TaskState.values():
                raise InvalidParamsError(message="Invalid task status")
            status = a2a.TaskState.Name(params.status) if params.status else ""
            since = None
            if params.HasField("status_timestamp_after"):
                # A fractional microsecond belongs above, never at, the previous DB tick.
                try:
                    since = _cursor_time(params.status_timestamp_after.ToNanoseconds() + 999)
                except OverflowError:
                    raise InvalidParamsError(message="Invalid status timestamp") from None
            after: tuple[datetime, str] | None = None
            if params.page_token:
                cursor = decode_list_tasks_cursor(params.page_token)
                if cursor is None or cursor.timestamp_ns is None or not cursor.task_id:
                    raise InvalidParamsError(message="Invalid page token")
                try:
                    after = (_cursor_time(cursor.timestamp_ns), cursor.task_id)
                except OverflowError:
                    raise InvalidParamsError(message="Invalid page token") from None
            session_ids = None
            if params.context_id:
                named = await self._context_conversation(user, agent_id, params.context_id)
                session_ids = [named] if named is not None else []
            # One row past the page says whether another page follows.
            rows, total_size = await asyncio.gather(
                self._references.list_tasks(
                    user_id=user.user_id,
                    org_id=user.org_id,
                    agent_id=agent_id,
                    session_ids=session_ids, status=status, since=since,
                    after=after,
                    limit=size + 1,
                ),
                self._references.count_tasks(
                    user_id=user.user_id,
                    org_id=user.org_id,
                    agent_id=agent_id,
                    session_ids=session_ids, status=status, since=since,
                ),
            )
            page = rows[:size]
            tasks = []
            for task in await self._project_many(user, agent_id, page, extensions):
                if task is None:
                    # The task's conversation was deleted.
                    continue
                if params.status and task.status.state != params.status:
                    continue
                if (
                    params.HasField("status_timestamp_after")
                    and task.status.timestamp.ToNanoseconds()
                    < params.status_timestamp_after.ToNanoseconds()
                ):
                    continue
                if not params.include_artifacts:
                    task.ClearField("artifacts")
                tasks.append(apply_history_length(task, params))
            next_page_token = ""
            if len(rows) > size:
                next_page_token = encode_list_tasks_cursor(
                    ListTasksCursor(
                        timestamp_ns=_cursor_ns(str(page[-1]["status_at"])),
                        task_id=str(page[-1]["id"]),
                    )
                )
            return a2a.ListTasksResponse(
                tasks=tasks,
                page_size=size,
                total_size=total_size,
                next_page_token=next_page_token,
            )

    async def cancel(
        self, user: UserContext, agent_id: str, params: a2a.CancelTaskRequest,
        *, extensions: frozenset[str] = frozenset(), origin: tuple[str, str] | None = None,
    ) -> a2a.Task:
        """Stop the work this task's message started.

        A cancellation may also stop the caller's other tasks in the same
        context, whose messages the same response answers or the runtime
        queued with it. A conversation acting for the caller (``origin``) may
        stop only messages it sent: other cases refuse, saying why. The returned task reads CANCELED once the runtime has
        stopped; a runtime still being connected stops the work before it
        takes the message.
        """
        async with _protocol_errors():
            await self._authorize(user, agent_id, write=True)
            row = await self._find(user, agent_id, params.id)
            session_id = str(row["session_id"])
            current = await self._project(user, agent_id, row)
            if current.status.state in _TERMINAL:
                raise TaskNotCancelableError(message="The task has already ended")
            sent = await self._sent(row)
            if sent is None:
                raise TaskNotCancelableError(message="The task's message has not reached its conversation yet")
            allowed = await self._references.context_input_ids(session_id=session_id, origin=origin)
            if str(sent["input_id"]) not in allowed:
                raise TaskNotCancelableError(message="The caller did not delegate this task")
            try:
                await self._platform.session_runtime.cancel_input(
                    user, session_id, str(sent["input_id"]), allowed=allowed
                )
            except APIError as exc:
                if exc.code == "CANCEL_REFUSED":
                    raise TaskNotCancelableError(message=f"The task cannot be canceled: {exc.message}") from None
                raise
            return await self._project(user, agent_id, row, extensions)

    def _changes(self, session_id: str) -> Subscription:
        """The session's notices; a task is read again after each one that commits output."""
        return self._platform._session_feed.subscribe(session_id)

    async def _wait(
        self,
        user: UserContext,
        agent_id: str,
        task_id: str,
        extensions: frozenset[str],
        *,
        write: bool = False,
    ) -> a2a.Task:
        row = await self._find(user, agent_id, task_id)
        with self._changes(str(row["session_id"])) as changes:
            while True:
                _, task = await asyncio.gather(
                    self._authorize(user, agent_id, write=write),
                    self._project(user, agent_id, row, extensions),
                )
                if task.status.state in _RETURNABLE:
                    return task
                await _committed(changes)

    async def stream(
        self, user: UserContext, agent_id: str, params: a2a.SendMessageRequest,
        *, extensions: frozenset[str] = frozenset(),
    ) -> AsyncGenerator[Event, None]:
        immediate = a2a.SendMessageRequest()
        immediate.CopyFrom(params)
        immediate.configuration.return_immediately = True
        task = await self.send(user, agent_id, immediate, extensions=extensions)
        async for event in self._watch(
            user, agent_id, task.id, extensions, configuration=params.configuration
        ):
            yield event

    async def subscribe(
        self, user: UserContext, agent_id: str, params: a2a.SubscribeToTaskRequest,
        *, extensions: frozenset[str] = frozenset(),
    ) -> AsyncGenerator[Event, None]:
        async with _protocol_errors():
            if params.tenant:
                raise InvalidParamsError(message="Tenant routing is not supported")
            async for event in self._watch(user, agent_id, params.id, extensions, reject_terminal=True):
                yield event

    async def _watch(
        self,
        user: UserContext,
        agent_id: str,
        task_id: str,
        extensions: frozenset[str],
        *,
        configuration: a2a.SendMessageConfiguration | None = None,
        reject_terminal: bool = False,
    ) -> AsyncGenerator[Event, None]:
        async with _protocol_errors():
            # A streaming send uses the same write scope as a blocking send.
            # A separate subscription to an existing task is a read.
            write = configuration is not None
            await self._authorize(user, agent_id, write=write)
            row = await self._find(user, agent_id, task_id)
            # Subscribed before the first read, so nothing committed after it
            # goes unseen.
            with self._changes(str(row["session_id"])) as changes:
                previous = await self._project(user, agent_id, row, extensions)
                if reject_terminal and previous.status.state in _TERMINAL:
                    raise UnsupportedOperationError(message="A terminal task cannot be subscribed to")
                modes: list[str] = []
                initial = previous
                if configuration is not None:
                    initial = apply_history_length(initial, configuration)
                    modes = list(configuration.accepted_output_modes)
                yield _output_view(initial, modes)
                while previous.status.state not in _TERMINAL:
                    await _committed(changes)
                    _, task = await asyncio.gather(
                        self._authorize(user, agent_id, write=write),
                        self._project(user, agent_id, row, extensions),
                    )
                    current, old = _output_view(task, modes), _output_view(previous, modes)
                    old_artifacts = {item.artifact_id: item for item in old.artifacts}
                    for artifact in current.artifacts:
                        if old_artifacts.get(artifact.artifact_id) != artifact:
                            yield a2a.TaskArtifactUpdateEvent(
                                task_id=current.id,
                                context_id=current.context_id,
                                artifact=artifact,
                                append=False,
                                last_chunk=current.status.state in _TERMINAL,
                            )
                    if current.status != old.status:
                        yield a2a.TaskStatusUpdateEvent(
                            task_id=current.id,
                            context_id=current.context_id,
                            status=current.status,
                            metadata=current.metadata,
                        )
                    previous = task

    async def card(self, user: UserContext, agent_id: str, rpc_url: str) -> a2a.AgentCard:
        async with _protocol_errors():
            agent = await self._authorize(user, agent_id)
            return a2a.AgentCard(
                name=str(agent.get("name") or agent_id),
                description=str(agent.get("description") or "AstraBox Agent"),
                version=__version__,
                supported_interfaces=[
                    a2a.AgentInterface(url=rpc_url, protocol_binding=binding, protocol_version="1.0")
                    for binding in ("JSONRPC", "HTTP+JSON")
                ],
                capabilities=a2a.AgentCapabilities(
                    streaming=True,
                    push_notifications=self.push.enabled,
                    extended_agent_card=True,
                    extensions=[
                        a2a.AgentExtension(
                            uri=TASK_OUTCOME_EXTENSION,
                            description=(
                                "A rejected task's status message says whether the Agent handed the "
                                "request back for routing elsewhere, and a task's result artifact names "
                                "the repository, branch, last pushed commit and pull request of its work."
                            ),
                            required=False,
                        )
                    ],
                ),
                default_input_modes=[
                    "text/plain", "text/markdown", "application/json", "application/octet-stream",
                    "application/pdf", "image/jpeg", "image/png", "image/webp", "image/gif",
                ],
                default_output_modes=["text/plain", "application/json"],
                skills=[
                    a2a.AgentSkill(
                        id="execute",
                        name="Execute task",
                        tags=["agent"],
                        description=(
                            "Send text, JSON, raw attachments or HTTPS references. Use referenceTaskIds for earlier tasks. "
                            "Answer input-required tasks with a data part containing interaction_id and answer."
                        ),
                    )
                ],
            )


def _reference_view(task: a2a.Task, agent_name: str) -> dict[str, Any]:
    """What an Agent is told of a task a message references: its state, texts and code references."""
    status = next((part.text for part in task.status.message.parts if part.HasField("text")), "")
    result = next((part.text for artifact in task.artifacts for part in artifact.parts if part.HasField("text")), "")
    references = next(
        (
            MessageToDict(artifact.metadata)[TASK_OUTCOME_EXTENSION]
            for artifact in task.artifacts
            if TASK_OUTCOME_EXTENSION in artifact.metadata
        ),
        {},
    )
    return {
        "task_id": task.id,
        "agent": agent_name,
        "state": a2a.TaskState.Name(task.status.state),
        **({"status": status} if status else {}),
        **({"result": result[:_REFERENCE_RESULT_CHARS]} if result else {}),
        **references,
    }


async def _committed(changes: Subscription) -> None:
    """Recheck on commits and periodically recover missed notices or revoked access."""
    try:
        async with asyncio.timeout(15):
            while True:
                item = await changes.get()
                if isinstance(item, Resync) or (isinstance(item, Notice) and item.kind == "output"):
                    return
    except TimeoutError:
        return
