from __future__ import annotations

import json
from functools import partial

import httpx
import pytest

from astrabox.cli import main, run
from astrabox.cli.client import ApiClient
from astrabox.cli.output import EXIT_FAILED


def test_run_reports_the_deployments_input_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session_id = "session-1"
    session_path = f"/api/v1/sessions/{session_id}"
    message = "Confirm access to start the Agent."
    user_action = {
        "message": message,
        "status": "user_action_required",
        "url": "https://identity.example/confirm",
    }
    failure = {
        "input_id": "input-1",
        "code": "TURN_PREPARATION_USER_ACTION_REQUIRED",
        "message": message,
        "user_action": user_action,
    }
    payloads = {
        ("GET", "/api/v1/agents"): [{"name": "reviewer", "agent_id": "agent-1"}],
        ("POST", "/api/v1/agents/agent-1/conversations"): {"session_id": session_id},
        ("GET", f"{session_path}/messages"): {"output_seq": 0},
        ("POST", f"{session_path}/inputs"): {"input_id": "input-1"},
    }

    def respond(request: httpx.Request) -> httpx.Response:
        if (request.method, request.url.path) == ("GET", f"{session_path}/stream"):
            part = {"type": "data-input-failed", "data": failure}
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"},
                text=f"data: {json.dumps(part)}\n\n",
            )
        payload = payloads[request.method, request.url.path]
        return httpx.Response(200, json={"code": "OK", "data": payload})

    monkeypatch.setattr(run, "ApiClient", partial(ApiClient, transport=httpx.MockTransport(respond)))
    exit_code = main([
        "run", "reviewer", "Review the report", "--endpoint", "https://deployment.example",
        "--token", "test-token", "-o", "json",
    ])

    assert exit_code == EXIT_FAILED
    result = json.loads(capsys.readouterr().out)
    assert result["session_id"] == session_id
    assert result["errors"] == [message]
    assert result["code"] == "TURN_PREPARATION_USER_ACTION_REQUIRED"
    assert result["user_action"] == user_action
