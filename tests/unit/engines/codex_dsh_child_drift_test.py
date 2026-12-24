"""Codex and DeepSeek Harness child data an adapter cannot read never stops the reader.

Both adapters raise their own ``RuntimeError`` subclasses for a child shape
they do not know, and the Session reader does not catch them: the reader
task dies and the host's sweep starts another, which reads the same thread
items (Codex ``_read_back``) or the same harness child state (DeepSeek
Harness ``refresh``) again. Unlike a transient live notification, that
stored data fails every restart, so the Session's reader loops with no
recorded reason. A child run is a projection beside the conversation: the
child loses its projection, the evidence goes to the server log, and the
conversation keeps reading.
"""

from __future__ import annotations

from typing import Any, cast

from astrabox.core.service.orchestrator.engine import codex_runtime_client, deepseek_harness_runtime_client
from astrabox.core.service.orchestrator.engine.codex_child_runs import (
    CodexProtocolError as CodexChildProtocolError,
)
from astrabox.core.service.orchestrator.engine.codex_runtime_client import CodexRuntimeClient
from astrabox.core.service.orchestrator.engine.deepseek_harness_events import DeepSeekHarnessProtocolError
from astrabox.core.service.orchestrator.engine.deepseek_harness_runtime_client import DeepSeekHarnessRuntimeClient
from astrabox.core.service.orchestrator.engine.runtime import ResponseOutput, RuntimeDiagnostic


class _UnreadableCodexChildren:
    """A projector reading a child turn whose status this adapter does not know."""

    def contains(self, _thread_id: str) -> bool:
        return True

    async def refresh_thread(self, _thread_id: str, *, notification: dict[str, Any]) -> list[dict[str, Any]]:
        raise CodexChildProtocolError("codex turn carries unknown status 'suspended'")

    async def refresh(self) -> list[dict[str, Any]]:
        raise CodexChildProtocolError("codex turn carries unknown status 'suspended'")


class _ReadableCodexChildren(_UnreadableCodexChildren):
    async def refresh_thread(self, _thread_id: str, *, notification: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"type": "data-subagent", "id": "child-1", "data": {"kind": "lifecycle"}}]


def _codex(children: Any) -> CodexRuntimeClient:
    client = CodexRuntimeClient(link=cast(Any, object()))
    client._thread_id = "thr-root"
    client._children = children
    return client


async def test_a_codex_child_turn_in_an_unknown_status_leaves_the_stream_reading() -> None:
    client = _codex(_UnreadableCodexChildren())
    stream = codex_runtime_client._Stream("thr-root")

    kept_reading = await client._take(stream, {"method": "turn/started", "params": {"threadId": "thr-child"}})

    assert kept_reading is True
    [(event, _position)] = stream.drain()
    assert isinstance(event, RuntimeDiagnostic) and event.event_type == "codex.child_run_unreadable"
    assert "unknown status 'suspended'" in event.raw["error"]


async def test_codex_settling_children_from_stored_items_keeps_unreadable_ones_as_evidence() -> None:
    client = _codex(_UnreadableCodexChildren())
    stream = codex_runtime_client._Stream("thr-root")

    await client._child_facts(stream, client._settle_children)

    [(event, _position)] = stream.drain()
    assert isinstance(event, RuntimeDiagnostic) and event.event_type == "codex.child_run_unreadable"


async def test_a_readable_codex_child_still_projects() -> None:
    client = _codex(_ReadableCodexChildren())
    stream = codex_runtime_client._Stream("thr-root")

    await client._take(stream, {"method": "turn/started", "params": {"threadId": "thr-child"}})

    [(event, _position)] = stream.drain()
    assert isinstance(event, ResponseOutput) and event.frame["id"] == "child-1"


class _UnreadableHarnessChildren:
    """Harness children whose catalog names a mode this adapter does not know."""

    def may_own(self, _frame: dict[str, Any]) -> bool:
        return True

    async def observe_mux_frame(self, _frame: dict[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
        raise DeepSeekHarnessProtocolError("deepseek_harness child has unsupported mode='background'")


async def test_a_harness_child_in_an_unknown_mode_leaves_the_stream_reading() -> None:
    client = DeepSeekHarnessRuntimeClient(link=cast(Any, object()), native_session_id="root-1")
    client._children = cast(Any, _UnreadableHarnessChildren())
    marks = deepseek_harness_runtime_client._Watermarks(durable=(0, 0), attempt=None)
    frame = {"type": "emit", "payload": {"sessionId": "child-1"}}

    outputs, expected = await client._frame(frame, marks, 7)

    assert expected == 7
    [event] = outputs
    assert isinstance(event, RuntimeDiagnostic) and event.event_type == "deepseek_harness.child_run_unreadable"
    assert event.cursor is None, "evidence must not move the reader's cursor"


async def test_reading_harness_children_again_on_reconnect_keeps_unreadable_ones_as_evidence() -> None:
    async def refresh() -> list[dict[str, Any]]:
        raise DeepSeekHarnessProtocolError("deepseek_harness Session has no subagentCatalog projection")

    frames, evidence = await deepseek_harness_runtime_client._read_children(refresh())

    assert frames is None
    [event] = evidence
    assert isinstance(event, RuntimeDiagnostic) and "subagentCatalog" in event.raw["error"]
