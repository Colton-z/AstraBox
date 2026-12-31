"""Unit tests for personal reusable Git Plugins (/api/v1/me/plugins) and migration 0044."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient

from astrabox.api.routes.user_plugins import register_user_plugin_routes
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import (
    UserContext,
    reset_current_user_context,
    set_current_user_context,
)
from astrabox.core.service.orchestrator.user_plugin_service import UserPluginService
from astrabox.persistence.repository.user_plugin_repository import UserPluginNameTaken

_MIGRATION_0044_PATH = (
    Path(__file__).resolve().parents[3]
    / "astrabox"
    / "persistence"
    / "sql"
    / "alembic"
    / "versions"
    / "0044_user_plugins.py"
)

_ALICE = UserContext(user_id="u-alice", org_id="org-1", roles=("user",))
_BOB = UserContext(user_id="u-bob", org_id="org-1", roles=("user",))


def _load_migration_0044() -> Any:
    spec = importlib.util.spec_from_file_location("migration_0044", _MIGRATION_0044_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _InMemoryUserPluginRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def create(self, doc: dict[str, Any]) -> dict[str, Any]:
        for row in self.rows.values():
            if row["owner_user_id"] == doc["owner_user_id"] and row["name"] == doc["name"]:
                raise UserPluginNameTaken(doc["name"])
        stored = {
            **doc,
            "paths": list(doc.get("paths") or []),
            "created_at": "2026-12-30T00:00:00Z",
            "updated_at": "2026-12-30T00:00:00Z",
        }
        self.rows[stored["plugin_id"]] = stored
        return dict(stored)

    async def get_owned(self, plugin_id: str, owner_user_id: str) -> dict[str, Any] | None:
        row = self.rows.get(plugin_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        return dict(row)

    async def list_for_user(
        self, owner_user_id: str, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        matches = [dict(r) for r in self.rows.values() if r["owner_user_id"] == owner_user_id]
        matches.sort(key=lambda r: (r["updated_at"], r["plugin_id"]), reverse=True)
        return matches[:limit]

    async def update_owned(
        self, plugin_id: str, owner_user_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        row = self.rows.get(plugin_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        new_name = updates.get("name", row["name"])
        for other_id, other in self.rows.items():
            if (
                other_id != plugin_id
                and other["owner_user_id"] == owner_user_id
                and other["name"] == new_name
            ):
                raise UserPluginNameTaken(new_name)
        row.update(updates)
        row["updated_at"] = "2026-12-30T01:00:00Z"
        return dict(row)

    async def delete_owned(self, plugin_id: str, owner_user_id: str) -> dict[str, Any] | None:
        row = self.rows.get(plugin_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        del self.rows[plugin_id]
        return dict(row)


def _make_client(
    repo: _InMemoryUserPluginRepo,
    active_user: dict[str, UserContext],
) -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_user(request: Any, call_next: Any):
        token = set_current_user_context(active_user["user"])
        try:
            return await call_next(request)
        finally:
            reset_current_user_context(token)

    @app.exception_handler(APIError)
    async def _api_error_handler(_request: Any, exc: APIError):
        from fastapi.responses import JSONResponse

        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    register_user_plugin_routes(app, service=UserPluginService(repo=repo))  # type: ignore[arg-type]
    return TestClient(app)


def test_migration_0044_sqlite_upgrade_and_downgrade() -> None:
    mod = _load_migration_0044()
    assert mod.revision == "0044"
    assert mod.down_revision == "0043"

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        inspector = sa.inspect(conn)
        assert "user_plugins" in inspector.get_table_names()
        cols = {col["name"] for col in inspector.get_columns("user_plugins")}
        assert cols == {
            "plugin_id",
            "org_id",
            "owner_user_id",
            "name",
            "kind",
            "url",
            "protocol",
            "branch",
            "depth",
            "paths_json",
            "description",
            "created_at",
            "updated_at",
        }
        indexes = {idx["name"] for idx in inspector.get_indexes("user_plugins")}
        assert any("owner_user_id" in (name or "") for name in indexes)

        conn.execute(
            sa.text(
                "INSERT INTO user_plugins (plugin_id, org_id, owner_user_id, name, kind, url, protocol) "
                "VALUES ('uplug_1', 'org-1', 'u-1', 'frontend-design', 'claude-plugin', 'https://github.com/anthropics/claude-plugins-official.git', 'https')"
            )
        )
        # Duplicate (owner_user_id, name) must fail
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(
                sa.text(
                    "INSERT INTO user_plugins (plugin_id, org_id, owner_user_id, name, kind, url, protocol) "
                    "VALUES ('uplug_2', 'org-1', 'u-1', 'frontend-design', 'claude-plugin', 'https://github.com/example/other.git', 'https')"
                )
            )
        # Invalid protocol must fail CHECK
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(
                sa.text(
                    "INSERT INTO user_plugins (plugin_id, org_id, owner_user_id, name, kind, url, protocol) "
                    "VALUES ('uplug_bad', 'org-1', 'u-1', 'bad', 'claude-plugin', 'ftp://example.com/repo', 'ftp')"
                )
            )
        # Same name for a different owner is allowed
        conn.execute(
            sa.text(
                "INSERT INTO user_plugins (plugin_id, org_id, owner_user_id, name, kind, url, protocol) "
                "VALUES ('uplug_3', 'org-1', 'u-2', 'frontend-design', 'claude-plugin', 'https://github.com/anthropics/claude-plugins-official.git', 'https')"
            )
        )

        with Operations.context(ctx):
            mod.downgrade()
        assert "user_plugins" not in sa.inspect(conn).get_table_names()


def test_me_plugins_crud_derivation_validation_and_isolation() -> None:
    repo = _InMemoryUserPluginRepo()
    active_user = {"user": _ALICE}
    client = _make_client(repo, active_user)

    # Create with paths -> derives name from first path basename
    resp = client.post(
        "/api/v1/me/plugins",
        json={
            "kind": "claude-plugin",
            "url": "https://github.com/anthropics/claude-plugins-official.git",
            "branch": "main",
            "paths": ["plugins/frontend-design"],
            "description": "Frontend design plugin",
        },
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()["data"]
    assert created["name"] == "frontend-design"
    assert created["paths"] == ["plugins/frontend-design"]
    pid = created["plugin_id"]

    # Create without paths -> derives name from repo URL
    resp2 = client.post(
        "/api/v1/me/plugins",
        json={
            "kind": "agent-plugin",
            "url": "https://github.com/example/bio-plugin.git",
        },
    )
    assert resp2.status_code == 201, resp2.text
    assert resp2.json()["data"]["name"] == "bio-plugin"

    # Duplicate name -> 409
    dup = client.post(
        "/api/v1/me/plugins",
        json={
            "kind": "agent-plugin",
            "url": "https://github.com/example/bio-plugin.git",
        },
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "USER_PLUGIN_EXISTS"

    # Invalid kind -> 400
    bad_kind = client.post(
        "/api/v1/me/plugins",
        json={"kind": "Bad_Kind", "url": "https://github.com/example/x.git"},
    )
    assert bad_kind.status_code == 400
    assert bad_kind.json()["error"]["code"] == "INVALID_PLUGIN_KIND"

    # Embedded HTTPS credentials rejected -> 400
    bad_url = client.post(
        "/api/v1/me/plugins",
        json={"kind": "claude-plugin", "url": "https://user:secret@github.com/example/p.git"},
    )
    assert bad_url.status_code == 400
    assert bad_url.json()["error"]["code"] == "INVALID_PLUGIN_URL"

    # Bob isolation
    active_user["user"] = _BOB
    assert client.get("/api/v1/me/plugins").json()["data"]["plugins"] == []
    assert client.patch(f"/api/v1/me/plugins/{pid}", json={"name": "hijack"}).status_code == 404
    assert client.delete(f"/api/v1/me/plugins/{pid}").status_code == 404
    bob_create = client.post(
        "/api/v1/me/plugins",
        json={
            "kind": "claude-plugin",
            "url": "https://github.com/anthropics/claude-plugins-official.git",
            "paths": ["plugins/frontend-design"],
        },
    )
    assert bob_create.status_code == 201

    # Alice updates and deletes
    active_user["user"] = _ALICE
    patched = client.patch(
        f"/api/v1/me/plugins/{pid}",
        json={"name": "my-frontend-design", "description": "Updated"},
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["name"] == "my-frontend-design"
    assert patched.json()["data"]["description"] == "Updated"
    assert client.delete(f"/api/v1/me/plugins/{pid}").status_code == 204
    assert len(client.get("/api/v1/me/plugins").json()["data"]["plugins"]) == 1
