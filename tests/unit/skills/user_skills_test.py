"""Unit tests for personal reusable Git Skills (/api/v1/me/skills) and migration 0043."""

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

from astrabox.api.routes.user_skills import register_user_skill_routes
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import (
    UserContext,
    reset_current_user_context,
    set_current_user_context,
)
from astrabox.core.service.orchestrator.user_skill_service import UserSkillService
from astrabox.persistence.repository.user_skill_repository import UserSkillNameTaken

_MIGRATION_0043_PATH = (
    Path(__file__).resolve().parents[3]
    / "astrabox"
    / "persistence"
    / "sql"
    / "alembic"
    / "versions"
    / "0043_user_skills.py"
)

_ALICE = UserContext(user_id="u-alice", org_id="org-1", roles=("user",))
_BOB = UserContext(user_id="u-bob", org_id="org-1", roles=("user",))


def _load_migration_0043() -> Any:
    spec = importlib.util.spec_from_file_location("migration_0043", _MIGRATION_0043_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _InMemoryUserSkillRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def create(self, doc: dict[str, Any]) -> dict[str, Any]:
        for row in self.rows.values():
            if row["owner_user_id"] == doc["owner_user_id"] and row["name"] == doc["name"]:
                raise UserSkillNameTaken(doc["name"])
        stored = {
            **doc,
            "created_at": "2026-12-30T00:00:00Z",
            "updated_at": "2026-12-30T00:00:00Z",
        }
        self.rows[stored["skill_id"]] = stored
        return dict(stored)

    async def get_owned(self, skill_id: str, owner_user_id: str) -> dict[str, Any] | None:
        row = self.rows.get(skill_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        return dict(row)

    async def list_for_user(
        self, owner_user_id: str, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        matches = [dict(r) for r in self.rows.values() if r["owner_user_id"] == owner_user_id]
        matches.sort(key=lambda r: (r["updated_at"], r["skill_id"]), reverse=True)
        return matches[:limit]

    async def update_owned(
        self, skill_id: str, owner_user_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        row = self.rows.get(skill_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        new_name = updates.get("name", row["name"])
        for other_id, other in self.rows.items():
            if (
                other_id != skill_id
                and other["owner_user_id"] == owner_user_id
                and other["name"] == new_name
            ):
                raise UserSkillNameTaken(new_name)
        row.update(updates)
        row["updated_at"] = "2026-12-30T01:00:00Z"
        return dict(row)

    async def delete_owned(self, skill_id: str, owner_user_id: str) -> dict[str, Any] | None:
        row = self.rows.get(skill_id)
        if row is None or row["owner_user_id"] != owner_user_id:
            return None
        del self.rows[skill_id]
        return dict(row)


def _make_client(
    repo: _InMemoryUserSkillRepo,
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

    register_user_skill_routes(app, service=UserSkillService(repo=repo))  # type: ignore[arg-type]
    return TestClient(app)


def test_migration_0043_sqlite_upgrade_and_downgrade() -> None:
    mod = _load_migration_0043()
    assert mod.revision == "0043"
    assert mod.down_revision == "0042"

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        inspector = sa.inspect(conn)
        assert "user_skills" in inspector.get_table_names()
        cols = {col["name"] for col in inspector.get_columns("user_skills")}
        assert cols == {
            "skill_id",
            "org_id",
            "owner_user_id",
            "name",
            "source",
            "description",
            "created_at",
            "updated_at",
        }
        indexes = {idx["name"] for idx in inspector.get_indexes("user_skills")}
        assert any("owner_user_id" in (name or "") for name in indexes)

        conn.execute(
            sa.text(
                "INSERT INTO user_skills (skill_id, org_id, owner_user_id, name, source) "
                "VALUES ('uskill_1', 'org-1', 'u-1', 'skill-creator', 'https://github.com/anthropics/skills.git@main#skills/skill-creator')"
            )
        )
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(
                sa.text(
                    "INSERT INTO user_skills (skill_id, org_id, owner_user_id, name, source) "
                    "VALUES ('uskill_2', 'org-1', 'u-1', 'skill-creator', 'https://github.com/example/other.git')"
                )
            )
        conn.execute(
            sa.text(
                "INSERT INTO user_skills (skill_id, org_id, owner_user_id, name, source) "
                "VALUES ('uskill_3', 'org-1', 'u-2', 'skill-creator', 'https://github.com/example/other.git')"
            )
        )

        with Operations.context(ctx):
            mod.downgrade()
        assert "user_skills" not in sa.inspect(conn).get_table_names()


def test_me_skills_crud_derivation_validation_and_isolation() -> None:
    repo = _InMemoryUserSkillRepo()
    active_user = {"user": _ALICE}
    client = _make_client(repo, active_user)

    # Create with path descriptor -> derives name from path basename
    resp = client.post(
        "/api/v1/me/skills",
        json={
            "source": "https://github.com/anthropics/skills.git@main#skills/skill-creator",
            "description": "Helps scaffold skills",
        },
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()["data"]
    assert created["name"] == "skill-creator"
    assert created["description"] == "Helps scaffold skills"
    sid = created["skill_id"]

    # Create with repo URL only -> derives name from repo
    resp2 = client.post(
        "/api/v1/me/skills",
        json={"source": "https://github.com/example/bio-tools.git"},
    )
    assert resp2.status_code == 201, resp2.text
    assert resp2.json()["data"]["name"] == "bio-tools"

    # Duplicate name for same user -> 409
    dup = client.post(
        "/api/v1/me/skills",
        json={"source": "https://github.com/example/bio-tools.git@v2"},
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "USER_SKILL_EXISTS"

    # Embedded HTTPS credentials rejected -> 400
    bad = client.post(
        "/api/v1/me/skills",
        json={"source": "https://user:secret@github.com/example/private.git"},
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "INVALID_SKILL_SOURCE"

    # Invalid explicit name rejected -> 400
    bad_name = client.post(
        "/api/v1/me/skills",
        json={"source": "https://github.com/example/valid.git", "name": "../bad"},
    )
    assert bad_name.status_code == 400
    assert bad_name.json()["error"]["code"] == "INVALID_SKILL_NAME"

    # Bob cannot see, modify, or delete Alice's skills, and can reuse the same name
    active_user["user"] = _BOB
    assert client.get("/api/v1/me/skills").json()["data"]["skills"] == []
    assert client.patch(f"/api/v1/me/skills/{sid}", json={"name": "hijack"}).status_code == 404
    assert client.delete(f"/api/v1/me/skills/{sid}").status_code == 404
    bob_create = client.post(
        "/api/v1/me/skills",
        json={"source": "https://github.com/anthropics/skills.git@main#skills/skill-creator"},
    )
    assert bob_create.status_code == 201

    # Alice updates and deletes her own skill
    active_user["user"] = _ALICE
    patched = client.patch(
        f"/api/v1/me/skills/{sid}",
        json={"name": "my-skill-creator", "description": "Updated"},
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["name"] == "my-skill-creator"
    assert patched.json()["data"]["description"] == "Updated"
    assert client.delete(f"/api/v1/me/skills/{sid}").status_code == 204
    assert len(client.get("/api/v1/me/skills").json()["data"]["skills"]) == 1
