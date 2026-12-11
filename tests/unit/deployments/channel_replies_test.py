"""Channel reply extraction across single-step, multi-step tool, and interaction segments.

Multi-step tool turns emit text parts in early steps before tool calls and
a final text part after all tools complete. A channel reply carries only the
post-tool conclusion when present, falling back to earlier text when a turn
ends on tool calls without further prose.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from astrabox.core.service.orchestrator.channel_replies import reply_segments, segment_reply


def _rows(*parts: dict[str, Any], response_id: str = "resp-1") -> list[dict[str, Any]]:
    return [
        {"seq": index, "response_id": response_id, "part": part}
        for index, part in enumerate(parts, start=1)
    ]


def _text_chunks(part_id: str, text: str) -> list[dict[str, Any]]:
    return [
        {"type": "text-start", "id": part_id},
        {"type": "text-delta", "id": part_id, "delta": text},
        {"type": "text-end", "id": part_id},
    ]


def _tool_chunks(
    call_id: str,
    name: str,
    *,
    tool_input: dict[str, Any] | None = None,
    output: Any = "ok",
    dynamic: bool = False,
) -> list[dict[str, Any]]:
    return [
        {
            "type": "tool-input-available",
            "toolCallId": call_id,
            "toolName": name,
            "input": tool_input or {},
            **({"dynamic": True} if dynamic else {}),
        },
        {
            "type": "tool-output-available",
            "toolCallId": call_id,
            "output": output,
        },
    ]


def test_multistep_tool_turn_returns_only_final_json_after_last_tool() -> None:
    payload = {
        "job_id": "cmp_087298658f634549984d9f47be51404d",
        "status": "completed",
        "written_uris": ["viking://resources/a", "viking://resources/b"],
        "summary": "compiled cleanly",
    }
    rows = _rows(
        {"type": "start"},
        {"type": "start-step"},
        *_text_chunks("t1", "I'll start by bootstrapping the OpenViking CLI and syncing the skill."),
        *_tool_chunks("call-1", "Bash", tool_input={"command": "ov init"}),
        {"type": "finish-step"},
        {"type": "start-step"},
        *_text_chunks("t2", "Running compilation script now."),
        *_tool_chunks("call-2", "Bash", tool_input={"command": "ov compile"}),
        {"type": "finish-step"},
        {"type": "start-step"},
        *_text_chunks("t3", json.dumps(payload)),
        {"type": "finish-step"},
        {"type": "finish"},
    )

    reply = segment_reply("resp-1", "resp-1", rows)

    assert reply.complete is True
    assert json.loads(reply.text) == payload


def test_multiple_text_parts_without_tools_join_as_paragraphs() -> None:
    rows = _rows(
        {"type": "start"},
        {"type": "start-step"},
        *_text_chunks("t1", "First paragraph."),
        *_text_chunks("t2", "Second paragraph."),
        {"type": "finish-step"},
        {"type": "finish"},
    )

    reply = segment_reply("resp-1", "resp-1", rows)

    assert reply.text == "First paragraph.\n\nSecond paragraph."


def test_multiple_text_parts_after_last_tool_all_remain() -> None:
    rows = _rows(
        {"type": "start"},
        {"type": "start-step"},
        *_text_chunks("t1", "Let me inspect the repository."),
        *_tool_chunks("call-1", "Bash", tool_input={"command": "git status"}),
        {"type": "finish-step"},
        {"type": "start-step"},
        *_text_chunks("t2", "Summary:"),
        *_text_chunks("t3", "All files are clean."),
        {"type": "finish-step"},
        {"type": "finish"},
    )

    reply = segment_reply("resp-1", "resp-1", rows)

    assert reply.text == "Summary:\n\nAll files are clean."


def test_dynamic_tool_excludes_preceding_narration() -> None:
    rows = _rows(
        {"type": "start"},
        {"type": "start-step"},
        *_text_chunks("t1", "Calling MCP tool..."),
        *_tool_chunks("call-1", "search_docs", dynamic=True),
        {"type": "finish-step"},
        {"type": "start-step"},
        *_text_chunks("t2", '{"ok": true}'),
        {"type": "finish-step"},
        {"type": "finish"},
    )

    reply = segment_reply("resp-1", "resp-1", rows)

    assert reply.text == '{"ok": true}'


def test_trailing_whitespace_only_text_after_tool_falls_back_to_last_non_blank_step() -> None:
    rows = _rows(
        {"type": "start"},
        {"type": "start-step"},
        *_text_chunks("t1", "Early note."),
        *_tool_chunks("call-1", "Bash"),
        {"type": "finish-step"},
        {"type": "start-step"},
        *_text_chunks("t2", "Running final check."),
        *_tool_chunks("call-2", "Bash"),
        *_text_chunks("t3", "   \n\t  "),
        {"type": "finish-step"},
        {"type": "finish"},
    )

    reply = segment_reply("resp-1", "resp-1", rows)

    assert reply.text == "Running final check."


def test_tool_only_turn_with_no_text_returns_empty_string() -> None:
    rows = _rows(
        {"type": "start"},
        {"type": "start-step"},
        *_tool_chunks("call-1", "Bash"),
        {"type": "finish-step"},
        {"type": "finish"},
    )

    reply = segment_reply("resp-1", "resp-1", rows)

    assert reply.text == ""


def test_interaction_segment_keeps_question_preamble_and_drops_earlier_tool_narration() -> None:
    rows = _rows(
        {"type": "start"},
        {"type": "start-step"},
        *_text_chunks("t1", "Checking available branches first."),
        *_tool_chunks("call-1", "Bash"),
        {"type": "finish-step"},
        {"type": "start-step"},
        *_text_chunks("t2", "Which branch should I deploy?"),
        {"type": "tool-input-available", "toolCallId": "call-ask", "toolName": "AskUserQuestion", "input": {}},
        {"type": "data-interaction", "data": {"interaction_id": "int-1"}},
        {"type": "finish"},
    )

    reply = segment_reply("resp-1", "resp-1", rows)

    assert reply.text == "Which branch should I deploy?"
    assert reply.interaction_id == "int-1"


def test_continuation_segment_after_interaction_keeps_only_its_own_final_answer() -> None:
    rows = _rows(
        {"type": "start"},
        {"type": "start-step"},
        *_text_chunks("t1", "Checking status."),
        *_tool_chunks("call-1", "Bash"),
        {"type": "data-interaction", "data": {"interaction_id": "int-1"}},
        {"type": "finish"},
        {"type": "start"},
        {"type": "start-step"},
        *_text_chunks("t2", "Applying your choice."),
        *_tool_chunks("call-2", "Bash"),
        *_text_chunks("t3", '{"deployed": true}'),
        {"type": "finish"},
    )

    replies = reply_segments("resp-1", rows)

    assert [r.reply_id for r in replies] == ["resp-1", "resp-1~int-1"]
    assert replies[0].text == "Checking status."
    assert replies[1].text == '{"deployed": true}'


@pytest.mark.parametrize(
    ("slice_end", "expected_text"),
    [
        (5, "Step 1 narration"),
        (7, "Step 1 narration"),
        (14, '{"done": true}'),
    ],
)
def test_incremental_prefixes_transition_cleanly_to_final_answer(
    slice_end: int, expected_text: str
) -> None:
    rows = _rows(
        {"type": "start"},
        {"type": "start-step"},
        *_text_chunks("t1", "Step 1 narration"),
        *_tool_chunks("call-1", "Bash"),
        {"type": "finish-step"},
        {"type": "start-step"},
        *_text_chunks("t2", '{"done": true}'),
        {"type": "finish-step"},
        {"type": "finish"},
    )

    reply = segment_reply("resp-1", "resp-1", rows[:slice_end])

    assert reply.text == expected_text
