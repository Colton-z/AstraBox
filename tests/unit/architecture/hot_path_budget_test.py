"""Regression budget tests enforcing DB, lock, and RPC ceilings across hot paths (Phases 0-4)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from astrabox.common.utils.user_context import UserContext
from astrabox.core.service.model_accounts import service as model_accounts_service
from astrabox.core.service.model_accounts.service import ModelAccountService
from astrabox.core.service.orchestrator import (
    expose_port_service,
    platform_mcp_service,
    runtime_ensure,
    session_file_service,
    terminal_box,
    terminal_service,
)
from astrabox.core.service.orchestrator.admin_service import AdminService
from astrabox.core.service.orchestrator.agent import prepared_slots
from astrabox.core.service.orchestrator.engine import provisioning
from astrabox.core.service.orchestrator.engine.runtime import RuntimeInput
from astrabox.core.service.orchestrator.expiration_watcher import ExpirationWatcher
from astrabox.core.service.orchestrator.platform_service import AgentPlatformService
from astrabox.core.service.orchestrator.runtime.storage import _identity
from astrabox.core.service.orchestrator.runtime_binding import (
    reconcile_session_runtime_binding,
)
from astrabox.core.service.orchestrator.runtime_manager import RemoteAgentRuntimeManager
from astrabox.core.service.orchestrator.runtime_subject import (
    RuntimeStartupTarget,
    RuntimeSubjectCoordinator,
)
from astrabox.core.service.orchestrator.session_runtime import (
    file_changes,
    reader as session_reader,
    service as runtime_service,
    views as runtime_views,
)
from astrabox.persistence.repository.session_runtime_repository import MessagePosition


@pytest.mark.asyncio
async def test_phase0_runtime_subject_uses_prefetched_session_without_extra_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_row = {
        "session_id": "sess-1",
        "state": "CREATING",
        "session_kind": "agent_chat",
        "sandbox_generation": "gen-1",
        "workspace_ref": {"kind": "agent", "agent_id": "agent-1"},
    }
    sessions = SimpleNamespace(
        get_session=AsyncMock(side_effect=AssertionError("get_session must not be called")),
    )
    coordinator = RuntimeSubjectCoordinator(
        runtime_manager=SimpleNamespace(start_runtime=AsyncMock(return_value=SimpleNamespace())),
        sessions_repo=sessions,
        assistant_workspace_service=SimpleNamespace(),
        assistant_lifecycle_getter=None,
    )
    fake_provider = SimpleNamespace(
        subject_kind="agent_conversation",
        recovery_action=None,
        prepare_startup=AsyncMock(),
        resolve_startup=AsyncMock(
            return_value=RuntimeStartupTarget(
                action=None,  # type: ignore[arg-type]
                session=session_row,
                workspace_plan=SimpleNamespace(sandbox_id="sb-1", sandbox_backend="opensandbox"),  # type: ignore[arg-type]
            )
        ),
    )
    monkeypatch.setattr(coordinator, "provider_for", lambda _s: fake_provider)
    target = await coordinator.acquire_startup(
        session_id="sess-1",
        template=SimpleNamespace(agent_id="agent-1"),
        sandbox_generation="gen-1",
        resume_engine_session_key=None,
        on_progress=None,
        session=session_row,
    )
    assert target.workspace_plan.sandbox_id == "sb-1"  # type: ignore[attr-defined]
    assert sessions.get_session.await_count == 0


@pytest.mark.asyncio
async def test_phase0_clear_claimed_slot_skips_list_slots_with_prepared_manifest() -> None:
    agent_repo = SimpleNamespace(
        list_slots=AsyncMock(return_value=[]),
        remove_slot=AsyncMock(),
    )
    await prepared_slots.clear_claimed_slot(
        agent_id="agent-1",
        slot_id="slot-1",
        agent_repo=agent_repo,
        prepared_manifest={
            "placement": "shared_slot",
            "claim_token": "tok-1",
            "state": "CLAIMED",
        },
    )
    assert agent_repo.list_slots.await_count == 0
    assert agent_repo.remove_slot.await_count == 1


@pytest.mark.asyncio
async def test_phase0_claim_workspace_id_fast_path_skips_db_write() -> None:
    session_row = {"session_id": "sess-1", "workspace_id": "ws-ready"}
    sessions = SimpleNamespace(
        get_session=AsyncMock(return_value=session_row),
        compare_and_update_session=AsyncMock(),
    )
    wid = await _identity.claim_workspace_id(
        "sess-1",
        "ws-ready",
        session=session_row,
    )
    assert wid == "ws-ready"
    assert sessions.get_session.await_count == 0
    assert sessions.compare_and_update_session.await_count == 0


@pytest.mark.asyncio
async def test_phase0_release_session_account_uses_conditional_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class _FakeSessions:
        async def clear_model_account_if_set(self, session_id: str) -> bool:
            calls.append(session_id)
            return False

        async def get_session(self, _session_id: str) -> dict[str, Any]:
            raise AssertionError("pre-read get_session must not be called")

    monkeypatch.setattr(model_accounts_service, "SessionRepository", _FakeSessions)
    svc = ModelAccountService(repository=SimpleNamespace())
    await svc.release_session_account("sess-1")
    assert calls == ["sess-1"]


@pytest.mark.asyncio
async def test_phase1_message_position_publishes_live_order_without_extra_read() -> None:
    events: list[tuple[str, Any]] = []
    reader = session_reader.SessionReader.__new__(session_reader.SessionReader)
    reader._sid = "sess-1"  # type: ignore[attr-defined]
    reader._seq = 4  # type: ignore[attr-defined]
    reader._feed = SimpleNamespace(  # type: ignore[attr-defined]
        publish_live=lambda sid, part: events.append((sid, part))
    )
    reader._batch = SimpleNamespace(facts=[])  # type: ignore[attr-defined]
    reader._message_position("response", "resp-1")
    assert len(events) == 1
    sid, live_part = events[0]
    assert sid == "sess-1"
    assert live_part.seq == 5
    assert live_part.part == {
        "type": "data-message-order",
        "transient": True,
        "data": {"kind": "response", "id": "resp-1", "order": 10},
    }
    assert reader._batch.facts == [MessagePosition("response", "resp-1", 5)]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_phase1_deliver_attachments_skips_db_when_has_attachments_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "astrabox.persistence.repository.input_attachment_repository.InputAttachmentRepository",
        lambda: (_ for _ in ()).throw(AssertionError("InputAttachmentRepository must not be called")),
    )
    ps = AgentPlatformService.__new__(AgentPlatformService)
    ps._session_file_service = SimpleNamespace()  # type: ignore[attr-defined]
    runtime_input = RuntimeInput(
        input_id="in-1",
        content="hello",
        has_attachments=False,
    )
    assert await ps._deliver_attachments({"session_id": "sess-1"}, runtime_input) is runtime_input


def test_phase1_session_credential_refresher_returns_none_without_active_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(provisioning, "_owner_model_renewal", lambda *_a, **_kw: None)
    initial_plan = SimpleNamespace(
        mcp=[SimpleNamespace(name="astrabox-mcp-empty", headers={})],
    )
    refresher = provisioning.session_credential_refresher(
        SimpleNamespace(),
        session_id="sess-1",
        template=SimpleNamespace(model=None, agent_id="agent-1", version=1),
        backend_adapter=SimpleNamespace(supports_header_placeholder_credentials=True),
        sandbox=SimpleNamespace(),
        runtime_identity={},
        initial_credential_plan=initial_plan,  # type: ignore[arg-type]
        vault_enabled=True,
        session={
            "session_id": "sess-1",
            "user_id": "user-1",
            "environment_name": "default",
            "vault_ids": [],
        },
    )
    assert refresher is None


@pytest.mark.asyncio
async def test_phase1_require_owner_uses_lightweight_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions_repo = SimpleNamespace(
        get_owner_and_environment=AsyncMock(
            return_value={"session_id": "sess-1", "user_id": "u1", "environment_name": "default"}
        ),
        get_session=AsyncMock(side_effect=AssertionError("full get_session forbidden")),
    )
    monkeypatch.setattr(
        "astrabox.core.service.environment_access.require_environment_access",
        AsyncMock(),
    )
    svc = runtime_service.SessionRuntimeService.__new__(runtime_service.SessionRuntimeService)
    svc._sessions = sessions_repo  # type: ignore[attr-defined]
    await svc._require_owner(UserContext(user_id="u1"), "sess-1")
    assert sessions_repo.get_owner_and_environment.await_count == 1
    assert sessions_repo.get_session.await_count == 0


@pytest.mark.asyncio
async def test_phase2_views_and_panels_use_joined_session_without_harness_resolve() -> None:
    session = {
        "session_id": "sess-1",
        "user_id": "u1",
        "state": "READY",
        "runtime_status": "idle",
        "session_kind": "agent_chat",
        "engine_kind": "claude_code",
        "agent_id": "agent-1",
        "agent_terminal_panel": False,
        "agent_diff_panel": True,
        "sandbox_id": "sb-1",
        "sandbox_backend": "opensandbox",
    }
    runtime_svc = SimpleNamespace(
        runtime_view=AsyncMock(
            return_value={
                "state": "READY",
                "current_responses": [],
                "last_response": None,
                "pending_interaction": None,
                "held_inputs": [],
                "output_seq": 0,
            }
        )
    )
    reads_view = runtime_views.SessionReads(
        sessions=SimpleNamespace(
            get_owned_session=AsyncMock(return_value=session),
            get_session=AsyncMock(side_effect=AssertionError("reread forbidden")),
        ),
        facts=SimpleNamespace(),
        reads=SimpleNamespace(),
        folds=SimpleNamespace(),
        runtime=runtime_svc,
        summaries=SimpleNamespace(),
    )
    rendered, row = await reads_view.detail_with_session(UserContext(user_id="u1"), "sess-1")
    assert row is session
    assert rendered["state"] == "READY"

    ps = AgentPlatformService.__new__(AgentPlatformService)
    ps._agent_config = SimpleNamespace(  # type: ignore[attr-defined]
        resolve_agent_harness=AsyncMock(side_effect=AssertionError("harness resolve forbidden"))
    )
    panels = await ps._declared_workspace_panels(row)
    assert panels == {"terminal": False, "diff": True}


@pytest.mark.asyncio
async def test_phase2_file_changes_short_circuits_empty_window_without_db() -> None:
    facts = SimpleNamespace(resume_point=AsyncMock(return_value=(10, None)))
    reads = SimpleNamespace(
        responses_ended_between=AsyncMock(
            side_effect=AssertionError("DB query forbidden on empty window")
        ),
        parts_of_type=AsyncMock(side_effect=AssertionError("DB query forbidden")),
    )
    out = await file_changes.file_changes(facts, reads, "sess-1", after_seq=10)
    assert out == {"through_seq": 10, "responses": []}
    assert reads.responses_ended_between.await_count == 0


@pytest.mark.asyncio
async def test_phase2_assert_path_within_root_batches_stat_in_single_rpc() -> None:
    stat_batches: list[list[str]] = []

    class _FakeFS:
        async def stat(self, paths: list[str]) -> dict[str, Any]:
            stat_batches.append(list(paths))
            return {
                p: SimpleNamespace(
                    kind="file" if p.endswith("file.txt") else "directory",
                    symlink_target=None,
                )
                for p in paths
            }

    file_svc = session_file_service.SessionFileService.__new__(
        session_file_service.SessionFileService
    )
    await file_svc._assert_path_resolves_within_root(
        _FakeFS(),
        root_path="/workspace",
        target_path="/workspace/a/b/c/d/file.txt",
    )
    assert len(stat_batches) == 1
    assert len(stat_batches[0]) == 6


@pytest.mark.asyncio
async def test_phase2_terminal_run_shell_uses_one_probe_and_skips_cred_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_calls = 0

    class _FakeProcesses:
        async def output_offset_if_exists(self, _shell: str) -> int | None:
            return 42

        async def session_exists(self, *_a: Any) -> bool:
            raise AssertionError("session_exists must not be called")

        async def output_offset(self, *_a: Any) -> int:
            raise AssertionError("output_offset must not be called")

        async def stream_command(self, *_a: Any, **_kw: Any):
            yield {"type": "stdout", "text": "ok\n"}
            yield {"type": "__done__", "exit_code": 0, "cwd": "/workspace"}

    class _FakePty:
        def __init__(self, processes: Any) -> None:
            self._p = processes

        async def output_offset_if_exists(self, shell: str) -> int | None:
            return await self._p.output_offset_if_exists(shell)

        async def run(self, *_a: Any, **_kw: Any):
            async for item in self._p.stream_command():
                yield item

    monkeypatch.setattr(terminal_box, "PtyTerminal", _FakePty)
    monkeypatch.setattr(terminal_box, "get_underlying_sandbox", lambda s: s)

    box = terminal_box.TerminalBox(
        runtime_manager=SimpleNamespace(),
        sessions_repo=SimpleNamespace(),
    )

    async def _cred_env(*_a: Any, **_kw: Any) -> dict[str, str]:
        nonlocal env_calls
        env_calls += 1
        return {}

    monkeypatch.setattr(box, "_credential_env", _cred_env)
    target = terminal_box.TerminalTarget(
        session={},
        session_id="sess-1",
        sandbox_id="sb-1",
        runtime_identity=None,
        isolated_session_id="",
        terminal_isolated_session_id="",
        default_cwd="/workspace",
        sandbox=SimpleNamespace(processes=_FakeProcesses()),
    )
    events = [
        ev
        async for ev in box._run_shell(
            target, "echo hi", cwd=None, shell_id="pty-1", on_shell=AsyncMock()
        )
    ]
    assert env_calls == 0
    assert any(ev.get("type") == "exit" and ev.get("exit_code") == 0 for ev in events)


@pytest.mark.asyncio
async def test_phase2_expose_port_prefetched_session_skips_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.config.settings import get_settings

    session_row = {
        "session_id": "sess-1",
        "sandbox_id": "sb-1",
        "sandbox_backend": "opensandbox",
        "environment_name": get_settings().environment_name,
        "state": "READY",
    }
    svc = expose_port_service.ExposePortService(
        sessions_repo=SimpleNamespace(
            get_session=AsyncMock(side_effect=AssertionError("get_session forbidden")),
            compare_and_update_session=AsyncMock(return_value=True),
        ),
        binding_repo=SimpleNamespace(
            get_binding=AsyncMock(side_effect=AssertionError("get_binding forbidden"))
        ),
    )
    fake_provider = SimpleNamespace(
        get_sandbox_info=AsyncMock(return_value=SimpleNamespace(state="running")),
        resolve_browser_endpoint=AsyncMock(
            return_value=SimpleNamespace(
                endpoint="https://8080.example.test",
                signed=False,
                expires_at=None,
                headers={},
            )
        ),
    )
    monkeypatch.setattr(expose_port_service, "sandbox_for_name", lambda _b: fake_provider)
    out = await svc.expose_port(
        deployment_id="sess-1",
        port=8080,
        prefetched_session=session_row,
    )
    assert out["url"] == "https://8080.example.test"


@pytest.mark.asyncio
async def test_phase2_terminal_follow_skips_end_lost_when_lease_live() -> None:
    repo = SimpleNamespace(
        running_command=AsyncMock(
            return_value={
                "command_id": "c1",
                "pty_session_id": "p1",
                "status": "running",
                "lease_expired": False,
            }
        ),
        end_lost=AsyncMock(side_effect=AssertionError("end_lost forbidden while lease is valid")),
        events=AsyncMock(return_value=[{"seq": 1, "type": "exit", "exit_code": 0}]),
    )
    svc = terminal_service.TerminalService(
        repo=repo,
        sessions=SimpleNamespace(get_owned_session=AsyncMock(return_value={"session_id": "sess-1"})),
        feed=SimpleNamespace(subscribe=lambda _s: None),
        box=SimpleNamespace(),
        spawn=lambda _coro, name=None: None,
    )
    it = await svc.follow(UserContext(user_id="u1"), "sess-1")
    assert it is not None
    assert repo.end_lost.await_count == 0


@pytest.mark.asyncio
async def test_phase3_diff_before_write_skips_noop_session_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expires = datetime(2026, 12, 5, 0, 0, 0, tzinfo=timezone.utc)
    session = {
        "session_id": "sess-1",
        "sandbox_id": "sb-1",
        "sandbox_backend": "opensandbox",
        "sandbox_expires_at": expires.isoformat(),
        "sandbox_resumed_at": None,
        "agent_id": "agent-1",
        "agent_version": 2,
        "session_kind": "agent_chat",
        "engine_kind": "claude_code",
        "engine_session_key": "eng-1",
        "runtime_unavailable": False,
        "last_error": None,
        "runtime_protocol_version": "1",
        "runtime_identity": {"kind": "claude_code", "key": "k1"},
        "assistant_workspace_id": "ws-1",
        "environment_name": "default",
        "user_id": "u1",
        "workspace_ref": {"kind": "agent", "agent_id": "agent-1"},
    }
    sessions = SimpleNamespace(
        update_session=AsyncMock(side_effect=AssertionError("no-op update_session forbidden")),
        compare_and_update_session=AsyncMock(
            side_effect=AssertionError("no-op CAS forbidden")
        ),
    )
    rm = RemoteAgentRuntimeManager.__new__(RemoteAgentRuntimeManager)
    rm._sessions_repo = sessions  # type: ignore[attr-defined]
    await rm.record_attached_runtime_identity(
        "sess-1",
        sandbox_id="sb-1",
        runtime_identity={"kind": "claude_code", "key": "k1"},
        session=session,
    )
    assert sessions.compare_and_update_session.await_count == 0

    ensured_rm = SimpleNamespace(
        get_runtime=lambda *_a, **_kw: None,
        plan_runtime_attach=lambda **_kw: SimpleNamespace(engine_kind="claude_code"),
        ensure_runtime_lightweight=AsyncMock(
            return_value=SimpleNamespace(
                engine_session_key="eng-1",
                sandbox_id="sb-1",
                sandbox_backend="opensandbox",
                expires_at=expires,
                protocol_version="1",
            )
        ),
    )
    ensured = runtime_ensure.RuntimeEnsure(
        runtime_manager=ensured_rm,  # type: ignore[arg-type]
        sessions_repo=sessions,  # type: ignore[arg-type]
        agent_config=SimpleNamespace(
            resolve_bound_session_harness=AsyncMock(
                return_value=SimpleNamespace(agent_id="agent-1", version=2)
            )
        ),
        sandbox_lifecycle_service=SimpleNamespace(),
    )
    monkeypatch.setattr(runtime_ensure, "require_environment_ownership", lambda _s: None)
    await ensured.ensure_runtime(session)
    assert sessions.update_session.await_count == 0

    asst_session = {
        **session,
        "session_kind": "assistant_chat",
        "workspace_ref": {"kind": "assistant", "assistant_id": "asst-1", "user_id": "u1"},
    }
    assistant_ws = SimpleNamespace(
        get_workspace=AsyncMock(
            return_value={
                "assistant_id": "asst-1",
                "user_id": "u1",
                "status": "READY",
                "current_sandbox_id": "sb-1",
                "sandbox_backend": "opensandbox",
                "sandbox_expires_at": expires.isoformat(),
                "current_workspace_id": "ws-1",
                "runtime_identity": {"kind": "claude_code", "key": "k1"},
            }
        )
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime_binding.resolve_assistant_workspace_binding",
        AsyncMock(
            return_value=SimpleNamespace(
                session_id="sess-1",
                routing_updates={"sandbox_id": "sb-1", "assistant_workspace_id": "ws-1"},
                can_dispatch=True,
                sandbox_id="sb-1",
                owner_runtime_identity={"kind": "claude_code", "key": "k1"},
                binding_state="ready",
                workspace_status="READY",
                reason_code=None,
                reason_message=None,
            )
        ),
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime_binding._assistant_binding_status_updates",
        lambda *_a: {},
    )
    updated_session, _binding = await reconcile_session_runtime_binding(
        session=asst_session,
        sessions_repo=sessions,
        assistant_workspace_service=assistant_ws,
        persist=True,
    )
    assert updated_session["sandbox_id"] == "sb-1"
    assert sessions.update_session.await_count == 0


@pytest.mark.asyncio
async def test_phase4_platform_mcp_service_caches_session_and_binding_per_call() -> None:
    session_row = {
        "session_id": "sess-1",
        "user_id": "u1",
        "agent_id": "agent-1",
        "workspace_ref": {"kind": "agent", "agent_id": "agent-1"},
    }
    binding_row = {"deployment_id": "sess-1", "session_id": "sess-1"}
    bindings = SimpleNamespace(get_binding=AsyncMock(return_value=binding_row))
    sessions = SimpleNamespace(get_session=AsyncMock(return_value=session_row))
    agent_cfg = SimpleNamespace(
        get_agent_access_doc=AsyncMock(return_value={"agent_id": "agent-1", "artifacts_enabled": True})
    )
    artifacts = SimpleNamespace()
    svc = platform_mcp_service.PlatformMCPService(
        sessions_repo=sessions,
        agent_config=agent_cfg,
        binding_repo=bindings,
        expose_port_service=SimpleNamespace(),
        artifact_service=artifacts,
        tool_cards=SimpleNamespace(),
    )
    reply = await svc.handle_jsonrpc(
        "sess-1",
        platform_mcp_service.ARTIFACTS_PLATFORM_SERVER,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "artifact_guide", "arguments": {}},
        },
    )
    assert reply is not None and "result" in reply
    assert bindings.get_binding.await_count <= 1
    assert sessions.get_session.await_count <= 1


@pytest.mark.asyncio
async def test_phase4_admin_batch_transcripts_skips_per_row_session_and_acl_checks() -> None:
    admin = AdminService.__new__(AdminService)
    admin._sessions_repo = SimpleNamespace(  # type: ignore[attr-defined]
        get_session=AsyncMock(side_effect=AssertionError("per-row get_session forbidden"))
    )
    admin._transcript_entries_repo = SimpleNamespace(  # type: ignore[attr-defined]
        list_scopes_by_platform_session=AsyncMock(
            return_value=[{"project_key": "pk", "session_id": "sdk-1", "subpath": ""}]
        ),
        load_entries=AsyncMock(return_value=[{"type": "user", "message": "hi"}]),
    )
    admin._assert_can_manage_session = AsyncMock(  # type: ignore[method-assign]
        side_effect=AssertionError("per-row ACL check forbidden")
    )

    async def _iter_rows(*_a: Any, **_kw: Any):
        yield {"session_id": "sess-1", "user_id": "u1", "agent_id": "agent-1"}

    admin.admin_iter_manageable_sessions = _iter_rows  # type: ignore[method-assign]
    out = [
        item
        async for item in admin.admin_iter_batch_transcript_files(
            UserContext(user_id="admin", roles=["admin"])
        )
    ]
    assert len(out) == 1
    assert admin._sessions_repo.get_session.await_count == 0  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_phase4_expiration_watcher_lease_renewal_runs_concurrently() -> None:
    workspaces = SimpleNamespace(
        list_lease_renewal_candidates=AsyncMock(
            return_value=[
                {"assistant_id": f"asst-{i}", "current_sandbox_id": f"sb-{i}"}
                for i in range(6)
            ]
        ),
        record_sandbox_lease=AsyncMock(),
    )

    # Every renewal waits until all six are in flight, so a serial loop never
    # gets past the first one; no wall-clock threshold to lose on a busy runner.
    in_flight = 0
    peak = 0
    all_in_flight = asyncio.Event()

    async def _renew_once_all_started(_sb: str, _horizon: int) -> datetime:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        if peak == 6:
            all_in_flight.set()
        try:
            await asyncio.wait_for(all_in_flight.wait(), timeout=5)
        finally:
            in_flight -= 1
        return datetime.now(timezone.utc) + timedelta(hours=1)

    runtime_manager = SimpleNamespace(
        renew_sandbox_by_id=AsyncMock(side_effect=_renew_once_all_started)
    )
    platform = SimpleNamespace(
        _assistant_workspace_service=workspaces,
        _runtime_manager=runtime_manager,
    )
    watcher = ExpirationWatcher(platform_service=platform)
    watcher._settings = lambda: SimpleNamespace(agent_sandbox_renew_ttl_seconds=3600)  # type: ignore[method-assign]
    summary = await watcher._keep_assistant_workspaces_leased()
    assert peak == 6
    assert summary["assistant_leases_renewed"] == 6


@pytest.mark.asyncio
async def test_followup_clear_claimed_slot_skips_db_for_conversation_box() -> None:
    agent_repo = SimpleNamespace(
        list_slots=AsyncMock(side_effect=AssertionError("list_slots forbidden")),
        remove_slot=AsyncMock(side_effect=AssertionError("remove_slot forbidden")),
    )
    await prepared_slots.clear_claimed_slot(
        agent_id="agent-1",
        slot_id="slot-1",
        agent_repo=agent_repo,
        prepared_manifest={
            "placement": "conversation_box",
            "state": "prepared",
            "claimed_session_id": None,
        },
    )
    assert agent_repo.list_slots.await_count == 0
    assert agent_repo.remove_slot.await_count == 0


@pytest.mark.asyncio
async def test_followup_run_session_preparation_skips_sync_for_uninitialized_warm_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator.runtime import preparation

    sync_mock = AsyncMock()
    monkeypatch.setattr(preparation, "synchronize_prepared_resources", sync_mock)
    monkeypatch.setattr(preparation, "get_underlying_sandbox", lambda s: s)
    monkeypatch.setattr(
        preparation,
        "runtime_preparation_provider",
        lambda: SimpleNamespace(
            prepare_session=AsyncMock(return_value=preparation.RuntimeMaterials())
        ),
    )
    monkeypatch.setattr(
        preparation,
        "get_engine_adapter",
        lambda _kind: SimpleNamespace(
            supports_session_mcp_activation=lambda: True,
            startup_environment_scope=lambda: "session",
        ),
    )
    template = SimpleNamespace(
        agent_id="agent-1",
        engine_kind="claude_code",
        version=1,
        skills=[],
        mcp_servers={},
        packages=[],
        runtime_preparation=preparation.RuntimePreparationPlan(),
    )
    session_row = {
        "session_id": "sess-1",
        "user_id": "u1",
        "agent_id": "agent-1",
        "session_kind": "agent_chat",
        "environment_name": "astrabox",
        "workspace_ref": {"kind": "agent", "agent_id": "agent-1"},
    }
    monkeypatch.setattr(preparation, "require_environment_ownership", lambda _s: None)

    result = await preparation._run_session_preparation(
        session_id="sess-1",
        user_id="u1",
        template=template,
        sandbox=SimpleNamespace(),
        sandbox_id="sb-1",
        runtime_identity={"agent_id": "agent-1"},
        model_access=SimpleNamespace(),
        model_credential="sk-test",
        runtime_env={},
        prepared_manifest={
            "placement": "conversation_box",
            "slot_id": "slot-1",
            "state": "prepared",
            "engine_initialized": False,
        },
        attach_mode=None,
        session=session_row,
    )
    assert result.cleared_prepared_manifest is True
    assert sync_mock.await_count == 0

    cold_result = await preparation._run_session_preparation(
        session_id="sess-1",
        user_id="u1",
        template=template,
        sandbox=SimpleNamespace(),
        sandbox_id="sb-1",
        runtime_identity={"agent_id": "agent-1"},
        model_access=SimpleNamespace(),
        model_credential="sk-test",
        runtime_env={},
        prepared_manifest=None,
        attach_mode=None,
        session=session_row,
    )
    assert cold_result.cleared_prepared_manifest is False
    assert sync_mock.await_count == 1


@pytest.mark.asyncio
async def test_followup_create_session_skips_sync_profile_and_startup_owner_cas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator import session_service
    from astrabox.core.service.orchestrator.session_lifecycle.service import (
        SessionLifecycleService,
    )

    spawned_bg: list[asyncio.Task[Any]] = []

    def _capture_bg(coro: Any, *, name: str = "") -> asyncio.Task[Any]:
        _ = name
        task = asyncio.create_task(coro)
        spawned_bg.append(task)
        return task

    upsert_mock = AsyncMock()
    monkeypatch.setattr(
        session_service,
        "UserProfileRepository",
        lambda: SimpleNamespace(upsert_if_absent=upsert_mock),
    )

    sess_svc = session_service.SessionService(
        sessions_repo=SimpleNamespace(),  # type: ignore[arg-type]
        agent_config=SimpleNamespace(),  # type: ignore[arg-type]
        runtime_manager=SimpleNamespace(resolve_template_model_name=lambda _t: "m1"),  # type: ignore[arg-type]
        ttl_seconds=3600,
        spawn_background_task=_capture_bg,
    )
    user = UserContext(user_id="u1", org_id="org-1", display_name="Alice")
    sess_svc.schedule_user_profile_record(user)
    sess_svc.schedule_user_profile_record(user)
    assert len(spawned_bg) == 1
    await asyncio.gather(*spawned_bg)
    assert upsert_mock.await_count == 1

    monkeypatch.setattr(
        "astrabox.core.service.environment_access.require_environment_access",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.session_lifecycle.service.require_environment_ownership",
        lambda _s: None,
    )

    recorded_owners: list[str | None] = []
    started_runs: list[tuple[str, str]] = []
    cas_mock = AsyncMock(return_value=False)

    async def _fake_create_record(
        _user: UserContext,
        *,
        session_id: str,
        runtime_recovery_owner: str | None = None,
        **_kw: Any,
    ) -> dict[str, Any]:
        recorded_owners.append(runtime_recovery_owner)
        return {
            "session_id": session_id,
            "user_id": "u1",
            "agent_id": "agent-1",
            "state": "CREATING",
            "sandbox_generation": "gen-1",
            "environment_name": "astrabox",
            "session_kind": "agent_chat",
            "engine_kind": "claude_code",
            "runtime_recovery_owner": runtime_recovery_owner,
        }

    fake_session_service = SimpleNamespace(
        schedule_user_profile_record=lambda _u: None,
        record_user_profile=AsyncMock(side_effect=AssertionError("sync profile write forbidden")),
        create_session_record=_fake_create_record,
    )
    fake_startup = SimpleNamespace(
        run=AsyncMock(
            side_effect=lambda **kw: started_runs.append((kw["session_id"], kw["owner"]))
        )
    )
    lifecycle = SessionLifecycleService.__new__(SessionLifecycleService)
    lifecycle._sessions = SimpleNamespace(  # type: ignore[attr-defined]
        compare_and_update_session=cas_mock,
        get_session_including_deleted=AsyncMock(return_value=None),
    )
    lifecycle._session_service = fake_session_service  # type: ignore[attr-defined]
    lifecycle._agent_config = SimpleNamespace(  # type: ignore[attr-defined]
        resolve_session_harness=AsyncMock(
            return_value=SimpleNamespace(agent_id="agent-1", version=1)
        )
    )
    lifecycle._startup = fake_startup  # type: ignore[attr-defined]
    lifecycle._spawn = lambda _name, _sid, work: started_runs.append(("spawned", _sid))  # type: ignore[method-assign]

    await lifecycle.create_session(
        user,
        session_kind="agent_chat",
        workspace_ref={"kind": "agent", "agent_id": "agent-1"},
        agent_id="agent-1",
    )
    assert len(recorded_owners) == 1 and recorded_owners[0]
    assert cas_mock.await_count == 0
    assert len(started_runs) == 1

    # Race loser under idempotency key receives existing owner and falls back to _start CAS.
    async def _losing_create_record(
        _user: UserContext,
        *,
        session_id: str,
        runtime_recovery_owner: str | None = None,
        **_kw: Any,
    ) -> dict[str, Any]:
        _ = runtime_recovery_owner
        return {
            "session_id": session_id,
            "user_id": "u1",
            "agent_id": "agent-1",
            "state": "CREATING",
            "sandbox_generation": "gen-1",
            "environment_name": "astrabox",
            "session_kind": "agent_chat",
            "engine_kind": "claude_code",
            "runtime_recovery_owner": "other-owner",
        }

    fake_session_service.create_session_record = _losing_create_record
    started_runs.clear()
    await lifecycle.create_session(
        user,
        session_kind="agent_chat",
        workspace_ref={"kind": "agent", "agent_id": "agent-1"},
        agent_id="agent-1",
        idempotency_key="idem-1",
    )
    assert cas_mock.await_count == 1
    assert started_runs == []
