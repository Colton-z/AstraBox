"""Deterministic conversation ordering for terminal failed and cancelled session inputs."""

from __future__ import annotations

from typing import Any, cast

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import mysql, postgresql

from astrabox.core.service.orchestrator.session_runtime.feed import SessionFeed
from astrabox.core.service.orchestrator.session_runtime.host import ReaderHost
from astrabox.core.service.orchestrator.session_runtime.reader import (
    ReaderHooks,
    SessionReader,
)
from astrabox.persistence.repository import session_runtime_repository as repo_mod
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.repository.session_runtime_repository import (
    FactBatch,
    InputsFailed,
    MessagePosition,
    ReaderLease,
    SessionRuntimeRepository,
)
from tests.unit._agent_ledger import create_agent


async def _seed_session(session_id: str, *, agent_id: str = "a-failed-order") -> SessionRuntimeRepository:
    await create_agent(agent_id)
    await SessionRepository().create_session(
        {
            "session_id": session_id,
            "user_id": "u1",
            "session_kind": "agent_chat",
            "agent_id": agent_id,
            "state": "READY",
        }
    )
    return SessionRuntimeRepository()


@pytest.mark.usefixtures("database")
async def test_history_page_anchors_legacy_failed_input_before_later_turns() -> None:
    """A legacy failed input with NULL conversation_order never sinks behind later turns."""
    sid = "sess-legacy-failed"
    repo = await _seed_session(sid)
    await repo_mod.execute(
        sa.insert(repo_mod._INPUTS).values(
            [
                {
                    "input_id": "in-1",
                    "session_id": sid,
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
                    "client_message_id": "cm-2",
                    "source": "console",
                    "content": "later admitted prompt",
                    "state": "admitted",
                    "failure": None,
                    "conversation_order": 4,
                },
            ]
        )
    )
    await repo_mod.execute(
        sa.insert(repo_mod._RESPONSES).values(
            session_id=sid,
            response_id="resp-1",
            origin="input",
            status="ended",
            outcome="completed",
            conversation_order=6,
        )
    )
    await repo_mod.execute(
        sa.insert(repo_mod._RESPONSE_INPUTS).values(
            session_id=sid, response_id="resp-1", input_id="in-2"
        )
    )

    page = await repo.history_page(sid, before=None, limit=50)
    by_id = {row["input_id"]: row for row in page["inputs"]}
    resp_seq = page["responses"][0]["seq"]
    assert page["entries"] == [
        {"kind": "input", "seq": by_id["in-1"]["seq"]},
        {"kind": "input", "seq": by_id["in-2"]["seq"]},
        {"kind": "response", "seq": resp_seq},
    ]
    assert by_id["in-1"]["conversation_order"] is not None
    assert int(by_id["in-1"]["conversation_order"]) < 4


@pytest.mark.usefixtures("database")
async def test_history_page_backfills_failed_input_from_data_input_failed_output() -> None:
    """A failed input with a matching data-input-failed part takes that output seq order."""
    sid = "sess-failed-output"
    repo = await _seed_session(sid)
    await repo_mod.execute(
        sa.insert(repo_mod._INPUTS).values(
            [
                {
                    "input_id": "in-1",
                    "session_id": sid,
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
                    "client_message_id": "cm-2",
                    "source": "console",
                    "content": "second ok",
                    "state": "admitted",
                    "failure": None,
                    "conversation_order": 4,
                },
            ]
        )
    )
    await repo_mod.execute(
        sa.insert(repo_mod._OUTPUT).values(
            session_id=sid,
            seq=1,
            response_id=None,
            part={"type": "data-input-failed", "data": {"input_id": "in-1", "code": "INPUT_REFUSED"}},
        )
    )

    page = await repo.history_page(sid, before=None, limit=50)
    by_id = {row["input_id"]: row for row in page["inputs"]}
    assert page["entries"] == [
        {"kind": "input", "seq": by_id["in-1"]["seq"]},
        {"kind": "input", "seq": by_id["in-2"]["seq"]},
    ]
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


@pytest.mark.usefixtures("database")
async def test_mark_failed_sets_conversation_order_and_compiles_for_pg_and_mysql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct mark_failed anchors NULL conversation_order using existing SQL dialects cleanly."""
    compiled_stmts: list[Any] = []
    sid = "sess-mark-failed"
    repo = await _seed_session(sid)
    await repo_mod.execute(
        sa.insert(repo_mod._OUTPUT).values(
            session_id=sid, seq=5, response_id=None, part={"type": "text-delta", "id": "t1", "delta": "hi"}
        )
    )
    await repo_mod.execute(
        sa.insert(repo_mod._INPUTS).values(
            input_id="in-mark",
            session_id=sid,
            client_message_id="cm-mark",
            source="console",
            content="hello",
            state="pending",
            failure=None,
            conversation_order=None,
        )
    )

    orig_execute = repo_mod.execute

    async def _capture_execute(stmt: Any) -> Any:
        compiled_stmts.append(stmt)
        return await orig_execute(stmt)

    monkeypatch.setattr(repo_mod, "execute", _capture_execute)
    await repo.mark_failed("in-mark", {"code": "FAILED", "message": "boom"})

    order = await repo_mod.fetch_value(
        sa.select(repo_mod._INPUTS.c.conversation_order).where(
            repo_mod._INPUTS.c.input_id == "in-mark"
        )
    )
    assert order == 10

    assert len(compiled_stmts) == 1
    for dialect in (postgresql.dialect(), mysql.dialect()):
        sql = str(compiled_stmts[0].compile(dialect=dialect))
        assert "conversation_order" in sql
