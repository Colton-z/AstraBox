from __future__ import annotations

import base64
import io
import json
import sys
from functools import partial
from pathlib import Path

import httpx
import pytest

from astrabox.cli import main, mcp_server, run, sessions
from astrabox.cli.client import ApiClient
from astrabox.cli.output import EXIT_AUTH, EXIT_FAILED, EXIT_OK, EXIT_UNREACHABLE, EXIT_USAGE
from astrabox.core.service.orchestrator.engine.input_content import enforce_turn_input_limits, read_turn_input_content


@pytest.mark.parametrize("stream", [False, True])
def test_cli_attachments_use_ordered_input_blocks_and_session_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stream: bool,
) -> None:
    capabilities = {
        "input_content_types": ["text", "image", "document", "file"],
        "input_content_limits": {
            "image": {"media_types": ["image/png"], "max_count": 1},
            "document": {"media_types": ["application/pdf"]},
            "file": {"media_types": ["*/*"], "max_bytes": 9, "max_total_bytes": 12},
        },
    }
    posts = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert request.url.path == "/api/v1/sessions/s1"
            data = {"output_seq": 0, "engine_capabilities": capabilities}
        else:
            assert request.method == "POST" and request.url.path == "/api/v1/sessions/s1/inputs"
            payload = json.loads(request.content)
            _, blocks = read_turn_input_content(payload["content"])
            assert blocks is not None
            enforce_turn_input_limits(
                blocks, engine_kind="test", declared_types=capabilities["input_content_types"],
                input_content_limits=capabilities["input_content_limits"],
            )
            assert str(tmp_path) not in request.content.decode()
            posts.append(payload)
            data = {"input_id": "input-1"}
        return httpx.Response(200, json={"code": "OK", "data": data})

    monkeypatch.setattr(run if stream else sessions, "ApiClient", partial(ApiClient, transport=httpx.MockTransport(respond)))
    monkeypatch.setattr(run, "_collect", lambda *_args, **_kwargs: {"session_id": "s1", "text": "ok"})
    flags = ["-o", "json", "--endpoint", "https://deployment.example", "--token", "test-token"]
    command = ["run", "reports"] if stream else ["session", "send", "s1"]
    flags.extend(["--session", "s1"] if stream else ["--client-message-id", "m1"])
    png, pdf, csv = [tmp_path / name for name in ("chart.png", "report.pdf", "指标.csv")]
    png.write_bytes(b"image")
    pdf.write_bytes(b"%PDF-1.0")
    csv.write_bytes(b"a,b\n1,2\n")

    def attach(*paths):
        return [arg for path in paths for arg in ("--attach", str(path))]

    text = ["Review"] if stream else []
    args = [*command, *text, *flags, *attach(png, pdf, csv)]
    assert main(args) == EXIT_OK
    assert "source" not in capsys.readouterr().out
    stored = posts[0]["content"]
    if stream:
        assert stored[0] == {"type": "text", "text": "Review"}
        stored = stored[1:]
    else:
        assert main(args) == EXIT_OK
        assert posts[0] == posts[1] and posts[0]["client_message_id"] == "m1"
    assert [part["type"] for part in stored] == ["image", "document", "file"]
    assert [part["filename"] for part in stored] == [png.name, pdf.name, csv.name]
    assert [base64.b64decode(part["source"]["data"]) for part in stored] == [b"image", b"%PDF-1.0", csv.read_bytes()]
    assert main([*command, *flags, *attach("file:" + str(pdf))]) == EXIT_OK
    assert posts[-1]["content"][0]["type"] == "file"
    sent = len(posts)
    for paths in ((png, png), (csv, csv), (tmp_path / "absent",), ("image:" + str(pdf),), ()):
        assert main([*command, *flags, *attach(*paths)]) == EXIT_USAGE
    assert len(posts) == sent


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
        ("GET", session_path): {"output_seq": 0, "pending_interaction": None},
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


@pytest.mark.parametrize(
    ("disconnect", "expected_exit"),
    [(False, EXIT_AUTH), (True, EXIT_UNREACHABLE)],
    ids=["http-refusal", "transport-disconnect"],
)
def test_run_reports_a_stream_failure_with_the_session_id(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    disconnect: bool,
    expected_exit: int,
) -> None:
    session_path = "/api/v1/sessions/session-1"
    requests: list[tuple[str, str]] = []
    payloads = {
        ("GET", "/api/v1/agents"): [{"name": "reviewer", "agent_id": "agent-1"}],
        ("POST", "/api/v1/agents/agent-1/conversations"): {"session_id": "session-1"},
        ("GET", session_path): {"output_seq": 0, "pending_interaction": None},
        ("POST", f"{session_path}/inputs"): {"input_id": "input-1"},
    }

    def respond(request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.path)
        requests.append(key)
        if key == ("GET", f"{session_path}/stream"):
            if disconnect:
                raise httpx.RemoteProtocolError("Server disconnected without sending a response")
            return httpx.Response(
                401, json={"code": "AUTH_REQUIRED", "message": "Sign in to read the Session."}
            )
        return httpx.Response(200, json={"code": "OK", "data": payloads[key]})

    monkeypatch.setattr(run, "ApiClient", partial(ApiClient, transport=httpx.MockTransport(respond)))
    exit_code = main([
        "run", "reviewer", "Review the report", "--endpoint", "https://deployment.example",
        "--token", "test-token", "-o", "json",
    ])

    assert exit_code == expected_exit
    assert requests.count(("POST", f"{session_path}/inputs")) == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure["session_id"] == "session-1"
    if disconnect:
        assert "Server disconnected" in failure["error"]
    else:
        assert failure["status"] == 401
        assert failure["code"] == "AUTH_REQUIRED"
        assert "Sign in to read the Session." in failure["error"]


def test_mcp_run_marks_a_business_refusal_as_a_tool_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    failure = {
        "session_id": "session-1",
        "errors": ["Confirm access to start the Agent."],
        "code": "TURN_PREPARATION_USER_ACTION_REQUIRED",
        "user_action": {"url": "https://identity.example/confirm"},
    }
    monkeypatch.setattr(mcp_server, "call_tool", lambda *_args: failure)
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "astrabox_run", "arguments": {"agent": "reviewer", "task": "Review"}},
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request) + "\n"))

    assert main(["mcp", "serve", "--endpoint", "https://deployment.example", "--token", "test-token"]) == 0

    response = json.loads(capsys.readouterr().out)
    assert response["id"] == 1
    assert response["result"]["isError"] is True
    assert response["result"]["structuredContent"] == failure
