"""Compose an Agent's base-box pool from platform declarations.

OpenSandbox's client-pool SDK owns the distributed mechanism: leader election,
Redis coordination, replenishment, retries, atomic acquisition and retirement.
This module owns the product recipe handed to that mechanism.  It is the only
side that knows what an Agent box must contain, which workspace root it mounts,
and which runtime capabilities it must prove before becoming inventory.

The pool owns physical boxes, not Sessions, and its preparer completes every
prepared unit before a box is published: with conversation tenancy the box's
one engine, which the claiming Session takes with the whole box; with Agent
tenancy seats within its requested capacity and the box's memory, taken with
the box and handed out one per conversation. Both use the same engine
preparation and activation seam, and replenishment, the replica that does it
and idle expiry are the pool's for both.
"""

from __future__ import annotations

from astrabox.seams.model import describe_model_access
from astrabox.seams.runtime_preparation import runtime_preparation_plan

from astrabox.core.service.orchestrator.runtime.skill_sources import normalize_skills

import asyncio
import contextlib
import inspect
import re
import time
import uuid
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.config.settings import get_settings
from astrabox.observability.startup import startup_stage
from astrabox.core.service.orchestrator.runtime.preparation import (
    assert_prepared_resources_current, synchronize_prepared_resources,
)
from astrabox.core.service.orchestrator.engine.registry import get_engine_adapter
from astrabox.core.service.orchestrator.runtime.conversation_identity import (
    prepare_agent_runtime_skill_cache,
)
from astrabox.core.service.orchestrator.runtime.mcp_servers import (
    sandbox_mcp_egress_hosts,
)
from astrabox.core.service.orchestrator.runtime.packages import (
    package_egress_hosts,
)
from astrabox.core.service.orchestrator.runtime.runtime_profile import (
    probe_sandbox_runtime_profile,
    resolve_runtime_profile,
    resolve_sandbox_container_engine,
    resolve_sandbox_mounts,
    resolve_sandbox_networks,
    resolve_sandbox_permission_level,
    resolve_sandbox_tenancy,
)
from astrabox.core.service.orchestrator.runtime.sandbox_client import (
    extract_sandbox_id,
    get_underlying_sandbox,
)
from astrabox.core.service.orchestrator.runtime.storage import (
    prepare_agent_runtime_plugin_cache,
)
from astrabox.providers.sandbox_image import sandbox_boot_env
from astrabox.seams.sandbox import (
    SANDBOX_TENANCY_AGENT,
    SANDBOX_TENANCY_CONVERSATION,
    SandboxAllocation,
    SandboxClientPoolCreator,
    SandboxClientPoolDiscarder,
    SandboxClientPoolMember,
    SandboxClientPoolPreparer,
    SandboxClientPoolSpec,
    SandboxCreateSpec,
    sandbox_for_name,
    sandbox_for_template,
)

logger = get_logger(__name__)

_PREPARE_TIMEOUT_SECONDS = 600
_POOL_NAME_PART_RE = re.compile(r"[^a-z0-9-]+")

# Where an Agent read carries the durable cleanup address of the supplier
# namespace serving it. Both values live together: a pool name is meaningful
# only to the backend that created it, especially after the RuntimeProfile
# changes provider.
CLIENT_POOL_NAME_FIELD = "_client_pool_name"
CLIENT_POOL_BACKEND_FIELD = "_client_pool_backend"

# Platform claim facts carried by the physical box itself. OpenSandbox treats
# these as opaque metadata; their meaning and lifecycle remain in AstraBox.
CLIENT_POOL_WORKLOAD_ID_METADATA_KEY = "astrabox.prepared-workload-id"
CLIENT_POOL_WORKSPACE_ID_METADATA_KEY = "astrabox.workspace-id"


def agent_client_pool_first_member_timeout_seconds() -> float:
    """The full supplier window for publishing a pool's first member."""

    settings = load_astrabox_settings()
    return float(
        int(settings.sandbox_ready_timeout_seconds) + _PREPARE_TIMEOUT_SECONDS
    )


def _value(subject: Any, key: str, default: Any = None) -> Any:
    if isinstance(subject, dict):
        return subject.get(key, default)
    return getattr(subject, key, default)


def prepared_capacity(template: Any) -> int:
    """The prepared capacity this Environment actually uses, preserving authored capacity."""

    if not get_settings().agent_prewarm_enabled:
        return 0
    return int(_value(template, "prepared_capacity", 0) or 0)


def _pool_size(template: Any, *, conversation_owned: bool) -> int:
    """Pool boxes that hold the Agent's prepared capacity.

    A conversation box is one unit. An Agent box carries as many seats as its
    memory held when the latest one was prepared; until a box has reported
    that, the pool keeps one, so a large capacity is not first met with one box
    per unit.
    """

    capacity = prepared_capacity(template)
    if conversation_owned:
        return capacity
    seats = int(_value(template, "seats_per_box", 0) or 0)
    return -(-capacity // seats) if seats > 0 else 1


def _pool_name(agent_id: str, epoch: str) -> str:
    safe = _POOL_NAME_PART_RE.sub("-", agent_id.lower()).strip("-") or "agent"
    return f"astrabox-agent-{safe[:16]}-{epoch}"


def _acquire_min_remaining_ttl_seconds(
    idle_timeout_seconds: int,
    *,
    conversation_owned: bool,
    live_timeout_seconds: int | None = None,
) -> int:
    """Reserve a pre-expiry window to empty live unclaimed workspaces before box TTL."""

    if not conversation_owned or idle_timeout_seconds <= 60:
        return 0
    if live_timeout_seconds is None:
        live_timeout_seconds = int(
            getattr(load_astrabox_settings(), "workspace_reclaim_live_timeout_seconds", 60) or 60
        )
    target = max(120, int(live_timeout_seconds) + 30)
    return min(target, idle_timeout_seconds // 4)


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    param = params.get(name)
    if param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    ):
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


async def _reclaim_live_best_effort(
    *,
    backend: Any,
    sandbox_id: str,
    sandbox: Any | None = None,
    workspace_id: str | None = None,
) -> None:
    from astrabox.core.service.orchestrator.runtime.storage.reclaim import (
        reclaim_live_sandbox_workspace,
    )

    try:
        await reclaim_live_sandbox_workspace(
            backend=backend,
            sandbox_id=sandbox_id,
            sandbox=sandbox,
            workspace_id=workspace_id,
        )
    except Exception as exc:
        logger.warning(
            "best-effort unclaimed workspace reclaim failed: sandbox=%s workspace=%s err=%s",
            sandbox_id,
            workspace_id or "",
            exc,
        )


def _pool_discarder(backend: Any) -> SandboxClientPoolDiscarder:
    async def discard(sandbox_id: str) -> None:
        await _reclaim_live_best_effort(backend=backend, sandbox_id=sandbox_id)

    return discard


@dataclass(frozen=True)
class AgentClientPoolPlan:
    """One immutable SDK-pool namespace and its platform callbacks."""

    backend_name: str
    spec: SandboxClientPoolSpec
    creator: SandboxClientPoolCreator
    preparer: SandboxClientPoolPreparer
    discarder: SandboxClientPoolDiscarder | None = None


@dataclass(frozen=True)
class AgentClientPoolClaim:
    """One atomically removed supplier member and its platform claim facts."""

    sandbox: Any
    sandbox_id: str
    pool_name: str
    workload_id: str | None = None
    workspace_id: str | None = None
    expires_at: datetime | None = None
    prepared_runtime_receipt: Mapping[str, Any] | None = None
    allocation_recorded: bool = False


def conversation_pool_receipt(
    metadata: Mapping[str, str],
) -> tuple[str, str] | None:
    """Read the platform receipt from a conversation-pool box.

    No receipt means this sandbox came from the ordinary cold-create path. A
    partial receipt is corruption: neither a workspace nor a workload identity
    can safely be guessed from the other.
    """

    workload_id = str(metadata.get(CLIENT_POOL_WORKLOAD_ID_METADATA_KEY) or "").strip()
    workspace_id = str(metadata.get(CLIENT_POOL_WORKSPACE_ID_METADATA_KEY) or "").strip()
    if not workload_id and not workspace_id:
        return None
    if not workload_id or not workspace_id:
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message="client-pool sandbox carries an incomplete platform claim receipt",
            status_code=500,
        )
    return workload_id, workspace_id


async def build_agent_client_pool_plan(
    template: Any,
    *,
    runtime_manager: Any,
    agent_repo: Any | None = None,
) -> AgentClientPoolPlan | None:
    """Build the one base-box pool for an enabled Agent generation."""

    if prepared_capacity(template) <= 0:
        return None
    tenancy = resolve_sandbox_tenancy(template)
    conversation_owned = tenancy == SANDBOX_TENANCY_CONVERSATION

    agent_id = str(_value(template, "agent_id", "") or "").strip()
    generation = str(_value(template, "sandbox_generation", "") or "").strip()
    epoch = str(_value(template, "client_pool_epoch", "") or "").strip()
    engine_kind = str(_value(template, "engine_kind", "") or "").strip()
    if not agent_id or not generation or not epoch or not engine_kind:
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message=(
                "client-pool preparation requires an Agent id, engine kind, "
                "published sandbox generation and pool lifetime"
            ),
            status_code=500,
        )
    settings = load_astrabox_settings()
    provider = sandbox_for_template(template)
    if not provider.supports_client_pool:
        raise APIError(
            code="AGENT_PREWARM_UNSUPPORTED",
            message=(
                f"sandbox backend {provider.name!r} has no maintained "
                "client-side pool for Agent prewarming"
            ),
            status_code=409,
        )
    readiness = provider.client_pool_readiness()
    if not readiness.available:
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message=(
                f"sandbox backend {provider.name!r} cannot run its client pool in "
                f"this deployment: {readiness.detail}"
            ),
            status_code=500,
        )
    adapter = get_engine_adapter(engine_kind)
    creation_image = str(_value(template, "runtime_template_name", "") or "").strip()
    if not creation_image:
        from astrabox.core.service.orchestrator.runtime.config_resolver import (
            resolve_runtime_template_name,
        )

        creation_image = resolve_runtime_template_name(template)
    idle_timeout_seconds = int(settings.sandbox_lease_seconds)
    spec = SandboxClientPoolSpec(
        pool_name=_pool_name(agent_id, epoch),
        creation_image=creation_image,
        max_idle=_pool_size(template, conversation_owned=conversation_owned),
        idle_timeout_seconds=idle_timeout_seconds,
        preparation_timeout_seconds=_PREPARE_TIMEOUT_SECONDS,
        acquire_min_remaining_ttl_seconds=_acquire_min_remaining_ttl_seconds(
            idle_timeout_seconds, conversation_owned=conversation_owned
        ),
    )
    pending_workloads: dict[str, str] = {}
    pending_workspaces: dict[str, str] = {}

    async def create_member(member: SandboxClientPoolMember) -> Any:
        from astrabox.core.service.orchestrator.engine import transcript_mirror
        from astrabox.core.service.orchestrator.engine.provisioning import (
            plan_workspace_mounts,
            resolve_model_credential_delivery,
            resolve_prepared_environment_credentials,
            sandbox_create_resources,
            workspace_is_ready,
            workspace_ref_for_subject,
        )
        from astrabox.core.service.orchestrator.runtime.storage import (
            mint_workspace_id,
        )
        from astrabox.core.service.orchestrator.workspace.deployment_conversation import (
            build_conversation_identity,
        )
        from astrabox.core.service.orchestrator.runtime.mcp_credentials import (
            resolve_agent_mcp_credential_plan,
        )

        model_access = await describe_model_access(
            runtime_manager.resolve_model_access(dict(_value(template, "model_config", {}) or {}))
        )
        request = adapter.sandbox_request(
            template=template,
            model_access=model_access,
        )
        vault_enabled = bool(settings.sandbox_credential_vault_enabled)
        mcp_plan = None if not vault_enabled and runtime_preparation_plan(template).session_bound else await resolve_agent_mcp_credential_plan(
            template=template,
            vault_enabled=vault_enabled,
        )
        workload_id = (
            f"slot-{uuid.uuid4().hex}"
            if conversation_owned
            else member.assignment_id
        )
        from astrabox.core.service.orchestrator.engine.platform_mcp import request_with_platform_mcp
        from astrabox.core.service.orchestrator.runtime.mcp_servers import prepared_slot_mcp_deployment_id

        if conversation_owned:
            request = request_with_platform_mcp(
                request, template=template, deployment_settings=runtime_manager.deployment_settings,
                deployment_id=prepared_slot_mcp_deployment_id(workload_id),
            )
        credential, network_policy, vault_plan = resolve_model_credential_delivery(
            template=template,
            backend_adapter=provider,
            credential=request.credential,
            additional_vault_write=mcp_plan,
            required_hosts=(
                *tuple(request.required_network_hosts),
                *package_egress_hosts(template),
            ),
            mcp_hosts=tuple(sandbox_mcp_egress_hosts(_value(template, "mcp_servers", None))),
            slot_id=workload_id,
        )
        vault_plan, runtime_env = await resolve_prepared_environment_credentials(
            template,
            slot_id=workload_id,
            vault_enabled=vault_enabled,
            vault_write=vault_plan,
            backend=provider,
        )
        runtime_identity = (
            build_conversation_identity(
                session_id=workload_id,
                agent_id=agent_id,
                template=template,
            )
            if conversation_owned
            else None
        )
        workspace_id = mint_workspace_id() if conversation_owned else None
        subject_kind = (
            "deployment_conversation"
            if conversation_owned
            else "deployment_runtime"
        )
        from astrabox.core.service.orchestrator.runtime.storage.mounts import (
            route_supports_dynamic_submounts,
        )

        planned_mounts = await plan_workspace_mounts(
            subject_kind=subject_kind,
            session_id="",
            workspace_id=workspace_id,
            agent_id=agent_id,
            assistant_id=None,
            user_id=None,
            runtime_identity=runtime_identity,
            dynamic_submounts=(
                not conversation_owned and route_supports_dynamic_submounts(provider)
            ),
        )
        cwd = str(
            request.cwd
            or (runtime_identity or {}).get("workspace_dir")
            or "/workspace"
        ).strip()
        mirror_env = (
            transcript_mirror.deferred_mirror_env()
            if adapter.capabilities.session_log is not None
            else {}
        )
        resource_limits, resource_requests = provider.fit_resources(
            *sandbox_create_resources(template, shared=not conversation_owned)
        )
        create_spec = SandboxCreateSpec(
            session_id=member.session_id,
            assignment_id=member.assignment_id,
            environment_name=get_settings().environment_name,
            resource_limits=resource_limits,
            resource_requests=resource_requests,
            image=spec.creation_image,
            entrypoint=tuple(request.entrypoint),
            cwd=cwd,
            metadata=(
                {
                    CLIENT_POOL_WORKLOAD_ID_METADATA_KEY: workload_id,
                    CLIENT_POOL_WORKSPACE_ID_METADATA_KEY: str(workspace_id),
                }
                if conversation_owned
                else {}
            ),
            env={
                **sandbox_boot_env(
                    shared=not conversation_owned,
                    container_engine=resolve_sandbox_container_engine(template),
                ),
                **dict(request.env),
                **mirror_env,
                **dict(runtime_env),
                **({request.credential_env_var: credential} if request.credential_env_var else {}),
                **({request.cwd_env_var: cwd} if request.cwd_env_var else {}),
            },
            workspace_mounts=planned_mounts,
            publish_ports=tuple(request.publish_ports),
            wait_for_inbox_service_port=request.wait_for_inbox_service_port,
            requires_command_channel=True,
            network_policy=network_policy,
            permission_level=resolve_sandbox_permission_level(template),
            container_engine=resolve_sandbox_container_engine(template),
            networks=resolve_sandbox_networks(template),
            shared_mounts=resolve_sandbox_mounts(template),
            credential_proxy_enabled=vault_enabled,
            vault_write=vault_plan,
        )
        from astrabox.core.service.orchestrator.runtime.storage.mounts import (
            create_sandbox_with_storage,
        )
        from astrabox.persistence.repository.prepared_workspace_repository import (
            PreparedWorkspaceRepository,
        )
        from astrabox.seams.storage import storage_provider

        from astrabox.core.service.orchestrator.agent.prepared_slots import (
            _delete_prepared_platform_mcp_binding,
            _publish_prepared_platform_mcp_binding,
            _suppress_and_log,
        )

        registered_workspace = False
        if conversation_owned and workspace_id and planned_mounts:
            from astrabox.persistence.repository.prepared_workspace_repository import (
                normalize_storage_subpath,
            )

            storage_name = str(getattr(storage_provider(), "name", "") or "").strip()
            await PreparedWorkspaceRepository().register_provisioning(
                workspace_id=str(workspace_id),
                pool_name=spec.pool_name,
                sandbox_backend=str(provider.name),
                storage_provider=storage_name,
                slot_id=workload_id,
                assignment_id=member.assignment_id,
                storage_subpaths=[
                    normalize_storage_subpath(subpath)
                    for _box_path, subpath in planned_mounts
                ],
                box_paths=[box_path for box_path, _subpath in planned_mounts],
            )
            registered_workspace = True

        # Resident engines discover tools during boot, before the provider
        # returns a sandbox id. Discovery needs the Agent, never user authority.
        if conversation_owned:
            await _publish_prepared_platform_mcp_binding(
                template, agent_id=agent_id, slot_id=workload_id,
                sandbox_id="", sandbox_backend=str(provider.name),
            )
        try:
            handle = await create_sandbox_with_storage(
                provider,
                create_spec,
                reason="prepared-conversation" if conversation_owned else "prepared-shared",
            )
        except BaseException as exc:
            if registered_workspace and workspace_id:
                with _suppress_and_log("pool create workspace pending_reclaim", workload_id):
                    await PreparedWorkspaceRepository().mark_pending_reclaim(
                        str(workspace_id),
                        error=f"{type(exc).__name__}: {exc}",
                        retry_after_seconds=30.0,
                    )
            if conversation_owned:
                with _suppress_and_log("pool create binding delete", workload_id):
                    await _delete_prepared_platform_mcp_binding(workload_id)
            raise
        sandbox_id = extract_sandbox_id(handle)
        if registered_workspace and workspace_id and sandbox_id:
            await PreparedWorkspaceRepository().attach_sandbox(
                str(workspace_id), sandbox_id=str(sandbox_id)
            )
        try:
            await workspace_is_ready(
                handle,
                planned_mounts,
                ref=workspace_ref_for_subject(
                    subject_kind=subject_kind,
                    agent_id=agent_id,
                    assistant_id=None,
                    session_id=workload_id if conversation_owned else None,
                ),
                backend=provider,
            )
        except BaseException:
            if registered_workspace and workspace_id and sandbox_id:
                await _reclaim_live_best_effort(
                    backend=provider,
                    sandbox_id=str(sandbox_id),
                    sandbox=handle,
                    workspace_id=str(workspace_id),
                )
            destruction = await provider.confirm_destroyed(sandbox_id)
            if not destruction.confirmed:
                logger.error(
                    "client-pool candidate cleanup was not confirmed: pool=%s sandbox=%s detail=%s",
                    spec.pool_name,
                    sandbox_id,
                    destruction.detail,
                )
            if conversation_owned:
                with _suppress_and_log("pool candidate binding delete", workload_id):
                    await _delete_prepared_platform_mcp_binding(workload_id)
            raise
        if conversation_owned:
            pending_workloads[sandbox_id] = workload_id
            if registered_workspace and workspace_id:
                pending_workspaces[sandbox_id] = str(workspace_id)
        return handle

    async def prepare_member(handle: Any) -> None:
        from astrabox.core.service.orchestrator.agent.prepared_slots import (
            _delete_prepared_binding_safely,
            _delete_prepared_platform_mcp_binding,
            _suppress_and_log,
        )

        sandbox_id = extract_sandbox_id(handle)
        prepared_seats: list[dict[str, Any]] = []
        try:
            profile = resolve_runtime_profile(
                template,
                session_kind="agent_chat",
                engine_kind=engine_kind,
            )
            await probe_sandbox_runtime_profile(handle, profile)
            if tenancy == SANDBOX_TENANCY_AGENT:
                capability = await provider.read_isolation_capability(sandbox_id)
                if not capability.available:
                    raise APIError(
                        code="SANDBOX_ISOLATION_UNSUPPORTED",
                        message=(
                            f"sandbox {sandbox_id!r} cannot carry the "
                            "Agent's shared conversations: "
                            f"{capability.detail or 'isolation capability unavailable'}"
                        ),
                        status_code=409,
                    )
            await asyncio.gather(
                prepare_agent_runtime_plugin_cache(
                    handle,
                    template,
                    get_underlying_sandbox_fn=get_underlying_sandbox,
                ),
                prepare_agent_runtime_skill_cache(
                    get_underlying_sandbox(handle),
                    normalize_skills(_value(template, "skills", [])),
                ),
            )
            await synchronize_prepared_resources(
                template, get_underlying_sandbox(handle),
                timeout_seconds=_PREPARE_TIMEOUT_SECONDS, agent_repo=agent_repo,
            )
            if conversation_owned:
                from astrabox.core.service.orchestrator.agent.runtime_preparation import prepare_pool_runtime

                await prepare_pool_runtime(handle, template=template, manager=runtime_manager)
            else:
                from astrabox.core.service.orchestrator.agent.prepared_slots import prepare_pool_seats

                prepared_seats = await prepare_pool_seats(
                    handle, template=template, runtime_manager=runtime_manager
                )
            await assert_prepared_resources_current(template, agent_repo=agent_repo)
        except BaseException:
            if conversation_owned:
                slot_id = pending_workloads.pop(sandbox_id, None)
                tracked_workspace_id = pending_workspaces.pop(sandbox_id, None)
                if slot_id is None or tracked_workspace_id is None:
                    handle_meta = getattr(handle, "metadata", None)
                    placement = (
                        conversation_pool_receipt(handle_meta)
                        if isinstance(handle_meta, Mapping)
                        else None
                    )
                    if placement is None:
                        descriptor = None
                        with _suppress_and_log("pool prepare slot metadata lookup", sandbox_id):
                            descriptor = await provider.describe_sandbox(sandbox_id)
                        descriptor_meta = getattr(descriptor, "metadata", None)
                        placement = (
                            conversation_pool_receipt(descriptor_meta)
                            if isinstance(descriptor_meta, Mapping)
                            else None
                        )
                    if placement is not None:
                        if slot_id is None:
                            slot_id = placement[0]
                        if tracked_workspace_id is None:
                            tracked_workspace_id = placement[1]
                if tracked_workspace_id and sandbox_id:
                    await _reclaim_live_best_effort(
                        backend=provider,
                        sandbox_id=str(sandbox_id),
                        sandbox=handle,
                        workspace_id=tracked_workspace_id,
                    )
                if slot_id:
                    with _suppress_and_log("pool prepare binding delete", slot_id):
                        await _delete_prepared_platform_mcp_binding(slot_id)
            elif prepared_seats:
                await asyncio.gather(
                    *(
                        _delete_prepared_binding_safely(str(seat.get("slot_id") or ""))
                        for seat in prepared_seats
                    )
                )
            raise
        else:
            pending_workloads.pop(sandbox_id, None)
            tracked_workspace_id = pending_workspaces.pop(sandbox_id, None)
            if conversation_owned and tracked_workspace_id:
                from astrabox.persistence.repository.prepared_workspace_repository import (
                    PreparedWorkspaceRepository,
                )

                await PreparedWorkspaceRepository().mark_ready(
                    tracked_workspace_id, sandbox_id=sandbox_id or None
                )

    return AgentClientPoolPlan(
        backend_name=str(provider.name),
        spec=spec,
        creator=create_member,
        preparer=prepare_member,
        discarder=_pool_discarder(provider) if conversation_owned else None,
    )


async def _record_agent_client_pool(
    template: Any,
    plan: AgentClientPoolPlan,
    *,
    agent_repo: Any | None,
) -> None:
    """Record a namespace as the Agent's before anything starts it.

    A started namespace keeps its boxes until it is retired, and retirement
    finds namespaces only through the Agent's runtime record. The write that
    records this namespace also keeps the one it displaces for retirement, so
    every namespace any path starts stays named until it is retired, whichever
    Agent writes land around its start. A namespace for a lifetime the Agent
    does not carry is refused: another generation superseded it.
    """

    from astrabox.persistence.repository.agent_repository import AgentRepository

    agent_id = str(_value(template, "agent_id", "") or "").strip()
    epoch = str(_value(template, "client_pool_epoch", "") or "").strip()
    name = plan.spec.pool_name
    if _value(template, "_recorded_client_pool", None) == (epoch, name, plan.backend_name):
        return
    repo = agent_repo if agent_repo is not None else AgentRepository()
    outcome = await repo.record_client_pool(
        agent_id, client_pool_epoch=epoch, name=name, backend=plan.backend_name
    )
    if outcome == "missing":
        raise APIError(
            code="AGENT_NOT_FOUND",
            message=f"Agent {agent_id!r} disappeared before client pool {name!r} started",
            status_code=404,
        )
    if outcome == "superseded":
        raise APIError(
            code="AGENT_RUNTIME_GENERATION_CONFLICT",
            message=(
                f"client pool {name!r} belongs to a superseded runtime "
                f"generation of Agent {agent_id!r}; retry with the current "
                "Agent definition"
            ),
            status_code=409,
        )


def _startup_step(session_id: str | None, stage: str) -> AbstractContextManager[None]:
    """Time ``stage`` as a stage of the Session startup waiting on it, if any."""

    return startup_stage(session_id, stage) if session_id else nullcontext()


async def ensure_agent_client_pool(
    template: Any,
    *,
    runtime_manager: Any,
    agent_repo: Any | None = None,
    session_id: str | None = None,
) -> AgentClientPoolPlan | None:
    """Record, then start or join, the supplier pool for the current Agent generation.

    ``session_id`` names the Session whose startup waits on this pool; the
    record and the supplier start are then logged as two of its startup stages.
    """

    plan = await build_agent_client_pool_plan(
        template,
        runtime_manager=runtime_manager,
        agent_repo=agent_repo,
    )
    if plan is None:
        return None
    with _startup_step(session_id, "client_pool_record"):
        await _record_agent_client_pool(template, plan, agent_repo=agent_repo)
    provider = sandbox_for_name(plan.backend_name)
    creator, preparer = _stored_definition_callbacks(
        plan,
        agent_id=str(_value(template, "agent_id", "") or "").strip(),
        runtime_manager=runtime_manager,
        agent_repo=agent_repo,
    )
    with _startup_step(session_id, "client_pool_ensure"):
        if plan.discarder is not None and _accepts_kwarg(provider.ensure_client_pool, "discarder"):
            await provider.ensure_client_pool(
                plan.spec, creator=creator, preparer=preparer, discarder=plan.discarder
            )
        else:
            await provider.ensure_client_pool(plan.spec, creator=creator, preparer=preparer)
    return plan


async def _stored_agent_definition(agent_id: str, *, agent_repo: Any | None) -> Any | None:
    """The Agent's runtime view as it is stored now; None once the Agent is gone."""

    from astrabox.core.service.orchestrator.agent_config_service import AgentConfigService
    from astrabox.persistence.repository.agent_repository import AgentRepository
    from astrabox.persistence.repository.runtime_profile_repository import (
        RuntimeProfileRepository,
    )

    return await AgentConfigService(
        agent_repo if agent_repo is not None else AgentRepository(),
        RuntimeProfileRepository(),
    ).resolve_agent_harness(agent_id)


def _stored_definition_callbacks(
    plan: AgentClientPoolPlan,
    *,
    agent_id: str,
    runtime_manager: Any,
    agent_repo: Any | None,
) -> tuple[SandboxClientPoolCreator, SandboxClientPoolPreparer]:
    """The supplier callbacks of ``plan``'s pool, which make each member from the stored Agent.

    A pool lives for one runtime generation, and the Agent's definition can
    change within it: an edit that leaves the runtime alone advances the
    version and keeps the pool, while prepared resources belong to a version.
    The supplier keeps the callbacks a pool started with and replenishes on
    whichever replica holds the pool's primary lock, which need not be the one
    that saved the edit. Each member therefore reads the stored definition when
    its creation starts, is refused unless that definition names this pool,
    and is prepared by the plan that created it.
    """

    preparers: dict[str, SandboxClientPoolPreparer] = {}

    async def create(member: SandboxClientPoolMember) -> Any:
        template = await _stored_agent_definition(agent_id, agent_repo=agent_repo)
        current = (
            None
            if template is None
            else await build_agent_client_pool_plan(
                template, runtime_manager=runtime_manager, agent_repo=agent_repo
            )
        )
        if current is None or (current.backend_name, current.spec.pool_name) != (
            plan.backend_name,
            plan.spec.pool_name,
        ):
            raise APIError(
                code="AGENT_RUNTIME_GENERATION_CONFLICT",
                message=(
                    f"client pool {plan.spec.pool_name!r} no longer serves the stored "
                    f"definition of Agent {agent_id!r}"
                ),
                status_code=409,
            )
        handle = await current.creator(member)
        preparers[extract_sandbox_id(handle) or ""] = current.preparer
        return handle

    async def prepare(handle: Any) -> None:
        sandbox_id = extract_sandbox_id(handle) or ""
        member_preparer = preparers.pop(sandbox_id, None)
        if member_preparer is None:
            raise APIError(
                code="AGENT_PREWARM_CONFIG_INVALID",
                message=(
                    f"client pool {plan.spec.pool_name!r} did not create sandbox "
                    f"{sandbox_id!r}"
                ),
                status_code=500,
            )
        await member_preparer(handle)

    return create, prepare


async def acquire_agent_client_pool(
    template: Any,
    *,
    runtime_manager: Any,
    session_id: str | None,
    assignment_id: str,
) -> AgentClientPoolClaim | None:
    """Take a base box for a Session startup or an input-free Agent slot.

    ``session_id=None`` means no Session exists yet. Agent slot preparation
    retains its existing Agent placement ledger rather than inventing a Session.
    """

    plan = await ensure_agent_client_pool(
        template,
        runtime_manager=runtime_manager,
        session_id=session_id,
    )
    if plan is None:
        return None
    from astrabox.core.service.orchestrator.agent.runtime_generation import (
        agent_runtime_owner_id,
    )

    provider = sandbox_for_name(plan.backend_name)
    with _startup_step(session_id, "warm_pool_acquire"):
        handle = await provider.acquire_client_pool(plan.spec)
    if handle is None:
        if session_id is not None and resolve_sandbox_tenancy(template) == SANDBOX_TENANCY_CONVERSATION:
            from astrabox.core.service.orchestrator.agent.prepared_capacity import (
                record_prepared_capacity_miss,
            )

            await record_prepared_capacity_miss(
                str(_value(template, "agent_id", "") or "").strip(),
                tenancy=SANDBOX_TENANCY_CONVERSATION,
                session_id=session_id,
            )
        return None
    sandbox_id = extract_sandbox_id(handle)
    logger.info(
        "warm_pool_acquire_returned session_id=%s sandbox_id=%s pool=%s assignment_id=%s at_unix_ms=%d",
        session_id or "",
        sandbox_id,
        plan.spec.pool_name,
        assignment_id,
        int(time.time() * 1000),
    )
    allocation_recorded = False
    expires_at: datetime | None = None
    prepared_runtime_receipt: Mapping[str, Any] | None = None
    tenancy = resolve_sandbox_tenancy(template)
    workload_id: str | None = None
    workspace_id: str | None = None
    try:
        # The supplier identity protects an idle box from inventory reaping.
        # Publish its startup owner before replacing that identity: its physical
        # creation time may be hours older than this acquisition.
        if session_id is not None:
            await runtime_manager.record_startup_allocation(
                session_id,
                SandboxAllocation(
                    sandbox_id=sandbox_id,
                    sandbox_backend=plan.backend_name,
                    scope="sandbox",
                ),
            )
            allocation_recorded = True
        if tenancy == SANDBOX_TENANCY_CONVERSATION:
            target_session = str(session_id or "").strip()
            if not target_session:
                raise APIError(
                    code="AGENT_PREWARM_CONFIG_INVALID",
                    message="conversation client-pool claim requires a Session id",
                    status_code=500,
                )
            with _startup_step(session_id, "warm_pool_handoff"):
                handoff = await provider.handoff_prepared_sandbox(
                    handle,
                    session_id=target_session,
                    assignment_id=assignment_id,
                )
            receipt = conversation_pool_receipt(handoff.descriptor.metadata)
            if receipt is None:
                raise APIError(
                    code="AGENT_PREWARM_CONFIG_INVALID",
                    message=(
                        f"client-pool sandbox {sandbox_id!r} carries no platform "
                        "claim receipt"
                    ),
                    status_code=500,
                )
            workload_id, workspace_id = receipt
            expires_at = (
                handoff.expires_at
                if handoff.expires_at is not None
                else handoff.descriptor.expires_at
            )
            prepared_runtime_receipt = handoff.prepared_runtime_receipt
        else:
            owner_id = agent_runtime_owner_id(
                str(_value(template, "agent_id", "") or "").strip()
            )
            await provider.adopt_sandbox_identity(
                handle,
                session_id=owner_id,
                assignment_id=assignment_id,
            )
        if tenancy == SANDBOX_TENANCY_AGENT:
            capability = await provider.read_isolation_capability(sandbox_id)
            if not capability.available:
                raise APIError(
                    code="SANDBOX_ISOLATION_UNSUPPORTED",
                    message=(
                        f"acquired sandbox {sandbox_id!r} no longer provides the "
                        "Agent's required shared-conversation isolation: "
                        f"{capability.detail or 'isolation capability unavailable'}"
                    ),
                    status_code=409,
                )
    except BaseException:
        if tenancy == SANDBOX_TENANCY_CONVERSATION and sandbox_id:
            await _reclaim_live_best_effort(
                backend=provider,
                sandbox_id=str(sandbox_id),
                sandbox=handle,
                workspace_id=workspace_id,
            )
        destruction = await provider.confirm_destroyed(sandbox_id)
        if not destruction.confirmed:
            logger.error(
                "acquired client-pool box survived failed adoption: pool=%s sandbox=%s detail=%s",
                plan.spec.pool_name,
                sandbox_id,
                destruction.detail,
            )
        raise
    return AgentClientPoolClaim(
        sandbox=handle,
        sandbox_id=sandbox_id,
        pool_name=plan.spec.pool_name,
        workload_id=workload_id,
        workspace_id=workspace_id,
        expires_at=expires_at,
        prepared_runtime_receipt=prepared_runtime_receipt,
        allocation_recorded=allocation_recorded,
    )


async def retire_agent_client_pool(pool_name: str, *, backend_name: str) -> None:
    """Retire one obsolete supplier namespace through its owning backend."""

    name = str(pool_name or "").strip()
    backend = str(backend_name or "").strip()
    if not name:
        return
    if not backend:
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message=f"client pool {name!r} has no persisted sandbox backend",
            status_code=500,
        )
    provider = sandbox_for_name(backend)
    discarder = _pool_discarder(provider)
    if _accepts_kwarg(provider.retire_client_pool, "discarder"):
        await provider.retire_client_pool(name, discarder=discarder)
    else:
        await provider.retire_client_pool(name)
    from astrabox.persistence.repository.prepared_workspace_repository import (
        PreparedWorkspaceRepository,
    )

    try:
        await PreparedWorkspaceRepository().mark_pool_pending_reclaim(
            name, sandbox_backend=backend
        )
    except Exception as exc:
        logger.warning(
            "failed to mark retired pool workspaces pending_reclaim: pool=%s backend=%s err=%s",
            name,
            backend,
            exc,
        )


__all__ = [
    "AgentClientPoolClaim",
    "AgentClientPoolPlan",
    "CLIENT_POOL_BACKEND_FIELD",
    "CLIENT_POOL_NAME_FIELD",
    "CLIENT_POOL_WORKLOAD_ID_METADATA_KEY",
    "CLIENT_POOL_WORKSPACE_ID_METADATA_KEY",
    "acquire_agent_client_pool",
    "agent_client_pool_first_member_timeout_seconds",
    "build_agent_client_pool_plan",
    "conversation_pool_receipt",
    "ensure_agent_client_pool",
    "retire_agent_client_pool",
]
