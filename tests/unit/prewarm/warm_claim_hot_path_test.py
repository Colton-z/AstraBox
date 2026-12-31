"""Focused tests for sub-second warm-claim hot-path optimizations and contracts."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.agent import client_pool, runtime_generation
from astrabox.core.service.orchestrator.agent.client_pool import AgentClientPoolPlan
from astrabox.core.service.orchestrator.agent.runtime_preparation import (
    POOL_RUNTIME_RECEIPT,
    read_pool_runtime_receipt,
    validate_pool_runtime_receipt,
)
from astrabox.core.service.orchestrator.engine import claude_code  # noqa: F401
from astrabox.core.service.orchestrator.engine import provisioning
from astrabox.core.service.orchestrator.engine.base import EngineCapabilityManifest
from astrabox.core.service.orchestrator.engine.provisioning import (
    EngineSandboxRequest,
    ModelCredentialRequest,
)
from astrabox.core.service.orchestrator.runtime_manager import RemoteAgentRuntimeManager
from astrabox.core.service.orchestrator.session_lifecycle import ownership, startup
from astrabox.providers.open_sandbox.sandbox import (
    OpenSandboxHandle,
    OpenSandboxSandboxProvider,
)
from astrabox.seams.model import ModelProfile, ResolvedModelAccess
from astrabox.seams.sandbox import (
    PreparedSandboxHandoff,
    SANDBOX_ASSIGNMENT_ID_METADATA_KEY,
    SANDBOX_SESSION_ID_METADATA_KEY,
    SANDBOX_TENANCY_CONVERSATION,
    SandboxAllocation,
    SandboxClientPoolSpec,
    SandboxDescriptor,
    SandboxProvider,
)
from astrabox.seams.sandbox_disposal import (
    SANDBOX_DESTRUCTION_CONFIRMED,
    SandboxDestruction,
)
from astrabox.seams.storage import StorageProvider, WorkspaceRoute


class _InMemorySessionStore:
    def __init__(self, row: dict[str, Any]) -> None:
        self.row = dict(row)
        self.get_session_calls = 0
        self.record_allocation_calls = 0
        self.notices: list[str | None] = []

    async def get_session(self, _session_id: str) -> dict[str, Any] | None:
        self.get_session_calls += 1
        return dict(self.row)

    async def get_session_including_deleted(self, _session_id: str) -> dict[str, Any] | None:
        return dict(self.row)

    async def compare_and_update_session(
        self,
        _session_id: str,
        *,
        expected: dict[str, Any],
        updates: dict[str, Any],
        notify: str | None = None,
        touch_updated_at: bool = True,
    ) -> bool:
        for key, value in expected.items():
            current_value = self.row.get(key)
            if isinstance(value, dict) and "$ne" in value:
                if current_value == value["$ne"]:
                    return False
            elif current_value != value:
                return False
        self.row.update(updates)
        self.notices.append(notify)
        return True

    async def record_startup_allocation(
        self,
        _session_id: str,
        allocation: dict[str, Any],
        *,
        replaces: dict[str, Any] | None = None,
        owner_expected: dict[str, Any] | None = None,
    ) -> bool:
        self.record_allocation_calls += 1
        _ = replaces
        if owner_expected and any(
            self.row.get(key) != value for key, value in owner_expected.items()
        ):
            return False
        self.row["startup_allocation"] = dict(allocation)
        return True

    async def clear_startup_allocation(
        self,
        _session_id: str,
        allocation: dict[str, Any],
        *,
        expected: dict[str, Any] | None = None,
    ) -> bool:
        if self.row.get("startup_allocation") != allocation:
            return False
        if expected and any(self.row.get(key) != value for key, value in expected.items()):
            return False
        self.row["startup_allocation"] = None
        return True

    async def retain_startup_allocation(
        self,
        _session_id: str,
        receipt: dict[str, Any],
        *,
        expected: dict[str, Any] | None = None,
    ) -> bool:
        if expected and any(self.row.get(key) != value for key, value in expected.items()):
            return False
        retained = list(self.row.get("retained_startup_allocations") or [])
        retained.append(dict(receipt))
        self.row["retained_startup_allocations"] = retained
        return True


async def test_recovery_ownership_update_advisory_skips_check_lock_and_reread() -> None:
    store = _InMemorySessionStore(
        {"session_id": "s1", "state": "CREATING", "runtime_recovery_owner": "owner-1"}
    )
    check_calls = 0

    async def check_lock() -> None:
        nonlocal check_calls
        check_calls += 1

    claim = ownership.RecoveryOwnership(store, "s1", "owner-1", check_lock)
    updated = await claim.update_advisory({"startup_progress": "resolving_agent"})
    assert updated is True
    assert check_calls == 0
    assert store.get_session_calls == 0
    assert store.row["startup_progress"] == "resolving_agent"

    stolen = await ownership.RecoveryOwnership(
        store, "s1", "stale-owner", check_lock
    ).update_advisory({"startup_progress": "ignored"})
    assert stolen is False
    assert check_calls == 0
    assert store.get_session_calls == 0
    assert store.row["startup_progress"] == "resolving_agent"


@pytest.mark.parametrize(
    ("renewal_ttl_seconds", "runtime_expires_at", "expected_expiry_reads", "expected_iso"),
    [
        (None, datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc), 0, "2026-12-04T12:00:00+00:00"),
        (3600, datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc), 1, "2026-12-04T13:00:00+00:00"),
    ],
)
async def test_warm_startup_minimizes_require_current_and_reuses_runtime_expiry(
    monkeypatch: pytest.MonkeyPatch,
    renewal_ttl_seconds: int | None,
    runtime_expires_at: datetime,
    expected_expiry_reads: int,
    expected_iso: str,
) -> None:
    store = _InMemorySessionStore(
        {
            "session_id": "s-warm",
            "user_id": "u1",
            "state": "CREATING",
            "runtime_recovery_owner": "owner-1",
            "sandbox_generation": "g1",
        }
    )
    renewed_expiry = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)
    runtime = SimpleNamespace(
        sandbox_id="sbx-1",
        engine_kind="claude_code",
        engine_manifest=EngineCapabilityManifest(engine_kind="claude_code", supports_server_info=False),
        engine_client=SimpleNamespace(),
        expires_at=runtime_expires_at,
        runtime_identity={"workspace_id": "ws-1"},
    )
    target = SimpleNamespace(
        action="create_runtime",
        workspace_plan=SimpleNamespace(session_kind="agent_chat"),
        session=dict(store.row),
        renewal_ttl_seconds=renewal_ttl_seconds,
        persist_runtime_identity_on_session=False,
    )
    get_expiry = AsyncMock(return_value=renewed_expiry)
    renew_sandbox = AsyncMock()
    service = startup.SessionStartup(
        sessions_repo=store,
        agent_config=SimpleNamespace(resolve_session_harness=AsyncMock(return_value=object())),
        runtime_manager=SimpleNamespace(
            create_runtime=AsyncMock(return_value=runtime),
            get_sandbox_expires_at=get_expiry,
            renew_sandbox_by_id=renew_sandbox,
            resolve_template_model_name=Mock(return_value="model-1"),
            forget_published_startup_allocation=Mock(),
        ),
        runtime_subjects=SimpleNamespace(
            acquire_startup=AsyncMock(return_value=target),
            publish_runtime_ready=AsyncMock(),
        ),
    )

    monkeypatch.setattr(startup, "require_session_user_prerequisites", AsyncMock(return_value=False))
    monkeypatch.setattr(startup, "build_sandbox_callback_url_from_record", lambda **_kwargs: None)

    result = await service.run(
        session_id="s-warm",
        owner="owner-1",
        check_lock=AsyncMock(),
        sandbox_generation="g1",
        resume_engine_session_key=None,
    )

    assert result["state"] == "READY"
    assert result["expires_at"] == expected_iso
    assert get_expiry.await_count == expected_expiry_reads
    # 2 reads: start of run() and before _publish_ready()
    # (redundant post-prereq require_current and trailing _publish_ready reads are skipped).
    assert store.get_session_calls == 2


async def test_reconcile_runtime_generation_fast_path_and_pool_record_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_access = ResolvedModelAccess(
        configuration={},
        base_url="https://model.example",
        model_name="claude-test",
        credential="secret",
        credential_kind="bearer",
        endpoint_provider="anthropic",
        profile=ModelProfile(),
    )
    describe_calls = 0

    async def fake_describe(_spec: Any) -> ResolvedModelAccess:
        nonlocal describe_calls
        describe_calls += 1
        return model_access

    monkeypatch.setattr(runtime_generation, "describe_model_access", fake_describe)
    fake_provider = SimpleNamespace(
        name="open_sandbox",
        fit_resources=lambda limits, requests: (dict(limits), dict(requests)),
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.client_pool.sandbox_for_name",
        lambda _name: fake_provider,
    )
    monkeypatch.setattr(runtime_generation, "sandbox_for_template", lambda _tpl: fake_provider)

    runtime_manager = SimpleNamespace(
        resolve_model_access=lambda cfg: cfg,
        deployment_settings=SimpleNamespace(
            sandbox_credential_vault_enabled=False,
            mcp_proxy_base_url="",
            sandbox_egress_dns_upstream="",
            sandbox_egress_deny_cidrs="",
        ),
    )
    template = SimpleNamespace(
        agent_id="agent-1",
        engine_kind="claude_code",
        prepared_capacity=1,
        sandbox_backend="open_sandbox",
        sandbox_tenancy="conversation",
        sandbox_permission_level="advanced",
        runtime_template_name="astrabox/sandbox-claude-code:test",
        networking={"type": "limited", "allow_mcp_servers": True},
        skills=[],
        packages=[],
        mcp_servers={},
        model_config={"provider_type": "anthropic", "base_url": "https://model.example", "api_key": "secret"},
    )
    expected_gen, expected_sbx_gen = await runtime_generation.runtime_generations(
        template, runtime_manager=runtime_manager, model_access=model_access
    )
    assert describe_calls == 0

    stored_row = {
        "agent_id": "agent-1",
        "engine_kind": "claude_code",
        "_runtime_generation": expected_gen,
        "_sandbox_generation": expected_sbx_gen,
        "_client_pool_epoch": "epoch-1",
        "_client_pool_name": "pool-1",
        "_client_pool_backend": "open_sandbox",
        "sandbox_id": None,
    }

    class _Repo:
        def __init__(self, row: dict[str, Any]) -> None:
            self.row = dict(row)
            self.get_calls = 0
            self.ensure_calls = 0
            self.record_pool_calls = 0

        async def get_agent(self, _agent_id: str) -> dict[str, Any]:
            self.get_calls += 1
            return dict(self.row)

        async def ensure_runtime(self, _agent_id: str) -> None:
            self.ensure_calls += 1

        async def read_ledger(self, _agent_id: str) -> dict[str, Any]:
            return dict(self.row)

        async def update_runtime_generation(self, *_args: Any, **_kwargs: Any) -> bool:
            return True

        async def publish_runtime_generation(self, *_args: Any, **_kwargs: Any) -> bool:
            return True

        async def record_client_pool(self, *_args: Any, **_kwargs: Any) -> str:
            self.record_pool_calls += 1
            return "recorded"

    repo = _Repo(stored_row)
    returned_gen = await runtime_generation.reconcile_runtime_generation(
        template,
        runtime_manager=runtime_manager,
        agent_repo=repo,
        model_access=model_access,
    )
    assert returned_gen == expected_gen
    assert repo.get_calls == 1
    assert repo.ensure_calls == 0
    assert describe_calls == 0
    assert template._recorded_client_pool == ("epoch-1", "pool-1", "open_sandbox")

    plan = AgentClientPoolPlan(
        spec=SandboxClientPoolSpec(
            pool_name="pool-1",
            creation_image="img",
            max_idle=1,
            idle_timeout_seconds=60,
            preparation_timeout_seconds=60,
        ),
        backend_name="open_sandbox",
        creator=AsyncMock(),
        preparer=AsyncMock(),
    )
    await client_pool._record_agent_client_pool(template, plan, agent_repo=repo)
    assert repo.record_pool_calls == 0

    # A stale cached _recorded_client_pool is cleared when the stored generation changes.
    stale_repo = _Repo(
        {
            **stored_row,
            "_runtime_generation": "old-gen",
            "_sandbox_generation": "old-sbx",
            "_client_pool_epoch": "epoch-0",
        }
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.prepared_slots.retire_prepared_runtime",
        AsyncMock(),
    )
    await runtime_generation.reconcile_runtime_generation(
        template,
        runtime_manager=runtime_manager,
        agent_repo=stale_repo,
        model_access=model_access,
    )
    assert stale_repo.ensure_calls == 1
    assert template._recorded_client_pool is None


async def test_sandbox_provider_handoff_default_and_opensandbox_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_expiry = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)

    class _DummyProvider(SandboxProvider):
        name = "dummy"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def capability(self):
            raise NotImplementedError

        def fit_resources(self, limits: Any, requests: Any):
            return dict(limits), dict(requests)

        async def create_sandbox(self, spec: Any) -> Any:
            raise NotImplementedError

        async def connect(self, sandbox_id: str) -> Any:
            raise NotImplementedError

        async def probe(self, sandbox_id: str) -> Any:
            raise NotImplementedError

        async def list_sandboxes(self, query: Any) -> Any:
            raise NotImplementedError

        async def describe_sandbox(self, sandbox_id: str) -> SandboxDescriptor:
            self.calls.append(f"describe:{sandbox_id}")
            return SandboxDescriptor(
                sandbox_id=sandbox_id,
                state="running",
                metadata={"k": "v"},
                expires_at=expected_expiry,
            )

        async def adopt_sandbox_identity(
            self, sandbox: Any, *, session_id: str, assignment_id: str
        ) -> None:
            self.calls.append(f"adopt:{sandbox.sandbox_id}:{session_id}:{assignment_id}")

        async def renew_sandbox(self, sandbox_id: str, *, ttl_seconds: int):
            raise NotImplementedError

        async def terminate_sandbox(self, sandbox_id: str):
            raise NotImplementedError

        async def confirm_destroyed(self, sandbox_id: str):
            raise NotImplementedError

        async def resolve_endpoint(self, sandbox: Any, port: int, *, scheme: str = "http"):
            raise NotImplementedError

        async def build_dataplane(self, *_args: Any, **_kwargs: Any):
            raise NotImplementedError

        def connection_config(self, *_args: Any, **_kwargs: Any):
            raise NotImplementedError

        async def kill(self, *_args: Any, **_kwargs: Any):
            raise NotImplementedError

        def secret_material(self, *_args: Any, **_kwargs: Any):
            return ()

    dummy = _DummyProvider()
    default_handoff = await dummy.handoff_prepared_sandbox(
        SimpleNamespace(sandbox_id="sbx-d1"),
        session_id="sess-1",
        assignment_id="assign-1",
    )
    assert default_handoff.descriptor.sandbox_id == "sbx-d1"
    assert default_handoff.expires_at == expected_expiry
    assert default_handoff.prepared_runtime_receipt is None
    assert dummy.calls == ["describe:sbx-d1", "adopt:sbx-d1:sess-1:assign-1"]

    # Verify OpenSandboxSandboxProvider uses patch_metadata response directly without describe_sandbox/connect.
    provider = OpenSandboxSandboxProvider()
    patch_calls: list[dict[str, str]] = []

    async def fake_patch_metadata(updates: dict[str, str]) -> Any:
        patch_calls.append(dict(updates))
        return SimpleNamespace(
            id="sbx-os-1",
            status=SimpleNamespace(state="Running"),
            created_at=expected_expiry,
            expires_at=expected_expiry,
            image=SimpleNamespace(image="img"),
            entrypoint=["claude"],
            metadata={**updates, "slot": "1"},
        )

    monkeypatch.setattr(
        provider,
        "describe_sandbox",
        AsyncMock(side_effect=AssertionError("describe_sandbox should not run during handoff")),
    )
    monkeypatch.setattr(
        provider,
        "connect",
        AsyncMock(side_effect=AssertionError("connect should not run during handoff")),
    )

    handle = OpenSandboxHandle(SimpleNamespace(id="sbx-os-1", patch_metadata=fake_patch_metadata))
    handoff = await provider.handoff_prepared_sandbox(
        handle, session_id="sess-1", assignment_id="assign-1"
    )
    assert handoff.descriptor.sandbox_id == "sbx-os-1"
    assert handoff.descriptor.metadata["slot"] == "1"
    assert handoff.descriptor.session_id == "sess-1"
    assert handoff.expires_at == expected_expiry
    assert len(patch_calls) == 1

    # Fallback when a mock SDK patch_metadata returns None: _get_sandbox_info is used (no connect).
    monkeypatch.setattr(
        provider,
        "_get_sandbox_info",
        AsyncMock(
            return_value=SimpleNamespace(
                id="sbx-os-2",
                status=SimpleNamespace(state="Running"),
                created_at=expected_expiry,
                expires_at=expected_expiry,
                image=None,
                entrypoint=(),
                metadata={"slot": "2", SANDBOX_SESSION_ID_METADATA_KEY: "sess-2"},
            )
        ),
    )
    fallback_handle = OpenSandboxHandle(SimpleNamespace(id="sbx-os-2", patch_metadata=AsyncMock(return_value=None)))
    fallback_handoff = await provider.handoff_prepared_sandbox(
        fallback_handle, session_id="sess-2", assignment_id="assign-2"
    )
    assert fallback_handoff.descriptor.sandbox_id == "sbx-os-2"
    assert fallback_handoff.descriptor.metadata["slot"] == "2"
    assert fallback_handoff.expires_at == expected_expiry


async def test_validate_pool_runtime_receipt_accepts_valid_and_rejects_tampered() -> None:
    valid_receipt = {
        "sandbox_id": "sbx-1",
        "slot_id": "wl-1",
        "runtime_generation": "gen-1",
        "placement": "conversation_box",
        "state": "prepared",
        "engine_initialized": True,
        "engine_kind": "claude_code",
    }
    validated = validate_pool_runtime_receipt(
        valid_receipt,
        sandbox_id="sbx-1",
        workload_id="wl-1",
        generation="gen-1",
    )
    assert validated == valid_receipt

    tampered = {**valid_receipt, "runtime_generation": "wrong-gen"}
    with pytest.raises(APIError) as exc_info:
        validate_pool_runtime_receipt(
            tampered,
            sandbox_id="sbx-1",
            workload_id="wl-1",
            generation="gen-1",
        )
    assert exc_info.value.code == "AGENT_PREWARM_CONFIG_INVALID"
    assert exc_info.value.status_code == 409

    sandbox = SimpleNamespace(
        files=SimpleNamespace(
            read_bytes=AsyncMock(return_value=json.dumps(valid_receipt).encode("utf-8"))
        )
    )
    from_disk = await read_pool_runtime_receipt(
        sandbox, sandbox_id="sbx-1", workload_id="wl-1", generation="gen-1"
    )
    assert from_disk == valid_receipt


async def test_warm_claim_records_allocation_once_logs_stages_and_supports_crash_recovery(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    session_id = "sess-warm-1"
    assignment_id = "assign-warm-1"
    generation = "gen-warm-1"
    expires_at = datetime(2026, 12, 4, 18, 30, tzinfo=timezone.utc)
    receipt = {
        "sandbox_id": "sbx-pool-1",
        "slot_id": "wl-1",
        "workload_id": "wl-1",
        "runtime_generation": generation,
        "placement": "conversation_box",
        "state": "prepared",
        "engine_kind": "claude_code",
        "engine_initialized": True,
        "runtime_identity": {"home_dir": "/home/coder", "linux_user": "coder"},
        "runtime_env": {},
        "environment_credential_contract": [],
    }
    events: list[str] = []
    store = _InMemorySessionStore(
        {
            "session_id": session_id,
            "state": "CREATING",
            "sandbox_generation": "sbx-gen-1",
            "runtime_recovery_owner": assignment_id,
        }
    )

    class _Provider:
        name = "open_sandbox"

        def fit_resources(self, limits: Any, requests: Any):
            return dict(limits), dict(requests)

        async def acquire_client_pool(self, _spec: Any) -> Any:
            events.append("acquire_client_pool")
            return SimpleNamespace(
                id="sbx-pool-1",
                sandbox_id="sbx-pool-1",
                files=SimpleNamespace(
                    read_bytes=AsyncMock(side_effect=AssertionError("disk receipt read unexpected"))
                ),
            )

        async def handoff_prepared_sandbox(
            self, _sandbox: Any, *, session_id: str, assignment_id: str
        ) -> PreparedSandboxHandoff:
            events.append(f"handoff:{session_id}:{assignment_id}")
            assert store.row["startup_allocation"] == SandboxAllocation(
                sandbox_id="sbx-pool-1", sandbox_backend="open_sandbox", scope="sandbox"
            ).as_record()
            return PreparedSandboxHandoff(
                descriptor=SandboxDescriptor(
                    sandbox_id="sbx-pool-1",
                    state="running",
                    metadata={
                        client_pool.CLIENT_POOL_WORKLOAD_ID_METADATA_KEY: "wl-1",
                        client_pool.CLIENT_POOL_WORKSPACE_ID_METADATA_KEY: "ws-pool-1",
                    },
                    expires_at=expires_at,
                ),
                expires_at=expires_at,
                prepared_runtime_receipt=receipt,
            )

        async def confirm_destroyed(self, sandbox_id: str) -> SandboxDestruction:
            events.append("confirm_destroyed")
            return SandboxDestruction(
                outcome=SANDBOX_DESTRUCTION_CONFIRMED,
                sandbox_id=sandbox_id,
                detail="ok",
            )

    provider = _Provider()
    template = SimpleNamespace(
        agent_id="agent-1",
        engine_kind="claude_code",
        prepared_capacity=1,
        runtime_generation=generation,
        sandbox_generation="sbx-gen-1",
        client_pool_epoch="epoch-1",
        sandbox_backend="open_sandbox",
        sandbox_tenancy=SANDBOX_TENANCY_CONVERSATION,
        sandbox_permission_level="advanced",
        runtime_template_name="img",
        networking={"type": "limited", "allow_mcp_servers": True},
        skills=[],
        packages=[],
        mcp_servers={},
        model_config={},
    )
    plan = AgentClientPoolPlan(
        spec=SandboxClientPoolSpec(
            pool_name="pool-conv-1",
            creation_image="img",
            max_idle=1,
            idle_timeout_seconds=60,
            preparation_timeout_seconds=60,
        ),
        backend_name="open_sandbox",
        creator=AsyncMock(),
        preparer=AsyncMock(),
    )

    monkeypatch.setattr(client_pool, "ensure_agent_client_pool", AsyncMock(return_value=plan))
    monkeypatch.setattr(client_pool, "sandbox_for_name", lambda _name: provider)
    monkeypatch.setattr("astrabox.seams.sandbox.sandbox_for_name", lambda _name, default=None: provider)
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.runtime_generation.reconcile_runtime_generation",
        AsyncMock(return_value=generation),
    )
    monkeypatch.setattr(provisioning, "require_engine_sandbox_permission", AsyncMock())
    monkeypatch.setattr(provisioning, "workspace_is_ready", AsyncMock())
    monkeypatch.setattr(provisioning, "resolve_session_environment_credentials", AsyncMock(return_value=(None, {})))
    monkeypatch.setattr(provisioning, "session_credential_refresher", lambda *a, **kw: None)
    monkeypatch.setattr(provisioning, "resolve_mcp_credential_plan", AsyncMock(return_value=None))
    monkeypatch.setattr(provisioning, "resolve_model_credential_delivery", lambda **_kw: ("cred", None, None))
    monkeypatch.setattr(
        provisioning,
        "resolve_sandbox_endpoint",
        AsyncMock(return_value=SimpleNamespace(endpoint="http://sandbox.local:4000", headers={})),
    )
    monkeypatch.setattr(
        provisioning,
        "plan_workspace_mounts",
        AsyncMock(return_value=()),
    )

    manager = RemoteAgentRuntimeManager(sessions_repo=store)
    manager._sessions_repo = store  # ensure direct access matches
    monkeypatch.setattr(provisioning, "SessionRepository", lambda: store)
    monkeypatch.setattr(manager, "resolve_runtime_sandbox_backend", AsyncMock(return_value="open_sandbox"))
    claimed_workspaces: list[str] = []

    async def fake_claim_workspace_id(_sid: str, wid: str) -> bool:
        claimed_workspaces.append(wid)
        store.row["workspace_id"] = wid
        return True

    model_access = ResolvedModelAccess(
        configuration={},
        base_url="https://m.test",
        model_name="m",
        credential="k",
        credential_kind="bearer",
        endpoint_provider="anthropic",
        profile=ModelProfile(),
    )

    async def fake_resolve_model_access(_cfg: Any) -> ResolvedModelAccess:
        return model_access

    monkeypatch.setattr(provisioning, "claim_workspace_id", fake_claim_workspace_id)
    monkeypatch.setattr(manager, "resolve_model_access", fake_resolve_model_access)
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.prepared_slots.repoint_slot_gateway_credential",
        AsyncMock(),
    )

    async def check_lock() -> None:
        return None

    claim = ownership.RecoveryOwnership(
        store,
        session_id,
        assignment_id,
        check_lock,
        sandbox_generation="sbx-gen-1",
        assignment_id=assignment_id,
    )
    caplog.set_level(logging.INFO)
    request = EngineSandboxRequest(
        entrypoint=("claude",),
        credential=ModelCredentialRequest(
            access=model_access,
            request_paths=("v1/messages",),
            missing_code="MODEL_MISSING",
            missing_message="missing model",
        ),
        cwd="/workspace",
        wait_for_inbox_service_port=4000,
    )
    workspace_plan = SimpleNamespace(
        subject_kind="deployment_conversation",
        agent_id="agent-1",
        assistant_id=None,
        user_id="u1",
        engine_kind="claude_code",
        cwd="/workspace",
        resume_engine_session_key=None,
    )
    monkeypatch.setattr(
        provisioning,
        "with_owner_personal_mcp_servers",
        AsyncMock(side_effect=lambda tpl, **_kw: tpl),
    )
    with claim.bind():
        provisioned = await provisioning.provision_engine_sandbox(
            manager,
            session_id=session_id,
            assignment_id=assignment_id,
            template=template,
            workspace_plan=workspace_plan,
            user_id="u1",
            callback_url=None,
            request=request,
        )

    assert events == ["acquire_client_pool", f"handoff:{session_id}:{assignment_id}"]
    assert store.record_allocation_calls == 1
    assert claimed_workspaces == ["ws-pool-1"]
    assert provisioned.expires_at == expires_at
    assert store.row["startup_allocation"] == {
        "sandbox_id": "sbx-pool-1",
        "sandbox_backend": "open_sandbox",
        "scope": "sandbox",
        "isolated_session_ids": [],
    }
    messages = [record.getMessage() for record in caplog.records]
    assert any("warm_pool_acquire_returned" in msg and "sbx-pool-1" in msg for msg in messages)
    assert any("warm_sandbox_assignment_committed" in msg and "sbx-pool-1" in msg for msg in messages)

    # Interrupted startup before READY can still recover and clear the exact 4-key allocation.
    loaded = await manager._load_startup_allocation(session_id)
    assert loaded == SandboxAllocation(
        sandbox_id="sbx-pool-1",
        sandbox_backend="open_sandbox",
        scope="sandbox",
    )
    ok, detail = await manager._finish_released_startup_allocation(
        session_id,
        loaded,
        clear_durable_record=True,
    )
    assert (ok, detail) == (True, "")
    assert store.row["startup_allocation"] is None


@pytest.mark.parametrize("parallel_supported", [False, True])
async def test_workspace_is_ready_parallel_and_failure_propagation(
    monkeypatch: pytest.MonkeyPatch,
    parallel_supported: bool,
) -> None:
    both_entered = asyncio.Event()
    active_count = 0
    order: list[str] = []

    class _Storage(StorageProvider):
        name = "test"
        supports_parallel_prepare = parallel_supported

        async def prepare(self, subject: Any, *, box: Any, box_path: str) -> None:
            nonlocal active_count
            order.append(f"start:{box_path}")
            active_count += 1
            if parallel_supported:
                if active_count == 2:
                    both_entered.set()
                await asyncio.wait_for(both_entered.wait(), timeout=2)
            else:
                assert active_count == 1
            active_count -= 1

    class _Router(WorkspaceRoute):
        name = "test-route"
        supports_parallel_prepare = parallel_supported

        async def provision_mounts(self, *_args: Any, **_kwargs: Any) -> Any:
            return None

        async def attach_sandbox(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        async def plan_mount(self, *_args: Any, **_kwargs: Any) -> Any:
            return None

        async def prepare(self, subject: Any, *, box: Any, box_path: str) -> None:
            order.append(f"route:{box_path}")

    monkeypatch.setattr("astrabox.seams.storage.storage_provider", lambda: _Storage())
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.mounts.workspace_route_for",
        lambda _backend: _Router(),
    )

    planned = (("/workspace/a", "a"), ("/workspace/b", "b"))
    await provisioning.workspace_is_ready(
        SimpleNamespace(), planned, ref=SimpleNamespace(), backend=SimpleNamespace(name="open_sandbox")
    )
    assert set(order) == {"start:/workspace/a", "route:/workspace/a", "start:/workspace/b", "route:/workspace/b"}

    if parallel_supported:
        class _FailingStorage(_Storage):
            async def prepare(self, subject: Any, *, box: Any, box_path: str) -> None:
                if box_path == "/workspace/b":
                    raise RuntimeError("mount-b-failed")

        monkeypatch.setattr("astrabox.seams.storage.storage_provider", lambda: _FailingStorage())
        with pytest.raises(RuntimeError, match="mount-b-failed"):
            await provisioning.workspace_is_ready(
                SimpleNamespace(), planned, ref=SimpleNamespace(), backend=SimpleNamespace(name="open_sandbox")
            )


async def test_litellm_describe_model_caches_profile_within_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from astrabox.providers import model as model_provider_mod
    from astrabox.providers.model import LiteLLMModelEndpointProvider

    provider = LiteLLMModelEndpointProvider()
    monkeypatch.setenv("ASTRABOX_LITELLM_SERVER_BASE_URL", "http://127.0.0.1:4000")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-master-key")

    http_calls = 0

    class _FakeResponse:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeClient":
            return self

        async def __aexit__(self, *_args: Any) -> bool:
            return False

        async def get(self, *_args: Any, **_kwargs: Any) -> _FakeResponse:
            nonlocal http_calls
            http_calls += 1
            return _FakeResponse(
                {
                    "data": [
                        {
                            "model_group": "anthropic/deepseek-flash",
                            "max_input_tokens": 64000,
                            "max_output_tokens": 8192,
                            "supports_vision": True,
                        }
                    ]
                }
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    now = 100.0
    monkeypatch.setattr(model_provider_mod.time, "monotonic", lambda: now)

    first = await provider.describe_model(model_name="anthropic/deepseek-flash")
    second = await provider.describe_model(model_name="anthropic/deepseek-flash")
    assert http_calls == 1
    assert first == second
    assert first.context_window == 64000

    now = 131.0
    third = await provider.describe_model(model_name="anthropic/deepseek-flash")
    assert http_calls == 2
    assert third.context_window == 64000


async def test_claim_prepared_engine_sandbox_overlaps_prepare_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: set[str] = set()
    all_started = asyncio.Event()

    async def barrier(name: str) -> None:
        started.add(name)
        if len(started) == 4:
            all_started.set()
        await asyncio.wait_for(all_started.wait(), timeout=2)

    async def fake_repoint(*_args: Any, **_kwargs: Any) -> None:
        await barrier("repoint")

    async def fake_workspace_ready(*_args: Any, **_kwargs: Any) -> None:
        await barrier("workspace")

    async def fake_bind_mirror(*_args: Any, **_kwargs: Any) -> None:
        await barrier("mirror")

    async def fake_resolve_endpoint(*_args: Any, **_kwargs: Any):
        await barrier("endpoint")
        return SimpleNamespace(endpoint="http://sandbox.local:4000", headers={})

    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.prepared_slots.repoint_slot_gateway_credential",
        fake_repoint,
    )
    monkeypatch.setattr(provisioning, "workspace_is_ready", fake_workspace_ready)
    monkeypatch.setattr(provisioning.transcript_mirror, "bind_mirror_target", fake_bind_mirror)
    monkeypatch.setattr(provisioning, "resolve_sandbox_endpoint", fake_resolve_endpoint)
    monkeypatch.setattr(provisioning, "require_engine_sandbox_permission", AsyncMock())
    monkeypatch.setattr(provisioning, "resolve_session_environment_credentials", AsyncMock(return_value=(None, {})))
    monkeypatch.setattr(provisioning, "plan_workspace_mounts", AsyncMock(return_value=()))
    monkeypatch.setattr(provisioning, "bind_prepared_workspace", AsyncMock())
    monkeypatch.setattr(provisioning, "session_credential_refresher", lambda *a, **kw: None)

    model_access = ResolvedModelAccess(
        configuration={},
        base_url="https://m.test",
        model_name="m",
        credential="k",
        credential_kind="bearer",
        endpoint_provider="anthropic",
        profile=ModelProfile(),
    )
    request = EngineSandboxRequest(
        entrypoint=("claude",),
        credential=ModelCredentialRequest(
            access=model_access,
            request_paths=("v1/messages",),
            missing_code="MODEL_MISSING",
            missing_message="missing model",
        ),
        cwd="/workspace",
    )
    template = SimpleNamespace(
        agent_id="agent-1",
        engine_kind="claude_code",
        sandbox_tenancy=SANDBOX_TENANCY_CONVERSATION,
        sandbox_permission_level="advanced",
        runtime_generation="gen-1",
        mcp_servers={},
        artifacts_enabled=False,
    )
    workspace_plan = SimpleNamespace(
        subject_kind="deployment_conversation",
        agent_id="agent-1",
        assistant_id=None,
        user_id="u1",
        engine_kind="claude_code",
        cwd="/workspace",
        resume_engine_session_key=None,
    )
    claimed = {
        "sandbox_id": "sbx-1",
        "slot_id": "wl-1",
        "placement": "conversation_box",
        "engine_kind": "claude_code",
        "engine_initialized": True,
        "gateway_substitution": False,
        "environment_credential_contract": [],
        "runtime_identity": {"home_dir": "/home/coder", "linux_user": "coder", "workspace_dir": "/workspace"},
        "runtime_env": {},
        "runner_port": 4000,
    }
    manager = SimpleNamespace(record_startup_allocation=AsyncMock())
    result = await provisioning.claim_prepared_engine_sandbox(
        manager,
        session_id="sess-1",
        assignment_id="assign-1",
        template=template,
        workspace_plan=workspace_plan,
        user_id="u1",
        request=request,
        backend_adapter=SimpleNamespace(name="open_sandbox"),
        credential="k",
        mcp_vault_write=None,
        vault_enabled=False,
        session_log=SimpleNamespace(namespace="ns"),
        prepared_claim=claimed,
        claimed_sandbox=SimpleNamespace(id="sbx-1"),
        allocation_recorded=True,
    )
    assert result is not None
    assert started == {"repoint", "workspace", "mirror", "endpoint"}
    assert manager.record_startup_allocation.await_count == 0



async def test_claim_prepared_sandbox_overlaps_session_prepare_skips_duplicate_get_session_and_stamps_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager
    from astrabox.core.service.orchestrator.engine import claude_code_runtime
    from astrabox.core.service.orchestrator.engine.base import EngineStartupContext
    from astrabox.core.service.orchestrator.runtime import preparation as prep_mod
    from astrabox.core.service.orchestrator.runtime.models import SessionRuntime
    from astrabox.seams import runtime_preparation as seam_prep

    events: list[str] = []
    started: set[str] = set()
    all_five_started = asyncio.Event()
    workspace_done = asyncio.Event()

    async def barrier(name: str) -> None:
        started.add(name)
        if len(started) == 5:
            all_five_started.set()
        await asyncio.wait_for(all_five_started.wait(), timeout=2)

    async def fake_repoint(*_args: Any, **_kwargs: Any) -> None:
        await barrier("repoint")

    async def fake_workspace_ready(*_args: Any, **_kwargs: Any) -> None:
        await barrier("workspace")
        events.append("workspace_ready")
        workspace_done.set()

    async def fake_bind_mirror(*_args: Any, **_kwargs: Any) -> None:
        await barrier("mirror")

    async def fake_resolve_endpoint(*_args: Any, **_kwargs: Any):
        await barrier("endpoint")
        return SimpleNamespace(endpoint="http://sandbox.local:4000", headers={})

    async def fake_deliver_files(*_args: Any, **_kwargs: Any) -> None:
        assert workspace_done.is_set(), "deliver_runtime_files ran before workspace_ready"
        events.append("deliver_files")

    class _Provider:
        async def prepare_session(self, *, context: Any) -> seam_prep.RuntimeMaterials:
            assert context.session_id == "sess-1"
            await barrier("session_prepare")
            return seam_prep.RuntimeMaterials(
                files=(seam_prep.RuntimeFile(name="session.txt", content=b"ok"),),
                environment={"SESSION_KEY": "v1"},
            )

    get_session_mock = AsyncMock(side_effect=AssertionError("duplicate get_session called"))

    monkeypatch.setattr(
        "astrabox.persistence.repository.session_repository.SessionRepository.get_session",
        get_session_mock,
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.prepared_slots.repoint_slot_gateway_credential",
        fake_repoint,
    )
    monkeypatch.setattr(provisioning, "workspace_is_ready", fake_workspace_ready)
    monkeypatch.setattr(provisioning.transcript_mirror, "bind_mirror_target", fake_bind_mirror)
    monkeypatch.setattr(provisioning, "resolve_sandbox_endpoint", fake_resolve_endpoint)
    monkeypatch.setattr(provisioning, "require_engine_sandbox_permission", AsyncMock())
    monkeypatch.setattr(
        provisioning,
        "resolve_session_environment_credentials",
        AsyncMock(return_value=(None, {})),
    )
    monkeypatch.setattr(provisioning, "plan_workspace_mounts", AsyncMock(return_value=()))
    monkeypatch.setattr(provisioning, "bind_prepared_workspace", AsyncMock())
    monkeypatch.setattr(provisioning, "session_credential_refresher", lambda *a, **kw: None)
    monkeypatch.setattr(prep_mod, "runtime_preparation_provider", lambda: _Provider())
    monkeypatch.setattr(prep_mod, "require_environment_ownership", lambda _row: None)
    monkeypatch.setattr(prep_mod, "deliver_runtime_files", fake_deliver_files)
    monkeypatch.setattr(
        prep_mod,
        "get_engine_adapter",
        lambda _k: SimpleNamespace(
            supports_session_mcp_activation=lambda: True,
            startup_environment_scope=lambda: "session",
            supports_initialized_environment=lambda: True,
            sandbox_request=lambda **_kw: SimpleNamespace(
                env={}, credential_env_var=None, cwd_env_var=None
            ),
        ),
    )

    model_access = ResolvedModelAccess(
        configuration={},
        base_url="https://m.test",
        model_name="m",
        credential="k",
        credential_kind="bearer",
        endpoint_provider="anthropic",
        profile=ModelProfile(),
    )
    request = EngineSandboxRequest(
        entrypoint=("claude",),
        credential=ModelCredentialRequest(
            access=model_access,
            request_paths=("v1/messages",),
            missing_code="MODEL_MISSING",
            missing_message="missing model",
        ),
        cwd="/workspace",
    )
    template = SimpleNamespace(
        agent_id="agent-1",
        version=1,
        engine_kind="claude_code",
        sandbox_tenancy=SANDBOX_TENANCY_CONVERSATION,
        sandbox_permission_level="advanced",
        runtime_generation="gen-1",
        mcp_servers={},
        artifacts_enabled=False,
        runtime_preparation=seam_prep.RuntimePreparationPlan(session_bound=False),
    )
    workspace_plan = SimpleNamespace(
        subject_kind="deployment_conversation",
        agent_id="agent-1",
        assistant_id=None,
        user_id="u1",
        engine_kind="claude_code",
        cwd="/workspace",
        resume_engine_session_key=None,
    )
    claimed = {
        "sandbox_id": "sbx-1",
        "slot_id": "wl-1",
        "placement": "conversation_box",
        "engine_kind": "claude_code",
        "engine_initialized": True,
        "gateway_substitution": False,
        "environment_credential_contract": [],
        "runtime_identity": {
            "home_dir": "/home/coder",
            "linux_user": "coder",
            "workspace_dir": "/workspace",
        },
        "runtime_env": {},
        "runner_port": 4000,
    }
    session_row = {
        "session_id": "sess-1",
        "user_id": "u1",
        "session_kind": "agent_chat",
        "agent_id": "agent-1",
    }
    manager = SimpleNamespace(record_startup_allocation=AsyncMock())
    provisioned = await provisioning.claim_prepared_engine_sandbox(
        manager,
        session_id="sess-1",
        assignment_id="assign-1",
        template=template,
        workspace_plan=workspace_plan,
        user_id="u1",
        request=request,
        backend_adapter=SimpleNamespace(name="open_sandbox"),
        credential="k",
        mcp_vault_write=None,
        vault_enabled=False,
        session_log=SimpleNamespace(namespace="ns"),
        prepared_claim=claimed,
        claimed_sandbox=SimpleNamespace(id="sbx-1"),
        allocation_recorded=True,
        session=session_row,
        model_access=model_access,
    )
    assert provisioned is not None
    assert started == {"repoint", "workspace", "mirror", "endpoint", "session_prepare"}
    assert events == ["workspace_ready", "deliver_files"]
    assert get_session_mock.await_count == 0
    assert provisioned.prepared_session is not None
    assert provisioned.prepared_session.session_env == {"SESSION_KEY": "v1"}
    assert provisioned.prepared_session.prepared_generation == "gen-1"
    assert provisioned.prepared_session.prepared_at is not None

    ctx = EngineStartupContext(
        session_id="sess-1",
        template=provisioned.prepared_session.template,
        workspace_plan=workspace_plan,
        sandbox=provisioned.sandbox,
        sandbox_id=provisioned.sandbox_id,
        cwd=provisioned.cwd,
        runtime_identity=provisioned.runtime_identity,
        model_access=model_access,
        model_credential=provisioned.model_credential,
        resume_session_key=None,
        session_env=provisioned.prepared_session.session_env,
        runtime_env=provisioned.prepared_session.runtime_env,
        session_prepared_at=provisioned.prepared_session.prepared_at,
        session_prepared_generation=provisioned.prepared_session.prepared_generation,
        prepared_session_applied=True,
    )
    # prepare_session_runtime_context short-circuits without invoking provider again.
    monkeypatch.setattr(
        prep_mod,
        "runtime_preparation_provider",
        lambda: (_ for _ in ()).throw(AssertionError("provider re-invoked")),
    )
    same_ctx = await prep_mod.prepare_session_runtime_context(ctx, session=session_row)
    assert same_ctx is ctx

    # start_platform_runtime copies session_prepared_at / session_prepared_generation onto SessionRuntime.
    from astrabox.core.service.orchestrator.engine import startup as engine_startup
    from astrabox.core.service.orchestrator.engine.base import EngineStartupMaterialRequest

    monkeypatch.setattr(engine_startup, "provision_engine_sandbox", AsyncMock(return_value=provisioned))
    monkeypatch.setattr(
        engine_startup,
        "with_owner_personal_mcp_servers",
        AsyncMock(side_effect=lambda tpl, **_kw: tpl),
    )
    monkeypatch.setattr(engine_startup, "bind_claimed_platform_mcp_binding", AsyncMock())
    monkeypatch.setattr(engine_startup, "_publish_platform_mcp_binding", AsyncMock(return_value=None))
    monkeypatch.setattr(engine_startup, "clear_claimed_slot", AsyncMock())
    runtime = SessionRuntime(
        session_id="sess-1",
        agent=template,
        sandbox_id="sbx-1",
        sandbox=provisioned.sandbox,
        engine_client=SimpleNamespace(),
        engine_kind="claude_code",
    )
    monkeypatch.setattr(
        engine_startup,
        "_activate_with_native_state_custody",
        AsyncMock(return_value=runtime),
    )

    @contextmanager
    def _noop_stage(*_a: Any, **_kw: Any):
        yield

    monkeypatch.setattr(prep_mod, "startup_stage", _noop_stage)
    adapter = SimpleNamespace(
        engine_kind="claude_code",
        capabilities=SimpleNamespace(assistant=None),
        startup_material_request=lambda *_a, **_kw: EngineStartupMaterialRequest(),
        sandbox_request=lambda **_kw: request,
    )
    platform = SimpleNamespace(
        deployment_settings=SimpleNamespace(environment_mode="development", internal_api_base_url=None)
    )
    started_runtime = await engine_startup.start_platform_runtime(
        platform,
        adapter,  # type: ignore[arg-type]
        session_id="sess-1",
        assignment_id="assign-1",
        template=template,
        workspace_plan=workspace_plan,
        user_id="u1",
        permission_mode=None,
        progress_callback=None,
        callback_url=None,
        session=session_row,
        model_access=model_access,
        runtime_generation_checked=True,
    )
    assert started_runtime.session_prepared_at == provisioned.prepared_session.prepared_at
    assert started_runtime.session_prepared_generation == "gen-1"
    _ = claude_code_runtime


async def test_session_startup_overlaps_prerequisites_and_skips_create_on_prereq_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: set[str] = set()
    both_started = asyncio.Event()

    async def fake_prereq(_session: dict[str, Any]) -> bool:
        started.add("prereq")
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=2)
        return False

    async def fake_harness(_session: dict[str, Any]) -> Any:
        started.add("harness")
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=2)
        return SimpleNamespace(agent_id="a-1", name="agent", engine_kind="claude_code")

    base_row = {
        "session_id": "s-conc",
        "user_id": "u1",
        "session_kind": "agent_chat",
        "agent_id": "a-1",
        "state": "CREATING",
        "runtime_recovery_owner": "owner-1",
        "sandbox_generation": "g1",
        "engine_kind": "claude_code",
    }
    store = _InMemorySessionStore(dict(base_row))
    target = SimpleNamespace(
        action="use_ready_binding",
        workspace_plan=SimpleNamespace(
            sandbox_id="sbx-1",
            cwd="/workspace",
            subject_kind="deployment_conversation",
            session_kind="agent_chat",
            resume_engine_session_key=None,
        ),
        binding_expires_at="2026-12-04T12:00:00+00:00",
        session=dict(store.row),
        persist_runtime_identity_on_session=False,
    )
    monkeypatch.setattr(startup, "require_session_user_prerequisites", fake_prereq)
    monkeypatch.setattr(startup, "build_sandbox_callback_url_from_record", lambda **_kw: None)
    create_mock = AsyncMock()
    service = startup.SessionStartup(
        sessions_repo=store,
        agent_config=SimpleNamespace(resolve_session_harness=fake_harness),
        runtime_manager=SimpleNamespace(
            create_runtime=create_mock,
            prepare_readonly_startup=AsyncMock(return_value=("access", True)),
            resolve_template_model_name=lambda _t: "m",
            forget_published_startup_allocation=Mock(),
        ),
        runtime_subjects=SimpleNamespace(
            acquire_startup=AsyncMock(return_value=target),
            cleanup_failed_startup_runtime=AsyncMock(return_value=SimpleNamespace(leaked_sandbox_id=None, destruction=None)),
            converge_startup_failure=AsyncMock(),
        ),
    )
    res = await service.run(
        session_id="s-conc",
        owner="owner-1",
        check_lock=AsyncMock(),
        sandbox_generation="g1",
        resume_engine_session_key=None,
    )
    assert res["state"] == "READY"
    assert started == {"prereq", "harness"}
    assert create_mock.await_count == 0

    # Failure branch: prerequisite raises -> create_runtime is never called.
    failing_store = _InMemorySessionStore(dict(base_row))
    failing_create = AsyncMock()

    async def failing_prereq(_session: dict[str, Any]) -> bool:
        raise APIError(
            code="TURN_PREPARATION_USER_ACTION_REQUIRED",
            message="sign in",
            status_code=409,
            evidence={
                "reason": "user_action_required",
                "user_action": {"message": "sign in", "status": "user_action_required"},
            },
        )

    monkeypatch.setattr(startup, "require_session_user_prerequisites", failing_prereq)
    failing_service = startup.SessionStartup(
        sessions_repo=failing_store,
        agent_config=SimpleNamespace(
            resolve_session_harness=AsyncMock(
                return_value=SimpleNamespace(agent_id="a-1", name="agent", engine_kind="claude_code")
            )
        ),
        runtime_manager=SimpleNamespace(
            create_runtime=failing_create,
            prepare_readonly_startup=AsyncMock(return_value=("access", True)),
            resolve_template_model_name=lambda _t: "m",
            forget_published_startup_allocation=Mock(),
        ),
        runtime_subjects=SimpleNamespace(
            acquire_startup=AsyncMock(return_value=target),
            cleanup_failed_startup_runtime=AsyncMock(
                return_value=SimpleNamespace(leaked_sandbox_id=None, destruction=None)
            ),
            converge_startup_failure=AsyncMock(),
        ),
    )
    out = await failing_service.run(
        session_id="s-conc",
        owner="owner-1",
        check_lock=AsyncMock(),
        sandbox_generation="g1",
        resume_engine_session_key=None,
    )
    assert failing_create.await_count == 0
    assert out["startup_user_action"]["message"] == "sign in"


async def test_runner_link_same_connection_activate_and_authored_session_mcp(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from astrabox.core.service.orchestrator import sandbox_runner
    from astrabox.core.service.orchestrator.engine.runner_link import (
        RUNNER_PROTOCOL,
        RunnerLink,
        _engine_requirements,
    )
    from astrabox.seams.runtime_preparation import (
        RuntimePreparationPlan,
        SessionMCPServer,
    )

    endpoint = SimpleNamespace(url="http://runner.local:4000", headers={})
    link = RunnerLink(endpoint, activation_token="tok-1")
    reqs = _engine_requirements([], permission_mode="default")
    contract = {
        "protocol": RUNNER_PROTOCOL,
        "engine_capabilities": ["interactive_questions"],
        "control_requests": ["initialize", "mcp_set_servers"],
        "mcp_transports": ["stdio", "http"],
        "supported_option_keys": [],
        "supported_permission_modes": ["default"],
    }

    # Case 1: same_connection_activate=True skips _replace_connection.
    replace_mock = AsyncMock()
    monkeypatch.setattr(link, "_replace_connection", replace_mock)
    monkeypatch.setattr(
        link,
        "prepare",
        AsyncMock(
            side_effect=lambda *a, **kw: (
                setattr(link, "_same_connection_activate", True),
                {"op": "prepared", "same_connection_activate": True, "engine_contract": contract},
            )[1]
        ),
    )
    link._ws = object()  # type: ignore[assignment]
    monkeypatch.setattr(link, "activate", AsyncMock(return_value={"op": "hello"}))
    hello = await link.configure("sess-1", store={"base_url": "http://store"})
    assert hello == {"op": "hello"}
    assert replace_mock.await_count == 0

    # Case 2: same_connection_activate=False falls back to _replace_connection.
    link2 = RunnerLink(endpoint, activation_token="tok-1")
    replace_mock2 = AsyncMock()
    monkeypatch.setattr(link2, "_replace_connection", replace_mock2)
    monkeypatch.setattr(
        link2,
        "prepare",
        AsyncMock(return_value={"op": "prepared", "engine_contract": contract}),
    )
    monkeypatch.setattr(link2, "activate", AsyncMock(return_value={"op": "hello"}))
    await link2.configure("sess-2", store={"base_url": "http://store"})
    assert replace_mock2.await_count == 1
    _ = reqs

    # Case 3: sandbox_runner _open_session(prepare) + _dispatch(activate) on same link.
    sent: list[dict[str, Any]] = []

    class _FakeWs:
        async def send(self, payload: str) -> None:
            sent.append(json.loads(payload))

        async def close(self, **_kw: Any) -> None:
            return None

    fake_ws = _FakeWs()
    ws_link = sandbox_runner._WsHostLink(fake_ws)

    class _FakeRunnerSession:
        def __init__(self, slot_id: str) -> None:
            self.slot_id = slot_id
            self.session_id = ""
            self.is_prepared = False
            self.is_active = False
            self.sender = SimpleNamespace(
                link=None,
                last_seq=0,
                cursor_window=lambda _seq: SimpleNamespace(first_retained_sequence=1),
                replay_after=AsyncMock(),
            )
            self.activated_mcp: list[str] = []

        def bind_store(self, *_a: Any) -> None:
            return None

        async def prepare(self) -> None:
            self.is_prepared = True

        async def activate(self, session_id: str, new_link: Any, **kw: Any) -> None:
            self.session_id = session_id
            self.sender.link = new_link
            self.is_active = True
            self.activated_mcp = list(kw.get("mcp_servers") or ())

        async def stop(self) -> None:
            return None

    holder: dict[str, Any] = {}

    def _factory(opening: dict[str, Any], _link: Any) -> Any:
        s = _FakeRunnerSession(str(opening["slot_id"]))
        holder["session"] = s
        return s

    tok_file = tmp_path / "tok"
    tok_file.write_text("tok-1")
    server = sandbox_runner.RunnerWsServer(
        session_factory=_factory,
        activation_token_file=str(tok_file),
    )
    server._observed_versions = {}
    prepare_reqs = {
        "protocol": RUNNER_PROTOCOL,
        "adapter": "claude_code",
        "required_capabilities": [],
        "required_control_requests": [],
        "required_mcp_transports": [],
        "required_option_keys": [],
        "permission_mode": "default",
    }
    monkeypatch.setattr(sandbox_runner, "_write_death_notice", lambda _n: None)
    await server._open_session(
        {
            "op": "prepare",
            "slot_id": "slot-1",
            "activation_token": "tok-1",
            "options": {},
            "engine_requirements": prepare_reqs,
        },
        ws_link,
        fake_ws,
    )
    assert sent[0]["op"] == "prepared"
    assert sent[0]["same_connection_activate"] is True
    await server._dispatch(
        {
            "op": "activate",
            "slot_id": "slot-1",
            "activation_token": "tok-1",
            "session_id": "sess-same",
            "mcp_servers": ["personal"],
            "engine_requirements": prepare_reqs,
        },
        ws_link,
    )
    assert sent[1]["op"] == "hello"
    assert holder["session"].is_active is True
    assert holder["session"].activated_mcp == ["personal"]

    # Case 4: authored SessionMCPServer(name="personal", plugin=None) with session_bound=False.
    plan = RuntimePreparationPlan(
        session_bound=False,
        session_mcp_servers=(SessionMCPServer(name="personal", plugin=None),),
    )
    resolved = sandbox_runner._resolve_session_mcp_servers(
        {"mcp_servers": {"personal": {"type": "http", "url": "http://mcp.local"}}},
        [{"name": s.name, "plugin": s.plugin} for s in plan.session_mcp_servers],
    )
    assert resolved == ["personal"]


async def test_reader_hot_path_single_read_local_connect_and_stage_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from astrabox.core.service.orchestrator.engine.runtime import RuntimeClient, RuntimeInput
    from astrabox.core.service.orchestrator.runtime.models import SessionRuntime
    from astrabox.core.service.orchestrator.session_runtime import (
        host as host_mod,
        platform as platform_mod,
        reader as reader_mod,
        service as service_mod,
    )
    from astrabox.seams.runtime_preparation import TurnPreparationContext

    lock_entries = 0

    class _Lock:
        async def __aenter__(self) -> None:
            nonlocal lock_entries
            lock_entries += 1

        async def __aexit__(self, *_a: Any) -> None:
            return None

    # 1. SessionRuntimeService.send() passes session to _accept -> 1 get_owned_session call.
    owned_row = {
        "session_id": "s-send",
        "user_id": "u1",
        "state": "READY",
        "agent_state": "ACTIVE",
        "session_kind": "agent_chat",
    }
    sessions_repo = SimpleNamespace(get_owned_session=AsyncMock(return_value=owned_row))
    runtime_repo = SimpleNamespace(
        accept_input=AsyncMock(
            return_value=(
                {
                    "input_id": "in-1",
                    "client_message_id": "c-1",
                    "created_at": "2026-12-04T06:00:00Z",
                    "state": "QUEUED",
                },
                True,
            )
        )
    )
    wake = AsyncMock()
    monkeypatch.setattr(service_mod, "require_environment_ownership", lambda _s: None)
    monkeypatch.setattr(service_mod, "enforce_admission", AsyncMock())
    monkeypatch.setattr(
        service_mod,
        "get_persistence",
        lambda: SimpleNamespace(coordination=SimpleNamespace(runtime_lock=lambda _sid: _Lock())),
    )
    monkeypatch.setattr(
        "astrabox.core.service.environment_access.require_environment_access",
        AsyncMock(),
    )
    svc = service_mod.SessionRuntimeService(
        sessions=sessions_repo,
        repo=runtime_repo,
        feed=SimpleNamespace(diagnostics=lambda: {}),
        host=SimpleNamespace(ensure=wake),
        folds=Mock(),
    )
    await svc.send(SimpleNamespace(user_id="u1"), "s-send", "hello")
    assert sessions_repo.get_owned_session.await_count == 1
    assert runtime_repo.accept_input.await_count == 1
    wake.assert_awaited_once_with("s-send")

    # 2. PlatformRuntimeConnector.connect() fast-path: 1 lock, 1 get_session, 0 ensure_runtime.
    lock_entries = 0

    class _FakeClient(RuntimeClient):
        async def submit(self, item: RuntimeInput) -> None:
            return None

        async def events(self):  # type: ignore[override]
            if False:
                yield None

        async def answer(self, interaction_id: str, answer: dict[str, Any]) -> None:
            return None

        async def interrupt(self) -> None:
            return None

        async def close(self) -> None:
            return None

    prepared_at = datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc)
    local_rt = SessionRuntime(
        session_id="s-fast",
        agent=SimpleNamespace(agent_id="a1", name="agent", engine_kind="claude_code"),
        sandbox_id="sbx-1",
        sandbox=SimpleNamespace(id="sbx-1"),
        engine_client=_FakeClient(),
        engine_kind="claude_code",
        runtime_identity={"linux_user": "coder"},
        session_prepared_at=prepared_at,
        session_prepared_generation="gen-9",
    )
    session_repo_fast = SimpleNamespace(
        get_session=AsyncMock(
            return_value={
                "session_id": "s-fast",
                "session_kind": "agent_chat",
                "state": "READY",
                "sandbox_id": "sbx-1",
                "sandbox_generation": "g1",
                "user_id": "u1",
            }
        )
    )
    ensure_mock = SimpleNamespace(ensure_runtime=AsyncMock(side_effect=AssertionError("slow path hit")))
    rm_mock = SimpleNamespace(get_runtime=Mock(return_value=local_rt))
    monkeypatch.setattr(
        platform_mod,
        "get_persistence",
        lambda: SimpleNamespace(coordination=SimpleNamespace(runtime_lock=lambda _sid: _Lock())),
    )
    monkeypatch.setattr(platform_mod, "runtime_engine_capabilities", lambda _sid, _rt: {})
    monkeypatch.setattr(platform_mod, "require_environment_ownership", lambda _s: None)
    connector = platform_mod.PlatformRuntimeConnector(
        sessions=session_repo_fast,
        facts=SimpleNamespace(undelivered_inputs=AsyncMock(return_value=[])),
        runtime_ensure=ensure_mock,
        runtime_manager=rm_mock,
        replace=AsyncMock(),
    )
    connected = await connector.connect("s-fast")
    assert lock_entries == 1
    assert session_repo_fast.get_session.await_count == 1
    assert connected.sandbox_id == "sbx-1"
    assert connected.session_prepared_at == prepared_at
    assert connected.session_prepared_generation == "gen-9"

    # 3. prepare_input passes session_prepared_at/generation and logs prepare_turn stage.
    captured_ctx: list[TurnPreparationContext] = []

    class _TurnProvider:
        async def prepare_turn(self, *, context: TurnPreparationContext):
            from astrabox.seams.runtime_preparation import RuntimeMaterials

            captured_ctx.append(context)
            return RuntimeMaterials(files=())

    monkeypatch.setattr(platform_mod, "runtime_preparation_provider", lambda: _TurnProvider())
    monkeypatch.setattr(platform_mod, "prepares_turns", lambda _p: True)
    monkeypatch.setattr(
        platform_mod,
        "sandbox_for_name",
        lambda _n: SimpleNamespace(sandbox_is_profile_exclusive=True),
    )
    caplog.set_level(logging.INFO, logger="astrabox.observability.startup")
    await platform_mod.prepare_input(
        {"session_id": "s-fast", "user_id": "u1", "sandbox_backend": "open_sandbox"},
        connected,
        RuntimeInput(input_id="in-1", content="hi"),
    )
    assert captured_ctx[0].session_prepared_at == prepared_at
    assert captured_ctx[0].session_prepared_generation == "gen-9"
    assert "stage=prepare_turn outcome=ok" in caplog.text

    # 4. reader_wakeup, reader_connect, and client_submit stage telemetry.
    reader_repo = SimpleNamespace(
        undelivered_inputs=AsyncMock(return_value=[{"input_id": "in-1", "content": "hi"}]),
        mark_delivered=AsyncMock(),
    )
    hooks = SimpleNamespace(
        prepare=AsyncMock(),
        answer_interaction=None,
    )
    reader = reader_mod.SessionReader(
        lease=SimpleNamespace(session_id="s-fast", generation=1, owner="o1"),
        client=_FakeClient(),
        sandbox_id="sbx-1",
        repo=reader_repo,
        feed=SimpleNamespace(publish_facts=Mock()),
        hooks=hooks,
    )
    await reader._deliver_pending()
    assert "stage=client_submit outcome=ok" in caplog.text

    host = host_mod.ReaderHost(
        repo=SimpleNamespace(
            claim_reader=AsyncMock(return_value=None),
            renew_reader=AsyncMock(return_value=True),
        ),
        feed=SimpleNamespace(on_reader_needed=Mock()),
        connector=SimpleNamespace(connect=AsyncMock(side_effect=host_mod.RuntimeNotReady("s-fast"))),
        hooks=Mock(),
        committed=AsyncMock(),
    )
    await host.ensure("s-fast")
    assert "stage=reader_wakeup outcome=ok" in caplog.text
    await host._serve(SimpleNamespace(session_id="s-fast", generation=1, owner="o1"))
    assert "stage=reader_connect outcome=failed" in caplog.text


async def test_prepared_sandbox_handoff_contracts_and_tenancy_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.seams import sandbox as seam_sandbox

    desc = SandboxDescriptor(sandbox_id="sbx-1", state="running")
    with pytest.raises(ValueError, match="timezone-aware"):
        PreparedSandboxHandoff(descriptor=desc, expires_at=datetime(2026, 12, 4, 6, 0))
    aware = PreparedSandboxHandoff(
        descriptor=desc,
        expires_at=datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc),
    )
    assert aware.expires_at is not None and aware.expires_at.tzinfo is not None

    # validate_pool_runtime_receipt strictly verifies workload_id and generation.
    with pytest.raises(APIError):
        validate_pool_runtime_receipt(
            {"slot_id": "wrong-wl", "runtime_generation": "gen-1"},
            sandbox_id="sbx-1",
            workload_id="wl-1",
            generation="gen-1",
        )
    with pytest.raises(APIError):
        validate_pool_runtime_receipt(
            {"slot_id": "wl-1", "runtime_generation": "stale-gen"},
            sandbox_id="sbx-1",
            workload_id="wl-1",
            generation="gen-1",
        )

    # SANDBOX_TENANCY_AGENT never calls _claim_conversation_pool_box / handoff_prepared_sandbox.
    pool_claim_mock = AsyncMock(side_effect=AssertionError("pool handoff called on agent tenancy"))
    monkeypatch.setattr(provisioning, "_claim_conversation_pool_box", pool_claim_mock)
    monkeypatch.setattr(
        seam_sandbox,
        "sandbox_for_name",
        lambda _n: SimpleNamespace(name="open_sandbox", supports_correlated_create=False),
    )
    monkeypatch.setattr(provisioning, "resolve_mcp_credential_plan", AsyncMock(return_value=None))
    monkeypatch.setattr(
        provisioning,
        "resolve_model_credential_delivery",
        lambda **_kw: ("k", None, None),
    )
    monkeypatch.setattr(
        provisioning,
        "claim_prepared_engine_sandbox",
        AsyncMock(return_value=SimpleNamespace(sandbox_id="sbx-shared")),
    )
    template = SimpleNamespace(
        agent_id="a-shared",
        engine_kind="claude_code",
        sandbox_tenancy=seam_sandbox.SANDBOX_TENANCY_AGENT,
        mcp_servers={},
    )
    workspace_plan = SimpleNamespace(
        subject_kind="deployment_conversation",
        agent_id="a-shared",
        assistant_id=None,
        user_id="u1",
        engine_kind="claude_code",
        cwd="/workspace",
    )
    model_access = ResolvedModelAccess(
        configuration={},
        base_url="https://m.test",
        model_name="m",
        credential="k",
        credential_kind="bearer",
        endpoint_provider="anthropic",
        profile=ModelProfile(),
    )
    request = EngineSandboxRequest(
        entrypoint=("claude",),
        credential=ModelCredentialRequest(
            access=model_access,
            request_paths=("v1/messages",),
            missing_code="M",
            missing_message="M",
        ),
        cwd="/workspace",
    )
    manager = SimpleNamespace(
        resolve_runtime_sandbox_backend=AsyncMock(return_value="open_sandbox"),
        session_placeholder_context=AsyncMock(return_value="ctx-1"),
        resolve_session_egress_credentials=AsyncMock(return_value=()),
    )
    monkeypatch.setattr(
        provisioning,
        "with_owner_personal_mcp_servers",
        AsyncMock(side_effect=lambda tpl, **_kw: tpl),
    )
    res = await provisioning.provision_engine_sandbox(
        manager,
        session_id="s-agent",
        assignment_id="a-1",
        template=template,
        workspace_plan=workspace_plan,
        user_id="u1",
        callback_url=None,
        request=request,
        runtime_generation_checked=True,
    )
    assert res.sandbox_id == "sbx-shared"
    assert pool_claim_mock.await_count == 0


@pytest.mark.parametrize("engine_initialized", [True, False])
async def test_claim_prepared_engine_sandbox_passes_model_credential_id_to_prepare_session(
    monkeypatch: pytest.MonkeyPatch,
    engine_initialized: bool,
) -> None:
    """Warm-claim parallel prepare_session must see the same model_credential_id as persisted identity."""
    from astrabox.config.settings import get_settings
    from astrabox.seams import runtime_preparation as runtime_preparation_seam
    from astrabox.seams.egress_credentials import workload_model_placeholder
    from astrabox.seams.runtime_preparation import (
        RuntimeMaterials,
        RuntimePreparationPlan,
        RuntimePreparationProvider,
    )

    seen_contexts: list[Any] = []

    class _Provider(RuntimePreparationProvider):
        name = "test-provider"

        def plan(self, _subject: Any) -> RuntimePreparationPlan:
            return RuntimePreparationPlan(model_credential_delivery="provider")

        async def synchronize(self, *, context: Any) -> None:
            return None

        async def recover(self, *, operation: Any) -> bool:
            return True

        async def prepare_session(self, *, context: Any) -> RuntimeMaterials:
            seen_contexts.append(context)
            return RuntimeMaterials()

    monkeypatch.setattr(runtime_preparation_seam, "_PROVIDER", _Provider())
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.prepared_slots.repoint_slot_gateway_credential",
        AsyncMock(),
    )
    monkeypatch.setattr(provisioning, "workspace_is_ready", AsyncMock())
    monkeypatch.setattr(provisioning, "require_engine_sandbox_permission", AsyncMock())
    monkeypatch.setattr(provisioning, "resolve_session_environment_credentials", AsyncMock(return_value=(None, {})))
    monkeypatch.setattr(provisioning, "plan_workspace_mounts", AsyncMock(return_value=()))
    monkeypatch.setattr(provisioning, "bind_prepared_workspace", AsyncMock())
    monkeypatch.setattr(provisioning, "write_engine_env_file", AsyncMock())
    monkeypatch.setattr(provisioning, "session_credential_refresher", lambda *a, **kw: None)

    model_access = ResolvedModelAccess(
        configuration={},
        base_url="https://m.test",
        model_name="m",
        credential="passed-cred",
        credential_kind="bearer",
        endpoint_provider="anthropic",
        profile=ModelProfile(),
    )
    request = EngineSandboxRequest(
        entrypoint=("claude",),
        credential=ModelCredentialRequest(
            access=model_access,
            request_paths=("v1/messages",),
            missing_code="MODEL_MISSING",
            missing_message="missing model",
        ),
        cwd="/workspace",
    )
    template = SimpleNamespace(
        agent_id="agent-1",
        version=3,
        engine_kind="claude_code",
        sandbox_tenancy=SANDBOX_TENANCY_CONVERSATION,
        sandbox_permission_level="advanced",
        runtime_generation="gen-1",
        mcp_servers={},
        skills=[],
        packages=[],
        artifacts_enabled=False,
        runtime_preparation=RuntimePreparationPlan(model_credential_delivery="provider"),
    )
    workspace_plan = SimpleNamespace(
        subject_kind="deployment_conversation",
        agent_id="agent-1",
        assistant_id=None,
        user_id="u1",
        engine_kind="claude_code",
        cwd="/workspace",
        resume_engine_session_key=None,
    )
    claimed = {
        "sandbox_id": "sbx-warm-42",
        "slot_id": "slot-warm-42",
        "placement": "conversation_box",
        "engine_kind": "claude_code",
        "engine_initialized": engine_initialized,
        "gateway_substitution": False,
        "environment_credential_contract": [],
        "runtime_identity": {
            "home_dir": "/home/agent",
            "linux_user": "agent",
            "workspace_dir": "/workspace",
        },
        "runtime_env": {},
        "runner_port": 0,
    }
    session_row = {
        "session_id": "sess-warm-42",
        "user_id": "u1",
        "session_kind": "agent_chat",
        "agent_id": "agent-1",
        "environment_name": get_settings().environment_name,
    }
    manager = SimpleNamespace(record_startup_allocation=AsyncMock())
    result = await provisioning.claim_prepared_engine_sandbox(
        manager,
        session_id="sess-warm-42",
        assignment_id="assign-42",
        template=template,
        workspace_plan=workspace_plan,
        user_id="u1",
        request=request,
        backend_adapter=SimpleNamespace(name="open_sandbox"),
        credential="passed-cred",
        mcp_vault_write=None,
        vault_enabled=False,
        session_log=None,
        prepared_claim=claimed,
        claimed_sandbox=SimpleNamespace(id="sbx-warm-42"),
        allocation_recorded=True,
        session=session_row,
        model_access=model_access,
    )

    expected_id = "slot-warm-42" if engine_initialized else "sess-warm-42"
    assert len(seen_contexts) == 1
    assert seen_contexts[0].runtime_identity["model_credential_id"] == expected_id
    assert result is not None and result.runtime_identity is not None
    assert result.runtime_identity["model_credential_id"] == expected_id
    if engine_initialized:
        assert seen_contexts[0].model_credential_placeholder == workload_model_placeholder("slot-warm-42")
    else:
        assert seen_contexts[0].model_credential_placeholder == "passed-cred"
