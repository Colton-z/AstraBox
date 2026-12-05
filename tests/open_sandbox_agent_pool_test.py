"""A pooled box that cannot prove isolation is refused before preparation and destroyed
after acquisition.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.agent import client_pool
from astrabox.core.service.orchestrator.runtime_manager import RemoteAgentRuntimeManager
from astrabox.providers.open_sandbox.sandbox import (
    OpenSandboxHandle,
    OpenSandboxSandboxProvider,
)
from astrabox.seams.model import ResolvedModelAccess
from astrabox.seams.sandbox import (
    SandboxClientPoolMember,
    SandboxClientPoolReadiness,
    SandboxClientPoolSpec,
)
from astrabox.seams.sandbox_disposal import SandboxDestruction


def _settings(**overrides: Any) -> SimpleNamespace:
    values = {
        "agent_prewarm_redis_url": "redis://redis.test:6379/0",
        "sandbox_credential_vault_enabled": False,
        "sandbox_ready_timeout_seconds": 30,
        "sandbox_request_timeout_seconds": 15,
        "sandbox_lease_seconds": 3600,
        "sandbox_workspace_volume": "astrabox-workspaces",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _template(**overrides: Any) -> SimpleNamespace:
    values = {
        "agent_id": "agent-1",
        "engine_kind": "claude_code",
        "prepared_capacity": 1,
        "runtime_generation": "a" * 64,
        "sandbox_generation": "a" * 64,
        "client_pool_epoch": "b" * 32,
        "sandbox_backend": "open_sandbox",
        "sandbox_tenancy": "agent",
        "sandbox_permission_level": "advanced",
        "runtime_template_name": "astrabox/sandbox-claude-code:test",
        "networking": {"type": "limited", "allow_mcp_servers": True},
        "skills": [],
        "packages": [],
        "mcp_servers": {},
        "model_config": {
            "base_url": "https://model.test",
            "api_key": "real-model-secret",
        },
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _spec(**overrides: Any) -> SandboxClientPoolSpec:
    values = {
        "pool_name": "astrabox-agent-agent-1-aaaaaaaaaaaa",
        "creation_image": "astrabox/sandbox-claude-code:test",
        "max_idle": 1,
        "idle_timeout_seconds": 3600,
        "preparation_timeout_seconds": 600,
    }
    values.update(overrides)
    return SandboxClientPoolSpec(**values)


@pytest.fixture(autouse=True)
def _stable_provider_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "astrabox.providers.open_sandbox.agent_pool.load_astrabox_settings",
        lambda: _settings(),
    )
    monkeypatch.setattr(
        OpenSandboxSandboxProvider,
        "find_sandbox_by_assignment",
        AsyncMock(return_value=None),
    )


class _FakeSdkSandbox:
    def __init__(self, sandbox_id: str = "sbx-warm") -> None:
        self.id = sandbox_id
        self.metadata_updates: list[dict[str, str]] = []
        self.killed = 0
        self.closed = 0

    async def patch_metadata(self, updates: dict[str, str]) -> None:
        self.metadata_updates.append(dict(updates))

    async def kill(self) -> None:
        self.killed += 1

    async def close(self) -> None:
        self.closed += 1


async def _creator(_member: SandboxClientPoolMember) -> OpenSandboxHandle:
    return OpenSandboxHandle(_FakeSdkSandbox("created"))


async def _preparer(_handle: Any) -> None:
    return None


# Platform-owned pool composition and claim.


class _PlatformProvider:
    name = "open_sandbox"
    supports_client_pool = True

    def client_pool_readiness(self) -> SandboxClientPoolReadiness:
        return SandboxClientPoolReadiness(available=True)

    def workspace_route(self) -> Any:
        from astrabox.providers.open_sandbox.workspace_route.mergerfs import workspace_router

        return workspace_router

    def __init__(self) -> None:
        self.created_specs: list[Any] = []
        self.events: list[str] = []
        self.acquired: Any = None
        self.confirmed: list[str] = []

    def fit_resources(self, limits: Any, requests: Any) -> tuple[dict[str, str], dict[str, str]]:
        return dict(limits), dict(requests)

    async def create_sandbox(self, spec: Any) -> OpenSandboxHandle:
        self.created_specs.append(spec)
        return OpenSandboxHandle(_FakeSdkSandbox("base-box"))

    async def find_sandbox_by_assignment(self, _assignment_id: str) -> None:
        return None

    async def acquire_client_pool(self, _spec: Any) -> Any:
        self.events.append("acquire")
        return self.acquired

    async def adopt_sandbox_identity(
        self,
        _handle: Any,
        *,
        session_id: str,
        assignment_id: str,
    ) -> None:
        self.events.append(f"adopt:{session_id}:{assignment_id}")

    async def read_isolation_capability(self, sandbox_id: str) -> Any:
        self.events.append(f"isolation:{sandbox_id}")
        return SimpleNamespace(available=True, detail=None)

    async def confirm_destroyed(self, sandbox_id: str) -> SandboxDestruction:
        self.confirmed.append(sandbox_id)
        return SandboxDestruction.confirmed_gone(sandbox_id, detail="gone")

    async def describe_sandbox(self, _sandbox_id: str) -> Any:
        return SimpleNamespace(metadata={})


class _Adapter:
    def sandbox_request(self, *, template: Any, model_access: Any) -> Any:
        return SimpleNamespace(
            credential=object(),
            required_network_hosts=("engine.vendor.test",),
            cwd="/workspace",
            entrypoint=("/opt/astrabox/start",),
            env={"PUBLIC_SETTING": "yes"},
            credential_env_var="MODEL_API_KEY",
            cwd_env_var="ASTRABOX_WORKSPACE",
            publish_ports=(8000,),
            wait_for_inbox_service_port=8000,
            platform_mcp_servers_env=(),
        )

    @property
    def capabilities(self) -> Any:
        return SimpleNamespace(session_log=None)


class _RuntimeManager(RemoteAgentRuntimeManager):
    def __init__(self) -> None:
        super().__init__(sessions_repo=SimpleNamespace(record_startup_allocation=AsyncMock()))

    def resolve_model_access(self, config: dict[str, Any]) -> ResolvedModelAccess:
        return ResolvedModelAccess(
            configuration=dict(config),
            base_url="https://model.test",
            model_name="model",
            credential="real-model-secret",
            credential_kind="bearer",
            endpoint_provider="test",
        )


async def test_platform_preparer_refuses_a_box_without_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _PlatformProvider()

    async def unavailable(_sandbox_id: str) -> Any:
        return SimpleNamespace(available=False, detail="user namespaces disabled")

    provider.read_isolation_capability = unavailable  # type: ignore[method-assign]
    plugins = AsyncMock()
    skills = AsyncMock()
    monkeypatch.setattr(client_pool, "load_astrabox_settings", lambda: _settings())
    monkeypatch.setattr(client_pool, "describe_model_access", AsyncMock(side_effect=lambda access: access))
    monkeypatch.setattr(client_pool, "sandbox_for_template", lambda _template: provider)
    monkeypatch.setattr(client_pool, "get_engine_adapter", lambda _kind: _Adapter())
    monkeypatch.setattr(client_pool, "resolve_runtime_profile", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(client_pool, "probe_sandbox_runtime_profile", AsyncMock())
    monkeypatch.setattr(client_pool, "prepare_agent_runtime_plugin_cache", plugins)
    monkeypatch.setattr(client_pool, "prepare_agent_runtime_skill_cache", skills)

    plan = await client_pool.build_agent_client_pool_plan(
        _template(), runtime_manager=_RuntimeManager()
    )
    assert plan is not None
    with pytest.raises(APIError) as caught:
        await plan.preparer(OpenSandboxHandle(_FakeSdkSandbox("base-box")))

    assert caught.value.code == "SANDBOX_ISOLATION_UNSUPPORTED"
    assert "user namespaces disabled" in caught.value.message
    plugins.assert_not_awaited()
    skills.assert_not_awaited()


async def test_platform_destroys_an_acquired_box_that_lost_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _PlatformProvider()
    provider.acquired = OpenSandboxHandle(_FakeSdkSandbox("pooled-box"))

    async def unavailable(_sandbox_id: str) -> Any:
        provider.events.append("isolation:pooled-box")
        return SimpleNamespace(available=False, detail="isolation disappeared")

    provider.read_isolation_capability = unavailable  # type: ignore[method-assign]
    plan = client_pool.AgentClientPoolPlan(
        backend_name=provider.name,
        spec=_spec(),
        creator=_creator,
        preparer=_preparer,
    )
    monkeypatch.setattr(
        client_pool,
        "ensure_agent_client_pool",
        AsyncMock(return_value=plan),
    )
    monkeypatch.setattr(client_pool, "sandbox_for_name", lambda _name: provider)

    with pytest.raises(APIError) as caught:
        await client_pool.acquire_agent_client_pool(
            _template(),
            runtime_manager=_RuntimeManager(),
            session_id="session-7",
            assignment_id="assignment-7",
        )

    assert caught.value.code == "SANDBOX_ISOLATION_UNSUPPORTED"
    assert provider.events == [
        "acquire",
        "adopt:agent-runtime:agent-1:assignment-7",
        "isolation:pooled-box",
    ]
    assert provider.confirmed == ["pooled-box"]


async def test_conversation_prepare_member_failure_deletes_prepublished_mcp_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When prepare_member fails after create_member, its pre-published prepared_slot binding must be deleted."""
    from astrabox.core.service.orchestrator.agent import prepared_slots
    from astrabox.core.service.orchestrator.engine import provisioning
    from astrabox.core.service.orchestrator.runtime import storage
    from astrabox.core.service.orchestrator.runtime.storage import mounts
    from astrabox.core.service.orchestrator.workspace import deployment_conversation

    provider = _PlatformProvider()
    published: list[str] = []
    deleted: list[str] = []

    async def fake_publish(_template: Any, *, agent_id: str, slot_id: str, sandbox_id: str, sandbox_backend: str) -> None:
        published.append(slot_id)

    async def fake_delete(slot_id: str) -> None:
        deleted.append(slot_id)

    monkeypatch.setattr(client_pool, "load_astrabox_settings", lambda: _settings())
    monkeypatch.setattr(client_pool, "describe_model_access", AsyncMock(side_effect=lambda access: access))
    monkeypatch.setattr(client_pool, "sandbox_for_template", lambda _template: provider)
    monkeypatch.setattr(client_pool, "get_engine_adapter", lambda _kind: _Adapter())
    monkeypatch.setattr(client_pool, "resolve_runtime_profile", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(client_pool, "probe_sandbox_runtime_profile", AsyncMock())
    monkeypatch.setattr(client_pool, "prepare_agent_runtime_plugin_cache", AsyncMock())
    monkeypatch.setattr(client_pool, "prepare_agent_runtime_skill_cache", AsyncMock())
    monkeypatch.setattr(
        client_pool,
        "synchronize_prepared_resources",
        AsyncMock(
            side_effect=APIError(
                code="AGENT_RUNTIME_GENERATION_CONFLICT",
                message="version mismatch",
                status_code=409,
            )
        ),
    )
    monkeypatch.setattr(prepared_slots, "_publish_prepared_platform_mcp_binding", fake_publish)
    monkeypatch.setattr(prepared_slots, "_delete_prepared_platform_mcp_binding", fake_delete)
    monkeypatch.setattr(provisioning, "plan_workspace_mounts", AsyncMock(return_value=()))
    monkeypatch.setattr(
        provisioning,
        "resolve_model_credential_delivery",
        lambda **_kwargs: ("cred", None, None),
    )
    monkeypatch.setattr(
        provisioning,
        "resolve_prepared_environment_credentials",
        AsyncMock(return_value=(None, {})),
    )
    monkeypatch.setattr(
        provisioning,
        "sandbox_create_resources",
        lambda *_args, **_kwargs: ({"cpu": "1", "memory": "1Gi"}, {"cpu": "1", "memory": "1Gi"}),
    )
    monkeypatch.setattr(provisioning, "workspace_is_ready", AsyncMock())
    monkeypatch.setattr(storage, "mint_workspace_id", lambda: "ws-pool-1")
    monkeypatch.setattr(
        deployment_conversation,
        "build_conversation_identity",
        lambda **_kwargs: {"workspace_dir": "/workspace"},
    )
    monkeypatch.setattr(
        mounts,
        "create_sandbox_with_storage",
        AsyncMock(return_value=OpenSandboxHandle(_FakeSdkSandbox("conv-box-1"))),
    )

    plan = await client_pool.build_agent_client_pool_plan(
        _template(sandbox_tenancy="conversation"),
        runtime_manager=_RuntimeManager(),
    )
    assert plan is not None
    member = SandboxClientPoolMember(
        pool_name=plan.spec.pool_name,
        session_id="pool-sess-1",
        assignment_id="assign-1",
    )
    handle = await plan.creator(member)
    assert len(published) == 1
    assert deleted == []

    with pytest.raises(APIError) as caught:
        await plan.preparer(handle)
    assert caught.value.code == "AGENT_RUNTIME_GENERATION_CONFLICT"
    assert deleted == published


async def test_conversation_prepare_member_failure_falls_back_to_sandbox_metadata_for_binding_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If prepare_member runs without an in-memory create entry, look up workload_id from sandbox metadata."""
    from astrabox.core.service.orchestrator.agent import prepared_slots

    provider = _PlatformProvider()
    provider.describe_sandbox = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(
            metadata={
                client_pool.CLIENT_POOL_WORKLOAD_ID_METADATA_KEY: "slot-from-meta",
                client_pool.CLIENT_POOL_WORKSPACE_ID_METADATA_KEY: "ws-meta",
            }
        )
    )
    deleted: list[str] = []

    async def fake_delete(slot_id: str) -> None:
        deleted.append(slot_id)

    monkeypatch.setattr(client_pool, "load_astrabox_settings", lambda: _settings())
    monkeypatch.setattr(client_pool, "describe_model_access", AsyncMock(side_effect=lambda access: access))
    monkeypatch.setattr(client_pool, "sandbox_for_template", lambda _template: provider)
    monkeypatch.setattr(client_pool, "get_engine_adapter", lambda _kind: _Adapter())
    monkeypatch.setattr(client_pool, "resolve_runtime_profile", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        client_pool,
        "probe_sandbox_runtime_profile",
        AsyncMock(side_effect=RuntimeError("probe failed")),
    )
    monkeypatch.setattr(prepared_slots, "_delete_prepared_platform_mcp_binding", fake_delete)

    plan = await client_pool.build_agent_client_pool_plan(
        _template(sandbox_tenancy="conversation"),
        runtime_manager=_RuntimeManager(),
    )
    assert plan is not None
    with pytest.raises(RuntimeError, match="probe failed"):
        await plan.preparer(OpenSandboxHandle(_FakeSdkSandbox("conv-box-meta")))
    assert deleted == ["slot-from-meta"]


async def test_shared_prepare_member_post_seat_conflict_deletes_prepared_seat_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When assert_prepared_resources_current fails after prepare_pool_seats, clean up seat bindings."""
    from astrabox.core.service.orchestrator.agent import prepared_slots

    provider = _PlatformProvider()
    deleted: list[str] = []

    async def fake_delete_safely(slot_id: str) -> None:
        deleted.append(slot_id)

    monkeypatch.setattr(client_pool, "load_astrabox_settings", lambda: _settings())
    monkeypatch.setattr(client_pool, "describe_model_access", AsyncMock(side_effect=lambda access: access))
    monkeypatch.setattr(client_pool, "sandbox_for_template", lambda _template: provider)
    monkeypatch.setattr(client_pool, "get_engine_adapter", lambda _kind: _Adapter())
    monkeypatch.setattr(client_pool, "resolve_runtime_profile", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(client_pool, "probe_sandbox_runtime_profile", AsyncMock())
    monkeypatch.setattr(client_pool, "prepare_agent_runtime_plugin_cache", AsyncMock())
    monkeypatch.setattr(client_pool, "prepare_agent_runtime_skill_cache", AsyncMock())
    monkeypatch.setattr(client_pool, "synchronize_prepared_resources", AsyncMock())
    monkeypatch.setattr(
        prepared_slots,
        "prepare_pool_seats",
        AsyncMock(return_value=[{"slot_id": "seat-1"}, {"slot_id": "seat-2"}]),
    )
    monkeypatch.setattr(prepared_slots, "_delete_prepared_binding_safely", fake_delete_safely)
    monkeypatch.setattr(
        client_pool,
        "assert_prepared_resources_current",
        AsyncMock(
            side_effect=APIError(
                code="AGENT_RUNTIME_GENERATION_CONFLICT",
                message="superseded",
                status_code=409,
            )
        ),
    )

    plan = await client_pool.build_agent_client_pool_plan(
        _template(sandbox_tenancy="agent"),
        runtime_manager=_RuntimeManager(),
    )
    assert plan is not None
    with pytest.raises(APIError) as caught:
        await plan.preparer(OpenSandboxHandle(_FakeSdkSandbox("shared-box-1")))
    assert caught.value.code == "AGENT_RUNTIME_GENERATION_CONFLICT"
    assert deleted == ["seat-1", "seat-2"]
