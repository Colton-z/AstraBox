"""A DSH turn read between opening and logging its first step still answers its input."""

from __future__ import annotations

from typing import Any

import pytest

from astrabox.core.service.orchestrator.engine.deepseek_harness_runtime_client import (
    DeepSeekHarnessRuntimeClient,
    request_id,
)


@pytest.mark.asyncio
async def test_a_turn_cut_before_its_first_step_keeps_the_input_it_claimed() -> None:
    prompt = {
        "role": "user",
        "content": [{"type": "text", "text": "What was the project label?"}],
        "source": {"kind": "user", "rpcId": request_id("in-1")},
    }
    # The harness's log as the loop writes it: the prompt is queued, the turn
    # opens and takes it out of the inbox, and the cut lands before
    # `step/start` and the step's `user/message`.
    log = [
        {"seq": 0, "type": "agent/inbox/spliced", "data": {"target": "next-turn", "start": 0, "inserted": [prompt]}},
        {"seq": 1, "type": "turn/start", "data": {"turn": 3}},
        {
            "seq": 2, "type": "agent/inbox/spliced",
            "data": {"target": "next-turn", "start": 0, "removedCount": 1, "inserted": []},
        },
    ]

    class Link:
        process_identity = "harness-1"

        async def follow_session(self, address: dict[str, Any]) -> dict[str, Any]:
            return {"cursor": 2, "projections": {"values": {"inbox": {"next-turn": [], "next-step": []}}}}

        async def call(self, method: str, payload: dict[str, Any], **_: Any) -> dict[str, Any]:
            assert method == "session/events"
            request = payload["args"]["request"]
            before = request.get("beforeSeq", len(log))
            records = [
                {"event": event} for event in log
                if event["seq"] <= request["throughSeq"] and event["seq"] < before
            ]
            return {"records": records, "hasMore": False}

    client = DeepSeekHarnessRuntimeClient(link=Link(), native_session_id="session-1")  # type: ignore[arg-type]
    state = await client.state()

    [response] = state.open_responses
    assert (response.origin, response.input_ids) == ("input", ("in-1",))
    assert state.cursor is not None and state.cursor.position["turn"]["inputs"] == ["in-1"]
