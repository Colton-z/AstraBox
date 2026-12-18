"""What people and channels do with a conversation's runtime, as the API sees it.

Sending, answering and interrupting record the request and return; the
session's reader hands it to the runtime (see :mod:`.reader`). Following and
history read what the reader recorded.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import json
import mimetypes
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

from starlette.datastructures import UploadFile

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext
from astrabox.core.model import AgentState, SessionState
from astrabox.core.service.orchestrator.engine.child_runs import public_child_run_id
from astrabox.core.service.orchestrator.engine.runtime import RUNTIME_PROTOCOL_INCOMPATIBLE, RuntimeProtocolError
from astrabox.core.service.orchestrator.engine.interaction_contract import (
    public_interaction_view,
    resolve_interaction_permission_mode,
    validate_interaction_response,
)
from astrabox.core.service.orchestrator.runtime.preparation import require_session_user_prerequisites
from astrabox.core.service.orchestrator.runtime.environment_ownership import require_environment_ownership
from astrabox.core.service.orchestrator.session_runtime.feed import SessionFeed
from astrabox.core.service.orchestrator.session_runtime.follow import follow_output
from astrabox.core.service.orchestrator.session_runtime.attachments import (
    MAX_ATTACHMENT_BYTES, MAX_ATTACHMENTS, STAGED_TTL, SentAttachment, attachment_name, attachment_paths,
    console_attachment_scope, open_sent_file, require_attachment_size,
)
from astrabox.core.service.orchestrator.session_runtime.host import ReaderHost
from astrabox.core.service.orchestrator.session_runtime.response_folds import ResponseFolds
from astrabox.core.service.orchestrator.session_runtime.ui_message import history_messages
from astrabox.persistence.repository.input_attachment_repository import InputAttachmentRepository
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.provider import get_persistence
from astrabox.persistence.repository.session_runtime_repository import SessionRuntimeRepository
from astrabox.seams.admission import ADMISSION_KIND_INPUT, AdmissionRequest, enforce_admission
from astrabox.seams.persistence_coordination import Notice, Resync
from astrabox.seams.runtime_preparation import validated_user_action


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind is inspect.Parameter.VAR_KEYWORD or p.name == name for p in params)

_HISTORY_PAGE_LIMIT = 100
#: How long a cancellation waits for the reader's outcome, and how often it looks.
_CANCEL_WAIT_S = 10.0
_CANCEL_POLL_S = 0.2


def _encode_before(before: tuple[int, int, int, int] | None) -> str | None:
    if before is None:
        return None
    raw = json.dumps(list(before), separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_before(cursor: str | None) -> tuple[int, int, int, int] | None:
    value = str(cursor or "").strip()
    if not value:
        return None
    try:
        phase, position, kind, seq = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        return int(phase), int(position), int(kind), int(seq)
    except (ValueError, TypeError) as exc:
        raise APIError(code="INVALID_REQUEST", message="invalid history cursor", status_code=400) from exc


def response_view(row: dict[str, Any]) -> dict[str, Any]:
    """A recorded response as a page shows it."""
    return {
        key: row.get(key)
        for key in ("response_id", "origin", "status", "outcome", "native_reason", "error", "started_at", "ended_at")
    }


def interaction_view(row: dict[str, Any], *, include_tool_input: bool) -> dict[str, Any] | None:
    """An open interaction as a page shows it: the contract's public half and the response it pauses.

    The adapter's replies and native answer keys stay on the server
    (:func:`~astrabox.core.service.orchestrator.engine.interaction_contract.public_interaction_view`).
    """
    view = public_interaction_view(row["contract"], include_tool_input=include_tool_input)
    if view is None:
        return None
    return {**view, "response_id": row["response_id"]}


#: Page states in which the runtime's last report describes a box it still runs in.
_REACHABLE = frozenset({SessionState.READY.value, "PROCESSING", "WAITING_INPUT"})


def _background_task_view(task: dict[str, Any], *, session_id: str, engine_kind: str) -> dict[str, Any]:
    """A background task as the API shows it: a child run by its public id, its engine reference private."""
    ref = task.get("child_engine_ref")
    return {
        "task_id": task["task_id"],
        "kind": task["kind"],
        "description": task["description"],
        "child_run_id": (
            public_child_run_id(session_id=session_id, engine_kind=engine_kind, engine_ref=str(ref))
            if ref
            else None
        ),
    }


def runtime_view_state(session: dict[str, Any], activity: dict[str, Any]) -> str:
    """The session's state as the page shows it.

    The lifecycle state while the session is not READY, recovery required
    while its runtime is unavailable, and otherwise what the runtime reports,
    with inputs the platform still holds counted as work. Background work
    alone leaves the session READY: no response runs, so the next message is
    sent as usual, and the work is listed apart (``background_tasks``).
    """
    lifecycle = str(session.get("state") or "")
    if lifecycle != SessionState.READY.value:
        return lifecycle
    if session.get("runtime_unavailable") or session.get("recovery_reason") == RUNTIME_PROTOCOL_INCOMPATIBLE:
        return SessionState.RECOVERY_REQUIRED.value
    status = str(session.get("runtime_status") or "idle")
    if status == "waiting" or activity["open_interactions"]:
        return "WAITING_INPUT"
    if status == "working" or activity["open_responses"] or activity["held_inputs"]:
        return "PROCESSING"
    return "READY"


class SessionRuntimeService:
    def __init__(
        self,
        *,
        sessions: SessionRepository,
        repo: SessionRuntimeRepository,
        feed: SessionFeed,
        host: ReaderHost,
        folds: ResponseFolds,
    ) -> None:
        self._sessions = sessions
        self._repo = repo
        self._feed = feed
        self._host = host
        self._folds = folds
        self._attachments = InputAttachmentRepository()

    # -- requests ----------------------------------------------------------

    def notification_health(self) -> dict[str, Any]:
        """The notification listener owned by this service, including its terminal state."""
        return self._feed.diagnostics()

    async def send(
        self,
        user: UserContext,
        session_id: str,
        content: str,
        *,
        client_message_id: str | None = None,
        attachments: Sequence[SentAttachment] = (),
        attachment_scope: str | None = None,
    ) -> dict[str, Any]:
        """Check a known startup prerequisite before accepting the owner's message.

        ``attachments`` are files the owner staged within ``attachment_scope``,
        in the order the message carries them.
        """
        session = await self._sessions.get_owned_session(session_id, str(user.user_id))
        if session is None:
            raise await self._not_accepting(session_id, str(user.user_id))
        require_environment_ownership(session)
        if (
            session.get("state") == SessionState.READY.value
            and session.get("agent_state") not in {AgentState.DELETING.value, AgentState.DELETED.value}
            and validated_user_action(session.get("startup_user_action")) is not None
        ):
            await require_session_user_prerequisites(session)
        return await self._accept(
            session_id,
            content,
            client_message_id=client_message_id,
            owner_user_id=str(user.user_id),
            author_user_id=str(user.user_id),
            source="console",
            actor=user,
            attachments=attachments,
            attachment_scope=attachment_scope,
            session=session,
        )

    async def stage_files(self, user: UserContext, session_id: str, uploads: Sequence[Any]) -> list[dict[str, Any]]:
        """Keep the files the owner uploads for a message of the conversation, until one sends them."""
        session = await self._sessions.get_owned_session(session_id, str(user.user_id))
        if session is None:
            raise await self._not_accepting(session_id, str(user.user_id))
        if not uploads or len(uploads) > MAX_ATTACHMENTS or any(
            not isinstance(upload, UploadFile) or not upload.filename for upload in uploads
        ):
            raise APIError(
                code="INVALID_REQUEST", status_code=400,
                message=f"upload 1 to {MAX_ATTACHMENTS} file parts, each with a filename",
            )
        entries: list[dict[str, Any]] = []
        for index, upload in enumerate(uploads, start=1):
            data = await upload.read(MAX_ATTACHMENT_BYTES + 1)
            name = attachment_name(upload.filename, fallback=f"attachment-{index}")
            require_attachment_size(name, len(data))
            entries.append({
                "owner_user_id": str(user.user_id),
                "scope": console_attachment_scope(session_id),
                "name": name,
                "media_type": str(upload.content_type or "").strip()
                or mimetypes.guess_type(name)[0] or "application/octet-stream",
                "data": data,
                "ttl": STAGED_TTL,
            })
        rows = await self._attachments.stage_many(entries)
        return [{key: row[key] for key in ("attachment_id", "name", "media_type", "size", "expires_at")} for row in rows]

    async def open_file(self, user: UserContext, session_id: str, attachment_id: str) -> tuple[Any, str, str]:
        """A file a message of the owner's conversation carried: its body, media type and name."""
        if await self._sessions.get_owned_session(session_id, str(user.user_id)) is None:
            raise APIError(code="NOT_FOUND", message="Resource not found", status_code=404)
        return await open_sent_file(user, session_id, attachment_id, repository=self._attachments)

    async def send_as(
        self,
        session_id: str,
        content: str,
        *,
        author_user_id: str | None,
        source: str,
        client_message_id: str | None = None,
        attachments: Sequence[SentAttachment] = (),
        attachment_scope: str | None = None,
        channel_context_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Accept a message a channel, schedule or agent call delivers; the caller authorized it.

        ``attachments`` are files ``author_user_id`` staged within ``attachment_scope``.
        """
        return await self._accept(
            session_id,
            content,
            client_message_id=client_message_id,
            owner_user_id=None,
            author_user_id=author_user_id,
            source=source,
            actor=None,
            attachments=attachments,
            attachment_scope=attachment_scope,
            channel_context_ids=channel_context_ids,
        )

    async def _accept(
        self,
        session_id: str,
        content: str,
        *,
        client_message_id: str | None,
        owner_user_id: str | None,
        author_user_id: str | None,
        source: str,
        actor: UserContext | None,
        attachments: Sequence[SentAttachment] = (),
        attachment_scope: str | None = None,
        session: dict[str, Any] | None = None,
        channel_context_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        if session is None:
            session = (
                await self._sessions.get_owned_session(session_id, owner_user_id)
                if owner_user_id is not None
                else await self._sessions.get_session(session_id)
            )
            if session is None:
                raise await self._not_accepting(session_id, owner_user_id)
            require_environment_ownership(session)
        from astrabox.core.service.environment_access import require_environment_access

        await require_environment_access(
            actor if actor is not None else UserContext(user_id=str(session["user_id"])),
            operation="input " + source,
        )
        await enforce_admission(
            AdmissionRequest(
                kind=ADMISSION_KIND_INPUT,
                user_id=str(owner_user_id or author_user_id or ""),
                session_id=session_id,
            )
        )
        input_id = str(uuid.uuid4())
        attachment_owner = owner_user_id or author_user_id
        if attachments and client_message_id and await self._repo.input_for_client_message(
            session_id, client_message_id,
        ) is not None:
            # A retry of an accepted message: its first acceptance took its files.
            attachments = ()
        if attachments:
            if len(attachments) > MAX_ATTACHMENTS or len({item.attachment_id for item in attachments}) != len(attachments):
                raise APIError(
                    code="INVALID_REQUEST", status_code=400,
                    message=f"a message carries up to {MAX_ATTACHMENTS} distinct attachments",
                )
            ids = [item.attachment_id for item in attachments]
            staged = await self._attachments.staged(
                ids, owner_user_id=str(attachment_owner or ""), scope=attachment_scope,
            )
            if len(staged) != len(attachments):
                raise APIError(
                    code="INPUT_ATTACHMENT_UNAVAILABLE", status_code=409,
                    message="An attachment expired or was already sent; upload it again",
                )
        accept_kwargs: dict[str, Any] = {
            "session_id": session_id,
            "input_id": input_id,
            "client_message_id": str(client_message_id or "").strip() or input_id,
            "content": content,
            "owner_user_id": owner_user_id,
            "author_user_id": author_user_id,
            "source": source,
            "attachments": [(item.attachment_id, item.kind) for item in attachments],
            "attachment_owner": attachment_owner,
        }
        if channel_context_ids:
            accept_kwargs["channel_context_ids"] = channel_context_ids
        coordination = get_persistence().coordination
        inline_lock = (
            isinstance(getattr(coordination, "_channel", None), str)
            and _accepts_kwarg(self._repo.accept_input, "lock_runtime")
        )
        if inline_lock:
            accepted = await self._repo.accept_input(lock_runtime=True, **accept_kwargs)
        else:
            async with coordination.runtime_lock(session_id):
                accepted = await self._repo.accept_input(**accept_kwargs)
        if accepted is None:
            raise await self._not_accepting(session_id, owner_user_id)
        row, created = accepted
        await self._host.ensure(session_id)
        return {
            "session_id": session_id,
            "input_id": row["input_id"],
            "client_message_id": row["client_message_id"],
            "accepted_at": row["created_at"],
            "state": row["state"],
            "failure": row.get("failure"),
            "duplicate": not created,
        }

    async def _not_accepting(self, session_id: str, owner_user_id: str | None) -> APIError:
        session = await self._sessions.get_session_including_deleted(session_id)
        if session is None or (owner_user_id is not None and session.get("user_id") != owner_user_id):
            return APIError(code="SESSION_NOT_FOUND", message="session not found", status_code=404)
        if session.get("recovery_reason") == RUNTIME_PROTOCOL_INCOMPATIBLE:
            return RuntimeProtocolError(str(session.get("last_error") or "Runtime protocol is incompatible."))
        if not session.get("deleted") and session.get("state") not in (
            SessionState.TERMINATED.value, SessionState.DELETED.value,
        ):
            return APIError(
                code="AGENT_DELETED",
                message="the conversation's Agent was deleted, so it takes no new messages",
                status_code=409,
            )
        state = "deleted" if session.get("deleted") else "terminated"
        return APIError(
            code="AGENT_RUNTIME_ERROR",
            message=f"conversation is unavailable because the session is {state}",
            status_code=409,
        )

    async def answer(
        self, user: UserContext, session_id: str, interaction_id: str, answer: dict[str, Any]
    ) -> dict[str, Any]:
        """Store a person's answer for the runtime; the reader hands it over."""
        _, interaction = await asyncio.gather(
            self._require_owner(user, session_id, execution=True),
            self._repo.get_interaction(session_id, interaction_id),
        )
        if interaction is None:
            raise APIError(code="INTERACTION_NOT_FOUND", message="interaction not found", status_code=404)
        if interaction["status"] != "open" or interaction.get("answer") is not None:
            raise APIError(
                code="INTERACTION_NOT_OPEN",
                message=f"interaction is {interaction['status']}",
                status_code=409,
            )
        contract = dict(interaction["contract"])
        validate_interaction_response(contract, answer)
        mode = resolve_interaction_permission_mode(contract, answer)
        answer_kwargs: dict[str, Any] = {
            "answer": answer,
            "answered_by": str(user.user_id),
        }
        fold_permission = bool(mode) and _accepts_kwarg(
            self._repo.request_answer, "permission_mode"
        )
        if fold_permission:
            answer_kwargs["permission_mode"] = mode
        if not await self._repo.request_answer(session_id, interaction_id, **answer_kwargs):
            raise APIError(code="INTERACTION_NOT_OPEN", message="interaction was answered or closed", status_code=409)
        if mode and not fold_permission:
            await self._sessions.set_permission_mode(session_id, mode)
        return {"session_id": session_id, "interaction_id": interaction_id, "answered": True}

    async def interrupt(self, user: UserContext, session_id: str) -> dict[str, Any]:
        """Ask the runtime to stop a response, without withdrawing accepted inputs.

        A response that is running but whose runtime has no connected reader
        cannot be reached. Held inputs without an open response also refuse
        the operation; ``idle`` means neither was observed.
        """
        await self._require_owner(user, session_id, execution=True)
        request_interrupt = getattr(self._repo, "request_interrupt", None)
        if callable(request_interrupt):
            status_kind, held = await request_interrupt(
                session_id, requested_by=str(user.user_id)
            )
            if status_kind == "accepted":
                return {"session_id": session_id, "status": "accepted"}
            if status_kind == "no_reader":
                raise APIError(
                    code="INTERRUPT_UNAVAILABLE",
                    message="the conversation's runtime is not connected, so nothing can stop the response",
                    status_code=409,
                )
            if status_kind == "pending_inputs":
                raise APIError(
                    code="PENDING_INPUTS_NOT_CANCELLED",
                    message=(
                        "No response is running to interrupt. Accepted messages were not withdrawn "
                        "and may still run; archive the conversation to take it offline."
                    ),
                    status_code=409,
                    data={"input_ids": held},
                )
            return {"session_id": session_id, "status": "idle"}
        await self._sessions.record_user_activity(session_id)
        if not await self._repo.open_response_ids(session_id):
            held = await self._repo.open_input_ids(session_id)
            if held:
                raise APIError(
                    code="PENDING_INPUTS_NOT_CANCELLED",
                    message=(
                        "No response is running to interrupt. Accepted messages were not withdrawn "
                        "and may still run; archive the conversation to take it offline."
                    ),
                    status_code=409,
                    data={"input_ids": held},
                )
            return {"session_id": session_id, "status": "idle"}
        control = await self._repo.request_control(
            session_id, kind="interrupt", target=None, requested_by=str(user.user_id)
        )
        if control is None:
            raise APIError(
                code="INTERRUPT_UNAVAILABLE",
                message="the conversation's runtime is not connected, so nothing can stop the response",
                status_code=409,
            )
        return {"session_id": session_id, "status": "accepted"}

    async def cancel_input(
        self, user: UserContext, session_id: str, input_id: str, *, allowed: set[str]
    ) -> dict[str, Any]:
        """Stop the work one input started, without stopping any input outside ``allowed``.

        The session's reader applies it (``SessionReader._cancel_input``):
        an input no runtime has received is withdrawn, a response answering
        only allowed inputs is interrupted, and inputs the runtime queued go
        with the response in progress when the runtime can drop them. The
        call waits briefly for a live reader's outcome: ``applied``, or a
        refusal with its reason. Without a live reader, the next reader
        applies it before delivering anything, and the call answers
        ``requested``.
        """
        await self._require_owner(user, session_id, execution=True)
        target = json.dumps({"input_id": input_id, "allowed": sorted(allowed | {input_id})})
        subscribe = getattr(self._feed, "subscribe", None)
        with (
            subscribe(session_id) if callable(subscribe) else contextlib.nullcontext()
        ) as subscription:
            control_id, live = await self._repo.request_control_for_reader(
                session_id, kind="cancel_input", target=target, requested_by=str(user.user_id)
            )
            if not live:
                return {"session_id": session_id, "input_id": input_id, "status": "requested"}
            deadline = time.monotonic() + _CANCEL_WAIT_S
            while time.monotonic() < deadline:
                control = await self._repo.get_control(session_id, control_id)
                state = str((control or {}).get("state") or "")
                if state == "done":
                    return {"session_id": session_id, "input_id": input_id, "status": "applied"}
                if state in ("failed", "expired"):
                    raise APIError(
                        code="CANCEL_REFUSED",
                        message=str((control or {}).get("error") or "the runtime did not apply the cancellation"),
                        status_code=409,
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if subscription is None:
                    await asyncio.sleep(min(_CANCEL_POLL_S, remaining))
                    continue
                wait_s = min(1.0, remaining)
                try:
                    async with asyncio.timeout(wait_s):
                        while True:
                            item = await subscription.get()
                            if isinstance(item, Resync) or (
                                isinstance(item, Notice)
                                and item.kind == "control"
                                and item.seq >= 1
                            ):
                                break
                except TimeoutError:
                    pass
        return {"session_id": session_id, "input_id": input_id, "status": "requested"}

    async def stop_child_run(self, user: UserContext, session_id: str, control_ref: str) -> dict[str, Any]:
        """Ask the runtime to stop one sub-agent, named by the runtime's own handle."""
        await self._require_owner(user, session_id, execution=True)
        if _accepts_kwarg(self._repo.request_control, "touch_user_activity"):
            control = await self._repo.request_control(
                session_id,
                kind="stop_child",
                target=control_ref,
                requested_by=str(user.user_id),
                touch_user_activity=True,
            )
        else:
            await self._sessions.record_user_activity(session_id)
            control = await self._repo.request_control(
                session_id, kind="stop_child", target=control_ref, requested_by=str(user.user_id)
            )
        if control is None:
            raise APIError(
                code="CHILD_RUN_CONTROL_UNAVAILABLE",
                message="the conversation's runtime is not connected, so nothing can stop the sub-agent",
                status_code=409,
            )
        return {"session_id": session_id, "status": "accepted"}

    async def stop_background_task(self, user: UserContext, session_id: str, task_id: str) -> dict[str, Any]:
        """Ask the runtime to stop one of the background tasks it last reported.

        The stop is accepted when the reader takes it; the task's end arrives
        as a runtime status that omits it.
        """
        await self._require_owner(user, session_id, execution=True)
        session = await self._sessions.get_session(session_id) or {}
        if task_id not in {str(task.get("task_id")) for task in session.get("runtime_background_tasks") or []}:
            raise APIError(
                code="BACKGROUND_TASK_NOT_FOUND",
                message="the conversation's runtime reports no running background task with this id",
                status_code=404,
            )
        control = await self._repo.request_control(
            session_id, kind="stop_background", target=task_id, requested_by=str(user.user_id)
        )
        if control is None:
            raise APIError(
                code="BACKGROUND_TASK_CONTROL_UNAVAILABLE",
                message="the conversation's runtime is not connected, so nothing can stop the background task",
                status_code=409,
            )
        return {"session_id": session_id, "task_id": task_id, "status": "accepted"}

    # -- reads -------------------------------------------------------------

    async def follow(self, user: UserContext, session_id: str, *, after_seq: int) -> AsyncIterator[dict[str, Any]]:
        await self._require_owner(user, session_id)
        return follow_output(self._feed, self._repo, session_id, after_seq=after_seq)

    async def history(
        self, user: UserContext, session_id: str, *, before: str | None = None, limit: int = _HISTORY_PAGE_LIMIT
    ) -> dict[str, Any]:
        """One page of the conversation as UI messages, with the log position it reflects.

        The page folds parts only through ``output_seq``; following from
        there adds the rest of an open response exactly once.
        """
        await self._require_owner(user, session_id)
        return await self.history_for(session_id, before=before, limit=limit)

    async def history_for(
        self, session_id: str, *, before: str | None = None, limit: int = _HISTORY_PAGE_LIMIT
    ) -> dict[str, Any]:
        output_seq, _cursor = await self._repo.resume_point(session_id)
        page = await self._repo.history_page(
            session_id, before=_decode_before(before), limit=max(1, min(int(limit), _HISTORY_PAGE_LIMIT)),
            through_seq=output_seq,
        )
        response_ids = [str(r["response_id"]) for r in page["responses"]]
        folded, interactions, carried = await asyncio.gather(
            self._folds.messages(session_id, page["responses"], through_seq=output_seq),
            self._repo.response_interactions(session_id, response_ids),
            self._attachments.described_for_inputs(
                session_id, [str(row["input_id"]) for row in page["inputs"]],
            ),
        )
        for row in page["inputs"]:
            if row["input_id"] in carried:
                files = carried[row["input_id"]]
                paths = attachment_paths(files, str(row["input_id"]))
                row["attachments"] = [file | {"path": path} for file, path in zip(files, paths, strict=True)]
        return {
            "messages": history_messages(page, folded, interactions),
            "has_more": page["has_more"],
            "before": _encode_before(page["before"]),
            "output_seq": output_seq,
        }

    async def runtime_view(self, session: dict[str, Any]) -> dict[str, Any]:
        """The runtime half of the session detail, and the output position it reflects.

        ``output_seq`` is read before the facts: a page that follows the output
        from it hears every part recorded after this view, so nothing that
        happens between the two reads is missed.
        """
        session_id = str(session["session_id"])
        snapshot_fn = getattr(self._repo, "activity_snapshot", None)
        if callable(snapshot_fn):
            output_seq, activity = await snapshot_fn(session_id)
        else:
            output_seq, _cursor = await self._repo.resume_point(session_id)
            activity = await self._repo.activity(session_id)
        waiting = [row for row in activity["open_interactions"] if row.get("answer") is None]
        last_response = activity["last_response"]
        state = runtime_view_state(session, activity)
        return {
            "state": state,
            "runtime_status": session.get("runtime_status"),
            "current_responses": [response_view(row) for row in activity["open_responses"]],
            "last_response": response_view(last_response) if last_response else None,
            "pending_interaction": interaction_view(waiting[0], include_tool_input=True) if waiting else None,
            "held_inputs": [
                {key: row.get(key) for key in ("input_id", "client_message_id", "content", "state", "created_at")}
                for row in activity["held_inputs"]
            ],
            # What the runtime last reported, while its box is reachable; a lost box ended its work.
            "background_tasks": [
                _background_task_view(task, session_id=session_id, engine_kind=str(session.get("engine_kind") or ""))
                for task in session.get("runtime_background_tasks") or []
            ]
            if state in _REACHABLE
            else [],
            "output_seq": output_seq,
        }

    async def _require_owner(self, user: UserContext, session_id: str, *, execution: bool = False) -> None:
        get_owner_env = getattr(self._sessions, "get_owner_and_environment", None)
        if callable(get_owner_env):
            owner_row = await get_owner_env(session_id)
            if not owner_row or str(owner_row.get("user_id") or "") != str(user.user_id):
                raise APIError(code="SESSION_NOT_FOUND", message="session not found", status_code=404)
            from astrabox.core.service.environment_access import require_environment_access

            await require_environment_access(user, operation="conversation interaction")
            if execution:
                require_environment_ownership(owner_row)
            return
        if await self._sessions.get_owner(session_id) != str(user.user_id):
            raise APIError(code="SESSION_NOT_FOUND", message="session not found", status_code=404)
        from astrabox.core.service.environment_access import require_environment_access

        await require_environment_access(user, operation="conversation interaction")
        if execution:
            session = await self._sessions.get_owned_session(session_id, str(user.user_id))
            if session is None:
                raise APIError(code="SESSION_NOT_FOUND", message="session not found", status_code=404)
            require_environment_ownership(session)
