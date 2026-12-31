"""End-to-end CLI tests covering all full-surface resource, session, and admin groups."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from astrabox.cli import main
from astrabox.cli.client import ApiClient, Endpoint
from astrabox.cli.output import EXIT_FAILED, EXIT_OK, EXIT_USAGE


class _RecordingBackend:
    """In-memory MockTransport router recording calls and returning envelope responses."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        query = request.url.query.decode("utf-8")
        method = request.method.upper()
        ctype = request.headers.get("content-type", "")
        if "application/json" in ctype and request.content:
            body: Any = json.loads(request.content.decode("utf-8"))
        elif request.content:
            body = f"<{len(request.content)} bytes>"
        else:
            body = None
        self.calls.append((method, path, query, body))

        if path == "/api/v1/sessions/s1/terminal/stream":
            sse = (
                'event: ack\ndata: {"command_id": "cmd-1"}\n\n'
                'event: stdout\ndata: {"data": "ok\\n"}\n\n'
                'event: cwd\ndata: {"cwd": "/workspace"}\n\n'
                'event: exit\ndata: {"exit_code": 0}\n\n'
            )
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        if path == "/api/v1/sessions/s1/stream":
            sse = 'event: delta\ndata: {"seq": 1}\n\n'
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        if path in ("/api/v1/sessions/s1/files/download", "/api/v1/share/tok1/files/download"):
            return httpx.Response(
                200,
                content=b"hello-bytes",
                headers={"content-disposition": 'attachment; filename="note.txt"'},
            )
        if path == "/api/v1/admin/sessions/transcripts":
            return httpx.Response(
                200,
                content=b"TARDATA",
                headers={"content-disposition": 'attachment; filename="transcripts.tar.gz"'},
            )
        if path == "/api/v1/agents/ag1" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "code": "OK",
                    "message": "ok",
                    "data": {
                        "agent_id": "ag1",
                        "name": "orig",
                        "model": "claude-sonnet",
                        "runtime_profile_name": "default",
                        "version": 3,
                    },
                },
            )
        if path == "/api/v1/assistants" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "code": "OK",
                    "message": "ok",
                    "data": [
                        {
                            "assistant_id": "as1",
                            "display_name": "MyAssistant",
                            "runtime_profile_name": "default",
                            "workspace_state": "READY",
                        }
                    ],
                },
            )
        if path == "/api/v1/assistants/as1/workspace/hibernate" and method == "POST":
            return httpx.Response(
                200,
                json={"code": "OK", "message": "ok", "data": {"assistant_id": "as1", "hibernated": True}},
            )
        if path == "/api/v1/admin-api/assistants/as1/workspace/hibernate" and method == "POST":
            return httpx.Response(
                200,
                json={"code": "OK", "message": "ok", "data": {"assistant_id": "as1", "hibernated": True}},
            )
        if path == "/api/v1/admin/runtime-profiles" and method == "GET":
            return httpx.Response(
                200,
                json={"code": "OK", "message": "ok", "data": [{"name": "default", "enabled": True}]},
            )
        if path == "/api/v1/raw-check" and method == "GET":
            return httpx.Response(201, json={"custom": True}, headers={"x-check": "1"})

        return httpx.Response(
            200,
            json={"code": "OK", "message": "ok", "data": {"path": path, "method": method, "ok": True}},
        )


def _wire(monkeypatch: pytest.MonkeyPatch, backend: _RecordingBackend) -> None:
    transport = httpx.MockTransport(backend.handler)

    class _MockApiClient(ApiClient):
        def __init__(self, endpoint: Endpoint, **kwargs: Any) -> None:
            kwargs["transport"] = transport
            super().__init__(endpoint, **kwargs)

    for mod in (
        "astrabox.cli.agents",
        "astrabox.cli.a2a",
        "astrabox.cli.assistants",
        "astrabox.cli.deployments",
        "astrabox.cli.model_accounts",
        "astrabox.cli.platform_resources",
        "astrabox.cli.resources",
        "astrabox.cli.sessions",
    ):
        monkeypatch.setattr(f"{mod}.ApiClient", _MockApiClient)


def test_serve_channel_file_limit_overrides_settings(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from astrabox.config.settings import MAX_CHANNEL_MESSAGE_BYTES, get_settings

    values = []

    def capture(*args, **kwargs):
        values.append(get_settings().channel_file_max_bytes)
        return 0

    monkeypatch.setattr("astrabox.cli.serve._serve_until_stopped", capture)
    monkeypatch.setenv("ASTRABOX_CHANNEL_FILE_MAX_BYTES", "30000000")
    get_settings.cache_clear()
    try:
        assert main(["serve"]) == 0
        assert main(["serve", "--channel-file-max-bytes", "52428800"]) == 0
        for value in ("0", "-1", str(MAX_CHANNEL_MESSAGE_BYTES + 1)):
            assert main(["serve", "--channel-file-max-bytes", value]) != 0
            assert "--channel-file-max-bytes" in capsys.readouterr().err
        assert values == [30_000_000, 52_428_800]
    finally:
        get_settings.cache_clear()


def test_agent_task_cli_preserves_message_identity_and_follows_only_a_known_task(monkeypatch, capsys, tmp_path):
    calls = []

    def respond(request):
        assert request.method == "POST" and request.url.path == "/api/v1/agents/ag1/a2a"
        assert request.headers["A2A-Version"] == "1.0"
        body = json.loads(request.content)
        calls.append(body)
        reply = {"jsonrpc": "2.0", "id": body["id"]}
        task = {"id": "t1", "contextId": "ctx", "metadata": {"session_id": "s1"},
                "status": {"state": "TASK_STATE_SUBMITTED"}}
        if body["params"].get("id") == "missing":
            return httpx.Response(200, json={**reply, "error": {"code": -32001, "message": "Task not found"}})
        if body["method"] == "SendMessage":
            assert body["params"]["configuration"] == {"returnImmediately": True}
            return httpx.Response(200, json={**reply, "result": {"task": task}})
        assert body["method"] == "GetTask" and body["params"] == {"id": "t1"}
        return httpx.Response(200, json={**reply, "result": task})

    backend = _RecordingBackend()
    monkeypatch.setattr(backend, "handler", respond)
    _wire(monkeypatch, backend)

    def run(action, *params):
        assert main(["agent", "task", action, "ag1", *params, "-o", "json"]) == EXIT_OK
        return json.loads(capsys.readouterr().out)

    first = run("start", "--message-id", "m1", "--message", "first")
    assert len(calls) == 1 and first["task"]["id"] == "t1"
    assert first["context_id"] == "ctx" and first["session_id"] == "s1"
    assert calls[0]["params"]["message"] == {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "first"}]}
    assert run("get", "t1") == first
    prompt = tmp_path / "message"
    prompt.write_text("follow up", encoding="utf-8")
    run("follow-up", "t1", "--message-id", "m2", "--message-file", str(prompt))
    assert [c["method"] for c in calls[-2:]] == ["GetTask", "SendMessage"]
    assert calls[-1]["params"]["message"] == {
        "contextId": "ctx", "messageId": "m2", "role": "ROLE_USER", "parts": [{"text": "follow up"}],
    }
    prompt.write_text('{"decision":"decline"}', encoding="utf-8")
    run("answer", "t1", "--interaction-id", "i1", "--answer-file", str(prompt), "--message-id", "m3")
    assert calls[-1]["params"]["message"]["taskId"] == "t1"
    assert calls[-1]["params"]["message"]["parts"] == [
        {"data": {"interaction_id": "i1", "answer": {"decision": "decline"}}},
    ]
    assert main(["agent", "task", "follow-up", "ag1", "missing", "--message-id", "m4", "--message", "x"]) == EXIT_FAILED
    assert "Task not found" in capsys.readouterr().err and calls[-1]["method"] == "GetTask"


def test_full_cli_surface_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    backend = _RecordingBackend()
    _wire(monkeypatch, backend)
    ep = ["--endpoint", "http://testserver", "-o", "json"]

    def run(argv: list[str]) -> Any:
        code = main([*argv, *ep])
        assert code == EXIT_OK, argv
        return json.loads(capsys.readouterr().out)

    # whoami & system & api
    assert run(["whoami"])["path"] == "/api/v1/user/current"
    assert run(["whoami", "--session"])["path"] == "/api/v1/auth/session"
    assert run(["system", "overview"])["path"] == "/api/v1/admin/system/overview"
    assert run(["system", "health", "--admin-api"])["path"] == "/api/v1/admin-api/process/health"
    assert run(["system", "errors", "--limit", "10"])["path"] == "/api/v1/admin/errors"
    assert run(["system", "logs", "--lines", "20", "--level", "ERROR"])["path"] == "/api/v1/admin/logs"
    raw_out = run(["api", "GET", "/api/v1/raw-check", "--raw"])
    assert raw_out["status"] == 201 and raw_out["body"]["custom"] is True

    # schedule
    assert run(["schedule", "list"]) == [{"path": "/api/v1/me/schedules", "method": "GET", "ok": True}]
    assert run([
        "schedule", "create",
        "--name", "daily", "--schedule-cron", "0 9 * * *", "--schedule-timezone", "UTC",
        "--prompt-prefix", "Morning brief", "--source-assistant", "as1",
    ])["path"] == "/api/v1/me/schedules"
    assert run(["schedule", "disable", "sch-1"])["path"] == "/api/v1/me/schedules/sch-1"
    assert run(["schedule", "delete", "sch-1", "--yes"])["path"] == "/api/v1/me/schedules/sch-1"

    # agent full commands + partial update preservation
    assert run(["agent", "list", "--q", "rev"])["path"] == "/api/v1/agents"
    assert run(["agent", "update", "ag1", "--description", "New desc"])["path"] == "/api/v1/agents/ag1"
    last_put = [c for c in backend.calls if c[0] == "PUT" and c[1] == "/api/v1/agents/ag1"][-1]
    assert last_put[3]["name"] == "orig" and last_put[3]["version"] == 3 and last_put[3]["description"] == "New desc"
    assert run(["agent", "favorite", "ag1"])["path"] == "/api/v1/agents/ag1/favorite"
    assert run(["agent", "version-restore", "ag1", "2"])["path"] == "/api/v1/agents/ag1/versions/2/restore"
    assert run(["agent", "prewarm", "refresh", "ag1"])["path"] == "/api/v1/agents/ag1/prepared-runtime/refresh"
    assert run(["agent", "mcp-servers", "set", "ag1", "--server", "m1"])["path"] == "/api/v1/admin/agents/ag1/mcp-servers"
    assert run(["agent", "connectors", "bind", "ag1", "c1"])["path"] == "/api/v1/agents/ag1/connectors/c1"

    # assistant full commands
    assert run(["assistant", "list"])[0]["assistant_id"] == "as1"
    assert run(["assistant", "primary", "--display-name", "Main"])["path"] == "/api/v1/assistants/primary"
    assert run(["assistant", "hibernate", "as1", "--user-id", "u2"])["hibernated"] is True
    assert run(["assistant", "defaults", "set", "--model", "gpt-5"])["path"] == "/api/v1/admin/assistant-defaults"
    assert run(["assistant", "delete", "MyAssistant", "--yes"])["path"] == "/api/v1/assistants/as1"

    # session full commands (files, SSE exec, share, admin diagnostics)
    local_upload = tmp_path / "hello.txt"
    local_upload.write_text("upload body", encoding="utf-8")
    dl_dest = tmp_path / "downloaded.txt"
    hist_file = tmp_path / "hist.json"
    hist_file.write_text('[{"role":"user","content":"hi"}]', encoding="utf-8")

    assert run(["session", "list", "--all", "--page-size", "20"])["path"] == "/api/v1/admin/sessions/all"
    assert run(["session", "send", "s1", "hello"])["path"] == "/api/v1/sessions/s1/inputs"
    assert run(["session", "answer", "s1", "int-1", "--decision", "approve"])["path"] == "/api/v1/sessions/s1/interactions/int-1/answer"
    assert run(["session", "stream", "s1", "--limit", "1"])["events"][0]["data"]["seq"] == 1
    assert run(["session", "files", "upload", "s1", str(local_upload), "--path", "docs"])["path"] == "/api/v1/sessions/s1/files/upload"
    dl_meta = run(["session", "files", "download", "s1", "docs/hello.txt", "--dest", str(dl_dest)])
    assert dl_meta["bytes"] == len(b"hello-bytes") and dl_dest.read_bytes() == b"hello-bytes"
    exec_out = run(["session", "exec", "s1", "echo ok", "--cwd", "/workspace"])
    assert exec_out["exit_code"] == 0 and exec_out["stdout"] == "ok\n"
    assert run(["session", "share", "create", "s1", "--allow-download"])["path"] == "/api/v1/sessions/s1/share"
    assert run(["session", "kill", "s1", "--yes"])["path"] == "/api/v1/admin/sessions/s1/kill"
    assert run(["session", "history-import", "s1", "--file", str(hist_file)])["path"] == "/api/v1/admin/sessions/s1/history-import"

    # runtime-profile, environment, mcp-server, mcp-token, connector, artifact, model-account, sandbox
    rp_file = tmp_path / "rp.json"
    rp_file.write_text('{"engine_kind":"codex","enabled":true}', encoding="utf-8")
    sec_file = tmp_path / "secret.txt"
    sec_file.write_text("client-sec-123\n", encoding="utf-8")

    assert run(["runtime-profile", "get", "default"])["name"] == "default"
    assert run(["runtime-profile", "put", "default", "--from-file", str(rp_file)])["path"] == "/api/v1/admin/runtime-profiles/default"
    assert run(["environment", "update", "default", "--display-name", "Default", "--version", "2"])["path"] == "/api/v1/admin/environments/default"
    assert run(["mcp-server", "create", "--name", "M", "--url", "https://mcp.example"])["path"] == "/api/v1/admin/mcp-servers"
    assert run(["mcp-token", "create", "--name", "ci", "--scope", "read"])["path"] == "/api/v1/mcp-tokens"
    assert run(["api-key", "create", "--name", "foundry", "--scope", "astrabox:read,astrabox:write"])["path"] == "/api/v1/api-keys"
    assert run(["connector", "put", "slack", "--client-id", "cid", "--client-secret-file", str(sec_file)])["path"] == "/api/v1/admin/connectors/slack"
    assert run(["artifact", "version-restore", "art1", "2"])["path"] == "/api/v1/artifacts/art1/versions/2/restore"
    assert run(["model-account", "update", "acc1", "--label", "Work", "--default"])["path"] == "/api/v1/me/model-accounts/acc1"
    assert run(["sandbox", "diagnostics", "sbx1", "env"])["path"] == "/api/v1/admin/sandboxes/sbx1/diagnostics/env"
    assert run(["sandbox", "idle-sweep"])["path"] == "/api/v1/admin/sandbox-idle-sweep"


def test_confirmation_required_on_destructive_cli_commands(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (
        ["agent", "delete", "ag1"],
        ["assistant", "delete", "as1"],
        ["deployment", "delete", "d1", "--agent", "ag1"],
        ["session", "delete", "s1"],
        ["artifact", "delete", "art1"],
        ["mcp-server", "delete", "m1"],
        ["mcp-token", "delete", "t1"],
        ["api-key", "delete", "k1"],
        ["connector", "delete", "c1"],
        ["runtime-profile", "delete", "rp1"],
        ["model-account", "delete", "acc1"],
    ):
        code = main([*argv, "--endpoint", "http://testserver"])
        capsys.readouterr()
        assert code != EXIT_OK
        assert code != EXIT_FAILED  # EXIT_USAGE


@pytest.mark.parametrize("binding", ["jsonrpc", "http"])
def test_agent_task_cli_both_bindings_stream_safely_and_handle_callback_credentials(monkeypatch, capsys, tmp_path, binding):
    task = {"id": "task", "contextId": "ctx", "metadata": {"session_id": "sid"},
            "status": {"state": "TASK_STATE_COMPLETED"}}
    calls = []
    final = True

    def respond(request):
        assert request.headers["a2a-version"] == "1.0"
        data = json.loads(request.content) if request.content else {}
        rpc = binding == "jsonrpc"
        method = data["method"] if rpc else request.url.path.removeprefix("/api/v1/agents/ag1/a2a")
        body = data["params"] if rpc else data or dict(request.url.params)
        calls.append((method, body))

        def wire(payload):
            return {"jsonrpc": "2.0", "id": data["id"], "result": payload} if rpc else payload

        if method in {"SendStreamingMessage", "/message:stream", "SubscribeToTask", "/tasks/task:subscribe"}:
            state = {"state": "TASK_STATE_WORKING"}
            events = [wire({"task": {**task, "status": state}})]
            if final:
                events.append(wire({"statusUpdate": {"taskId": "task", "status": task["status"]}}))
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text="".join(f"data: {json.dumps(item)}\n\n" for item in events))
        if method in {"CreateTaskPushNotificationConfig", "/tasks/task/pushNotificationConfigs"}:
            assert body["token"] == "callback-secret"
            return httpx.Response(200, json=wire({"id": "config", "taskId": "task", "url": body["url"]}))
        if method in {"DeleteTaskPushNotificationConfig", "/tasks/task/pushNotificationConfigs/config"}:
            return httpx.Response(200, json=wire(None)) if rpc else httpx.Response(204)
        if method in {"ListTasks", "/tasks"}:
            assert body["status"] == "TASK_STATE_WORKING" and str(body["historyLength"]) == "0"
            return httpx.Response(200, json=wire({"tasks": [], "totalSize": 0}))
        if method in {"CancelTask", "/tasks/task:cancel"}:
            return httpx.Response(200, json=wire(task))
        raise AssertionError(method)

    backend = _RecordingBackend()
    monkeypatch.setattr(backend, "handler", respond)
    _wire(monkeypatch, backend)

    def run(*argv, code=EXIT_OK):
        assert main(["agent", "task", *argv, "--binding", binding, "-o", "json"]) == code
        capture = capsys.readouterr()
        assert "callback-secret" not in capture.out + capture.err
        return capture

    invalid = run("start", "ag1", "--message-id", "m1", "--message-file", "-", "--data-file", "-", code=EXIT_USAGE)
    assert "stdin" in json.loads(invalid.out)["error"] and not calls
    attachment = tmp_path / "test.txt"
    attachment.write_text("hello")
    result = run("start", "ag1", "--message-id", "m1", "--attach", str(attachment), "--stream",
                 "--reference-task-id", "prior")
    assert len(result.out.splitlines()) == 2
    message = calls[-1][1]["message"]
    assert message["parts"] == [{"raw": "aGVsbG8=", "filename": "test.txt", "mediaType": "text/plain"}]
    assert message["referenceTaskIds"] == ["prior"]
    assert json.loads(run("list", "ag1", "--status", "working", "--history-length", "0").out)["totalSize"] == 0
    assert json.loads(run("cancel", "ag1", "task", "--yes").out)["task"] == task
    config = tmp_path / "hook.json"
    config.write_text(json.dumps({"url": "https://alerts.example.org/tasks", "token": "callback-secret"}))
    assert json.loads(run("push", "create", "ag1", "task", "--from-file", str(config)).out)["id"] == "config"
    assert json.loads(run("push", "delete", "ag1", "task", "config", "--yes").out)["deleted"]
    final = False
    interrupted = run("subscribe", "ag1", "task", code=EXIT_FAILED)
    first, failure = map(json.loads, interrupted.out.splitlines())
    assert first["task"]["id"] == "task" and failure["ok"] is False
    assert "ended before a terminal event" in failure["error"] and not interrupted.err


def test_api_key_create_table_shows_secret_and_env_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from astrabox.cli.client import resolve_endpoint

    # Env var fallback: ASTRABOX_URL / ASTRABOX_API_KEY used when primary vars unset.
    for key in (
        "ASTRABOX_ENDPOINT",
        "ASTRABOX_URL",
        "ASTRABOX_TOKEN",
        "ASTRABOX_API_KEY",
        "ASTRABOX_CLIENT_ID",
        "ASTRABOX_CLIENT_SECRET",
        "ASTRABOX_TOKEN_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("ASTRABOX_URL", "https://fallback.astrabox.ai/")
    monkeypatch.setenv("ASTRABOX_API_KEY", "astrabox_ak_fallback")
    ep_fallback = resolve_endpoint()
    assert ep_fallback.base_url == "https://fallback.astrabox.ai"
    assert ep_fallback.token == "astrabox_ak_fallback"

    # Primary vars ASTRABOX_ENDPOINT / ASTRABOX_TOKEN take precedence over fallbacks.
    monkeypatch.setenv("ASTRABOX_ENDPOINT", "https://primary.astrabox.ai")
    monkeypatch.setenv("ASTRABOX_TOKEN", "primary-token")
    ep_primary = resolve_endpoint()
    assert ep_primary.base_url == "https://primary.astrabox.ai"
    assert ep_primary.token == "primary-token"

    # Default table output of `astrabox api-key create` prints the one-time secret.
    secret = "astrabox_ak_once_only_secret"

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(self, path: str, *, json: Any = None) -> dict[str, Any]:
            assert path == "/api/v1/api-keys"
            return {
                "key_id": "apk_123",
                "name": json["name"],
                "key_prefix": "astrabox_ak_once",
                "secret": secret,
                "scopes": ["astrabox:read", "astrabox:write"],
                "expires_at": None,
                "created_at": "2026-12-28T00:00:00Z",
            }

    monkeypatch.setattr("astrabox.cli.platform_resources._client", lambda args: _FakeClient())
    code = main(["api-key", "create", "--name", "foundry", "--endpoint", "http://testserver"])
    assert code == EXIT_OK
    out = capsys.readouterr().out
    assert "secret" in out.lower()
    assert secret in out
