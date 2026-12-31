"""Coordinate storage resource readiness with the existing sandbox lifecycle."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.seams.sandbox import (
    SANDBOX_INSTALLATION_METADATA_KEY,
    SANDBOX_LIFECYCLE_PROBE_NOT_FOUND,
    SANDBOX_MANAGED_BY_METADATA_KEY,
    SANDBOX_MANAGED_BY_METADATA_VALUE,
    SandboxBackendDisabled,
    SandboxCreateSpec,
    enabled_sandbox_names,
    sandbox_for_name,
    sandbox_installation_id,
)
from astrabox.seams.storage import (
    WORKSPACE_ASSIGNMENT_METADATA_KEY,
    WORKSPACE_DYNAMIC_SUBMOUNTS_METADATA_KEY,
    WorkspaceRoute,
    is_dynamic_root_subpath,
    storage_provider,
)

logger = get_logger(__name__)

#: How long a view waits for the box it was provisioned for before
#: reconciliation may release it. The create request is bounded by the ready
#: budget, but the lifecycle server can still be pulling the image when the
#: client gives up and create the box afterwards; a view released in that
#: window would leave the late box without its workspace. This is the window
#: :meth:`RemoteAgentRuntimeManager.reap_ownerless_sandboxes` gives a box whose
#: owner rows may still be being written, for the same in-flight create.
UNCLAIMED_VIEW_GRACE_SECONDS = 600.0


def workspace_route_for(backend: Any) -> WorkspaceRoute:
    """The route through which this backend's boxes mount persistent workspaces."""
    route = backend.workspace_route()
    if route is None:
        raise RuntimeError(
            f"sandbox backend {backend.name!r} has no workspace route, so it cannot "
            "mount a persistent workspace"
        )
    return route


def route_supports_dynamic_submounts(backend: Any) -> bool:
    """Return True when ``backend``'s workspace route supports dynamic submounts."""
    route = backend.workspace_route()
    return bool(route is not None and getattr(route, "supports_dynamic_submounts", False))


async def create_sandbox_with_storage(
    backend: Any,
    spec: SandboxCreateSpec,
    *,
    reason: str,
    check_existing_assignment: bool = True,
    user_id: str | None = None,
    org_id: str | None = None,
    agent_id: str | None = None,
) -> Any:
    """Create one box: reserve its room in the sandbox quota, prepare storage, create.

    Every box the platform creates comes through here, so the quota sees every
    one. ``reason`` says why it is created (a conversation's own box, an
    Agent's shared box, a pool member) for the quota's record. A create that
    recovers the box an earlier attempt already made reserves nothing: that box
    is already charged. Neither does a backend that cannot list its sandboxes,
    which startup lets have no ceiling. Only a backend that can look a box up
    by its assignment is asked for an earlier attempt's box; any other is
    asked to create once.
    """
    from astrabox.core.service.orchestrator.runtime import sandbox_quota
    from astrabox.core.service.orchestrator.runtime.sandbox_client import extract_sandbox_id

    existing = None
    if check_existing_assignment and bool(
        getattr(backend, "supports_correlated_create", False)
    ):
        existing = await backend.find_sandbox_by_assignment(spec.assignment_id)
    if existing is not None or not bool(getattr(backend, "supports_inventory_listing", False)):
        handle = await _create_with_storage(backend, spec, existing)
        if existing is None:
            await _emit_sandbox_created_usage(
                backend,
                spec,
                handle,
                reason=reason,
                user_id=user_id,
                org_id=org_id,
                agent_id=agent_id,
            )
        return handle
    charge = sandbox_quota.box_charge(backend, spec.resource_limits)
    spec = replace(spec, metadata={**spec.metadata, **charge.metadata()})
    key = await sandbox_quota.reserve(
        backend,
        charge,
        reason=reason,
        session_id=spec.session_id,
        assignment_id=spec.assignment_id,
    )
    try:
        handle = await _create_with_storage(backend, spec, None)
    except BaseException:
        try:
            await sandbox_quota.settle_failed_create(
                backend, key, assignment_id=spec.assignment_id
            )
        except Exception:
            logger.exception(
                "sandbox quota: could not settle the reservation of a failed %s create "
                "(assignment=%s); the quota sweep releases it",
                reason,
                spec.assignment_id,
            )
        raise
    await sandbox_quota.mark_created(str(backend.name), key, extract_sandbox_id(handle))
    await _emit_sandbox_created_usage(
        backend,
        spec,
        handle,
        reason=reason,
        user_id=user_id,
        org_id=org_id,
        agent_id=agent_id,
    )
    return handle


async def _emit_sandbox_created_usage(
    backend: Any,
    spec: SandboxCreateSpec,
    handle: Any,
    *,
    reason: str,
    user_id: str | None = None,
    org_id: str | None = None,
    agent_id: str | None = None,
) -> None:
    """Emit an idempotent lifecycle marker when usage metering is enabled."""
    from astrabox.seams.usage_metering import (
        USAGE_KIND_SANDBOX_RUNTIME_SECONDS,
        UsageEvent,
        build_usage_event_id,
        emit_usage_event,
        is_usage_metering_enabled,
        utc_now_iso,
    )

    if not is_usage_metering_enabled():
        return
    from astrabox.core.service.orchestrator.runtime.sandbox_client import extract_sandbox_id

    try:
        sandbox_id = extract_sandbox_id(handle)
    except Exception:
        logger.warning(
            "usage metering: could not extract sandbox id after create (assignment=%s)",
            spec.assignment_id,
            exc_info=True,
        )
        return
    if not sandbox_id:
        return
    resolved_user_id = str(user_id or spec.metadata.get("user_id") or "")
    resolved_org_id = str(org_id or spec.metadata.get("org_id") or "").strip() or None
    resolved_agent_id = str(agent_id or spec.metadata.get("agent_id") or "").strip() or None
    event = UsageEvent(
        event_id=build_usage_event_id(
            USAGE_KIND_SANDBOX_RUNTIME_SECONDS,
            "sandbox_created",
            sandbox_id,
            spec.assignment_id,
        ),
        occurred_at=utc_now_iso(),
        user_id=resolved_user_id,
        org_id=resolved_org_id,
        session_id=spec.session_id or None,
        sandbox_id=sandbox_id,
        agent_id=resolved_agent_id,
        kind=USAGE_KIND_SANDBOX_RUNTIME_SECONDS,
        quantity=0.0,
        unit="seconds",
        metadata={
            "phase": "created",
            "reason": reason,
            "backend": str(backend.name),
            "assignment_id": spec.assignment_id,
            "resource_limits": dict(spec.resource_limits),
        },
    )
    await emit_usage_event(event)


async def _create_with_storage(backend: Any, spec: SandboxCreateSpec, existing: Any) -> Any:
    """Prepare storage before create, preserving a recovered box's original entry."""
    if not spec.workspace_mounts:
        return await backend.create_sandbox(spec)
    storage = storage_provider()
    workspace_router = workspace_route_for(backend)
    if existing is not None:
        storage_assignment = existing.metadata.get(WORKSPACE_ASSIGNMENT_METADATA_KEY)
        if not storage_assignment:
            raise RuntimeError(f"persistent sandbox {existing.sandbox_id!r} has no workspace route")
        handle = await backend.create_sandbox(spec)
        await workspace_router.attach_sandbox(
            storage_assignment, sandbox_id=existing.sandbox_id, sandbox_backend=backend.name
        )
        return handle

    # The supplier pool reuses its idle assignment after adoption. The member's
    # unique create-owner distinguishes the still-mounted claimed predecessor.
    # The identity travels in sandbox metadata, whose label values allow 63 chars.
    storage_assignment = hashlib.sha256(
        f"{spec.assignment_id}\0{spec.session_id}".encode()
    ).hexdigest()[:63]
    from astrabox.core.service.orchestrator.runtime.storage.tiering import (
        ensure_workspace_hot,
        extract_workspace_id_from_subpath,
    )

    if bool(getattr(storage, "supports_tiering", False)):
        for _box_path, subpath in spec.workspace_mounts:
            if is_dynamic_root_subpath(subpath):
                continue
            wid = extract_workspace_id_from_subpath(subpath)
            if wid:
                await ensure_workspace_hot(
                    wid,
                    subject_kind="sandbox",
                    subject_id=spec.session_id,
                    storage_subpath=subpath,
                    storage=storage,
                )
    backing = await storage.provision_mounts(storage_assignment, spec.workspace_mounts)
    plan = await workspace_router.provision_mounts(
        storage_assignment, backing, sandbox_backend=backend.name
    )
    dynamic_root = any(is_dynamic_root_subpath(subpath) for _, subpath in spec.workspace_mounts)
    metadata = {**spec.metadata, WORKSPACE_ASSIGNMENT_METADATA_KEY: storage_assignment}
    if dynamic_root:
        metadata[WORKSPACE_DYNAMIC_SUBMOUNTS_METADATA_KEY] = "true"
    prepared = replace(
        spec,
        workspace_volume=plan.volume_name,
        workspace_volume_create_if_missing=False,
        workspace_mounts=plan.mounts,
        metadata=metadata,
    )
    # A failed create may still have allocated a box. Leave storage intact for
    # correlated recovery; never unmount a resource on an ambiguous API failure.
    # The helper's pending receipt lets reconcile_workspace_mounts release the
    # view once no box carries its storage assignment.
    handle = await backend.create_sandbox(prepared)
    from astrabox.core.service.orchestrator.runtime.sandbox_client import extract_sandbox_id

    await workspace_router.attach_sandbox(
        storage_assignment, sandbox_id=extract_sandbox_id(handle), sandbox_backend=backend.name
    )
    return handle


async def bind_prepared_workspace(
    *, backend: Any, sandbox_id: str, session_id: str, mounts: tuple[tuple[str, str], ...]
) -> None:
    """Bind storage after allocation ownership and before prepared-engine activation."""
    if not mounts:
        return
    workspace_router = workspace_route_for(backend)
    if not workspace_router.supports_late_binding:
        # Placement gives such a route only Sessions that adopt the workspace
        # the prepared box was created with, so its mounts are already theirs.
        return
    storage = storage_provider()
    descriptor = await backend.describe_sandbox(sandbox_id)
    assignment = str(descriptor.metadata.get(WORKSPACE_ASSIGNMENT_METADATA_KEY) or "").strip()
    if not assignment:
        raise RuntimeError(f"prepared sandbox {sandbox_id!r} has no storage assignment receipt")
    from astrabox.core.service.orchestrator.runtime.storage.tiering import (
        ensure_workspace_hot,
        extract_workspace_id_from_subpath,
    )

    if bool(getattr(storage, "supports_tiering", False)):
        for _box_path, subpath in mounts:
            if is_dynamic_root_subpath(subpath):
                continue
            wid = extract_workspace_id_from_subpath(subpath)
            if wid:
                await ensure_workspace_hot(
                    wid,
                    subject_kind="deployment_conversation",
                    subject_id=session_id,
                    storage_subpath=subpath,
                    storage=storage,
                )
    backing = await storage.provision_mounts(assignment, mounts)
    await workspace_router.bind(assignment, backing, session_id)


async def attach_shared_conversation_workspace(
    *,
    backend: Any,
    sandbox_id: str,
    session_id: str,
    agent_id: str,
    runtime_identity: Mapping[str, Any],
    persisted_session: Mapping[str, Any] | None = None,
    workspace_id: str | None = None,
    uid: int | None = None,
    gid: int | None = None,
) -> bool:
    """Attach a conversation's independent backing workspace onto a dynamic shared box."""
    settings = load_astrabox_settings()
    if not str(getattr(settings, "sandbox_workspace_volume", "") or "").strip():
        return False
    if not route_supports_dynamic_submounts(backend):
        return False
    descriptor = await backend.describe_sandbox(sandbox_id)
    metadata = descriptor.metadata or {}
    if metadata.get(WORKSPACE_DYNAMIC_SUBMOUNTS_METADATA_KEY) != "true":
        return False
    assignment = str(metadata.get(WORKSPACE_ASSIGNMENT_METADATA_KEY) or "").strip()
    if not assignment:
        raise RuntimeError(f"shared sandbox {sandbox_id!r} has no storage assignment receipt")
    from astrabox.core.service.orchestrator.runtime.storage._scope import (
        plan_shared_conversation_submount,
    )

    submount = await plan_shared_conversation_submount(
        session_id=session_id,
        agent_id=agent_id,
        runtime_identity=runtime_identity,
        settings=settings,
        persisted_session=persisted_session,
        workspace_id=workspace_id,
    )
    if submount is None:
        return False
    box_root, relative_path, backing_subpath = submount
    storage = storage_provider()
    leased_wid: str | None = None
    if bool(getattr(storage, "supports_tiering", False)):
        from astrabox.core.service.orchestrator.runtime.storage.tiering import (
            ensure_workspace_hot,
            extract_workspace_id_from_subpath,
        )
        from astrabox.persistence.repository.workspace_tier_repository import (
            WorkspaceTierRepository,
        )

        wid = extract_workspace_id_from_subpath(backing_subpath)
        if wid:
            await ensure_workspace_hot(
                wid,
                subject_kind="deployment_conversation",
                subject_id=session_id,
                storage_subpath=backing_subpath,
                storage=storage,
            )
            if await WorkspaceTierRepository().acquire_active_lease(wid):
                leased_wid = wid
    try:
        backing = await storage.provision_mounts(
            assignment, ((f"{box_root}/{relative_path}", backing_subpath),)
        )
        await workspace_route_for(backend).mount_subpath(
            assignment,
            box_root=box_root,
            relative_path=relative_path,
            backing=backing,
            uid=uid,
            gid=gid,
        )
    except BaseException:
        if leased_wid is not None:
            from astrabox.persistence.repository.workspace_tier_repository import (
                WorkspaceTierRepository,
            )

            await WorkspaceTierRepository().release_active_lease(leased_wid)
        raise
    return True


async def detach_shared_conversation_workspace(
    *,
    backend: Any,
    sandbox_id: str,
    runtime_identity: Mapping[str, Any] | None,
    workspace_id: str | None = None,
) -> bool:
    """Detach a conversation's dynamic submount once its isolated sessions are closed."""
    settings = load_astrabox_settings()
    if not str(getattr(settings, "sandbox_workspace_volume", "") or "").strip():
        return False
    if not route_supports_dynamic_submounts(backend):
        return False
    from astrabox.core.service.orchestrator.runtime.storage._scope import (
        submount_paths_from_identity,
    )

    paths = submount_paths_from_identity(runtime_identity)
    if paths is None:
        return False
    try:
        descriptor = await backend.describe_sandbox(sandbox_id)
    except Exception as exc:
        code = str(getattr(exc, "code", "") or "")
        if code == "SANDBOX_GONE":
            return False
        raise
    metadata = descriptor.metadata or {}
    if metadata.get(WORKSPACE_DYNAMIC_SUBMOUNTS_METADATA_KEY) != "true":
        return False
    assignment = str(metadata.get(WORKSPACE_ASSIGNMENT_METADATA_KEY) or "").strip()
    if not assignment:
        return False
    box_root, relative_path = paths
    await workspace_route_for(backend).unmount_subpath(
        assignment,
        box_root=box_root,
        relative_path=relative_path,
    )
    wid = str(workspace_id or "").strip()
    if wid:
        from astrabox.core.service.orchestrator.runtime.storage.tiering import tiering_enabled

        if tiering_enabled():
            from astrabox.persistence.repository.workspace_tier_repository import (
                WorkspaceTierRepository,
            )

            await WorkspaceTierRepository().release_active_lease(wid)
    return True


async def reconcile_workspace_mounts() -> dict[str, int]:
    """Reclaim only this installation's views that no sandbox can still use.

    A view with an attached receipt is released once its recorded sandbox is
    independently confirmed absent. A view without one — its create failed,
    its provisioning stopped part way, or the receipt write failed — is
    released once it is older than :data:`UNCLAIMED_VIEW_GRACE_SECONDS` and the
    backend lists no box of this installation carrying its storage assignment.
    Either release still refuses while a consumer mounts the view (Docker will
    not remove a volume a container references; the Kubernetes driver checks
    for Pods using the claim), and one view that cannot be released does not
    stop the others. A view whose consumer is still shutting down is left for
    the next pass and counted as waiting, not as a failure.

    Only the routes of enabled backends are read, each on its own: a route
    whose driver cannot answer is counted as a failure and the remaining
    routes are still reconciled. A receipt naming a backend this deployment
    does not enable is counted as a failure, not released: nothing here can
    prove that backend's box is gone.
    """
    summary = {
        "workspace_mounts_released": 0,
        "workspace_mounts_unclaimed_released": 0,
        "workspace_mounts_awaiting_consumer_exit": 0,
        "workspace_mount_release_failures": 0,
    }
    if not load_astrabox_settings().sandbox_workspace_volume:
        return summary
    routes: list[tuple[str, WorkspaceRoute]] = []
    for name in enabled_sandbox_names():
        route = sandbox_for_name(name).workspace_route()
        if route is not None and all(route is not seen for _name, seen in routes):
            routes.append((name, route))
    if routes:
        await asyncio.gather(*(_reconcile_one_route(b, r, summary) for b, r in routes))
    return summary


async def _reconcile_one_route(
    backend_name: str, workspace_router: WorkspaceRoute, summary: dict[str, int]
) -> None:
    try:
        await _reconcile_route(workspace_router, summary)
    except Exception:
        logger.exception(
            "workspace view reconciliation failed for the %r backend's route",
            backend_name,
        )
        summary["workspace_mount_release_failures"] += 1


async def _reconcile_route(workspace_router: WorkspaceRoute, summary: dict[str, int]) -> None:
    attached, unattached, inst_id = await asyncio.gather(
        workspace_router.attached_mounts(),
        workspace_router.unattached_mounts(),
        sandbox_installation_id(),
    )
    sem = asyncio.Semaphore(16)

    async def _check_attached(assignment: str, backend_name: str, sandbox_id: str) -> tuple[int, int, int]:
        async with sem:
            try:
                probe = await sandbox_for_name(backend_name).probe(sandbox_id)
                if probe.probe_status != SANDBOX_LIFECYCLE_PROBE_NOT_FOUND:
                    return 0, 0, 0
                if not await workspace_router.release_mounts(assignment):
                    _awaiting_consumer_exit_log(assignment)
                    return 0, 1, 0
                return 1, 0, 0
            except SandboxBackendDisabled as exc:
                logger.error(
                    "workspace view assignment=%s sandbox=%s is kept: %s",
                    assignment,
                    sandbox_id,
                    exc.message,
                )
                return 0, 0, 1
            except Exception:
                logger.exception(
                    "workspace view release failed assignment=%s sandbox=%s", assignment, sandbox_id
                )
                return 0, 0, 1

    ownership = {
        SANDBOX_MANAGED_BY_METADATA_KEY: SANDBOX_MANAGED_BY_METADATA_VALUE,
        SANDBOX_INSTALLATION_METADATA_KEY: inst_id,
    }
    now = datetime.now(timezone.utc)

    async def _check_unattached(
        assignment: str, backend_name: str, created_at: datetime
    ) -> tuple[int, int, int]:
        if (now - created_at).total_seconds() < UNCLAIMED_VIEW_GRACE_SECONDS:
            return 0, 0, 0
        async with sem:
            try:
                carriers = await sandbox_for_name(backend_name).list_sandboxes(
                    page=1,
                    page_size=1,
                    metadata={**ownership, WORKSPACE_ASSIGNMENT_METADATA_KEY: assignment},
                )
                if carriers.total_items:
                    return 0, 0, 0
                if not await workspace_router.release_mounts(assignment):
                    _awaiting_consumer_exit_log(assignment)
                    return 0, 1, 0
                logger.info(
                    "released workspace view assignment=%s: no sandbox carries it %.0fs after "
                    "its helper was created",
                    assignment,
                    (now - created_at).total_seconds(),
                )
                return 1, 0, 0
            except SandboxBackendDisabled as exc:
                logger.error(
                    "unclaimed workspace view assignment=%s is kept: %s", assignment, exc.message
                )
                return 0, 0, 1
            except Exception:
                logger.exception("unclaimed workspace view release failed assignment=%s", assignment)
                return 0, 0, 1

    attached_counts, unattached_counts = await asyncio.gather(
        asyncio.gather(*(_check_attached(a, b, s) for a, b, s in attached)),
        asyncio.gather(*(_check_unattached(a, b, c) for a, b, c in unattached)),
    )
    for rel, await_cnt, fail_cnt in attached_counts:
        summary["workspace_mounts_released"] += rel
        summary["workspace_mounts_awaiting_consumer_exit"] += await_cnt
        summary["workspace_mount_release_failures"] += fail_cnt
    for rel, await_cnt, fail_cnt in unattached_counts:
        summary["workspace_mounts_unclaimed_released"] += rel
        summary["workspace_mounts_awaiting_consumer_exit"] += await_cnt
        summary["workspace_mount_release_failures"] += fail_cnt


def _awaiting_consumer_exit_log(assignment: str) -> None:
    logger.info(
        "workspace view assignment=%s is still mounted by a box that is shutting down; "
        "the next pass releases it",
        assignment,
    )
