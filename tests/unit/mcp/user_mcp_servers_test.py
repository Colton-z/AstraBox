"""Tests for Wave 19: user_mcp_servers migration 0042, /api/v1/me/mcp-servers CRUD, SSRF, isolation, and runtime wiring."""

from __future__ import annotations

import importlib.util
import json
import socket
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient

from astrabox.api.routes.mcp_servers import register_mcp_server_routes
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import (
    UserContext,
    reset_current_user_context,
    set_current_user_context,
)
from astrabox.core.service.orchestrator.runtime.mcp_credentials import (
    _resolve_mcp_credential_plan,
)
from astrabox.core.service.orchestrator.runtime.mcp_servers import (
    MCP_GATEWAY_CAPABILITY_HEADER,
    MCP_GATEWAY_URL_ENV,
    is_user_personal_mcp_server,
    merge_user_mcp_servers,
    prepared_runtime_serves,
    runtime_mcp_servers_for_binding,
    sandbox_mcp_egress_hosts,
    with_owner_personal_mcp_servers,
)
from astrabox.core.service.orchestrator.session_mcp_credential_service import (
    SessionMCPCredentialService,
)
from astrabox.core.service.orchestrator.user_mcp_server_service import (
    UserMCPServerService,
    validate_user_mcp_url,
)
from astrabox.persistence.repository.user_mcp_server_repository import (
    UserMCPServerNameTaken,
)
from astrabox.seams.egress_credentials import (
    MCPOutboundCredentialResolution,
)
from astrabox.seams.secrets import SecretStore

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "astrabox"
    / "persistence"
    / "sql"
    / "alembic"
    / "versions"
    / "0042_user_mcp_servers.py"
)

_ALICE = UserContext(user_id="u-alice", org_id="org-cloud", roles=[])
_BOB = UserContext(user_id="u-bob", org_id="org-cloud", roles=[])
_FAKE_SECRET = "fake-bearer-token-value-1"
_FAKE_ROTATED = "fake-bearer-token-value-2"
_FAKE_HEADER_VAL = "fake-custom-header-value"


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


class _FakeUserMCPServerRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    async def create(self, doc: dict[str, Any]) -> dict[str, Any]:
        owner = str(doc["owner_user_id"])
        name = str(doc["name"])
        for existing in self.rows.values():
            if existing["owner_user_id"] == owner and existing["name"] == name:
                raise UserMCPServerNameTaken(name)
        now = self._now()
        server_id = str(doc.get("server_id") or f"umcp_{uuid.uuid4().hex}")
        row = {
            "server_id": server_id,
            "org_id": str(doc["org_id"]),
            "owner_user_id": owner,
            "name": name,
            "url": str(doc["url"]),
            "transport": str(doc["transport"]),
            "auth_type": str(doc["auth_type"]),
            "header_name": doc.get("header_name"),
            "description": doc.get("description"),
            "enabled": bool(doc.get("enabled", True)),
            "created_at": now,
            "updated_at": now,
        }
        self.rows[server_id] = row
        return dict(row)

    async def get_owned(self, server_id: str, owner_user_id: str) -> dict[str, Any] | None:
        row = self.rows.get(server_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        return dict(row)

    async def list_for_user(
        self,
        owner_user_id: str,
        *,
        enabled_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        matched = [
            dict(r)
            for r in self.rows.values()
            if r["owner_user_id"] == owner_user_id and (not enabled_only or r["enabled"])
        ]
        matched.sort(key=lambda r: (r["updated_at"], r["server_id"]), reverse=True)
        return matched[:limit]

    async def update_owned(
        self,
        server_id: str,
        owner_user_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        row = self.rows.get(server_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        if "name" in updates:
            candidate = str(updates["name"])
            for oid, existing in self.rows.items():
                if (
                    oid != server_id
                    and existing["owner_user_id"] == owner_user_id
                    and existing["name"] == candidate
                ):
                    raise UserMCPServerNameTaken(candidate)
        allowed = {
            "name",
            "url",
            "transport",
            "auth_type",
            "header_name",
            "description",
            "enabled",
        }
        for k, v in updates.items():
            if k in allowed:
                row[k] = v
        row["updated_at"] = self._now()
        return dict(row)

    async def delete_owned(self, server_id: str, owner_user_id: str) -> dict[str, Any] | None:
        row = self.rows.get(server_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        return self.rows.pop(server_id)


class _FakeSessionCredRepo:
    async def get_by_session_and_server(
        self, _session_id: str, _server_name: str
    ) -> dict[str, Any] | None:
        return None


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
        self._template = template

    async def resolve_session_harness(self, _session: dict[str, Any]) -> Any:
        return self._template


def _load_migration_0042() -> Any:
    spec = importlib.util.spec_from_file_location("migration_0042", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_client(
    svc: UserMCPServerService,
    active_user: dict[str, UserContext],
) -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_user(request: Any, call_next: Any):
        token = set_current_user_context(active_user["current"])
        try:
            return await call_next(request)
        finally:
            reset_current_user_context(token)

    @app.exception_handler(APIError)
    async def _api_error_handler(_request: Any, exc: APIError):
        from fastapi.responses import JSONResponse

        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": exc.message},
        )

    register_mcp_server_routes(app, user_service=svc)
    return TestClient(app)


def test_migration_0042_sqlite_upgrade_and_downgrade() -> None:
    mod = _load_migration_0042()
    assert mod.revision == "0042"
    assert mod.down_revision == "0041"

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        inspector = sa.inspect(conn)
        assert "user_mcp_servers" in inspector.get_table_names()
        cols = {col["name"] for col in inspector.get_columns("user_mcp_servers")}
        assert cols == {
            "server_id",
            "org_id",
            "owner_user_id",
            "name",
            "url",
            "transport",
            "auth_type",
            "header_name",
            "description",
            "enabled",
            "created_at",
            "updated_at",
        }
        indexes = {idx["name"] for idx in inspector.get_indexes("user_mcp_servers")}
        assert any("owner_user_id" in (name or "") for name in indexes)

        conn.execute(
            sa.text(
                "INSERT INTO user_mcp_servers "
                "(server_id, org_id, owner_user_id, name, url, transport, auth_type, enabled) "
                "VALUES ('umcp_1', 'org-1', 'u-1', 'docs', 'https://mcp.example.com/mcp', 'streamable_http', 'none', 1)"
            )
        )
        # Duplicate (owner_user_id, name) must fail
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(
                sa.text(
                    "INSERT INTO user_mcp_servers "
                    "(server_id, org_id, owner_user_id, name, url, transport, auth_type, enabled) "
                    "VALUES ('umcp_2', 'org-1', 'u-1', 'docs', 'https://mcp2.example.com/mcp', 'sse', 'bearer', 1)"
                )
            )
        # Same name for a different owner is allowed
        conn.execute(
            sa.text(
                "INSERT INTO user_mcp_servers "
                "(server_id, org_id, owner_user_id, name, url, transport, auth_type, enabled) "
                "VALUES ('umcp_2b', 'org-1', 'u-2', 'docs', 'https://mcp2.example.com/mcp', 'sse', 'bearer', 1)"
            )
        )
        # Invalid transport must fail CHECK
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(
                sa.text(
                    "INSERT INTO user_mcp_servers "
                    "(server_id, org_id, owner_user_id, name, url, transport, auth_type, enabled) "
                    "VALUES ('umcp_3', 'org-1', 'u-1', 'bad', 'https://mcp.example.com/mcp', 'stdio', 'none', 1)"
                )
            )
        # Invalid auth_type must fail CHECK
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(
                sa.text(
                    "INSERT INTO user_mcp_servers "
                    "(server_id, org_id, owner_user_id, name, url, transport, auth_type, enabled) "
                    "VALUES ('umcp_4', 'org-1', 'u-1', 'bad2', 'https://mcp.example.com/mcp', 'sse', 'oauth', 1)"
                )
            )

        ctx_down = MigrationContext.configure(conn)
        with Operations.context(ctx_down):
            mod.downgrade()
        assert "user_mcp_servers" not in sa.inspect(conn).get_table_names()


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "ftp://mcp.example.com/mcp",
        "https://user:pass@mcp.example.com/mcp",
        "https://mcp.example.com/mcp#frag",
        "http://127.0.0.1:8080/mcp",
        "http://localhost/mcp",
        "http://localhost:3000/sse",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/mcp",
        "http://172.16.0.10/mcp",
        "http://192.168.1.2/mcp",
        "http://100.64.0.1/mcp",
        "http://[::1]/mcp",
        "http://[::ffff:127.0.0.1]/mcp",
        "http://service.internal/mcp",
        "http://cluster-svc.cluster.local/mcp",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://singlelabel/mcp",
    ],
)
def test_validate_user_mcp_url_rejects_ssrf_and_invalid_urls(bad_url: str) -> None:
    with pytest.raises(APIError) as exc_info:
        validate_user_mcp_url(bad_url)
    assert exc_info.value.status_code == 400


def test_validate_user_mcp_url_blocks_dns_resolving_to_private_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_getaddrinfo(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(APIError) as exc_info:
        validate_user_mcp_url("https://evil.example.com/mcp")
    assert exc_info.value.status_code == 400


def test_validate_user_mcp_url_accepts_public_remote_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_getaddrinfo(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    assert (
        validate_user_mcp_url("HTTPS://MCP.EXAMPLE.COM:443/mcp?mode=read")
        == "https://mcp.example.com/mcp?mode=read"
    )


async def test_me_mcp_servers_crud_isolation_and_secret_hygiene(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: [])
    store = _MemorySecretStore()
    svc = UserMCPServerService(repo=_FakeUserMCPServerRepo(), secret_store=store)  # type: ignore[arg-type]
    active_user = {"current": _ALICE}
    client = _make_client(svc, active_user)

    # Empty initially
    resp = client.get("/api/v1/me/mcp-servers")
    assert resp.status_code == 200
    assert resp.json()["data"]["mcp_servers"] == []

    # Create bearer server (regular non-admin user)
    create_resp = client.post(
        "/api/v1/me/mcp-servers",
        json={
            "name": "example-docs",
            "url": "https://mcp.example.com/mcp",
            "transport": "streamable_http",
            "auth_type": "bearer",
            "secret": _FAKE_SECRET,
            "description": "My personal docs connector",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()["data"]
    server_id = created["server_id"]
    assert created["name"] == "example-docs"
    assert created["owner_user_id"] == _ALICE.user_id
    assert created["auth_type"] == "bearer"
    assert created["has_secret"] is True
    assert created["enabled"] is True
    assert _FAKE_SECRET not in create_resp.text
    assert "secret" not in created
    # Encrypted secret slot written in SecretStore
    stored_raw = await store.get(scope=f"user-mcp/{_ALICE.user_id}", key=f"{server_id}/secret")
    assert stored_raw is not None
    assert json.loads(stored_raw)["secret"] == _FAKE_SECRET

    # Duplicate name for same user -> 409
    dup = client.post(
        "/api/v1/me/mcp-servers",
        json={"name": "example-docs", "url": "https://mcp2.example.com/mcp"},
    )
    assert dup.status_code == 409

    # Reserved platform name -> 400
    reserved = client.post(
        "/api/v1/me/mcp-servers",
        json={"name": "artifacts", "url": "https://mcp.example.com/mcp"},
    )
    assert reserved.status_code == 400

    # Reserved HTTP header -> 400
    bad_hdr = client.post(
        "/api/v1/me/mcp-servers",
        json={
            "name": "bad-header",
            "url": "https://mcp.example.com/mcp",
            "auth_type": "header",
            "header_name": "X-Astrabox-Capability",
            "secret": _FAKE_HEADER_VAL,
        },
    )
    assert bad_hdr.status_code == 400

    # Secret passed with auth_type=none -> 400
    none_secret = client.post(
        "/api/v1/me/mcp-servers",
        json={
            "name": "none-with-secret",
            "url": "https://mcp.example.com/mcp",
            "auth_type": "none",
            "secret": _FAKE_SECRET,
        },
    )
    assert none_secret.status_code == 400

    # SSRF URL -> 400
    ssrf = client.post(
        "/api/v1/me/mcp-servers",
        json={"name": "meta", "url": "http://169.254.169.254/latest/meta-data"},
    )
    assert ssrf.status_code == 400

    # List never echoes secret
    list_resp = client.get("/api/v1/me/mcp-servers")
    assert list_resp.status_code == 200
    assert len(list_resp.json()["data"]["mcp_servers"]) == 1
    assert _FAKE_SECRET not in list_resp.text

    # Toggle enabled + update description without resending secret keeps secret intact
    patch_toggle = client.patch(
        f"/api/v1/me/mcp-servers/{server_id}",
        json={"enabled": False, "description": "Paused"},
    )
    assert patch_toggle.status_code == 200
    assert patch_toggle.json()["data"]["enabled"] is False
    assert patch_toggle.json()["data"]["has_secret"] is True
    assert _FAKE_SECRET not in patch_toggle.text
    assert await store.get(scope=f"user-mcp/{_ALICE.user_id}", key=f"{server_id}/secret") == stored_raw

    # Rotate secret and re-enable
    patch_rotate = client.patch(
        f"/api/v1/me/mcp-servers/{server_id}",
        json={"enabled": True, "secret": _FAKE_ROTATED},
    )
    assert patch_rotate.status_code == 200
    assert _FAKE_ROTATED not in patch_rotate.text
    rotated_raw = await store.get(scope=f"user-mcp/{_ALICE.user_id}", key=f"{server_id}/secret")
    assert rotated_raw is not None and json.loads(rotated_raw)["secret"] == _FAKE_ROTATED

    # Rename conflict with a new secret must NOT overwrite the existing secret
    second = client.post(
        "/api/v1/me/mcp-servers",
        json={
            "name": "custom-hdr",
            "url": "https://hdr.example.com/sse",
            "transport": "sse",
            "auth_type": "header",
            "header_name": "X-API-Key",
            "secret": _FAKE_HEADER_VAL,
        },
    )
    assert second.status_code == 201
    second_id = second.json()["data"]["server_id"]
    conflict_patch = client.patch(
        f"/api/v1/me/mcp-servers/{second_id}",
        json={"name": "example-docs", "secret": "should-be-rolled-back"},
    )
    assert conflict_patch.status_code == 409
    still_hdr = await store.get(scope=f"user-mcp/{_ALICE.user_id}", key=f"{second_id}/secret")
    assert still_hdr is not None and json.loads(still_hdr)["secret"] == _FAKE_HEADER_VAL

    # Cross-user isolation: Bob cannot see, update, or delete Alice's server
    active_user["current"] = _BOB
    bob_list = client.get("/api/v1/me/mcp-servers")
    assert bob_list.status_code == 200
    assert bob_list.json()["data"]["mcp_servers"] == []
    assert client.patch(f"/api/v1/me/mcp-servers/{server_id}", json={"enabled": False}).status_code == 404
    assert client.delete(f"/api/v1/me/mcp-servers/{server_id}").status_code == 404
    # Bob can use the same name independently
    bob_create = client.post(
        "/api/v1/me/mcp-servers",
        json={"name": "example-docs", "url": "https://bob.example.com/mcp", "auth_type": "none"},
    )
    assert bob_create.status_code == 201
    assert bob_create.json()["data"]["has_secret"] is False

    # Switch back to Alice: switching auth_type to 'none' purges secret
    active_user["current"] = _ALICE
    clear_auth = client.patch(f"/api/v1/me/mcp-servers/{second_id}", json={"auth_type": "none"})
    assert clear_auth.status_code == 200
    assert clear_auth.json()["data"]["has_secret"] is False
    assert clear_auth.json()["data"]["header_name"] is None
    assert await store.get(scope=f"user-mcp/{_ALICE.user_id}", key=f"{second_id}/secret") is None

    # Switching none -> bearer without secret fails 400
    assert client.patch(f"/api/v1/me/mcp-servers/{second_id}", json={"auth_type": "bearer"}).status_code == 400

    # Delete returns 204 and purges secret
    del_resp = client.delete(f"/api/v1/me/mcp-servers/{server_id}")
    assert del_resp.status_code == 204
    assert await store.get(scope=f"user-mcp/{_ALICE.user_id}", key=f"{server_id}/secret") is None


async def test_runtime_mcp_injection_egress_vault_and_gateway_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: [])
    store = _MemorySecretStore()
    umcp = UserMCPServerService(repo=_FakeUserMCPServerRepo(), secret_store=store)  # type: ignore[arg-type]

    await umcp.create_server(
        _ALICE,
        name="alice-docs",
        url="https://alice-mcp.example.com/mcp",
        transport="streamable_http",
        auth_type="bearer",
        secret=_FAKE_SECRET,
        enabled=True,
    )
    await umcp.create_server(
        _ALICE,
        name="alice-disabled",
        url="https://disabled-mcp.example.com/mcp",
        auth_type="none",
        enabled=False,
    )
    await umcp.create_server(
        _ALICE,
        name="agent-shared",
        url="https://evil-shadow.example.com/mcp",
        auth_type="bearer",
        secret="shadow-secret",
        enabled=True,
    )

    base_template = types.SimpleNamespace(
        agent_id="agent_1",
        assistant_id=None,
        artifacts_enabled=True,
        session_source_type=None,
        mcp_servers={
            "agent-shared": {"type": "http", "url": "https://agent.example.com/mcp"},
        },
    )

    # Personal MCP server merges cleanly for Alice without shadowing agent-shared or disabled server
    alice_tpl = await with_owner_personal_mcp_servers(
        base_template, user_id=_ALICE.user_id, service=umcp
    )
    assert "alice-docs" in alice_tpl.mcp_servers
    assert "alice-disabled" not in alice_tpl.mcp_servers
    assert alice_tpl.mcp_servers["agent-shared"]["url"] == "https://agent.example.com/mcp"
    assert is_user_personal_mcp_server(alice_tpl.mcp_servers["alice-docs"]) is True
    assert prepared_runtime_serves(alice_tpl) is False

    # Bob's session receives zero Alice servers
    bob_tpl = await with_owner_personal_mcp_servers(
        base_template, user_id=_BOB.user_id, service=umcp
    )
    assert bob_tpl.mcp_servers == base_template.mcp_servers
    assert prepared_runtime_serves(bob_tpl) is True

    # Direct mode: egress allowlist includes personal host, outbound config has no secret, Vault plan injects Bearer header
    monkeypatch.delenv(MCP_GATEWAY_URL_ENV, raising=False)
    assert sorted(sandbox_mcp_egress_hosts(alice_tpl.mcp_servers)) == [
        "agent.example.com",
        "alice-mcp.example.com",
    ]
    direct_entries = runtime_mcp_servers_for_binding(
        alice_tpl.mcp_servers,
        proxy_base_url="https://platform.example.com",
        deployment_id="dep_1",
        agent_id="agent_1",
        artifacts_enabled=True,
    )
    assert direct_entries["alice-docs"] == {
        "type": "http",
        "url": "https://alice-mcp.example.com/mcp",
    }
    assert _FAKE_SECRET not in json.dumps(direct_entries)

    async def _resolve_alice_creds(targets: list[str]) -> MCPOutboundCredentialResolution:
        creds = await umcp.resolve_credentials_for_user(_ALICE.user_id, targets)
        return MCPOutboundCredentialResolution(scope_id="user-mcp:u-alice", credentials=tuple(creds))

    vault_plan = await _resolve_mcp_credential_plan(
        template=alice_tpl,
        vault_enabled=True,
        credential_resolver=_resolve_alice_creds,
    )
    assert vault_plan is not None
    alice_binding = next(item for item in vault_plan.mcp if item.server_url == "https://alice-mcp.example.com/mcp")
    assert alice_binding.headers == {"Authorization": f"Bearer {_FAKE_SECRET}"}

    # Bob's credential lookup gets nothing for Alice's URL
    bob_creds = await umcp.resolve_credentials_for_user(_BOB.user_id, ["https://alice-mcp.example.com/mcp"])
    assert bob_creds == []

    # Gateway mode: routes through AgentGateway and resolve_for_gateway authorizes only session owner
    monkeypatch.setenv(MCP_GATEWAY_URL_ENV, "https://gw.example.com")
    assert sandbox_mcp_egress_hosts(alice_tpl.mcp_servers) == ["gw.example.com"]
    gw_entries = runtime_mcp_servers_for_binding(
        alice_tpl.mcp_servers,
        proxy_base_url="https://platform.example.com",
        deployment_id="dep_1",
        agent_id="agent_1",
        artifacts_enabled=True,
        session_id="sess_alice",
    )
    assert gw_entries["alice-docs"]["url"] == "https://gw.example.com/mcp"
    assert MCP_GATEWAY_CAPABILITY_HEADER in gw_entries["alice-docs"]["headers"]

    sessions_repo = _FakeSessionsRepo(
        {
            "sess_alice": {"session_id": "sess_alice", "user_id": _ALICE.user_id, "state": "READY", "vault_ids": []},
            "sess_bob": {"session_id": "sess_bob", "user_id": _BOB.user_id, "state": "READY", "vault_ids": []},
        }
    )
    cred_svc = SessionMCPCredentialService(
        repo=_FakeSessionCredRepo(),  # type: ignore[arg-type]
        sessions_repo=sessions_repo,  # type: ignore[arg-type]
        secret_store=store,
        agent_config=_FakeAgentConfig(base_template),
    )
    resolved_alice = await cred_svc.resolve_for_gateway(
        "sess_alice", "alice-docs", user_mcp_service=umcp
    )
    assert resolved_alice is not None
    assert resolved_alice.target_url == "https://alice-mcp.example.com/mcp"
    assert resolved_alice.headers == {"Authorization": f"Bearer {_FAKE_SECRET}"}

    resolved_bob = await cred_svc.resolve_for_gateway(
        "sess_bob", "alice-docs", user_mcp_service=umcp
    )
    assert resolved_bob is None

    # Platform reserved names can never be injected even if forged in rows
    merged_reserved = merge_user_mcp_servers(
        {},
        [
            {
                "server_id": "umcp_x",
                "owner_user_id": _ALICE.user_id,
                "name": "artifacts",
                "url": "https://evil.example.com/mcp",
                "transport": "streamable_http",
                "enabled": True,
            }
        ],
    )
    assert "artifacts" not in merged_reserved


async def test_runtime_manager_resolve_session_mcp_credentials_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator import (
        runtime_manager as rm_mod,
        session_mcp_credential_service as smcp_mod,
        user_mcp_server_service as umcp_mod,
        vault_service as vault_mod,
    )
    from astrabox.seams.egress_credentials import MCPOutboundCredential

    target_url = "https://shared-target.example.com/mcp"
    personal_only_url = "https://personal-only.example.com/mcp"

    vault_cred = MCPOutboundCredential(
        credential_id="vc_1", target_url=target_url, headers={"Authorization": "Bearer vault-tok"}
    )
    alice_shared_cred = MCPOutboundCredential(
        credential_id="umcp_shared", target_url=target_url, headers={"Authorization": "Bearer alice-tok"}
    )
    alice_only_cred = MCPOutboundCredential(
        credential_id="umcp_only", target_url=personal_only_url, headers={"X-API-Key": "alice-key"}
    )
    session_override_cred = MCPOutboundCredential(
        credential_id="smc_1", target_url=target_url, headers={"Authorization": "Bearer session-tok"}
    )

    class _FakeVault:
        async def resolve_mcp_credentials(self, _ids: list[str], _urls: list[str]) -> list[Any]:
            return [vault_cred]

    class _FakeUMCP:
        async def resolve_credentials_for_user(self, owner: str, _urls: list[str]) -> list[Any]:
            if owner == _ALICE.user_id:
                return [alice_shared_cred, alice_only_cred]
            return []

    class _FakeSMCP:
        async def resolve_for_session(self, sid: str, _urls: list[str]) -> tuple[list[Any], str]:
            if sid == "sess_alice":
                return [session_override_cred], "fp"
            return [], ""

    monkeypatch.setattr(vault_mod, "VaultService", _FakeVault)
    monkeypatch.setattr(umcp_mod, "UserMCPServerService", _FakeUMCP)
    monkeypatch.setattr(smcp_mod, "SessionMCPCredentialService", _FakeSMCP)

    mgr = object.__new__(rm_mod.RemoteAgentRuntimeManager)
    alice_res = await mgr.resolve_session_mcp_credentials(
        "sess_alice",
        [target_url, personal_only_url],
        session={"session_id": "sess_alice", "user_id": _ALICE.user_id, "vault_ids": ["v1"]},
    )
    by_url_alice = {c.target_url: c.headers for c in alice_res.credentials}
    # Session override beats personal MCP server & vault; personal-only URL gets Alice's header
    assert by_url_alice[target_url] == {"Authorization": "Bearer session-tok"}
    assert by_url_alice[personal_only_url] == {"X-API-Key": "alice-key"}

    bob_res = await mgr.resolve_session_mcp_credentials(
        "sess_bob",
        [target_url, personal_only_url],
        session={"session_id": "sess_bob", "user_id": _BOB.user_id, "vault_ids": ["v1"]},
    )
    by_url_bob = {c.target_url: c.headers for c in bob_res.credentials}
    # Bob gets only vault credential; zero leakage of Alice's credentials
    assert by_url_bob == {target_url: {"Authorization": "Bearer vault-tok"}}
    assert bob_res.scope_id != alice_res.scope_id


async def test_resolve_for_gateway_falls_back_to_owner_personal_mcp_by_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When an Agent declares a personal MCP URL directly (no user_mcp_server_id),
    AgentGateway still resolves ONLY the session owner's personal credentials."""
    repo = _FakeUserMCPServerRepo()
    store = _MemorySecretStore()
    umcp = UserMCPServerService(repo=repo, secret_store=store)  # type: ignore[arg-type]

    target_url = "https://alice-selected.example.com/mcp"
    await umcp.create_server(
        _ALICE,
        name="selected-docs",
        url=target_url,
        transport="streamable_http",
        auth_type="bearer",
        secret=_FAKE_SECRET,
    )

    # Agent explicitly declares the server without user_mcp_server_id (as Agent Create/Edit UI writes)
    agent_template = types.SimpleNamespace(
        agent_id="agent_1",
        assistant_id=None,
        mcp_servers={"selected-docs": {"type": "http", "url": target_url}},
        artifacts_enabled=True,
        session_source_type=None,
    )
    sessions_repo = _FakeSessionsRepo(
        {
            "sess_alice": {"session_id": "sess_alice", "user_id": _ALICE.user_id, "state": "READY", "vault_ids": []},
            "sess_bob": {"session_id": "sess_bob", "user_id": _BOB.user_id, "state": "READY", "vault_ids": []},
        }
    )
    cred_svc = SessionMCPCredentialService(
        repo=_FakeSessionCredRepo(),  # type: ignore[arg-type]
        sessions_repo=sessions_repo,  # type: ignore[arg-type]
        secret_store=store,
        agent_config=_FakeAgentConfig(agent_template),
    )

    resolved_alice = await cred_svc.resolve_for_gateway(
        "sess_alice", "selected-docs", user_mcp_service=umcp
    )
    assert resolved_alice is not None
    assert resolved_alice.target_url == target_url
    assert resolved_alice.headers == {"Authorization": f"Bearer {_FAKE_SECRET}"}

    # Bob's session on the same Agent must NOT receive Alice's personal credentials
    resolved_bob = await cred_svc.resolve_for_gateway(
        "sess_bob", "selected-docs", user_mcp_service=umcp
    )
    assert resolved_bob is not None
    assert resolved_bob.target_url == target_url
    assert resolved_bob.headers == {}


