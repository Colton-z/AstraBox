"""Tests for per-session remote MCP credentials and dual data-plane delivery."""

from __future__ import annotations

import types
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from astrabox.api.routes.mcp_gateway import (
    ALLOWED_TARGETS_HEADER,
    ALLOWED_TOOLS_HEADER,
    GATEWAY_SECRET_HEADER,
    MCP_GATEWAY_AUTH_SECRET_ENV,
    register_mcp_gateway_routes,
)
from astrabox.api.routes.session_mcp_credentials import (
    register_session_mcp_credential_routes,
)
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import (
    API_READ_SCOPE,
    API_WRITE_SCOPE,
    UserContext,
    reset_current_user_context,
    set_current_user_context,
)
from astrabox.core.service.orchestrator.api_key_service import APIKeyService, SECRET_PREFIX
from astrabox.core.service.orchestrator.mcp_gateway_capability import (
    mint_mcp_gateway_capability,
    verify_mcp_gateway_capability,
)
from astrabox.core.service.orchestrator.runtime.mcp_credentials import (
    _resolve_mcp_credential_plan,
)
from astrabox.core.service.orchestrator.runtime.mcp_servers import (
    MCP_GATEWAY_CAPABILITY_HEADER,
    MCP_GATEWAY_URL_ENV,
    prepared_runtime_serves,
    runtime_mcp_servers_for_binding,
    sandbox_mcp_egress_hosts,
)
from astrabox.core.service.orchestrator.session_mcp_credential_service import (
    SessionMCPCredentialService,
)
from astrabox.persistence.repository.api_key_repository import APIKeyRepository
from astrabox.persistence.repository.session_mcp_credential_repository import (
    SessionMCPCredentialRepository,
)
from astrabox.persistence.sql.models.session_mcp_credentials import SessionMCPCredential
from astrabox.seams.egress_credentials import (
    MCPOutboundCredential,
    MCPOutboundCredentialResolution,
)
from astrabox.seams.secrets import SecretStore
from astrabox.persistence.sql import execute, fetch_one
from astrabox.web.identity_middleware import WebIdentityMiddleware
from sqlalchemy import select, update

pytestmark = pytest.mark.usefixtures("database")

_ALICE = UserContext(user_id="u-alice", org_id="org-1")
_BOB = UserContext(user_id="u-bob", org_id="org-1")


class _MemorySecretStore(SecretStore):
    name = "memory-test"

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    async def put(self, *, scope: str, key: str, value: str) -> None:
        self.data[(scope, key)] = value

    async def get(self, *, scope: str, key: str) -> str | None:
        return self.data.get((scope, key))

    async def delete(self, *, scope: str, key: str) -> None:
        self.data.pop((scope, key), None)

    async def purge_scope(self, *, scope: str) -> None:
        for k in [k for k in self.data if k[0] == scope]:
            del self.data[k]


class _FakeSessionsRepo:
    def __init__(self, sessions: dict[str, dict[str, Any]]) -> None:
        self.sessions = sessions

    async def get_owned_session(self, session_id: str, user_id: str) -> dict[str, Any] | None:
        row = self.sessions.get(session_id)
        if row is None or str(row.get("user_id") or "") != user_id:
            return None
        return dict(row)

    async def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.sessions.get(session_id)
        return dict(row) if row is not None else None


class _FakeAgentConfig:
    def __init__(self, template: Any) -> None:
        self.template = template

    async def resolve_session_harness(self, _session: dict[str, Any]) -> Any:
        return self.template


def _template(mcp_servers: dict[str, Any] | None = None) -> Any:
    return types.SimpleNamespace(
        agent_id="ag-1",
        assistant_id=None,
        artifacts_enabled=True,
        session_source_type=None,
        mcp_servers=mcp_servers
        if mcp_servers is not None
        else {
            "github": {"type": "http", "url": "https://api.githubcopilot.com/mcp/"},
            "custom": {
                "type": "http",
                "url": "https://mcp.example.com/mcp",
                "headers": {"X-Fixed": "static-val"},
            },
            "local_stdio": {"type": "stdio", "command": "npx", "args": ["srv"]},
            "loopback": {"type": "http", "url": "http://127.0.0.1:9000/mcp"},
            "disabled_srv": {"type": "http", "url": "https://off.example.com/mcp", "enabled": False},
        },
    )


def _setup(
    sessions: dict[str, dict[str, Any]] | None = None,
    template: Any | None = None,
) -> tuple[SessionMCPCredentialService, _MemorySecretStore, _FakeSessionsRepo]:
    store = _MemorySecretStore()
    repo = _FakeSessionsRepo(
        sessions
        if sessions is not None
        else {
            "s-1": {"session_id": "s-1", "user_id": "u-alice", "state": "READY", "vault_ids": ["v-1"]},
            "s-ended": {"session_id": "s-ended", "user_id": "u-alice", "state": "TERMINATED", "vault_ids": []},
        }
    )
    svc = SessionMCPCredentialService(
        repo=SessionMCPCredentialRepository(),
        sessions_repo=repo,  # type: ignore[arg-type]
        secret_store=store,
        agent_config=_FakeAgentConfig(template or _template()),
    )
    return svc, store, repo


async def test_bind_list_rotate_revoke_and_no_secret_leakage() -> None:
    svc, store, _ = _setup()
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

    saved = await svc.bind(
        _ALICE,
        "s-1",
        "github",
        auth={"type": "static_bearer", "token": "ghp_secret_v1"},
        allowed_tools=["list_issues", "get_pr"],
        expires_at=future,
    )
    assert saved["server_name"] == "github"
    assert saved["auth_type"] == "static_bearer"
    assert saved["header_names"] == ["Authorization"]
    assert saved["allowed_tools"] == ["list_issues", "get_pr"]
    assert "ghp_secret_v1" not in str(saved)
    assert len(store.data) == 1

    # DB row holds metadata only.
    row = await fetch_one(
        select(SessionMCPCredential.__table__).where(
            SessionMCPCredential.__table__.c.credential_id == saved["credential_id"]
        )
    )
    assert row is not None and "ghp_secret_v1" not in str(row)

    listed = await svc.list_for_session(_ALICE, "s-1")
    assert len(listed) == 1 and "ghp_secret_v1" not in str(listed)

    # Rotate in place replaces old SecretStore slot.
    rotated = await svc.bind(
        _ALICE,
        "s-1",
        "github",
        auth={"type": "static_bearer", "token": "ghp_secret_v2"},
    )
    assert rotated["credential_id"] != saved["credential_id"]
    assert len(store.data) == 1
    creds, fp2 = await svc.resolve_for_session("s-1")
    assert fp2 and len(creds) == 1
    assert creds[0].headers["Authorization"] == "Bearer ghp_secret_v2"

    # Non-owner gets 404.
    with pytest.raises(APIError) as exc:
        await svc.list_for_session(_BOB, "s-1")
    assert exc.value.code == "SESSION_NOT_FOUND"

    # Revoke deletes DB row and SecretStore slot.
    await svc.revoke(_ALICE, "s-1", "github")
    assert await svc.list_for_session(_ALICE, "s-1") == []
    assert store.data == {}
    with pytest.raises(APIError) as exc_missing:
        await svc.revoke(_ALICE, "s-1", "github")
    assert exc_missing.value.code == "SESSION_MCP_CREDENTIAL_NOT_FOUND"


async def test_validation_rejects_bad_servers_headers_conflicts_and_ended_sessions() -> None:
    svc, _, _ = _setup()

    with pytest.raises(APIError) as e1:
        await svc.bind(_ALICE, "s-1", "unknown", auth={"type": "static_bearer", "token": "x"})
    assert e1.value.code == "SESSION_MCP_SERVER_NOT_FOUND"

    with pytest.raises(APIError) as e2:
        await svc.bind(_ALICE, "s-1", "disabled_srv", auth={"type": "static_bearer", "token": "x"})
    assert e2.value.code == "SESSION_MCP_SERVER_NOT_FOUND"

    for bad_srv in ("local_stdio", "loopback"):
        with pytest.raises(APIError) as e3:
            await svc.bind(_ALICE, "s-1", bad_srv, auth={"type": "static_bearer", "token": "x"})
        assert e3.value.code == "SESSION_MCP_CREDENTIAL_INVALID"

    with pytest.raises(APIError) as e4:
        await svc.bind(
            _ALICE,
            "s-1",
            "github",
            auth={"type": "mcp_static_header", "header_name": "x-astrabox-capability", "value": "spoof"},
        )
    assert e4.value.code == "SESSION_MCP_CREDENTIAL_INVALID"

    with pytest.raises(APIError) as e5:
        await svc.bind(
            _ALICE,
            "s-1",
            "custom",
            auth={"type": "headers", "headers": {"x-fixed": "override"}},
        )
    assert e5.value.code == "VAULT_CREDENTIAL_CONFLICT"

    with pytest.raises(APIError) as e6:
        await svc.bind(_ALICE, "s-ended", "github", auth={"type": "static_bearer", "token": "x"})
    assert e6.value.code == "SESSION_READ_ONLY"


async def test_expiry_and_purge_and_gateway_precedence() -> None:
    svc, store, sessions = _setup()
    saved = await svc.bind(
        _ALICE,
        "s-1",
        "github",
        auth={"type": "headers", "headers": {"Authorization": "Bearer sess_tok", "X-Tenant": "acme"}},
        allowed_tools=["whoami"],
    )

    class _FakeVault:
        async def resolve_mcp_credentials(self, _vault_ids: list[str], targets: list[str]) -> list[MCPOutboundCredential]:
            return [
                MCPOutboundCredential(
                    credential_id="vault-cred",
                    target_url=targets[0],
                    headers={"Authorization": "Bearer vault_tok"},
                )
            ]

    resolved = await svc.resolve_for_gateway("s-1", "github", vault_service=_FakeVault())
    assert resolved is not None
    assert resolved.headers == {"Authorization": "Bearer sess_tok", "X-Tenant": "acme"}
    assert resolved.allowed_tools == ("whoami",)

    # Force expiry in DB -> falls back to Admin Vault and resolves empty for Egress Vault.
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    await execute(
        update(SessionMCPCredential.__table__)
        .where(SessionMCPCredential.__table__.c.credential_id == saved["credential_id"])
        .values(expires_at=past)
    )
    creds, fp = await svc.resolve_for_session("s-1")
    assert creds == [] and fp == ""
    fallback = await svc.resolve_for_gateway("s-1", "github", vault_service=_FakeVault())
    assert fallback is not None and fallback.headers == {"Authorization": "Bearer vault_tok"}
    assert fallback.allowed_tools is None

    # Purge clears both DB rows and SecretStore scope.
    await svc.purge_for_session("s-1")
    assert await svc.list_for_session(_ALICE, "s-1") == []
    assert store.data == {}

    # Deleted session returns None from resolve_for_gateway.
    sessions.sessions["s-1"]["state"] = "DELETED"
    assert await svc.resolve_for_gateway("s-1", "github", vault_service=_FakeVault()) is None


def test_capability_tokens_and_agentgateway_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRABOX_LOCAL_MODE", "1")
    monkeypatch.setenv(MCP_GATEWAY_URL_ENV, "http://agentgateway.internal:3000")

    tok = mint_mcp_gateway_capability("s-abc", "github")
    assert verify_mcp_gateway_capability(tok) == ("s-abc", "github")
    assert verify_mcp_gateway_capability(tok[:-1] + ("0" if tok[-1] != "0" else "1")) is None
    assert verify_mcp_gateway_capability("not-a-cap") is None

    tmpl = _template()
    assert sandbox_mcp_egress_hosts(tmpl.mcp_servers) == ["agentgateway.internal"]
    assert prepared_runtime_serves(tmpl) is False

    routed = runtime_mcp_servers_for_binding(
        tmpl.mcp_servers,
        proxy_base_url="http://server:8000",
        deployment_id="s-abc",
        agent_id="ag-1",
        artifacts_enabled=True,
        session_id="s-abc",
    )
    assert routed["github"]["url"] == "http://agentgateway.internal:3000/mcp"
    assert verify_mcp_gateway_capability(routed["github"]["headers"][MCP_GATEWAY_CAPABILITY_HEADER]) == (
        "s-abc",
        "github",
    )
    # Non-remote servers stay untouched.
    assert routed["local_stdio"]["type"] == "stdio"
    assert routed["loopback"]["url"] == "http://127.0.0.1:9000/mcp"


async def test_resolve_mcp_credential_plan_skips_direct_vault_when_gateway_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(MCP_GATEWAY_URL_ENV, "http://agentgateway.internal:3000")

    async def _never_called(_targets: list[str]) -> MCPOutboundCredentialResolution:
        raise AssertionError("direct vault resolver should be skipped in AgentGateway mode")

    plan = await _resolve_mcp_credential_plan(
        template=_template(),
        vault_enabled=False,
        credential_resolver=_never_called,
    )
    assert plan is None


async def test_http_routes_and_ext_authz(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRABOX_LOCAL_MODE", "1")
    svc, _, _ = _setup()

    app = FastAPI()
    register_session_mcp_credential_routes(app, service=svc)
    register_mcp_gateway_routes(app, service=svc)
    client = TestClient(app)

    token = set_current_user_context(_ALICE)
    try:
        r_put = client.put(
            "/api/v1/sessions/s-1/mcp-credentials/github",
            json={"auth": {"type": "static_bearer", "token": "ghp_live"}, "allowed_tools": ["whoami"]},
        )
        assert r_put.status_code == 200
        assert "ghp_live" not in r_put.text
        assert r_put.json()["data"]["header_names"] == ["Authorization"]

        r_get = client.get("/api/v1/sessions/s-1/mcp-credentials")
        assert r_get.status_code == 200
        assert len(r_get.json()["data"]["credentials"]) == 1
        assert "ghp_live" not in r_get.text

        # ext-authz returns 404 while gateway URL is unset (fail-closed).
        monkeypatch.delenv(MCP_GATEWAY_URL_ENV, raising=False)
        cap = mint_mcp_gateway_capability("s-1", "github")
        assert client.post("/api/v1/mcp-gateway/ext-authz", headers={MCP_GATEWAY_CAPABILITY_HEADER: cap}).status_code == 404

        # Enable gateway URL + shared secret.
        monkeypatch.setenv(MCP_GATEWAY_URL_ENV, "http://agentgateway:3000")
        monkeypatch.setenv(MCP_GATEWAY_AUTH_SECRET_ENV, "gw-shared-secret")

        # Missing/wrong shared secret -> 403.
        assert client.post("/api/v1/mcp-gateway/ext-authz", headers={MCP_GATEWAY_CAPABILITY_HEADER: cap}).status_code == 403
        assert (
            client.post(
                "/api/v1/mcp-gateway/ext-authz",
                headers={MCP_GATEWAY_CAPABILITY_HEADER: cap, GATEWAY_SECRET_HEADER: "wrong"},
            ).status_code
            == 403
        )

        # Bad capability -> 401.
        assert (
            client.post(
                "/api/v1/mcp-gateway/ext-authz",
                headers={MCP_GATEWAY_CAPABILITY_HEADER: "abx_mcpcap_bad", GATEWAY_SECRET_HEADER: "gw-shared-secret"},
            ).status_code
            == 401
        )

        # Valid call -> 200 with decrypted Authorization + target/tool allowlists.
        ok = client.post(
            "/api/v1/mcp-gateway/ext-authz",
            headers={MCP_GATEWAY_CAPABILITY_HEADER: cap, GATEWAY_SECRET_HEADER: "gw-shared-secret"},
        )
        assert ok.status_code == 200
        assert ok.headers["authorization"] == "Bearer ghp_live"
        assert ok.headers[ALLOWED_TARGETS_HEADER] == "github"
        assert ok.headers[ALLOWED_TOOLS_HEADER] == "whoami"

        # Revoke -> 204; ext-authz omits the revoked session token.
        assert client.delete("/api/v1/sessions/s-1/mcp-credentials/github").status_code == 204
        after = client.post(
            "/api/v1/mcp-gateway/ext-authz",
            headers={MCP_GATEWAY_CAPABILITY_HEADER: cap, GATEWAY_SECRET_HEADER: "gw-shared-secret"},
        )
        assert after.status_code == 200
        assert "authorization" not in after.headers
        assert after.headers[ALLOWED_TOOLS_HEADER] == "*"
    finally:
        reset_current_user_context(token)


async def test_scoped_api_key_middleware_enforces_read_and_write_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASTRABOX_WEB_IDENTITY", "oidc")
    svc, _, _ = _setup()
    key_service = APIKeyService(APIKeyRepository())
    rw = await key_service.issue(_ALICE, name="rw-bot", scopes=[API_READ_SCOPE, API_WRITE_SCOPE])
    ro = await key_service.issue(_ALICE, name="ro-bot", scopes=[API_READ_SCOPE])

    class _RejectingResolver:
        async def resolve(self, _headers: Any) -> UserContext | None:
            raise APIError(code="UNAUTHORIZED", message="nope", status_code=401)

        def login_url(self, next_url: str = "/") -> str | None:
            return None

    app = FastAPI()
    register_session_mcp_credential_routes(app, service=svc)
    app.add_middleware(
        WebIdentityMiddleware,
        resolver=_RejectingResolver(),
        api_key_service=key_service,
        api_key_prefix=SECRET_PREFIX,
    )
    client = TestClient(app)

    # Read-only API key can GET but is rejected with 403 on PUT and DELETE.
    ro_headers = {"Authorization": f"Bearer {ro['secret']}"}
    assert client.get("/api/v1/sessions/s-1/mcp-credentials", headers=ro_headers).status_code == 200
    r_ro_put = client.put(
        "/api/v1/sessions/s-1/mcp-credentials/github",
        headers=ro_headers,
        json={"auth": {"type": "static_bearer", "token": "ghp_ro_denied"}},
    )
    assert r_ro_put.status_code == 403
    assert r_ro_put.json()["code"] == "API_TOKEN_SCOPE_INSUFFICIENT"
    r_ro_del = client.delete("/api/v1/sessions/s-1/mcp-credentials/github", headers=ro_headers)
    assert r_ro_del.status_code == 403
    assert r_ro_del.json()["code"] == "API_TOKEN_SCOPE_INSUFFICIENT"

    # Ordinary non-admin read/write API key succeeds end-to-end.
    rw_headers = {"Authorization": f"Bearer {rw['secret']}"}
    assert (
        client.put(
            "/api/v1/sessions/s-1/mcp-credentials/github",
            headers=rw_headers,
            json={"auth": {"type": "static_bearer", "token": "ghp_rw_ok"}},
        ).status_code
        == 200
    )
    assert client.get("/api/v1/sessions/s-1/mcp-credentials", headers=rw_headers).status_code == 200
    assert (
        client.delete("/api/v1/sessions/s-1/mcp-credentials/github", headers=rw_headers).status_code
        == 204
    )


async def test_egress_vault_resolution_overrides_admin_vault_and_rotates_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator import runtime_manager as rm_mod
    from astrabox.core.service.orchestrator import session_mcp_credential_service as svc_mod
    from astrabox.core.service.orchestrator import vault_service as vs_mod

    svc, _, _ = _setup()
    target = "https://api.githubcopilot.com/mcp"

    class _FakeVaultService:
        async def resolve_mcp_credentials(
            self, _vault_ids: list[str], targets: list[str]
        ) -> list[MCPOutboundCredential]:
            return [
                MCPOutboundCredential(
                    credential_id="vlt-cred-1",
                    target_url=targets[0],
                    headers={"Authorization": "Bearer admin_vault_tok"},
                )
            ]

    monkeypatch.setattr(vs_mod, "VaultService", _FakeVaultService)
    monkeypatch.setattr(svc_mod, "SessionMCPCredentialService", lambda: svc)

    mgr = object.__new__(rm_mod.RemoteAgentRuntimeManager)
    session = {"session_id": "s-1", "user_id": "u-alice", "state": "READY", "vault_ids": ["v-1"]}

    base = await mgr.resolve_session_mcp_credentials("s-1", [target], session=session)
    assert base.credentials[0].headers["Authorization"] == "Bearer admin_vault_tok"

    await svc.bind(_ALICE, "s-1", "github", auth={"type": "static_bearer", "token": "sess_tok_v1"})
    bound1 = await mgr.resolve_session_mcp_credentials("s-1", [target], session=session)
    assert len(bound1.credentials) == 1
    assert bound1.credentials[0].headers["Authorization"] == "Bearer sess_tok_v1"
    assert bound1.scope_id != base.scope_id

    # Rotating keeps the Session's ownership scope_id stable (so a live sandbox
    # reconciles in place) while rotating credential_id (and binding source_hash).
    await svc.bind(_ALICE, "s-1", "github", auth={"type": "static_bearer", "token": "sess_tok_v2"})
    bound2 = await mgr.resolve_session_mcp_credentials("s-1", [target], session=session)
    assert bound2.credentials[0].headers["Authorization"] == "Bearer sess_tok_v2"
    assert bound2.scope_id == bound1.scope_id
    assert bound2.credentials[0].credential_id != bound1.credentials[0].credential_id

    await svc.revoke(_ALICE, "s-1", "github")
    reverted = await mgr.resolve_session_mcp_credentials("s-1", [target], session=session)
    assert reverted.credentials[0].headers["Authorization"] == "Bearer admin_vault_tok"
    assert reverted.scope_id == base.scope_id


def test_dynamic_target_headers_ssrf_and_tool_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    from astrabox.api.routes.mcp_gateway import (
        TARGET_ADDR_HEADER,
        TARGET_HOST_HEADER,
        TARGET_PATH_HEADER,
        TARGET_SCHEME_HEADER,
        UPSTREAM_HEADERS_HEADER,
        _resolve_dynamic_target,
    )

    monkeypatch.setenv("ASTRABOX_LOCAL_MODE", "1")
    monkeypatch.setenv(MCP_GATEWAY_URL_ENV, "http://agentgateway:3000")
    monkeypatch.setenv(MCP_GATEWAY_AUTH_SECRET_ENV, "gw-shared-secret")

    # Arbitrary public HTTPS & HTTP targets resolve cleanly.
    assert _resolve_dynamic_target("https://mcp.linear.app/mcp?foo=1") == (
        "mcp.linear.app:443",
        "mcp.linear.app",
        "/mcp?foo=1",
        "https",
    )
    assert _resolve_dynamic_target("http://mcp.example.org:8080/sse") == (
        "mcp.example.org:8080",
        "mcp.example.org:8080",
        "/sse",
        "http",
    )
    # SSRF guard blocks loopback, RFC1918, metadata, CGNAT, and cluster/single-label hosts.
    for blocked_url in (
        "http://127.0.0.1:8000/mcp",
        "http://10.0.0.5:8080/mcp",
        "http://169.254.169.254/latest/meta-data",
        "http://100.64.0.1/mcp",
        "http://postgres.astrabox-data.svc.cluster.local:5432/",
        "http://localhost:9000/mcp",
        "http://redis:6379/",
        "file:///etc/passwd",
    ):
        assert _resolve_dynamic_target(blocked_url) is None, f"expected blocked: {blocked_url}"

    # runtime_mcp_servers_for_binding routes https:// -> /mcp and http:// -> /mcp-http.
    tmpl_http = {
        "https_srv": {"url": "https://mcp.linear.app/mcp"},
        "http_srv": {"url": "http://mcp.example.org:8080/mcp"},
    }
    routed = runtime_mcp_servers_for_binding(
        tmpl_http,
        proxy_base_url="http://server:8000",
        deployment_id="s-1",
        agent_id="ag-1",
        artifacts_enabled=True,
        session_id="s-1",
    )
    assert routed["https_srv"]["url"] == "http://agentgateway:3000/mcp"
    assert routed["http_srv"]["url"] == "http://agentgateway:3000/mcp-http"

    # Full ext-authz check: dynamic headers + tools/call allowlist + SSRF denial.
    svc, _, _ = _setup()
    app = FastAPI()
    register_session_mcp_credential_routes(app, service=svc)
    register_mcp_gateway_routes(app, service=svc)
    client = TestClient(app)
    token = set_current_user_context(_ALICE)
    try:
        r_put = client.put(
            "/api/v1/sessions/s-1/mcp-credentials/github",
            json={"auth": {"type": "static_bearer", "token": "ghp_dyn"}, "allowed_tools": ["read_issue"]},
        )
        assert r_put.status_code == 200
        cap = mint_mcp_gateway_capability("s-1", "github")
        hdrs = {MCP_GATEWAY_CAPABILITY_HEADER: cap, GATEWAY_SECRET_HEADER: "gw-shared-secret"}

        ok_list = client.post(
            "/api/v1/mcp-gateway/ext-authz",
            headers=hdrs,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert ok_list.status_code == 200
        assert ok_list.headers[TARGET_ADDR_HEADER] == "api.githubcopilot.com:443"
        assert ok_list.headers[TARGET_HOST_HEADER] == "api.githubcopilot.com"
        assert ok_list.headers[TARGET_PATH_HEADER] == "/mcp"
        assert ok_list.headers[TARGET_SCHEME_HEADER] == "https"
        assert '"Authorization":"Bearer ghp_dyn"' in ok_list.headers[UPSTREAM_HEADERS_HEADER]

        ok_tool = client.post(
            "/api/v1/mcp-gateway/ext-authz",
            headers=hdrs,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "read_issue", "arguments": {}}},
        )
        assert ok_tool.status_code == 200

        bad_tool = client.post(
            "/api/v1/mcp-gateway/ext-authz",
            headers=hdrs,
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "delete_repo", "arguments": {}}},
        )
        assert bad_tool.status_code == 403
        assert bad_tool.json()["error"] == "MCP tool not allowed"

        bad_json = client.post(
            "/api/v1/mcp-gateway/ext-authz",
            headers={**hdrs, "Content-Type": "application/json"},
            content=b"{not-json",
        )
        assert bad_json.status_code == 403
    finally:
        reset_current_user_context(token)

    # SSRF target URL rejected at ext-authz with 403.
    class _PrivateSvc:
        async def resolve_for_gateway(self, session_id: str, server_name: str) -> Any:
            from astrabox.core.service.orchestrator.session_mcp_credential_service import (
                ResolvedGatewayMCPCredential,
            )
            return ResolvedGatewayMCPCredential(
                session_id=session_id,
                server_name=server_name,
                target_url="http://169.254.169.254/latest/meta-data",
                headers={"Authorization": "Bearer x"},
                allowed_tools=None,
            )

    app2 = FastAPI()
    register_mcp_gateway_routes(app2, service=_PrivateSvc())
    ssrf_resp = TestClient(app2).post("/api/v1/mcp-gateway/ext-authz", headers=hdrs)
    assert ssrf_resp.status_code == 403
    assert ssrf_resp.json()["error"] == "MCP target host is not allowed"
