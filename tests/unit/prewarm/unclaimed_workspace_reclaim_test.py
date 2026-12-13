"""Unit tests for warm-pool unclaimed workspace lifecycle tracking and reclamation."""

from __future__ import annotations

import asyncio
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.schema import CreateTable

from astrabox.core.service.orchestrator.agent import client_pool
from astrabox.core.service.orchestrator.engine import provisioning
from astrabox.core.service.orchestrator.runtime.storage import mounts
from astrabox.core.service.orchestrator.runtime.storage.reclaim import (
    reclaim_live_sandbox_workspace,
    reconcile_unclaimed_workspaces,
)
from astrabox.persistence.sql.models.sandboxes import PreparedWorkspace
from astrabox.providers.open_sandbox.agent_pool import OpenSandboxClientPoolRegistry
from astrabox.seams.sandbox import (
    SANDBOX_LIFECYCLE_PROBE_NOT_FOUND,
    SANDBOX_LIFECYCLE_PROBE_OK,
    SandboxClientPoolMember,
    SandboxClientPoolReadiness,
    SandboxClientPoolSpec,
    SandboxLifecycleProbeResult,
)
from astrabox.seams.sandbox_disposal import SandboxDestruction
from astrabox.seams.storage import StorageProvider, WorkspaceReclaimRequest


class _InMemoryPreparedWorkspaceRepo:
    """In-memory state machine mirroring PreparedWorkspaceRepository semantics."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.owned_workspaces: set[str] = set()
        self.attempts_before_success = 0

    async def register_provisioning(
        self,
        *,
        workspace_id: str,
        pool_name: str,
        sandbox_backend: str,
        storage_provider: str,
        slot_id: str,
        assignment_id: str,
        storage_subpaths: list[str] | tuple[str, ...],
        box_paths: list[str] | tuple[str, ...],
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        row = self.rows.setdefault(
            workspace_id,
            {
                "workspace_id": workspace_id,
                "environment_name": "test",
                "pool_name": pool_name,
                "sandbox_backend": sandbox_backend,
                "storage_provider": storage_provider,
                "slot_id": slot_id,
                "assignment_id": assignment_id,
                "sandbox_id": None,
                "storage_subpaths": list(storage_subpaths),
                "box_paths": list(box_paths),
                "state": "provisioning",
                "claimed_session_id": None,
                "claimed_at": None,
                "reclaim_owner": None,
                "reclaim_lease_expires_at": None,
                "reclaim_attempts": 0,
                "next_reclaim_at": None,
                "reclaimed_at": None,
                "last_error": None,
                "created_at": now.isoformat(),
                "updated_at": now.isoformat(),
                "_created_dt": now,
                "_next_reclaim_dt": None,
                "_lease_dt": None,
            },
        )
        return dict(row)

    async def attach_sandbox(self, workspace_id: str, *, sandbox_id: str) -> bool:
        row = self.rows.get(workspace_id)
        if row is None or row["state"] not in {"provisioning", "ready"}:
            return False
        row["sandbox_id"] = sandbox_id
        return True

    async def mark_ready(self, workspace_id: str, *, sandbox_id: str | None = None) -> bool:
        row = self.rows.get(workspace_id)
        if row is None or row["state"] != "provisioning":
            return False
        row["state"] = "ready"
        if sandbox_id:
            row["sandbox_id"] = sandbox_id
        return True

    async def claim_workspace(self, workspace_id: str, *, session_id: str) -> str:
        row = self.rows.get(workspace_id)
        if row is None:
            return "missing"
        if row["state"] in {"provisioning", "ready"} or (
            row["state"] == "claimed" and row["claimed_session_id"] == session_id
        ):
            row["state"] = "claimed"
            row["claimed_session_id"] = session_id
            row["claimed_at"] = row["claimed_at"] or datetime.now(timezone.utc).isoformat()
            row["reclaim_owner"] = None
            row["reclaim_lease_expires_at"] = None
            return "claimed"
        return "conflict"

    async def begin_reclaim(
        self,
        *,
        workspace_id: str | None = None,
        sandbox_backend: str | None = None,
        sandbox_id: str | None = None,
        owner: str,
        lease_seconds: float = 120.0,
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc)
        target = self.rows.get(workspace_id) if workspace_id else None
        if target is None and sandbox_backend and sandbox_id:
            for candidate in self.rows.values():
                if (
                    candidate["sandbox_backend"] == sandbox_backend
                    and candidate["sandbox_id"] == sandbox_id
                    and candidate["state"] != "claimed"
                    and candidate["state"] != "reclaimed"
                ):
                    target = candidate
                    break
        if target is None:
            return None
        lease_dt = target.get("_lease_dt")
        eligible = target["state"] in {"provisioning", "ready", "pending_reclaim"} or (
            target["state"] == "reclaiming" and (lease_dt is None or lease_dt < now)
        )
        if not eligible:
            return None
        target["state"] = "reclaiming"
        target["reclaim_owner"] = owner
        target["_lease_dt"] = now + timedelta(seconds=lease_seconds)
        target["reclaim_lease_expires_at"] = target["_lease_dt"].isoformat()
        target["reclaim_attempts"] = int(target["reclaim_attempts"]) + 1
        return dict(target)

    async def mark_reclaimed(self, workspace_id: str, *, owner: str) -> bool:
        row = self.rows.get(workspace_id)
        if row is None or row["state"] != "reclaiming" or row["reclaim_owner"] != owner:
            return False
        row["state"] = "reclaimed"
        row["reclaimed_at"] = datetime.now(timezone.utc).isoformat()
        row["reclaim_owner"] = None
        row["_lease_dt"] = None
        row["reclaim_lease_expires_at"] = None
        row["last_error"] = None
        return True

    async def mark_pending_reclaim(
        self,
        workspace_id: str,
        *,
        owner: str | None = None,
        error: str | None = None,
        retry_after_seconds: float = 60.0,
        clear_sandbox_id: bool = False,
    ) -> bool:
        row = self.rows.get(workspace_id)
        if row is None:
            return False
        if owner is not None:
            if row["state"] != "reclaiming" or row["reclaim_owner"] != owner:
                return False
        elif row["state"] not in {"provisioning", "ready"}:
            return False
        row["state"] = "pending_reclaim"
        row["reclaim_owner"] = None
        row["_lease_dt"] = None
        row["reclaim_lease_expires_at"] = None
        row["_next_reclaim_dt"] = datetime.now(timezone.utc) + timedelta(
            seconds=retry_after_seconds
        )
        row["next_reclaim_at"] = row["_next_reclaim_dt"].isoformat()
        row["last_error"] = error
        if clear_sandbox_id:
            row["sandbox_id"] = None
        return True

    async def mark_pool_pending_reclaim(self, pool_name: str, *, sandbox_backend: str) -> int:
        count = 0
        now = datetime.now(timezone.utc)
        for row in self.rows.values():
            if (
                row["pool_name"] == pool_name
                and row["sandbox_backend"] == sandbox_backend
                and row["state"] in {"provisioning", "ready"}
            ):
                row["state"] = "pending_reclaim"
                row["_next_reclaim_dt"] = now
                row["next_reclaim_at"] = now.isoformat()
                count += 1
        return count

    async def list_reclaimable(
        self,
        *,
        stale_provisioning_before: datetime,
        stale_ready_before: datetime,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        out: list[dict[str, Any]] = []
        for row in self.rows.values():
            st = row["state"]
            if st == "pending_reclaim" and (
                row["_next_reclaim_dt"] is None or row["_next_reclaim_dt"] <= now
            ):
                out.append(dict(row))
            elif st == "reclaiming" and (row["_lease_dt"] is None or row["_lease_dt"] < now):
                out.append(dict(row))
            elif st == "provisioning" and row["_created_dt"] < stale_provisioning_before:
                out.append(dict(row))
            elif st == "ready" and row["_created_dt"] < stale_ready_before:
                out.append(dict(row))
        return out[:limit]

    async def is_workspace_owned_by_any_subject(self, workspace_id: str) -> bool:
        return workspace_id in self.owned_workspaces


class _LocalShellSandbox:
    """Executes real commands locally so the live cleanup script runs against real files."""

    def __init__(self, sandbox_id: str, metadata: dict[str, str] | None = None) -> None:
        self.id = sandbox_id
        self.sandbox_id = sandbox_id
        self.metadata = dict(metadata or {})
        self.commands = self

    async def run(self, command: str, **_kwargs: Any) -> SimpleNamespace:
        proc = subprocess.run(
            ["bash", "-c", command],
            check=False,
            capture_output=True,
            text=True,
        )
        return SimpleNamespace(
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )


def _settings(**overrides: Any) -> SimpleNamespace:
    values = {
        "agent_prewarm_redis_url": "redis://redis.test:6379/0",
        "sandbox_openapi_base_url": "https://sandbox.test",
        "sandbox_openapi_api_key": "test-key",
        "sandbox_openapi_use_server_proxy": False,
        "sandbox_credential_vault_enabled": False,
        "sandbox_ready_timeout_seconds": 30,
        "sandbox_request_timeout_seconds": 15,
        "sandbox_lease_seconds": 3600,
        "sandbox_workspace_volume": "astrabox-workspaces",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


async def test_live_reclaim_empties_dotfiles_nested_dirs_and_preserves_symlink_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live cleanup empties the workspace mount dir without deleting the mountpoint or symlink targets."""
    ws_dir = tmp_path / "mounted_ws"
    ws_dir.mkdir()
    (ws_dir / ".git").mkdir()
    (ws_dir / ".git" / "config").write_text("repo")
    (ws_dir / "nested").mkdir()
    (ws_dir / "nested" / "file.txt").write_text("hello")
    outside_target = tmp_path / "outside_secret.txt"
    outside_target.write_text("keep-me")
    os.symlink(outside_target, ws_dir / "link_out")

    repo = _InMemoryPreparedWorkspaceRepo()
    await repo.register_provisioning(
        workspace_id="ws-live-1",
        pool_name="pool-1",
        sandbox_backend="open_sandbox",
        storage_provider="mounted_volume",
        slot_id="slot-1",
        assignment_id="assign-1",
        storage_subpaths=["workspaces/ws-live-1/workspace"],
        box_paths=[str(ws_dir)],
    )
    await repo.attach_sandbox("ws-live-1", sandbox_id="sbx-live-1")
    await repo.mark_ready("ws-live-1")

    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.reclaim.PreparedWorkspaceRepository",
        lambda: repo,
    )
    sandbox = _LocalShellSandbox("sbx-live-1")
    backend = SimpleNamespace(name="open_sandbox", connect=AsyncMock(return_value=sandbox))

    reclaimed = await reclaim_live_sandbox_workspace(backend=backend, sandbox_id="sbx-live-1")

    assert reclaimed is True
    assert ws_dir.is_dir()
    assert list(ws_dir.iterdir()) == []
    assert outside_target.read_text() == "keep-me"
    assert repo.rows["ws-live-1"]["state"] == "reclaimed"


async def test_opensandbox_registry_hooks_min_ttl_and_discarder_before_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSandbox registry passes acquire_min_remaining_ttl and runs discarder before kill on all paths."""
    events: list[str] = []
    captured_pool_kwargs: dict[str, Any] = {}

    class _FakeSdkSandbox:
        def __init__(self, sandbox_id: str) -> None:
            self.id = sandbox_id

        async def kill(self) -> None:
            events.append(f"sdk_kill:{self.id}")

    class _FakePool:
        def __init__(self, **kwargs: Any) -> None:
            captured_pool_kwargs.update(kwargs)

        async def start(self) -> None:
            return None

        async def shutdown(self, graceful: bool = True) -> None:
            return None

    class _FakeSdkManager:
        async def kill_sandbox(self, sandbox_id: str) -> None:
            events.append(f"mgr_kill:{sandbox_id}")

    class _FakePoolManager:
        def __init__(self, **kwargs: Any) -> None:
            self.factory = kwargs["sandbox_manager_factory"]

        async def destroy(self, pool_name: str, options: Any = None) -> Any:
            mgr = await self.factory(None)
            await mgr.kill_sandbox("sbx-retired")
            return SimpleNamespace(drained_idle_count=1, killed_idle_count=1)

    monkeypatch.setattr(
        "astrabox.providers.open_sandbox.agent_pool.load_astrabox_settings",
        lambda: _settings(),
    )
    monkeypatch.setattr(
        "astrabox.providers.open_sandbox._config.resolve_api_key",
        lambda _settings: "test-key",
    )
    monkeypatch.setattr(
        "astrabox.providers.open_sandbox.agent_pool.SandboxManager.create",
        AsyncMock(return_value=_FakeSdkManager()),
    )
    monkeypatch.setattr(
        "astrabox.providers.open_sandbox.agent_pool.SandboxPoolManagerAsync",
        _FakePoolManager,
    )

    registry = OpenSandboxClientPoolRegistry(
        state_store=object(),
        pool_factory=_FakePool,
    )
    spec = SandboxClientPoolSpec(
        pool_name="pool-ttl-test",
        creation_image="img:test",
        max_idle=1,
        idle_timeout_seconds=3600,
        preparation_timeout_seconds=600,
        acquire_min_remaining_ttl_seconds=120,
    )

    async def creator(_member: SandboxClientPoolMember) -> Any:
        from astrabox.providers.open_sandbox.sandbox import OpenSandboxHandle

        return OpenSandboxHandle(_FakeSdkSandbox("sbx-warmup"))  # type: ignore[arg-type]

    async def preparer(_handle: Any) -> None:
        return None

    async def discarder(sandbox_id: str) -> None:
        events.append(f"discard:{sandbox_id}")

    await registry.ensure(spec, creator=creator, preparer=preparer, discarder=discarder)
    assert captured_pool_kwargs["acquire_min_remaining_ttl"] == timedelta(seconds=120)

    # Idle/shrink discard via sandbox_manager_factory
    mgr = await captured_pool_kwargs["sandbox_manager_factory"](None)
    await mgr.kill_sandbox("sbx-idle")
    assert events == ["discard:sbx-idle", "mgr_kill:sbx-idle"]

    # Uncommitted warmup cleanup via wrapped sdk_sandbox.kill()
    events.clear()
    sdk_sbx = await captured_pool_kwargs["sandbox_creator"](None)
    await sdk_sbx.kill()
    assert events == ["discard:sbx-warmup", "sdk_kill:sbx-warmup"]

    # Retirement discard via SandboxPoolManagerAsync
    events.clear()
    await registry.retire(spec.pool_name)
    assert events == ["discard:sbx-retired", "mgr_kill:sbx-retired"]


async def test_path_b_prepare_failure_cleans_workspace_and_marks_reclaimed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Path B: clone_default_repo / prepare_member failure reclaims the mounted workspace."""
    from astrabox.core.service.orchestrator.agent import prepared_slots
    from astrabox.core.service.orchestrator.engine import provisioning as prov_mod
    from astrabox.core.service.orchestrator.runtime import storage
    from astrabox.core.service.orchestrator.workspace import deployment_conversation

    ws_dir = tmp_path / "prep_fail_ws"
    ws_dir.mkdir()
    (ws_dir / "cloned_file.py").write_text("partial clone")

    repo = _InMemoryPreparedWorkspaceRepo()
    monkeypatch.setattr(
        "astrabox.persistence.repository.prepared_workspace_repository.PreparedWorkspaceRepository",
        lambda: repo,
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.reclaim.PreparedWorkspaceRepository",
        lambda: repo,
    )

    sandbox = _LocalShellSandbox("conv-box-fail")
    provider = SimpleNamespace(
        name="open_sandbox",
        supports_client_pool=True,
        client_pool_readiness=lambda: SandboxClientPoolReadiness(available=True),
        fit_resources=lambda limits, reqs: (limits, reqs),
        confirm_destroyed=AsyncMock(return_value=SandboxDestruction.confirmed_gone("conv-box-fail", detail="gone")),
        describe_sandbox=AsyncMock(return_value=SimpleNamespace(metadata={})),
    )
    adapter = SimpleNamespace(
        sandbox_request=lambda **_kw: SimpleNamespace(
            credential=object(),
            required_network_hosts=(),
            cwd=str(ws_dir),
            entrypoint=("/start",),
            env={},
            credential_env_var=None,
            cwd_env_var=None,
            publish_ports=(),
            wait_for_inbox_service_port=None,
            platform_mcp_servers_env=(),
        ),
        capabilities=SimpleNamespace(session_log=None),
    )
    runtime_manager = SimpleNamespace(
        deployment_settings=None,
        resolve_model_access=lambda cfg: cfg,
    )
    template = SimpleNamespace(
        agent_id="agent-1",
        engine_kind="claude_code",
        prepared_capacity=1,
        runtime_generation="g" * 64,
        sandbox_generation="g" * 64,
        client_pool_epoch="e" * 32,
        sandbox_backend="open_sandbox",
        sandbox_tenancy="conversation",
        runtime_template_name="img:test",
        skills=[],
        packages=[],
        mcp_servers={},
        model_config={},
    )

    monkeypatch.setattr(client_pool, "load_astrabox_settings", lambda: _settings())
    monkeypatch.setattr(client_pool, "describe_model_access", AsyncMock(return_value=object()))
    monkeypatch.setattr(client_pool, "sandbox_for_template", lambda _t: provider)
    monkeypatch.setattr(client_pool, "get_engine_adapter", lambda _k: adapter)
    monkeypatch.setattr(client_pool, "resolve_runtime_profile", lambda *_a, **_kw: object())
    monkeypatch.setattr(client_pool, "probe_sandbox_runtime_profile", AsyncMock())
    monkeypatch.setattr(client_pool, "prepare_agent_runtime_plugin_cache", AsyncMock())
    monkeypatch.setattr(client_pool, "prepare_agent_runtime_skill_cache", AsyncMock())
    monkeypatch.setattr(client_pool, "synchronize_prepared_resources", AsyncMock())
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.runtime_preparation.prepare_pool_runtime",
        AsyncMock(side_effect=RuntimeError("DEFAULT_REPO_CLONE_FAILED: disk quota exceeded")),
    )
    monkeypatch.setattr(prepared_slots, "_publish_prepared_platform_mcp_binding", AsyncMock())
    monkeypatch.setattr(prepared_slots, "_delete_prepared_platform_mcp_binding", AsyncMock())
    monkeypatch.setattr(
        prov_mod,
        "plan_workspace_mounts",
        AsyncMock(return_value=((str(ws_dir), "workspaces/ws-fail-1/workspace"),)),
    )
    monkeypatch.setattr(
        prov_mod,
        "resolve_model_credential_delivery",
        lambda **_kw: ("cred", None, None),
    )
    monkeypatch.setattr(
        prov_mod,
        "resolve_prepared_environment_credentials",
        AsyncMock(return_value=(None, {})),
    )
    monkeypatch.setattr(
        prov_mod,
        "sandbox_create_resources",
        lambda *_a, **_kw: ({"cpu": "1", "memory": "1Gi"}, {"cpu": "1", "memory": "1Gi"}),
    )
    monkeypatch.setattr(prov_mod, "workspace_is_ready", AsyncMock())
    monkeypatch.setattr(storage, "mint_workspace_id", lambda: "ws-fail-1")
    monkeypatch.setattr(
        deployment_conversation,
        "build_conversation_identity",
        lambda **_kw: {"workspace_dir": str(ws_dir)},
    )
    monkeypatch.setattr(
        mounts,
        "create_sandbox_with_storage",
        AsyncMock(return_value=sandbox),
    )
    monkeypatch.setattr(
        "astrabox.seams.storage.storage_provider",
        lambda _name=None: SimpleNamespace(name="mounted_volume"),
    )

    plan = await client_pool.build_agent_client_pool_plan(template, runtime_manager=runtime_manager)
    assert plan is not None
    assert plan.spec.acquire_min_remaining_ttl_seconds == 120
    member = SandboxClientPoolMember(
        pool_name=plan.spec.pool_name,
        session_id="pool-sess-1",
        assignment_id="assign-1",
    )
    handle = await plan.creator(member)
    assert repo.rows["ws-fail-1"]["state"] == "provisioning"
    assert repo.rows["ws-fail-1"]["sandbox_id"] == "conv-box-fail"

    with pytest.raises(RuntimeError, match="DEFAULT_REPO_CLONE_FAILED"):
        await plan.preparer(handle)

    assert list(ws_dir.iterdir()) == []
    assert repo.rows["ws-fail-1"]["state"] == "reclaimed"


async def test_claim_vs_reclaim_mutex_conflict_falls_back_to_cold_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When reaper won the workspace before claim_workspace, discard the box and return None."""
    repo = _InMemoryPreparedWorkspaceRepo()
    await repo.register_provisioning(
        workspace_id="ws-race-1",
        pool_name="pool-1",
        sandbox_backend="open_sandbox",
        storage_provider="mounted_volume",
        slot_id="slot-race",
        assignment_id="assign-race",
        storage_subpaths=["workspaces/ws-race-1/workspace"],
        box_paths=["/workspace"],
    )
    await repo.attach_sandbox("ws-race-1", sandbox_id="sbx-race-1")
    await repo.mark_ready("ws-race-1")
    # Reaper claims lease first
    leased = await repo.begin_reclaim(workspace_id="ws-race-1", owner="reaper-1")
    assert leased is not None

    cleared_allocations: list[str] = []

    class _FakeSessionRepo:
        async def get_session(self, _sid: str) -> dict[str, Any]:
            return {"session_id": "sess-race"}

        async def get_session_including_deleted(self, _sid: str) -> dict[str, Any]:
            return {
                "session_id": "sess-race",
                "startup_allocation": {"sandbox_id": "sbx-race-1"},
            }

        async def clear_startup_allocation(self, session_id: str, *, allocation: Any) -> bool:
            cleared_allocations.append(f"{session_id}:{allocation['sandbox_id']}")
            return True

    backend = SimpleNamespace(
        name="open_sandbox",
        confirm_destroyed=AsyncMock(
            return_value=SandboxDestruction.confirmed_gone("sbx-race-1", detail="gone")
        ),
    )

    monkeypatch.setattr(provisioning, "load_astrabox_settings", lambda: _settings())
    monkeypatch.setattr(provisioning, "SessionRepository", lambda: _FakeSessionRepo())
    monkeypatch.setattr(
        "astrabox.persistence.repository.prepared_workspace_repository.PreparedWorkspaceRepository",
        lambda: repo,
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.client_pool.acquire_agent_client_pool",
        AsyncMock(
            return_value=client_pool.AgentClientPoolClaim(
                sandbox=object(),
                sandbox_id="sbx-race-1",
                pool_name="pool-1",
                workload_id="slot-race",
                workspace_id="ws-race-1",
                allocation_recorded=True,
            )
        ),
    )

    claim = await provisioning._claim_conversation_pool_box(
        SimpleNamespace(),
        session_id="sess-race",
        assignment_id="assign-race",
        template=SimpleNamespace(prepared_capacity=1),
        backend_adapter=backend,
        workspace_plan=SimpleNamespace(),
        recovered_assignment=None,
        session={"session_id": "sess-race"},
    )

    assert claim is None
    assert cleared_allocations == ["sess-race:sbx-race-1"]
    backend.confirm_destroyed.assert_awaited_once_with("sbx-race-1")


async def test_dead_box_offline_reconciler_safety_guards_and_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline reconciler probes before leasing, refuses owned workspaces, and backs off failures."""

    class _FakeStorage(StorageProvider):
        name = "fake_reclaimable"
        supports_workspace_reclaim = True

        def __init__(self) -> None:
            self.requests: list[WorkspaceReclaimRequest] = []
            self.fail_next = True

        async def prepare(self, *_a: Any, **_kw: Any) -> None:
            return None

        async def reclaim_unclaimed_workspace(self, request: WorkspaceReclaimRequest) -> bool:
            self.requests.append(request)
            if self.fail_next:
                self.fail_next = False
                raise RuntimeError("transient volume API error")
            return True

    repo = _InMemoryPreparedWorkspaceRepo()
    old_dt = datetime.now(timezone.utc) - timedelta(hours=5)

    # 1. Dead sandbox waiting in pending_reclaim -> fails once, succeeds on retry
    await repo.register_provisioning(
        workspace_id="ws-dead",
        pool_name="pool-1",
        sandbox_backend="open_sandbox",
        storage_provider="fake_reclaimable",
        slot_id="slot-dead",
        assignment_id="a-dead",
        storage_subpaths=["workspaces/ws-dead/workspace"],
        box_paths=["/workspace"],
    )
    await repo.attach_sandbox("ws-dead", sandbox_id="sbx-dead")
    await repo.mark_pending_reclaim("ws-dead", error="box_died", retry_after_seconds=0.0)

    # 2. Still-alive ready sandbox (older than threshold, but still running in backend) -> must NOT lock out!
    await repo.register_provisioning(
        workspace_id="ws-alive",
        pool_name="pool-1",
        sandbox_backend="open_sandbox",
        storage_provider="fake_reclaimable",
        slot_id="slot-alive",
        assignment_id="a-alive",
        storage_subpaths=["workspaces/ws-alive/workspace"],
        box_paths=["/workspace"],
    )
    await repo.attach_sandbox("ws-alive", sandbox_id="sbx-alive")
    await repo.mark_ready("ws-alive")
    repo.rows["ws-alive"]["_created_dt"] = old_dt

    # 3. Owned by a deleted/archived session -> must NEVER delete!
    await repo.register_provisioning(
        workspace_id="ws-owned",
        pool_name="pool-1",
        sandbox_backend="open_sandbox",
        storage_provider="fake_reclaimable",
        slot_id="slot-owned",
        assignment_id="a-owned",
        storage_subpaths=["workspaces/ws-owned/workspace"],
        box_paths=["/workspace"],
    )
    await repo.attach_sandbox("ws-owned", sandbox_id="sbx-owned")
    await repo.mark_pending_reclaim("ws-owned", error="stale", retry_after_seconds=0.0)
    repo.owned_workspaces.add("ws-owned")

    storage = _FakeStorage()

    async def fake_probe(sandbox_id: str) -> SandboxLifecycleProbeResult:
        if sandbox_id == "sbx-alive":
            return SandboxLifecycleProbeResult(
                probe_status=SANDBOX_LIFECYCLE_PROBE_OK,
                sandbox_state="Running",
            )
        return SandboxLifecycleProbeResult(
            probe_status=SANDBOX_LIFECYCLE_PROBE_NOT_FOUND,
            sandbox_state="NotFound",
        )

    provider = SimpleNamespace(name="open_sandbox", probe=fake_probe)
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.reclaim.load_astrabox_settings",
        lambda: _settings(),
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.reclaim.sandbox_for_name",
        lambda _name: provider,
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.reclaim.storage_provider",
        lambda _name=None: storage,
    )

    first = await reconcile_unclaimed_workspaces(repository=repo)  # type: ignore[arg-type]
    assert first["unclaimed_workspaces_reclaim_failed"] == 1
    assert first["unclaimed_workspaces_reclaimed"] == 0
    assert repo.rows["ws-dead"]["state"] == "pending_reclaim"
    assert repo.rows["ws-dead"]["reclaim_attempts"] == 1
    assert repo.rows["ws-alive"]["state"] == "ready"
    assert repo.rows["ws-owned"]["last_error"] == "owned_by_subject_refusal"
    assert [req.workspace_id for req in storage.requests] == ["ws-dead"]

    # Fast-forward backoff for retry
    repo.rows["ws-dead"]["_next_reclaim_dt"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    second = await reconcile_unclaimed_workspaces(repository=repo)  # type: ignore[arg-type]
    assert second["unclaimed_workspaces_reclaimed"] == 1
    assert repo.rows["ws-dead"]["state"] == "reclaimed"
    # Claimed durability: claim_workspace followed by begin_reclaim returns None
    assert await repo.claim_workspace("ws-alive", session_id="sess-durability") == "claimed"
    assert await repo.begin_reclaim(workspace_id="ws-alive", owner="reaper") is None


async def test_path_d_late_binding_reclaims_superseded_pool_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Path D: when a returning session rebinds a pooled box, the unused pool workspace is reclaimed."""
    pool_ws_dir = tmp_path / "pool_ws"
    pool_ws_dir.mkdir()
    (pool_ws_dir / "unused_clone.txt").write_text("pool-repo")

    repo = _InMemoryPreparedWorkspaceRepo()
    await repo.register_provisioning(
        workspace_id="ws-pool-unused",
        pool_name="pool-1",
        sandbox_backend="open_sandbox",
        storage_provider="mounted_volume",
        slot_id="slot-1",
        assignment_id="assign-1",
        storage_subpaths=["workspaces/ws-pool-unused/workspace"],
        box_paths=[str(pool_ws_dir)],
    )
    await repo.attach_sandbox("ws-pool-unused", sandbox_id="sbx-rebind-1")
    await repo.mark_ready("ws-pool-unused")

    events: list[str] = []
    sandbox = _LocalShellSandbox("sbx-rebind-1")

    async def fake_bind(**kwargs: Any) -> None:
        events.append(f"bind:{kwargs['session_id']}:{kwargs['mounts'][0][1]}")

    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.reclaim.PreparedWorkspaceRepository",
        lambda: repo,
    )
    monkeypatch.setattr(
        "astrabox.persistence.repository.prepared_workspace_repository.PreparedWorkspaceRepository",
        lambda: repo,
    )
    monkeypatch.setattr(provisioning, "bind_prepared_workspace", fake_bind)
    monkeypatch.setattr(
        provisioning,
        "plan_workspace_mounts",
        AsyncMock(return_value=((str(pool_ws_dir), "workspaces/ws-session-existing/workspace"),)),
    )
    monkeypatch.setattr(provisioning, "workspace_is_ready", AsyncMock())
    monkeypatch.setattr(
        "astrabox.seams.storage.storage_provider",
        lambda _name=None: SimpleNamespace(name="mounted_volume", supports_workspace_reclaim=False),
    )

    backend = SimpleNamespace(name="open_sandbox", connect=AsyncMock(return_value=sandbox))

    # Exercise the pre-bind reclaim + bind_prepared_workspace sequence via _prepare_workspace helper logic:
    # Run claim_prepared_engine_sandbox up through workspace readiness by stubbing post-workspace steps.
    monkeypatch.setattr(provisioning, "prepared_runtime_serves", lambda _t: True)
    monkeypatch.setattr(
        provisioning,
        "resolve_session_environment_credentials",
        AsyncMock(return_value=(None, {})),
    )
    monkeypatch.setattr(provisioning, "environment_credential_contract", lambda _p: [])
    monkeypatch.setattr(provisioning, "require_engine_sandbox_permission", AsyncMock())
    monkeypatch.setattr(
        provisioning,
        "resolve_model_credential_delivery",
        lambda **_kw: ("cred", None, None),
    )
    monkeypatch.setattr(
        provisioning,
        "merge_credential_plans",
        lambda *_a: None,
    )
    monkeypatch.setattr(
        provisioning,
        "credential_delivery_record",
        lambda *_a, **_kw: {},
    )
    monkeypatch.setattr(
        provisioning,
        "holds_credential_vault_bindings",
        lambda _p: False,
    )
    monkeypatch.setattr(provisioning, "_with_provider_model_credential_id", lambda *_a, **_kw: None)
    monkeypatch.setattr(provisioning, "workload_placeholder_context", lambda s: s)
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.prepared_boxes.adopt_claimed_box",
        AsyncMock(return_value=SimpleNamespace(runner_endpoint=None, preconnected_link=None)),
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.prepared_slots.repoint_slot_gateway_credential",
        AsyncMock(),
    )
    monkeypatch.setattr(provisioning, "load_astrabox_settings", lambda: _settings())
    monkeypatch.setattr(provisioning, "write_engine_env_file", AsyncMock())
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.engine.provisioning.transcript_mirror",
        SimpleNamespace(bind_mirror_target=AsyncMock()),
    )

    result = await provisioning.claim_prepared_engine_sandbox(
        SimpleNamespace(record_startup_allocation=AsyncMock()),
        session_id="sess-returning",
        assignment_id="assign-ret",
        template=SimpleNamespace(
            agent_id="agent-1",
            engine_kind="claude_code",
            runtime_generation="g" * 64,
            prepared_capacity=1,
            mcp_servers={},
        ),
        workspace_plan=SimpleNamespace(
            subject_kind="deployment_conversation",
            assistant_id="",
            user_id="user-1",
            engine_kind="claude_code",
            resume_engine_session_key="",
            cwd=str(pool_ws_dir),
        ),
        user_id="user-1",
        request=SimpleNamespace(
            credential=object(),
            required_network_hosts=(),
            env={},
            credential_env_var=None,
            cwd_env_var=None,
        ),
        backend_adapter=backend,
        credential="cred",
        mcp_vault_write=None,
        vault_enabled=False,
        session_log=None,
        prepared_claim={
            "placement": "conversation_box",
            "engine_kind": "claude_code",
            "slot_id": "slot-1",
            "sandbox_id": "sbx-rebind-1",
            "environment_credential_contract": [],
            "engine_initialized": False,
            "runtime_identity": {
                "workspace_dir": str(pool_ws_dir),
                "home_dir": "/home/conv",
                "linux_user": "conv",
            },
            "runner_port": 0,
        },
        claimed_sandbox=sandbox,
        allocation_recorded=True,
        session={"session_id": "sess-returning", "workspace_id": "ws-session-existing"},
        workspace_id="ws-session-existing",
        pool_workspace_id="ws-pool-unused",
    )

    assert result is not None
    assert events == ["bind:sess-returning:workspaces/ws-session-existing/workspace"]
    assert list(pool_ws_dir.iterdir()) == []
    assert repo.rows["ws-pool-unused"]["state"] == "reclaimed"


def test_prepared_workspaces_dual_dialect_compile_smoke() -> None:
    """Verify PreparedWorkspace DDL compiles cleanly on PostgreSQL and MySQL."""
    table = PreparedWorkspace.__table__
    pg_ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
    my_ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
    assert "prepared_workspaces" in pg_ddl
    assert "prepared_workspaces" in my_ddl
    assert "json_schema_valid" in my_ddl
    assert not asyncio.iscoroutinefunction(lambda: None)


async def test_prepared_workspace_repository_real_postgres_lifecycle_and_mutex(
    database: str,
) -> None:
    """Verify real PostgreSQL Alembic 0033 schema, atomic claim/reclaim mutex, and ownership checks."""
    from astrabox.persistence.repository.prepared_workspace_repository import (
        PreparedWorkspaceRepository,
    )
    from astrabox.persistence.repository.session_repository import SessionRepository
    from tests.unit._agent_ledger import create_agent

    _ = database
    repo = PreparedWorkspaceRepository()

    await repo.register_provisioning(
        workspace_id="ws-pg-race",
        pool_name="pool-pg",
        sandbox_backend="open_sandbox",
        storage_provider="mounted_volume",
        slot_id="slot-pg-1",
        assignment_id="assign-pg-1",
        storage_subpaths=["workspaces/ws-pg-race/workspace"],
        box_paths=["/workspace"],
    )
    assert await repo.attach_sandbox("ws-pg-race", sandbox_id="sbx-pg-1") is True
    assert await repo.mark_ready("ws-pg-race") is True

    claim_res, reclaim_res = await asyncio.gather(
        repo.claim_workspace("ws-pg-race", session_id="sess-pg-1"),
        repo.begin_reclaim(workspace_id="ws-pg-race", owner="reaper-pg"),
    )
    if claim_res == "claimed":
        assert reclaim_res is None
        assert await repo.begin_reclaim(workspace_id="ws-pg-race", owner="reaper-pg-2") is None
        assert await repo.mark_pending_reclaim("ws-pg-race") is False
        assert await repo.mark_pool_pending_reclaim("pool-pg", sandbox_backend="open_sandbox") == 0
    else:
        assert claim_res == "conflict"
        assert reclaim_res is not None
        assert reclaim_res["state"] == "reclaiming"

    # Full reclaim state transitions: provisioning -> ready -> reclaiming -> pending_reclaim -> reclaimed
    await repo.register_provisioning(
        workspace_id="ws-pg-reclaim",
        pool_name="pool-pg",
        sandbox_backend="open_sandbox",
        storage_provider="mounted_volume",
        slot_id="slot-pg-2",
        assignment_id="assign-pg-2",
        storage_subpaths=["workspaces/ws-pg-reclaim/workspace"],
        box_paths=["/workspace"],
    )
    assert await repo.attach_sandbox("ws-pg-reclaim", sandbox_id="sbx-pg-2") is True
    assert await repo.mark_ready("ws-pg-reclaim") is True
    leased = await repo.begin_reclaim(sandbox_backend="open_sandbox", sandbox_id="sbx-pg-2", owner="w1")
    assert leased is not None
    assert await repo.mark_pending_reclaim(
        "ws-pg-reclaim", owner="w1", error="transient", retry_after_seconds=0.0
    ) is True
    due = await repo.list_reclaimable(
        stale_provisioning_before=datetime.now(timezone.utc) - timedelta(hours=1),
        stale_ready_before=datetime.now(timezone.utc) - timedelta(hours=2),
    )
    assert [row["workspace_id"] for row in due] == ["ws-pg-reclaim"]
    leased2 = await repo.begin_reclaim(workspace_id="ws-pg-reclaim", owner="w2")
    assert leased2 is not None and int(leased2["reclaim_attempts"]) == 2
    assert await repo.mark_reclaimed("ws-pg-reclaim", owner="w2") is True
    stored = await repo.get_by_workspace_id("ws-pg-reclaim")
    assert stored is not None and stored["state"] == "reclaimed"

    # Cross-table ownership safety check includes soft-deleted sessions
    await create_agent("agent-pg-own")
    sessions = SessionRepository()
    await sessions.create_session(
        {
            "session_id": "sess-pg-own",
            "user_id": "u-pg",
            "session_kind": "agent_chat",
            "engine_kind": "claude_code",
            "agent_id": "agent-pg-own",
            "state": "READY",
            "workspace_id": "ws-pg-owned-session",
        }
    )
    await sessions.soft_delete("sess-pg-own", "u-pg")
    assert await repo.is_workspace_owned_by_any_subject("ws-pg-owned-session") is True
    assert await repo.is_workspace_owned_by_any_subject("ws-pg-reclaim") is False
