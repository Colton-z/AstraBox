from __future__ import annotations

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


@pytest.mark.parametrize("stream", [False, True])
def test_cli_uploads_files_then_names_them_in_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stream: bool,
) -> None:
    uploads: list[list[tuple[str, str, bytes]]] = []
    posts = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(tmp_path) not in request.content.decode("utf-8", "replace")
        if request.method == "GET":
            data = {"output_seq": 0}
        elif request.url.path == "/api/v1/sessions/s1/attachments":
            parts = _multipart_files(request)
            uploads.append(parts)
            data = {"attachments": [
                {"attachment_id": f"a{len(uploads)}-{index}", "name": name, "media_type": media_type, "size": len(body)}
                for index, (name, media_type, body) in enumerate(parts)
            ]}
        else:
            assert request.method == "POST" and request.url.path == "/api/v1/sessions/s1/inputs"
            posts.append(json.loads(request.content))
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
    assert main([*command, *text, *flags, *attach(png, pdf, csv)]) == EXIT_OK
    assert uploads == [[
        ("chart.png", "image/png", b"image"),
        ("report.pdf", "application/pdf", b"%PDF-1.0"),
        ("指标.csv", "text/csv", b"a,b\n1,2\n"),
    ]]
    assert posts[0]["content"] == ("Review" if stream else "")
    assert posts[0]["attachments"] == [
        {"attachment_id": "a1-0", "kind": "image"},
        {"attachment_id": "a1-1", "kind": "file"},
        {"attachment_id": "a1-2", "kind": "file"},
    ]
    if not stream:
        assert posts[0]["client_message_id"] == "m1"
    sent = len(posts)
    for paths in ((tmp_path / "absent",), ()):
        assert main([*command, *flags, *attach(*paths)]) == EXIT_USAGE
    assert len(posts) == sent and len(uploads) == 1


def _multipart_files(request: httpx.Request) -> list[tuple[str, str, bytes]]:
    from email.parser import BytesParser
    from email.policy import HTTP

    head = f"content-type: {request.headers['content-type']}\r\n\r\n".encode()
    message = BytesParser(policy=HTTP).parsebytes(head + request.content)
    return [
        (str(part.get_filename()), part.get_content_type(), part.get_payload(decode=True))
        for part in message.iter_parts()
    ]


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
