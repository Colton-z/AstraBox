"""Unit tests for universal BYOK model accounts, SSRF guards, LiteLLM routing, and migration 0041."""

from __future__ import annotations

import functools
import importlib.util
import json
import re
import socket
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI

from astrabox.api.routes.model_accounts import register_model_account_routes
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.time_utils import utcnow_iso
from astrabox.common.utils.user_context import UserContext
from astrabox.core.model import AgentView, SessionState
from astrabox.core.service.model_accounts import byok as byok_module
from astrabox.core.service.model_accounts import service as service_module
from astrabox.core.service.model_accounts.byok import (
    ALLOW_PRIVATE_URLS_ENV,
    BYOK_PROVIDER_PRESETS,
    GATEWAY_VIRTUAL_KEY_SECRET,
    VENDOR_BYOK_API_KEY,
    decode_gateway_meta,
    normalize_provider_type,
    parse_byok_model_ref,
    validate_byok_base_url,
)
from astrabox.core.service.model_accounts.service import ModelAccountService
from astrabox.core.service.orchestrator.engine import provisioning as provisioning_module
from astrabox.core.service.orchestrator.session_lifecycle.service import SessionLifecycleService
from astrabox.providers import register_builtin_providers
from astrabox.providers.model_byok import UserByokModelEndpointProvider
from astrabox.seams.model import (
    ModelRequestContext,
    ResolvedModelAccess,
    model_endpoint_for_name,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_MIGRATION_PATH = (
    _REPO_ROOT
    / "astrabox"
    / "persistence"
    / "sql"
    / "alembic"
    / "versions"
    / "0041_universal_byok_model_accounts.py"
)
_RealAsyncClient = httpx.AsyncClient
_USER = UserContext(user_id="byok-user-1", org_id="org-1")
_OTHER_USER = UserContext(user_id="byok-user-2", org_id="org-1")
_FAKE_KEY_1 = "sk-fake-deepseek-key-0001"
_FAKE_KEY_2 = "sk-fake-deepseek-key-0002"
_FAKE_OPENAI_KEY = "sk-fake-openai-key-0003"
_FAKE_GEMINI_KEY = "AIza-fake-gemini-key-0004"
_FAKE_CUSTOM_KEY = "sk-fake-custom-key-0005"


class _MemorySecretStore:
    name = "memory-test"

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    async def put(self, *, scope: str, key: str, value: str) -> None:
        self.data[(scope, key)] = value

    async def get(self, *, scope: str, key: str) -> str | None:
        return self.data.get((scope, key))

    async def delete(self, *, scope: str, key: str) -> None:
        self.data.pop((scope, key), None)

    async def purge(self, *, scope: str) -> None:
        for k in [item for item in self.data if item[0] == scope]:
            self.data.pop(k, None)

    async def list_keys(self, *, scope: str) -> list[str]:
        return sorted(k for s, k in self.data if s == scope)


class _MemoryModelAccountRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def get_account(self, account_id: str) -> dict[str, Any] | None:
        row = self.rows.get(account_id)
        return dict(row) if row is not None else None

    async def get_default_account(self, owner_user_id: str, *, vendor: str) -> dict[str, Any] | None:
        for row in self.rows.values():
            if row["owner_user_id"] == owner_user_id and row["vendor"] == vendor and row["is_default"]:
                return dict(row)
        return None

    async def list_accounts(self, owner_user_id: str) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.rows.values()
            if row["owner_user_id"] == owner_user_id
        ]

    async def create_account(self, values: dict[str, Any], *, access_expires_at: Any, secrets: Any) -> dict[str, Any]:
        owner = str(values["owner_user_id"])
        vendor = str(values["vendor"])
        has_default = any(
            r["owner_user_id"] == owner and r["vendor"] == vendor and r["is_default"]
            for r in self.rows.values()
        )
        now = utcnow_iso()
        row = {
            **values,
            "status": "active",
            "is_default": not has_default,
            "access_expires_at": access_expires_at,
            "refresh_claimed_until": None,
            "last_error_code": None,
            "last_error_at": None,
            "shared": False,
            "usage_limited_until": None,
            "pool_last_used_at": None,
            "created_at": now,
            "updated_at": now,
        }
        await secrets(None)
        self.rows[row["account_id"]] = row
        return dict(row)

    async def update_account(
        self,
        account_id: str,
        *,
        owner_user_id: str,
        label: str | None = None,
        is_default: bool | None = None,
        shared: bool | None = None,
    ) -> dict[str, Any] | None:
        row = self.rows.get(account_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        if label is not None:
            row["label"] = label
        if shared is not None:
            row["shared"] = shared
        if is_default is not None:
            if is_default:
                for other in self.rows.values():
                    if other["owner_user_id"] == owner_user_id and other["vendor"] == row["vendor"]:
                        other["is_default"] = False
            row["is_default"] = is_default
        row["updated_at"] = utcnow_iso()
        return dict(row)

    async def replace_secret(
        self,
        account_id: str,
        *,
        owner_user_id: str,
        secrets: Any,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        row = self.rows.get(account_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        if metadata:
            row.update(metadata)
        row["updated_at"] = utcnow_iso()
        await secrets(None)
        return dict(row)

    async def delete_account(self, account_id: str, *, owner_user_id: str, secrets: Any) -> bool:
        row = self.rows.get(account_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return False
        await secrets(None)
        del self.rows[account_id]
        return True


def _load_migration_0041() -> Any:
    spec = importlib.util.spec_from_file_location("migration_0041", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_memory_service(monkeypatch: pytest.MonkeyPatch) -> tuple[ModelAccountService, _MemoryModelAccountRepo, _MemorySecretStore]:
    repo = _MemoryModelAccountRepo()
    store = _MemorySecretStore()
    svc = ModelAccountService(repository=repo)  # type: ignore[arg-type]
    monkeypatch.setattr(svc, "_store", lambda: store)

    async def _fake_secret_change(
        account_id: str,
        *,
        put: dict[str, str] | None = None,
        remove: tuple[str, ...] = (),
        purge: bool = False,
    ) -> Any:
        scope = f"model-account/{account_id}"

        class _Change:
            async def apply(self, _conn: Any) -> None:
                if purge:
                    await store.purge(scope=scope)
                for key in remove:
                    await store.delete(scope=scope, key=key)
                if put:
                    for key, value in put.items():
                        await store.put(scope=scope, key=key, value=value)

            async def discard(self) -> None:
                return None

        return _Change()

    monkeypatch.setattr(svc, "_secret_change", _fake_secret_change)
    sessions_state: dict[str, dict[str, Any]] = {}

    class _MemorySessionRepo:
        async def get_session(self, session_id: str) -> dict[str, Any] | None:
            return sessions_state.get(session_id)

        async def update_session(self, session_id: str, values: dict[str, Any], **_kwargs: Any) -> None:
            sessions_state.setdefault(session_id, {"session_id": session_id, "org_id": "org-1"}).update(values)

        async def clear_model_account_if_set(self, session_id: str) -> None:
            if session_id in sessions_state:
                sessions_state[session_id].pop("model_account_id", None)

    monkeypatch.setattr(service_module, "SessionRepository", _MemorySessionRepo)
    return svc, repo, store


def _install_http_mock(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    monkeypatch.setattr(
        byok_module.httpx,
        "AsyncClient",
        functools.partial(_RealAsyncClient, transport=httpx.MockTransport(handler)),
    )


def _stub_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_getaddrinfo(host: str, port: int, *_args: Any, **_kwargs: Any) -> list[Any]:
        _ = (host, port)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(byok_module.socket, "getaddrinfo", _fake_getaddrinfo)


def test_migration_0041_sqlite_upgrade_and_downgrade_preserves_existing_rows() -> None:
    mod = _load_migration_0041()
    assert mod.revision == "0041"
    assert mod.down_revision == "0040"

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE model_accounts (
                    account_id TEXT NOT NULL PRIMARY KEY,
                    org_id TEXT NOT NULL,
                    owner_user_id TEXT NOT NULL,
                    vendor TEXT NOT NULL,
                    label TEXT NOT NULL,
                    email TEXT,
                    subject TEXT,
                    issued_client_id TEXT,
                    scopes TEXT NOT NULL,
                    status TEXT NOT NULL,
                    is_default BOOLEAN NOT NULL DEFAULT 0,
                    access_expires_at TEXT,
                    refresh_claimed_until TEXT,
                    last_error_code TEXT,
                    last_error_at TEXT,
                    shared BOOLEAN NOT NULL DEFAULT 0,
                    usage_limited_until TEXT,
                    pool_last_used_at TEXT,
                    created_at TEXT NOT NULL DEFAULT '2026-01-01T00:00:00Z',
                    updated_at TEXT NOT NULL DEFAULT '2026-01-01T00:00:00Z',
                    CONSTRAINT ck_model_accounts_known_vendor CHECK (vendor IN ('chatgpt_plan', 'anthropic_api_key'))
                )
                """
            )
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO model_accounts (account_id, org_id, owner_user_id, vendor, label, scopes, status)
                VALUES ('mact_existing', 'org-1', 'u-1', 'anthropic_api_key', 'Existing', '', 'active')
                """
            )
        )

        # Reject byok_api_key before migration.
        with pytest.raises(sa.exc.IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO model_accounts (account_id, org_id, owner_user_id, vendor, label, scopes, status)
                        VALUES ('mact_byok_fail', 'org-1', 'u-1', 'byok_api_key', 'Fail', '', 'active')
                        """
                    )
                )

        orig_ops = mod.op
        ctx = MigrationContext.configure(conn)
        mod.op = Operations(ctx)
        try:
            mod.upgrade()
            cols = {c["name"] for c in sa.inspect(conn).get_columns("model_accounts")}
            assert {"provider_type", "base_url", "model_ids_json", "gateway_meta_json"}.issubset(cols)
            # Existing row survives.
            existing = conn.execute(
                sa.text("SELECT account_id, vendor FROM model_accounts WHERE account_id = 'mact_existing'")
            ).mappings().one()
            assert existing["vendor"] == "anthropic_api_key"
            # byok_api_key now succeeds.
            conn.execute(
                sa.text(
                    """
                    INSERT INTO model_accounts
                      (account_id, org_id, owner_user_id, vendor, label, scopes, status, provider_type, base_url)
                    VALUES
                      ('mact_ds', 'org-1', 'u-1', 'byok_api_key', 'DeepSeek', '', 'active', 'deepseek', 'https://api.deepseek.com/v1')
                    """
                )
            )
            mod.downgrade()
            cols_after = {c["name"] for c in sa.inspect(conn).get_columns("model_accounts")}
            assert "provider_type" not in cols_after
            assert "gateway_meta_json" not in cols_after
            remaining = conn.execute(sa.text("SELECT account_id FROM model_accounts")).scalars().all()
            assert remaining == ["mact_existing"]
            with pytest.raises(sa.exc.IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        sa.text(
                            """
                            INSERT INTO model_accounts (account_id, org_id, owner_user_id, vendor, label, scopes, status)
                            VALUES ('mact_byok_after', 'org-1', 'u-1', 'byok_api_key', 'Fail', '', 'active')
                            """
                        )
                    )
        finally:
            mod.op = orig_ops


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8080/v1",
        "http://localhost:8000/v1",
        "http://sub.localhost/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.1/v1",
        "http://172.16.0.10/v1",
        "http://192.168.1.5/v1",
        "http://[::1]/v1",
        "http://metadata.google.internal/v1",
        "http://host.docker.internal:11434/v1",
        "https://user:pass@api.deepseek.com/v1",
        "ftp://api.deepseek.com/v1",
        "https://api.deepseek.com/v1?token=leak",
        "https://api.deepseek.com/v1#frag",
    ],
)
def test_ssrf_rejects_disallowed_urls(bad_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ALLOW_PRIVATE_URLS_ENV, raising=False)
    with pytest.raises(APIError) as exc:
        validate_byok_base_url(bad_url)
    assert exc.value.status_code == 400


def test_ssrf_rejects_dns_resolving_to_loopback_and_allows_dev_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ALLOW_PRIVATE_URLS_ENV, raising=False)

    def _rebind_dns(host: str, port: int, *_args: Any, **_kwargs: Any) -> list[Any]:
        _ = (host, port)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(byok_module.socket, "getaddrinfo", _rebind_dns)
    with pytest.raises(APIError) as exc:
        validate_byok_base_url("https://rebind.example.com/v1")
    assert exc.value.status_code == 400

    monkeypatch.setenv(ALLOW_PRIVATE_URLS_ENV, "true")
    assert validate_byok_base_url("http://127.0.0.1:11434/v1/") == "http://127.0.0.1:11434/v1"


def test_provider_slug_validation_and_presets() -> None:
    assert normalize_provider_type("DeepSeek") == "deepseek"
    assert normalize_provider_type("my_custom-gw2") == "my_custom-gw2"
    assert BYOK_PROVIDER_PRESETS["deepseek"].base_url == "https://api.deepseek.com/v1"
    assert BYOK_PROVIDER_PRESETS["deepseek"].default_models == ("deepseek-chat", "deepseek-reasoner")
    assert BYOK_PROVIDER_PRESETS["openai"].base_url == "https://api.openai.com/v1"
    assert BYOK_PROVIDER_PRESETS["gemini"].base_url == "https://generativelanguage.googleapis.com/v1beta/openai/"
    assert BYOK_PROVIDER_PRESETS["openrouter"].base_url == "https://openrouter.ai/api/v1"
    assert BYOK_PROVIDER_PRESETS["dashscope"].base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert BYOK_PROVIDER_PRESETS["zai"].base_url == "https://open.bigmodel.cn/api/paas/v4"
    assert BYOK_PROVIDER_PRESETS["moonshot"].base_url == "https://api.moonshot.cn/v1"
    assert BYOK_PROVIDER_PRESETS["xai"].base_url == "https://api.x.ai/v1"
    assert BYOK_PROVIDER_PRESETS["groq"].base_url == "https://api.groq.com/openai/v1"
    assert BYOK_PROVIDER_PRESETS["mistral"].base_url == "https://api.mistral.ai/v1"

    for invalid_slug in ("", "bad/slug", "-leading", "space here", "a" * 64):
        with pytest.raises(APIError) as exc:
            normalize_provider_type(invalid_slug)
        assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_byok_routes_direct_fallback_and_auth_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ASTRABOX_LITELLM_SERVER_BASE_URL", raising=False)
    monkeypatch.delenv("LITELLM_MASTER_KEY", raising=False)
    monkeypatch.delenv(ALLOW_PRIVATE_URLS_ENV, raising=False)
    _stub_public_dns(monkeypatch)

    svc, repo, store = _make_memory_service(monkeypatch)
    monkeypatch.setattr(service_module, "_service", svc)

    seen_requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        auth = request.headers.get("authorization", "")
        url = str(request.url)
        if url == "https://api.deepseek.com/v1/models":
            if auth != f"Bearer {_FAKE_KEY_1}":
                return httpx.Response(401, json={"error": {"message": "invalid api key"}})
            return httpx.Response(
                200,
                json={"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]},
            )
        if url == "https://api.openai.com/v1/models":
            if auth != f"Bearer {_FAKE_OPENAI_KEY}":
                return httpx.Response(403, json={"error": {"message": "forbidden"}})
            return httpx.Response(200, json={"data": [{"id": "gpt-5"}, {"id": "gpt-4.1"}]})
        if url == "https://generativelanguage.googleapis.com/v1beta/openai/models":
            return httpx.Response(200, json={"data": [{"id": "gemini-2.5-pro"}, {"id": "gemini-2.5-flash"}]})
        if url == "https://custom.example.com/v1/models":
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(500)

    _install_http_mock(monkeypatch, _handler)

    app = FastAPI()
    from fastapi.responses import JSONResponse

    @app.exception_handler(APIError)
    async def _api_error_handler(_request: Any, exc: APIError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": exc.message, "error": {"code": exc.code, "message": exc.message}},
        )

    register_model_account_routes(app)

    async def _fake_user(_request: Any) -> UserContext:
        return _USER

    monkeypatch.setattr("astrabox.api.routes.model_accounts.get_current_user_context", _fake_user)

    async with _RealAsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 401 rejected key returns clear 4xx
        bad = await client.post(
            "/api/v1/me/model-accounts/byok",
            json={"provider_type": "deepseek", "api_key": "sk-wrong-key"},
        )
        assert bad.status_code == 401
        assert bad.json()["error"]["code"] == "MODEL_ACCOUNT_API_KEY_REJECTED"

        # DeepSeek works & discovers models without leaking plaintext key
        ds_resp = await client.post(
            "/api/v1/me/model-accounts/byok",
            json={"provider_type": "deepseek", "api_key": _FAKE_KEY_1, "label": "My DeepSeek"},
        )
        assert ds_resp.status_code == 200
        ds = ds_resp.json()["data"]
        assert ds["vendor"] == VENDOR_BYOK_API_KEY
        assert ds["provider_type"] == "deepseek"
        assert ds["base_url"] == "https://api.deepseek.com/v1"
        assert ds["models"] == ["deepseek-chat", "deepseek-reasoner"]
        assert _FAKE_KEY_1 not in json.dumps(ds)
        assert repo.rows[ds["account_id"]]["gateway_meta_json"] is None
        assert await store.get(scope=f"model-account/{ds['account_id']}", key="api_key") == _FAKE_KEY_1

        # OpenAI works
        oai_resp = await client.post(
            "/api/v1/me/model-accounts/byok",
            json={"provider_type": "openai", "api_key": _FAKE_OPENAI_KEY},
        )
        assert oai_resp.status_code == 200
        assert oai_resp.json()["data"]["models"] == ["gpt-5", "gpt-4.1"]

        # Gemini works
        gem_resp = await client.post(
            "/api/v1/me/model-accounts/byok",
            json={"provider_type": "gemini", "api_key": _FAKE_GEMINI_KEY},
        )
        assert gem_resp.status_code == 200
        assert gem_resp.json()["data"]["models"] == ["gemini-2.5-pro", "gemini-2.5-flash"]

        # Arbitrary slug lacking /models succeeds when explicit models provided
        custom_resp = await client.post(
            "/api/v1/me/model-accounts/byok",
            json={
                "provider_type": "my_custom-gw2",
                "api_key": _FAKE_CUSTOM_KEY,
                "base_url": "https://custom.example.com/v1",
                "models": ["custom-model-a"],
            },
        )
        assert custom_resp.status_code == 200
        assert custom_resp.json()["data"]["models"] == ["custom-model-a"]

        # GET models endpoint
        models_resp = await client.get(
            f"/api/v1/me/model-accounts/{ds['account_id']}/models",
            params={"vendor": VENDOR_BYOK_API_KEY},
        )
        assert models_resp.status_code == 200
        assert models_resp.json()["data"] == [
            {"id": "deepseek-chat", "display_name": "deepseek-chat"},
            {"id": "deepseek-reasoner", "display_name": "deepseek-reasoner"},
        ]

        # Direct fallback resolves account base_url + encrypted key via UserByokModelEndpointProvider
        register_builtin_providers()
        provider = model_endpoint_for_name("user_byok")
        assert isinstance(provider, UserByokModelEndpointProvider)
        assert provider.credential_owner == "session_owner"
        assert provider.engine_kinds == frozenset()

        resolved = await provider.resolve_session_access(
            ResolvedModelAccess(
                configuration={},
                base_url=None,
                model_name="deepseek-chat",
                credential=None,
                credential_kind="bearer",
                endpoint_provider="user_byok",
            ),
            context=ModelRequestContext(
                conversation_id="sess-direct",
                user_id=_USER.user_id,
                account_id=ds["account_id"],
            ),
        )
        assert resolved.base_url == "https://api.deepseek.com/v1"
        assert resolved.credential == _FAKE_KEY_1
        assert resolved.model_name == "deepseek-chat"

        # Cross-user access to another user's BYOK model ref is rejected
        with pytest.raises(APIError) as cross_err:
            await provider.resolve_session_access(
                ResolvedModelAccess(
                    configuration={},
                    base_url=None,
                    model_name=f"byok/{ds['account_id']}/deepseek-chat",
                    credential=None,
                    credential_kind="bearer",
                    endpoint_provider="user_byok",
                ),
                context=ModelRequestContext(
                    conversation_id="sess-hijack",
                    user_id=_OTHER_USER.user_id,
                ),
            )
        assert cross_err.value.code == "MODEL_ACCOUNT_NOT_FOUND"

        # Delete cleans up secret
        del_resp = await client.delete(f"/api/v1/me/model-accounts/{ds['account_id']}")
        assert del_resp.status_code == 200
        assert await store.get(scope=f"model-account/{ds['account_id']}", key="api_key") is None


@pytest.mark.asyncio
async def test_litellm_gateway_registration_update_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRABOX_LITELLM_SERVER_BASE_URL", "http://litellm.internal:4000")
    monkeypatch.setenv("ASTRABOX_LITELLM_BASE_URL", "http://gateway.astrabox.test")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-master-test-only")
    monkeypatch.delenv(ALLOW_PRIVATE_URLS_ENV, raising=False)
    _stub_public_dns(monkeypatch)

    svc, repo, store = _make_memory_service(monkeypatch)
    monkeypatch.setattr(service_module, "_service", svc)

    gateway_calls: list[tuple[str, str, dict[str, Any]]] = []
    model_seq = {"n": 0}
    key_seq = {"n": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://api.deepseek.com/v1/models":
            return httpx.Response(200, json={"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]})
        if url.startswith("http://litellm.internal:4000/"):
            assert request.headers.get("authorization") == "Bearer sk-master-test-only"
            path = url.removeprefix("http://litellm.internal:4000")
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            gateway_calls.append((request.method, path, body))
            if path.startswith("/model_group/info"):
                return httpx.Response(200, json={"data": []})
            if path == "/model/new":
                model_seq["n"] += 1
                return httpx.Response(200, json={"model_id": f"mdl_{model_seq['n']}"})
            if path == "/key/generate":
                key_seq["n"] += 1
                return httpx.Response(
                    200,
                    json={"key": f"sk-vkey-{key_seq['n']}", "token": f"tok_{key_seq['n']}"},
                )
            if path in ("/model/delete", "/key/delete"):
                return httpx.Response(200, json={"deleted": True})
        return httpx.Response(404)

    _install_http_mock(monkeypatch, _handler)

    created = await svc.add_byok_account(
        _USER,
        provider_type="deepseek",
        api_key=_FAKE_KEY_1,
        label="Gateway DeepSeek",
    )
    acc_id = created["account_id"]

    # Verify /model/new and /key/generate payloads
    new_models = [call for call in gateway_calls if call[1] == "/model/new"]
    assert len(new_models) == 2
    assert new_models[0][2]["model_name"] == f"byok/{acc_id}/deepseek-chat"
    assert new_models[0][2]["litellm_params"] == {
        "model": "deepseek/deepseek-chat",
        "api_key": _FAKE_KEY_1,
        "api_base": "https://api.deepseek.com/v1",
    }
    gen_keys = [call for call in gateway_calls if call[1] == "/key/generate"]
    assert len(gen_keys) == 1
    assert gen_keys[0][2]["models"] == [
        f"byok/{acc_id}/deepseek-chat",
        f"byok/{acc_id}/deepseek-reasoner",
    ]

    # Virtual key is in secret store, NOT in gateway_meta_json or API response
    raw_meta = repo.rows[acc_id]["gateway_meta_json"]
    assert "sk-vkey-1" not in (raw_meta or "")
    assert _FAKE_KEY_1 not in (raw_meta or "")
    assert await store.get(scope=f"model-account/{acc_id}", key=GATEWAY_VIRTUAL_KEY_SECRET) == "sk-vkey-1"
    meta = decode_gateway_meta(raw_meta)
    assert meta is not None and meta["virtual_key_id"] == "tok_1"

    # Session access on default litellm profile delegates byok/<account_id>/<model> to scoped virtual key
    register_builtin_providers()
    template = AgentView(
        agent_id="a-1",
        name="demo",
        model=f"byok/{acc_id}/deepseek-chat",
        model_config={"endpoint_provider": "litellm", "model_name": f"byok/{acc_id}/deepseek-chat"},
    )
    platform = MagicMock()
    platform.resolve_model_access.return_value = ResolvedModelAccess(
        configuration={},
        base_url="http://gateway.astrabox.test",
        model_name=f"byok/{acc_id}/deepseek-chat",
        credential=None,
        credential_kind="bearer",
        endpoint_provider="litellm",
    )
    resolved = await provisioning_module.session_model_access(
        platform, template, session_id="s-gw-1", user_id=_USER.user_id
    )
    assert resolved.credential == "sk-vkey-1"
    assert resolved.base_url == "http://gateway.astrabox.test"
    assert resolved.model_name == f"byok/{acc_id}/deepseek-chat"

    # Session model switcher lists BYOK models
    sessions_repo = MagicMock()
    session_service = MagicMock()
    session_service.must_get_owned_session = AsyncMock(
        return_value={
            "session_id": "s-gw-1",
            "user_id": _USER.user_id,
            "session_kind": "agent_chat",
            "state": SessionState.READY.value,
            "agent_id": "a-1",
            "agent_state": "ACTIVE",
            "model_name": "claude-sonnet-5-6",
        }
    )
    agent_repo = MagicMock()
    agent_repo.get_agent = AsyncMock(return_value={"agent_id": "a-1", "model": "claude-sonnet-5-6"})
    agent_config = MagicMock()
    agent_config._agent_repo = agent_repo
    agent_config.resolve_session_harness = AsyncMock(return_value=template)
    agent_config.get_runtime_profile = AsyncMock(return_value={"endpoint_provider": "litellm"})
    agent_config.list_runtime_profile_models = AsyncMock(return_value=["claude-sonnet-5-6"])
    lifecycle = SessionLifecycleService(
        sessions_repo=sessions_repo,
        session_service=session_service,
        agent_config=agent_config,
        runtime_manager=MagicMock(),
        runtime_subjects=MagicMock(),
        assistant_workspace_service=MagicMock(),
        spawn_background_task=MagicMock(),
        on_session_changed=MagicMock(),
    )
    listed = await lifecycle.list_session_models(_USER, "s-gw-1")
    ids = [m["id"] for m in listed["models"]]
    assert f"byok/{acc_id}/deepseek-chat" in ids
    assert f"byok/{acc_id}/deepseek-reasoner" in ids

    # PATCH rotates key & models, registers new routes, and cleans up old ones
    gateway_calls.clear()
    updated = await svc.update_account(
        _USER,
        acc_id,
        api_key=_FAKE_KEY_2,
        models=["deepseek-reasoner"],
    )
    assert updated["models"] == ["deepseek-reasoner"]
    assert any(c[1] == "/model/new" and c[2]["litellm_params"]["api_key"] == _FAKE_KEY_2 for c in gateway_calls)
    assert any(c[1] == "/key/generate" for c in gateway_calls)
    assert any(c[1] == "/model/delete" and c[2] == {"id": "mdl_1"} for c in gateway_calls)
    assert any(c[1] == "/model/delete" and c[2] == {"id": "mdl_2"} for c in gateway_calls)
    assert any(c[1] == "/key/delete" and c[2] == {"keys": ["sk-vkey-1"]} for c in gateway_calls)
    assert await store.get(scope=f"model-account/{acc_id}", key=GATEWAY_VIRTUAL_KEY_SECRET) == "sk-vkey-2"

    # DELETE cleans up latest route and revokes virtual key
    gateway_calls.clear()
    await svc.delete_account(_USER, acc_id)
    assert any(c[1] == "/model/delete" and c[2] == {"id": "mdl_3"} for c in gateway_calls)
    assert any(c[1] == "/key/delete" and c[2] == {"keys": ["sk-vkey-2"]} for c in gateway_calls)
    assert await store.get(scope=f"model-account/{acc_id}", key=GATEWAY_VIRTUAL_KEY_SECRET) is None


def test_parse_byok_model_ref() -> None:
    assert parse_byok_model_ref("byok/mact_123/deepseek-chat") == ("mact_123", "deepseek-chat")
    assert parse_byok_model_ref("byok/mact_123/openai/gpt-4.1") == ("mact_123", "openai/gpt-4.1")
    assert parse_byok_model_ref("claude-sonnet-5-6") is None


def test_frontend_locales_have_no_internal_brand_strings() -> None:
    forbidden = re.compile(r"\b(?:litellm|casdoor|autumn)\b", re.IGNORECASE)
    locale_root = _REPO_ROOT / "frontend" / "src" / "i18n" / "locales"
    for path in sorted(locale_root.rglob("*.json")):
        content = path.read_text(encoding="utf-8")
        assert forbidden.search(content) is None, f"forbidden internal brand name in {path}"
