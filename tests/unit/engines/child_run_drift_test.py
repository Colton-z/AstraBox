"""Child-run data an adapter cannot read never stops the Session's conversation.

A child run is a projection beside the conversation. The Session reader marks
a Session ``runtime_protocol_incompatible`` for any ``ChildRunProjectionError``
that leaves an adapter, and every reconnect reads the same stored data again,
so an adapter that raised for a child it could not place locked the Session
until a code change shipped. Engines add child shapes in minor releases:
Claude Code 2.1.330 runs a forked Skill as an Agent whose ``agent_metadata``
has no ``toolUseId``, which locked production Sessions after a sandbox
replacement. Each adapter here keeps unreadable child data as private evidence
and goes on reading the conversation. The strict child-run contract still
holds for the views that project stored children.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolResultBlock, UserMessage

from astrabox.core.service.orchestrator.engine import pi_runtime_client
from astrabox.core.service.orchestrator.engine.child_runs import ChildRunProjectionError
from astrabox.core.service.orchestrator.engine.claude_code_background import (
    background_task_transcript_tree_blocks,
    stored_child_identities,
)
from astrabox.core.service.orchestrator.engine.claude_runtime_client import ClaudeRuntimeClient
from astrabox.core.service.orchestrator.engine.frame_translator import (
    ClaudeStreamCursor,
    translate_claude_sdk_message,
)
from astrabox.core.service.orchestrator.engine.hermes_runtime_client import _Translation as HermesTranslation
from astrabox.core.service.orchestrator.engine.pi_child_runs import PiChildRunError
from astrabox.core.service.orchestrator.engine.runtime import (
    ResponseEnded,
    ResponseOutput,
    RuntimeDiagnostic,
    RuntimeEvent,
)
from astrabox.core.service.orchestrator.sandbox_runner import (
    EnvelopeSender,
    HistoryStoreSequence,
    _jsonable,
)
from astrabox.persistence.repository import session_read_repository, transcript_entry_repository

_NATIVE = "5786df57-80c4-4476-8c20-4d206d100453"
_MODEL = "claude-sonnet-4-5"
_FORKED = "a927191b75023ef95"


def _scope(subpath: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    return {"project_key": "-workspace", "session_id": _NATIVE, "subpath": subpath, "entries": entries}


def _forked_skill(agent_id: str = _FORKED, **lineage: Any) -> dict[str, Any]:
    """A forked Skill's Agent as Claude Code 2.1.330 stores it (production session bbc7b8e7)."""
    metadata = {
        "type": "agent_metadata", "agentType": "general-purpose", "isBuiltIn": True,
        "spawnDepth": 1, "requestShape": "foreground", "requestNonInteractive": True,
        "pickedEffortModel": "GLM-5.3", "model": "GLM-5.3", **lineage,
    }
    return _scope(f"subagents/agent-{agent_id}", [
        metadata,
        {"parentUuid": None, "isSidechain": True, "agentId": agent_id, "type": "user", "uuid": f"{agent_id}-u",
         "message": {"role": "user", "content": "review master..HEAD"}},
        {"isSidechain": True, "agentId": agent_id, "type": "assistant", "uuid": f"{agent_id}-a",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "Review complete"}],
                     "stop_reason": "end_turn"}},
    ])


def _agent(agent_id: str, *metadata: dict[str, Any]) -> dict[str, Any]:
    return _scope(f"subagents/agent-{agent_id}", [{"type": "agent_metadata", **entry} for entry in metadata])


def _tool_agent(agent_id: str, tool_use_id: str) -> dict[str, Any]:
    return _agent(agent_id, {"toolUseId": tool_use_id, "spawnDepth": 1, "agentType": "general-purpose"})


_WORKFLOW_AGENT = _scope("subagents/workflows/wf_2b96516f-3f1/agent-w1",
                         [{"type": "agent_metadata", "agentType": "workflow", "spawnDepth": 1}])


# -- Claude: stored Agents ---------------------------------------------------


def test_a_forked_skill_agent_restores_beside_tool_and_workflow_agents() -> None:
    identities, faults = stored_child_identities(
        [], [_forked_skill(), _tool_agent("bg1", "toolu_bg1"), _WORKFLOW_AGENT],
    )

    assert faults == []
    assert identities.agent_by_tool == {"toolu_bg1": "bg1"}, "no tool call aliases a forked Skill"


def test_an_unreadable_stored_agent_is_a_fault_that_blocks_no_other_identity() -> None:
    conflicting = _agent(
        "broken",
        {"toolUseId": "toolu_a", "spawnDepth": 1},
        {"toolUseId": "toolu_b", "spawnDepth": 1},
    )

    identities, faults = stored_child_identities([], [conflicting, _tool_agent("bg1", "toolu_bg1")])

    assert len(faults) == 1 and "conflicting identity" in faults[0]
    assert identities.agent_by_tool == {"toolu_bg1": "bg1"}


@pytest.mark.parametrize(
    ("scope", "error"),
    [
        (_scope("subagents/agent-bare", [{"type": "user", "isSidechain": True}]), "lacks agent_metadata"),
        (_agent("twice", {"toolUseId": "t1", "spawnDepth": 1}, {"toolUseId": "t2", "spawnDepth": 1}),
         "conflicting identity"),
        (_agent("deep", {"toolUseId": "t1", "spawnDepth": 0}), "invalid spawnDepth"),
    ],
)
def test_the_stored_child_view_still_refuses_malformed_agent_metadata(scope: dict[str, Any], error: str) -> None:
    with pytest.raises(ChildRunProjectionError, match=error):
        background_task_transcript_tree_blocks(
            [_tool_agent("bg1", "toolu_bg1"), scope], root_transcript_ref="bg1", parent_engine_ref="bg1",
        )


def test_a_background_agent_tree_projects_beside_an_unrelated_forked_skill() -> None:
    blocks = background_task_transcript_tree_blocks(
        [_forked_skill(), _tool_agent("bg1", "toolu_bg1")], root_transcript_ref="bg1", parent_engine_ref="bg1",
    )

    assert all(block["data"]["engineRef"] != _FORKED for block in blocks)


def test_a_forked_skill_inside_a_background_agent_joins_its_tree_by_lineage() -> None:
    nested = _forked_skill("f2", parentAgentId="bg1", spawnDepth=2)

    blocks = background_task_transcript_tree_blocks(
        [nested, _tool_agent("bg1", "toolu_bg1")], root_transcript_ref="bg1", parent_engine_ref="bg1",
    )

    nested_blocks = [block["data"] for block in blocks if block["data"]["engineRef"] == "f2"]
    assert {data["kind"] for data in nested_blocks} == {"lifecycle", "message"}
    assert all(data["parentEngineRef"] == "bg1" for data in nested_blocks)


# -- Claude: live frames -----------------------------------------------------


def _unreadable(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [frame for frame in frames
            if frame.get("type") == "data-raw-event" and frame["data"]["subtype"] == "child_run_unreadable"]


def test_a_child_message_without_an_agent_association_leaves_the_parent_lane_reading() -> None:
    cursor = ClaudeStreamCursor()
    child = _jsonable(AssistantMessage(
        content=[TextBlock(text="child work")], model=_MODEL, parent_tool_use_id="toolu_unknown",
    ))
    parent = _jsonable(AssistantMessage(content=[TextBlock(text="parent answer")], model=_MODEL))

    child_frames = list(translate_claude_sdk_message(child, envelope_seq=1, cursor=cursor))
    parent_frames = list(translate_claude_sdk_message(parent, envelope_seq=2, cursor=cursor))

    assert child_frames == _unreadable(child_frames) and len(child_frames) == 1
    assert "no native Agent association" in child_frames[0]["data"]["raw"]["error"]
    assert {"type": "text-delta", "id": "claude-text:2:0", "delta": "parent answer"} in parent_frames


def test_an_unreadable_agent_receipt_keeps_the_tool_result_it_answers() -> None:
    receipt = _jsonable(UserMessage(
        content=[ToolResultBlock(tool_use_id="toolu_1", content="launched")],
        tool_use_result={"status": "async_launched"},
    ))

    frames = list(translate_claude_sdk_message(receipt, envelope_seq=1, cursor=ClaudeStreamCursor()))

    assert len(_unreadable(frames)) == 1
    assert {"type": "tool-output-available", "toolCallId": "toolu_1", "output": "launched"} in frames


class _Link:
    def __init__(self, frames: list[dict[str, Any]]) -> None:
        self._frames = frames
        self.protocol_fault: str | None = None

    @property
    def is_live(self) -> bool:
        return True

    async def frames(self) -> AsyncIterator[dict[str, Any]]:
        for frame in self._frames:
            yield frame


class _Sink:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    def is_connected(self) -> bool:
        return True

    async def send(self, frame: dict[str, Any]) -> bool:
        self.frames.append(frame)
        return True


async def test_a_reconnected_claude_session_with_a_forked_skill_reads_its_next_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Transcript:
        async def load_subpath_entries_by_platform_session(self, _sid: str, *, subpath: Any) -> list[Any]:
            return []

    class _Reads:
        async def child_transcript_scopes(self, _sid: str) -> list[dict[str, Any]]:
            return [_forked_skill(), _WORKFLOW_AGENT]

    monkeypatch.setattr(transcript_entry_repository, "TranscriptEntryRepository", _Transcript)
    monkeypatch.setattr(session_read_repository, "SessionReadRepository", _Reads)
    sink = _Sink()
    sender = EnvelopeSender(sink, "s1")
    for message_type, message in (
        ("UserMessage", UserMessage(content="what does acb_bal_status mean", uuid=str(uuid.uuid4()))),
        ("AssistantMessage", AssistantMessage(
            content=[TextBlock(text="stray child")], model=_MODEL, parent_tool_use_id="toolu_unknown",
        )),
        ("AssistantMessage", AssistantMessage(content=[TextBlock(text="It is the balance status")], model=_MODEL,
                                              session_id=_NATIVE, message_id="msg-1")),
    ):
        await sender.send("event", message_type=message_type, message=_jsonable(message), requires_persistence=True)
    await sender.send(
        "event", result_store_sequence=HistoryStoreSequence(1), message_type="ResultMessage",
        message=_jsonable(ResultMessage(
            subtype="success", duration_ms=10, duration_api_ms=8, is_error=False, num_turns=1,
            session_id=_NATIVE, result="It is the balance status", uuid=str(uuid.uuid4()),
        )),
        requires_persistence=True,
    )
    client = ClaudeRuntimeClient(cast(Any, _Link(sink.frames)), session_id="s1", hello={"boot_id": "boot-1"},
                                 resume_session_key=None)

    events: list[RuntimeEvent] = [event async for event in client.events(after=None)]

    assert any(isinstance(event, ResponseEnded) for event in events)
    assert any(isinstance(event, ResponseOutput) and event.frame.get("delta") == "It is the balance status"
               for event in events)
    assert [event.event_type for event in events if isinstance(event, RuntimeDiagnostic)
            and event.event_type.endswith("child_run_unreadable")] == ["claude_code.sdk.child_run_unreadable"]


# -- every adapter's live child path -----------------------------------------


def _claude_unplaced_child() -> list[RuntimeEvent | dict[str, Any]]:
    child = _jsonable(AssistantMessage(content=[TextBlock(text="x")], model=_MODEL, parent_tool_use_id="toolu_x"))
    return list(translate_claude_sdk_message(child, envelope_seq=1, cursor=ClaudeStreamCursor()))


def _hermes_new_subagent_event() -> list[RuntimeEvent | dict[str, Any]]:
    translation = HermesTranslation(lambda: "gen-1", lambda _prompt: False)
    return list(translation.event({"type": "subagent.cancelled", "payload": {"subagent_id": "sa-1"}}, 1))


def _hermes_subagent_without_identity() -> list[RuntimeEvent | dict[str, Any]]:
    translation = HermesTranslation(lambda: "gen-1", lambda _prompt: False)
    return list(translation.event({"type": "subagent.start", "payload": {}}, 1))


def _pi_unreadable_child_record() -> list[RuntimeEvent | dict[str, Any]]:
    class _Children:
        def observe_tool_event(self, _record: dict[str, Any]) -> list[dict[str, Any]]:
            raise PiChildRunError("pi child run has a non-integer exitCode: 'x'")

    translation = pi_runtime_client._Translation(pipe_id="pipe-1", state=None, children=cast(Any, _Children()))
    return list(translation._child_facts({"type": "tool_execution_end", "toolName": "subagent"}))


@pytest.mark.parametrize(
    "translate",
    [_claude_unplaced_child, _hermes_new_subagent_event, _hermes_subagent_without_identity,
     _pi_unreadable_child_record],
)
def test_unreadable_child_data_is_private_evidence_in_every_adapter(translate: Any) -> None:
    out = translate()

    assert len(out) == 1
    evidence = out[0]
    if isinstance(evidence, dict):
        assert evidence["type"] == "data-raw-event" and evidence["data"]["subtype"] == "child_run_unreadable"
    else:
        assert isinstance(evidence, RuntimeDiagnostic) and evidence.event_type.endswith("child_run_unreadable")


def test_a_known_hermes_subagent_event_still_projects_a_child() -> None:
    translation = HermesTranslation(lambda: "gen-1", lambda _prompt: False)

    out = translation.event({"type": "subagent.start", "payload": {"subagent_id": "sa-1", "goal": "g"}}, 1)

    assert out and all(isinstance(event, ResponseOutput) for event in out)
    first = out[0]
    assert isinstance(first, ResponseOutput) and first.frame["data"]["engineRef"] == "sa-1"
