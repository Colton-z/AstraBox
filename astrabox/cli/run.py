"""``astrabox run``, ``answer`` and ``follow`` — send, answer and read a response.

The task is sent as one message (``POST …/inputs``), and the answer is read off
the session's stream (``GET …/stream?after_seq=N``), the same two calls the
console makes. The platform holds the message until the conversation's
runtime takes it, so a conversation that is still starting, or still answering
an earlier message, needs no waiting first.

The stream carries every response in the conversation, one message per HTTP
response. The answer to this task is the response whose ``start`` part lists
the message's ``input_id``; text from any other response is not this task's
answer and is skipped. The command ends when that response's message
finishes: either the response ended, or it paused on a question
(``data-interaction``), which is reported as pending. A message the platform
could not hand over arrives as ``data-input-failed`` and fails the run.

An interaction is answered by its ID using the Session's pending record.
Its response continues under the same ID and is followed from the server's
output cursor. Following a response only reads the stream.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

from astrabox.cli.client import ApiClient, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.inputs import add_attachment_flag, input_content, input_files
from astrabox.cli.output import (
    EXIT_CONFLICT,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_UNREACHABLE,
    EXIT_USAGE,
    FORMAT_TABLE,
    CliError,
    emit,
)
from astrabox.cli.resources import match_agent

#: The time budget for a conversation includes sandbox startup and streaming.
DEFAULT_TIMEOUT_SECONDS = 900

#: Read deadline for one stream chunk. The server sends an SSE keepalive
#: comment while a session is quiet, so a gap longer than this means the
#: transport is gone rather than the Agent thinking.
_STREAM_READ_TIMEOUT_SECONDS = 120.0

#: The AI SDK stream's terminal sentinel (``astrabox/api/sse.py``).
_DONE_SENTINEL = "[DONE]"


def register(subparsers: Any) -> None:
    """Register the conversation commands."""
    run = subparsers.add_parser(
        "run",
        parents=[connection_flags()],
        help="Send a task to an Agent and print the answer.",
        description=(
            "Start a conversation with the named Agent (or continue one with "
            "--session), send the task, and stream the reply until it ends or "
            "asks a question."
        ),
    )
    run.add_argument("agent", help="Agent name, or agent id.")
    run.add_argument("task", nargs="?", default="", help="What to ask the Agent to do. Optional with --attach.")
    add_attachment_flag(run)
    run.add_argument(
        "--session",
        help="Continue this session instead of starting a conversation.",
    )
    run.set_defaults(func=_cmd_run)

    answer = subparsers.add_parser(
        "answer", parents=[connection_flags()],
        help="Submit a structured answer and follow the original response.",
    )
    answer.add_argument("session_id", help="Session ID returned by astrabox run.")
    answer.add_argument("interaction_id", help="ID of the pending question or approval.")
    answer.add_argument(
        "-f", "--file", required=True, help="Read the answer JSON object from a file or - for stdin."
    )
    answer.add_argument(
        "--after-seq", type=int, help="Output cursor returned when the response paused."
    )
    answer.set_defaults(func=_cmd_answer)

    follow = subparsers.add_parser(
        "follow", parents=[connection_flags()], help="Continue reading an existing response."
    )
    follow.add_argument("session_id", help="Session ID returned by astrabox run or answer.")
    follow.add_argument("response_id", help="ID of the response to read.")
    follow.add_argument(
        "--after-seq", type=int, required=True, help="Output cursor returned by the command."
    )
    follow.set_defaults(func=_cmd_follow)

    for command in (run, answer, follow):
        command.add_argument(
            "--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS,
            help="Time budget for the conversation and streamed reply in seconds (default: %(default)s).",
        )


def _cmd_run(args: Any) -> int:
    """Handle ``astrabox run``."""
    files = input_files(args.task, args.attach)
    endpoint = resolve_endpoint(endpoint=args.endpoint, token=args.token)
    live = args.output == FORMAT_TABLE

    with ApiClient(endpoint) as client:
        deadline = time.monotonic() + max(args.timeout, 1)
        session_id = args.session or start_conversation(client, args.agent)
        result = send_task(client, session_id, args.task, deadline=deadline, live=live, files=files)
    return _emit_result(result, output=args.output)


def _cmd_answer(args: Any) -> int:
    """Read a JSON answer and submit it to the pending interaction."""
    try:
        source = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        answer = json.loads(source)
    except (OSError, ValueError) as error:
        raise CliError(f"could not read answer JSON: {error}", exit_code=EXIT_USAGE) from error
    endpoint = resolve_endpoint(endpoint=args.endpoint, token=args.token)
    with ApiClient(endpoint) as client:
        result = answer_interaction(
            client, args.session_id, args.interaction_id, answer, after_seq=args.after_seq,
            deadline=time.monotonic() + max(args.timeout, 1), live=args.output == FORMAT_TABLE,
        )
    return _emit_result(result, output=args.output)


def _cmd_follow(args: Any) -> int:
    """Resume reading the response identified by a previous command."""
    endpoint = resolve_endpoint(endpoint=args.endpoint, token=args.token)
    with ApiClient(endpoint) as client:
        result = follow_response(
            client, args.session_id, args.response_id, after_seq=args.after_seq,
            deadline=time.monotonic() + max(args.timeout, 1), live=args.output == FORMAT_TABLE,
        )
    return _emit_result(result, output=args.output)


def _emit_result(result: dict[str, Any], *, output: str) -> int:
    live = output == FORMAT_TABLE
    if live:
        # The text was printed as it arrived; repeating it in the result would
        # double every answer.
        result.pop("text", None)
    emit(result, output=output, note=_note(result) if live else None)
    return EXIT_FAILED if result.get("errors") else EXIT_OK


def start_conversation(client: ApiClient, agent: str) -> str:
    """Resolve the Agent and open a conversation on it."""
    found = match_agent(client, agent)
    agent_id = str(found.get("agent_id") or "") if found else agent
    started = client.post(f"/api/v1/agents/{agent_id}/conversations")
    session_id = str((started or {}).get("session_id") or "")
    if not session_id:
        raise CliError(
            f"the deployment started no session for agent {agent!r}",
            details={"agent_id": agent_id},
        )
    return session_id


def send_task(
    client: ApiClient,
    session_id: str,
    task: str,
    *,
    deadline: float,
    live: bool,
    files: list[tuple[Path, str | None]] | None = None,
) -> dict[str, Any]:
    """Send one message and read the session's stream until its answer ends or pauses.

    Text is printed as it arrives in the table format, and accumulated for the
    JSON one, where writing it to stdout while building a JSON object would
    corrupt the object a caller is parsing.
    """
    try:
        session = client.get(_session_path(session_id))
        position = int(session["output_seq"])
        pending = session.get("pending_interaction")
        if isinstance(pending, dict):
            raise CliError(
                "The Session is waiting for an interaction. Use astrabox answer to respond.",
                code="INTERACTION_PENDING", exit_code=EXIT_CONFLICT,
                details={
                    "interaction_id": pending["interaction_id"],
                    "response_id": pending["response_id"],
                    "after_seq": position,
                    "pending_interaction": pending,
                    "answer_command": "astrabox answer",
                    "answer_tool": "astrabox_answer",
                },
            )
        receipt = client.post(
            f"{_session_path(session_id)}/inputs",
            # A fresh id per invocation is what `run` means: the same id again
            # would be the same message, not a second one.
            json={"content": input_content(task, files or (), session), "client_message_id": str(uuid.uuid4())},
        )
    except CliError as error:
        error.details["session_id"] = session_id
        raise
    reading = _Answer(input_id=str(receipt["input_id"]), live=live)
    return _collect(client, session_id, position, reading, deadline=deadline)


def answer_interaction(
    client: ApiClient,
    session_id: str,
    interaction_id: str,
    answer: Any,
    *,
    after_seq: int | None,
    deadline: float,
    live: bool,
) -> dict[str, Any]:
    """Answer the interaction the Session is waiting on and read its response."""
    if not isinstance(answer, dict):
        raise CliError("answer must be a JSON object", exit_code=EXIT_USAGE)
    if after_seq is not None:
        _require_cursor(after_seq)

    details: dict[str, Any] = {"session_id": session_id, "interaction_id": interaction_id}
    try:
        session = client.get(_session_path(session_id))
        pending = session.get("pending_interaction")
        if not isinstance(pending, dict) or pending.get("interaction_id") != interaction_id:
            raise CliError(
                "The Session is no longer waiting for that interaction. "
                "Use astrabox follow with the saved response ID and cursor.",
                code="INTERACTION_NOT_OPEN", exit_code=EXIT_CONFLICT,
            )
        response_id = pending.get("response_id")
        if not isinstance(response_id, str) or not response_id:
            raise CliError("the pending interaction has no response ID")
        position = after_seq
        if position is None:
            # Session detail reads its cursor before the pending record. Read
            # the cursor again after seeing the record and before sending the answer.
            messages = client.get(f"{_session_path(session_id)}/messages", params={"limit": 1})
            position = int(messages["output_seq"])
        details.update(response_id=response_id, after_seq=position)
        receipt = client.post(
            f"{_session_path(session_id)}/interactions/{quote(interaction_id, safe='')}/answer",
            json={"answer": answer},
        )
        if not isinstance(receipt, dict) or receipt.get("answered") is not True:
            raise CliError("the deployment returned no answer receipt")
        details["answered"] = True
        reading = _Answer(response_id=response_id, answered_interaction_id=interaction_id, live=live)
        result = _collect(client, session_id, position, reading, deadline=deadline)
    except CliError as error:
        error.details.update(details)
        raise
    result.update(interaction_id=interaction_id, answered=True)
    return result


def follow_response(
    client: ApiClient,
    session_id: str,
    response_id: str,
    *,
    after_seq: int,
    deadline: float,
    live: bool,
) -> dict[str, Any]:
    """Read an existing response from a cursor."""
    _require_cursor(after_seq)
    reading = _Answer(response_id=response_id, live=live)
    return _collect(client, session_id, after_seq, reading, deadline=deadline)


def _session_path(session_id: str) -> str:
    return f"/api/v1/sessions/{quote(session_id, safe='')}"


def _require_cursor(value: object) -> None:
    if type(value) is not int or value < 0:
        raise CliError("after_seq must be a non-negative integer", exit_code=EXIT_USAGE)


def _collect(
    client: ApiClient, session_id: str, after_seq: int, reading: _Answer, *, deadline: float
) -> dict[str, Any]:
    try:
        position = asyncio.run(_read_output(client, session_id, after_seq, reading, deadline=deadline))
    except CliError as error:
        # A failed JSON result did not deliver the buffered output. Resume
        # from the command's starting point so that output can still be read.
        error.details.update(
            session_id=session_id, response_id=reading.response_id, after_seq=after_seq,
        )
        if reading.input_id is not None:
            error.details["input_id"] = reading.input_id
        raise
    if reading.live and reading.chunks:
        sys.stdout.write("\n")
        sys.stdout.flush()
    return {
        "text": "".join(reading.chunks),
        "parts": reading.parts,
        "errors": reading.errors,
        "session_id": session_id,
        "response_id": reading.response_id,
        "after_seq": position,
        "pending_interaction": reading.pending,
        **reading.input_failure_details,
    }


class _Answer:
    """What the stream has shown of the response to one input."""

    def __init__(
        self, *, live: bool, input_id: str | None = None, response_id: str | None = None,
        answered_interaction_id: str | None = None,
    ) -> None:
        self.input_id = input_id
        self.live = live
        self.response_id = response_id
        self.answered_interaction_id = answered_interaction_id
        self.reading = response_id is not None
        self.over = False
        self.parts = 0
        self.chunks: list[str] = []
        self.errors: list[str] = []
        self.pending: dict[str, Any] | None = None
        self.input_failure_details: dict[str, Any] = {}

    def take(self, part: dict[str, Any]) -> None:
        kind = part.get("type")
        if kind == "start":
            metadata = part.get("messageMetadata")
            if (
                self.response_id is None and self.input_id and isinstance(metadata, dict)
                and self.input_id in (metadata.get("input_ids") or [])
            ):
                self.response_id = str(part.get("messageId") or "")
            # A response's message reopens with a bare start after a question.
            self.reading = self.response_id is not None and part.get("messageId") == self.response_id
            return
        if kind == "data-input-failed":
            data = part.get("data") if isinstance(part.get("data"), dict) else {}
            if self.input_id is not None and data.get("input_id") == self.input_id:
                self.errors.append(str(data.get("message") or data.get("code") or "message refused"))
                self.input_failure_details = {
                    key: data[key] for key in ("code", "user_action") if key in data
                }
                self.over = True
            return
        if not self.reading:
            return
        self.parts += 1
        if kind == "text-delta":
            text = str(part.get("delta") or "")
            self.chunks.append(text)
            if self.live and text:
                sys.stdout.write(text)
                sys.stdout.flush()
        elif kind == "error":
            self.errors.append(str(part.get("errorText") or "error"))
        elif kind == "data-interaction" and isinstance(part.get("data"), dict):
            data = part["data"]
            interaction_id = data.get("interaction_id")
            if data.get("status", "open") == "open":
                if interaction_id != self.answered_interaction_id and self.pending is None:
                    self.pending = {**data, "response_id": self.response_id}
            elif self.pending and self.pending.get("interaction_id") == interaction_id:
                self.pending = None
        elif kind == "finish":
            self.reading = False
            if part.get("finishReason") == "tool-calls":
                self.over = self.pending is not None
            else:
                self.pending = None
                self.over = True


async def _read_output(
    client: ApiClient, session_id: str, position: int, answer: _Answer, *, deadline: float
) -> int:
    """Read all reply segments within one deadline, including quiet connections."""
    try:
        async with asyncio.timeout(deadline - time.monotonic()):
            while not answer.over:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                position = await _read_stream(client, session_id, position, answer, deadline=deadline)
    except TimeoutError as exc:
        raise CliError(
            "the Session stream did not finish in time",
            code="SESSION_STREAM_TIMEOUT",
            exit_code=EXIT_UNREACHABLE,
            details={"parts": answer.parts},
        ) from exc
    return position


async def _read_stream(
    client: ApiClient, session_id: str, position: int, answer: _Answer, *, deadline: float
) -> int:
    """Read one message's worth of the session's stream; where to read from next."""
    async with client.stream(
        "GET",
        f"{_session_path(session_id)}/stream?after_seq={position}",
        read_timeout=_STREAM_READ_TIMEOUT_SECONDS,
    ) as response:
        async for line in response.aiter_lines():
            if time.monotonic() >= deadline:
                raise TimeoutError
            part = _decode(line)
            if part is _DONE_SENTINEL:
                break
            if not isinstance(part, dict):
                continue
            if part.get("type") == "data-resume-cursor":
                seq = (part.get("data") or {}).get("seq")
                if type(seq) is not int or seq < position:
                    raise CliError("the deployment returned an invalid Session stream cursor")
                position = seq
                if answer.over:
                    return position
                continue
            if part.get("transient") is True:
                continue
            answer.take(part)
            if answer.over and part.get("type") == "data-input-failed":
                return position
        else:
            raise CliError("the Session stream disconnected before it ended", exit_code=EXIT_UNREACHABLE)
    if answer.over:
        raise CliError("the Session stream ended without a resume cursor", exit_code=EXIT_UNREACHABLE)
    return position


def _decode(line: str) -> Any:
    """One SSE line as a part, the terminal sentinel, or ``None`` to skip.

    Keepalive comments and the blank lines between records carry nothing, and
    a part this CLI cannot decode is skipped rather than failing the run.
    """
    if not line or line.startswith(":"):
        return None
    if not line.startswith("data:"):
        return None
    body = line[len("data:") :].strip()
    if body == _DONE_SENTINEL:
        return _DONE_SENTINEL
    try:
        return json.loads(body)
    except ValueError:
        return None


def _note(result: dict[str, Any]) -> str:
    """The one-line human summary printed to stderr after a run."""
    lines = [f"session {result['session_id']}"]
    if result.get("pending_interaction"):
        lines.append("the Agent is waiting for an answer. Use astrabox answer to respond.")
    for error in result.get("errors", []):
        lines.append(f"error: {error}")
    return "\n".join(lines)


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "answer_interaction",
    "follow_response",
    "register",
    "send_task",
    "start_conversation",
]
