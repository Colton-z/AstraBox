"""Prewarm webhook security boundaries and concurrent delivery on the real ledger."""

from __future__ import annotations

import asyncio
import base64
import hmac
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update

from astrabox.api.routes._shared import handle_api_error
from astrabox.api.routes.prewarm_webhooks import register_prewarm_webhook_routes
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext
from astrabox.common.utils.webhook_signature import webhook_signature
from astrabox.config.settings import get_settings
from astrabox.core.service.orchestrator.agent import prewarm_webhooks
from astrabox.core.service.orchestrator.agent.agent_service import AgentService
from astrabox.core.service.orchestrator.agent_config_service import AgentConfigService
from astrabox.persistence.repository.agent_repository import AgentRepository
from astrabox.persistence.repository.runtime_profile_repository import RuntimeProfileRepository
from astrabox.persistence.sql import execute, fetch_one
from astrabox.persistence.sql.models.agents import Agent, AgentPrewarmWebhook
from astrabox.persistence.sql.models.runtime_profiles import RuntimeProfile
from astrabox.web.identity_middleware import WebIdentityMiddleware
from tests.unit._agent_ledger import create_agent, runtime

_MANAGE = "/api/v1/agents/agent-1/prepared-runtime/webhooks"
_OWNER = {"x-test-user": "owner"}
_VIEWER = {"x-test-user": "viewer"}
_HOOKS = AgentPrewarmWebhook.__table__


class _Identity:
    async def resolve(self, headers: dict[str, str]) -> UserContext:
        if "x-test-user" not in headers:
            raise APIError(code="UNAUTHORIZED", status_code=401, message="login required")
        return UserContext(headers["x-test-user"])


def _app(repo: AgentRepository, scheduled: list[str]) -> FastAPI:
    class _Service(AgentService):
        def schedule_runtime_reconciliation(self, agent_id: str) -> bool:
            scheduled.append(agent_id)
            return True

    service = _Service(
        agent_repo=repo, platform_service=object(), sessions_repo=object(), runtime_manager=object(),
        agent_config=AgentConfigService(repo, RuntimeProfileRepository()),
    )
    app = FastAPI()
    app.add_middleware(WebIdentityMiddleware, resolver=_Identity())
    app.add_exception_handler(APIError, handle_api_error)
    register_prewarm_webhook_routes(app, service)
    return app


@pytest.fixture
async def receiver(
    database: str, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[httpx.AsyncClient, list[str]]]:
    monkeypatch.setenv("ASTRABOX_VAULT_MASTER_KEY", base64.urlsafe_b64encode(b"x" * 32).decode())
    monkeypatch.setenv("ASTRABOX_SECRET_STORE", "local")
    monkeypatch.setenv("ASTRABOX_AGENT_PREWARM_ENABLED", "true")
    monkeypatch.delenv("ASTRABOX_LOCAL_DEBUG_USER_ENABLED", raising=False)
    monkeypatch.delenv("ASTRABOX_AUTH_EXEMPT_PREFIXES", raising=False)
    get_settings.cache_clear()
    repo = await create_agent(prepared_capacity=1, visibility="public")
    scheduled: list[str] = []
    transport = httpx.ASGITransport(app=_app(repo, scheduled))
    async with httpx.AsyncClient(transport=transport, base_url="https://box.test") as client:
        yield client, scheduled


async def _create(client: httpx.AsyncClient, name: str = "Build") -> dict[str, Any]:
    result = await client.post(_MANAGE, headers=_OWNER, json={"name": name})
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()["data"]


async def test_only_managers_can_issue_or_inspect_and_credentials_never_read_back(receiver):
    client, scheduled = receiver
    assert (await client.get(_MANAGE)).status_code == 401
    assert (await client.post(_MANAGE, json={"name": "x"}, headers=_VIEWER)).status_code == 403
    hook = await _create(client)
    path = f"{_MANAGE}/{hook['webhook_id']}"
    for method, url in [("GET", _MANAGE), ("POST", path + "/rotate"), ("DELETE", path)]:
        assert (await client.request(method, url, headers=_VIEWER)).status_code == 403
    assert (await client.post(_MANAGE, headers=_OWNER, json={"name": " Build "})).status_code == 409
    assert (await client.get(_MANAGE, headers=_OWNER)).json()["data"] == [{
        "webhook_id": hook["webhook_id"], "url": hook["url"], "name": "Build",
        "last_triggered_at": None,
    }]
    stored = await fetch_one(select(_HOOKS))
    assert stored and hook["secret"] not in str(stored)
    assert not scheduled


async def test_credential_is_bound_to_the_agent_and_environment_even_after_revocation(receiver):
    client, scheduled = receiver
    hook = await _create(client)
    await create_agent("agent-2", prepared_capacity=1)
    path = f"{_MANAGE}/{hook['webhook_id']}"
    assert (await client.delete(path.replace("agent-1", "agent-2"), headers=_OWNER)).status_code == 404
    token = {"x-webhook-secret": hook["secret"]}
    transport = httpx.ASGITransport(app=_app(AgentRepository(environment_name="elsewhere"), scheduled))
    async with httpx.AsyncClient(transport=transport, base_url="https://box.test") as other:
        assert (await other.get(_MANAGE, headers=_OWNER)).json()["data"] == []
        assert (await other.post(hook["url"], headers=token)).status_code == 401
    second = await _create(client, "Independent")
    assert (await client.post(second["url"], headers=token)).status_code == 401
    rotated = await client.post(path + "/rotate", headers=_OWNER)
    assert rotated.headers["cache-control"] == "no-store"
    fresh = rotated.json()["data"]
    assert fresh["url"] == hook["url"] and fresh["secret"] != hook["secret"]
    assert (await client.post(hook["url"], headers=token)).status_code == 401
    assert (await client.delete(path, headers=_OWNER)).status_code == 200
    assert (await client.post(hook["url"], headers={"x-webhook-secret": fresh["secret"]})).status_code == 401
    assert not scheduled
    assert (await client.post(second["url"], headers={"x-webhook-secret": second["secret"]})).status_code == 202
    assert await AgentRepository().soft_delete("agent-1")
    assert await fetch_one(select(_HOOKS)) is None


async def test_strict_identity_accepts_only_authentic_deliveries_with_opaque_bodies(receiver):
    client, scheduled = receiver
    hook = await _create(client)
    url, secret = hook["url"], hook["secret"]
    body = b"\xff\x00opaque\n"
    digest = hmac.digest(secret.encode(), body, "sha256").hex()
    now = str(int(time.time()))

    def signed(timestamp: str) -> dict[str, str]:
        return {
            "x-webhook-timestamp": timestamp,
            "x-webhook-signature": webhook_signature(secret, timestamp, body),
        }

    for bad in [
        {}, _OWNER, {"x-webhook-secret": "invalid"}, {"x-gitlab-token": "invalid"},
        signed("1"), signed("nan"), {"x-hub-signature-256": digest},
        {"x-hub-signature-256": "sha256=bad", "x-webhook-secret": secret},
    ]:
        assert (await client.post(url, content=body, headers=bad)).status_code == 401
    native = {"x-hub-signature-256": "sha256=" + digest}
    assert (await client.post(url, content=body + b"!", headers=native)).status_code == 401
    assert (await client.post(url, content=body + b"!", headers=signed(now))).status_code == 401
    assert not scheduled
    for valid in [
        native, signed(now), {"x-gitea-signature": digest}, {"x-gitlab-token": secret},
        {"authorization": f"Bearer {secret}"}, {"x-webhook-secret": secret},
    ]:
        result = await client.post(url, content=body, headers=valid)
        assert result.status_code == 202 and result.json()["data"] == {"status": "accepted"}
    assert scheduled == ["agent-1"] * 6


async def test_concurrent_retry_commits_one_rebuild_without_touching_the_definition(receiver):
    client, scheduled = receiver
    hook = await _create(client)
    headers = {"x-webhook-secret": hook["secret"], "Idempotency-Key": "secret-delivery-id"}
    before = await AgentRepository().get_agent("agent-1")
    attempts = await asyncio.gather(*(client.post(hook["url"], headers=headers) for _ in range(12)))
    assert all(result.status_code == 202 for result in attempts)
    outcomes = [result.json()["data"]["status"] for result in attempts]
    assert outcomes.count("accepted") == 1 and outcomes.count("duplicate") == 11
    assert scheduled == ["agent-1"]
    revision = (await runtime("agent-1"))["prewarm_revision"]
    assert revision and before["version"] == (await AgentRepository().get_agent("agent-1"))["version"]
    assert "secret-delivery-id" not in str(await fetch_one(select(_HOOKS)))
    assert (await client.get(_MANAGE, headers=_OWNER)).json()["data"][0]["last_triggered_at"]
    assert (await client.post(hook["url"], headers=headers)).json()["data"]["status"] == "duplicate"
    assert (await runtime("agent-1"))["prewarm_revision"] == revision
    headers.pop("Idempotency-Key")
    for _ in range(2):
        assert (await client.post(hook["url"], headers=headers)).status_code == 202
    assert scheduled == ["agent-1"] * 3
    assert (await runtime("agent-1"))["prewarm_revision"] != revision


async def test_rotating_during_streaming_fences_the_inflight_request(receiver):
    client, scheduled = receiver
    hook = await _create(client)

    async def chunks():
        yield b"first"
        rotated = await client.post(f"{_MANAGE}/{hook['webhook_id']}/rotate", headers=_OWNER)
        assert rotated.status_code == 200
        yield b"last"

    response = await client.post(
        hook["url"], headers={"x-webhook-secret": hook["secret"]}, content=chunks(),
    )
    assert response.status_code == 401
    assert not scheduled and (await runtime("agent-1"))["prewarm_revision"] is None


async def test_no_delivery_accepted_while_disabled_or_over_the_streaming_limit(receiver, monkeypatch):
    client, scheduled = receiver
    hook = await _create(client)
    auth = {"x-webhook-secret": hook["secret"], "idempotency-key": "retry"}
    monkeypatch.setattr(prewarm_webhooks, "_MAX_BODY_BYTES", 3)
    assert (await client.post(hook["url"], headers=auth, content=b"1234")).status_code == 413
    for table, off, on in [
        (Agent.__table__, {"prepared_capacity": 0}, {"prepared_capacity": 1}),
        (Agent.__table__, {"enabled": False}, {"enabled": True}),
        (RuntimeProfile.__table__, {"enabled": False}, {"enabled": True}),
    ]:
        await execute(update(table).values(**off))
        assert (await client.post(hook["url"], headers=auth)).status_code == 409
        await execute(update(table).values(**on))
    monkeypatch.setenv("ASTRABOX_AGENT_PREWARM_ENABLED", "false")
    get_settings.cache_clear()
    assert (await client.post(hook["url"], headers=auth)).status_code == 409
    assert not scheduled
    monkeypatch.setenv("ASTRABOX_AGENT_PREWARM_ENABLED", "true")
    get_settings.cache_clear()
    assert (await client.post(hook["url"], headers=auth)).status_code == 202
    assert scheduled == ["agent-1"]
