"""Claude Code behind the runtime contract (``engine/runtime.py``).

The in-box runner (``sandbox_runner.py``) holds Claude's SDK session and
journals everything it does as numbered frames. This client reads that
journal through one :class:`RunnerLink` and reports it as runtime events:

* A response starts where Claude takes a platform input (the root
  ``UserMessage`` the runner journals at consumption) or where the runner marks
  an ``engine_boundary`` (Claude answering on its own, e.g. a finished
  background task). It ends at Claude's ``ResultMessage``, or at the runner's
  ``turn_interrupted`` when an interrupt raced the transcript.
* An input is admitted when Claude takes it: it is then in Claude's own
  transcript, which a replacement runtime resumes.
* A cursor is the runner process's ``boot_id`` and a position ``(seq, index)``:
  the ``index``-th event translated from journal frame ``seq``, or the whole
  frame once its last event is read. A frame read whole is passed over on a
  later replay however that replay translates it. Translation
  rebuilds the open response from the retained frames and restores native child
  identities from the SessionStore mirror. Child Agents can outlive a Result
  and its compacted journal prefix; their identity does not expire with it.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, get_args

from claude_agent_sdk import PermissionMode

from astrabox.common.logger.logger_factory import get_logger
from astrabox.core.service.orchestrator.engine.base import EngineCapabilityManifest
from astrabox.core.service.orchestrator.engine.claude_child_runs import (
    ClaudeChildIdentities,
    claude_task_child_ref,
)
from astrabox.core.service.orchestrator.engine.claude_code_background import stored_child_identities
from astrabox.core.service.orchestrator.engine.claude_interaction_codec import (
    build_claude_interaction_contract,
    claude_answer_fields,
)
from astrabox.core.service.orchestrator.engine.emissions import (
    InputConsumed,
    PrivateDiagnostic,
    TurnTerminal,
    emission_from_translated_frame,
)
from astrabox.core.service.orchestrator.engine.frame_translator import (
    ClaudeStreamCursor,
    claude_result_data,
    translate_claude_sdk_message,
)
from astrabox.core.service.orchestrator.engine.input_ids import input_response_message_id
from astrabox.core.service.orchestrator.engine.interaction_contract import (
    build_tool_approval_request_frame,
    validate_interaction_contract,
)
from astrabox.core.service.orchestrator.engine.runner_link import DeliveryCommand, RunnerLink
from astrabox.core.service.orchestrator.engine.runtime import (
    BackgroundTask,
    InputAdmitted,
    InputMessageObserved,
    InputRefused,
    InteractionClosed,
    InteractionNotOpen,
    InteractionOpened,
    OpenResponse,
    PendingInteraction,
    ResponseEnded,
    ResponseOutcome,
    ResponseOutput,
    ResponseStarted,
    RuntimeCursor,
    RuntimeCursorExpired,
    RuntimeDiagnostic,
    RuntimeEvent,
    RuntimeInput,
    RuntimeModelSwitchRestartRequired,
    RuntimeProtocolError,
    RuntimeState,
    RuntimeStatus,
    StatusChanged,
)

logger = get_logger(__name__)


def _background_tasks(tasks: Any) -> tuple[BackgroundTask, ...]:
    """The runner's open background tasks: Claude Code's task id, ``task_type`` and description of each.

    A task that is a child run carries the reference its child-run facts carry.
    """
    if tasks is None:
        return ()
    if not isinstance(tasks, list):
        raise RuntimeProtocolError(f"runner background tasks are not a list: {tasks!r}")
    out = []
    for task in tasks:
        task_id = str((task or {}).get("task_id") or "").strip() if isinstance(task, dict) else ""
        if not task_id:
            raise RuntimeProtocolError(f"runner background task has no task_id: {task!r}")
        task_type = str(task.get("task_type") or "")
        out.append(
            BackgroundTask(
                task_id,
                task_type,
                str(task.get("description") or ""),
                claude_task_child_ref(task_id, task_type),
            )
        )
    return tuple(out)

_ABORTED_TERMINAL_REASONS = frozenset({"aborted_streaming", "aborted_tools"})
#: The SDK's verdict on an assistant message whose request was refused for its
#: credential (``AssistantMessageError``). With no login at all the CLI makes
#: no request and still answers with it.
_AUTHENTICATION_FAILED = "authentication_failed"
#: The error a response ends with when Claude Code, signing in inside its
#: sandbox, has no login there that Anthropic accepts.
CLAUDE_LOGIN_REQUIRED = "CLAUDE_LOGIN_REQUIRED"
#: A frame index past every event one frame can produce: "after this whole frame".
_WHOLE_FRAME = 1 << 30


def interaction_record(
    *, interaction_id: str, response_id: str, tool_use_id: str, tool_name: str, tool_input: Any
) -> dict[str, Any]:
    """The platform interaction record for one runner gate.

    Built only from the gate's own frame, so reading the frame again builds
    the same record.
    """
    contract = build_claude_interaction_contract(
        tool_name=tool_name, input_payload=dict(tool_input) if isinstance(tool_input, dict) else {}
    )
    try:
        validate_interaction_contract(contract)
    except ValueError as exc:
        raise RuntimeProtocolError(f"runner interaction contract is invalid: {exc}") from exc
    record: dict[str, Any] = {"interaction_id": interaction_id, "response_id": response_id, **contract}
    if tool_use_id:
        record["tool_call_id"] = tool_use_id
    return record


def login_required_error(sign_in_hint: str, result: dict[str, Any]) -> dict[str, Any]:
    """The response error for a run Claude Code ended for want of a login in its sandbox.

    Built from the Result alone and the conversation's sign-in instructions,
    so reading the Result again builds the same error. Claude Code's own
    words follow, as it gave them.
    """
    said = str(result.get("result") or "").strip() or "; ".join(
        str(item) for item in result.get("errors") or [] if str(item).strip()
    )
    return dict(
        code=CLAUDE_LOGIN_REQUIRED,
        message=f"{sign_in_hint} (Claude Code: {said})" if said else sign_in_hint,
    )


class _Translation:
    """Runner frames to runtime events, retaining interrupted stream attribution.

    ``sign_in_hint`` is set for a Claude Code that signs in inside its sandbox:
    a response whose request Claude Code refused for want of a usable login
    (an assistant message with the SDK's ``authentication_failed``) then ends
    with :data:`CLAUDE_LOGIN_REQUIRED` and these instructions.
    """

    def __init__(self, *, sign_in_hint: str | None = None) -> None:
        self.sign_in_hint = sign_in_hint
        #: The open response's request was refused for its login.
        self.login_refused = False
        self.children = ClaudeChildIdentities()
        self.stream = ClaudeStreamCursor(child_identities=self.children)
        #: The open response and how to interrupt it (the runner's command or response id).
        self.response_id: str | None = None
        self.interrupt_target: str | None = None
        self.input_ids: tuple[str, ...] = ()
        #: Interrupt ACK ends the response before its native stream can drain.
        self.interrupted_response_id: str | None = None
        #: The open response's browser message was closed at an interaction and
        #: reopens with its next part.
        self.closed_for_interaction = False
        self.interactions: dict[str, dict[str, Any]] = {}
        self.engine_session_key: str | None = None

    def translate(self, frame: dict[str, Any]) -> list[RuntimeEvent]:
        op = frame.get("op")
        if op == "event":
            return self._event(frame)
        if op == "interaction":
            return self._interaction(frame)
        if op == "interaction_closed":
            interaction_id = str(frame.get("interaction_id") or "").strip()
            reason = frame.get("reason")
            if not interaction_id or reason not in ("answered", "expired"):
                raise RuntimeProtocolError(f"runner interaction closure is invalid: {frame!r}")
            self.interactions.pop(interaction_id, None)
            return [InteractionClosed(None, interaction_id, reason)]
        if op == "status":
            state = frame.get("state")
            status: RuntimeStatus
            if state == "busy":
                status = "working"
            elif state == "background":
                status = "background"
            elif state == "idle":
                status = "idle"
            else:
                raise RuntimeProtocolError(f"runner status has an unknown state {state!r}")
            return [StatusChanged(None, status, _background_tasks(frame.get("tasks")))]
        if op == "turn_interrupted":
            if self.response_id is None or frame.get("command_id") != self.interrupt_target:
                return []
            response_id = self.response_id
            events = self._end("cancelled", "interrupted", usage=None, error=None, parts=[_finish("other")])
            self.interrupted_response_id = response_id
            return events
        if op == "error":
            # The runner's process report (``sandbox_runner._process_report``)
            # holds the CLI's stderr, so it goes to operators and the person
            # is told ``detail``.
            process = frame.get("process")
            if not isinstance(process, dict):
                raise RuntimeProtocolError(f"runner error carries no process report: {frame!r}")
            error = {"code": str(frame.get("error_class") or "RUNNER_ERROR"), "message": str(frame.get("detail") or "")}
            events: list[RuntimeEvent] = [RuntimeDiagnostic(None, "claude_code.runner_error", dict(frame))]
            if self.response_id is not None:
                events += self._end(
                    "failed", error["code"], usage=None, error=error,
                    parts=[{"type": "error", "errorText": error["message"] or error["code"]}, _finish("error")],
                    diagnostic=dict(process),
                )
            return events
        if op == "input_ack":
            return []
        if op in {"input_completed", "input_refused"}:
            input_id = str(frame.get("input_id") or "").strip()
            if not input_id:
                raise RuntimeProtocolError("native command receipt has no platform input identity")
            if op == "input_completed":
                return [InputAdmitted(None, input_id)]
            return [InputRefused(None, input_id, _command_failure(frame.get("native")))]
        return [RuntimeDiagnostic(None, f"claude_code.unknown_op.{op}", dict(frame))]

    # -- frames ------------------------------------------------------------

    def _event(self, frame: dict[str, Any]) -> list[RuntimeEvent]:
        message = frame.get("message")
        if not isinstance(message, dict):
            return [RuntimeDiagnostic(None, "claude_code.unserialized_event", dict(frame))]
        self._observe_session_key(message)
        if (
            self.sign_in_hint is not None
            and self.response_id is not None
            and message.get("__sdk_type") == "AssistantMessage"
            and message.get("parent_tool_use_id") is None
            and message.get("error") == _AUTHENTICATION_FAILED
        ):
            self.login_refused = True
        if message.get("__sdk_type") == "ConversationResetMessage":
            # session_id is outgoing; new_conversation_id is a UI identity,
            # not a resume key. The next native message supplies the new key.
            self.engine_session_key = None
            self.interrupted_response_id = None
        greeting = _session_start_message(message)
        if greeting is not None:
            return self._greeting(*greeting)
        if message.get("__sdk_type") == "ResultMessage" and (
            (self.response_id is None and self.interrupted_response_id is None)
            or frame.get("unadmitted_result_input_ids")
        ):
            return self._standalone_result(message, frame)
        if (
            message.get("__sdk_type") == "AssistantMessage"
            and message.get("parent_tool_use_id") is None
            and self.response_id is None and frame.get("engine_boundary") is not True
            and self.interrupted_response_id is None
        ):
            return self._native_output({"type": "data-raw-event", "data": {
                "event_type": "claude_code.sdk", "subtype": "assistant", "raw": dict(message),
            }}, message, frame, standalone=True)
        events: list[RuntimeEvent] = []
        if frame.get("engine_boundary") is True:
            response_id = str(message.get("uuid") or "").strip()
            events += self._start(response_id, "engine", (), interrupt_target=response_id)
        for translated in translate_claude_sdk_message(
            message, envelope_seq=int(frame["seq"]), cursor=self.stream
        ):
            emission = emission_from_translated_frame(translated)
            if isinstance(emission, InputConsumed):
                additional_input = self.response_id is not None
                events += [InputMessageObserved(None, emission.input_id), InputAdmitted(None, emission.input_id)]
                events += self._start(
                    emission.response_message_id, "input", (emission.input_id,),
                    interrupt_target=emission.input_id,
                )
                consumed = emission.as_frame()
                consumed["data"]["responseMessageId"] = self.response_id
                # A queued input can steer the open native response. Keep its
                # receipt in that response at the point the engine took it.
                consumed["transient"] = not additional_input
                events.append(ResponseOutput(None, self.response_id, consumed))
            elif isinstance(emission, PrivateDiagnostic):
                events.append(RuntimeDiagnostic(None, f"{emission.event_type}.{emission.subtype}", emission.raw))
            elif isinstance(emission, TurnTerminal):
                events += self._result(message, translated)
            else:
                tail_response_id = (
                    self.interrupted_response_id
                    if message.get("__sdk_type") in {"StreamEvent", "AssistantMessage"}
                    and message.get("parent_tool_use_id") is None
                    else None
                )
                events += self._output(emission.as_frame(), tail_response_id=tail_response_id)
        return events

    def _standalone_result(self, message: dict[str, Any], frame: dict[str, Any]) -> list[RuntimeEvent]:
        """Present a native result without inventing a model turn or an input association."""
        parts: list[dict[str, Any]] = []
        text = message.get("result")
        if not text and isinstance(message.get("errors"), list):
            text = "\n".join(item for item in message["errors"] if isinstance(item, str))
        if isinstance(text, str) and text:
            block = str(message.get("uuid") or frame["seq"]) + ":text"
            parts += [
                {"type": "text-start", "id": block},
                {"type": "text-delta", "id": block, "delta": text},
                {"type": "text-end", "id": block},
            ]
        parts.append({"type": "data-raw-event", "data": {
            "event_type": "claude_code.sdk", "subtype": "result", "raw": dict(message),
        }})
        return self._native_output(parts, message, frame, standalone=True)

    def _native_output(
        self, parts: dict[str, Any] | list[dict[str, Any]], message: dict[str, Any], frame: dict[str, Any],
        *, standalone: bool = False,
    ) -> list[RuntimeEvent]:
        parts = [parts] if isinstance(parts, dict) else parts
        if self.response_id is not None and not standalone:
            return [ResponseOutput(None, self.response_id, part) for part in parts]
        data = message.get("data")
        native_id = str(message.get("uuid") or (data.get("uuid") if isinstance(data, dict) else "") or frame["seq"])
        response_id = f"claude-native:{native_id}"
        input_ids = tuple(str(value) for value in frame.get("unadmitted_result_input_ids") or ())
        outcome: ResponseOutcome = "failed" if message.get("is_error") is True else "completed"
        chunks = [
            {"type": "start", "messageId": response_id, "messageMetadata": {
                "native_message": True, "response_id": response_id, "input_ids": list(input_ids),
            }},
            *parts, _finish("error" if outcome == "failed" else "stop"),
        ]
        native_reason = str(message.get("terminal_reason") or message.get("subtype") or message.get("type") or "") or None
        return [
            *[InputMessageObserved(None, input_id) for input_id in input_ids],
            ResponseStarted(None, response_id, "input" if input_ids else "engine", input_ids),
            *[ResponseOutput(None, response_id, part) for part in chunks],
            ResponseEnded(None, response_id, outcome, native_reason),
        ]

    def _interaction(self, frame: dict[str, Any]) -> list[RuntimeEvent]:
        interaction_id = str(frame.get("interaction_id") or "").strip()
        events: list[RuntimeEvent] = []
        boundary = frame.get("engine_boundary") is True
        if boundary:
            resumed_id = str(frame.get("response_id") or "").strip()
            if not resumed_id or self.response_id is not None:
                raise RuntimeProtocolError(f"resumed tool boundary conflicts with the open response: {frame!r}")
            events += self._start(resumed_id, "engine", (), interrupt_target=resumed_id)
        response_id = self.response_id
        if not interaction_id or response_id is None:
            raise RuntimeProtocolError(f"runner interaction outside a response: {frame!r}")
        record = interaction_record(
            interaction_id=interaction_id,
            response_id=response_id,
            tool_use_id=str(frame.get("tool_use_id") or "").strip(),
            tool_name=str(frame.get("tool_name") or "").strip(),
            tool_input=frame.get("tool_input"),
        )
        self.interactions[interaction_id] = record
        parts = []
        if boundary:
            # The SDK can reissue this intent before assistant output on resume.
            parts.append({
                "type": "tool-input-available",
                "toolCallId": str(frame.get("tool_use_id") or ""),
                "toolName": str(frame.get("tool_name") or ""),
                "input": frame.get("tool_input"),
            })
        approval = build_tool_approval_request_frame(record)
        if approval is not None:
            parts.append(approval)
        parts += [{"type": "data-interaction", "data": dict(record)}, _finish("tool-calls")]
        # A second request while the first still waits arrives in a message
        # the first one closed.
        events += self._reopen()
        events.append(InteractionOpened(None, response_id, interaction_id, record))
        events += [ResponseOutput(None, response_id, part) for part in parts]
        events.append(StatusChanged(None, "waiting"))
        self.closed_for_interaction = True
        return events

    def _result(self, message: dict[str, Any], terminal: dict[str, Any]) -> list[RuntimeEvent]:
        login_refused, self.login_refused = self.login_refused, False
        if self.response_id is None:
            self.interrupted_response_id = None
            return [RuntimeDiagnostic(None, "claude_code.result_outside_response", dict(message))]
        terminal_reason = str(message.get("terminal_reason") or "").strip()
        finish_reason = str(terminal.get("finishReason") or "")
        outcome: ResponseOutcome
        if terminal_reason in _ABORTED_TERMINAL_REASONS:
            outcome, reason = "cancelled", "other"
        elif finish_reason == "stop":
            outcome, reason = "completed", "stop"
        else:
            outcome, reason = "failed", "error"
        error = terminal.get("error") if outcome == "failed" else None
        if outcome == "failed" and login_refused and self.sign_in_hint is not None:
            error = login_required_error(self.sign_in_hint, message)
        parts: list[dict[str, Any]] = [{"type": "data-result", "data": claude_result_data(message)}]
        if error:
            parts.append({"type": "error", "errorText": str(error.get("message") or error.get("code") or "")})
        parts.append(_finish(reason))
        events: list[RuntimeEvent] = []
        if terminal.get("__interaction_closed") is True:
            events += [
                InteractionClosed(None, interaction_id, "expired")
                for interaction_id, record in self.interactions.items()
                if record["response_id"] == self.response_id
            ]
        return events + self._end(
            outcome,
            terminal_reason or str(message.get("subtype") or "") or None,
            usage=message.get("usage") if isinstance(message.get("usage"), dict) else None,
            error=error if isinstance(error, dict) else None,
            parts=parts,
        )

    def _greeting(self, event_id: str, text: str) -> list[RuntimeEvent]:
        """A SessionStart hook's message for the person, as the engine's own response."""
        block = f"{event_id}:text"
        parts = [
            {"type": "text-start", "id": block},
            {"type": "text-delta", "id": block, "delta": text},
            {"type": "text-end", "id": block},
        ]
        if self.response_id is not None:
            return self._reopen() + [ResponseOutput(None, self.response_id, part) for part in parts]
        events = self._start(event_id, "engine", (), interrupt_target=event_id, channel_delivery=False)
        return events + self._end("completed", "session_start", usage=None, error=None, parts=[*parts, _finish("stop")])

    # -- response boundaries -----------------------------------------------

    def _start(
        self, response_id: str, origin: Any, input_ids: tuple[str, ...], *, interrupt_target: str,
        channel_delivery: bool = True,
    ) -> list[RuntimeEvent]:
        if not response_id:
            raise RuntimeProtocolError("a Claude response needs an id")
        if self.response_id is not None:
            # An input the engine takes before the open response's Result is
            # answered within that response (the next Result ends both), so it
            # joins the open response instead of replacing it unended.
            if not input_ids:
                return []
            self.input_ids = tuple(dict.fromkeys((*self.input_ids, *input_ids)))
            return [
                ResponseStarted(None, self.response_id, origin, input_ids),
                ResponseOutput(None, self.response_id, {
                    "type": "message-metadata",
                    "messageMetadata": {"input_ids": list(self.input_ids)},
                }),
            ]
        self.response_id = response_id
        self.interrupt_target = interrupt_target
        self.input_ids = input_ids
        self.interrupted_response_id = None
        self.closed_for_interaction = False
        self.stream = ClaudeStreamCursor(child_identities=self.children)
        start = {
            "type": "start",
            "messageId": response_id,
            "messageMetadata": {"response_id": response_id, "input_ids": list(input_ids), "origin": origin},
        }
        return [
            ResponseStarted(None, response_id, origin, input_ids),
            ResponseOutput(None, response_id, start, channel_delivery=channel_delivery),
        ]

    def _end(
        self,
        outcome: ResponseOutcome,
        native_reason: str | None,
        *,
        usage: dict[str, Any] | None,
        error: dict[str, Any] | None,
        parts: list[dict[str, Any]],
        diagnostic: dict[str, Any] | None = None,
    ) -> list[RuntimeEvent]:
        response_id = self.response_id
        assert response_id is not None
        events = self._reopen()
        events += [ResponseOutput(None, response_id, part) for part in parts]
        events.append(
            ResponseEnded(None, response_id, outcome, native_reason, usage, error, diagnostic=diagnostic)
        )
        self.interactions = {k: v for k, v in self.interactions.items() if v["response_id"] != response_id}
        self.login_refused = False
        self.response_id = None
        self.interrupt_target = None
        self.input_ids = ()
        self.closed_for_interaction = False
        return events

    def _output(self, part: dict[str, Any], *, tail_response_id: str | None = None) -> list[RuntimeEvent]:
        events = self._reopen()
        events.append(ResponseOutput(None, self.response_id or tail_response_id, part))
        return events

    def _reopen(self) -> list[RuntimeEvent]:
        """Reopen the browser message an interaction closed, once the response continues."""
        if not self.closed_for_interaction or self.response_id is None:
            return []
        self.closed_for_interaction = False
        return [
            StatusChanged(None, "working"),
            ResponseOutput(None, self.response_id, {"type": "start", "messageId": self.response_id}),
        ]

    def _observe_session_key(self, message: dict[str, Any]) -> None:
        # Init names a process's planned conversation before any transcript
        # exists. Native output carries a resumable conversation's identity;
        # SessionStore also commits its main key with the first durable batch.
        if message.get("__sdk_type") not in {"ResultMessage", "StreamEvent"}:
            return
        key = str(message.get("session_id") or "").strip()
        if key:
            self.engine_session_key = key


def _session_start_message(message: dict[str, Any]) -> tuple[str, str] | None:
    """``(event uuid, text)`` of a SessionStart hook's ``systemMessage``, if this is one.

    A hook's JSON output may carry ``systemMessage``, which the SDK reports in
    a ``HookEventMessage`` of subtype ``hook_response``; plain stdout carries
    no message for the person.
    """
    if (
        message.get("__sdk_type") != "HookEventMessage"
        or message.get("subtype") != "hook_response"
        or message.get("hook_event_name") != "SessionStart"
    ):
        return None
    data = message.get("data")
    output = data.get("output") if isinstance(data, dict) else None
    if not isinstance(output, str) or not output.strip():
        return None
    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        return None
    content = payload.get("systemMessage") if isinstance(payload, dict) else None
    event_id = str(message.get("uuid") or "").strip()
    if not isinstance(content, str) or not content.strip() or not event_id:
        return None
    return f"session-start:{event_id}", content


def _finish(reason: str) -> dict[str, Any]:
    return {"type": "finish", "finishReason": reason}


def _command_failure(native: Any) -> dict[str, Any]:
    native = native if isinstance(native, dict) else {}
    state = str(native.get("state") or "refused")
    return {"code": state, "message": f"Native command {state}", "native": native}


class ClaudeRuntimeClient:
    """One reader's connection to one Claude session in its box."""

    engine_kind = "claude_code"

    def __init__(
        self,
        link: RunnerLink,
        *,
        session_id: str,
        hello: dict[str, Any],
        resume_session_key: str | None,
        sign_in_hint: str | None = None,
    ) -> None:
        boot_id = str(hello.get("boot_id") or "").strip()
        if not boot_id:
            raise RuntimeProtocolError("the runner's hello names no boot id")
        self._link = link
        self._session_id = session_id
        self._boot_id = boot_id
        self._runtime_versions = dict(hello.get("engine_contract", {}).get("runtime_versions") or {})
        self._translation = _Translation(sign_in_hint=sign_in_hint)
        self._translation.engine_session_key = resume_session_key
        raw_seq = hello.get("last_delivery_sequence")
        if raw_seq is not None and (isinstance(raw_seq, bool) or not isinstance(raw_seq, int)):
            raise RuntimeProtocolError(
                f"the runner's hello has an invalid last_delivery_sequence: {raw_seq!r}"
            )
        self._next_sequence: int | None = None if raw_seq is None else raw_seq + 1
        self._submit_lock = asyncio.Lock()
        self._reading = False
        self._children_restored = False

    @property
    def is_live(self) -> bool:
        return self._link.is_live

    @property
    def engine_session_key(self) -> str | None:
        return self._translation.engine_session_key

    @staticmethod
    def _sdk_content(item: RuntimeInput) -> str | list[dict[str, Any]]:
        if not item.content_blocks:
            return item.content
        blocks: list[dict[str, Any]] = []
        for block in item.content_blocks:
            block_type = str(block.get("type") or "").strip()
            if block_type == "text":
                blocks.append({"type": "text", "text": str(block.get("text") or "")})
            elif block_type == "image":
                source = block.get("source") or {}
                blocks.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": str(source.get("media_type") or ""),
                            "data": str(source.get("data") or ""),
                        },
                    }
                )
            elif block_type == "document":
                source = block.get("source") or {}
                media_type = str(source.get("media_type") or "")
                raw_data = str(source.get("data") or "")
                if media_type == "text/plain":
                    decoded_text = base64.b64decode(raw_data).decode(
                        "utf-8", errors="replace"
                    )
                    doc_block: dict[str, Any] = {
                        "type": "document",
                        "source": {
                            "type": "text",
                            "media_type": "text/plain",
                            "data": decoded_text,
                        },
                    }
                else:
                    doc_block = {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": raw_data,
                        },
                    }
                filename = str(block.get("filename") or "").strip()
                if filename:
                    doc_block["title"] = filename
                blocks.append(doc_block)
        return blocks or item.content

    async def submit(self, item: RuntimeInput) -> None:
        sdk_input = {
            "type": "user",
            "message": {"role": "user", "content": self._sdk_content(item)},
            "parent_tool_use_id": None,
            "session_id": self._session_id,
            "uuid": str(uuid.UUID(item.input_id)),
        }
        async with self._submit_lock:
            if self._next_sequence is None:
                self._next_sequence = int((await self._link.state()).get("last_delivery_sequence") or 0) + 1
            sequence, self._next_sequence = self._next_sequence, self._next_sequence + 1
            await self._link.deliver(
                DeliveryCommand(
                    command_id=item.input_id, session_id=self._session_id, sequence=sequence, sdk_input=sdk_input
                )
            )

    async def events(self, *, after: RuntimeCursor | None) -> AsyncIterator[RuntimeEvent]:
        if after is not None and after.generation != self._boot_id:
            raise RuntimeCursorExpired(f"cursor from runner boot {after.generation!r}, runner is {self._boot_id!r}")
        # Refused before taking the link, so the reader can reconcile and ask again.
        if self._reading:
            raise RuntimeError("a Claude runtime client serves one event stream")
        self._reading = True
        through = (
            (int(after.position.get("seq", 0)), int(after.position.get("index", _WHOLE_FRAME)))
            if after is not None
            else (0, _WHOLE_FRAME)
        )
        first_retained: int | None = None
        try:
            async for frame in self._link.frames():
                if frame.get("op") == "gap":
                    first = frame.get("first_retained_sequence")
                    if not isinstance(first, int) or first > through[0] + 1:
                        raise RuntimeCursorExpired(f"the runner no longer retains frames after {through[0]}")
                    first_retained = first
                    continue
                if not self._children_restored:
                    await self._restore_children()
                raw_seq = frame.get("seq")
                if isinstance(raw_seq, bool) or not isinstance(raw_seq, int):
                    raise RuntimeProtocolError(f"runner frame has invalid seq: {frame!r}")
                seq = raw_seq
                if (
                    seq == first_retained == through[0] and through[1] < _WHOLE_FRAME
                    and self._translation.response_id is None
                    and isinstance(frame.get("message"), dict)
                    and frame["message"].get("__sdk_type") == "ResultMessage"
                ):
                    response_id = await self._recorded_result(frame, after)
                    yield RuntimeDiagnostic(
                        RuntimeCursor(self._boot_id, {"seq": seq, "index": _WHOLE_FRAME}),
                        "claude_code.compacted_result_committed",
                        {"seq": seq, "response_id": response_id},
                    )
                    continue
                events = self._translation.translate(frame)
                for index, event in enumerate(events):
                    if (seq, index) <= through:
                        continue
                    position = _WHOLE_FRAME if index == len(events) - 1 else index
                    cursor = RuntimeCursor(self._boot_id, {"seq": seq, "index": position})
                    yield dataclasses.replace(event, cursor=cursor)
            if (fault := self._link.protocol_fault) is not None:
                raise RuntimeProtocolError(fault)
        finally:
            self._reading = False

    async def _recorded_result(self, frame: dict[str, Any], after: RuntimeCursor | None) -> str:
        """Prove a contextless retained Result was already committed in full.

        Its cursor, terminal output and ended response are one durable reader
        checkpoint. A cursor that counted the final event must not reinterpret
        that Result as a standalone reply after its opening frames were removed.
        An incomplete or different checkpoint cannot establish that proof.
        """
        from astrabox.persistence.repository.session_runtime_repository import SessionRuntimeRepository

        repo = SessionRuntimeRepository()
        (output_seq, stored_cursor), activity = await asyncio.gather(
            repo.resume_point(self._session_id),
            repo.activity(self._session_id),
        )
        response = activity["last_response"]
        failure = (
            f"Claude compacted Result at {frame['seq']} has no matching committed terminal checkpoint; "
            "cannot apply its event index without the original response context"
        )
        if (
            after is None or stored_cursor != after.as_json() or activity["open_responses"]
            or response is None or frame.get("unadmitted_result_input_ids")
        ):
            raise RuntimeProtocolError(failure)
        response_id = str(response["response_id"])
        tail, _ = await repo.response_output_tail(self._session_id, response_id, limit=3)
        probe = _Translation(sign_in_hint=self._translation.sign_in_hint)
        # Whether the run's request was refused for its login is told by frames
        # the runner has dropped; the committed error says which it was.
        probe.login_refused = (response.get("error") or {}).get("code") == CLAUDE_LOGIN_REQUIRED
        probe.response_id = response_id
        probe.stream.emitted_text = True
        terminal = list(translate_claude_sdk_message(
            frame["message"], envelope_seq=int(frame["seq"]), cursor=probe.stream,
        ))[-1]
        expected = probe._result(frame["message"], terminal)
        parts = [event.frame for event in expected if isinstance(event, ResponseOutput)]
        ended = expected[-1]
        assert isinstance(ended, ResponseEnded)
        if (
            len(tail) < len(parts) or int(tail[-1]["seq"]) != output_seq
            or [row["part"] for row in tail[-len(parts):]] != parts
            or any(response[name] != getattr(ended, name) for name in ("outcome", "native_reason", "usage", "error"))
        ):
            raise RuntimeProtocolError(failure)
        return response_id

    async def _restore_children(self) -> None:
        """Read after the ordered replay gap, whose removed prefix is already stored."""
        from astrabox.persistence.repository.session_read_repository import SessionReadRepository
        from astrabox.persistence.repository.transcript_entry_repository import TranscriptEntryRepository

        main, scopes = await asyncio.gather(
            TranscriptEntryRepository().load_subpath_entries_by_platform_session(
                self._session_id, subpath=None
            ),
            SessionReadRepository().child_transcript_scopes(self._session_id),
        )
        children, faults = stored_child_identities(main, scopes)
        for fault in faults:
            logger.warning("session %s restores no identity for unreadable Claude child data: %s",
                           self._session_id, fault)
        self._translation.children = children
        self._translation.stream.child_identities = children
        self._children_restored = True

    async def state(self) -> RuntimeState:
        snapshot = await self._link.state()
        if snapshot.get("boot_id") != self._boot_id:
            raise RuntimeCursorExpired("the runner restarted while this client was connected")
        running = [str(i) for i in snapshot.get("running_input_ids") or []]
        engine_response = str(snapshot.get("engine_response_id") or "").strip()
        open_responses: tuple[OpenResponse, ...] = ()
        response_id: str | None = None
        if engine_response:
            response_id = engine_response
            open_responses = (OpenResponse(engine_response, "engine"),)
        elif running:
            response_id = input_response_message_id(running[0])
            open_responses = (OpenResponse(response_id, "input", tuple(running)),)
        pending_items: list[PendingInteraction] = []
        raw_pending = snapshot.get("pending_interactions")
        if raw_pending is not None and not isinstance(raw_pending, list):
            raise RuntimeProtocolError(
                f"runner snapshot pending_interactions is not a list: {raw_pending!r}"
            )
        for item in raw_pending or []:
            if not isinstance(item, dict):
                raise RuntimeProtocolError(
                    f"runner snapshot pending interaction is invalid: {item!r}"
                )
            interaction_id = str(item.get("interaction_id") or "").strip()
            if not interaction_id:
                raise RuntimeProtocolError(
                    f"runner snapshot pending interaction has no interaction_id: {item!r}"
                )
            if response_id is None:
                raise RuntimeProtocolError("runner snapshot has a pending interaction without an open response")
            pending_items.append(
                PendingInteraction(
                    response_id,
                    interaction_id,
                    interaction_record(
                        interaction_id=interaction_id,
                        response_id=response_id,
                        tool_use_id=str(item.get("tool_use_id") or ""),
                        tool_name=str(item.get("tool_name") or ""),
                        tool_input=item.get("tool_input"),
                    ),
                )
            )
        pending = tuple(pending_items)
        background = _background_tasks(snapshot.get("background_tasks"))
        status: RuntimeStatus = (
            "waiting" if pending else "working" if snapshot.get("busy") else "background" if background else "idle"
        )
        run_start = snapshot.get("run_start_seq")
        # Replay the open response and any earlier SDK events still awaiting custody.
        through = int(run_start) - 1 if isinstance(run_start, int) else int(snapshot.get("last_seq") or 0)
        if "first_unpersisted_event_seq" not in snapshot:
            raise RuntimeProtocolError("runner snapshot omits first_unpersisted_event_seq")
        unpersisted = snapshot["first_unpersisted_event_seq"]
        if unpersisted is not None:
            if isinstance(unpersisted, bool) or not isinstance(unpersisted, int):
                raise RuntimeProtocolError(
                    f"runner snapshot has invalid first_unpersisted_event_seq: {unpersisted!r}"
                )
            through = min(through, unpersisted - 1)
        return RuntimeState(
            status=status,
            open_responses=open_responses,
            pending_interactions=pending,
            queued_input_ids=tuple(str(i) for i in snapshot.get("queued_input_ids") or []),
            admitted_input_ids=tuple(dict.fromkeys(
                str(i)
                for key in ("consumed_input_ids", "completed_input_ids")
                for i in snapshot.get(key) or []
            )),
            refused_inputs=tuple(
                InputRefused(None, str(input_id), _command_failure(native))
                for input_id, native in (snapshot.get("refused_inputs") or {}).items()
            ),
            cursor=RuntimeCursor(self._boot_id, {"seq": through, "index": _WHOLE_FRAME}),
            closed_interactions=tuple(
                InteractionClosed(None, str(interaction_id), reason)
                for key, reason in (("answered_interaction_ids", "answered"), ("expired_interaction_ids", "expired"))
                for interaction_id in snapshot.get(key) or []
            ),
            background_tasks=background,
        )

    async def answer(self, interaction_id: str, response: dict[str, Any]) -> None:
        # Answer delivery can precede journal replay on a new reader. The
        # runner's pending gate, not this reader's cache, owns the contract.
        state = await self.state()
        for item in state.closed_interactions:
            if item.interaction_id == interaction_id:
                if item.reason == "answered":
                    return
                raise InteractionNotOpen(interaction_id)
        pending = next(
            (item for item in state.pending_interactions if item.interaction_id == interaction_id),
            None,
        )
        if pending is None:
            raise InteractionNotOpen(interaction_id)
        choice, updated_input, message = claude_answer_fields(pending.contract, response)
        if choice == "allow":
            accepted = await self._link.answer(interaction_id, "allow", updated_input=updated_input)
        else:
            accepted = await self._link.answer(interaction_id, "deny", message=message or "user denied")
        if not accepted:
            raise InteractionNotOpen(interaction_id)

    async def interrupt(self, *, cancel_queued: bool = False) -> None:
        if cancel_queued:
            raise NotImplementedError("Claude's runner interrupts only the response in progress")
        # The runner owns the active target even before this reader replays it.
        state = await self.state()
        if not state.open_responses:
            return
        response = state.open_responses[0]
        target = response.input_ids[0] if response.origin == "input" else response.response_id
        await self._link.interrupt(target)

    async def committed(self, cursor: RuntimeCursor) -> None:
        # Only frames read whole: a cursor inside a frame leaves the platform
        # holding just some of that frame's events.
        if cursor.generation == self._boot_id:
            seq = int(cursor.position.get("seq", 0))
            whole = int(cursor.position.get("index", _WHOLE_FRAME)) == _WHOLE_FRAME
            await self._link.acknowledge_persisted(seq if whole else seq - 1)

    async def capabilities(self) -> EngineCapabilityManifest:
        return EngineCapabilityManifest(
            engine_kind="claude_code",
            # The pinned Claude input protocol accepts Anthropic image and
            # document blocks; _sdk_content above maps them to the wire shape.
            input_content_types=["text", "image", "document"],
            input_content_limits={
                "image": {
                    "media_types": [
                        "image/png",
                        "image/jpeg",
                        "image/gif",
                        "image/webp",
                    ],
                    "max_bytes": 5 * 1024 * 1024,
                    "max_count": 20,
                    "max_total_bytes": 32 * 1024 * 1024,
                },
                "document": {
                    "media_types": ["application/pdf", "text/plain"],
                    "max_bytes": 24 * 1024 * 1024,
                    "max_count": 5,
                    "max_total_bytes": 24 * 1024 * 1024,
                },
            },
            # Read from the pinned SDK, never transcribed: the vendor's set grows.
            permission_modes=list(get_args(PermissionMode)),
            supports_interaction=True,
            supports_child_run_control=True,
            supports_server_info=True,
        )

    async def set_permission_mode(self, mode: str) -> None:
        await self._link.set_permission_mode(mode)

    async def set_model(self, model: str) -> None:
        if not getattr(self._link, "supports_set_model", False):
            raise RuntimeModelSwitchRestartRequired(
                "running Claude runner does not support live set_model"
            )
        await self._link.set_model(model)

    async def activate_mcp(
        self, servers: list[dict[str, Any]], *, environment: dict[str, str] | None = None, reconnect: bool = True,
    ) -> dict[str, str]:
        return await self._link.activate_mcp(servers, environment=environment, reconnect=reconnect)

    async def bind_environment(self, environment: dict[str, str]) -> None:
        await self._link.apply_flag_settings({"env": environment})

    async def stop_child_run(self, control_id: str) -> None:
        await self._link.stop_task(control_id)

    async def stop_background_task(self, task_id: str) -> None:
        await self._link.stop_task(task_id)

    async def get_server_info(self) -> dict[str, Any] | None:
        info = await self._link.get_init_info()
        return {**(info or {}), "runtime_versions": self._runtime_versions}

    async def close(self) -> None:
        await self._link.close()
