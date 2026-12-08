"""Deterministic conversation ordering for terminal failed and cancelled session inputs."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.ext.asyncio import create_async_engine

from astrabox.core.service.orchestrator.session_runtime.feed import SessionFeed
from astrabox.core.service.orchestrator.session_runtime.host import ReaderHost
from astrabox.core.service.orchestrator.session_runtime.reader import (
    ReaderHooks,
    SessionReader,
)
from astrabox.persistence.repository import session_runtime_repository as repo_mod
from astrabox.persistence.repository.session_runtime_repository import (
    FactBatch,
    InputsFailed,
    MessagePosition,
    OutputPart,
    ReaderLease,
    SessionRuntimeRepository,
)

_SQLITE_DDL = """
CREATE TABLE sessions (
    session_id TEXT PRIMARY KEY,
    reader_cursor TEXT,
    runtime_status TEXT,
    runtime_status_at TEXT,
    runtime_background_tasks TEXT,
    last_output_at TEXT,
    recovery_reason TEXT,
    last_error TEXT,
    ended_at TEXT
);
CREATE TABLE session_readers (
    session_id TEXT PRIMARY KEY,
    owner TEXT,
    generation INTEGER,
    expires_at TEXT
);
CREATE TABLE session_inputs (
    input_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    client_message_id TEXT NOT NULL,
    author_user_id TEXT,
    source TEXT,
    content TEXT NOT NULL,
    content_blocks TEXT,
    state TEXT NOT NULL,
    response_id TEXT,
    failure TEXT,
    import_record TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    delivered_at TEXT,
    admitted_at TEXT,
    conversation_order INTEGER
);
CREATE TABLE session_responses (
    session_id TEXT NOT NULL,
    response_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    origin TEXT NOT NULL,
    status TEXT NOT NULL,
    outcome TEXT,
    native_reason TEXT,
    usage TEXT,
    error TEXT,
    diagnostic TEXT,
    import_record TEXT,
    started_at TEXT DEFAULT CURRENT_TIMESTAMP,
    ended_at TEXT,
    conversation_order INTEGER,
    PRIMARY KEY (session_id, response_id)
);
CREATE TABLE session_response_inputs (
    session_id TEXT NOT NULL,
    response_id TEXT NOT NULL,
    input_id TEXT NOT NULL,
    PRIMARY KEY (session_id, response_id, input_id)
);
CREATE TABLE session_output (
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    response_id TEXT,
    part TEXT NOT NULL,
    PRIMARY KEY (session_id, seq)
);
"""


@asynccontextmanager
async def _sqlite_repo(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[Any, SessionRuntimeRepository]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for stmt in _SQLITE_DDL.strip().split(";"):
            cleaned = stmt.strip()
            if cleaned:
                await conn.execute(sa.text(cleaned))

    async def _execute(stmt: Any, params: Any = None) -> Any:
        async with engine.begin() as conn:
            return await conn.execute(stmt, params) if params is not None else await conn.execute(stmt)

    async def _fetch_value(stmt: Any) -> Any:
        async with engine.connect() as conn:
            return (await conn.execute(stmt)).scalar_one()

    async def _fetch_all(stmt: Any) -> list[dict[str, Any]]:
        async with engine.connect() as conn:
            return [dict(row) for row in (await conn.execute(stmt)).mappings().all()]

    async def _fetch_one(stmt: Any) -> dict[str, Any] | None:
        async with engine.connect() as conn:
            row = (await conn.execute(stmt)).mappings().first()
            return dict(row) if row is not None else None

    async def _transaction(fn: Any) -> Any:
        async with engine.begin() as conn:
            return await fn(conn)

    async def _autocommit(fn: Any) -> Any:
        async with engine.begin() as conn:
            return await fn(conn)

    monkeypatch.setattr(repo_mod, "execute", _execute)
    monkeypatch.setattr(repo_mod, "fetch_value", _fetch_value)
    monkeypatch.setattr(repo_mod, "fetch_all", _fetch_all)
    monkeypatch.setattr(repo_mod, "fetch_one", _fetch_one)
    monkeypatch.setattr(repo_mod, "transaction", _transaction)
    monkeypatch.setattr(repo_mod, "autocommit", _autocommit)
    repo = SessionRuntimeRepository()
    try:
        yield engine, repo
    finally:
        await engine.dispose()


async def test_history_page_anchors_legacy_failed_input_before_later_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A legacy failed input with NULL conversation_order never sinks behind later turns."""
    async with _sqlite_repo(monkeypatch) as (engine, repo):
        sid = "sess-legacy-failed"
        async with engine.begin() as conn:
            await conn.execute(sa.insert(repo_mod._SESSIONS).values(session_id=sid))
            await conn.execute(
                sa.insert(repo_mod._INPUTS),
                [
                    {
                        "input_id": "in-1",
                        "session_id": sid,
                        "seq": 1,
                        "client_message_id": "cm-1",
                        "source": "channel",
                        "content": "earlier refused prompt",
                        "state": "failed",
                        "failure": {"code": "TURN_PREPARATION_USER_ACTION_REQUIRED", "message": "Authorize"},
                        "conversation_order": None,
                    },
                    {
                        "input_id": "in-2",
                        "session_id": sid,
                        "seq": 2,
                        "client_message_id": "cm-2",
                        "source": "console",
                        "content": "later admitted prompt",
                        "state": "admitted",
                        "failure": None,
                        "conversation_order": 4,
                    },
                ],
            )
            await conn.execute(
                sa.insert(repo_mod._RESPONSES).values(
                    session_id=sid,
                    response_id="resp-1",
                    seq=1,
                    origin="input",
                    status="ended",
                    outcome="completed",
                    conversation_order=6,
                )
            )
            await conn.execute(
                sa.insert(repo_mod._RESPONSE_INPUTS).values(
                    session_id=sid, response_id="resp-1", input_id="in-2"
                )
            )

        page = await repo.history_page(sid, before=None, limit=50)
        assert page["entries"] == [
            {"kind": "input", "seq": 1},
            {"kind": "input", "seq": 2},
            {"kind": "response", "seq": 1},
        ]
        by_id = {row["input_id"]: row for row in page["inputs"]}
        assert by_id["in-1"]["conversation_order"] is not None
        assert int(by_id["in-1"]["conversation_order"]) < 4


async def test_history_page_backfills_failed_input_from_data_input_failed_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed input with a matching data-input-failed part takes that output seq order."""
    async with _sqlite_repo(monkeypatch) as (engine, repo):
        sid = "sess-failed-output"
        async with engine.begin() as conn:
            await conn.execute(sa.insert(repo_mod._SESSIONS).values(session_id=sid))
            await conn.execute(
                sa.insert(repo_mod._INPUTS),
                [
                    {
                        "input_id": "in-1",
                        "session_id": sid,
                        "seq": 1,
                        "client_message_id": "cm-1",
                        "source": "console",
                        "content": "first failed",
                        "state": "failed",
                        "failure": {"code": "INPUT_REFUSED", "message": "refused"},
                        "conversation_order": None,
                    },
                    {
                        "input_id": "in-2",
                        "session_id": sid,
                        "seq": 2,
                        "client_message_id": "cm-2",
                        "source": "console",
                        "content": "second ok",
                        "state": "admitted",
                        "failure": None,
                        "conversation_order": 4,
                    },
                ],
            )
            await conn.execute(
                sa.insert(repo_mod._OUTPUT).values(
                    session_id=sid,
                    seq=1,
                    response_id=None,
                    part={"type": "data-input-failed", "data": {"input_id": "in-1", "code": "INPUT_REFUSED"}},
                )
            )

        page = await repo.history_page(sid, before=None, limit=50)
        assert page["entries"] == [
            {"kind": "input", "seq": 1},
            {"kind": "input", "seq": 2},
        ]
        by_id = {row["input_id"]: row for row in page["inputs"]}
        assert by_id["in-1"]["conversation_order"] == 2


async def test_host_fail_open_inputs_and_reader_refuse_emit_message_position() -> None:
    """Both host._fail_open_inputs and reader._refuse anchor failed inputs live."""
    sid = "sess-live-anchor"
    feed = SessionFeed()
    host_batches: list[FactBatch] = []

    class _FakeHostRepo:
        async def open_input_ids(self, session_id: str) -> list[str]:
            assert session_id == sid
            return ["in-open"]

        async def resume_point(self, session_id: str) -> tuple[int, Any]:
            assert session_id == sid
            return 8, None

        async def record(self, lease: ReaderLease, batch: FactBatch, *, ttl_s: float) -> bool:
            _ = lease, ttl_s
            host_batches.append(batch)
            return True

    async def _noop_host_committed(_sid: str, _batch: FactBatch) -> None:
        return None

    host = ReaderHost(
        repo=cast(Any, _FakeHostRepo()),
        connector=cast(Any, object()),
        feed=feed,
        hooks=lambda _sid, _conn: cast(Any, object()),
        committed=_noop_host_committed,
    )
    lease = ReaderLease(session_id=sid, owner="host-1", generation=1)
    await host._fail_open_inputs(lease, {"code": "TURN_PREPARATION_USER_ACTION_REQUIRED", "message": "auth"})

    assert len(host_batches) == 1
    batch = host_batches[0]
    assert [type(f) for f in batch.facts] == [MessagePosition, InputsFailed]
    pos = cast(MessagePosition, batch.facts[0])
    assert (pos.kind, pos.message_id, pos.output_seq) == ("input", "in-open", 9)
    assert [(part.seq, part.part["type"]) for part in batch.output] == [(10, "data-input-failed")]

    reader_batches: list[FactBatch] = []

    class _FakeReaderRepo:
        async def record(self, _lease: ReaderLease, batch: FactBatch, *, ttl_s: float) -> bool:
            _ = ttl_s
            reader_batches.append(batch)
            return True

    class _FakeClient:
        engine_kind = "claude_code"

        async def committed(self, _cursor: Any) -> None:
            return None

    async def _noop_prepare(_item: Any) -> None:
        return None

    async def _noop_committed(_batch: FactBatch) -> None:
        return None

    async def _noop_status(_status: str) -> None:
        return None

    async def _noop_permission_mode() -> None:
        return None

    reader = SessionReader(
        lease=lease,
        client=cast(Any, _FakeClient()),
        sandbox_id="sbx-1",
        repo=cast(Any, _FakeReaderRepo()),
        feed=feed,
        hooks=ReaderHooks(
            prepare=_noop_prepare,
            committed=_noop_committed,
            status=_noop_status,
            permission_mode=_noop_permission_mode,
        ),
    )
    reader._seq = 4
    await reader._refuse("in-refused", {"code": "RUNTIME_REFUSED", "message": "denied"})

    assert len(reader_batches) == 1
    rb = reader_batches[0]
    assert any(isinstance(f, MessagePosition) and f.message_id == "in-refused" and f.output_seq == 5 for f in rb.facts)
    assert any(isinstance(f, InputsFailed) and f.input_ids == ("in-refused",) for f in rb.facts)
    assert [(part.seq, part.part["type"]) for part in rb.output] == [(6, "data-input-failed")]


async def test_mark_failed_sets_conversation_order_and_compiles_for_pg_and_mysql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct mark_failed anchors NULL conversation_order using existing SQL dialects cleanly."""
    compiled_stmts: list[Any] = []
    async with _sqlite_repo(monkeypatch) as (engine, repo):
        sid = "sess-mark-failed"
        async with engine.begin() as conn:
            await conn.execute(sa.insert(repo_mod._SESSIONS).values(session_id=sid))
            await conn.execute(
                sa.insert(repo_mod._OUTPUT).values(
                    session_id=sid, seq=5, response_id=None, part={"type": "text-delta", "id": "t1", "delta": "hi"}
                )
            )
            await conn.execute(
                sa.insert(repo_mod._INPUTS).values(
                    input_id="in-mark",
                    session_id=sid,
                    seq=1,
                    client_message_id="cm-mark",
                    source="console",
                    content="hello",
                    state="pending",
                    failure=None,
                    conversation_order=None,
                )
            )

        orig_execute = repo_mod.execute

        async def _capture_execute(stmt: Any, params: Any = None) -> Any:
            compiled_stmts.append(stmt)
            return await orig_execute(stmt, params)

        monkeypatch.setattr(repo_mod, "execute", _capture_execute)
        await repo.mark_failed("in-mark", {"code": "FAILED", "message": "boom"})

        async with engine.connect() as conn:
            order = (
                await conn.execute(
                    sa.select(repo_mod._INPUTS.c.conversation_order).where(
                        repo_mod._INPUTS.c.input_id == "in-mark"
                    )
                )
            ).scalar_one()
        assert order == 10

    assert len(compiled_stmts) == 1
    for dialect in (postgresql.dialect(), mysql.dialect()):
        sql = str(compiled_stmts[0].compile(dialect=dialect))
        assert "conversation_order" in sql
