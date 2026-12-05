"""Repo-wide architecture guards for pooled HTTP clients, seams stability, and dual-dialect SQL."""

from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.schema import CreateTable

import astrabox.persistence.sql.models  # noqa: F401 - register schema tables
import astrabox.persistence.sql.schema  # noqa: F401 - register dialect compilers
from astrabox.common.http_pool import managed_async_client, pooled_async_client
from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.runtime import preparation as runtime_preparation
from astrabox.persistence.repository import agent_repository
from astrabox.persistence.repository.agent_repository import (
    AgentRepository,
    _assembled_agent_row,
    _view,
)
from astrabox.persistence.sql.base import Base
from astrabox.persistence.sql.models.sessions import PlatformMCPBinding
from astrabox.persistence.sql.statements import TimestampAfter
from astrabox.seams import SEAMS_API_VERSION
from astrabox.seams import runtime_preparation as runtime_preparation_seam

_REPO_ROOT = Path(__file__).resolve().parent.parent
_ASTRA_PKG = _REPO_ROOT / "astrabox"

_ASYNC_WITH_ALLOWLIST = frozenset({
    "astrabox/common/http_pool.py",
    "astrabox/identity/oidc.py",
    "astrabox/cli/client.py",
})

_DIRECT_CALL_ALLOWLIST = frozenset({
    "astrabox/common/http_pool.py",
    "astrabox/identity/oidc.py",
    "astrabox/providers/open_sandbox/sandbox.py",
    "astrabox/core/service/model_accounts/service.py",
    "astrabox/core/service/connectors/oauth.py",
    "astrabox/core/service/connectors/contextforge.py",
    "astrabox/core/service/orchestrator/engine/deepseek_harness_link.py",
    "astrabox/core/service/orchestrator/session_title_service.py",
    "astrabox/core/service/orchestrator/vault_service.py",
    "astrabox/cli/client.py",
})


def _is_httpx_async_client_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    callee = node.func
    return (
        isinstance(callee, ast.Attribute)
        and callee.attr == "AsyncClient"
        and isinstance(callee.value, ast.Name)
        and callee.value.id == "httpx"
    )


def test_no_unpooled_httpx_async_client_instantiations() -> None:
    """Enforce zero ad-hoc short-lived AsyncClient calls outside documented pools."""
    bad_context_managers: list[str] = []
    bad_calls: list[str] = []

    for py_path in sorted(_ASTRA_PKG.rglob("*.py")):
        rel = py_path.relative_to(_REPO_ROOT).as_posix()
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)

        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncWith):
                for item in node.items:
                    if _is_httpx_async_client_call(item.context_expr):
                        if rel not in _ASYNC_WITH_ALLOWLIST:
                            bad_context_managers.append(f"{rel}:{node.lineno}")
            elif isinstance(node, ast.Call) and _is_httpx_async_client_call(node):
                if rel not in _DIRECT_CALL_ALLOWLIST:
                    bad_calls.append(f"{rel}:{node.lineno}")

    assert not bad_context_managers, (
        "Transient `async with httpx.AsyncClient(...)` bypasses connection pooling: "
        + ", ".join(bad_context_managers)
    )
    assert not bad_calls, (
        "Direct `httpx.AsyncClient(...)` outside allowlisted pool owners: "
        + ", ".join(bad_calls)
    )


@pytest.mark.asyncio
async def test_http_pool_reuses_loop_clients_and_respects_test_doubles() -> None:
    """Verify pooled_async_client caching and managed_async_client transport/double bypass."""
    first = pooled_async_client(name="guard-test", timeout=5.0)
    second = pooled_async_client(name="guard-test", timeout=5.0)
    different_name = pooled_async_client(name="guard-other", timeout=5.0)
    different_redirects = pooled_async_client(
        name="guard-test", timeout=5.0, follow_redirects=True,
    )

    assert first is second
    assert first is not different_name
    assert first is not different_redirects

    async with managed_async_client(name="guard-test", timeout=5.0) as pooled:
        assert pooled is first
        assert not pooled.is_closed

    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
    async with managed_async_client(
        name="guard-test", timeout=5.0, transport=transport,
    ) as isolated:
        assert isolated is not first
        response = await isolated.get("https://example.invalid/ping")
        assert response.status_code == 200
    assert isolated.is_closed


def test_seams_api_version_unchanged() -> None:
    """Protect additive-only seam contract compatibility."""
    assert SEAMS_API_VERSION == 12


def test_dual_dialect_pg_and_mysql_compile_smoke() -> None:
    """Verify DDL and shared timestamp/DML expressions compile on both PostgreSQL and MySQL."""
    pg = postgresql.dialect()
    my = mysql.dialect()

    for table in Base.metadata.tables.values():
        ddl_pg = str(CreateTable(table).compile(dialect=pg))
        ddl_my = str(CreateTable(table).compile(dialect=my))
        assert table.name in ddl_pg
        assert table.name in ddl_my

    sessions = Base.metadata.tables["sessions"]
    expr = TimestampAfter(sessions.c.created_at, 30.0)
    stmt_pg = select(expr, func.now()).select_from(sessions).compile(dialect=pg)
    stmt_my = select(expr, func.now()).select_from(sessions).compile(dialect=my)
    assert "INTERVAL '1 microsecond'" in str(stmt_pg)
    assert "TIMESTAMPADD(MICROSECOND" in str(stmt_my)
    assert "CURRENT_TIMESTAMP(6)" in str(stmt_my)

    pg_returning = (
        update(sessions)
        .where(sessions.c.session_id == "s-1")
        .values(title="ok")
        .returning(sessions.c.session_id)
        .compile(dialect=pg)
    )
    assert "RETURNING" in str(pg_returning)

    ins_my = insert(sessions).values(session_id="s-1").compile(dialect=my)
    assert "sessions" in str(ins_my)


def test_assembled_agent_row_handles_missing_optional_children() -> None:
    """Verify RETURNING fast-path assembly tolerates omitted child collections."""
    now_dt = datetime.now(timezone.utc)
    base_row = {
        "agent_id": "agt-1",
        "name": "Agent 1",
        "name_key": "agent 1",
        "display_name": None,
        "icon": None,
        "tags": [],
        "use_cases": [],
        "model": "claude-sonnet-4-5",
        "artifacts_enabled": True,
        "a2a_access": "private",
        "a2a_agent_ids": [],
        "skills": [],
        "packages": [],
        "terminal_panel": True,
        "diff_panel": True,
        "prepared_capacity": 0,
        "enabled": True,
        "visibility": "private",
        "admins": [],
        "allowed_user_ids": [],
        "catalog_skill_ids": [],
        "catalog_skills": [],
        "version": 1,
        "state": "ACTIVE",
        "created_by": "usr-1",
        "created_at": now_dt,
        "updated_at": now_dt,
        "description": None,
        "system": None,
        "engine_options": None,
        "mcp_servers": None,
        "default_repo": None,
        "exposure_mode": None,
        "model_account_id": None,
        "idle_hibernate_seconds": None,
        "runtime_profile_name": "default",
        "org_id": None,
        "updated_by": None,
    }

    doc_empty = _view(_assembled_agent_row(base_row, {"environment_name": "dev"}, {}))
    assert doc_empty["categories"] == []
    assert doc_empty["credential_vault_ids"] == []
    assert doc_empty["mcp_assignments"] == []
    assert "connector_servers" not in doc_empty

    doc_populated = _view(
        _assembled_agent_row(
            base_row,
            {"environment_name": "dev"},
            {"categories": ["cat-1"], "connector_servers": {"gh": "srv-1"}},
        )
    )
    assert doc_populated["categories"] == ["cat-1"]
    assert doc_populated["connector_servers"] == {"gh": "srv-1"}
    assert doc_populated["credential_vault_ids"] == []


def test_no_unused_nested_pg_helpers() -> None:
    """Reject nested ``_pg*`` fast-path helpers defined without being awaited/called."""
    unused: list[str] = []
    for py_path in sorted(_ASTRA_PKG.rglob("*.py")):
        rel = py_path.relative_to(_REPO_ROOT).as_posix()
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for child in node.body:
                if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if not child.name.startswith("_pg"):
                    continue
                referenced = any(
                    isinstance(sub, ast.Name) and sub.id == child.name
                    for later in node.body
                    if later is not child
                    for sub in ast.walk(later)
                )
                if not referenced:
                    unused.append(f"{rel}:{child.lineno}:{node.name}->{child.name}")
    assert not unused, "Unused nested _pg helper(s): " + ", ".join(unused)


def test_claim_prepared_binding_pg_cte_compiles() -> None:
    """Verify the single-roundtrip claim_prepared_binding CTE compiles on PostgreSQL."""
    bindings = PlatformMCPBinding.__table__
    cleared = (
        delete(bindings)
        .where(bindings.c.session_id == "s-1", bindings.c.deployment_id != "d-1")
        .cte("cleared")
    )
    claimed = (
        update(bindings)
        .where(
            bindings.c.deployment_id == "d-1",
            bindings.c.source == "prepared_slot",
            or_(bindings.c.session_id.is_(None), bindings.c.session_id == "s-1"),
        )
        .values(session_id="s-1", user_id="u-1", updated_at=func.now())
        .returning(bindings.c.deployment_id)
        .cte("claimed")
    )
    compiled = str(select(claimed.c.deployment_id).add_cte(cleared).compile(dialect=postgresql.dialect()))
    assert "DELETE FROM platform_mcp_bindings" in compiled
    assert "UPDATE platform_mcp_bindings" in compiled
    assert "RETURNING" in compiled


@pytest.mark.asyncio
async def test_agent_runtime_state_projection_satisfies_all_callers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify get_agent_runtime_state selects and returns every field callers rely on."""
    raw_values = {
        "agent_id": "agt-1",
        "state": "ACTIVE",
        "version": 6,
        "created_by": "creator-user-42",
        "environment_name": "prod",
        "sandbox_id": "sbx-1",
        "sandbox_backend": "open_sandbox",
        "resident_generation": "res-gen-1",
        "runtime_generation": "rt-gen-1",
        "sandbox_generation": "sbx-gen-1",
        "client_pool_epoch": "epoch-1",
        "client_pool_name": "pool-1",
        "client_pool_backend": "open_sandbox",
        "prewarm_revision": "rev-1",
        "prepared_runtime_generation": "prep-gen-1",
        "prepared_runtime_error": None,
        "last_conversation_uid": 7,
        "workspace_id": "ws-1",
        "expires_at": None,
        "seats_per_box": 2,
        "capacity_last_miss_at": None,
        "resources_operation_provider": "deployment-resources",
        "resources_operation_id": None,
        "resources_operation_deadline": None,
        "slots_revision": 1,
        "admissions_revision": 1,
    }

    async def strict_fetch_one(stmt: Any) -> dict[str, Any]:
        selected_names = [col.key for col in stmt.selected_columns]
        # Build strictly from the columns actually projected by the SQL SELECT.
        return {name: raw_values[name] for name in selected_names}

    monkeypatch.setattr(agent_repository, "fetch_one", strict_fetch_one)
    repo = AgentRepository(environment_name="prod")
    state = await repo.get_agent_runtime_state("agt-1")
    assert state is not None
    assert state["version"] == 6
    assert state["created_by"] == "creator-user-42"
    assert state["state"] == "ACTIVE"
    assert state["_client_pool_epoch"] == "epoch-1"
    assert state["_client_pool_name"] == "pool-1"
    assert state["_client_pool_backend"] == "open_sandbox"
    assert state["_prewarm_revision"] == "rev-1"
    assert state["_runtime_generation"] == "rt-gen-1"
    assert state["_sandbox_generation"] == "sbx-gen-1"
    assert state["_resident_sandbox_generation"] == "res-gen-1"

    config = {
        "agent_id": "agt-1",
        "version": 6,
        "prewarm_revision": "rev-1",
        "client_pool_epoch": "epoch-1",
        "runtime_generation": "rt-gen-1",
        "sandbox_generation": "sbx-gen-1",
        "skills": [],
        "packages": [],
    }
    row = await runtime_preparation._current(repo, config)
    assert row["created_by"] == "creator-user-42"
    assert row["version"] == 6

    with pytest.raises(APIError) as mismatch:
        await runtime_preparation._current(repo, {**config, "version": 5})
    assert mismatch.value.code == "AGENT_RUNTIME_GENERATION_CONFLICT"

    seen_contexts: list[Any] = []

    class _Provider(runtime_preparation_seam.RuntimePreparationProvider):
        name = "deployment-resources"

        async def synchronize(self, *, context: Any) -> None:
            seen_contexts.append(context)

        async def recover(self, *, operation: Any) -> bool:
            return False

    monkeypatch.setattr(runtime_preparation_seam, "_PROVIDER", _Provider())
    repo.swap_prepared_operation = AsyncMock(return_value=True)  # type: ignore[method-assign]
    await runtime_preparation.synchronize_prepared_resources(
        config,
        SimpleNamespace(),
        timeout_seconds=1.0,
        agent_repo=repo,
    )
    assert len(seen_contexts) == 1
    assert seen_contexts[0].owner_user_id == "creator-user-42"
    assert seen_contexts[0].revision == "6"
