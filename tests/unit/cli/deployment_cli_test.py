"""Tests for Deployment/Webhook/Channel CLI, backend schema/deliveries, and CWD sys.path isolation."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from astrabox.api.routes import deployments as deployment_routes
from astrabox.api.routes._shared import handle_api_error, handle_request_validation_error
from astrabox.cli import main, mcp_server
from astrabox.cli.client import ApiClient, Endpoint
from astrabox.cli.output import EXIT_OK, EXIT_USAGE
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext
from astrabox.common.utils.webhook_signature import signed_request_refusal
from astrabox.core.service.orchestrator.deployment_schema import get_deployment_schema
from astrabox.core.service.orchestrator.deployment_service import DeploymentService
from astrabox.providers import register_builtin_providers


def _patch_client(monkeypatch: pytest.MonkeyPatch, app: FastAPI) -> None:
    asgi_client = TestClient(app)

    def _forward(request: httpx.Request) -> httpx.Response:
        target = request.url.raw_path.decode("ascii")
        res = asgi_client.request(
            request.method,
            target,
            content=request.content,
            headers=dict(request.headers),
        )
        return httpx.Response(
            status_code=res.status_code,
            headers=dict(res.headers),
            content=res.content,
        )

    transport = httpx.MockTransport(_forward)

    class _RoutedApiClient(ApiClient):
        def __init__(self, endpoint: Endpoint, **kwargs: Any) -> None:
            kwargs["transport"] = transport
            super().__init__(endpoint, **kwargs)

    for mod_name in (
        "astrabox.cli.deployments",
        "astrabox.cli.resources",
        "astrabox.cli.mcp_server",
        "astrabox.cli.platform_resources",
    ):
        monkeypatch.setattr(f"{mod_name}.ApiClient", _RoutedApiClient)


class _StubDeploymentService:
    def __init__(self) -> None:
        self.agents: dict[str, dict[str, Any]] = {
            "agent-1": {"agent_id": "agent-1", "name": "reviewer", "version": 1, "model": "m", "runtime_profile_name": "default"}
        }
        self.deployments: dict[str, dict[str, Any]] = {}
        self.deliveries: list[dict[str, Any]] = [
            {
                "item_id": "item-1",
                "deployment_id": "dep-1",
                "dedup_key": "evt-1",
                "channel_name": "generic_json",
                "state": "SETTLED",
                "attempts": 1,
                "session_id": "sess-1",
                "resolved_conversation_key": "room-1",
                "participant": "alice",
                "execution_user_id": "owner-1",
                "binding_revision": "rev-1",
                "last_error": None,
                "ignored_reason": None,
                "provider_ignore_reason": None,
                "created_at": "2026-12-07T00:00:00Z",
                "updated_at": "2026-12-07T00:00:01Z",
            }
        ]
        self.links: list[dict[str, Any]] = []
        self._seq = 0

    async def get_deployment_schema(self, _user: Any) -> dict[str, Any]:
        return get_deployment_schema(await self.list_channel_providers(_user))

    async def list_channel_providers(self, _user: Any, *, agent_id: str = "") -> list[dict[str, Any]]:
        return [
            {
                "channel": "generic_json",
                "scene": "channel:generic_json",
                "uses_trigger_secret": True,
                "can_configure_execution_user": True,
                "supports_source": False,
                "execution_modes": ["owner", "account", "linked"],
                "config_fields": ["signed_requests"],
                "credential_fields": [],
                "callback_path": None,
            }
        ]

    async def list_deployments(self, _user: Any) -> list[dict[str, Any]]:
        return [dict(v) for v in self.deployments.values()]

    async def list_agent_deployments(self, _user: Any, agent_id: str) -> list[dict[str, Any]]:
        return [dict(v) for v in self.deployments.values() if v.get("agent_id") == agent_id]

    async def create_agent_deployment(
        self, _user: Any, agent_id: str, payload: dict[str, Any], **_kw: Any
    ) -> dict[str, Any]:
        self._seq += 1
        dep_id = f"dep-{self._seq}"
        rec = {
            "deployment_id": dep_id,
            "environment_name": "default",
            "agent_id": agent_id,
            "agent_name": self.agents.get(agent_id, {}).get("name"),
            "enabled": True,
            "scene": payload["scene"],
            "name": payload.get("name"),
            "prompt_prefix": payload.get("prompt_prefix", ""),
            "attention_policy": payload.get("attention_policy"),
            "channel_prompt_template": payload.get("channel_prompt_template"),
            "channel_config": payload.get("channel_config"),
            "secret": payload.get("secret") or f"sec-{dep_id}",
            "execution_mode": payload.get("execution_mode"),
            "execution_user_id": payload.get("execution_user_id"),
            "allowed_participants": payload.get("allowed_participants"),
        }
        self.deployments[dep_id] = rec
        return dict(rec)

    async def update_agent_deployment(
        self, _user: Any, agent_id: str, deployment_id: str, patch: dict[str, Any]
    ) -> dict[str, Any]:
        rec = self.deployments[deployment_id]
        assert rec["agent_id"] == agent_id
        for key, value in patch.items():
            rec[key] = value
        return {k: v for k, v in rec.items() if k != "secret"}

    async def delete_agent_deployment(self, _user: Any, _agent_id: str, deployment_id: str) -> dict[str, Any]:
        self.deployments.pop(deployment_id, None)
        return {"deployment_id": deployment_id, "deleted": True}

    async def list_deployment_runs(self, _user: Any, _agent_id: str, dep_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        return [{
            "run_id": "run-1",
            "deployment_id": dep_id,
            "agent_id": "agent-1",
            "assistant_id": None,
            "trigger": "manual",
            "status": "COMPLETED",
            "scheduled_for": None,
            "replayed_from_run_id": None,
            "session_id": "sess-1",
            "input_id": "inp-1",
            "error": None,
            "created_at": "2026-12-07T00:00:00Z",
        }][:limit]

    async def trigger_deployment_run(self, _user: Any, _agent_id: str, dep_id: str) -> dict[str, Any]:
        return (await self.list_deployment_runs(_user, _agent_id, dep_id))[0]

    async def replay_deployment_run(self, _user: Any, _agent_id: str, dep_id: str, run_id: str) -> dict[str, Any]:
        row = (await self.list_deployment_runs(_user, _agent_id, dep_id))[0]
        row["replayed_from_run_id"] = run_id
        return row

    async def list_deployment_deliveries(
        self, _user: Any, _agent_id: str, dep_id: str, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        return [d for d in self.deliveries if d["deployment_id"] == dep_id][:limit]

    async def trigger_deployment(
        self, deployment_id: str, *, headers: dict[str, str], raw_body: bytes
    ) -> dict[str, Any]:
        dep = self.deployments[deployment_id]
        if dep["scene"] == "hmac":
            refusal = signed_request_refusal(str(dep.get("secret") or ""), headers, raw_body)
            if refusal is not None:
                raise APIError(code="DEPLOYMENT_UNAUTHORIZED", message=refusal, status_code=401)
        return {"deployment_id": deployment_id, "session_id": "sess-trig", "status": "accepted"}

    async def list_agent_deployment_account_links(self, _user: Any, _aid: str, _dep_id: str) -> list[dict[str, Any]]:
        return list(self.links)

    async def put_agent_deployment_account_link(
        self, _user: Any, _aid: str, _dep_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        row = {
            "participant": payload["participant"],
            "user_id": payload["user_id"],
            "linked_by": "owner-1",
            "linked_at": "2026-12-07T00:00:00Z",
        }
        self.links = [row]
        return row

    async def delete_agent_deployment_account_link(
        self, _user: Any, _aid: str, _dep_id: str, participant: str
    ) -> dict[str, Any]:
        self.links = [link for link in self.links if link["participant"] != participant]
        return {"participant": participant, "deleted": True}

    async def list_assistant_deployments(self, _user: Any, _asst_id: str) -> list[dict[str, Any]]:
        return []

    async def create_assistant_deployment(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    async def update_assistant_deployment(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    async def delete_assistant_deployment(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    async def list_assistant_deployment_runs(self, *_a: Any, **_kw: Any) -> list[dict[str, Any]]:
        return []

    async def trigger_assistant_deployment_run(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    async def replay_assistant_deployment_run(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    async def list_assistant_deployment_deliveries(self, *_a: Any, **_kw: Any) -> list[dict[str, Any]]:
        return []


def _build_test_app(svc: _StubDeploymentService) -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(APIError, handle_api_error)
    app.add_exception_handler(RequestValidationError, handle_request_validation_error)

    async def _fake_user(_req: Request) -> UserContext:
        return UserContext(user_id="owner-1", org_id="org-1", roles=["admin"])

    old_dep_svc = deployment_routes.get_platform_service
    old_user = deployment_routes.get_current_user_context
    deployment_routes.get_platform_service = lambda: svc  # type: ignore[assignment]
    deployment_routes.get_current_user_context = _fake_user  # type: ignore[assignment]
    deployment_routes._registered_on = None
    try:
        deployment_routes.register_deployment_routes(app)
    finally:
        deployment_routes.get_platform_service = old_dep_svc
        deployment_routes.get_current_user_context = old_user

    @app.get("/api/v1/agents")
    async def list_agents():
        return {"code": "OK", "message": "ok", "data": list(svc.agents.values())}

    @app.get("/api/v1/exposed-ports/{deployment_id}/{port}/url")
    async def exposed_url(deployment_id: str, port: int):
        return {"code": "OK", "message": "ok", "data": {"url": f"https://port-{port}-{deployment_id}.example"}}

    return app


def test_sys_path_cwd_isolation_prevents_poisoned_cwd_module_shadowing(tmp_path: Path) -> None:
    """Running ``python -m astrabox.cli`` inside a dir with a broken ``cryptography.py`` still works."""
    poison = tmp_path / "cryptography.py"
    poison.write_text('raise RuntimeError("poisoned cryptography module from CWD!")\n', encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "astrabox.cli", "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert "deployment" in proc.stdout
    assert "whoami" in proc.stdout


@pytest.mark.asyncio
async def test_backend_deployment_service_accepts_optional_name_on_hmac_and_channel() -> None:
    register_builtin_providers()
    stored_rows: dict[str, dict[str, Any]] = {}

    class _Repo:
        environment_name = "default"

        async def create(self, dep_id: str, doc: dict[str, Any]) -> dict[str, Any]:
            row = {"deployment_id": dep_id, "environment_name": "default", **doc}
            stored_rows[dep_id] = dict(row)
            return dict(row)

        async def get_for_deployment(self, dep_id: str, agent_id: str, **_kw: Any) -> dict[str, Any] | None:
            r = stored_rows.get(dep_id)
            return dict(r) if r and r.get("agent_id") == agent_id else None

        async def update_for_deployment(
            self, dep_id: str, agent_id: str, updates: dict[str, Any], **_kw: Any
        ) -> dict[str, Any] | None:
            r = stored_rows.get(dep_id)
            if not r or r.get("agent_id") != agent_id:
                return None
            for k, v in updates.items():
                if v is None and k == "name":
                    r.pop("name", None)
                else:
                    r[k] = v
            return dict(r)

    agent_repo = AsyncMock()
    agent_repo.get_agent = AsyncMock(return_value={"agent_id": "ag-1", "created_by": "u1"})
    svc = DeploymentService(
        deployment_repo=_Repo(),  # type: ignore[arg-type]
        agent_repo=agent_repo,
        agent_service_getter=lambda: None,
        sessions_repo=AsyncMock(),
        session_runtime=AsyncMock(),
        session_facts=AsyncMock(),
        agent_config=AsyncMock(),
        channel_ingress=AsyncMock(),
    )
    actor = UserContext(user_id="u1", org_id="org-1", roles=["admin"])
    created = await svc.create(
        agent_id="ag-1",
        creator_user_id="u1",
        scene="channel:generic_json",
        name="  gh-events  ",
        channel_config={"signed_requests": True},
        actor=actor,
    )
    assert created["name"] == "gh-events"

    updated = await svc.update(
        created["deployment_id"],
        agent_id="ag-1",
        patch={"name": "gh-events-v2"},
        actor=actor,
    )
    assert updated["name"] == "gh-events-v2"


def test_prompt_preview_is_local_and_uses_the_runtime_renderer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("astrabox.cli.deployments._client", lambda _: pytest.fail("unexpected network access"))
    command = ["deployment", "preview-prompt", "-o", "json"]
    assert main(command) == EXIT_OK
    default = json.loads(capsys.readouterr().out)
    assert "{{message}}" in default["channel_prompt_template"]
    assert "未 @ 你" in default["content"] and "Sam" not in default["content"]
    assert main([*command, "--mentioned", "--with-history"]) == EXIT_OK
    preview = json.loads(capsys.readouterr().out)["content"]
    assert "已 @ 你" in preview and "Sam" in preview
    history = tmp_path / "history.json"
    history.write_text('[{"participant":"Pat","timestamp":"earlier","content":"old"}]', encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO("{{context}}\n{{participant}} {{mention}}\n{{message}}"))
    assert main([
        *command, "--channel-prompt-template-file", "-", "--participant", "Kim", "--message", "raw {{mention}}",
        "--history-file", str(history),
    ]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["content"] == "- [earlier] Pat：old\nKim 未 @ 你\nraw {{mention}}"
    for bad in ("no variable", "{{message}}{{message}}", "{{message}} {{unknown}}"):
        assert main([*command, "--channel-prompt-template", bad, "--validate-only"]) == EXIT_USAGE
        assert "Invalid group prompt" in json.loads(capsys.readouterr().out)["error"]
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"response_instruction":"private rule"}'))
    assert main([*command, "--from-file", "-"]) == EXIT_USAGE
    error = json.loads(capsys.readouterr().out)["error"]
    assert "response_instruction" in error and "private rule" not in error


def test_channel_template_can_replace_older_rules_in_one_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    svc = _StubDeploymentService()
    svc.deployments["dep-1"] = {
        "deployment_id": "dep-1", "environment_name": "default", "agent_id": "agent-1",
        "scene": "channel:generic_json", "enabled": True, "attention_policy": "agent_decided",
        "prompt_prefix": "Classify issues", "response_instruction": "respond=false",
    }
    _patch_client(monkeypatch, _build_test_app(svc))
    command = [
        "deployment", "update", "dep-1", "--agent", "agent-1", "--endpoint", "http://testserver", "-o", "json",
    ]
    template = "Classify issues. Only call reply_to_channel if addressed.\n{{message}}"
    path = tmp_path / "channel.json"
    path.write_text(json.dumps({
        "prompt_prefix": "", "response_instruction": None, "channel_prompt_template": template,
    }), encoding="utf-8")
    preview = ["deployment", "preview-prompt", "dep-1", *command[3:]]
    assert main([*preview, "--from-file", str(path), "--validate-only"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out) == {"valid": True}
    assert svc.deployments["dep-1"]["prompt_prefix"] == "Classify issues"
    assert main([*command, "--from-file", str(path)]) == EXIT_OK
    result = json.loads(capsys.readouterr().out)
    assert result["channel_prompt_template"] == template
    assert not result["prompt_prefix"] and result["response_instruction"] is None
    assert main([*preview, "--message", "Hello"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["content"] == template.replace("{{message}}", "Hello")
    assert main([*command, "--channel-prompt-template", "Read {{message}}"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["channel_prompt_template"] == "Read {{message}}"
    assert main([*command, "--channel-prompt-template", ""]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["channel_prompt_template"] is None


def test_group_template_file_create_get_yaml_diff_apply_and_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    svc = _StubDeploymentService()
    _patch_client(monkeypatch, _build_test_app(svc))
    flags = ["--endpoint", "http://testserver", "-o", "json"]
    owner = ["--agent", "agent-1"]
    template = "原文\n{{message}}"
    path = tmp_path / "template.txt"
    path.write_text(template, encoding="utf-8")
    assert main([
        "deployment", "create", *flags, *owner, "--scene", "channel:generic_json", "--name", "group",
        "--attention-policy", "agent_decided", "--channel-prompt-template-file", str(path),
    ]) == EXIT_OK
    key = json.loads(capsys.readouterr().out)["deployment_id"]
    assert main(["deployment", "get", key, *flags, *owner]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["channel_prompt_template"] == template
    yaml = tmp_path / "astrabox.yaml"
    yaml.write_text(
        "version: 1\ndeployments:\n  - name: group\n    agent: reviewer\n    scene: channel:generic_json\n"
        "    attention_policy: agent_decided\n    channel_prompt_template: |-\n      Ask\n      {{message}}\n",
        encoding="utf-8",
    )
    for verb, expected in (("diff", "update"), ("apply", "update"), ("diff", "unchanged")):
        assert main([verb, "-f", str(yaml), *flags]) == EXIT_OK
        result = json.loads(capsys.readouterr().out)["resources"][0]
        assert result["action"] == expected
        assert svc.deployments[key]["channel_prompt_template"] == (
            template if verb == "diff" and expected == "update" else "Ask\n{{message}}"
        )
    assert main(["deployment", "update", key, *owner, *flags, "--reset-channel-prompt"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["channel_prompt_template"] is None
    yaml.write_text(yaml.read_text(encoding="utf-8").replace("{{message}}", "{{typo}}"), encoding="utf-8")
    assert main(["diff", "-f", str(yaml), *flags]) == EXIT_USAGE
    assert "Invalid group prompt" in json.loads(capsys.readouterr().out)["error"]
    assert svc.deployments[key]["channel_prompt_template"] is None


def test_deployment_cli_lifecycle_webhook_deliveries_and_declarative_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    svc = _StubDeploymentService()
    app = _build_test_app(svc)
    _patch_client(monkeypatch, app)

    # 1. Schema + MCP schema + providers
    assert main(["schema", "deployment", "--endpoint", "http://testserver", "-o", "json"]) == EXIT_OK
    schema_out = json.loads(capsys.readouterr().out)
    assert schema_out["webhook_signature"]["header_signature"] == "X-Webhook-Signature"
    prompt = next(field for field in schema_out["fields"] if field["key"] == "channel_prompt_template")
    assert prompt["max_length"] == 4000 and "{{message}}" in prompt["default"]
    assert set(prompt["variables"]) == {"message", "participant", "mention", "timestamp", "context"}

    mcp_schema = mcp_server.call_tool(Endpoint("http://testserver", None), "astrabox_schema", {"kind": "deployment"})
    assert any(s["scene"] == "hmac" for s in mcp_schema["scenes"])

    assert main(["deployment", "providers", "--endpoint", "http://testserver", "-o", "json"]) == EXIT_OK
    provs = json.loads(capsys.readouterr().out)
    assert provs[0]["scene"] == "channel:generic_json"

    # 2. Create channel:generic_json deployment with --signed-requests and --secret-file
    secret_file = tmp_path / "webhook.secret"
    secret_file.write_text("super-hmac-secret-123\n", encoding="utf-8")
    assert main([
        "deployment", "create",
        "--endpoint", "http://testserver",
        "--agent", "agent-1",
        "--scene", "channel:generic_json",
        "--name", "ci-hook",
        "--signed-requests",
        "--secret-file", str(secret_file),
        "-o", "json",
    ]) == EXIT_OK
    created = json.loads(capsys.readouterr().out)
    dep_id = created["deployment_id"]
    assert created["name"] == "ci-hook"
    assert created["channel_config"]["signed_requests"] is True
    assert created["trigger_url"] == f"http://testserver/api/v1/deployments/{dep_id}/trigger"
    assert "signed_requests=true" in created["auth_summary"]

    # 3. Toggle --no-signed-requests & disable/enable
    assert main([
        "deployment", "update", dep_id,
        "--endpoint", "http://testserver",
        "--agent", "agent-1",
        "--no-signed-requests",
        "-o", "json",
    ]) == EXIT_OK
    updated = json.loads(capsys.readouterr().out)
    assert updated["channel_config"]["signed_requests"] is False

    # 4. Runs, deliveries, account links, exposed-port-url
    assert main(["deployment", "deliveries", dep_id, "--endpoint", "http://testserver", "--agent", "agent-1", "-o", "json"]) == EXIT_OK
    deliv = json.loads(capsys.readouterr().out)
    assert deliv["items"][0]["item_id"] == "item-1"

    assert main(["deployment", "trigger", dep_id, "--endpoint", "http://testserver", "--agent", "agent-1", "-o", "json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["run_id"] == "run-1"

    assert main(["deployment", "replay", dep_id, "run-1", "--endpoint", "http://testserver", "--agent", "agent-1", "-o", "json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["replayed_from_run_id"] == "run-1"

    assert main(["deployment", "account-link", "set", dep_id, "--endpoint", "http://testserver", "--agent", "agent-1", "--participant", "alice", "--user-id", "u-alice", "-o", "json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["participant"] == "alice"
    assert main(["deployment", "account-link", "list", dep_id, "--endpoint", "http://testserver", "--agent", "agent-1", "-o", "json"]) == EXIT_OK
    assert len(json.loads(capsys.readouterr().out)) == 1
    assert main(["deployment", "account-link", "delete", dep_id, "--endpoint", "http://testserver", "--agent", "agent-1", "--participant", "alice", "--yes", "-o", "json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["deleted"] is True

    assert main(["deployment", "exposed-port-url", dep_id, "8080", "--endpoint", "http://testserver", "-o", "json"]) == EXIT_OK
    assert "8080" in json.loads(capsys.readouterr().out)["url"]

    # 5. Declarative astrabox.yaml diff/apply/destroy with HMAC deployment + fire-webhook
    yaml_file = tmp_path / "astrabox.yaml"
    yaml_file.write_text(
        "version: 1\n"
        "deployments:\n"
        "  - name: hmac-ci\n"
        "    agent: reviewer\n"
        "    scene: hmac\n"
        "    prompt_prefix: 'Review:'\n"
        f"    secret_file: {secret_file.name}\n",
        encoding="utf-8",
    )
    assert main(["diff", "-f", str(yaml_file), "--endpoint", "http://testserver", "-o", "json"]) == EXIT_OK
    diff_res = json.loads(capsys.readouterr().out)
    assert diff_res["resources"][0]["action"] == "create"
    assert "super-hmac-secret-123" not in json.dumps(diff_res)

    assert main(["apply", "-f", str(yaml_file), "--endpoint", "http://testserver", "-o", "json"]) == EXIT_OK
    apply_res = json.loads(capsys.readouterr().out)
    assert apply_res["resources"][0]["action"] == "create"

    # Find hmac-ci and fire signed webhook directly via CLI
    assert main(["get", "deployments", "hmac-ci", "--endpoint", "http://testserver", "-o", "json"]) == EXIT_OK
    hmac_dep = json.loads(capsys.readouterr().out)
    payload_file = tmp_path / "event.json"
    payload_file.write_text('{"event":"push"}', encoding="utf-8")
    assert main([
        "deployment", "fire-webhook", hmac_dep["deployment_id"],
        "--endpoint", "http://testserver",
        "--payload-file", str(payload_file),
        "--secret-file", str(secret_file),
        "-o", "json",
    ]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["status"] == "accepted"

    # Destroy cleans up declared deployment
    assert main(["destroy", "-f", str(yaml_file), "--yes", "--endpoint", "http://testserver", "-o", "json"]) == EXIT_OK
    destroy_res = json.loads(capsys.readouterr().out)
    assert destroy_res["resources"][0]["action"] == "delete"


def test_schema_deployment_404_fallback_for_older_servers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    app = FastAPI()

    @app.get("/api/v1/channel-providers")
    async def providers():
        return {
            "code": "OK",
            "message": "ok",
            "data": [{"channel": "generic_json", "scene": "channel:generic_json", "uses_trigger_secret": True}],
        }

    _patch_client(monkeypatch, app)
    assert main(["schema", "deployment", "--endpoint", "http://testserver", "-o", "json"]) == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["version"] == 1
    assert any(s["scene"] == "channel:generic_json" for s in out["scenes"])
