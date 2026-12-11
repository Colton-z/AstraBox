"""Status-only commits emit `session` notices so SSE streams do not miss state transitions."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

from astrabox.core.service.orchestrator.session_runtime.feed import SessionFeed
from astrabox.core.service.orchestrator.session_runtime.follow import follow_output
from astrabox.core.service.orchestrator.session_runtime.reader import (
    ReaderHooks,
    SessionReader,
)
from astrabox.persistence.repository import session_runtime_repository as repo_mod
from astrabox.persistence.repository.session_runtime_repository import (
    FactBatch,
    ReaderLease,
    SessionNotice,
    SessionRuntimeRepository,
)


async def test_status_only_commit_wakes_follow_output_in_process_and_cross_process() -> None:
    sid = "sess-status-notice"
    feed = SessionFeed()

    class _FakeRepo:
        def __init__(self) -> None:
            self.recorded: list[FactBatch] = []

        async def record(self, lease: Any, batch: FactBatch, *, ttl_s: float) -> bool:
            _ = lease, ttl_s
            self.recorded.append(batch)
            return True

        async def read_output(self, session_id: str, *, after_seq: int, limit: int = 500) -> list[dict[str, Any]]:
            _ = session_id, after_seq, limit
            return []

    class _FakeClient:
        engine_kind = "claude_code"

        async def committed(self, cursor: Any) -> None:
            _ = cursor

    hooks_status: list[str] = []

    async def _noop_prepare(_item: Any) -> None:
        return None

    async def _noop_committed(_batch: FactBatch) -> None:
        return None

    async def _record_status(status: str) -> None:
        hooks_status.append(status)

    async def _noop_permission_mode() -> None:
        return None

    repo = _FakeRepo()
    lease = type("Lease", (), {"session_id": sid, "owner": "host-1", "generation": 1})()
    reader = SessionReader(
        lease=cast(Any, lease),
        client=cast(Any, _FakeClient()),
        sandbox_id="sbx-1",
        repo=cast(Any, repo),
        feed=feed,
        hooks=ReaderHooks(
            prepare=_noop_prepare,
            committed=_noop_committed,
            status=_record_status,
            permission_mode=_noop_permission_mode,
        ),
    )

    stream = follow_output(feed, cast(Any, repo), sid, after_seq=10)
    first = await anext(stream)
    second = await anext(stream)
    assert first["type"] == "data-session-changed"
    assert second["type"] == "data-transcript-changed"

    # In-process SessionReader commits a status-only batch (no output rows).
    reader._batch.status = "working"
    reader._batch.background_tasks = [{"task_id": "t1", "task_type": "local_bash", "description": "run"}]
    next_part_task = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    await reader._commit_now()

    in_proc_part = await asyncio.wait_for(next_part_task, timeout=2.0)
    assert hooks_status == ["working"]
    assert in_proc_part == {"type": "data-session-changed", "transient": True, "data": {}}
    cursor_part = await asyncio.wait_for(anext(stream), timeout=2.0)
    assert cursor_part == {"type": "data-resume-cursor", "transient": True, "data": {"seq": 10}}

    # Cross-process SessionNotice path: kind="session", seq=0 must also emit data-session-changed.
    next_cross_task = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    feed._on_notice(SessionNotice(session_id=sid, kind="session", seq=0))

    cross_proc_part = await asyncio.wait_for(next_cross_task, timeout=2.0)
    assert cross_proc_part == {"type": "data-session-changed", "transient": True, "data": {}}
    await stream.aclose()


async def test_repository_record_emits_session_notice_for_status_only_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = SessionRuntimeRepository()
    lease = ReaderLease(session_id="s-status-db", owner="p1", generation=1)
    monkeypatch.setattr(repo, "_pg_notice_channel", lambda: "astrabox_session_notice")

    fast_calls: list[tuple[str, dict[str, Any]]] = []

    class _FastResult:
        def first(self) -> tuple[bool]:
            return (True,)

    class _PgConn:
        dialect = type("D", (), {"name": "postgresql"})()

        async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FastResult:
            fast_calls.append((str(stmt), dict(params or {})))
            return _FastResult()

    async def fake_autocommit(fn: Any) -> Any:
        return await fn(_PgConn())

    monkeypatch.setattr(repo_mod, "autocommit", fake_autocommit)
    ok = await repo.record(
        lease,
        FactBatch(status="background", background_tasks=[{"task_id": "t1"}]),
        ttl_s=30.0,
    )
    assert ok is True
    assert len(fast_calls) == 1
    fast_sql, fast_params = fast_calls[0]
    assert fast_params["notify_output"] is False
    assert fast_params["notify_session"] is True
    assert fast_params["session_notice"] == "session:0:s-status-db"
    assert ":notify_session" in fast_sql

    # Also verify general SQL path (non-PG dialect) emits SessionNotice(kind="session", seq=0) and NOT output:0.
    emitted: list[SessionNotice] = []

    class _GeneralResult:
        rowcount = 1

    class _SqliteConn:
        dialect = type("D", (), {"name": "sqlite"})()

        async def execute(self, _stmt: Any) -> _GeneralResult:
            return _GeneralResult()

    async def fake_transaction(fn: Any) -> Any:
        return await fn(_SqliteConn())

    async def capture_notice(conn: Any, notice: SessionNotice, *, channel: str | None = None) -> None:
        _ = conn, channel
        emitted.append(notice)

    monkeypatch.setattr(repo_mod, "transaction", fake_transaction)
    monkeypatch.setattr(repo, "_emit_notice", capture_notice)
    monkeypatch.setattr(repo, "_index_recorded_messages", lambda *_a, **_kw: asyncio.sleep(0))

    ok_general = await repo.record(
        lease,
        FactBatch(protocol_error=None, status="idle", background_tasks=[], facts=[]),
        ttl_s=30.0,
    )
    # Force general path by passing an explicit empty facts/non-fast-path via disabled pg channel or protocol_error
    assert ok_general is True

    emitted.clear()
    monkeypatch.setattr(repo, "_pg_notice_channel", lambda: None)
    ok_non_pg = await repo.record(
        lease,
        FactBatch(status="background", background_tasks=[{"task_id": "t1"}]),
        ttl_s=30.0,
    )
    assert ok_non_pg is True
    assert emitted == [SessionNotice(session_id="s-status-db", kind="session", seq=0)]
