"""Periodic background watcher: the pull backstop of sandbox-death convergence.

Owned by :class:`AgentPlatformService`, started after bootstrap and cancelled by
``platform_service.quiesce``. The sandbox-death convergence capability has two
layers: the status callback (push — a provider delivers a terminal notification
to ``/api/v1/sandbox-callback/...``) converges owners when their sandbox
dies, but delivery is best-effort and some providers have no emitter at all
(their sandboxes die silently). This watcher is the pull layer: each tick asks
every durable owner for suspicious bindings, deduplicates them by physical
sandbox, and asks the provider's lifecycle probe. A control-plane-confirmed
answer realigns or converges every owner of that box through the same lifecycle
service the callback uses. A transient probe failure never changes an owner.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.settings import (
    AstraBoxRuntimeSettings,
    load_astrabox_settings,
)
from astrabox.common.utils.time_utils import utcnow_iso
from astrabox.core.service.orchestrator.bootstrap_reconciler import (
    STARTUP_ALLOCATION_GRACE_SECONDS,
)
from astrabox.persistence.repository.keyset import KeysetCursor
from astrabox.persistence.provider import get_persistence
logger = get_logger(__name__)

# Per-tick probe budget: bounds control-plane load when many sessions lapse at
# once; the remainder is picked up by the following ticks.
_DEAD_BINDING_SCAN_LIMIT = 50

# Per-tick idle budget: the conversations one tick examines, and so the most
# parks it can start. Lower than the probe budget on purpose: each park starts a
# commit of a whole box filesystem on the cluster, where a probe is one cheap read.
_IDLE_SWEEP_SCAN_LIMIT = 10

# The runtime statuses under which nothing runs in the box, so nothing is lost by
# freeing the compute: the runtime's own ``idle``, and no status at all for a
# conversation whose runtime has never reported one. ``working`` (a response, a
# background task) and ``waiting`` (an approval or question the runtime holds in
# memory) are processes a pause would kill.
_IDLE_RUNTIME_STATUSES = frozenset({"", "idle"})


async def sweep_each_inventory_backend(
    sweep: Callable[..., Awaitable[dict[str, int]]],
    *,
    label: str,
    closing: Callable[[], bool],
) -> dict[str, int]:
    """Run ``sweep(backend=name)`` once per enabled backend that lists its sandboxes.

    Each backend is swept on its own: one whose control plane cannot be
    reached must not keep another backend's stale or ownerless boxes alive.
    Each backend's counters are returned under its name
    (``"<backend>.<counter>"``), so a tick says which backend they came from.
    A backend that is installed but not enabled, or that cannot list its
    inventory, is not swept.
    ``closing`` reports that the watcher is shutting down, in which case a
    failure propagates instead of being logged.
    """
    from astrabox.seams.sandbox import enabled_sandbox_names, sandbox_for_name

    backends = [
        name
        for name in enabled_sandbox_names()
        if bool(getattr(sandbox_for_name(name), "supports_inventory_listing", False))
    ]
    summary: dict[str, int] = {}
    for backend in backends:
        try:
            counts = await sweep(backend=backend)
        except Exception:
            if closing():
                raise
            logger.exception("expiration_watcher: %s failed backend=%s", label, backend)
            continue
        for key, value in counts.items():
            summary[f"{backend}.{key}"] = int(value)
    return summary


def _parse_iso(raw: Any) -> datetime | None:
    value = str(raw or "").strip()
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class ExpirationWatcher:
    """Periodic background watcher.

    Owned by :class:`AgentPlatformService`. Started via :meth:`ensure_started`
    after bootstrap, cancelled by ``platform_service.quiesce``.
    """

    def __init__(self, *, platform_service: Any) -> None:
        self._platform = platform_service
        self._task: asyncio.Task | None = None
        self._closed = False
        # Where the idle sweep resumes. A conversation that is not idle yet, or
        # whose environment does not park, stays a candidate.
        self._idle_cursor = KeysetCursor("session_id")
        # Where the Assistant liveness pass resumes among READY workspaces.
        self._assistant_liveness_cursor = KeysetCursor("assistant_id")
        # Where lease renewal resumes. A workspace whose renewal keeps failing
        # stays a candidate, so a pass that always started from the first row
        # would never reach the ones behind it.
        self._assistant_lease_cursor = KeysetCursor("assistant_id")
        # The park in flight for each sandbox. A pause lasts as long as the
        # control plane's commit, so each runs as its own task and a tick
        # starts no second park for a box whose first has not ended.
        self._parking: dict[str, asyncio.Task] = {}

    # ── Lifecycle ───────────────────────────────────────────────────────

    def ensure_started(self) -> None:
        settings = self._settings()
        if not settings.expiration_watcher_enabled:
            logger.info("expiration_watcher: disabled by settings")
            return
        if self._closed:
            logger.warning("expiration_watcher: not starting (closed)")
            return
        task = self._task
        if isinstance(task, asyncio.Task) and not task.done():
            return
        self._task = self._platform._spawn_background_task(
            self._loop(), name="expiration-watcher",
        )
        logger.info(
            "expiration_watcher: started interval=%ds threshold=%ds cooldown=%ds",
            settings.expiration_watcher_interval_seconds,
            settings.expiration_watcher_threshold_seconds,
            settings.reprovision_cooldown_seconds,
        )

    def quiesce(self) -> None:
        self._closed = True
        task = self._task
        if isinstance(task, asyncio.Task) and not task.done():
            task.cancel("shutdown")

    # ── Loop ────────────────────────────────────────────────────────────

    async def _loop(self) -> None:
        try:
            while not self._closed:
                # The configured interval is honoured, floored at 1s only to
                # keep a zero or negative value from becoming a busy loop. A
                # higher floor would silently override any smaller value a
                # deployment sets, including the few-second intervals that make
                # idle parking and dead-binding convergence observable in a
                # live run.
                interval = max(1, int(self._settings().expiration_watcher_interval_seconds or 300))
                try:
                    summary = await self.scan_once()
                    if any(summary.values()):
                        logger.info("expiration_watcher: tick %s", summary)
                except Exception:
                    if self._closed:
                        return
                    logger.exception("expiration_watcher: scan_once failed")
                if self._closed:
                    return
                try:
                    await asyncio.sleep(interval)
                except asyncio.CancelledError:
                    raise
        except asyncio.CancelledError:
            logger.warning("expiration_watcher: loop cancelled")
            raise

    # ── Single tick ─────────────────────────────────────────────────────

    async def scan_once(self) -> dict[str, int]:
        """One tick: release abandoned starts, converge deaths, then park idle boxes.

        The two sweeps are independent — a failure in either must not cost the
        other its tick — and they cannot contend, because one takes the bindings
        whose lease has lapsed and the other only the bindings whose lease is
        still good.
        """
        summary: dict[str, int] = {}
        try:
            summary.update(
                await self._platform._runtime_manager.reconcile_startup_allocations(
                    stale_before=datetime.now(timezone.utc)
                    - timedelta(seconds=STARTUP_ALLOCATION_GRACE_SECONDS),
                    on_abandoned=self._platform._session_lifecycle.converge_abandoned_startup,
                    limit=_DEAD_BINDING_SCAN_LIMIT,
                )
            )
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: startup-allocation sweep failed")
        if self._closed:
            return summary
        inventories, retired_by_backend = await self._snapshot_inventory_backends()
        try:
            async def _sweep_stale(*, backend: str) -> dict[str, int]:
                snap = inventories.get(backend)
                retire_fn = self._platform._runtime_manager.retire_sandboxes_with_stale_network_wiring
                if snap is not None:
                    retired: set[str] = set()
                    res = await retire_fn(
                        backend=backend,
                        prefetched_inventory=snap["items"],
                        retired_ids=retired,
                    )
                    retired_by_backend[backend] = retired
                    return res
                return await retire_fn(backend=backend)

            summary.update(
                await sweep_each_inventory_backend(
                    _sweep_stale,
                    label="stale-wiring retirement",
                    closing=lambda: self._closed,
                )
            )
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: stale-wiring retirement failed")
        if self._closed:
            return summary
        try:
            summary.update(
                await self._platform._runtime_manager.reap_abandoned_agent_boxes()
            )
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: agent-box reap failed")
        if self._closed:
            return summary
        try:
            async def _sweep_ownerless(*, backend: str) -> dict[str, int]:
                snap = inventories.get(backend)
                reap_fn = self._platform._runtime_manager.reap_ownerless_sandboxes
                if snap is not None:
                    retired = retired_by_backend.get(backend, set())
                    items = [
                        item for item in snap["items"]
                        if str(getattr(item, "sandbox_id", "") or "").strip() not in retired
                    ]
                    return await reap_fn(
                        backend=backend,
                        prefetched_inventory=items,
                        client_pools=snap["client_pools"],
                    )
                return await reap_fn(backend=backend)

            summary.update(
                await sweep_each_inventory_backend(
                    _sweep_ownerless,
                    label="ownerless reap",
                    closing=lambda: self._closed,
                )
            )
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: ownerless reap failed")
        if self._closed:
            return summary
        try:
            from astrabox.core.service.orchestrator.runtime.sandbox_quota import (
                reconcile_sandbox_quota,
            )
            from astrabox.seams.sandbox import sandbox_for_name

            async def _sweep_quota(*, backend: str) -> dict[str, int]:
                provider = sandbox_for_name(backend)
                snap = inventories.get(backend)
                if snap is not None:
                    retired = retired_by_backend.get(backend, set())
                    items = [
                        item for item in snap["items"]
                        if str(getattr(item, "sandbox_id", "") or "").strip() not in retired
                    ]
                    return await reconcile_sandbox_quota(
                        provider,
                        prefetched_inventory=items,
                        taken_at=snap["taken_at"],
                    )
                return await reconcile_sandbox_quota(provider)

            summary.update(
                await sweep_each_inventory_backend(
                    _sweep_quota,
                    label="sandbox quota reconcile",
                    closing=lambda: self._closed,
                )
            )
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: sandbox quota reconcile failed")
        if self._closed:
            return summary
        try:
            from astrabox.core.service.orchestrator.runtime.storage.mounts import reconcile_workspace_mounts

            summary.update(await reconcile_workspace_mounts())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: workspace-mount reap failed")
        if self._closed:
            return summary
        try:
            from astrabox.core.service.orchestrator.runtime.storage.reclaim import (
                reconcile_unclaimed_workspaces,
            )

            summary.update(await reconcile_unclaimed_workspaces())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: unclaimed-workspace reap failed")
        if self._closed:
            return summary
        try:
            from astrabox.core.service.orchestrator.runtime.storage.tiering import (
                reconcile_workspace_tiers,
            )

            summary.update(await reconcile_workspace_tiers())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: workspace-tier reconcile failed")
        if self._closed:
            return summary
        try:
            summary.update(
                await self._platform._runtime_manager.keep_prewarmed_agents_ready()
            )
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: prewarm sweep failed")
        if self._closed:
            return summary
        try:
            summary.update(await self._refresh_assistant_egress_credentials())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: assistant credential refresh failed")
        if self._closed:
            return summary
        try:
            summary.update(await self._keep_assistant_workspaces_leased())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: assistant lease renewal failed")
        if self._closed:
            return summary
        try:
            summary.update(await self._heal_assistant_workspaces())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: assistant liveness pass failed")
        if self._closed:
            return summary
        try:
            from astrabox.core.service.orchestrator.agent.prepared_capacity import (
                release_abandoned_unit_bindings,
            )

            summary.update(await release_abandoned_unit_bindings())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: prepared-unit binding sweep failed")
        if self._closed:
            return summary
        try:
            summary.update(await self._sweep_dead_bindings())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: dead-binding sweep failed")
        if self._closed:
            return summary
        try:
            summary.update(await self._sweep_idle_bindings())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: idle sweep failed")
        if self._closed:
            return summary
        try:
            summary.update(await self._emit_live_sandbox_usage())
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: sandbox usage metering tick failed")
        if self._closed:
            return summary
        try:
            from astrabox.persistence.repository.runtime_error_repository import (
                RuntimeErrorRepository,
            )

            expired = await RuntimeErrorRepository().delete_expired()
            if expired:
                summary["runtime_errors_expired"] = expired
        except Exception:
            if self._closed:
                raise
            logger.exception("expiration_watcher: runtime-error retention failed")
        return summary

    async def _snapshot_inventory_backends(
        self,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
        """Collect one installation-scoped inventory snapshot per backend per tick."""
        from astrabox.core.service.orchestrator.runtime.sandbox_quota import (
            list_installation_inventory,
        )
        from astrabox.persistence.repository.agent_repository import AgentRepository
        from astrabox.persistence.repository.sandbox_quota_repository import SandboxQuotaRepository
        from astrabox.seams.sandbox import enabled_sandbox_names, sandbox_for_name

        backends = [
            name
            for name in enabled_sandbox_names()
            if bool(getattr(sandbox_for_name(name), "supports_inventory_listing", False))
        ]
        snapshots: dict[str, dict[str, Any]] = {}
        retired_by_backend: dict[str, set[str]] = {}
        if not backends:
            return snapshots, retired_by_backend
        quota_repo = SandboxQuotaRepository()
        agent_repo = AgentRepository()

        async def _collect(backend: str) -> None:
            try:
                provider = sandbox_for_name(backend)
                taken_at, client_pools = await asyncio.gather(
                    quota_repo.clock(),
                    agent_repo.list_client_pool_names(backend=backend),
                )
                items = await list_installation_inventory(provider)
                snapshots[backend] = {
                    "taken_at": taken_at,
                    "client_pools": client_pools,
                    "items": items,
                }
            except Exception:
                if self._closed:
                    raise
                logger.exception(
                    "expiration_watcher: inventory snapshot failed backend=%s",
                    backend,
                )

        await asyncio.gather(*(_collect(backend) for backend in backends))
        return snapshots, retired_by_backend

    async def _refresh_assistant_egress_credentials(self) -> dict[str, int]:
        """Refresh the egress credentials of every Assistant runtime this process holds.

        Credentials are written to a box's egress sidecar when a turn starts.
        An Assistant also calls its connectors from scheduled jobs between
        turns, and a connector's access token often lives an hour, so each
        tick re-resolves them; a token close to expiry is refreshed by the
        connector service before it is written.
        """
        from astrabox.core.service.orchestrator.engine.capabilities import (
            capabilities_for_engine_kind,
        )

        live = [
            runtime
            for runtime in self._platform._runtime_manager.live_runtimes()
            if (
                getattr(runtime, "prepare_engine_input", None) is not None
                and str(getattr(runtime, "engine_kind", "") or "")
                and capabilities_for_engine_kind(
                    str(getattr(runtime, "engine_kind", "") or "")
                ).assistant
                is not None
            )
        ]
        if not live:
            return {}
        semaphore = asyncio.Semaphore(8)

        async def _refresh_one(runtime: Any) -> bool:
            async with semaphore:
                try:
                    await runtime.prepare_engine_input()
                    return True
                except Exception as exc:  # noqa: BLE001 — the next tick or turn retries
                    logger.warning(
                        "expiration_watcher: assistant credential refresh failed session=%s: %s",
                        getattr(runtime, "session_id", ""),
                        exc,
                    )
                    return False

        results = await asyncio.gather(*(_refresh_one(runtime) for runtime in live))
        refreshed = sum(1 for ok in results if ok)
        failed = len(results) - refreshed
        return {"assistant_credentials_refreshed": refreshed, "assistant_credential_refresh_failed": failed}

    async def _emit_live_sandbox_usage(self) -> dict[str, int]:
        """Emit elapsed runtime slices for live sandboxes when metering is enabled."""
        from astrabox.seams.usage_metering import is_usage_metering_enabled

        if not is_usage_metering_enabled():
            return {}
        runtime_manager = self._platform._runtime_manager
        emitter = getattr(runtime_manager, "emit_sandbox_runtime_slice", None)
        if not callable(emitter):
            return {}
        emitted = 0
        for runtime in runtime_manager.live_runtimes():
            sandbox_id = str(getattr(runtime, "sandbox_id", "") or "").strip()
            if not sandbox_id:
                continue
            ok = await emitter(
                sandbox_id,
                phase="heartbeat",
                user_id=getattr(runtime, "user_id", None),
                session_id=getattr(runtime, "session_id", None),
            )
            if ok:
                emitted += 1
        return {"sandbox_usage_events_emitted": emitted} if emitted else {}

    async def _keep_assistant_workspaces_leased(self) -> dict[str, int]:
        """Renew every READY Assistant workspace whose lease is half spent.

        An Assistant is always available: its box keeps running scheduled
        jobs and answering its channels between messages. Activity renews a
        lease only inside its last hour, and only on the replica holding the
        conversation's runtime, so a workspace whose owner talks to it daily
        would still reach the end of its lease. Renewing at half the horizon
        leaves days of margin for a missed tick or a provider outage.
        """
        settings = self._settings()
        horizon = int(getattr(settings, "agent_sandbox_renew_ttl_seconds", 0) or 0)
        if horizon <= 0:
            return {}
        now = datetime.now(timezone.utc)
        workspaces = self._platform._assistant_workspace_service
        candidates = await self._assistant_lease_cursor.page(
            lambda after, size: workspaces.list_lease_renewal_candidates(
                now_iso=now.isoformat(),
                renew_before_iso=(now + timedelta(seconds=horizon / 2)).isoformat(),
                after_assistant_id=after,
                limit=size,
            ),
            limit=_DEAD_BINDING_SCAN_LIMIT,
        )
        if not candidates:
            return {}
        summary = {"assistant_leases_renewed": 0, "assistant_lease_renew_failed": 0}
        runtime_manager = self._platform._runtime_manager
        semaphore = asyncio.Semaphore(8)

        async def _renew_one(workspace: dict[str, Any]) -> bool:
            sandbox_id = str(workspace.get("current_sandbox_id") or "")
            assistant_id = str(workspace.get("assistant_id") or "")
            async with semaphore:
                try:
                    expires = await runtime_manager.renew_sandbox_by_id(sandbox_id, horizon)
                    await workspaces.record_sandbox_lease(
                        assistant_id=assistant_id,
                        sandbox_id=sandbox_id,
                        expires_at=expires.isoformat() if expires is not None else None,
                    )
                    return True
                except Exception as exc:  # noqa: BLE001 — the next tick retries
                    logger.warning(
                        "expiration_watcher: assistant lease renewal failed "
                        "assistant=%s sandbox=%s: %s",
                        assistant_id,
                        sandbox_id,
                        exc,
                    )
                    return False

        results = await asyncio.gather(*(_renew_one(ws) for ws in candidates))
        renewed = sum(1 for ok in results if ok)
        summary["assistant_leases_renewed"] = renewed
        summary["assistant_lease_renew_failed"] = len(results) - renewed
        return summary

    async def _sweep_dead_bindings(self) -> dict[str, int]:
        """Probe suspicious owner bindings whose callback may have been lost."""
        runtime_manager = self._platform._runtime_manager
        lifecycle = self._platform._sandbox_lifecycle_service
        candidates = await lifecycle.list_dead_sandbox_probe_candidates(
            now_iso=utcnow_iso(),
            limit=_DEAD_BINDING_SCAN_LIMIT,
        )
        if not candidates:
            return {}
        summary = {
            "candidates": sum(candidates.values()),
            "converged": 0,
            "alive": 0,
            "probe_failed": 0,
        }

        semaphore = asyncio.Semaphore(8)

        async def _check_dead_sandbox(sandbox_id: str, owner_count: int) -> None:
            async with semaphore:
                try:
                    probe = await runtime_manager.get_sandbox_lifecycle_probe(sandbox_id)
                except Exception as exc:  # noqa: BLE001 — probe is evidence, not an answer
                    summary["probe_failed"] += owner_count
                    logger.warning(
                        "expiration_watcher: lifecycle probe errored sandbox=%s: %s",
                        sandbox_id,
                        exc,
                    )
                    return
                if not runtime_manager._is_terminal_sandbox_lifecycle_probe(probe):
                    probe_status = str(getattr(probe, "probe_status", "") or "").strip()
                    if probe_status == "OK":
                        summary["alive"] += owner_count
                        try:
                            await lifecycle.realign_live_sandbox_owners(sandbox_id)
                        except Exception:
                            logger.exception(
                                "expiration_watcher: live-owner realignment failed "
                                "sandbox=%s",
                                sandbox_id,
                            )
                    else:
                        summary["probe_failed"] += owner_count
                    return
                probe_state = str(getattr(probe, "sandbox_state", "") or "").strip()
                try:
                    convergence = await lifecycle.converge_dead_sandbox_owners(
                        sandbox_id,
                        last_error="sandbox terminated",
                        reason=(
                            "dead_binding_reconcile:"
                            f"{str(getattr(probe, 'probe_status', '') or '').strip()}"
                            + (f":{probe_state}" if probe_state else "")
                        ),
                    )
                    summary["converged"] += (
                        len(convergence.converged_sessions)
                        + len(convergence.converged_agents)
                        + len(convergence.converged_assistant_workspaces)
                    )
                except Exception:
                    logger.exception(
                        "expiration_watcher: convergence failed sandbox=%s",
                        sandbox_id,
                    )
                    return
                await self._wake_assistants(convergence.converged_assistant_workspaces)

        await asyncio.gather(
            *(
                _check_dead_sandbox(sandbox_id, owner_count)
                for sandbox_id, owner_count in candidates.items()
            )
        )
        return summary

    async def _heal_assistant_workspaces(self) -> dict[str, int]:
        """Rebuild an Assistant workspace whose box died while nobody was using it.

        An Assistant runs its scheduled jobs and answers its channels between
        messages, so a box removed outside AstraBox's own lifecycle (a deleted
        Pod, a lost node) cannot wait for its owner to open it. The dead-binding
        sweep probes only bindings whose lease has lapsed, and an Assistant's
        lease is kept renewed, so each tick probes one page of the READY
        workspaces whose lease is live here. A box the provider confirms gone is converged like any dead
        binding and the workspace is woken as its owner, which restores
        Hermes' saved state into a new box. No turn is replayed: a reply in
        progress when the box died has already failed with its history kept.

        A live workspace whose profile was prepared from an earlier revision of
        its Assistant (an edit, a connector, its RuntimeProfile or the inherited
        defaults changed) is prepared again in place, so the next conversation
        does not wait for it.
        """
        workspaces = self._platform._assistant_workspace_service
        now_iso = utcnow_iso()
        rows = await self._assistant_liveness_cursor.page(
            lambda after, size: workspaces.list_ready_workspaces(
                now_iso=now_iso, after_assistant_id=after, limit=size
            ),
            limit=_DEAD_BINDING_SCAN_LIMIT,
        )
        if not rows:
            return {}
        runtime_manager = self._platform._runtime_manager
        lifecycle = self._platform._sandbox_lifecycle_service
        summary = {"assistant_boxes_probed": 0, "assistant_boxes_dead": 0}
        for row in rows:
            sandbox_id = str(row.get("current_sandbox_id") or "")
            try:
                probe = await runtime_manager.get_sandbox_lifecycle_probe(sandbox_id)
            except Exception as exc:  # noqa: BLE001 — probe is evidence, not an answer
                logger.warning(
                    "expiration_watcher: assistant box probe errored sandbox=%s: %s",
                    sandbox_id,
                    exc,
                )
                continue
            summary["assistant_boxes_probed"] += 1
            if not runtime_manager._is_terminal_sandbox_lifecycle_probe(probe):
                if await self._refresh_assistant_profile(row):
                    summary["assistant_profiles_refreshed"] = (
                        summary.get("assistant_profiles_refreshed", 0) + 1
                    )
                outcome = await self._refresh_assistant_box_credentials(row)
                if outcome:
                    summary[outcome] = summary.get(outcome, 0) + 1
                continue
            summary["assistant_boxes_dead"] += 1
            convergence = await lifecycle.converge_dead_sandbox_owners(
                sandbox_id,
                last_error="sandbox terminated",
                reason="assistant_liveness:"
                + str(getattr(probe, "probe_status", "") or "").strip(),
            )
            await self._wake_assistants(convergence.converged_assistant_workspaces)
        return summary

    async def _refresh_assistant_box_credentials(self, row: dict[str, Any]) -> str | None:
        """Write a live Assistant box's protected credentials again.

        An Assistant's credentials belong to its one box. A runtime this
        process holds refreshes them before each turn, but a box may have
        none here: a runtime that serves no conversations (dsh-superagent)
        keeps no runtime after its box is prepared, and a restarted server
        holds none until someone attaches. So each tick composes the
        Assistant's current assignment under the placeholder context the
        box's identity records and keeps what the box then delivers: a
        rotated environment or HTTP Basic value reaches it and an archived,
        deleted or unassigned one is withdrawn, with nobody using the
        Assistant.
        """
        from astrabox.common.utils.settings import load_astrabox_settings
        from astrabox.core.service.orchestrator.agent_config_service import AgentConfigService
        from astrabox.core.service.orchestrator.engine.provisioning import (
            ENVIRONMENT_CREDENTIAL_IDS,
            ENVIRONMENT_PLACEHOLDER_CONTEXT,
            connect_engine_sandbox,
            reconcile_sandbox_credentials,
        )
        from astrabox.persistence.repository.agent_repository import AgentRepository
        from astrabox.persistence.repository.assistant_workspace_repository import (
            AssistantWorkspaceRepository,
        )
        from astrabox.persistence.repository.runtime_profile_repository import (
            RuntimeProfileRepository,
        )
        from astrabox.persistence.repository.session_repository import SessionRepository
        from astrabox.seams.sandbox import sandbox_for_name

        assistant_id = str(row.get("assistant_id") or "")
        sandbox_id = str(row.get("current_sandbox_id") or "")
        identity = row.get("runtime_identity")
        if not isinstance(identity, dict) or str(identity.get("sandbox_id") or "") != sandbox_id:
            return None
        context = str(identity.get(ENVIRONMENT_PLACEHOLDER_CONTEXT) or "").strip()
        if not context:
            return None
        vault_enabled = bool(
            getattr(load_astrabox_settings(), "sandbox_credential_vault_enabled", False)
        )
        try:
            sessions = SessionRepository()
            # Any Session on the box resolves the same plan: the Assistant's
            # current assignment, under the box's placeholder context.
            session = await sessions.find_session_by_sandbox_id(sandbox_id)
            session_id = str((session or {}).get("session_id") or "").strip()
            backend = str((session or {}).get("sandbox_backend") or "").strip().lower()
            if not isinstance(session, dict) or not session_id or not backend:
                return None
            backend_adapter = sandbox_for_name(backend)
            if not vault_enabled and not bool(
                getattr(backend_adapter, "supports_header_placeholder_credentials", False)
            ):
                return None
            template = await AgentConfigService(
                AgentRepository(), RuntimeProfileRepository(), sessions_repo=sessions,
            ).resolve_session_harness(session)
            platform = self._platform._runtime_manager
            sandbox = await connect_engine_sandbox(platform, sandbox_id=sandbox_id, template=template)
            delivered = {str(item) for item in identity.get(ENVIRONMENT_CREDENTIAL_IDS) or ()}
            now, _bindings, _token_expiry = await reconcile_sandbox_credentials(
                platform,
                session_id=session_id,
                template=template,
                backend_adapter=backend_adapter,
                sandbox=sandbox,
                placeholder_context=context,
                delivered=delivered,
                bindings=set(),
                vault_enabled=vault_enabled,
                # MCP bindings follow each conversation's own Vault scope and
                # are refreshed by its runtime before each turn.
                with_mcp=False,
            )
            if now != delivered:
                await AssistantWorkspaceRepository().record_credential_delivery(
                    assistant_id,
                    sandbox_id=sandbox_id,
                    record={ENVIRONMENT_CREDENTIAL_IDS: sorted(now)},
                )
        except Exception as exc:  # noqa: BLE001 — the next tick retries
            logger.warning(
                "expiration_watcher: assistant box credential refresh failed "
                "assistant=%s sandbox=%s: %s",
                assistant_id,
                sandbox_id,
                exc,
            )
            return "assistant_box_credential_refresh_failed"
        return "assistant_box_credentials_refreshed"

    async def _refresh_assistant_profile(self, row: dict[str, Any]) -> bool:
        from astrabox.common.utils.user_context import UserContext
        from astrabox.core.service.orchestrator.service_registry import (
            get_assistant_service,
        )

        assistant_id = str(row.get("assistant_id") or "")
        owner_id = str(row.get("created_by_user_id") or "")
        try:
            return bool(await get_assistant_service().refresh_workspace_profile(
                UserContext(user_id=owner_id), assistant_id,
            ))
        except Exception as exc:  # noqa: BLE001 — the next conversation prepares it
            logger.warning(
                "expiration_watcher: assistant profile refresh failed assistant=%s: %s",
                assistant_id,
                exc,
            )
            return False

    async def _wake_assistants(self, assistant_ids: tuple[str, ...]) -> None:
        """Wake each converged Assistant workspace through its owner's wake path."""

        if not assistant_ids:
            return
        from astrabox.common.utils.user_context import UserContext
        from astrabox.core.service.orchestrator.service_registry import (
            get_assistant_service,
        )
        from astrabox.persistence.repository.assistant_catalog_repository import (
            AssistantCatalogRepository,
        )

        catalog = AssistantCatalogRepository()
        service = get_assistant_service()
        for assistant_id in assistant_ids:
            try:
                assistant = await catalog.get_assistant(assistant_id)
                owner_id = str((assistant or {}).get("owner_id") or "")
                if not owner_id:
                    continue
                await service.wake_workspace(UserContext(user_id=owner_id), assistant_id)
                logger.info(
                    "expiration_watcher: woke assistant workspace after its box died "
                    "assistant=%s",
                    assistant_id,
                )
            except Exception as exc:  # noqa: BLE001 — the owner's next action also wakes it
                logger.warning(
                    "expiration_watcher: assistant workspace wake failed assistant=%s: %s",
                    assistant_id,
                    exc,
                )

    # ── Idle reclamation ────────────────────────────────────────────────

    async def _sweep_idle_bindings(self) -> dict[str, int]:
        """Park the sandbox of a conversation that has gone quiet.

        Parking is per environment, so the decision is per session rather than per
        tick: an environment's ``idle_action`` says what becomes of the boxes it
        shapes, and the deployment's ``ASTRABOX_SANDBOX_IDLE_ACTION`` answers for
        the runtime_profiles that do not say. Under ``terminate`` there is nothing for
        a sweeper to do — the lease runs out and the control plane destroys the
        box. ``terminate`` is the deployment default.

        Scope is a conversation with an Agent. An assistant's workspace has its own
        wake/hibernate lifecycle over a shared box, and one sweeper deciding for
        both would be two authorities over the same sandbox.

        Each park runs as its own task (``_parking``): a pause lasts as long as
        the control plane's commit, and the rest of this watcher's tick must
        not wait for it. ``idle_parking_started`` counts the parks this tick
        began; their outcomes are logged by the parks themselves.
        """
        settings = self._settings()
        sessions_repo = self._platform._sessions_repo
        now_iso = utcnow_iso()
        candidates = await self._idle_cursor.page(
            lambda after, size: sessions_repo.list_idle_reclaim_candidates(
                now_iso=now_iso, after_session_id=after, limit=size
            ),
            limit=_IDLE_SWEEP_SCAN_LIMIT,
        )
        if not candidates:
            return {}
        retention_seconds = max(60, int(settings.sandbox_parked_retention_seconds or 0))
        default_idle_seconds = settings.agent_idle_hibernate_seconds
        summary = {
            "idle_candidates": len(candidates),
            "idle_parking_started": 0,
            "idle_parking_in_flight": 0,
            "idle_active": 0,
        }
        semaphore = asyncio.Semaphore(8)

        async def _eval_idle_candidate(
            session: dict[str, Any]
        ) -> tuple[str, str, int] | None:
            session_id = str((session or {}).get("session_id") or "").strip()
            sandbox_id = str((session or {}).get("sandbox_id") or "").strip()
            if not session_id or not sandbox_id:
                return None
            if sandbox_id in self._parking:
                summary["idle_parking_in_flight"] += 1
                return None
            async with semaphore:
                idle_after_seconds = await self._idle_window_if_parking(
                    session,
                    default_idle_seconds=default_idle_seconds,
                )
                if idle_after_seconds is None:
                    return None
                # Re-read at decision time because the candidate row predates this
                # sweep's per-session work, so a message sent meanwhile is not
                # judged by stale idle evidence.
                fresh = await sessions_repo.get_session(session_id)
                if not isinstance(fresh, dict):
                    return None
                if not self._is_idle_past(fresh, idle_after_seconds=idle_after_seconds):
                    summary["idle_active"] += 1
                    return None
                return session_id, sandbox_id, idle_after_seconds

        evaluated = await asyncio.gather(
            *(_eval_idle_candidate(session) for session in candidates)
        )
        for item in evaluated:
            if item is None:
                continue
            session_id, sandbox_id, idle_after_seconds = item
            if sandbox_id in self._parking:
                summary["idle_parking_in_flight"] += 1
                continue
            task = self._platform._spawn_background_task(
                self._park_and_log(
                    session_id=session_id,
                    sandbox_id=sandbox_id,
                    retention_seconds=retention_seconds,
                    idle_after_seconds=idle_after_seconds,
                ),
                name=f"park-sandbox-{sandbox_id}",
            )
            self._parking[sandbox_id] = task
            task.add_done_callback(
                lambda done, key=sandbox_id: (
                    self._parking.pop(key, None) if self._parking.get(key) is done else None
                )
            )
            summary["idle_parking_started"] += 1
        return summary

    async def _park_and_log(
        self,
        *,
        session_id: str,
        sandbox_id: str,
        retention_seconds: int,
        idle_after_seconds: int,
    ) -> None:
        """One park as a task of its own; what it ends in is logged here."""
        try:
            parked = await self._park_sandbox(
                session_id=session_id,
                sandbox_id=sandbox_id,
                retention_seconds=retention_seconds,
                idle_after_seconds=idle_after_seconds,
            )
        except Exception:
            logger.exception(
                "expiration_watcher: parking failed session=%s sandbox=%s",
                session_id, sandbox_id,
            )
            return
        if parked:
            logger.info(
                "expiration_watcher: parked idle sandbox session=%s sandbox=%s "
                "idle_after_s=%d retention_s=%d",
                session_id, sandbox_id, idle_after_seconds, retention_seconds,
            )

    async def _park_sandbox(
        self,
        *,
        session_id: str,
        sandbox_id: str,
        retention_seconds: int,
        idle_after_seconds: int,
    ) -> bool:
        """Renew to the retention window, mark the binding parked, then pause.

        True once the control plane reports the box paused. The order is what
        makes this correct:

        1. **Renew first.** A paused box still expires on its lease, and renewing
           one that is already paused makes the control plane fail it outright — so
           the retention window has to be bought while the box is still running. A
           renew that does not take means no parking: pausing anyway would promise
           files for a week and lose them at the old lease.
        2. **Mark before pausing.** The commit reads the box's whole filesystem
           and can take as long as the control plane's commit deadline, during
           which the box is frozen. The mark is what the reader and the ensure
           path read to take the wake branch, so a message sent meanwhile waits
           for the pause's outcome and then resumes this box, instead of finding
           an unreachable one and replacing it.
        3. **Keep the mark until the control plane decides.** Only a pause that
           ended without pausing — the box Running again after its failed
           commit, or never paused at all — clears it, because only then is the
           box running. A box still Pausing when the provider stops waiting
           keeps its mark: it is neither running nor gone, and waking it later
           reads the control plane's state again.

        The session's runtime lock is held to decide, renew and mark, as
        acceptance takes it for its durable input write: a message accepted
        first prevents parking. The pause itself runs after the lock is
        released, so a message sent during the commit is accepted at once and
        its turn waits on the mark.
        """
        parked_at = await self._mark_parked(
            session_id=session_id,
            sandbox_id=sandbox_id,
            retention_seconds=retention_seconds,
            idle_after_seconds=idle_after_seconds,
        )
        if parked_at is None:
            return False
        runtime_manager = self._platform._runtime_manager
        paused: bool | None
        try:
            paused = await runtime_manager.pause_sandbox_by_id(sandbox_id)
        except APIError as exc:
            if exc.code != "SANDBOX_UNREACHABLE":
                await self._clear_parked_mark(session_id, sandbox_id=sandbox_id, parked_at=parked_at)
                raise
            logger.warning(
                "expiration_watcher: pause undecided, sandbox stays parked "
                "session=%s sandbox=%s: %s",
                session_id, sandbox_id, exc.message,
            )
            paused = None
        except Exception:
            await self._clear_parked_mark(session_id, sandbox_id=sandbox_id, parked_at=parked_at)
            raise
        finally:
            # The pause froze the box and, once it completes, removes its Pod,
            # so every cached runtime for this session is stale. Eviction makes
            # the next turn consult the parked mark and run the wake path instead
            # of returning an in-memory runtime whose transport cannot serve it.
            with contextlib.suppress(Exception):
                await runtime_manager.evict_runtime(session_id)
        if paused is False:
            await self._clear_parked_mark(
                session_id, sandbox_id=sandbox_id, parked_at=parked_at, box_resumed=True
            )
            logger.warning(
                "expiration_watcher: the pause ended without pausing; the sandbox runs on "
                "session=%s sandbox=%s",
                session_id, sandbox_id,
            )
        return paused is True

    async def _mark_parked(
        self,
        *,
        session_id: str,
        sandbox_id: str,
        retention_seconds: int,
        idle_after_seconds: int,
    ) -> str | None:
        """Under the session's runtime lock: renew and write the parked mark.

        Returns the mark's timestamp, or None when this conversation is not
        parked now (see :meth:`_park_sandbox`).
        """
        async with get_persistence().coordination.runtime_lock(session_id) as check_lock:
            fresh = await self._platform._sessions_repo.get_session(session_id)
            if not fresh or fresh.get("sandbox_id") != sandbox_id or not self._is_idle_past(
                fresh, idle_after_seconds=idle_after_seconds,
            ):
                return None
            if await self._platform._session_facts.open_input_ids(session_id):
                logger.info(
                    "expiration_watcher: not parking — inputs await admission session=%s sandbox=%s",
                    session_id, sandbox_id,
                )
                return None
            runtime_manager = self._platform._runtime_manager
            sessions_repo = self._platform._sessions_repo
            if not await self._box_is_this_session_s_alone(
                session_id=session_id, sandbox_id=sandbox_id
            ):
                return None
            renewed_until = await runtime_manager.renew_sandbox_by_id(
                sandbox_id, retention_seconds
            )
            if renewed_until is None:
                logger.warning(
                    "expiration_watcher: not parking — retention renew did not take "
                    "session=%s sandbox=%s retention_s=%d",
                    session_id, sandbox_id, retention_seconds,
                )
                return None
            await check_lock()
            parked_at = utcnow_iso()
            marked = await sessions_repo.compare_and_update_session(
                session_id,
                expected={
                    "sandbox_id": sandbox_id,
                    "sandbox_parked_at": None,
                    "exposed_sandbox_id": {"$ne": sandbox_id},
                    **{key: fresh.get(key) for key in (
                        "runtime_status", "last_output_at", "updated_at", "sandbox_resumed_at",
                    )},
                },
                updates={
                    "sandbox_parked_at": parked_at,
                    "expires_at": renewed_until.isoformat(),
                },
                touch_updated_at=False,
            )
            return parked_at if marked else None

    async def _box_is_this_session_s_alone(
        self, *, session_id: str, sandbox_id: str
    ) -> bool:
        """Retain boxes owned by another Session, startup or prepared slot."""
        try:
            occupied = await self._platform._runtime_manager.agent_box_has_other_recorded_occupants(
                sandbox_id, excluding=session_id,
            )
        except Exception:
            logger.exception(
                "expiration_watcher: not parking — could not establish ownership "
                "of sandbox=%s (session=%s)",
                sandbox_id, session_id,
            )
            return False
        if occupied:
            logger.info(
                "expiration_watcher: not parking — sandbox=%s has another owner "
                "besides session=%s",
                sandbox_id, session_id,
            )
        return not occupied

    async def _clear_parked_mark(
        self, session_id: str, *, sandbox_id: str, parked_at: str, box_resumed: bool = False
    ) -> None:
        """Remove the mark this park wrote, and nobody else's.

        A wake may have resumed the box and cleared the mark meanwhile, or a
        later park written its own; the comparison leaves both alone. The write
        sends the session's ``reader`` notice, as a wake's does, because the box
        it leaves bound is running.

        ``box_resumed`` is for a pause the control plane failed after freezing
        the box: its compute comes back as after a resume, so the idle clock
        (:meth:`_is_idle_past`) starts again instead of parking it once more on
        the next tick.
        """
        updates: dict[str, Any] = {"sandbox_parked_at": None}
        if box_resumed:
            updates["sandbox_resumed_at"] = utcnow_iso()
        try:
            await self._platform._sessions_repo.compare_and_update_session(
                session_id,
                expected={"sandbox_id": sandbox_id, "sandbox_parked_at": parked_at},
                updates=updates,
                touch_updated_at=False,
                notify="reader",
            )
        except Exception:
            logger.exception(
                "expiration_watcher: could not clear the parked mark session=%s sandbox=%s",
                session_id, sandbox_id,
            )

    async def _idle_window_if_parking(
        self,
        session: dict[str, Any],
        *,
        default_idle_seconds: int,
    ) -> int | None:
        """This session's idle window, or None when its box must not be parked.

        Two settings from one resolve, because they come from two resources and
        both have to hold:

        * the RuntimeProfile's ``idle_action`` — what becomes of a box of this
          shape. It is settled when the environment is written, so nothing is
          re-derived here; anything but ``pause`` means this sweep has no
          business with the session. An environment stating none is left alone
          and logged, for the same reason an unresolvable agent is: acting on a
          guess is what costs files.
        * the Agent's ``idle_hibernate_seconds`` — how long this harness may sit
          quiet. A long-running research agent and a webhook that answers in
          seconds do not want the same window. An agent that never set one takes
          the deployment's configured default, because the deployment asking for
          ``pause`` is the request; requiring every agent to opt in as well would
          leave that setting configured and inert.

        A session whose agent cannot be resolved is a different case and is left
        alone: the box costs money, but reclaiming one on a guess costs files.
        """
        session_kind = str((session or {}).get("session_kind") or "").strip()
        if session_kind == "assistant_chat":
            # An Assistant's workspace box is parked by the Assistant service's
            # own wake/hibernate, and two authorities over one sandbox is the
            # failure this scope exists to prevent. Stated here rather than left
            # to the agent_id check below: that check drops these sessions only
            # incidentally, because an Assistant session carries no agent_id, so
            # the rule would stop holding the day one did.
            return None
        agent_id = str((session or {}).get("agent_id") or "").strip()
        if not agent_id:
            return None
        try:
            # Maintaining existing compute does not admit new work.
            view = await self._platform._agent_config.resolve_agent_harness(
                agent_id, require_enabled_runtime_profile=False
            )
        except Exception:
            logger.exception(
                "expiration_watcher: agent resolve failed agent=%s", agent_id
            )
            return None
        if view is None:
            return None
        action = str(getattr(view, "idle_action", None) or "").strip().lower()
        if not action:
            logger.warning(
                "expiration_watcher: environment states no idle_action "
                "agent=%s; leaving the sandbox alone",
                agent_id,
            )
            return None
        if action != "pause":
            return None
        configured = getattr(view, "idle_hibernate_seconds", None)
        if configured is None:
            return default_idle_seconds
        try:
            seconds = int(configured)
        except (TypeError, ValueError):
            return None
        return seconds if seconds > 0 else None

    @staticmethod
    def _is_idle_past(
        session: dict[str, Any],
        *,
        idle_after_seconds: int,
    ) -> bool:
        """Whether nothing runs in this conversation's box and nothing has for the window.

        Two readings, and both have to agree, because the cost of getting this
        wrong is work killed mid-flight: the runtime's own last reported status
        says nothing runs (``runtime_status``, recorded by the session's
        reader), and the conversation has been quiet for the window. Quiet is
        measured from the latest of its last output, its last change of
        activity (a message sent, a response ended) and a resume of its box.
        """
        status = str((session or {}).get("runtime_status") or "").strip()
        if status not in _IDLE_RUNTIME_STATUSES:
            return False
        if session.get("sandbox_id") and session.get("exposed_sandbox_id") == session["sandbox_id"]:
            return False
        moments = [
            _parse_iso((session or {}).get(key))
            for key in ("last_output_at", "updated_at", "sandbox_resumed_at")
        ]
        observed = [moment for moment in moments if moment is not None]
        if not observed:
            return False
        quiet_for = datetime.now(timezone.utc) - max(observed)
        return quiet_for >= timedelta(seconds=int(idle_after_seconds))

    # ── Shared helpers ──────────────────────────────────────────────────

    def _settings(self) -> AstraBoxRuntimeSettings:
        return load_astrabox_settings()
