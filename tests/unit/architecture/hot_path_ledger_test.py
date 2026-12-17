"""Round 2 end-to-end DB, lock, and RPC ledger budget tests across all refactored paths."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from astrabox.common.utils.user_context import UserContext
from astrabox.core.service import environment_access
from astrabox.core.service.artifacts.service import ArtifactService, ArtifactViewer
from astrabox.core.service.orchestrator.agent import agent_a2a_service
from astrabox.core.service.orchestrator.agent.agent_a2a_service import AgentA2AService
from astrabox.core.service.orchestrator.deployment_service import DeploymentService
from astrabox.core.service.orchestrator.expiration_watcher import ExpirationWatcher
from astrabox.core.service.orchestrator.platform_service import AgentPlatformService
from astrabox.core.service.orchestrator.session_file_service import SessionFileService
from astrabox.core.service.orchestrator.session_runtime.feed import SessionFeed
from astrabox.core.service.orchestrator.session_runtime.service import SessionRuntimeService
from astrabox.core.service.orchestrator.session_runtime.views import SessionReads
from astrabox.seams.sandbox_data import SandboxEntry
from astrabox.seams.scheduler import RunInvocation, RunRecord


@pytest.mark.asyncio
async def test_ledger_warm_claim_ready_pokes_reader_and_skips_redundant_reads() -> None:
    """SessionFeed.poke_reader wakes same-replica waiters without extra poll delay."""
    feed = SessionFeed()
    poked: list[tuple[str, int]] = []
    with feed.subscribe("sess-wc-1") as sub:
        feed.poke_reader("sess-wc-1")
        notice = await asyncio.wait_for(sub.get(), timeout=0.5)
        poked.append((notice.kind, notice.seq))  # type: ignore[union-attr]
    assert poked == [("reader", 0)]


@pytest.mark.asyncio
async def test_ledger_get_session_uses_list_bootstrap_and_single_snapshot() -> None:
    """GET /sessions/{id} uses activity_snapshot (1 call) and 0 extra agent queries."""
    user = UserContext(user_id="user-1", roles=())
    session_row = {
        "session_id": "sess-read-1",
        "user_id": "user-1",
        "agent_id": "agent-1",
        "session_kind": "agent_chat",
        "engine_kind": "claude_code",
        "state": "READY",
        "runtime_status": "idle",
        "runtime_background_tasks": [],
        "created_at": "2026-12-04T00:00:00+00:00",
        "updated_at": "2026-12-04T00:00:00+00:00",
        "last_user_activity_at": "2026-12-04T00:00:00+00:00",
        "workspace_ref": {"kind": "agent", "agent_id": "agent-1"},
        "agent_terminal_panel": True,
        "agent_diff_panel": False,
        "engine_capabilities": {},
        "terminal_cwd": "/workspace",
    }
    repo = SimpleNamespace(
        activity_snapshot=AsyncMock(
            return_value=(
                42,
                {
                    "open_responses": [],
                    "last_response": None,
                    "open_interactions": [],
                    "held_inputs": [],
                },
            )
        ),
        resume_point=AsyncMock(side_effect=AssertionError("resume_point must not run")),
        activity=AsyncMock(side_effect=AssertionError("activity must not run")),
    )
    sessions_repo = SimpleNamespace(
        get_owned_session=AsyncMock(return_value=session_row),
    )
    runtime_svc = SessionRuntimeService(
        sessions=sessions_repo,  # type: ignore[arg-type]
        repo=repo,  # type: ignore[arg-type]
        feed=SessionFeed(),
        host=SimpleNamespace(),  # type: ignore[arg-type]
        folds=SimpleNamespace(),  # type: ignore[arg-type]
    )
    reads = SessionReads(
        sessions=sessions_repo,  # type: ignore[arg-type]
        facts=repo,  # type: ignore[arg-type]
        reads=SimpleNamespace(),  # type: ignore[arg-type]
        folds=SimpleNamespace(),  # type: ignore[arg-type]
        runtime=runtime_svc,
        summaries=SimpleNamespace(),  # type: ignore[arg-type]
    )
    platform = AgentPlatformService.__new__(AgentPlatformService)
    platform.session_reads = reads
    platform.terminal = SimpleNamespace(directory=AsyncMock(return_value="/workspace"))  # type: ignore[assignment]
    platform._agent_config = SimpleNamespace(
        resolve_agent_harness=AsyncMock(side_effect=AssertionError("agent query must not run"))
    )
    platform.ensure_bootstrap = AsyncMock(  # type: ignore[method-assign]
        side_effect=AssertionError("full ensure_bootstrap must not block get_session")
    )
    platform._ensure_session_list_bootstrap = AsyncMock()  # type: ignore[method-assign]

    rendered = await platform.get_session(user, "sess-read-1")
    assert rendered["output_seq"] == 42
    assert rendered["workspace_panels"] == {"terminal": True, "diff": False}
    assert sessions_repo.get_owned_session.await_count == 1
    assert repo.activity_snapshot.await_count == 1
    assert platform.terminal.directory.await_count == 1
    assert platform._ensure_session_list_bootstrap.await_count == 1


@pytest.mark.asyncio
async def test_ledger_files_list_skips_duplicate_session_lookup() -> None:
    """POST /files/list reuses prefetched session when resolving session cwd/root."""
    user = UserContext(user_id="user-1", roles=())
    session_row = {
        "session_id": "sess-files-1",
        "user_id": "user-1",
        "session_kind": "agent_chat",
        "engine_kind": "claude_code",
        "sandbox_id": "sb-1",
        "terminal_cwd": "/workspace",
        "runtime_identity": {
            "file_root_dir": "/workspace",
            "workspace_dir": "/workspace",
            "linux_user": "astrabox",
            "home_dir": "/home/astrabox",
            "sandbox_tenancy": "conversation",
        },
        "workspace_ref": {"kind": "agent", "agent_id": "agent-1"},
    }
    sessions_repo = SimpleNamespace(
        get_owned_session=AsyncMock(return_value=session_row),
        get_session=AsyncMock(side_effect=AssertionError("duplicate get_session must not run")),
    )
    root_entry = SandboxEntry(
        path="/workspace",
        kind="directory",
        size=0,
        mode=0o755,
        owner="root",
        group="root",
        modified_at=datetime.now(timezone.utc),
    )
    file_entry = SandboxEntry(
        path="/workspace/hello.txt",
        kind="file",
        size=12,
        mode=0o644,
        owner="root",
        group="root",
        modified_at=datetime.now(timezone.utc),
    )
    filesystem = SimpleNamespace(
        stat=AsyncMock(return_value={"/workspace": root_entry}),
        list_directory=AsyncMock(return_value=[file_entry]),
    )
    sandbox = SimpleNamespace(files=filesystem, close=AsyncMock())
    runtime_manager = SimpleNamespace(
        connect_sandbox_only=AsyncMock(return_value=sandbox),
        get_runtime=Mock(return_value=None),
        resolve_session_terminal_cwd=Mock(return_value="/workspace"),
    )
    svc = SessionFileService(
        sessions_repo=sessions_repo,
        agent_repo=SimpleNamespace(),
        runtime_manager=runtime_manager,
    )
    listed = await svc.list_entries(user, "sess-files-1", path="/workspace")
    assert len(listed["entries"]) == 1
    assert sessions_repo.get_owned_session.await_count == 1
    assert sandbox.close.await_count == 1


@pytest.mark.asyncio
async def test_ledger_a2a_list_tasks_batches_sessions_inputs_and_responses() -> None:
    """A2A ListTasks fetches inputs and responses in 1 batch pair and deduplicates sessions."""
    user = UserContext(user_id="user-1", roles=())
    rows = [
        {
            "reference_id": f"task-{i}",
            "input_id": f"in-{i}",
            "session_id": f"sess-{i % 2}",
            "context_id": f"ctx-{i % 2}",
            "message_id": f"msg-{i}",
            "created_at": "2026-12-04T00:00:00+00:00",
        }
        for i in range(6)
    ]
    refs = SimpleNamespace(
        list_tasks=AsyncMock(return_value=rows),
        count_tasks=AsyncMock(return_value=6),
    )
    sessions = SimpleNamespace(
        get_owned_session=AsyncMock(
            side_effect=lambda sid, _uid: {
                "session_id": sid,
                "agent_id": "agent-1",
                "session_kind": "agent_chat",
            }
        )
    )
    inputs_map = {
        (f"sess-{i % 2}", f"in-{i}"): {
            "input_id": f"in-{i}",
            "response_id": f"resp-{i}",
            "created_at": "2026-12-04T00:00:00+00:00",
            "state": "admitted",
            "content": "hi",
        }
        for i in range(6)
    }
    responses_map = {
        (f"sess-{i % 2}", f"in-{i}"): {
            "response_id": f"resp-{i}",
            "status": "ended",
            "outcome": "completed",
            "ended_at": "2026-12-04T00:00:01+00:00",
        }
        for i in range(6)
    }
    facts = SimpleNamespace(
        get_inputs_by_ids=AsyncMock(return_value=inputs_map),
        responses_by_input_ids=AsyncMock(return_value=responses_map),
        output_for_responses=AsyncMock(return_value=[]),
        approval_answers=AsyncMock(return_value=[]),
        open_interactions_for_response=AsyncMock(return_value=[]),
    )
    agent_service = SimpleNamespace(
        _platform=SimpleNamespace(),
        _agent_repo=SimpleNamespace(
            get_agent=AsyncMock(
                return_value={
                    "agent_id": "agent-1",
                    "deleted": False,
                    "visibility": "public",
                    "owner_id": "user-1",
                }
            )
        ),
    )
    svc = AgentA2AService.__new__(AgentA2AService)
    svc._agents = agent_service
    svc._platform = agent_service._platform
    svc._references = refs  # type: ignore[assignment]
    svc._sessions = sessions  # type: ignore[assignment]
    svc._facts = facts  # type: ignore[assignment]

    params = agent_a2a_service.a2a.ListTasksRequest(page_size=10, include_artifacts=True)
    resp = await svc.list(user, "agent-1", params)
    assert len(resp.tasks) == 6
    assert all(t.status.state == agent_a2a_service.a2a.TASK_STATE_COMPLETED for t in resp.tasks)
    assert sessions.get_owned_session.await_count == 2
    assert facts.get_inputs_by_ids.await_count == 1
    assert facts.responses_by_input_ids.await_count == 1
    assert facts.output_for_responses.await_count == 2


@pytest.mark.asyncio
async def test_ledger_deployment_list_runs_batches_2n_to_2() -> None:
    """Deployment list_runs resolves N runs using 2 batch DB calls instead of 2N."""
    records = [
        RunRecord(
            invocation=RunInvocation(
                run_id=f"run-{i}",
                deployment_id="dep-1",
                environment_name="default",
                trigger="schedule",
                payload={"input_text": "hello"},
            ),
            state="dispatched",
            created_at=datetime(2026, 12, 4, tzinfo=timezone.utc),
            session_id="sess-1",
            input_id=f"in-{i}",
        )
        for i in range(10)
    ]
    facts = SimpleNamespace(
        get_inputs_by_ids=AsyncMock(
            return_value={
                ("sess-1", f"in-{i}"): {"input_id": f"in-{i}", "state": "admitted"}
                for i in range(10)
            }
        ),
        responses_by_input_ids=AsyncMock(
            return_value={
                ("sess-1", f"in-{i}"): {"response_id": f"resp-{i}", "status": "ended"}
                for i in range(10)
            }
        ),
        get_input=AsyncMock(side_effect=AssertionError("per-run get_input must not run")),
        response_for_input=AsyncMock(
            side_effect=AssertionError("per-run response_for_input must not run")
        ),
    )
    svc = DeploymentService.__new__(DeploymentService)
    svc._deployment_repo = SimpleNamespace()  # type: ignore[assignment]
    svc._facts = facts  # type: ignore[assignment]
    svc._require_schedule = Mock()  # type: ignore[method-assign]
    svc._require_scheduler = Mock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(list_runs=AsyncMock(return_value=records))
    )
    svc._get_for_deployment = AsyncMock(  # type: ignore[method-assign]
        return_value={"deployment_id": "dep-1", "environment_name": "default", "scene": "schedule"}
    )
    rendered = await svc.list_runs_for_deployment("dep-1", limit=10)
    assert len(rendered) == 10
    assert facts.get_inputs_by_ids.await_count == 1
    assert facts.responses_by_input_ids.await_count == 1


@pytest.mark.asyncio
async def test_ledger_artifact_room_write_schedules_off_path_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated room_write calls throttle expiry into a background task without blocking writes."""
    prune_calls = 0

    async def fake_prune(**_kwargs: Any) -> int:
        nonlocal prune_calls
        prune_calls += 1
        return 0

    class FakeTxConn:
        pass

    async def fake_transaction(work: Any) -> Any:
        return await work(FakeTxConn())

    from astrabox.core.service.artifacts import service as art_mod

    monkeypatch.setattr(art_mod, "transaction", fake_transaction)
    svc = ArtifactService(
        records=SimpleNamespace(save=AsyncMock()),
        versions=SimpleNamespace(),
        data=SimpleNamespace(),
        events=SimpleNamespace(prune=fake_prune, append=AsyncMock(return_value=1)),
        viewers=SimpleNamespace(),
        budgets=SimpleNamespace(
            take_room_token=AsyncMock(return_value=True),
            prune_room_tokens=AsyncMock(return_value=0),
        ),
    )
    version = {
        "version": 1,
        "manifest": {"room": {"topics": {"chat": "view"}}},
        "content": {},
    }
    record = {
        "artifact_id": "art-1",
        "owner_id": "user-1",
        "current_version": 1,
        "manifest": version["manifest"],
        "share": {"enabled": False, "version": None, "access": "view", "audience": "signed_in"},
        "event_seq": 0,
    }
    viewer = ArtifactViewer(
        artifact_id="art-1",
        user=UserContext(user_id="user-1", roles=()),
        level="owner",
        id="v-1",
        guest=False,
    )
    svc.refresh = AsyncMock(return_value=(viewer, record, version))  # type: ignore[method-assign]
    svc._save = AsyncMock()  # type: ignore[method-assign]
    svc._wake = AsyncMock()  # type: ignore[method-assign]

    for _ in range(5):
        res = await svc.room_write(viewer, "main", topic="chat", data={"ok": True})
        assert "seq" in res
    await asyncio.gather(*list(svc._background_tasks), return_exceptions=True)
    # 5 writes within <30s trigger at most 1 background expiry pass.
    assert prune_calls == 1


@pytest.mark.asyncio
async def test_ledger_expiration_watcher_shares_inventory_per_backend_per_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ExpirationWatcher.scan_once lists sandboxes at most once per backend across 3 sweeps."""
    from astrabox.core.service.orchestrator.runtime import sandbox_quota
    from astrabox.seams import sandbox as sandbox_mod

    list_calls = 0

    class FakeProvider:
        name = "fake"
        supports_inventory_listing = True

        def paused_box_releases_resources(self) -> bool:
            return True

        def owns_unclaimed_sandbox(self, _d: Any) -> bool:
            return False

        def created_with_current_network_wiring(self, _d: Any) -> bool:
            return True

        async def list_sandboxes(self, **_kwargs: Any) -> Any:
            nonlocal list_calls
            list_calls += 1
            return SimpleNamespace(items=[], has_next_page=False)

    fake_provider = FakeProvider()
    monkeypatch.setattr(sandbox_mod, "enabled_sandbox_names", lambda: ("fake",))
    monkeypatch.setattr(sandbox_mod, "sandbox_for_name", lambda _name: fake_provider)
    monkeypatch.setattr(sandbox_mod, "sandbox_installation_id", AsyncMock(return_value="inst-1"))
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime_manager._this_environment_names_boxes",
        AsyncMock(return_value={}),
    )
    monkeypatch.setattr(
        "astrabox.persistence.repository.agent_repository.AgentRepository.list_client_pool_names",
        AsyncMock(return_value=()),
    )
    monkeypatch.setattr(
        sandbox_quota,
        "_repo",
        lambda: SimpleNamespace(
            clock=AsyncMock(return_value=datetime.now(timezone.utc)),
            fold_inventory=AsyncMock(return_value=0),
        ),
    )

    class _FakeRuntimeMgr:
        async def reconcile_startup_allocations(self, **_kw: Any) -> dict[str, int]:
            return {}

        async def reap_abandoned_agent_boxes(self) -> dict[str, int]:
            return {}

        async def keep_prewarmed_agents_ready(self) -> dict[str, int]:
            return {}

        def live_runtimes(self) -> list[Any]:
            return []

        async def retire_sandboxes_with_stale_network_wiring(self, **kw: Any) -> dict[str, int]:
            from astrabox.core.service.orchestrator.runtime_manager import RemoteAgentRuntimeManager
            return await RemoteAgentRuntimeManager.retire_sandboxes_with_stale_network_wiring(
                self, **kw  # type: ignore[arg-type]
            )

        async def reap_ownerless_sandboxes(self, **kw: Any) -> dict[str, int]:
            from astrabox.core.service.orchestrator.runtime_manager import RemoteAgentRuntimeManager
            return await RemoteAgentRuntimeManager.reap_ownerless_sandboxes(
                self, **kw  # type: ignore[arg-type]
            )

    platform = SimpleNamespace(
        _runtime_manager=_FakeRuntimeMgr(),
        _session_lifecycle=SimpleNamespace(converge_abandoned_startup=AsyncMock()),
        _sandbox_lifecycle_service=SimpleNamespace(
            list_dead_sandbox_probe_candidates=AsyncMock(return_value={})
        ),
        _sessions_repo=SimpleNamespace(list_idle_reclaim_candidates=AsyncMock(return_value=[])),
        _assistant_workspace_service=SimpleNamespace(
            list_lease_renewal_candidates=AsyncMock(return_value=[]),
            list_heal_candidates=AsyncMock(return_value=[]),
        ),
    )
    watcher = ExpirationWatcher(platform_service=platform)
    watcher._settings = lambda: SimpleNamespace(  # type: ignore[method-assign]
        expiration_sweep_interval_seconds=60.0,
        agent_sandbox_renew_ttl_seconds=0,
        sandbox_parked_retention_seconds=600,
        agent_idle_hibernate_seconds=0,
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.mounts.reconcile_workspace_mounts",
        AsyncMock(return_value={}),
    )
    monkeypatch.setattr(
        "astrabox.persistence.repository.runtime_error_repository.RuntimeErrorRepository.delete_expired",
        AsyncMock(return_value=0),
    )

    await watcher.scan_once()
    assert list_calls == 1


@pytest.mark.asyncio
async def test_ledger_environment_access_cache_elides_repeated_db_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated require_environment_access hits TTL membership and request scope caches."""
    from astrabox.providers import environment_entry

    has_member_mock = AsyncMock(return_value=True)
    monkeypatch.setattr(
        environment_entry.EnvironmentRepository,
        "has_member",
        has_member_mock,
    )
    monkeypatch.setattr(
        environment_access,
        "get_persistence",
        lambda: SimpleNamespace(environment_name="default"),
    )
    monkeypatch.setattr(
        environment_entry,
        "configured_environment_entry_policy_name",
        lambda: "members",
    )
    environment_entry.configured_environment_entry_policy.cache_clear()
    environment_entry.invalidate_environment_entry_cache()
    user = UserContext(user_id="user-cache", roles=())
    try:
        for _ in range(5):
            await environment_access.require_environment_access(user, operation="read")
        assert has_member_mock.await_count == 1
        with environment_access.environment_access_scope():
            for _ in range(3):
                await environment_access.require_environment_access(user, operation="write")
        assert has_member_mock.await_count == 1
    finally:
        environment_entry.invalidate_environment_entry_cache()
        environment_entry.configured_environment_entry_policy.cache_clear()
