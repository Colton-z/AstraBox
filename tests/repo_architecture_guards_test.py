"""Repo-wide architecture guards for pooled HTTP clients, seams stability, and dual-dialect SQL."""

from __future__ import annotations

import ast
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.schema import CreateTable

import astrabox.persistence.sql.models  # noqa: F401 - register schema tables
import astrabox.persistence.sql.schema  # noqa: F401 - register dialect compilers
from astrabox.common.http_pool import managed_async_client, pooled_async_client
from astrabox.persistence.sql.base import Base
from astrabox.persistence.sql.statements import TimestampAfter
from astrabox.seams import SEAMS_API_VERSION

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
