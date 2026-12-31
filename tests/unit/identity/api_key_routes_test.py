"""Route and WebIdentityMiddleware contracts for personal scoped API keys."""

from __future__ import annotations

import json
from typing import Any, Iterator

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from astrabox.api.routes import api_keys as api_key_routes
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import (
    API_READ_SCOPE,
    API_WRITE_SCOPE,
    UserContext,
    get_current_user_context,
    reset_current_user_context,
    set_current_user_context,
)
from astrabox.core.service.orchestrator.api_key_service import (
    SECRET_PREFIX,
    APIKeyService,
)
from astrabox.persistence.repository.api_key_repository import APIKeyRepository
from astrabox.providers.identity import LocalNoAuthWebIdentityResolver
from astrabox.web.identity_middleware import WebIdentityMiddleware

_KEY: dict[str, Any] = {
    "key_id": "apk_1",
    "name": "ci-runner",
    "key_prefix": f"{SECRET_PREFIX}abcdef",
    "scopes": [API_READ_SCOPE, API_WRITE_SCOPE],
    "expires_at": None,
    "created_at": "2026-12-27T00:00:00Z",
    "last_used_at": None,
}


class _StubKeyService:
    async def issue(self, user: Any, **kwargs: Any) -> dict[str, Any]:
        return {**_KEY, "secret": f"{SECRET_PREFIX}abcdef123456"}

    async def list(self, user: Any) -> list[dict[str, Any]]:
        return [_KEY]

    async def revoke(self, user: Any, key_id: str) -> None:
        return None


@pytest.fixture
def api_key_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(api_key_routes, "_registered_on", None)
    app = FastAPI()
    api_key_routes.register_api_key_routes(app, service=_StubKeyService())
    with TestClient(app) as client:
        yield client


def test_listing_api_keys_carries_no_secret_or_digest(api_key_client: TestClient) -> None:
    response = api_key_client.get("/api/v1/api-keys")
    assert response.status_code == 200
    body = response.json()
    assert body["data"] == {"keys": [_KEY]}
    assert "secret" not in body["data"]["keys"][0]
    assert "secret_digest" not in body["data"]["keys"][0]


def test_issuing_api_key_rejects_boolean_expiry(api_key_client: TestClient) -> None:
    with pytest.raises(APIError) as caught:
        api_key_client.post(
            "/api/v1/api-keys",
            json={"name": "bad", "expires_in_days": True},
        )
    assert caught.value.code == "INVALID_REQUEST"
    assert caught.value.status_code == 400


async def _drive(
    middleware: WebIdentityMiddleware,
    method: str,
    path: str,
    headers: list[tuple[bytes, bytes]],
) -> tuple[int, dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "headers": headers}
    await middleware(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return int(start["status"]), json.loads(body.decode("utf-8")) if body else {}


@pytest.mark.usefixtures("database")
async def test_middleware_enforces_api_key_scopes_and_blocks_management(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASTRABOX_ENVIRONMENT_NAME", "default")
    async def _allow_env(user: Any, *, operation: str) -> None:
        return None

    import astrabox.core.service.environment_access as env_access

    monkeypatch.setattr(env_access, "require_environment_access", _allow_env)

    service = APIKeyService(APIKeyRepository())
    read_key = await service.issue(
        UserContext(user_id="u-alice", org_id="default"),
        name="read-only",
        scopes=[API_READ_SCOPE],
    )
    rw_key = await service.issue(
        UserContext(user_id="u-alice", org_id="default"),
        name="rw",
        scopes=[API_READ_SCOPE, API_WRITE_SCOPE],
    )

    async def downstream(scope: dict[str, Any], receive: Any, send: Any) -> None:
        user = await get_current_user_context()
        if scope["path"] == "/api/v1/api-keys" and scope["method"] == "GET":
            try:
                await service.list(user)
            except APIError as exc:
                payload = json.dumps(exc.to_error_envelope()).encode("utf-8")
                await send(
                    {"type": "http.response.start", "status": exc.status_code, "headers": []}
                )
                await send({"type": "http.response.body", "body": payload})
                return
        payload = json.dumps({"user_id": user.user_id, "api_scopes": user.api_scopes}).encode("utf-8")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": payload})

    mw = WebIdentityMiddleware(
        downstream,
        LocalNoAuthWebIdentityResolver(),
        api_key_service=service,
        api_key_prefix=SECRET_PREFIX,
    )

    read_auth = [(b"authorization", f"Bearer {read_key['secret']}".encode("ascii"))]
    rw_auth = [(b"authorization", f"Bearer {rw_key['secret']}".encode("ascii"))]
    bad_auth = [(b"authorization", f"Bearer {SECRET_PREFIX}bogus".encode("ascii"))]

    status, body = await _drive(mw, "GET", "/api/v1/sessions", read_auth)
    assert status == 200
    assert body == {"user_id": "u-alice", "api_scopes": [API_READ_SCOPE]}

    status, body = await _drive(mw, "POST", "/api/v1/sessions", read_auth)
    assert status == 403
    assert body["code"] == "API_TOKEN_SCOPE_INSUFFICIENT"

    status, body = await _drive(mw, "POST", "/api/v1/sessions", rw_auth)
    assert status == 200
    assert body["user_id"] == "u-alice"

    status, body = await _drive(mw, "GET", "/api/v1/admin/runtime-profiles", rw_auth)
    assert status == 403
    assert body["code"] == "API_TOKEN_SCOPE_INSUFFICIENT"

    status, body = await _drive(mw, "GET", "/api/v1/api-keys", rw_auth)
    assert status == 403
    assert body["code"] == "API_KEY_MANAGEMENT_FORBIDDEN"

    # An invalid astrabox_ak_* key must fail closed with 401 even under local no-auth mode.
    status, body = await _drive(mw, "GET", "/api/v1/sessions", bad_auth)
    assert status == 401
    assert body["code"] == "UNAUTHORIZED"

    # Clean up any leftover context binding check
    tok = set_current_user_context(UserContext(user_id="reset-check"))
    reset_current_user_context(tok)
