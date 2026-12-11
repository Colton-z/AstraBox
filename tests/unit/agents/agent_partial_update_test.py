"""Partial Agent updates preserve omitted required fields on both server and CLI."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from astrabox.api.routes import agents as agent_routes
from astrabox.api.routes._shared import handle_api_error, handle_request_validation_error
from astrabox.cli import main, resources
from astrabox.cli.client import ApiClient
from astrabox.cli.output import EXIT_FAILED, EXIT_OK
from astrabox.common.utils.api_response import success_response
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext
from astrabox.core.service.orchestrator.agent import agent_catalog
from astrabox.core.service.orchestrator.agent_config_service import AgentConfigService
from astrabox.core.service.orchestrator.agent_schema import (
    AGENT_PRIVATE_STORED_FIELDS,
    get_agent_schema,
)
from astrabox.providers import register_builtin_providers

_OWNER = UserContext(user_id="owner-1", org_id="default", roles=[])


class _InMemoryAgentRepo:
    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self.agents: dict[str, dict[str, Any]] = {}
        if initial is not None:
            self.agents[str(initial["agent_id"])] = dict(initial)

    async def create_agent(self, doc: dict[str, Any]) -> dict[str, Any]:
        stored = {**doc, "agent_id": doc.get("agent_id") or "agent-1", "version": 1}
        self.agents[stored["agent_id"]] = dict(stored)
        return dict(stored)

    async def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        doc = self.agents.get(agent_id)
        return dict(doc) if doc is not None else None

    async def list_manageable_agents(
        self, user_id: str, roles: list[str]
    ) -> list[dict[str, Any]]:
        _ = (user_id, roles)
        return [dict(doc) for doc in self.agents.values()]

    async def update_definition(
        self,
        agent_id: str,
        *,
        expected_version: int,
        changes: dict[str, Any],
        updated_by: str,
        restored_from_version: int | None = None,
    ) -> dict[str, Any] | None:
        _ = (updated_by, restored_from_version)
        current = self.agents.get(agent_id)
        if current is None or int(current.get("version") or 1) != expected_version:
            return None
        updated = {**current, **changes, "version": expected_version + 1}
        self.agents[agent_id] = updated
        return dict(updated)


class _RuntimeProfileRepo:
    async def get_any_by_name(self, name: str) -> dict[str, Any] | None:
        if name != "claude-env":
            return None
        return {
            "name": "claude-env",
            "engine_kind": "claude_code",
            "networking": {"type": "unrestricted"},
        }

    get_with_secrets = get_any_by_name


class _CategoryRepo:
    def __init__(self, existing_ids: set[str]) -> None:
        self._existing_ids = set(existing_ids)

    async def list_all(self) -> list[dict[str, Any]]:
        return [{"category_id": cid} for cid in sorted(self._existing_ids)]


def _make_service(
    monkeypatch: pytest.MonkeyPatch,
    *,
    initial: dict[str, Any] | None = None,
) -> tuple[AgentConfigService, _InMemoryAgentRepo]:
    register_builtin_providers()
    monkeypatch.setattr(
        agent_catalog,
        "category_repository",
        lambda: _CategoryRepo({"cat_ops", "cat_docs"}),
    )
    repo = _InMemoryAgentRepo(initial)
    service = AgentConfigService(repo, runtime_profile_repo=_RuntimeProfileRepo())  # type: ignore[arg-type]
    return service, repo


def _stored_agent() -> dict[str, Any]:
    return {
        "agent_id": "agent-1",
        "name": "sample-agent",
        "model": "claude-sonnet-4",
        "runtime_profile_name": "claude-env",
        "description": "original description",
        "categories": ["cat_docs"],
        "mcp_servers": {"github": {"url": "https://mcp.example.com/github"}},
        "visibility": "private",
        "created_by": "owner-1",
        "version": 23,
    }


async def test_partial_update_omitting_model_and_runtime_profile_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, repo = _make_service(monkeypatch, initial=_stored_agent())

    saved = await service.upsert_agent_config(
        _OWNER,
        "agent-1",
        {"name": "sample-agent", "categories": ["cat_ops"]},
    )

    assert saved["version"] == 24
    assert saved["categories"] == ["cat_ops"]
    assert saved["model"] == "claude-sonnet-4"
    assert saved["runtime_profile_name"] == "claude-env"
    assert saved["mcp_servers"] == {"github": {"url": "https://mcp.example.com/github"}}
    assert repo.agents["agent-1"]["version"] == 24


async def test_partial_update_omitting_name_also_preserves_stored_required_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _ = _make_service(monkeypatch, initial=_stored_agent())

    saved = await service.upsert_agent_config(
        _OWNER,
        "agent-1",
        {"description": "updated description"},
    )

    assert saved["version"] == 24
    assert saved["name"] == "sample-agent"
    assert saved["model"] == "claude-sonnet-4"
    assert saved["runtime_profile_name"] == "claude-env"
    assert saved["description"] == "updated description"


@pytest.mark.parametrize(
    ("bad_payload", "expected_fragment"),
    [
        ({"model": ""}, "model is required"),
        ({"model": None}, "model is required"),
        ({"runtime_profile_name": "   "}, "runtime_profile_name is required"),
        ({"name": ""}, "name is required"),
    ],
)
async def test_partial_update_still_rejects_explicit_blank_required_fields(
    monkeypatch: pytest.MonkeyPatch,
    bad_payload: dict[str, Any],
    expected_fragment: str,
) -> None:
    service, repo = _make_service(monkeypatch, initial=_stored_agent())

    with pytest.raises(APIError) as exc:
        await service.upsert_agent_config(_OWNER, "agent-1", bad_payload)

    assert exc.value.status_code == 400
    assert exc.value.code == "INVALID_REQUEST"
    assert expected_fragment in exc.value.message
    assert repo.agents["agent-1"]["version"] == 23


async def test_create_still_requires_model_and_runtime_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _ = _make_service(monkeypatch)

    with pytest.raises(APIError) as missing_model:
        await service.create_agent_config(
            _OWNER,
            {"name": "new-agent", "runtime_profile_name": "claude-env"},
        )
    assert missing_model.value.status_code == 400
    assert "model is required" in missing_model.value.message

    with pytest.raises(APIError) as missing_profile:
        await service.create_agent_config(
            _OWNER,
            {"name": "new-agent", "model": "claude-sonnet-4"},
        )
    assert missing_profile.value.status_code == 400
    assert "runtime_profile_name is required" in missing_profile.value.message


def test_cli_diff_and_apply_partial_agent_against_server_routes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    service, repo = _make_service(monkeypatch, initial=_stored_agent())

    class _Facade:
        def __init__(self) -> None:
            self._agent_config = service

        async def list_agents(self, user: UserContext, **kwargs: Any) -> list[dict[str, Any]]:
            _ = (user, kwargs)
            return [
                {
                    key: value
                    for key, value in doc.items()
                    if key not in AGENT_PRIVATE_STORED_FIELDS
                }
                for doc in repo.agents.values()
            ]

        async def upsert_agent_config(
            self, user: UserContext, agent_id: str, payload: dict[str, Any]
        ) -> dict[str, Any]:
            return await service.upsert_agent_config(user, agent_id, payload)

        async def update_agent(
            self, user: UserContext, agent_id: str, payload: dict[str, Any]
        ) -> dict[str, Any]:
            return await service.upsert_agent_config(user, agent_id, payload)

        async def create_agent_config(
            self, user: UserContext, payload: dict[str, Any]
        ) -> dict[str, Any]:
            return await service.create_agent_config(user, payload)

    facade = _Facade()
    monkeypatch.setattr(agent_routes, "_registered_on", None)
    monkeypatch.setattr(agent_routes, "get_agent_service", lambda: facade)
    monkeypatch.setattr(agent_routes, "get_current_user_context", lambda _req: _async_user(_OWNER))

    app = FastAPI()
    app.add_exception_handler(APIError, handle_api_error)
    app.add_exception_handler(RequestValidationError, handle_request_validation_error)
    agent_routes.register_agent_routes(app)

    @app.get("/api/v1/admin/agent-schema")
    async def get_admin_agent_schema() -> Any:
        return success_response(get_agent_schema())

    test_client = TestClient(app)

    def dispatch(request: httpx.Request) -> httpx.Response:
        res = test_client.request(
            request.method,
            str(request.url),
            headers=dict(request.headers),
            content=request.content,
        )
        return httpx.Response(res.status_code, headers=res.headers, content=res.content)

    monkeypatch.setattr(
        resources,
        "ApiClient",
        partial(ApiClient, transport=httpx.MockTransport(dispatch)),
    )

    manifest = tmp_path / "astrabox.yaml"
    manifest.write_text(
        "version: 1\nagents:\n  - name: sample-agent\n    categories:\n      - cat_ops\n",
        encoding="utf-8",
    )

    assert main(["diff", "-f", str(manifest), "--endpoint", "https://deployment.example", "-o", "json"]) == EXIT_OK
    diff_out = json.loads(capsys.readouterr().out)
    assert diff_out["resources"] == [
        {"kind": "agent", "name": "sample-agent", "action": "update", "fields": ["categories"]}
    ]

    assert main(["apply", "-f", str(manifest), "--endpoint", "https://deployment.example", "-o", "json"]) == EXIT_OK
    apply_out = json.loads(capsys.readouterr().out)
    assert apply_out["dry_run"] is False
    assert apply_out["resources"][0]["action"] == "update"
    assert repo.agents["agent-1"]["categories"] == ["cat_ops"]
    assert repo.agents["agent-1"]["model"] == "claude-sonnet-4"
    assert repo.agents["agent-1"]["version"] == 24

    bad_manifest = tmp_path / "bad.yaml"
    bad_manifest.write_text(
        'version: 1\nagents:\n  - name: sample-agent\n    model: ""\n',
        encoding="utf-8",
    )
    assert main(["apply", "-f", str(bad_manifest), "--endpoint", "https://deployment.example", "-o", "json"]) == EXIT_FAILED
    bad_out = json.loads(capsys.readouterr().out)
    assert bad_out["ok"] is False
    assert "model" in bad_out["error"]


async def _async_user(user: UserContext) -> UserContext:
    return user
