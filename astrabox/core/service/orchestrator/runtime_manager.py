"""Remote agent runtime manager — thin facade.

Orchestrates runtime lifecycle by delegating to focused modules:
  - runtime.config_resolver: engine-neutral deployment and secret resolution
  - engine adapters: engine-native options and launch configuration
  - runtime.sandbox_client: sandbox SDK connect/kill/renew helpers
  - runtime.interaction: interaction broker HTTP relay
  - runtime.diagnostics: startup failure diagnostics collection
  - runtime.storage: NAS mount, CLAUDE.md injection, JSONL download
"""

import asyncio
import sys
from pathlib import Path
import contextlib
import os
import time
from collections.abc import Awaitable, Callable, Collection, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from astrabox.core.service.orchestrator.session_lifecycle.ownership import current_recovery
from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.runtime.environment_ownership import require_environment_ownership
from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.common.utils.time_utils import parse_iso, utcnow_iso
from astrabox.core.model import AgentView, SessionState

from astrabox.core.service.orchestrator.runtime.config_resolver import (
    RuntimeConfigResolver,
)
from astrabox.core.service.orchestrator.runtime.diagnostics import (
    is_claude_server_start_timeout_error,
)
from astrabox.core.service.orchestrator.runtime.sandbox_client import (
    check_server_health,
    extract_sandbox_id,
    get_underlying_sandbox,
    reset_server_session,
    resolve_enhanced_server_endpoint,
)
from astrabox.seams.sandbox import (
    SANDBOX_INSTALLATION_METADATA_KEY,
    SANDBOX_LIFECYCLE_PROBE_FAILED,
    SANDBOX_LIFECYCLE_PROBE_NOT_FOUND,
    SANDBOX_MANAGED_BY_METADATA_KEY,
    SANDBOX_MANAGED_BY_METADATA_VALUE,
    SandboxAllocation,
    SandboxLifecycleProbeResult,
    SandboxDataPlane,
    SandboxProvider,
    enabled_sandbox_names,
    sandbox_for_name,
    sandbox_for_sandbox,
    sandbox_for_template,
    sandbox_installation_id,
)
from astrabox.seams.sandbox_disposal import (
    SANDBOX_DESTRUCTION_NOTHING_NAMED,
    SandboxDestruction,
)
from astrabox.seams.storage import WorkspaceRef, storage_provider

# Built-in provider registration. register_builtin_providers() imports the
# built-in provider modules for their register_* side effects, populating the
# sandbox / dataplane / storage registries this manager reads. Third-party
# plugins can register additional providers at the same seams without touching
# this codebase; an unregistered backend fails loud through sandbox_for_name(...).
from astrabox.providers import register_builtin_providers

register_builtin_providers()
from astrabox.persistence.repository.agent_repository import AgentRepository
from astrabox.persistence.repository.assistant_workspace_repository import (
    AssistantWorkspaceRepository,
)
from astrabox.persistence.repository.keyset import (
    SWEEP_PAGE_SIZE,
    KeysetCursor,
    iter_keyset_pages,
)
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.repository.session_runtime_repository import SessionRuntimeRepository
from astrabox.persistence.provider import get_persistence
from astrabox.seams.persistence_coordination import RuntimeLockBusy, RuntimeLockCheck
from astrabox.core.service.orchestrator.runtime.storage import (
    clone_default_repo,
)
from astrabox.core.service.orchestrator.session_workspace_plan import (
    ConversationWorkspacePlan,
    RuntimeWorkspacePlan,
    SessionWorkspacePlanner,
)

# Importing the engine package registers all bundled adapters.
from astrabox.core.service.orchestrator.engine import get_engine_adapter
from astrabox.core.service.orchestrator.engine.base import (
    EngineCapabilityManifest,
    bound_engine_client_manifest,
)
from astrabox.core.service.orchestrator.engine.turn_transport import (
    EngineProcessDisposalCapability,
)

# Re-exported: these names belong to this module's import surface for other
# modules and tests, and are not referenced inside this file.
from astrabox.core.service.orchestrator.runtime.models import (  # noqa: F401
    SessionRuntime,
)
from astrabox.core.service.orchestrator.runtime.config_resolver import (  # noqa: F401
    resolve_network_policy,
    is_truthy,
    is_local_mode,
    resolve_runtime_template_name,
)
from astrabox.seams.model import ResolvedModelAccess
from astrabox.seams.egress_credentials import MCPOutboundCredentialResolution
from astrabox.core.service.orchestrator.runtime.diagnostics import (  # noqa: F401
    is_initialize_timeout_error,
    build_runtime_start_error_message,
    normalize_diag_text,
    run_sandbox_diag_command,
)

logger = get_logger(__name__)

_RUNTIME_SANDBOX_BINDING_UNSPECIFIED = object()


ProgressCallback = Callable[[str], Coroutine[Any, Any, None]] | None


@dataclass(frozen=True, slots=True)
class StartupAllocationCleanup:
    """Result of releasing one startup allocation without guessing ownership."""

    allocation: SandboxAllocation | None
    released: bool
    record_cleared: bool = True
    destruction: SandboxDestruction | None = None
    detail: str = ""

    @property
    def leaked_sandbox_id(self) -> str | None:
        """A whole box that may still be running with nothing left owning it."""

        if self.released:
            return None
        if self.allocation is None:
            return (
                self.destruction.leaked_sandbox_id
                if self.destruction is not None
                else None
            )
        if self.allocation.scope != "sandbox":
            return None
        return self.allocation.sandbox_id


_PARKED_SANDBOX_STATES = frozenset({"paused", "pausing"})
#: A parked box the control plane is still committing or restoring: waking it
#: waits for that operation's outcome instead of acting on the box.
_PAUSE_IN_PROGRESS_STATES = frozenset({"pausing", "resuming"})

#: How often the prewarm sweep reconciles an Agent's prepared capacity when no
#: seat of it is stale: often enough that a restarted replica starts its pool
#: schedulers within minutes, rarely enough that a failing pool is not retried
#: on every tick.
_PREPARED_CAPACITY_RECONCILE_SECONDS = 300
"""A box that is present, not running, and recoverable under the same id.

Only a deliberate pause produces these: the platform commits the filesystem and
frees the compute, and a resume boots the same sandbox id from that commit. They
therefore answer the two questions a stopped box raises differently, and need a
name of their own:

* *is any execution still in flight here?* — no. Pause kills every process, so a
  turn that was running is over and must be settled. Parked counts as terminal
  for that question (:data:`_INTERACTION_BROKER_TERMINAL_SANDBOX_STATES`).
* *is the resource gone — should the session stop naming this box?* — no. The
  files and the id outlive the pause; dropping the binding here would strand the
  snapshot and cold-create a fresh box, which is the loss the pause was taken to
  prevent (:data:`_SANDBOX_RESOURCE_GONE_STATES`).
"""

_INTERACTION_BROKER_TERMINAL_SANDBOX_STATES = frozenset(
    {
        # Managed-backend lifecycle vocabulary (a remote control plane's names).
        "terminated",
        "failed",
        "error",
        "paused",
        "pausing",
        "stopping",
        # Raw container states for a box that is present but not running: the
        # probe reports these under PROBE_FAILED after a successful
        # inspect (e.g. every session's container after a host reboot). Treating them
        # as terminal is what lets the dead-binding watcher converge a rebooted
        # host's sessions instead of re-probing them forever.
        "exited",
        "dead",
        "stopped",
    }
)

_SANDBOX_RESOURCE_GONE_STATES = _INTERACTION_BROKER_TERMINAL_SANDBOX_STATES - _PARKED_SANDBOX_STATES
"""States that mean the box itself is unrecoverable, so its binding must go.

Derived by subtraction rather than written out, so a state added to the terminal
vocabulary above is gone-by-default: forgetting to classify one leaves a dead
binding converging (safe), where forgetting the other way would leave a session
naming a dead sandbox.
"""


def _sandbox_control_deadline_s() -> float:
    """Deadline (seconds) for one unary sandbox control-plane op (probe/connect/kill).

    Bounds a wedged control-plane call (e.g. a hung dockerd) so it cannot hold a
    session in PROCESSING forever. Applied only to unary ops — never to the exec
    stream path, where an agent turn legitimately streams for many minutes with idle
    gaps and bounding reads would kill live turns. Tunable via
    ``ASTRABOX_SANDBOX_CONTROL_DEADLINE_S`` (default 30; non-positive/invalid → 30).
    """
    raw = str(os.getenv("ASTRABOX_SANDBOX_CONTROL_DEADLINE_S", "") or "").strip()
    try:
        value = float(raw) if raw else 30.0
    except ValueError:
        value = 30.0
    return value if value > 0 else 30.0


async def _this_environment_names_boxes() -> dict[str, str]:
    """The create metadata authorizing this target to maintain a physical box.

    A path that finds boxes by listing the backend, rather than through a row
    in this installation's database, lists by these pairs and checks them again
    on each box before acting (:func:`_is_this_targets_box`). Other targets
    can share this database and backend while using different callbacks, so
    installation identity alone does not authorize maintenance.
    """
    from astrabox.config.settings import get_settings
    from astrabox.seams.sandbox import environment_name_metadata

    return {
        SANDBOX_MANAGED_BY_METADATA_KEY: SANDBOX_MANAGED_BY_METADATA_VALUE,
        SANDBOX_INSTALLATION_METADATA_KEY: await sandbox_installation_id(),
        **environment_name_metadata(get_settings().environment_name),
    }


def _is_this_targets_box(descriptor: Any, ownership: dict[str, str]) -> bool:
    metadata = getattr(descriptor, "metadata", None) or {}
    return all(metadata.get(key) == value for key, value in ownership.items())


async def _assistant_vault_ids(session: dict[str, Any]) -> list[str]:
    """The Credential Vaults the Session's Assistant is bound to now, its defaults' included."""

    from astrabox.core.service.orchestrator.agent_config_service import AgentConfigService
    from astrabox.persistence.repository.agent_repository import AgentRepository
    from astrabox.persistence.repository.runtime_profile_repository import RuntimeProfileRepository

    view = await AgentConfigService(
        AgentRepository(), RuntimeProfileRepository(), sessions_repo=SessionRepository(),
    ).resolve_session_harness(session)
    return [str(item) for item in (getattr(view, "credential_vault_ids", None) or []) if str(item or "").strip()]


def _session_placeholder_context(session_id: str, session: dict[str, Any] | None) -> str:
    """The placeholder context of the box a Session's own startup creates."""
    sandbox_generation = str((session or {}).get("sandbox_generation") or "").strip()
    if not sandbox_generation:
        raise APIError(
            code="SANDBOX_CREDENTIAL_CONTEXT_UNAVAILABLE",
            message="the session is missing its private sandbox generation",
            status_code=409,
        )
    return f"{session_id}:{sandbox_generation}"


class RemoteAgentRuntimeManager:
    _TERMINATE_OP_TIMEOUT_SECONDS = 10.0

    def __init__(
        self,
        *,
        sessions_repo: Any = None,
        agent_service_getter: Callable[[], Any] | None = None,
    ) -> None:
        self._agent_service_getter = agent_service_getter
        #: sandbox_id → monotonic time of the prewarm sweep's last lease renew.
        self._prewarm_lease_renewed_at: dict[str, float] = {}
        #: agent_id → monotonic time the sweep last scheduled a rebuild for an
        #: Agent with no slot, so a failing build is retried on a cadence.
        self._prewarm_rebuild_scheduled_at: dict[str, float] = {}
        # Where the budgeted sweeps resume (see KeysetCursor).
        self._agent_box_reap_cursor = KeysetCursor("agent_id")
        self._startup_allocation_cursor = KeysetCursor("session_id")
        self._settings = load_astrabox_settings()
        self._config = RuntimeConfigResolver(self._settings)
        self._runtimes: dict[str, SessionRuntime] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._sessions_repo = sessions_repo or SessionRepository()
        # Full release authority for each allocation created by this process but
        # not yet adopted by a READY Session. Keeping only a sandbox id is unsafe:
        # an isolated Session in a shared box must never fall through to whole-box
        # destruction when the database write that records its scope fails.
        self._pending_startup_allocations: dict[
            str, list[SandboxAllocation]
        ] = {}
        self._quiesced_reason: str | None = None
        # sandbox_id -> persisted backend name; immutable per box, so cache to avoid
        # a session lookup on every by-id control-plane op (e.g. per-turn probe).
        self._sandbox_backend_cache: dict[str, str] = {}
        # Populated only when a non-noop usage metering sink is registered.
        self._sandbox_metering_cursor: dict[str, datetime] = {}
        self._sandbox_metering_meta: dict[str, dict[str, str | None]] = {}

    def track_sandbox_metering(
        self,
        sandbox_id: str | None,
        *,
        user_id: str | None = None,
        org_id: str | None = None,
        agent_id: str | None = None,
        session_id: str | None = None,
        backend: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Seed the in-process runtime-slice cursor and metadata for one sandbox."""
        from astrabox.seams.usage_metering import is_usage_metering_enabled

        if not is_usage_metering_enabled():
            return
        target = str(sandbox_id or "").strip()
        if not target:
            return
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        self._sandbox_metering_cursor.setdefault(target, current)
        meta = self._sandbox_metering_meta.setdefault(target, {})
        for key, value in (
            ("user_id", user_id),
            ("org_id", org_id),
            ("agent_id", agent_id),
            ("session_id", session_id),
            ("backend", backend),
        ):
            text = str(value or "").strip()
            if text:
                meta[key] = text

    async def emit_sandbox_runtime_slice(
        self,
        sandbox_id: str | None,
        *,
        phase: str = "heartbeat",
        backend: str | None = None,
        user_id: str | None = None,
        org_id: str | None = None,
        agent_id: str | None = None,
        session_id: str | None = None,
        outcome: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Emit an idempotent ``sandbox_runtime_seconds`` slice event when enabled."""
        from astrabox.seams.usage_metering import (
            USAGE_KIND_SANDBOX_RUNTIME_SECONDS,
            UsageEvent,
            build_usage_event_id,
            emit_usage_event,
            is_usage_metering_enabled,
        )

        if not is_usage_metering_enabled():
            return False
        target = str(sandbox_id or "").strip()
        if not target:
            return False
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        if phase == "destroyed":
            previous = self._sandbox_metering_cursor.pop(target, None)
            cached = self._sandbox_metering_meta.pop(target, {})
        else:
            self.track_sandbox_metering(
                target,
                user_id=user_id,
                org_id=org_id,
                agent_id=agent_id,
                session_id=session_id,
                backend=backend,
                now=current,
            )
            previous = self._sandbox_metering_cursor.get(target)
            if previous is None or current <= previous:
                return False
            self._sandbox_metering_cursor[target] = current
            cached = self._sandbox_metering_meta.get(target, {})
        resolved_user_id = str(user_id or cached.get("user_id") or "")
        resolved_org_id = str(org_id or cached.get("org_id") or "").strip() or None
        resolved_agent_id = str(agent_id or cached.get("agent_id") or "").strip() or None
        resolved_session_id = str(session_id or cached.get("session_id") or "").strip() or None
        resolved_backend = str(backend or cached.get("backend") or "").strip() or None
        elapsed = max(0.0, (current - previous).total_seconds()) if previous is not None else 0.0
        occurred_at = current.isoformat()
        metadata: dict[str, Any] = {"phase": phase}
        if resolved_backend:
            metadata["backend"] = resolved_backend
        if outcome:
            metadata["outcome"] = outcome
        if previous is not None:
            slice_start = previous.isoformat()
            metadata["slice_start"] = slice_start
            metadata["slice_end"] = occurred_at
        if phase == "destroyed":
            event_id = build_usage_event_id(
                USAGE_KIND_SANDBOX_RUNTIME_SECONDS,
                "sandbox_destroyed",
                target,
            )
        else:
            event_id = build_usage_event_id(
                USAGE_KIND_SANDBOX_RUNTIME_SECONDS,
                "sandbox_slice",
                target,
                metadata["slice_start"],
                occurred_at,
            )
        await emit_usage_event(
            UsageEvent(
                event_id=event_id,
                occurred_at=occurred_at,
                user_id=resolved_user_id,
                org_id=resolved_org_id,
                session_id=resolved_session_id,
                sandbox_id=target,
                agent_id=resolved_agent_id,
                kind=USAGE_KIND_SANDBOX_RUNTIME_SECONDS,
                quantity=elapsed,
                unit="seconds",
                metadata=metadata,
            )
        )
        return True

    def schedule_agent_runtime_reconciliation(self, agent_id: str) -> bool:
        """Send capacity demand to the Agent's configuration reconciliation.

        Returns whether a reconciliation was started; one already in flight
        for the Agent answers the demand and reports False.
        """

        self._raise_if_quiesced()
        if self._agent_service_getter is None:
            raise RuntimeError("Agent runtime reconciliation is not configured")
        return bool(self._agent_service_getter().schedule_runtime_reconciliation(agent_id))

    def _raise_if_quiesced(self) -> None:
        reason = str(self._quiesced_reason or "").strip()
        if not reason:
            return
        raise APIError(
            code="AGENT_RUNTIME_RELEASING",
            message=f"runtime manager is closing for shutdown: {reason}",
            status_code=503,
        )

    def quiesce(self, *, reason: str) -> None:
        if self._quiesced_reason:
            logger.info(
                "runtime manager already closing for shutdown: previous=%s current=%s",
                self._quiesced_reason,
                reason,
            )
            return
        self._quiesced_reason = str(reason or "shutdown").strip() or "shutdown"
        runtimes = list(self._runtimes.items())
        self._runtimes.clear()
        logger.warning(
            "closing runtime manager for shutdown: reason=%s runtimes=%d",
            reason,
            len(runtimes),
        )
        if not runtimes:
            return
        coro = self._disconnect_runtimes_for_quiesce(runtimes, reason=reason)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(coro)
        else:
            task = loop.create_task(coro)
            task.add_done_callback(self._log_quiesce_disconnect_task_done)

    @staticmethod
    def _log_quiesce_disconnect_task_done(task: asyncio.Task) -> None:
        if task.cancelled():
            logger.error("shutdown runtime disconnect task was cancelled")
            return
        try:
            task.result()
        except BaseException as exc:
            logger.error("shutdown runtime disconnect task failed: %s", exc, exc_info=True)

    async def _disconnect_runtimes_for_quiesce(
        self,
        runtimes: list[tuple[str, SessionRuntime]],
        *,
        reason: str,
    ) -> None:
        results = await asyncio.gather(
            *(
                self._disconnect_runtime_client(
                    runtime,
                    session_id=session_id,
                    reason=reason,
                )
                for session_id, runtime in runtimes
            ),
            return_exceptions=True,
        )
        for (session_id, _runtime), result in zip(runtimes, results):
            if isinstance(result, BaseException):
                logger.error(
                    "shutdown runtime cleanup failed: session=%s reason=%s err=%s",
                    session_id,
                    reason,
                    result,
                    exc_info=(type(result), result, result.__traceback__),
                )
        failures = [result for result in results if isinstance(result, BaseException)]
        if failures:
            logger.error(
                "shutdown runtime cleanup completed with disconnect failures: "
                "reason=%s runtimes=%d failures=%d",
                reason,
                len(runtimes),
                len(failures),
            )

    @staticmethod
    async def _await_on_owner_loop(
        runtime: SessionRuntime,
        coro: Any,
        *,
        action: str,
    ) -> Any:
        """Await a client-close coroutine on the loop that owns the client.

        ``client`` / ``engine_client`` are bound to the loop on which they
        were created (captured into ``SessionRuntime.owner_loop`` via
        ``__post_init__``).  Awaiting them on a different loop produces
        "attached to a different loop" errors during shutdown cleanup.
        """
        if not asyncio.iscoroutine(coro):
            return None
        owner_loop = getattr(runtime, "owner_loop", None)
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if (
            owner_loop is None
            or owner_loop is current_loop
            or owner_loop.is_closed()
            or not owner_loop.is_running()
        ):
            return await coro
        logger.info(
            "dispatch runtime client close to owner loop: session=%s action=%s",
            runtime.session_id,
            action,
        )
        future = asyncio.run_coroutine_threadsafe(coro, owner_loop)
        return await asyncio.wrap_future(future)

    @staticmethod
    async def _close_runtime_turn_client(runtime: SessionRuntime) -> None:
        engine_client = getattr(runtime, "engine_client", None)
        close_engine = getattr(engine_client, "close", None)
        if callable(close_engine):
            await RemoteAgentRuntimeManager._await_on_owner_loop(
                runtime,
                close_engine(),
                action="engine_client.close",
            )

    @staticmethod
    async def _dispose_runtime_turn_client(runtime: SessionRuntime) -> bool:
        """Permanently stop an engine process when the client supports it.

        ``close`` is intentionally reconnect-safe: it releases platform-side
        sockets but may leave a recoverable process running in the sandbox.
        Engines with a resident per-conversation process expose ``dispose``
        for delete/archive/end. ``True`` means the resident process was
        identified and terminated; ``False`` lets the caller fall back to a
        recorded native identity after a client was evicted.
        """
        engine_client = getattr(runtime, "engine_client", None)
        dispose_engine = getattr(engine_client, "dispose", None)
        if not callable(dispose_engine):
            await RemoteAgentRuntimeManager._close_runtime_turn_client(runtime)
            return False
        result = await RemoteAgentRuntimeManager._await_on_owner_loop(
            runtime,
            dispose_engine(),
            action="engine_client.dispose",
        )
        return result is not False

    @staticmethod
    async def _disconnect_runtime_client(
        runtime: SessionRuntime,
        *,
        session_id: str,
        reason: str,
    ) -> None:
        try:
            await RemoteAgentRuntimeManager._close_runtime_turn_client(runtime)
        except BaseException as exc:
            logger.error(
                "runtime client disconnect failed: session=%s reason=%s err=%s",
                session_id,
                reason,
                exc,
                exc_info=True,
            )
            raise
        logger.info("runtime client disconnected session=%s reason=%s", session_id, reason)

    def _get_session_lock(self, session_id: str) -> asyncio.Lock:
        if session_id not in self._session_locks:
            self._session_locks[session_id] = asyncio.Lock()
        return self._session_locks[session_id]

    def get_runtime(
        self,
        session_id: str,
        *,
        sandbox_id: Any = _RUNTIME_SANDBOX_BINDING_UNSPECIFIED,
    ) -> SessionRuntime | None:
        """Return a resident runtime, optionally checked against durable truth.

        Omitting ``sandbox_id`` is an unconstrained cache lookup. Passing it
        explicitly, including ``None``, asserts the durable binding observed
        by the caller; an unbound durable session must not reuse a resident
        runtime that still names a sandbox.
        """
        runtime = self._runtimes.get(session_id)
        mismatch = self._runtime_sandbox_mismatch(runtime, sandbox_id)
        if mismatch is not None:
            runtime_sandbox_id, expected_sandbox_id = mismatch
            # Who asked, and from where. `expected=<none>` has two causes that
            # this line could not tell apart: a session whose box was released,
            # and one whose pointer has not been written yet — a runtime is
            # resident seconds before startup settles `sandbox_id`. The first
            # must discard the runtime; the second discards a working one and
            # the turn dies with it. The caller is what separates them.
            asker = "<unknown>"
            frame = sys._getframe(1)
            for _ in range(4):
                if frame is None:
                    break
                name = frame.f_code.co_name
                if name not in ("get_runtime", "ensure_runtime"):
                    asker = f"{Path(frame.f_code.co_filename).name}:{name}"
                    break
                frame = frame.f_back
            logger.warning(
                "ignore stale runtime session=%s runtime_sandbox=%s "
                "expected_sandbox=%s asked_by=%s",
                session_id,
                runtime_sandbox_id or "<missing>",
                expected_sandbox_id or "<none>",
                asker,
            )
            return None
        unusable_reason = self._runtime_client_unusable_reason(runtime)
        if unusable_reason is not None:
            # Pop, don't just ignore: a dead-link runtime left in the map
            # would shadow the fresh one the caller is about to attach. There
            # is nothing async to tear down, because a dead link is exactly
            # what makes the runtime unusable here.
            if self._runtimes.get(session_id) is runtime:
                self._runtimes.pop(session_id, None)
            logger.warning(
                "evict unusable runtime session=%s sandbox=%s reason=%s",
                session_id,
                self._runtime_sandbox_id(runtime) or "<unknown>",
                unusable_reason,
            )
            return None
        return runtime

    def resolve_session_terminal_cwd(
        self,
        session_id: str,
        *,
        sandbox_id: Any = _RUNTIME_SANDBOX_BINDING_UNSPECIFIED,
        session_kind: str,
        engine_session_key: str | None = None,
    ) -> str | None:
        runtime = self.get_runtime(session_id, sandbox_id=sandbox_id)
        runtime_cwd = (
            str(getattr(runtime, "terminal_cwd", "") or "").strip() if runtime is not None else ""
        )
        if runtime_cwd:
            return runtime_cwd

        planner = self._workspace_planner()
        return planner.resolve_terminal_cwd(
            session_id=session_id,
            session_kind=session_kind,
            engine_session_key=engine_session_key,
            existing_terminal_cwd=None,
        )

    def _workspace_planner(self) -> SessionWorkspacePlanner:
        return SessionWorkspacePlanner(str(self._resolve_remote_cwd() or "").strip())

    def plan_agent_chat_runtime_start(
        self,
        *,
        session_id: str,
        agent_id: str,
        template: AgentView,
        resume_engine_session_key: str | None,
        existing_terminal_cwd: str | None,
        runtime_identity: dict[str, Any] | None = None,
    ) -> RuntimeWorkspacePlan:
        return self._workspace_planner().plan_agent_chat_runtime_start(
            session_id=session_id,
            agent_id=agent_id,
            template=template,
            resume_engine_session_key=resume_engine_session_key,
            existing_terminal_cwd=existing_terminal_cwd,
            runtime_identity=runtime_identity,
        )

    def plan_runtime_attach(
        self,
        *,
        agent_id: str,
        session_id: str,
        session_kind: str,
        sandbox_id: str,
        engine_session_key: str | None,
        existing_terminal_cwd: str | None,
        engine_kind: str,
        runtime_identity: dict[str, Any] | None = None,
    ) -> RuntimeWorkspacePlan:
        return self._workspace_planner().plan_runtime_attach(
            agent_id=agent_id,
            session_id=session_id,
            session_kind=session_kind,
            sandbox_id=sandbox_id,
            engine_session_key=engine_session_key,
            existing_terminal_cwd=existing_terminal_cwd,
            engine_kind=engine_kind,
            runtime_identity=runtime_identity,
        )

    def plan_agent_runtime_start(
        self,
        *,
        agent_id: str,
        runtime_key: str,
        template: AgentView,
    ) -> RuntimeWorkspacePlan:
        return self._workspace_planner().plan_agent_runtime_start(
            agent_id=agent_id,
            runtime_key=runtime_key,
            template=template,
        )

    def plan_assistant_runtime_start(
        self,
        *,
        user_id: str,
        assistant_id: str,
        runtime_key: str,
        template: AgentView,
        engine_kind: str,
        resume_engine_session_key: str | None,
    ) -> RuntimeWorkspacePlan:
        """Build a plan for an assistant-bound runtime.

        ``engine_kind`` originates from the ``assistant_catalog`` row's
        immutable-after-materialize field; it is carried into ``RuntimeWorkspacePlan``
        so the engine dispatcher (``_start_runtime`` → ``get_engine_adapter``)
        can route to any registered adapter without the lifecycle layer knowing
        the engine ABI. Runtime-subject and session-kind constraints are enforced
        by ``RuntimeWorkspacePlan.__post_init__``.
        """
        return self._workspace_planner().plan_assistant_runtime_start(
            user_id=user_id,
            assistant_id=assistant_id,
            runtime_key=runtime_key,
            template=template,
            engine_kind=engine_kind,
            resume_engine_session_key=resume_engine_session_key,
        )

    def plan_assistant_runtime_attach(
        self,
        *,
        user_id: str,
        assistant_id: str,
        runtime_key: str,
        sandbox_id: str,
        existing_terminal_cwd: str | None,
        engine_kind: str,
        resume_engine_session_key: str | None,
    ) -> RuntimeWorkspacePlan:
        return self._workspace_planner().plan_assistant_runtime_attach(
            user_id=user_id,
            assistant_id=assistant_id,
            runtime_key=runtime_key,
            sandbox_id=sandbox_id,
            existing_terminal_cwd=existing_terminal_cwd,
            engine_kind=engine_kind,
            resume_engine_session_key=resume_engine_session_key,
        )

    def plan_agent_conversation_root(
        self,
        *,
        session_id: str,
        sandbox_id: str,
        template: Any,
        materialization_pending: bool,
        runtime_identity: dict[str, Any] | None = None,
    ) -> ConversationWorkspacePlan:
        return self._workspace_planner().plan_agent_conversation_root(
            session_id=session_id,
            sandbox_id=sandbox_id,
            template=template,
            materialization_pending=materialization_pending,
            runtime_identity=runtime_identity,
        )

    # ── Config delegation ───

    def resolve_template_model_name(self, template: AgentView) -> str | None:
        return self._config.resolve_template_model_name(template)

    def _resolve_model_access(self, mc: dict[str, Any]) -> ResolvedModelAccess:
        return self._config.resolve_model_access(mc)


    def _resolve_sandbox_backend_secret(
        self,
        template: Any,
        *,
        backend: str | None = None,
    ) -> str:
        provider = (
            sandbox_for_name(backend)
            if str(backend or "").strip()
            else sandbox_for_template(template)
        )
        return provider.secret_material(settings=self._settings)


    def _resolve_remote_cwd(self) -> str | None:
        return self._config.resolve_remote_cwd()

    # Module-level helpers re-exposed on the class, so a caller holding only a
    # manager instance can reach them.
    _resolve_network_policy = staticmethod(resolve_network_policy)
    _resolve_runtime_template_name = staticmethod(resolve_runtime_template_name)
    _is_truthy = staticmethod(is_truthy)
    _is_local_mode = staticmethod(is_local_mode)
    _get_underlying_sandbox = staticmethod(get_underlying_sandbox)
    _extract_sandbox_id = staticmethod(extract_sandbox_id)
    _normalize_diag_text = staticmethod(normalize_diag_text)
    _is_initialize_timeout_error = staticmethod(is_initialize_timeout_error)
    _is_claude_server_start_timeout_error = staticmethod(is_claude_server_start_timeout_error)
    _build_runtime_start_error_message = staticmethod(build_runtime_start_error_message)

    # ── Sandbox connection (delegate to sandbox_client) ────────────

    async def _resolve_sandbox_backend(self, sandbox_id: str) -> str:
        """Resolve a sandbox's persisted backend by id (persisted source of truth).

        Looks up the row that owns the sandbox id. Normal chat/assistant boxes are
        owned by a session row; shared Agent runtime boxes are owned by an agent row.
        Dispatch then routes by this persisted backend — never by guessing from the
        id string. Fails loud if unresolvable: there is no privileged default backend.
        Cached, since the backend is immutable per sandbox id.
        """
        target = str(sandbox_id or "").strip()
        if not target:
            raise RuntimeError("cannot resolve sandbox backend: empty sandbox_id")
        cached = self._sandbox_backend_cache.get(target)
        if cached:
            return cached
        session = await self._sessions_repo.find_session_by_sandbox_id(target)
        startup_allocation = (
            (session or {}).get("startup_allocation")
            if isinstance((session or {}).get("startup_allocation"), dict)
            else {}
        )
        startup_backend = (
            startup_allocation.get("sandbox_backend")
            if str(startup_allocation.get("sandbox_id") or "").strip() == target
            else None
        )
        backend = str(
            startup_backend or (session or {}).get("sandbox_backend") or ""
        ).strip().lower()
        if backend:
            self._sandbox_backend_cache[target] = backend
            return backend
        agent = await AgentRepository().find_agent_by_sandbox_id(target)
        agent_backend = str((agent or {}).get("sandbox_backend") or "").strip().lower()
        if agent_backend:
            self._sandbox_backend_cache[target] = agent_backend
            return agent_backend
        if not backend:
            owner_detail = "no session or agent row owns it"
            if session is not None and agent is not None:
                owner_detail = "owning session and agent rows have no sandbox_backend"
            elif session is not None:
                owner_detail = "owning session row has no sandbox_backend"
            elif agent is not None:
                owner_detail = "owning agent row has no sandbox_backend"
            raise RuntimeError(
                f"cannot resolve sandbox backend for sandbox_id={target!r}: " + owner_detail
            )

    async def connect_sandbox_only(self, sandbox_id: str) -> Any:
        backend = await self._resolve_sandbox_backend(sandbox_id)
        # Deadline the unary connect so a wedged dockerd surfaces as a connect
        # failure instead of hanging the caller (never the stream).
        async with asyncio.timeout(_sandbox_control_deadline_s()):
            return await sandbox_for_name(backend).connect(sandbox_id)

    async def destroy_sandbox_by_id(self, sandbox_id: str) -> SandboxDestruction:
        """Destroy one sandbox by id and report the evidence, never a bare bool.

        A row naming the id selects the backend but does not grant permission;
        :meth:`SandboxProvider.confirm_destroyed` supplies the destruction
        evidence. Backend resolution also consults the create-time cache so a
        deleted owner row does not make its sandbox unreachable. An unresolved
        backend returns a refused verdict, preserving the id for retry.
        """
        target = str(sandbox_id or "").strip()
        if not target:
            return SandboxDestruction.nothing_named(
                detail="destroy_sandbox_by_id was called with no sandbox id"
            )
        try:
            backend = await self._resolve_sandbox_backend(target)
        except Exception as exc:  # noqa: BLE001 - an unresolvable backend is a refusal
            return SandboxDestruction.refused(
                target, detail=f"the sandbox's backend could not be resolved: {exc}"
            )
        try:
            provider = sandbox_for_name(backend)
        except Exception as exc:  # noqa: BLE001 - an unregistered backend, likewise
            return SandboxDestruction.refused(
                target,
                detail=f"backend {backend!r} is not registered in this process: {exc}",
            )
        deadline = _sandbox_control_deadline_s()
        try:
            # Deadline the destroy so a wedged control plane surfaces as an
            # unconfirmed destruction instead of hanging startup cleanup.
            async with asyncio.timeout(deadline):
                destruction = await provider.confirm_destroyed(target)
        except TimeoutError:
            return SandboxDestruction.unconfirmed(
                target,
                detail=f"the destroy did not answer within {deadline:g}s",
            )
        except Exception as exc:  # noqa: BLE001 - a raise proves nothing either way
            return SandboxDestruction.unconfirmed(
                target, detail=f"the destroy raised {type(exc).__name__}: {exc}"
            )
        if destruction.confirmed:
            await self.emit_sandbox_runtime_slice(
                target,
                phase="destroyed",
                backend=backend,
                outcome=destruction.outcome,
            )
        return destruction

    async def get_sandbox_expires_at(self, sandbox_id: str) -> datetime | None:
        backend = await self._resolve_sandbox_backend(sandbox_id)
        return await sandbox_for_name(backend).expires_at(sandbox_id)

    async def get_sandbox_lifecycle_probe(self, sandbox_id: str) -> SandboxLifecycleProbeResult:
        try:
            backend = await self._resolve_sandbox_backend(sandbox_id)
        except Exception as exc:
            # Per-turn hot path: return probe-failed instead of raising, so a
            # row whose backend cannot be resolved is not treated as confirmed dead.
            return SandboxLifecycleProbeResult(
                probe_status=SANDBOX_LIFECYCLE_PROBE_FAILED,
                error_text=f"backend unresolved: {exc}"[:200],
            )
        deadline = _sandbox_control_deadline_s()
        try:
            # Deadline the unary probe: a wedged dockerd must surface as a transient
            # PROBE_FAILED, never hang the watcher/turn caller. The empty sandbox_state
            # keeps it non-terminal, so a timed-out probe never converges a live
            # binding — a wedged control plane is not evidence the box is gone.
            async with asyncio.timeout(deadline):
                return await sandbox_for_name(backend).probe(sandbox_id)
        except TimeoutError:
            return SandboxLifecycleProbeResult(
                probe_status=SANDBOX_LIFECYCLE_PROBE_FAILED,
                error_text=f"lifecycle probe timed out after {deadline:g}s",
            )

    def live_runtimes(self) -> list[SessionRuntime]:
        """The runtimes this process holds now, for periodic upkeep."""
        return list(self._runtimes.values())

    async def renew_runtime(self, session_id: str, ttl_seconds: float) -> datetime | None:
        rt = self._runtimes.get(session_id)
        sandbox_id = str(getattr(rt, "sandbox_id", "") or "").strip() if rt else ""
        if not sandbox_id:
            return None
        return await self.renew_sandbox_by_id(sandbox_id, int(ttl_seconds))

    async def maybe_renew_lease_on_activity(self, session_id: str) -> None:
        """Lazily renew a borrowed sandbox's lease on turn activity.

        Only the owner replica (the one holding this session's resident runtime)
        renews, and only when the remaining lease drops below the threshold — so an
        active session keeps its sandbox while an abandoned one stops being renewed
        and auto-expires ~one lease after its last turn (leaks are prevented by the
        native TTL, not a reaper). renew sets expires_at to now+lease (absolute), so
        this is multi-machine-safe even if it races another renew path. Best-effort:
        a renew failure never breaks the turn.
        """
        rt = self._runtimes.get(session_id)
        if rt is None or not str(getattr(rt, "sandbox_id", "") or "").strip():
            return
        lease = int(getattr(self._settings, "sandbox_lease_seconds", 14400))
        threshold = int(getattr(self._settings, "sandbox_lease_renew_threshold_seconds", 3600))
        exp = getattr(rt, "sandbox_lease_expires_at", None)
        if isinstance(exp, datetime):
            now = datetime.now(timezone.utc)
            exp_utc = exp if exp.tzinfo is not None else exp.replace(tzinfo=timezone.utc)
            if (exp_utc - now).total_seconds() > threshold:
                return  # plenty of lease left — throttle, don't renew every turn
        try:
            new_exp = await self.renew_runtime(
                session_id, await self._activity_lease_seconds(session_id, lease)
            )
        except Exception as exc:
            logger.warning("sandbox lease renew failed session=%s: %s", session_id, exc)
            return
        rt.sandbox_lease_expires_at = new_exp
        # Manual cleanup clears the cached finite expiry as well.
        with contextlib.suppress(Exception):
            await SessionRepository().compare_and_update_session(
                session_id,
                expected={"sandbox_id": rt.sandbox_id},
                updates={"expires_at": new_exp.isoformat() if new_exp is not None else None},
            )

    async def _activity_lease_seconds(self, session_id: str, lease: int) -> int:
        """The lease a box is renewed to on activity, by what the box is for.

        A conversation's box is leased for ``sandbox_lease_seconds`` and let go
        one lease after its last turn. An Assistant's workspace box is created
        with the longer ``agent_sandbox_renew_ttl_seconds`` horizon, and the
        provider's renew never shortens a lease, so writing the conversation
        lease over it would do nothing until the horizon had run down to it —
        and from then on end the workspace hours after the day's last message
        instead of days later. Read after the threshold check, so an active
        session costs one row read per renewal, not per turn.
        """
        session = await self._sessions_repo.get_session(session_id)
        kind = str((session or {}).get("session_kind") or "").strip()
        if kind != "assistant_chat":
            return lease
        horizon = int(getattr(self._settings, "agent_sandbox_renew_ttl_seconds", 0) or 0)
        return max(lease, horizon)

    async def renew_sandbox_by_id(self, sandbox_id: str, ttl_seconds: int) -> datetime | None:
        backend = await self._resolve_sandbox_backend(sandbox_id)
        expires = await sandbox_for_name(backend).renew(sandbox_id, ttl_seconds)
        if expires is not None:
            await self.emit_sandbox_runtime_slice(
                sandbox_id,
                phase="heartbeat",
                backend=backend,
            )
        return expires

    async def resolve_sandbox_provider(self, sandbox_id: str) -> Any:
        """The provider that owns this box, for asking what it can do.

        A capability has to be checked against the backend the box is on, not
        the deployment default: an environment selects its own
        ``sandbox_backend``, so a caller that gated on the default would refuse
        an operation the box supports, or attempt one it does not. Returning the
        provider rather than a bool keeps ``name`` available, which is what lets
        a refusal say which backend cannot do the thing.
        """
        backend = await self._resolve_sandbox_backend(sandbox_id)
        return sandbox_for_name(backend)

    async def pause_sandbox_by_id(self, sandbox_id: str) -> bool:
        """Park a box: commit its filesystem, free its compute. True when PAUSED.

        False when the pause ended without pausing, and ``SANDBOX_UNREACHABLE``
        when the backend has not decided it (:meth:`SandboxProvider.pause`).
        The lease is not extended here. A paused box still expires on its lease and
        takes its snapshot with it, so whoever parks a box owns the retention
        decision and must have made it before this call: renewing a paused sandbox
        makes the control plane fail it outright.
        """
        backend = await self._resolve_sandbox_backend(sandbox_id)
        return await sandbox_for_name(backend).pause(sandbox_id)

    async def resume_sandbox_by_id(
        self, sandbox_id: str, *, backend: str | None = None
    ) -> bool:
        """Restore a parked box under the same id. True when it is RUNNING again.

        A box its backend released when it paused takes room in the sandbox
        quota again first, and a full quota refuses the resume.

        A resume is a fresh boot on old files: the image's entrypoint runs again and
        the in-box control server comes back with it. Nothing in the box is carried
        over from before the pause, so a caller must re-establish its connection
        rather than reuse one.
        """
        from astrabox.core.service.orchestrator.runtime import sandbox_quota

        resolved_backend = (
            str(backend or "").strip().lower()
            or await self._resolve_sandbox_backend(sandbox_id)
        )
        provider = sandbox_for_name(resolved_backend)
        key = await sandbox_quota.reserve_resume(provider, sandbox_id)
        try:
            resumed = await provider.resume(sandbox_id)
        except BaseException:
            if key is not None:
                await sandbox_quota.release(resolved_backend, key)
            raise
        if key is not None:
            if resumed:
                await sandbox_quota.mark_created(resolved_backend, key, sandbox_id)
            else:
                await sandbox_quota.release(resolved_backend, key)
        return resumed

    async def wake_parked_session(self, session: dict[str, Any]) -> None:
        """Resume a parked box under its id and announce it to the reader hosts.

        File requests and turns share the session lock in this process. The
        durable comparison protects a binding replaced by another worker while
        the provider resumes compute; it never clears a newer parked mark. The
        write that clears the mark sends the session's ``reader`` notice.

        The control plane's state decides what waking means. A Paused box is
        resumed. A box still Pausing or Resuming raises ``SANDBOX_UNREACHABLE``
        and keeps its mark: the controller is committing or restoring its files,
        and a later attempt finds the outcome. A Running box with a mark younger
        than its backend's ``pause_verdict_seconds`` raises the same, because
        the pause that wrote the mark is undecided; once that time has passed
        the pause did not happen, and the mark is cleared over the running box.
        """
        if not session.get("sandbox_parked_at"):
            return
        session_id = str(session["session_id"])
        sandbox_id = str(session.get("sandbox_id") or "")
        async with self._get_session_lock(session_id):
            current = await self._sessions_repo.get_session(session_id)
            if not current or str(current.get("sandbox_id") or "") != sandbox_id:
                raise APIError(
                    code="AGENT_RUNTIME_ERROR",
                    message="session sandbox binding changed before resume",
                    status_code=409,
                )
            parked_at = current.get("sandbox_parked_at")
            if not parked_at:
                session["sandbox_parked_at"] = None
                return
            current_backend = str(current.get("sandbox_backend") or "").strip().lower() or None
            probe = await self.get_sandbox_lifecycle_probe(sandbox_id)
            state = str(probe.sandbox_state or "").strip().lower()
            if state in _PAUSE_IN_PROGRESS_STATES:
                raise APIError(
                    code="SANDBOX_UNREACHABLE",
                    message=f"parked sandbox {sandbox_id} is {state}; it is woken once that ends",
                    status_code=503,
                )
            if state == "running":
                provider = (
                    sandbox_for_name(current_backend)
                    if current_backend
                    else await self.resolve_sandbox_provider(sandbox_id)
                )
                parked_for = time.time() - parse_iso(str(parked_at)).timestamp()
                if parked_for < float(provider.pause_verdict_seconds):
                    raise APIError(
                        code="SANDBOX_UNREACHABLE",
                        message=(
                            f"parked sandbox {sandbox_id} is still running {parked_for:.0f}s "
                            "after its pause was requested; the pause is undecided"
                        ),
                        status_code=503,
                    )
                if not await self._sessions_repo.compare_and_update_session(
                    session_id,
                    expected={"sandbox_id": sandbox_id, "sandbox_parked_at": parked_at},
                    updates={"sandbox_parked_at": None},
                    touch_updated_at=False,
                    notify="reader",
                ):
                    raise APIError(
                        code="AGENT_RUNTIME_ERROR",
                        message="session sandbox binding changed while waking",
                        status_code=409,
                    )
                logger.warning(
                    "wake: sandbox=%s session=%s never paused (still running %.0fs after "
                    "its pause was requested); the parked mark is cleared",
                    sandbox_id,
                    session_id,
                    parked_for,
                )
                session["sandbox_parked_at"] = None
                return
            if not await self.resume_sandbox_by_id(sandbox_id, backend=current_backend):
                raise APIError(
                    code="AGENT_RUNTIME_ERROR",
                    message="parked sandbox did not resume",
                    status_code=409,
                )
            updates = {
                "sandbox_parked_at": None,
                "sandbox_resumed_at": utcnow_iso(),
            }
            # The box runs again: a reader host anywhere may connect to it.
            if not await self._sessions_repo.compare_and_update_session(
                session_id,
                expected={"sandbox_id": sandbox_id, "sandbox_parked_at": parked_at},
                updates=updates,
                touch_updated_at=False,
                notify="reader",
            ):
                raise APIError(
                    code="AGENT_RUNTIME_ERROR",
                    message="session sandbox binding changed during resume",
                    status_code=409,
                )
            session.update(updates)

    @staticmethod
    def _normalize_sandbox_id(value: Any) -> str | None:
        normalized = str(value or "").strip()
        return normalized or None


    @classmethod
    def _runtime_sandbox_id(cls, runtime: SessionRuntime | None) -> str | None:
        if runtime is None:
            return None
        runtime_sandbox_id = cls._normalize_sandbox_id(getattr(runtime, "sandbox_id", None))
        if runtime_sandbox_id:
            return runtime_sandbox_id
        sandbox_obj = getattr(runtime, "sandbox", None)
        return cls._normalize_sandbox_id(
            extract_sandbox_id(sandbox_obj)
        ) or cls._normalize_sandbox_id(extract_sandbox_id(get_underlying_sandbox(sandbox_obj)))

    @classmethod
    def _runtime_sandbox_mismatch(
        cls,
        runtime: SessionRuntime | None,
        expected_sandbox_id: Any,
    ) -> tuple[str | None, str | None] | None:
        if runtime is None:
            return None
        if expected_sandbox_id is _RUNTIME_SANDBOX_BINDING_UNSPECIFIED:
            return None
        expected_id = cls._normalize_sandbox_id(expected_sandbox_id)
        runtime_id = cls._runtime_sandbox_id(runtime)
        if not expected_id:
            return (runtime_id, None) if runtime_id else None
        if runtime_id and runtime_id.lower() == expected_id.lower():
            return None
        return runtime_id, expected_id


    @classmethod
    def _runtime_client_unusable_reason(cls, runtime: SessionRuntime | None) -> str | None:
        if runtime is None:
            return None
        engine_client = getattr(runtime, "engine_client", None)
        if engine_client is None:
            return "missing_engine_client"
        # The client's own death certificate (EngineClient.is_live): a runner
        # link whose peer went away must not be handed another turn. The
        # property is mandatory, so absence or an indeterminate value is a
        # broken runtime rather than evidence that the link is healthy.
        is_live = getattr(engine_client, "is_live", None)
        if is_live is False:
            return "engine_link_dead"
        if is_live is not True:
            return "engine_liveness_contract_invalid"
        return None

    @staticmethod
    async def _disconnect_evicted_runtime(
        runtime: SessionRuntime,
        *,
        session_id: str,
        reason: str,
    ) -> None:
        with contextlib.suppress(Exception):
            await RemoteAgentRuntimeManager._close_runtime_turn_client(runtime)
        logger.info("evicted runtime session=%s reason=%s", session_id, reason)

    async def _drop_runtime_for_sandbox_mismatch(
        self,
        session_id: str,
        runtime: SessionRuntime | None,
        expected_sandbox_id: Any,
        *,
        reason: str,
    ) -> SessionRuntime | None:
        mismatch = self._runtime_sandbox_mismatch(runtime, expected_sandbox_id)
        if mismatch is None or runtime is None:
            return runtime
        runtime_sandbox_id, expected_id = mismatch
        if self._runtimes.get(session_id) is runtime:
            self._runtimes.pop(session_id, None)
        logger.warning(
            "evict stale runtime session=%s runtime_sandbox=%s expected_sandbox=%s reason=%s",
            session_id,
            runtime_sandbox_id or "<missing>",
            expected_id or "<none>",
            reason,
        )
        await self._disconnect_evicted_runtime(runtime, session_id=session_id, reason=reason)
        return None

    async def _drop_runtime_for_unusable_client(
        self,
        session_id: str,
        runtime: SessionRuntime | None,
        *,
        reason: str,
    ) -> SessionRuntime | None:
        unusable_reason = self._runtime_client_unusable_reason(runtime)
        if unusable_reason is None or runtime is None:
            return runtime
        if self._runtimes.get(session_id) is runtime:
            self._runtimes.pop(session_id, None)
        logger.warning(
            "evict unusable runtime session=%s sandbox=%s client_reason=%s reason=%s",
            session_id,
            self._runtime_sandbox_id(runtime) or "<unknown>",
            unusable_reason,
            reason,
        )
        await self._disconnect_evicted_runtime(runtime, session_id=session_id, reason=reason)
        return None

    async def resolve_enhanced_server_endpoint(
        self, *, session_id: str | None = None, sandbox_id: str | None = None, port: int = 8000
    ) -> str | None:
        requested_sandbox_id = self._normalize_sandbox_id(sandbox_id)
        rt = self._runtimes.get(session_id) if session_id else None
        if session_id:
            rt = await self._drop_runtime_for_sandbox_mismatch(
                session_id,
                rt,
                requested_sandbox_id or _RUNTIME_SANDBOX_BINDING_UNSPECIFIED,
                reason="resolve_enhanced_server_endpoint",
            )
        runtime_sandbox_id = self._runtime_sandbox_id(rt)
        sandbox_obj = None
        if rt is not None:
            sandbox_obj = rt.sandbox
        eff_id = requested_sandbox_id or runtime_sandbox_id
        return await resolve_enhanced_server_endpoint(
            sandbox_obj, sandbox_id=eff_id or None, port=port, connect_fn=self.connect_sandbox_only
        )


    async def _clone_default_repo(
        self,
        sandbox: Any,
        template: AgentView,
        target_cwd: str,
        session_id: str,
        *,
        runtime_identity: dict[str, Any] | None = None,
    ) -> None:
        await clone_default_repo(
            sandbox,
            template,
            target_cwd,
            session_id,
            get_underlying_sandbox_fn=get_underlying_sandbox,
            runtime_identity=runtime_identity,
        )

    @staticmethod
    def _validate_runtime_start_plan(session_id: str, workspace_plan: RuntimeWorkspacePlan) -> None:
        if workspace_plan.operation != "runtime_start":
            raise APIError(
                code="WORKSPACE_PLAN_INVALID",
                message=f"runtime start requires runtime_start plan, got {workspace_plan.operation}",
                status_code=500,
            )
        if workspace_plan.runtime_key != session_id:
            raise APIError(
                code="WORKSPACE_PLAN_INVALID",
                message=(
                    "runtime start plan key does not match requested runtime: "
                    f"plan={workspace_plan.runtime_key} requested={session_id}"
                ),
                status_code=500,
            )
        if not str(workspace_plan.cwd or "").strip():
            raise APIError(
                code="WORKSPACE_PLAN_INVALID",
                message="runtime start plan cwd is empty",
                status_code=500,
            )

    @staticmethod
    def _validate_runtime_attach_plan(
        session_id: str, sandbox_id: str, workspace_plan: RuntimeWorkspacePlan
    ) -> None:
        if workspace_plan.operation != "runtime_attach":
            raise APIError(
                code="WORKSPACE_PLAN_INVALID",
                message=f"runtime attach requires runtime_attach plan, got {workspace_plan.operation}",
                status_code=500,
            )
        if workspace_plan.runtime_key != session_id:
            raise APIError(
                code="WORKSPACE_PLAN_INVALID",
                message=(
                    "runtime attach plan key does not match requested runtime: "
                    f"plan={workspace_plan.runtime_key} requested={session_id}"
                ),
                status_code=500,
            )
        if str(workspace_plan.sandbox_id or "").strip() != str(sandbox_id or "").strip():
            raise APIError(
                code="WORKSPACE_PLAN_INVALID",
                message=(
                    "runtime attach plan sandbox does not match requested sandbox: "
                    f"plan={workspace_plan.sandbox_id} requested={sandbox_id}"
                ),
                status_code=500,
            )
        if workspace_plan.materialize_default_repo:
            raise APIError(
                code="WORKSPACE_PLAN_INVALID",
                message="runtime attach plan cannot materialize default_repo",
                status_code=500,
            )

    # ── Runtime lifecycle ──────────────────────────────────────────

    async def prepare_readonly_startup(
        self,
        template: AgentView,
        *,
        session_id: str,
        user_id: str | None,
    ) -> tuple[Any, bool]:
        """Resolve read-only model access and reconcile agent runtime generation."""
        from astrabox.observability.startup import startup_stage
        from astrabox.core.service.orchestrator.agent.runtime_generation import (
            reconcile_runtime_generation,
        )
        from astrabox.core.service.orchestrator.engine.provisioning import (
            session_model_access,
        )

        model_access = await session_model_access(
            self, template, session_id=session_id, user_id=user_id
        )
        checked = False
        if str(getattr(template, "agent_id", "") or "").strip():
            with startup_stage(session_id, "runtime_generation_check"):
                await reconcile_runtime_generation(
                    template, runtime_manager=self, model_access=model_access
                )
            checked = True
        return model_access, checked

    async def create_runtime(
        self,
        session_id: str,
        template: AgentView,
        *,
        assignment_id: str,
        user_id: str | None = None,
        permission_mode: str | None = None,
        progress_callback: ProgressCallback = None,
        callback_url: str | None = None,
        workspace_plan: RuntimeWorkspacePlan,
        startup_guard: Callable[[], Awaitable[Any]] | None = None,
        session: Mapping[str, Any] | None = None,
        model_access: Any | None = None,
        runtime_generation_checked: bool = False,
    ) -> SessionRuntime:
        self._raise_if_quiesced()
        if not str(assignment_id or "").strip():
            raise APIError(
                code="SANDBOX_ASSIGNMENT_INVALID",
                message="runtime creation requires a durable assignment_id",
                status_code=500,
            )
        self._validate_runtime_start_plan(session_id, workspace_plan)
        existing = self._runtimes.get(session_id)
        existing = await self._drop_runtime_for_unusable_client(
            session_id,
            existing,
            reason="create_runtime",
        )
        if existing is not None:
            return existing
        async with self._get_session_lock(session_id):
            self._raise_if_quiesced()
            existing = self._runtimes.get(session_id)
            existing = await self._drop_runtime_for_unusable_client(
                session_id,
                existing,
                reason="create_runtime",
            )
            if existing is not None:
                return existing
            runtime = await self._start_runtime(
                session_id=session_id,
                template=template,
                assignment_id=assignment_id,
                user_id=user_id,
                permission_mode=permission_mode,
                progress_callback=progress_callback,
                callback_url=callback_url,
                workspace_plan=workspace_plan,
                session=session,
                model_access=model_access,
                runtime_generation_checked=runtime_generation_checked,
            )
            try:
                self._raise_if_quiesced()
                self._require_runtime_engine_manifest(runtime)
            except APIError as exc:
                if self._runtimes.get(session_id) is runtime:
                    self._runtimes.pop(session_id, None)
                await self._disconnect_runtime_client(
                    runtime,
                    session_id=session_id,
                    reason=self._quiesced_reason or "runtime publication failed",
                )
                if self._quiesced_reason:
                    raise
                leaked_sandbox_id, cleanup_error = await self._rollback_runtime_start(
                    session_id
                )
                wrapped = self._runtime_start_error(
                    engine_kind=workspace_plan.engine_kind,
                    original=exc,
                    leaked_sandbox_id=leaked_sandbox_id,
                    cleanup_error=cleanup_error,
                )
                raise wrapped from exc
            if startup_guard is not None:
                try:
                    await startup_guard()
                except BaseException:
                    # This exact provisional client is local to the lost
                    # startup. Its allocation remains durably named for the
                    # existing reconciler; it may not destroy a successor box.
                    await self._disconnect_runtime_client(
                        runtime, session_id=session_id, reason="startup owner changed",
                    )
                    raise
            setattr(runtime, "permission_mode_verified", True)
            runtime.user_id = str(user_id or "").strip() or None
            self._runtimes[session_id] = runtime
            self.track_sandbox_metering(
                runtime.sandbox_id,
                user_id=runtime.user_id,
                agent_id=str(getattr(template, "agent_id", "") or "").strip() or None,
                session_id=session_id,
            )
            # Process-local registration is not durable publication. Keep the
            # startup allocation until the lifecycle worker writes READY.
            return runtime

    async def ensure_runtime(
        self,
        session_id: str,
        template: AgentView,
        *,
        sandbox_id: Any = _RUNTIME_SANDBOX_BINDING_UNSPECIFIED,
        assignment_id: str | None = None,
        user_id: str | None = None,
        engine_session_key: str | None = None,
        permission_mode: str | None = None,
        progress_callback: ProgressCallback = None,
        session_kind: str,
        callback_url: str | None = None,
        workspace_plan: RuntimeWorkspacePlan | None = None,
        runtime_identity: dict[str, Any] | None = None,
        startup_guard: Callable[[], Awaitable[Any]] | None = None,
        session: Mapping[str, Any] | None = None,
    ) -> SessionRuntime:
        self._raise_if_quiesced()
        existing = self.get_runtime(session_id, sandbox_id=sandbox_id)
        if existing is not None:
            return existing
        async with self._get_session_lock(session_id):
            self._raise_if_quiesced()
            existing = self._runtimes.get(session_id)
            existing = await self._drop_runtime_for_sandbox_mismatch(
                session_id,
                existing,
                sandbox_id,
                reason="ensure_runtime",
            )
            existing = await self._drop_runtime_for_unusable_client(
                session_id,
                existing,
                reason="ensure_runtime",
            )
            if existing is not None:
                return existing
            eff_sandbox = (
                ""
                if sandbox_id is _RUNTIME_SANDBOX_BINDING_UNSPECIFIED
                else str(sandbox_id or "").strip()
            )
            started_runtime = not bool(eff_sandbox)
            if eff_sandbox:
                attach_plan = workspace_plan or self.plan_runtime_attach(
                    agent_id=str(template.agent_id),
                    session_id=session_id,
                    session_kind=session_kind,
                    sandbox_id=eff_sandbox,
                    engine_session_key=engine_session_key,
                    existing_terminal_cwd=None,
                    engine_kind=str(getattr(template, "engine_kind", "") or ""),
                    runtime_identity=runtime_identity,
                )
                self._validate_runtime_attach_plan(session_id, eff_sandbox, attach_plan)
                from astrabox.core.service.orchestrator.engine.startup import (
                    attach_platform_runtime,
                )

                runtime = await attach_platform_runtime(
                    self,
                    get_engine_adapter(attach_plan.engine_kind),
                    session_id=session_id,
                    sandbox_id=eff_sandbox,
                    template=template,
                    workspace_plan=attach_plan,
                    user_id=user_id,
                    engine_session_key=engine_session_key,
                    permission_mode=permission_mode,
                    runtime_identity=runtime_identity,
                    attach_mode="full",
                    session=session,
                )
            else:
                assignment = str(assignment_id or "").strip()
                if not assignment:
                    raise APIError(
                        code="SANDBOX_ASSIGNMENT_INVALID",
                        message="runtime creation requires a durable assignment_id",
                        status_code=500,
                    )
                if workspace_plan is None:
                    raise APIError(
                        code="WORKSPACE_PLAN_REQUIRED",
                        message="runtime start requires an explicit workspace plan",
                        status_code=500,
                    )
                self._validate_runtime_start_plan(session_id, workspace_plan)
                runtime = await self._start_runtime(
                    session_id=session_id,
                    template=template,
                    assignment_id=assignment,
                    user_id=user_id,
                    permission_mode=permission_mode,
                    progress_callback=progress_callback,
                    callback_url=callback_url,
                    workspace_plan=workspace_plan,
                )
                setattr(runtime, "permission_mode_verified", True)
            try:
                self._raise_if_quiesced()
                self._require_runtime_engine_manifest(runtime)
            except APIError as exc:
                if self._runtimes.get(session_id) is runtime:
                    self._runtimes.pop(session_id, None)
                await self._disconnect_runtime_client(
                    runtime,
                    session_id=session_id,
                    reason=self._quiesced_reason or "runtime publication failed",
                )
                if started_runtime and not self._quiesced_reason:
                    leaked_sandbox_id, cleanup_error = (
                        await self._rollback_runtime_start(session_id)
                    )
                    wrapped = self._runtime_start_error(
                        engine_kind=str(runtime.engine_kind or workspace_plan.engine_kind),
                        original=exc,
                        leaked_sandbox_id=leaked_sandbox_id,
                        cleanup_error=cleanup_error,
                    )
                    raise wrapped from exc
                raise
            if startup_guard is not None:
                try:
                    await startup_guard()
                except BaseException:
                    await self._disconnect_runtime_client(
                        runtime, session_id=session_id, reason="attachment owner changed",
                    )
                    raise
            runtime.user_id = str(user_id or "").strip() or None
            self._runtimes[session_id] = runtime
            self.track_sandbox_metering(
                runtime.sandbox_id,
                user_id=runtime.user_id,
                agent_id=str(getattr(template, "agent_id", "") or "").strip() or None,
                session_id=session_id,
            )
            return runtime

    async def ensure_runtime_lightweight(
        self,
        session_id: str,
        template,
        *,
        sandbox_id: str | None = None,
        user_id: str | None = None,
        engine_session_key: str | None = None,
        permission_mode: str | None = None,
        session_kind: str,
        workspace_plan: RuntimeWorkspacePlan | None = None,
        runtime_identity: dict[str, Any] | None = None,
        session: Mapping[str, Any] | None = None,
    ) -> "SessionRuntime":
        """Return an existing in-memory runtime or attach a lightweight one.

        Unlike ``ensure_runtime``, this skips full workspace preparation: it
        reattaches to the box a session is already bound to.
        """
        self._raise_if_quiesced()
        existing = self.get_runtime(session_id, sandbox_id=sandbox_id)
        if existing is not None:
            return existing
        async with self._get_session_lock(session_id):
            self._raise_if_quiesced()
            existing = self._runtimes.get(session_id)
            existing = await self._drop_runtime_for_sandbox_mismatch(
                session_id,
                existing,
                sandbox_id,
                reason="ensure_runtime_lightweight",
            )
            existing = await self._drop_runtime_for_unusable_client(
                session_id,
                existing,
                reason="ensure_runtime_lightweight",
            )
            if existing is not None:
                return existing
            eff_sandbox = str(sandbox_id or "").strip()
            if not eff_sandbox:
                raise APIError(
                    code="AGENT_RUNTIME_ERROR",
                    message="lightweight attach requires sandbox_id",
                    status_code=400,
                )
            attach_plan = workspace_plan or self.plan_runtime_attach(
                agent_id=str(template.agent_id),
                session_id=session_id,
                session_kind=session_kind,
                sandbox_id=eff_sandbox,
                engine_session_key=engine_session_key,
                existing_terminal_cwd=None,
                engine_kind=str(getattr(template, "engine_kind", "") or ""),
                runtime_identity=runtime_identity,
            )
            self._validate_runtime_attach_plan(session_id, eff_sandbox, attach_plan)
            from astrabox.core.service.orchestrator.engine.startup import (
                attach_platform_runtime,
            )

            runtime = await attach_platform_runtime(
                self,
                get_engine_adapter(attach_plan.engine_kind),
                session_id=session_id,
                sandbox_id=eff_sandbox,
                template=template,
                workspace_plan=attach_plan,
                user_id=user_id,
                engine_session_key=engine_session_key,
                permission_mode=permission_mode,
                runtime_identity=runtime_identity,
                attach_mode="lightweight",
                session=session,
            )
            try:
                self._raise_if_quiesced()
                self._require_runtime_engine_manifest(runtime)
            except APIError:
                if self._runtimes.get(session_id) is runtime:
                    self._runtimes.pop(session_id, None)
                await self._disconnect_runtime_client(
                    runtime,
                    session_id=session_id,
                    reason=self._quiesced_reason or "runtime publication failed",
                )
                raise
            runtime.user_id = str(attach_plan.user_id or user_id or "").strip() or None
            self._runtimes[session_id] = runtime
            self.track_sandbox_metering(
                runtime.sandbox_id,
                user_id=runtime.user_id,
                org_id=str((session or {}).get("org_id") or "").strip() or None,
                agent_id=str((session or {}).get("agent_id") or "").strip() or None,
                session_id=session_id,
            )
            return runtime

    async def evict_runtime(self, session_id: str) -> None:
        async with self._get_session_lock(session_id):
            runtime = self._runtimes.pop(session_id, None)
        if runtime is not None:
            await self._disconnect_evicted_runtime(
                runtime,
                session_id=session_id,
                reason="explicit_evict",
            )

    async def evict_runtime_if_current(
        self,
        session_id: str,
        expected_runtime: SessionRuntime,
    ) -> bool:
        """Evict one observed runtime without racing a concurrent replacement."""

        async with self._get_session_lock(session_id):
            if self._runtimes.get(session_id) is not expected_runtime:
                return False
            runtime = self._runtimes.pop(session_id)
        await self._disconnect_evicted_runtime(
            runtime,
            session_id=session_id,
            reason="sandbox_replacement",
        )
        return True

    async def dispose_runtime_session(
        self,
        session_id: str,
        *,
        sandbox_id: str | None = None,
        engine_kind: str | None = None,
        runtime_identity: dict[str, Any] | None = None,
        engine_session_key: str | None = None,
        runtime_cursor: dict[str, Any] | None = None,
        workspace_ref: dict[str, Any] | None = None,
    ) -> None:
        """Permanently dispose one conversation's resident engine process.

        This is deliberately separate from :meth:`evict_runtime`. Eviction
        only releases reconnectable client resources; this method is for
        lifecycle operations where the conversation is ending for good.
        Without a local client, an adapter with a finalizer can close the
        recorded native conversation in its shared backend.
        """
        async with self._get_session_lock(session_id):
            runtime = self._runtimes.pop(session_id, None)

        resolved_kind = str(engine_kind or "").strip().lower()
        if runtime is not None:
            resolved_kind = (
                str(getattr(runtime, "engine_kind", "") or "").strip().lower() or resolved_kind
            )
            disposed = await self._dispose_runtime_turn_client(runtime)
            if disposed:
                logger.info(
                    "disposed resident engine process session=%s engine=%s source=live-client",
                    session_id,
                    resolved_kind or "<unknown>",
                )
                return

        normalized_sandbox_id = str(sandbox_id or "").strip()
        native_key = str(engine_session_key or "").strip()
        if not (normalized_sandbox_id and resolved_kind):
            return

        disposal = get_engine_adapter(resolved_kind).process_disposal()
        if not isinstance(disposal, EngineProcessDisposalCapability):
            return
        sandbox = await self.connect_sandbox_only(normalized_sandbox_id)
        try:
            await disposal.dispose_process(
                sandbox=sandbox,
                runtime_identity=runtime_identity,
                engine_session_key=native_key,
                runtime_cursor=runtime_cursor,
                workspace_ref=dict(workspace_ref or {}),
            )
        finally:
            close = getattr(sandbox, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    await close()
        logger.info(
            "finished native disposal request session=%s engine=%s source=native-identity",
            session_id,
            resolved_kind,
        )

    async def dispose_terminal_session(
        self,
        session_id: str,
        *,
        sandbox_id: str | None,
        pty_session_id: str | None,
    ) -> None:
        """Terminate the persistent shell owned by one conversation."""
        normalized_sandbox_id = str(sandbox_id or "").strip()
        normalized_pty_session_id = str(pty_session_id or "").strip()
        if not normalized_sandbox_id or not normalized_pty_session_id:
            return
        sandbox = await self.connect_sandbox_only(normalized_sandbox_id)
        try:
            await get_underlying_sandbox(sandbox).processes.close(normalized_pty_session_id)
        finally:
            close = getattr(sandbox, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    await close()
        logger.info(
            "disposed conversation terminal PTY session=%s sandbox=%s pty=%s",
            session_id,
            normalized_sandbox_id,
            normalized_pty_session_id,
        )

    async def terminate_runtime(
        self, session_id: str, fallback_sandbox_id: str | None = None
    ) -> SandboxDestruction:
        """Tear this session's runtime down and destroy the box it was bound to.

        The verdict is about one sandbox — the one the caller asked about — and
        it is what licenses the caller to release that sandbox's last name
        (:func:`~astrabox.seams.sandbox_disposal.may_sever_last_name`). It is
        not a bool, because the three answers this can give are "gone",
        "possibly still running" and "nothing to destroy", and only the first
        of them may clear a pointer.

        Which box. The runtime this process holds is evidence: it was built
        against a real box and carries its id. ``fallback_sandbox_id`` is a
        request from a caller that read it off a row which may since have
        moved. When they disagree, believing only the caller and discarding
        the runtime unkilled would destroy just the id it was handed, leaving
        a stale pointer with a live box torn down at one end and left running
        at the other. So both are destroyed — the runtime's, because this
        process is the last thing holding it, and the requested one, because
        that is what the caller will act on — and the verdict returned is the
        requested box's, so no pointer is released on the strength of a
        different box's death.
        """
        # Runtime creation and registration happen while holding this same
        # lock. Never bypass it on a timer: doing so lets a slow create finish
        # after deletion has already returned, registering a live sandbox with
        # no remaining Session owner. The create path is itself bounded by the
        # configured sandbox readiness deadline; cancellation while waiting
        # leaves both maps untouched so the lifecycle command can be retried.
        async with self._get_session_lock(session_id):
            runtime = self._runtimes.pop(session_id, None)

        pending_ids = self._pending_startup_sandbox_ids(session_id)
        requested_id = str(fallback_sandbox_id or "").strip() or None
        target_id = requested_id or (pending_ids[0] if len(pending_ids) == 1 else None)

        if runtime is None:
            if target_id:
                persisted_placement = await self._release_persisted_placement(
                    session_id=session_id,
                    sandbox_id=target_id,
                )
                if persisted_placement is not None:
                    await self._release_closed_admission(session_id, target_id)
                    if not await self.agent_box_has_other_occupants(
                        target_id, excluding=session_id
                    ):
                        return await self._destroy_and_forget_pending(session_id, target_id)
                    return persisted_placement
                return await self._destroy_and_forget_pending(session_id, target_id)
            if pending_ids:
                # More than one box was created for this session and none was
                # named: destroying "the pending one" would be a guess between
                # them. Destroy all of them — each is unambiguously this session's
                # and unambiguously not a live runtime — and report the last
                # unconfirmed one so nothing upstream reads success.
                return await self._destroy_all_pending(session_id, pending_ids)
            return SandboxDestruction.nothing_named(
                detail=(
                    f"session {session_id} has no runtime in this process, no "
                    "sandbox id was given, and none was recorded for it"
                )
            )
        mismatch = self._runtime_sandbox_mismatch(
            runtime,
            target_id or _RUNTIME_SANDBOX_BINDING_UNSPECIFIED,
        )
        if mismatch is not None:
            runtime_sandbox_id, expected_id = mismatch
            logger.warning(
                "discard stale runtime during terminate session=%s runtime_sandbox=%s expected_sandbox=%s",
                session_id,
                runtime_sandbox_id or "<missing>",
                expected_id,
            )
            await self._disconnect_evicted_runtime(
                runtime,
                session_id=session_id,
                reason="terminate_runtime_sandbox_mismatch",
            )
            if runtime_sandbox_id:
                # The runtime's own box is this process's to destroy, and no
                # other owner is left to notice it. Returning from this branch
                # without killing it would leak the box, so the destroy below
                # is unconditional.
                stale = await self._destroy_and_forget_pending(session_id, runtime_sandbox_id)
                if not stale.confirmed:
                    logger.error(
                        "terminate session=%s discarded a stale runtime whose "
                        "sandbox %s was not confirmed destroyed: %s",
                        session_id,
                        runtime_sandbox_id,
                        stale.detail,
                    )
            return await self._destroy_and_forget_pending(session_id, expected_id)


        T = self._TERMINATE_OP_TIMEOUT_SECONDS
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(
                self._close_runtime_turn_client(runtime),
                timeout=T,
            )
        if runtime.agent is not None:
            try:
                await self._await_on_owner_loop(
                    runtime,
                    asyncio.wait_for(runtime.agent.stop(), timeout=T),
                    action="terminate.agent.stop",
                )
            except BaseException as exc:
                logger.warning("agent stop failed session=%s err=%s", session_id, exc)

        underlying = get_underlying_sandbox(runtime.sandbox)
        if underlying is not None:
            # close() is optional on SandboxHandle: getattr-guard so its absence
            # is a normal shape, not a fake AttributeError; suppress(Exception)
            # — never BaseException, which would swallow CancelledError
            # mid-shutdown. The handle's own kill() is deliberately not used as
            # the destruction: it reports only that the SDK call returned, and a
            # destruction that nothing observed twice may not clear a pointer.
            close = getattr(underlying, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(close(), timeout=T)

        destroy_id = str(runtime.sandbox_id or target_id or "").strip()
        if runtime.isolated_session_id:
            # Release this conversation's isolated session first. Destroy the
            # shared sandbox only when no occupants remain; retaining empty
            # sandboxes would consume capacity until their leases expire.
            released = await self._release_runtime_placement(runtime, session_id=session_id)
            if released and destroy_id:
                await self._release_closed_admission(session_id, destroy_id)
            detail = (
                f"session {session_id} ran in isolated session "
                f"{runtime.isolated_session_id} of box {destroy_id or '<unknown>'}; "
            )
            if released and destroy_id and not await self.agent_box_has_other_occupants(
                destroy_id, excluding=session_id
            ):
                return await self._destroy_and_forget_pending(session_id, destroy_id)
            if released:
                return SandboxDestruction.retained(
                    destroy_id,
                    detail=(
                        detail + "the session was closed and the agent-owned box remains "
                        "durably named"
                    ),
                )
            return SandboxDestruction.refused(
                destroy_id,
                detail=(
                    detail + "the isolated session could not be confirmed closed, so "
                    "the box address must be retained for reconciliation"
                ),
            )
        if not destroy_id:
            return SandboxDestruction.nothing_named(
                detail=(
                    f"session {session_id} had a runtime bound to no sandbox id, and none was given"
                )
            )
        return await self._destroy_and_forget_pending(session_id, destroy_id)

    async def _release_closed_admission(self, session_id: str, sandbox_id: str) -> None:
        """Withdraw a closed placement even after its Agent prefers another box."""

        from astrabox.persistence.repository.agent_repository import AgentRepository

        session = await self._sessions_repo.get_session_including_deleted(session_id)
        agent_id = str((session or {}).get("agent_id") or "").strip()
        if agent_id:
            await AgentRepository().release_box_admission(
                agent_id, sandbox_id=sandbox_id, session_id=session_id
            )

    async def _release_persisted_placement(
        self,
        *,
        session_id: str,
        sandbox_id: str,
    ) -> SandboxDestruction | None:
        """Close a shared conversation's isolated session after host restart."""
        session = await SessionRepository().get_session(session_id)
        if not isinstance(session, dict):
            return None
        if str(session.get("sandbox_id") or "").strip() != str(sandbox_id):
            return None
        identity = session.get("runtime_identity")
        if not isinstance(identity, dict):
            return None
        isolated_session_id = str(identity.get("isolated_session_id") or "").strip()
        if not isolated_session_id:
            return None
        terminal_isolated_session_id = str(
            identity.get("terminal_isolated_session_id") or ""
        ).strip()
        backend = str(session.get("sandbox_backend") or "").strip().lower()
        if not backend:
            backend = await self._resolve_sandbox_backend(sandbox_id)
        provider = sandbox_for_name(backend)
        failure: Exception | None = None
        for child_id in (terminal_isolated_session_id, isolated_session_id):
            if not child_id:
                continue
            try:
                await provider.close_isolated_session(sandbox_id, child_id)
            except Exception as exc:
                failure = failure or exc
        if failure is not None:
            raise failure
        from astrabox.core.service.orchestrator.runtime.storage.mounts import (
            detach_shared_conversation_workspace,
        )

        try:
            await detach_shared_conversation_workspace(
                backend=provider,
                sandbox_id=sandbox_id,
                runtime_identity=identity,
                workspace_id=str(session.get("workspace_id") or "").strip() or None,
            )
        except Exception as exc:
            logger.error(
                "terminate session=%s could not detach dynamic submount in box=%s: %s",
                session_id,
                sandbox_id,
                exc,
            )
        logger.info(
            "terminate closed persisted isolated sessions after restart "
            "session=%s agent_iso=%s terminal_iso=%s box=%s",
            session_id,
            isolated_session_id,
            terminal_isolated_session_id or "<none>",
            sandbox_id,
        )
        return SandboxDestruction.retained(
            sandbox_id,
            detail=(
                f"session {session_id} used isolated session "
                f"{isolated_session_id} of shared box {sandbox_id}; the session "
                "was closed and the agent-owned box was left running"
            ),
        )

    async def _destroy_and_forget_pending(
        self, session_id: str, sandbox_id: str
    ) -> SandboxDestruction:
        """Destroy one box; drop its pending name only once that is CONFIRMED.

        The pairing rule applied to this process's own memory: the pending set
        is a name, and the in-memory name is the last one a box has before its
        id reaches a row. Forgetting it on an unconfirmed destroy is the same
        defect as clearing a persisted pointer on one.
        """
        destruction = await self.destroy_sandbox_by_id(sandbox_id)
        if destruction.confirmed:
            self._forget_pending_sandbox(session_id, sandbox_id)
        return destruction

    async def _destroy_all_pending(
        self, session_id: str, pending_ids: list[str]
    ) -> SandboxDestruction:
        last_unconfirmed: SandboxDestruction | None = None
        for pending in pending_ids:
            destruction = await self._destroy_and_forget_pending(session_id, pending)
            if not destruction.confirmed:
                last_unconfirmed = destruction
                logger.error(
                    "terminate session=%s could not confirm the destruction of "
                    "sandbox %s recorded for it: %s",
                    session_id,
                    pending,
                    destruction.detail,
                )
        if last_unconfirmed is not None:
            return last_unconfirmed
        return SandboxDestruction.confirmed_gone(
            pending_ids[-1],
            detail=(
                f"every sandbox recorded for session {session_id} "
                f"({', '.join(pending_ids)}) was confirmed destroyed"
            ),
        )

    def _forget_pending_sandbox(self, session_id: str, sandbox_id: str) -> None:
        pending = self._pending_startup_allocations.get(session_id)
        if not pending:
            return
        target = str(sandbox_id or "").strip()
        pending[:] = [item for item in pending if item.sandbox_id != target]
        if not pending:
            self._pending_startup_allocations.pop(session_id, None)

    def _forget_pending_allocation(
        self,
        session_id: str,
        allocation: SandboxAllocation,
    ) -> None:
        pending = self._pending_startup_allocations.get(session_id)
        if not pending:
            return
        pending[:] = [item for item in pending if item != allocation]
        if not pending:
            self._pending_startup_allocations.pop(session_id, None)

    def _remember_pending_allocation(
        self,
        session_id: str,
        allocation: SandboxAllocation,
    ) -> None:
        pending = self._pending_startup_allocations.setdefault(session_id, [])
        if allocation not in pending:
            pending.append(allocation)

    def _pending_startup_sandbox_ids(self, session_id: str) -> list[str]:
        return sorted(
            {item.sandbox_id for item in self._pending_startup_allocations.get(session_id, ())}
        )

    def _is_terminal_sandbox_lifecycle_probe(
        self,
        probe: SandboxLifecycleProbeResult,
    ) -> bool:
        probe_status = str(getattr(probe, "probe_status", "") or "").strip()
        if probe_status == SANDBOX_LIFECYCLE_PROBE_NOT_FOUND:
            return True
        # A known terminal lifecycle state is authoritative whether the provider
        # tagged the probe OK or PROBE_FAILED. A backend may report a
        # stopped/exited/dead container as PROBE_FAILED(sandbox_state="exited"|
        # "dead"|"stopped") after a successful inspect — a confirmed death that must
        # converge. A transient PROBE_FAILED (dockerd unreachable, backend
        # unresolved, or a timed-out probe) carries an empty sandbox_state and stays
        # non-terminal, so it never converges a live binding.
        #
        # A parked box is deliberately absent from that set: this predicate decides
        # whether to stop naming a sandbox, and a paused one is the case where the
        # name is the only way back to the files. See _PARKED_SANDBOX_STATES.
        return (
            str(getattr(probe, "sandbox_state", None) or "").strip().lower()
            in _SANDBOX_RESOURCE_GONE_STATES
        )


    # ── Agent startup orchestration ────────────────────────────────


    async def _record_startup_allocation(
        self,
        session_id: str,
        allocation: SandboxAllocation,
        *,
        replaces: SandboxAllocation | None = None,
    ) -> None:
        """Name a provisioned resource durably before startup can await again.

        Memory is written first so an ordinary exception can still clean up if
        the database write itself fails. The failed durable write is then
        raised: continuing would turn a process restart into an unaddressable
        resource. A whole sandbox and isolated sessions deliberately share this
        path, while their different release authority remains in ``scope``.

        A startup names one resource again at each later hand-off point. When
        this attempt's own fenced write already left exactly ``allocation`` on
        the row, and this manager has not released or adopted it since, that
        write is the durable address and the call returns without checking the
        claim or writing again. The attempt's next fenced write still refuses
        a superseded claim and retains everything it allocated.
        """

        target_session = str(session_id or "").strip()
        if not target_session:
            raise ValueError("recording a startup allocation requires session_id")
        ownership = current_recovery(target_session)
        if (
            ownership is not None
            and replaces is None
            and allocation in ownership.recorded_allocations
            and allocation in self._pending_startup_allocations.get(target_session, ())
        ):
            return
        if ownership is not None:
            if allocation not in ownership.allocations:
                ownership.allocations.append(allocation)
            ownership.recorded_allocations.clear()
        self._remember_pending_allocation(target_session, allocation)
        self._sandbox_backend_cache[allocation.sandbox_id] = (
            allocation.sandbox_backend
        )
        try:
            if ownership is not None:
                if replaces is not None and replaces.sandbox_id != allocation.sandbox_id:
                    await ownership.require_current()
                else:
                    await ownership.check_lock()
            if replaces is not None and replaces.sandbox_id != allocation.sandbox_id:
                # A competing shared-box claim can win after this startup borrowed
                # a candidate. Keep both names until the unused candidate is gone;
                # the new isolated sessions are already in the local rollback set.
                provider = sandbox_for_name(replaces.sandbox_backend)
                destruction = await provider.confirm_destroyed(replaces.sandbox_id)
                if not destruction.confirmed:
                    raise APIError(
                        code="SANDBOX_CLEANUP_UNCONFIRMED",
                        message=(
                            f"unused startup candidate {replaces.sandbox_id!r} could "
                            f"not be destroyed: {destruction.detail}"
                        ),
                        status_code=502,
                        data={"leaked_sandbox_id": replaces.sandbox_id},
                    )
            if replaces is None:
                await self._sessions_repo.record_startup_allocation(
                    target_session,
                    allocation.as_record(),
                    **({"owner_expected": ownership.expected} if ownership is not None else {}),
                )
            else:
                await self._sessions_repo.record_startup_allocation(
                    target_session,
                    allocation.as_record(),
                    replaces=replaces.as_record(),
                    **({"owner_expected": ownership.expected} if ownership is not None else {}),
                )
            if replaces is not None and replaces != allocation:
                self._forget_pending_allocation(target_session, replaces)
            if ownership is not None:
                ownership.recorded_allocations.append(allocation)
        except BaseException as exc:
            if ownership is not None:
                record = {
                    "allocation": allocation.as_record(),
                    "sandbox_generation": ownership.sandbox_generation,
                    "assignment_id": ownership.assignment_id,
                }
                try:
                    await self._sessions_repo.retain_startup_allocation(target_session, record)
                except BaseException as retention_error:
                    logger.error(
                        "startup allocation retention failed session=%s receipt=%s",
                        target_session,
                        record,
                        exc_info=True,
                    )
                    raise APIError(
                        code="SANDBOX_CLEANUP_UNCONFIRMED",
                        message=f"startup allocation could not be published or retained: {retention_error}",
                        status_code=502,
                        data={"retained_allocation": record, "retention_confirmed": False},
                    ) from exc
            raise

    async def _load_startup_allocation(
        self,
        session_id: str,
    ) -> SandboxAllocation | None:
        session = await self._sessions_repo.get_session_including_deleted(session_id)
        raw = (session or {}).get("startup_allocation")
        if raw is None:
            return None
        try:
            allocation = SandboxAllocation.from_record(raw)
        except ValueError as exc:
            raise APIError(
                code="STARTUP_ALLOCATION_INVALID",
                message=(
                    f"session {session_id!r} has an invalid startup allocation: {exc}"
                ),
                status_code=500,
            ) from exc
        self._sandbox_backend_cache[allocation.sandbox_id] = (
            allocation.sandbox_backend
        )
        return allocation

    async def _complete_startup_allocation(
        self,
        session_id: str,
        allocation: SandboxAllocation,
    ) -> None:
        """Drop a startup name only after release or durable owner publication."""

        cleared = await self._sessions_repo.clear_startup_allocation(
            session_id,
            allocation=allocation.as_record(),
        )
        if not cleared:
            raise RuntimeError(
                "startup allocation moved before completion "
                f"session={session_id!r} sandbox={allocation.sandbox_id!r}"
            )
        self._forget_pending_allocation(session_id, allocation)

    async def _finish_released_startup_allocation(
        self,
        session_id: str,
        allocation: SandboxAllocation,
        *,
        clear_durable_record: bool,
    ) -> tuple[bool, str]:
        """Forget one released resource without severing another attempt's name."""

        self._forget_pending_allocation(session_id, allocation)
        if not clear_durable_record:
            return True, ""
        try:
            await self._complete_startup_allocation(
                session_id,
                allocation,
            )
        except BaseException as exc:
            return (
                False,
                "resource released but its startup allocation record could not "
                f"be cleared: {type(exc).__name__}: {exc}",
            )
        return True, ""

    async def _allocation_box_is_gone(
        self,
        allocation: SandboxAllocation,
    ) -> bool:
        provider = sandbox_for_name(allocation.sandbox_backend)
        try:
            probe = await provider.probe(allocation.sandbox_id)
        except NotImplementedError:
            return False
        except Exception:
            return False
        return str(getattr(probe, "probe_status", "") or "").strip() == (
            SANDBOX_LIFECYCLE_PROBE_NOT_FOUND
        )

    async def _release_startup_allocation(
        self,
        session_id: str,
        allocation: SandboxAllocation,
        *,
        clear_durable_record: bool,
    ) -> StartupAllocationCleanup:
        """Release exactly the resource scope named by one allocation."""

        ownership = current_recovery(session_id)
        source = await self._sessions_repo.get_session_including_deleted(session_id)
        if any(
            retained.get("native_state_save_required")
            and retained.get("allocation") == allocation.as_record()
            for retained in (source or {}).get("retained_startup_allocations") or ()
        ):
            destruction = SandboxDestruction.refused(
                allocation.sandbox_id, detail="native state must be saved before this allocation can be released",
            )
            return StartupAllocationCleanup(
                allocation=allocation, released=False, record_cleared=False,
                destruction=destruction, detail=destruction.detail,
            )
        if allocation.scope == "sandbox":
            sessions, workspaces, agent = await asyncio.gather(
                self._sessions_repo.list_sessions_by_sandbox_id(allocation.sandbox_id),
                AssistantWorkspaceRepository().list_workspaces_by_sandbox_id(allocation.sandbox_id),
                AgentRepository().find_agent_by_sandbox_id(allocation.sandbox_id),
            )
            if sessions or workspaces or agent:
                if ownership is not None:
                    record = {
                        "allocation": allocation.as_record(),
                        "sandbox_generation": ownership.sandbox_generation,
                        "assignment_id": ownership.assignment_id,
                    }
                    await self._sessions_repo.retain_startup_allocation(session_id, record)
                # Background reconciliation has no task context. Its exact
                # durable startup_allocation remains the name for this scope.
                destruction = SandboxDestruction.refused(
                    allocation.sandbox_id,
                    detail="startup allocation is retained because a durable runtime owner binds the box",
                )
                return StartupAllocationCleanup(
                    allocation=allocation,
                    released=False,
                    record_cleared=False,
                    destruction=destruction,
                    detail=destruction.detail,
                )

        destruction: SandboxDestruction | None = None
        if await self._allocation_box_is_gone(allocation):
            destruction = SandboxDestruction.confirmed_gone(
                allocation.sandbox_id,
                detail="the provider no longer reports the allocation's sandbox",
            )
        else:
            runtime = self._runtimes.get(session_id)
            if (
                current_recovery(session_id) is None
                and runtime is not None
                and str(runtime.sandbox_id or "").strip() == allocation.sandbox_id
            ):
                destruction = await self.terminate_runtime(
                    session_id,
                    fallback_sandbox_id=allocation.sandbox_id,
                )
            elif allocation.scope == "isolated_sessions":
                provider = sandbox_for_name(allocation.sandbox_backend)
                try:
                    for isolated_session_id in allocation.isolated_session_ids:
                        await provider.close_isolated_session(
                            allocation.sandbox_id,
                            isolated_session_id,
                        )
                except Exception as exc:
                    return StartupAllocationCleanup(
                        allocation=allocation,
                        released=False,
                        record_cleared=False,
                        detail=(
                            "isolated-session release failed: "
                            f"{type(exc).__name__}: {exc}"
                        ),
                    )
                from astrabox.core.service.orchestrator.runtime.storage.mounts import (
                    detach_shared_conversation_workspace,
                )

                try:
                    session = await self._sessions_repo.get_session_including_deleted(session_id)
                    identity = (session or {}).get("runtime_identity") if isinstance(session, dict) else None
                    await detach_shared_conversation_workspace(
                        backend=provider,
                        sandbox_id=allocation.sandbox_id,
                        runtime_identity=identity if isinstance(identity, dict) else None,
                        workspace_id=(
                            str(session.get("workspace_id") or "").strip() or None
                            if isinstance(session, dict)
                            else None
                        ),
                    )
                except Exception as exc:
                    logger.warning(
                        "startup allocation cleanup could not detach dynamic submount "
                        "session=%s box=%s: %s",
                        session_id,
                        allocation.sandbox_id,
                        exc,
                    )
                destruction = SandboxDestruction.retained(
                    allocation.sandbox_id,
                    detail=(
                        "the startup's isolated sessions were closed and the "
                        "longer-lived sandbox was retained"
                    ),
                )
            else:
                provider = sandbox_for_name(allocation.sandbox_backend)
                try:
                    claim = await provider.claim_of(
                        allocation.sandbox_id,
                        expected_session_id=session_id,
                    )
                except Exception as exc:
                    destruction = SandboxDestruction.refused(
                        allocation.sandbox_id,
                        detail=f"the startup allocation claim failed: {exc}",
                    )
                else:
                    if not claim.may_destroy:
                        destruction = SandboxDestruction.refused(
                            allocation.sandbox_id,
                            detail=claim.detail,
                        )
                        # A pooled candidate moves to the Agent before its
                        # isolated placement is published. The Session may
                        # relinquish that reservation, never destroy the box
                        # now owned by the Agent and possibly its siblings.
                        from astrabox.core.service.orchestrator.agent.runtime_generation import (
                            agent_runtime_owner_id,
                        )

                        session = await self._sessions_repo.get_session_including_deleted(
                            session_id
                        )
                        agent_id = str((session or {}).get("agent_id") or "").strip()
                        if agent_id:
                            agent_claim = await provider.claim_of(
                                allocation.sandbox_id,
                                expected_session_id=agent_runtime_owner_id(agent_id),
                            )
                            if agent_claim.may_destroy:
                                destruction = SandboxDestruction.retained(
                                    allocation.sandbox_id,
                                    detail="startup reservation handed to its Agent owner",
                                )
                    else:
                        destruction = await self._destroy_and_forget_pending(
                            session_id,
                            allocation.sandbox_id,
                        )

        released = destruction.confirmed or destruction.outcome == "RETAINED"
        if not released:
            return StartupAllocationCleanup(
                allocation=allocation,
                released=False,
                record_cleared=False,
                destruction=destruction,
                detail=destruction.detail,
            )
        record_cleared, record_detail = await self._finish_released_startup_allocation(
            session_id,
            allocation,
            clear_durable_record=clear_durable_record,
        )
        return StartupAllocationCleanup(
            allocation=allocation,
            released=True,
            record_cleared=record_cleared,
            destruction=destruction,
            detail=record_detail or destruction.detail,
        )

    async def _cleanup_pending_startup_allocations(
        self,
        session_id: str,
    ) -> StartupAllocationCleanup:
        """Roll back only allocations created by this manager process."""

        ownership = current_recovery(session_id)
        pending = (tuple(ownership.allocations) if ownership is not None
                   else tuple(self._pending_startup_allocations.get(session_id, ())))
        if not pending:
            destruction = SandboxDestruction.nothing_named(
                detail=(
                    f"startup cleanup for session={session_id} had no "
                    "process-owned allocation to release"
                )
            )
            return StartupAllocationCleanup(
                allocation=None,
                released=True,
                destruction=destruction,
                detail=destruction.detail,
            )

        results: list[StartupAllocationCleanup] = []
        for allocation in pending:
            results.append(
                await self._release_startup_allocation(
                    session_id,
                    allocation,
                    clear_durable_record=True,
                )
            )
        failures = [
            result
            for result in results
            if not result.released or not result.record_cleared
        ]
        if failures:
            first = failures[0]
            return StartupAllocationCleanup(
                allocation=first.allocation,
                released=all(result.released for result in results),
                record_cleared=all(result.record_cleared for result in results),
                destruction=first.destruction,
                detail="; ".join(result.detail for result in failures if result.detail),
            )
        last = results[-1]
        return StartupAllocationCleanup(
            allocation=last.allocation if len(results) == 1 else None,
            released=True,
            record_cleared=True,
            destruction=last.destruction,
            detail="; ".join(result.detail for result in results if result.detail),
        )

    async def cleanup_startup_allocation(
        self,
        session_id: str,
        *,
        fallback_sandbox_id: str | None = None,
    ) -> StartupAllocationCleanup:
        """Release a startup resource from its durable scope after a restart.

        Whole-box records are destroyed only after the provider's ownership
        metadata names this Session. Shared records close only their exact
        isolated sessions. The latter never falls through to box destruction:
        failure keeps the allocation record for the next reconciliation tick.
        """

        if current_recovery(session_id) is not None:
            # A recovery may resume after another host started a new generation.
            # Its context names only the resources this exact attempt created.
            return await self._cleanup_pending_startup_allocations(session_id)
        allocation = await self._load_startup_allocation(session_id)
        fallback = str(fallback_sandbox_id or "").strip() or None
        if allocation is None:
            pending = tuple(self._pending_startup_allocations.get(session_id, ()))
            if pending:
                if fallback and any(item.sandbox_id != fallback for item in pending):
                    return StartupAllocationCleanup(
                        allocation=pending[0],
                        released=False,
                        record_cleared=False,
                        destruction=SandboxDestruction.refused(
                            pending[0].sandbox_id,
                            detail=(
                                "startup cleanup received a sandbox different from "
                                f"a process-owned allocation: fallback={fallback!r}"
                            ),
                        ),
                        detail="startup allocation sandbox mismatch",
                    )
                return await self._cleanup_pending_startup_allocations(session_id)
            if self._runtimes.get(session_id) is not None:
                destruction = await self.terminate_runtime(
                    session_id,
                    fallback_sandbox_id=fallback,
                )
            else:
                if fallback:
                    destruction = await self._destroy_and_forget_pending(
                        session_id,
                        fallback,
                    )
                else:
                    destruction = SandboxDestruction.nothing_named(
                        detail=(
                            f"startup cleanup for session={session_id} had no "
                            "runtime or allocation to release"
                        )
                    )
            released = destruction.confirmed or destruction.outcome == "RETAINED"
            return StartupAllocationCleanup(
                allocation=None,
                released=released,
                record_cleared=True,
                destruction=destruction,
                detail=destruction.detail,
            )

        if fallback and fallback != allocation.sandbox_id:
            return StartupAllocationCleanup(
                allocation=allocation,
                released=False,
                record_cleared=False,
                destruction=SandboxDestruction.refused(
                    allocation.sandbox_id,
                    detail=(
                        "startup cleanup received a sandbox different from its "
                        f"durable allocation: fallback={fallback!r}"
                    ),
                ),
                detail="startup allocation sandbox mismatch",
            )

        return await self._release_startup_allocation(
            session_id,
            allocation,
            clear_durable_record=True,
        )

    async def retire_sandboxes_with_stale_network_wiring(
        self,
        *,
        backend: str,
        page_size: int = 100,
        prefetched_inventory: Sequence[Any] | None = None,
        retired_ids: set[str] | None = None,
    ) -> dict[str, int]:
        """Destroy every ``backend`` box whose recorded addresses differ from the deployment's.

        A box fixes the deployment's sandbox-facing addresses when it is created
        (``SandboxProvider.created_with_current_network_wiring``). After they
        change — on the Docker stack, a sandbox edge that came back from a
        restart with a new bridge address — the box can reach neither the model
        nor the platform, and its egress policy still exempts the edge's old
        address, which Docker may since have given to another sandbox. Its
        owners keep their history: a turn that reaches the destroyed box finds
        it gone and resumes the conversation from its store on a new one, as
        after any out-of-band loss. The whole inventory is read, every page,
        because every stale box is both. Inventory the provider's own
        preparation still owns is left to it: the provider refuses a stale
        member when it is acquired, and the ownerless reap destroys one no
        pool hands out (:meth:`SandboxProvider.unclaimed_sandbox_refusal`).

        Only this Environment's boxes are read. Other targets in the same
        installation can have different callbacks and sandbox edges while
        their boxes remain valid. Unlabelled boxes are outside this census;
        their persisted owners still drive ordinary lifecycle maintenance.
        """

        summary = {
            "stale_wiring_scanned": 0,
            "stale_wiring_retired": 0,
            "stale_wiring_failures": 0,
        }
        stale: list[str] = []
        page_number = 1
        try:
            ownership = await _this_environment_names_boxes()
            provider = sandbox_for_name(backend)
        except Exception:
            logger.exception(
                "stale-wiring retirement could not resolve the installation id or "
                "the %r backend",
                backend,
            )
            summary["stale_wiring_failures"] += 1
            return summary
        if prefetched_inventory is not None:
            for descriptor in prefetched_inventory:
                sandbox_id = str(getattr(descriptor, "sandbox_id", "") or "").strip()
                if not sandbox_id or not _is_this_targets_box(descriptor, ownership):
                    continue
                summary["stale_wiring_scanned"] += 1
                if (
                    provider.owns_unclaimed_sandbox(descriptor)
                    or provider.created_with_current_network_wiring(descriptor)
                ):
                    continue
                stale.append(sandbox_id)
        else:
            while True:
                try:
                    page = await provider.list_sandboxes(
                        page=page_number, page_size=page_size, metadata=ownership
                    )
                except Exception:
                    logger.exception(
                        "stale-wiring retirement could not list the %r backend's inventory",
                        backend,
                    )
                    summary["stale_wiring_failures"] += 1
                    return summary
                for descriptor in getattr(page, "items", ()):
                    sandbox_id = str(getattr(descriptor, "sandbox_id", "") or "").strip()
                    if not sandbox_id:
                        continue
                    summary["stale_wiring_scanned"] += 1
                    if (
                        not _is_this_targets_box(descriptor, ownership)
                        or provider.owns_unclaimed_sandbox(descriptor)
                        or provider.created_with_current_network_wiring(descriptor)
                    ):
                        continue
                    stale.append(sandbox_id)
                if not getattr(page, "has_next_page", False):
                    break
                page_number += 1
        if stale:
            semaphore = asyncio.Semaphore(8)

            async def _retire_one(sandbox_id: str) -> None:
                async with semaphore:
                    try:
                        destruction = await provider.confirm_destroyed(sandbox_id)
                    except Exception:
                        logger.exception("stale-wiring retirement failed box=%s", sandbox_id)
                        summary["stale_wiring_failures"] += 1
                        return
                    if destruction.confirmed:
                        summary["stale_wiring_retired"] += 1
                        if retired_ids is not None:
                            retired_ids.add(sandbox_id)
                        logger.warning(
                            "retired box=%s: its recorded network wiring differs from "
                            "this deployment's; its conversations continue on a new box",
                            sandbox_id,
                        )
                    else:
                        summary["stale_wiring_failures"] += 1
                        logger.error(
                            "stale-wiring retirement could not confirm destruction "
                            "box=%s: %s",
                            sandbox_id,
                            destruction.detail,
                        )

            await asyncio.gather(*(_retire_one(sid) for sid in stale))
        return summary

    async def reap_ownerless_sandboxes(
        self,
        *,
        backend: str,
        grace_seconds: float = 600.0,
        page_size: int = 100,
        prefetched_inventory: Sequence[Any] | None = None,
        client_pools: Collection[str] | None = None,
    ) -> dict[str, int]:
        """Give back every managed ``backend`` box that no row names any more.

        The population the row-driven sweep cannot see: a lend abandoned by
        its client (the server finished the Pod after the caller's deadline)
        exists only in the control plane — no session ever adopted it, no
        agent row points at it. Measured after one saturated lane, twelve of
        fourteen live boxes were exactly this, each holding ~2 GiB on a
        four-hour lease. The grace keeps a box that was created moments ago
        for a session still writing its rows.

        "No row names it" requires both installation and environment
        ownership. Another target can be creating a box whose binding is not
        published yet. Inventory is filtered by both create-time facts and
        checked again before any box is destroyed.

        A box the provider's preparation still owns (its client pools'
        unclaimed members) is the provider's to remove, unless the provider
        says it will never be handed out
        (:meth:`SandboxProvider.unclaimed_sandbox_refusal`), as for a member of
        a pool that no Agent records: then it is destroyed here like an
        ownerless box. The grace is also how long such a member is kept after
        a pool hands it out, while its owner is being published.

        The whole inventory is read, every page, before any box is given back.
        The control plane lists newest first, so one page would hold the same
        young and owned boxes on every tick and never reach an older ownerless
        one, and giving boxes back while paging would move the rest between
        pages.
        """

        from datetime import datetime, timezone

        from astrabox.persistence.repository.agent_repository import (
            AgentRepository,
        )

        summary = {
            "ownerless_scanned": 0,
            "ownerless_reaped": 0,
            "ownerless_kept": 0,
            "ownerless_reap_failures": 0,
        }
        inventory: list[Any] = []
        agent_repo = AgentRepository()
        try:
            ownership = await _this_environment_names_boxes()
            provider = sandbox_for_name(backend)
            # Read before the inventory. A pool missing here finished
            # retiring before this read, and its namespace was fenced before
            # that, so every hand-out from it renewed its box before the
            # listing below reads the box's expiry.
            resolved_pools = (
                await agent_repo.list_client_pool_names(backend=backend)
                if client_pools is None
                else client_pools
            )
            if prefetched_inventory is not None:
                inventory = [
                    descriptor
                    for descriptor in prefetched_inventory
                    if _is_this_targets_box(descriptor, ownership)
                ]
            else:
                page_number = 1
                while True:
                    page = await provider.list_sandboxes(
                        page=page_number, page_size=page_size, metadata=ownership
                    )
                    inventory.extend(getattr(page, "items", ()))
                    if not getattr(page, "has_next_page", False):
                        break
                    page_number += 1
        except Exception:
            logger.exception("ownerless reap could not list the %r backend's inventory", backend)
            summary["ownerless_reap_failures"] += 1
            return summary
        now = datetime.now(timezone.utc)
        for descriptor in inventory:
            sandbox_id = str(getattr(descriptor, "sandbox_id", "") or "").strip()
            if not sandbox_id:
                continue
            summary["ownerless_scanned"] += 1
            try:
                if not _is_this_targets_box(descriptor, ownership):
                    summary["ownerless_kept"] += 1
                    continue
                created_at = getattr(descriptor, "created_at", None)
                if created_at is not None:
                    age = (now - created_at).total_seconds()
                    if age < grace_seconds:
                        summary["ownerless_kept"] += 1
                        continue
                # The provider's unclaimed preparation is its own to remove,
                # except a box it says will never be handed out.
                refusal = None
                if provider.owns_unclaimed_sandbox(descriptor):
                    refusal = await provider.unclaimed_sandbox_refusal(
                        descriptor,
                        client_pools=resolved_pools,
                        grace_seconds=grace_seconds,
                    )
                    if refusal is None:
                        summary["ownerless_kept"] += 1
                        continue
                owner, agents = await asyncio.gather(
                    self._sessions_repo.find_session_by_sandbox_id(sandbox_id),
                    agent_repo.list_agents_by_sandbox_id(sandbox_id),
                )
                if owner is not None or agents:
                    summary["ownerless_kept"] += 1
                    continue
                if refusal is not None:
                    # No conversation is in a box still carrying its pool's
                    # identity: the platform records a startup allocation or
                    # adopts the box before a conversation or a seat claim can
                    # reach it. Its live isolated sessions are the seats its
                    # pool prepared, which the live census would count as
                    # occupants, so only the records are asked.
                    occupied = await self.agent_box_has_other_recorded_occupants(
                        sandbox_id, excluding=""
                    )
                else:
                    occupied = await self.agent_box_has_other_occupants(
                        sandbox_id, excluding="", provider=provider
                    )
                if occupied:
                    summary["ownerless_kept"] += 1
                    continue
                from astrabox.core.service.orchestrator.runtime.storage.reclaim import (
                    reclaim_live_sandbox_workspace,
                )

                try:
                    await reclaim_live_sandbox_workspace(
                        backend=provider,
                        sandbox_id=sandbox_id,
                    )
                except Exception as exc:
                    logger.warning(
                        "ownerless reap live workspace reclaim failed box=%s err=%s",
                        sandbox_id,
                        exc,
                    )
                destruction = await provider.confirm_destroyed(sandbox_id)
                if destruction.confirmed:
                    summary["ownerless_reaped"] += 1
                    if refusal is not None:
                        logger.warning(
                            "ownerless reap: destroyed unclaimed prepared box=%s: %s",
                            sandbox_id,
                            refusal,
                        )
                    else:
                        logger.info(
                            "ownerless reap: gave back box=%s (no session or "
                            "agent row names it)",
                            sandbox_id,
                        )
                else:
                    summary["ownerless_reap_failures"] += 1
                    logger.warning(
                        "ownerless reap could not confirm destruction "
                        "box=%s: %s",
                        sandbox_id,
                        destruction.detail,
                    )
            except Exception:
                logger.exception("ownerless reap failed box=%s", sandbox_id)
                summary["ownerless_reap_failures"] += 1
        return summary

    async def keep_prewarmed_agents_ready(self) -> dict[str, int]:
        """Maintain prewarmed capacity without waiting for Session activity.

        Renew resident shared-box leases, schedule the reaping of stale seats,
        and periodically reconcile each Agent's prepared capacity, which keeps
        its client-pool scheduler running in this process; the pool itself
        replenishes. Return counts of attempted work and failures.

        Every Agent with prepared capacity is visited on every tick, read in
        pages. The per-Agent work is in-memory unless something is due.
        """
        from astrabox.core.service.orchestrator.agent.prepared_slots import (
            prepared_seat_is_stale,
            slot_manifests,
        )
        from astrabox.persistence.repository.agent_repository import (
            AgentRepository,
        )

        summary = {
            "prewarm_agents_scanned": 0,
            "agent_box_leases_renewed": 0,
            "prepared_seats_reaped": 0,
            "prepared_capacity_reconciled": 0,
            "prewarm_sweep_failures": 0,
        }
        repo = AgentRepository()
        rows: list[dict[str, Any]] = []
        try:
            async for row in iter_keyset_pages(
                lambda after: repo.list_agents_with_prepared_capacity(
                    after_agent_id=after, limit=SWEEP_PAGE_SIZE
                ),
                key="agent_id",
            ):
                rows.append(row)
        except Exception:
            logger.exception("prewarm sweep could not list prewarm-enabled Agents")
            summary["prewarm_sweep_failures"] += 1
            return summary
        lease = int(getattr(self._settings, "sandbox_lease_seconds", 14400))
        threshold = int(
            getattr(self._settings, "sandbox_lease_renew_threshold_seconds", 3600)
        )
        now = time.monotonic()
        for row in rows:
            agent_id = str((row or {}).get("agent_id") or "").strip()
            if not agent_id:
                continue
            summary["prewarm_agents_scanned"] += 1
            sandbox_id = str((row or {}).get("sandbox_id") or "").strip()
            if sandbox_id:
                # renew sets an absolute now+lease, so renewing once per
                # (lease - threshold) keeps at least `threshold` in hand
                # between sweeps without a call every tick.
                last = self._prewarm_lease_renewed_at.get(sandbox_id)
                if last is None or now - last >= max(1, lease - threshold):
                    try:
                        await self.renew_sandbox_by_id(sandbox_id, lease)
                    except Exception as exc:
                        logger.warning(
                            "prewarm sweep could not renew the box lease: agent=%s sandbox=%s: %s",
                            agent_id,
                            sandbox_id,
                            exc,
                        )
                        summary["prewarm_sweep_failures"] += 1
                    else:
                        self._prewarm_lease_renewed_at[sandbox_id] = now
                        summary["agent_box_leases_renewed"] += 1
            stale = next(
                (
                    (manifest, reason)
                    for manifest in slot_manifests(row)
                    for reason in (prepared_seat_is_stale(manifest),)
                    if reason is not None
                ),
                None,
            )
            if stale is not None:
                manifest, reason = stale
                counter = "prepared_seats_reaped"
            else:
                # The reconciliation also starts this process's pool scheduler,
                # so a restarted replica rejoins replenishment without waiting
                # for a conversation; a pool that keeps failing is retried on
                # this cadence rather than on every tick.
                last_rebuild = self._prewarm_rebuild_scheduled_at.get(agent_id)
                if (
                    last_rebuild is not None
                    and now - last_rebuild < _PREPARED_CAPACITY_RECONCILE_SECONDS
                ):
                    continue
                manifest = None
                reason = "keep prepared capacity reconciled"
                counter = "prepared_capacity_reconciled"
            try:
                started = self.schedule_agent_runtime_reconciliation(agent_id)
            except Exception:
                logger.exception(
                    "prewarm sweep could not schedule agent=%s", agent_id
                )
                summary["prewarm_sweep_failures"] += 1
                continue
            if not started:
                # The build from an earlier tick is still running.
                continue
            if counter == "prepared_capacity_reconciled":
                self._prewarm_rebuild_scheduled_at[agent_id] = now
            summary[counter] += 1
            logger.info(
                "prewarm sweep scheduled a build: agent=%s slot=%s reason=%s",
                agent_id,
                (manifest or {}).get("slot_id"),
                reason,
            )
        return summary

    async def reap_abandoned_agent_boxes(
        self, *, limit: int = 100
    ) -> dict[str, int]:
        """Reclaim Agent-resident sandboxes with no confirmed occupants.

        Session cleanup may end without invoking termination. Check sessions,
        startup allocations, young admissions, and prepared slots before
        destroying a sandbox, using the same occupancy checks as termination.

        Each visit probes the control plane, so a tick visits at most
        ``limit`` Agents: the ones after where the previous tick stopped,
        wrapping at the end. An occupied box stays in the set, and restarting
        from the same first page would never reach the Agents behind it.
        """

        from astrabox.persistence.repository.agent_repository import (
            AgentRepository,
        )

        summary = {
            "agent_boxes_scanned": 0,
            "agent_boxes_reaped": 0,
            "agent_boxes_kept": 0,
            "agent_box_reap_failures": 0,
        }
        repo = AgentRepository()
        try:
            rows = await self._agent_box_reap_cursor.page(
                lambda after, page_limit: repo.list_agents_with_resident_boxes(
                    after_agent_id=after, limit=page_limit
                ),
                limit=limit,
            )
        except Exception:
            logger.exception("agent-box reap could not list resident boxes")
            summary["agent_box_reap_failures"] += 1
            return summary
        for row in rows:
            agent_id = str((row or {}).get("agent_id") or "").strip()
            sandbox_id = str((row or {}).get("sandbox_id") or "").strip()
            if not agent_id or not sandbox_id:
                continue
            summary["agent_boxes_scanned"] += 1
            try:
                row_backend = str(
                    (row or {}).get("sandbox_backend") or ""
                ).strip().lower()
                if row_backend:
                    # The row itself is the backend authority here: sixty-six
                    # dangling pointers made destroy_sandbox_by_id's owner
                    # lookup fail forever ("no session or agent row owns it")
                    # while the pointer sat on the very row being swept.
                    probe = None
                    with contextlib.suppress(Exception):
                        probe = await sandbox_for_name(row_backend).probe(
                            sandbox_id
                        )
                    if (
                        probe is not None
                        and probe.probe_status
                        == SANDBOX_LIFECYCLE_PROBE_NOT_FOUND
                    ):
                        cleared = await repo.clear_resident_sandbox_binding(
                            agent_id,
                            sandbox_id=sandbox_id,
                            sandbox_backend=row_backend,
                        )
                        if not cleared:
                            summary["agent_boxes_kept"] += 1
                            continue
                        summary["agent_boxes_reaped"] += 1
                        logger.info(
                            "agent-box reap: cleared dangling pointer "
                            "agent=%s box=%s (control plane no longer knows "
                            "it)",
                            agent_id,
                            sandbox_id,
                        )
                        continue
                if await self.agent_box_has_other_occupants(
                    sandbox_id, excluding=""
                ):
                    summary["agent_boxes_kept"] += 1
                    continue
                destruction = await self.destroy_sandbox_by_id(sandbox_id)
                if not destruction.confirmed:
                    logger.warning(
                        "agent-box reap could not confirm destruction "
                        "agent=%s box=%s: %s",
                        agent_id,
                        sandbox_id,
                        destruction.detail,
                    )
                    summary["agent_box_reap_failures"] += 1
                    continue
                cleared = await repo.clear_resident_sandbox_binding(
                    agent_id,
                    sandbox_id=sandbox_id,
                    sandbox_backend=row_backend or None,
                )
                if not cleared:
                    # A concurrent update points the row at another sandbox;
                    # preserve that binding while completing this destruction.
                    logger.info(
                        "agent-box reap: row moved during reap agent=%s "
                        "box=%s",
                        agent_id,
                        sandbox_id,
                    )
                summary["agent_boxes_reaped"] += 1
                logger.info(
                    "agent-box reap: gave back empty box agent=%s box=%s",
                    agent_id,
                    sandbox_id,
                )
            except Exception:
                logger.exception(
                    "agent-box reap failed agent=%s box=%s",
                    agent_id,
                    sandbox_id,
                )
                summary["agent_box_reap_failures"] += 1
        return summary

    async def reconcile_startup_allocations(
        self,
        *,
        stale_before: datetime,
        on_abandoned: Callable[[dict[str, Any], SandboxDestruction | None], Awaitable[None]],
        limit: int = 50,
    ) -> dict[str, int]:
        """Adopt READY allocations and release abandoned startup resources.

        Candidate rows are hints. Each row is re-read under its startup lock;
        a lock held by a startup or another replica defers this row immediately.
        Unowned CREATING rows past their grace period become TERMINATED, even
        if they never acquired an allocation. Recent starts stay candidates.
        A READY Session can also allocate a replacement while its reader
        reconnects it; the reader lease protects that allocation across backend
        processes.
        Other unadopted allocations use the ordinary scope-aware failure cleanup.

        A call reads at most ``limit`` candidates, the ones after where the
        previous call stopped, and wraps at the end. Deferred and retained rows
        stay candidates, so restarting from the same first page would never
        reach the rows behind them.
        """

        candidates = await self._startup_allocation_cursor.page(
            lambda after, page_limit: self._sessions_repo.list_startup_allocation_candidates(
                after_session_id=after, limit=page_limit
            ),
            limit=limit,
        )
        summary = {
            "startup_allocation_candidates": len(candidates),
            "startup_sessions_terminated": 0,
            "startup_allocations_adopted": 0,
            "startup_allocations_released": 0,
            "startup_allocations_deferred": 0,
            "startup_allocation_failures": 0,
        }
        for candidate in candidates:
            session_id = str((candidate or {}).get("session_id") or "").strip()
            if not session_id:
                summary["startup_allocation_failures"] += 1
                continue
            try:
                async with get_persistence().coordination.startup_lock(session_id, wait=False) as check_lock:
                    await check_lock()
                    await self._reconcile_startup_allocation(session_id, stale_before, summary, on_abandoned, check_lock)
            except RuntimeLockBusy:
                summary["startup_allocations_deferred"] += 1
            except Exception:
                summary["startup_allocation_failures"] += 1
                logger.exception("startup reconciliation failed session=%s", session_id)
        return summary

    async def _reconcile_startup_allocation(
        self, session_id: str, stale_before: datetime, summary: dict[str, int],
        on_abandoned: Callable[[dict[str, Any], SandboxDestruction | None], Awaitable[None]],
        check_lock: RuntimeLockCheck,
    ) -> None:
        """Converge an unowned startup and its resources while holding its startup lock."""
        current = await self._sessions_repo.get_session_including_deleted(session_id)
        if not current:
            return
        if not current.get("deleted") and current.get("state") == SessionState.CREATING.value:
            touches = [parse_iso(value) for key in ("updated_at", "created_at") if (value := current.get(key))]
            if touches and max(touches) > stale_before:
                summary["startup_allocations_deferred"] += 1
                return
            cleanup = None
            if isinstance(current.get("startup_allocation"), dict):
                cleanup = await self.cleanup_startup_allocation(session_id)
                if cleanup.released and cleanup.record_cleared:
                    summary["startup_allocations_released"] += 1
                else:
                    summary["startup_allocation_failures"] += 1
            await check_lock()
            await on_abandoned(current, cleanup.destruction if cleanup is not None else None)
            expected = {key: current.get(key) for key in (
                "state", "runtime_recovery_owner", "sandbox_generation", "updated_at",
            )}
            await check_lock()
            ended = await self._sessions_repo.compare_and_update_session(
                session_id,
                expected=expected,
                updates={
                    "state": SessionState.TERMINATED.value,
                    "runtime_unavailable": True,
                    "last_error": "startup abandoned after its runtime owner exited",
                    "startup_progress": None,
                },
                notify="session",
            )
            if not ended:
                summary["startup_allocations_deferred"] += 1
                return
            summary["startup_sessions_terminated"] += 1
            logger.info("startup sweep: session %s abandoned CREATING → TERMINATED", session_id)
            return
        for retained in (current or {}).get("retained_startup_allocations", ()):
            try:
                allocation = SandboxAllocation.from_record(retained["allocation"])
                # A rejected owner can have handed shared compute to a
                # successor. Do not infer destruction authority from its
                # Session label: only an absent supplier box can be forgotten.
                if await self._allocation_box_is_gone(allocation):
                    await self._sessions_repo.clear_retained_startup_allocation(
                        session_id, retained
                    )
                    self._forget_pending_allocation(session_id, allocation)
                    summary["startup_allocations_released"] += 1
                else:
                    summary["startup_allocations_deferred"] += 1
                    logger.warning(
                        "retained startup allocation requires scoped cleanup session=%s receipt=%s",
                        session_id,
                        retained,
                    )
            except Exception:
                summary["startup_allocation_failures"] += 1
                logger.exception(
                    "retained startup allocation reconciliation failed session=%s receipt=%s",
                    session_id,
                    retained,
                )
        raw = (current or {}).get("startup_allocation")
        if not isinstance(current, dict) or not isinstance(raw, dict):
            return
        try:
            allocation = SandboxAllocation.from_record(raw)
        except ValueError:
            summary["startup_allocation_failures"] += 1
            logger.exception(
                "startup allocation reconcile found invalid record session=%s",
                session_id,
            )
            return

        state = str(current.get("state") or "").strip()
        bound_sandbox_id = str(current.get("sandbox_id") or "").strip()
        if (
            not bool(current.get("deleted"))
            and state == SessionState.READY.value
            and bound_sandbox_id == allocation.sandbox_id
        ):
            try:
                await self._complete_startup_allocation(
                    session_id,
                    allocation,
                )
            except Exception:
                summary["startup_allocation_failures"] += 1
                logger.exception(
                    "startup allocation adoption failed session=%s sandbox=%s",
                    session_id,
                    allocation.sandbox_id,
                )
            else:
                summary["startup_allocations_adopted"] += 1
            return

        if not bool(current.get("deleted")) and state == SessionState.READY.value:
            # A READY session replaces its box in place only from the
            # process that holds its reader lease, which connects the
            # session to its runtime. While that lease lives, the
            # replacement is in flight, not abandoned.
            try:
                reader = await SessionRuntimeRepository().reader_owner(session_id)
            except Exception:
                summary["startup_allocation_failures"] += 1
                logger.exception(
                    "startup allocation reader lease read failed session=%s sandbox=%s",
                    session_id,
                    allocation.sandbox_id,
                )
                return
            if reader is not None:
                summary["startup_allocations_deferred"] += 1
                return

        # A terminal Session proves execution ended, not that cleanup
        # succeeded. Keep its exact scope until the same supplier release
        # path used during startup confirms it, including isolated ids in
        # a shared box that must remain alive for other conversations.
        try:
            cleanup = await self.cleanup_startup_allocation(session_id)
        except Exception:
            summary["startup_allocation_failures"] += 1
            logger.exception(
                "startup allocation reconcile raised session=%s sandbox=%s",
                session_id,
                allocation.sandbox_id,
            )
            return
        if cleanup.released and cleanup.record_cleared:
            summary["startup_allocations_released"] += 1
        else:
            summary["startup_allocation_failures"] += 1
            logger.error(
                "startup allocation reconcile retained session=%s sandbox=%s "
                "detail=%s",
                session_id,
                allocation.sandbox_id,
                cleanup.detail,
            )

    async def agent_box_has_other_recorded_occupants(
        self, sandbox_id: str, *, excluding: str,
    ) -> bool:
        """Check durable ownership before pausing or destroying a shared box.

        A pause keeps the current placement; destruction has already released
        it. Share the Session, startup, prepared-slot and admission checks while
        leaving the destroy-only live-process census to its caller.
        Lookup errors propagate so either caller retains the box on uncertainty.
        """
        target = str(sandbox_id or "").strip()
        if not target:
            return True
        bound = await self._sessions_repo.list_sessions_by_sandbox_id(target)
        for row in bound:
            if str((row or {}).get("session_id") or "").strip() != excluding:
                return True
        # Every startup allocated onto this box, not a bounded page of all
        # of them: a startup missed here is a conversation joining a box
        # that is then destroyed.
        starting = await self._sessions_repo.list_startup_allocations_on_sandbox(
            target
        )
        for row in starting:
            if str((row or {}).get("session_id") or "").strip() == excluding:
                continue
            allocation = (row or {}).get("startup_allocation")
            if not isinstance(allocation, dict):
                continue
            if str(allocation.get("sandbox_id") or "").strip() == target:
                return True
        # A prepared slot occupies the box without being a session at all: its
        # whole purpose is to exist BEFORE a conversation claims it, so it is
        # recorded in its Agent's ledger and no session query can see it.
        # Destroying the box under one throws away the prepared unit the next
        # conversation was going to claim, and the loss shows up as a claim
        # miss with nothing pointing back here. place_in_agent_box records an
        # admission before placement completes and startup_allocation is
        # written, so a joiner is still counted while it is absent from the
        # allocation records. Every live Agent's ledger is asked, so a box that
        # stopped being its Agent's preferred one is still found.
        from astrabox.core.service.orchestrator.runtime.shared_sandbox_lease import (
            admissions_young_since,
        )
        from astrabox.persistence.repository.agent_repository import (
            AgentRepository,
        )

        return await AgentRepository().box_has_recorded_occupants(
            target, excluding=excluding, young_since=admissions_young_since()
        )

    async def agent_box_has_other_occupants(
        self,
        sandbox_id: str,
        *,
        excluding: str,
        provider: SandboxProvider | None = None,
    ) -> bool:
        """Check for occupants other than ``excluding`` before destroying a box.

        Check bound Sessions, startup allocations, prepared slots and recent
        admissions because a joining conversation may not have a Session
        binding yet. The provider's live-session census also catches occupants
        not visible in those records.

        A missing sandbox id or a lookup exception retains the box. A census
        that raises contributes no occupancy evidence; the ownership records
        determine the result in that case.
        """

        target = str(sandbox_id or "").strip()
        if not target:
            return True
        try:
            if await self.agent_box_has_other_recorded_occupants(target, excluding=excluding):
                return True
            # The provider census checks live isolated sessions directly,
            # including a prepared-slot claimant whose ownership records have
            # not yet caught up with its placement.
            # Inventory-driven callers already have the provider. Requiring an
            # owner lookup here would prevent examining an ownerless resource.
            if provider is None:
                provider = await self.resolve_sandbox_provider(target)
            if provider.supports_isolated_sessions:
                try:
                    live = await provider.count_active_isolated_sessions(target)
                except Exception as exc:  # noqa: BLE001 - no answer is not an occupant
                    # An unavailable census does not add an occupant. The
                    # ownership checks above determine whether to retain the
                    # box; the caller must separately confirm its destruction.
                    logger.info(
                        "terminate: box=%s did not answer the session census (%s); "
                        "leaving the decision to its owner records",
                        target,
                        exc,
                    )
                    live = 0
                # Every caller reaches this question after the departing
                # placement has closed, or without a departing placement at
                # all. Any active isolated session therefore belongs to an
                # occupant that still needs the box.
                if live > 0:
                    logger.info(
                        "terminate: box=%s still holds %d isolated sessions; "
                        "keeping it",
                        target,
                        live,
                    )
                    return True
        except Exception:
            logger.warning(
                "terminate could not establish whether box=%s still has "
                "occupants; keeping it",
                target,
                exc_info=True,
            )
            return True
        logger.info(
            "terminate: box=%s has no conversation, no joiner and no prepared "
            "slot left in it; destroying rather than holding it for its lease",
            target,
        )
        return False

    async def _release_runtime_placement(self, runtime: Any, *, session_id: str) -> bool:
        """Close a finished conversation's isolated session inside a shared box.

        Failing to close it is not fatal to the caller — the conversation is over
        either way — but it is loud, because an unclosed session keeps a uid, a
        home and a listening runner alive in somebody else's box.
        """
        agent = getattr(runtime, "agent", None)
        inner = getattr(agent, "_inner", agent)
        release = getattr(inner, "release_placement", None)
        if not callable(release):
            # Engines whose SessionRuntime carries no executor handle (the
            # box-service engines publish agent=None) still ran in a real
            # isolated session; close it through the same row-driven path a
            # post-restart terminate uses, rather than declaring the session
            # unclosable and refusing the whole delete.
            try:
                released = await self._release_persisted_placement(
                    session_id=session_id,
                    sandbox_id=str(runtime.sandbox_id or ""),
                )
            except Exception as exc:
                logger.error(
                    "terminate session=%s could not close isolated session %s "
                    "in box=%s: %s",
                    session_id,
                    runtime.isolated_session_id,
                    runtime.sandbox_id,
                    exc,
                )
                return False
            if released is not None:
                return True
            logger.error(
                "terminate session=%s ran in isolated session %s but neither "
                "its runtime nor its row can close it; the session stays open "
                "in box=%s",
                session_id,
                runtime.isolated_session_id,
                runtime.sandbox_id,
            )
            return False
        try:
            await release()
        except Exception as exc:
            logger.error(
                "terminate session=%s could not close isolated session %s in box=%s: %s",
                session_id,
                runtime.isolated_session_id,
                runtime.sandbox_id,
                exc,
            )
            return False
        else:
            from astrabox.core.service.orchestrator.runtime.storage.mounts import (
                detach_shared_conversation_workspace,
            )

            sandbox_id = str(runtime.sandbox_id or "").strip()
            if sandbox_id:
                try:
                    session = await self._sessions_repo.get_session_including_deleted(session_id)
                    identity = (
                        session.get("runtime_identity")
                        if isinstance(session, dict) and isinstance(session.get("runtime_identity"), dict)
                        else None
                    )
                    backend = (
                        str(session.get("sandbox_backend") or "").strip().lower()
                        if isinstance(session, dict)
                        else ""
                    ) or await self._resolve_sandbox_backend(sandbox_id)
                    if backend and identity is not None:
                        await detach_shared_conversation_workspace(
                            backend=sandbox_for_name(backend),
                            sandbox_id=sandbox_id,
                            runtime_identity=identity,
                            workspace_id=(
                                str(session.get("workspace_id") or "").strip() or None
                                if isinstance(session, dict)
                                else None
                            ),
                        )
                except Exception as exc:
                    logger.error(
                        "terminate session=%s could not detach dynamic submount in box=%s: %s",
                        session_id,
                        sandbox_id,
                        exc,
                    )
            logger.info(
                "terminate closed the conversation's session session=%s iso=%s "
                "box=%s (the box stays for the other conversations)",
                session_id,
                runtime.isolated_session_id,
                runtime.sandbox_id,
            )
            return True

    async def _rollback_runtime_start(
        self,
        session_id: str,
    ) -> tuple[str | None, str | None]:
        """Release the resource an adapter allocated before publishing a runtime.

        The adapter may close its own half-built transport, but it never decides
        what sandbox resource it owns or how to release it.  A failed cleanup
        remains durably named and is returned as structured error evidence.
        """

        ownership = current_recovery(session_id)
        if ownership is not None:
            await ownership.require_current()
        try:
            cleanup = await self._cleanup_pending_startup_allocations(session_id)
        except BaseException as exc:
            pending_ids = self._pending_startup_sandbox_ids(session_id)
            leaked = pending_ids[0] if len(pending_ids) == 1 else None
            detail = (
                "platform startup rollback raised "
                f"{type(exc).__name__}: {exc}"
            )
            logger.error(
                "%s session=%s pending=%s",
                detail,
                session_id,
                pending_ids,
            )
            return leaked, detail

        destruction = cleanup.destruction
        if cleanup.released and cleanup.record_cleared:
            return None, None
        if cleanup.released:
            return None, cleanup.detail or "startup allocation record was not cleared"
        if (
            destruction is not None
            and destruction.outcome == SANDBOX_DESTRUCTION_NOTHING_NAMED
        ):
            return None, None
        detail = cleanup.detail or (
            destruction.detail if destruction is not None else "cleanup made no decision"
        )
        logger.error(
            "platform startup rollback incomplete session=%s sandbox=%s detail=%s",
            session_id,
            cleanup.leaked_sandbox_id or "<shared-allocation>",
            detail,
        )
        return cleanup.leaked_sandbox_id, detail

    @staticmethod
    def _runtime_start_error(
        *,
        engine_kind: str,
        original: BaseException,
        leaked_sandbox_id: str | None,
        cleanup_error: str | None,
    ) -> APIError:
        suffixes: list[str] = []
        data: dict[str, Any] = {}
        if isinstance(original, APIError) and isinstance(original.data, dict):
            data.update(original.data)
        if leaked_sandbox_id:
            data["sandbox_id"] = leaked_sandbox_id
            data["leaked_sandbox_id"] = leaked_sandbox_id
            suffixes.append(f"leaked_sandbox_id={leaked_sandbox_id}")
        if cleanup_error:
            data["cleanup_error"] = cleanup_error
            suffixes.append(cleanup_error)
        suffix = f"; {'; '.join(suffixes)}" if suffixes else ""

        if isinstance(original, APIError):
            return APIError(
                code=original.code,
                message=f"{original.message}{suffix}",
                status_code=original.status_code,
                data=data or None,
                category=original.category,
                retryable=original.retryable,
                user_message=original.user_message,
                debug_message=original.debug_message,
                evidence=original.evidence,
                cause_code=original.cause_code,
            )
        return APIError(
            code="AGENT_RUNTIME_ERROR",
            message=f"engine={engine_kind} runtime failed: {original}{suffix}",
            status_code=502,
            data=data or None,
        )

    async def _start_runtime(
        self,
        session_id: str,
        template: AgentView,
        *,
        assignment_id: str,
        user_id: str | None = None,
        permission_mode: str | None = None,
        progress_callback: ProgressCallback = None,
        callback_url: str | None = None,
        workspace_plan: RuntimeWorkspacePlan,
        session: Mapping[str, Any] | None = None,
        model_access: Any | None = None,
        runtime_generation_checked: bool = False,
    ) -> SessionRuntime:
        adapter = get_engine_adapter(workspace_plan.engine_kind)
        from astrabox.core.service.orchestrator.engine.startup import (
            start_platform_runtime,
        )

        try:
            return await start_platform_runtime(
                self,
                adapter,
                session_id=session_id,
                assignment_id=assignment_id,
                template=template,
                workspace_plan=workspace_plan,
                user_id=user_id,
                permission_mode=permission_mode,
                progress_callback=progress_callback,
                callback_url=callback_url,
                session=session,
                model_access=model_access,
                runtime_generation_checked=runtime_generation_checked,
            )
        except asyncio.CancelledError:
            if not self._quiesced_reason:
                await self._rollback_runtime_start(session_id)
            else:
                logger.warning(
                    "runtime start cancelled during shutdown; durable allocation "
                    "left for bootstrap recovery session=%s reason=%s",
                    session_id,
                    self._quiesced_reason,
                )
            raise
        except BaseException as exc:
            leaked_sandbox_id, cleanup_error = await self._rollback_runtime_start(
                session_id
            )
            wrapped = self._runtime_start_error(
                engine_kind=workspace_plan.engine_kind,
                original=exc,
                leaked_sandbox_id=leaked_sandbox_id,
                cleanup_error=cleanup_error,
            )
            raise wrapped from exc

    # ═════════════════════════════════════════════════════════════════════════
    # EnginePlatform — the public engine-facing surface.
    #
    # Contract: astrabox/core/service/orchestrator/engine/platform.py.
    # Engine adapters and turn transports call only the methods below; the
    # underscore implementations above stay internal to this class and may be
    # reorganized freely. Conformance is pinned by
    # tests/engine_platform_conformance_test.py.
    # ═════════════════════════════════════════════════════════════════════════

    @property
    def deployment_settings(self) -> Any:
        """Read-only deployment settings (EnginePlatform tier 1)."""
        return self._settings

    def resolve_model_access(self, mc: dict[str, Any]) -> ResolvedModelAccess:
        """Resolve one engine-neutral model access value (EnginePlatform tier 1)."""
        return self._resolve_model_access(mc)

    def resolve_sandbox_backend_secret(
        self,
        template: Any,
        *,
        backend: str | None = None,
    ) -> str:
        """Sandbox backend secret material for *template* (EnginePlatform tier 1)."""
        return self._resolve_sandbox_backend_secret(template, backend=backend)

    async def resolve_session_egress_credentials(
        self,
        session_id: str,
        *,
        placeholder_context: str | None = None,
        session: Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """The session's outbound vault credentials (EnginePlatform tier 1).

        Resolved on every call rather than cached with the session: the
        secret may rotate between calls, while the placeholder remains stable
        for one private sandbox generation. That lets the runner and later
        isolated terminal address the same proxy-side Vault entry without
        putting the real value in either process environment. Recovery mints a
        new generation and therefore a new placeholder.
        """
        # Imported here, like the seam lookups elsewhere in this module: the
        # vault service pulls in the secret store, and the manager must stay
        # importable by anything that only needs its types.
        from astrabox.core.service.orchestrator.vault_service import VaultService

        target = str(session_id or "").strip()
        if not target:
            return []
        resolved_session: Mapping[str, Any] | None = (
            session if isinstance(session, Mapping) else await SessionRepository().get_session(target)
        )
        vault_ids = (resolved_session or {}).get("vault_ids")
        if str((resolved_session or {}).get("assistant_id") or "").strip():
            # An Assistant's credentials belong to its one box, which all its
            # Sessions share: each composes the Assistant's current binding, so
            # a Session created before the binding changed neither keeps
            # delivering a Vault since unassigned nor misses one assigned since.
            vault_ids = await _assistant_vault_ids(dict(resolved_session or {}))
        if not isinstance(vault_ids, list) or not vault_ids:
            return []
        session_context = _session_placeholder_context(target, dict(resolved_session or {}))
        context = str(placeholder_context or "").strip()
        return await VaultService().resolve_egress_credentials(
            [str(v) for v in vault_ids if str(v or "").strip()],
            placeholder_context=context or session_context,
        )

    async def session_placeholder_context(
        self,
        session_id: str,
        *,
        session: Mapping[str, Any] | None = None,
    ) -> str:
        """The placeholder context of a box the Session's own startup creates (EnginePlatform tier 1).

        It is derived from the Session's private sandbox generation: every
        composition for that live box reproduces the placeholders its process
        holds, and recovery that creates the next box mints a new generation
        and with it new placeholders.
        """
        target = str(session_id or "").strip()
        resolved_session = (
            dict(session)
            if isinstance(session, Mapping)
            else await SessionRepository().get_session(target)
        )
        return _session_placeholder_context(target, resolved_session)

    async def resolve_session_mcp_credentials(
        self,
        session_id: str,
        server_urls: list[str],
        *,
        session: Mapping[str, Any] | None = None,
    ) -> MCPOutboundCredentialResolution:
        """The Session's MCP scope and current egress-side credentials."""

        from astrabox.core.service.orchestrator.vault_service import VaultService

        target = str(session_id or "").strip()
        resolved_session: Mapping[str, Any] | None = (
            session
            if isinstance(session, Mapping)
            else (await SessionRepository().get_session(target) if target else None)
        )
        if not isinstance(resolved_session, Mapping):
            raise APIError(
                code="SANDBOX_CREDENTIAL_CONTEXT_UNAVAILABLE",
                message="the session credential context is unavailable",
                status_code=409,
            )
        vault_ids = resolved_session.get("vault_ids")
        if not isinstance(vault_ids, list):
            raise APIError(
                code="SANDBOX_CREDENTIAL_CONTEXT_UNAVAILABLE",
                message="the session credential context is malformed",
                status_code=409,
            )
        normalized_vault_ids = [
            str(v).strip() for v in vault_ids if str(v or "").strip()
        ]
        from astrabox.core.service.orchestrator.runtime.mcp_credentials import (
            mcp_vault_scope_id,
        )
        from astrabox.core.service.orchestrator.session_mcp_credential_service import (
            SessionMCPCredentialService,
        )
        from astrabox.core.service.orchestrator.user_mcp_server_service import (
            UserMCPServerService,
        )
        from astrabox.core.service.orchestrator.vault_service import (
            normalize_mcp_server_url,
        )

        owner_user_id = str(resolved_session.get("user_id") or "").strip()
        vault_credentials = (
            await VaultService().resolve_mcp_credentials(
                normalized_vault_ids,
                list(server_urls),
            )
            if server_urls and normalized_vault_ids
            else []
        )
        user_mcp_credentials = (
            await UserMCPServerService().resolve_credentials_for_user(
                owner_user_id,
                list(server_urls),
            )
            if owner_user_id and server_urls
            else []
        )
        session_credentials, _session_fingerprint = (
            await SessionMCPCredentialService().resolve_for_session(
                target,
                list(server_urls),
            )
            if target and server_urls
            else ([], "")
        )
        merged_by_target: dict[str, Any] = {
            normalize_mcp_server_url(str(item.target_url)): item
            for item in vault_credentials
        }
        # Personal MCP server credentials override Admin Vault entries for the
        # session owner's URL; explicit session-scoped bindings win over both.
        for item in user_mcp_credentials:
            merged_by_target[normalize_mcp_server_url(str(item.target_url))] = item
        for item in session_credentials:
            merged_by_target[normalize_mcp_server_url(str(item.target_url))] = item
        # Scope ownership stays stable per Session/user so live rotations replace
        # credentials in place via source_hash without triggering a foreign-scope
        # conflict, while still isolating from shared Agent Vault sandboxes.
        scope_parts = list(normalized_vault_ids)
        if user_mcp_credentials:
            scope_parts.append(f"user-mcp:{owner_user_id}")
        if session_credentials:
            scope_parts.append(f"session-mcp:{target}")
        return MCPOutboundCredentialResolution(
            scope_id=mcp_vault_scope_id(scope_parts),
            credentials=tuple(merged_by_target.values()),
        )

    async def record_startup_allocation(
        self,
        session_id: str,
        allocation: SandboxAllocation,
        *,
        replaces: SandboxAllocation | None = None,
    ) -> None:
        """Persist a startup-owned resource (EnginePlatform tier 1)."""

        await self._record_startup_allocation(session_id, allocation, replaces=replaces)

    async def record_attached_runtime_identity(
        self,
        session_id: str,
        *,
        sandbox_id: str,
        runtime_identity: dict[str, Any],
        session: Mapping[str, Any] | None = None,
    ) -> None:
        """Persist a reattached placement without crossing a newer box binding."""

        target_session = str(session_id or "").strip()
        target_sandbox = str(sandbox_id or "").strip()
        identity = dict(runtime_identity)
        if (
            isinstance(session, Mapping)
            and str(session.get("sandbox_id") or "").strip() == target_sandbox
            and session.get("runtime_identity") == identity
        ):
            return
        ownership = current_recovery(target_session)
        expected = {"sandbox_id": target_sandbox}
        if ownership is not None:
            expected.update(ownership.expected)
        recorded = await SessionRepository().compare_and_update_session(
            target_session,
            expected=expected,
            updates={"runtime_identity": identity},
        )
        if recorded:
            return
        latest = await SessionRepository().get_session(target_session)
        if (
            isinstance(latest, dict)
            and str(latest.get("sandbox_id") or "").strip() == target_sandbox
            and latest.get("runtime_identity") == identity
            and all(latest.get(key) == value for key, value in expected.items())
        ):
            return
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message=(
                f"runtime identity for Session {target_session!r} could not be "
                "recorded without crossing a newer sandbox binding"
            ),
            status_code=409,
        )

    def forget_published_startup_allocation(
        self,
        session_id: str,
        *,
        sandbox_id: str,
    ) -> None:
        """Drop the process-local name after the READY write adopted it."""

        self._forget_pending_sandbox(session_id, sandbox_id)


    async def clone_default_repo(
        self,
        sandbox: Any,
        template: "AgentView",
        target_cwd: str,
        session_id: str,
        *,
        runtime_identity: dict[str, Any] | None = None,
    ) -> None:
        """Clone the template's default repo into the workspace (EnginePlatform tier 1)."""
        await self._clone_default_repo(
            sandbox,
            template,
            target_cwd,
            session_id,
            runtime_identity=runtime_identity,
        )

    async def prepare_workspace_storage(
        self,
        sandbox: Any,
        *,
        workspace_ref: WorkspaceRef,
        box_path: str,
        owner: str | None = None,
        group: str | None = None,
    ) -> None:
        """Materialize workspace files without exposing the medium to engines."""

        await storage_provider().prepare(
            workspace_ref,
            box=sandbox,
            box_path=box_path,
            owner=owner,
            group=group,
        )

    async def resolve_runtime_sandbox_backend(
        self,
        session_id: str,
        *,
        workspace_plan: Any,
        session: Mapping[str, Any] | None = None,
    ) -> str:
        """EnginePlatform tier 1: the backend name comes only from the persisted row.

        The template's ``sandbox_backend`` is a mutable authoring-time default;
        a live runtime must reconnect to whatever backend actually holds its
        sandbox.  The persisted row is that record, so it is the only source
        read here.
        """
        subject_kind = str(getattr(workspace_plan, "subject_kind", "") or "").strip()
        if subject_kind == "assistant_runtime":
            assistant_id = str(getattr(workspace_plan, "assistant_id", "") or "").strip()
            if not assistant_id:
                raise APIError(
                    code="AGENT_RUNTIME_ERROR",
                    message="sandbox backend resolution failed",
                    status_code=502,
                    debug_message="assistant runtime authority is incomplete",
                )
            row = await AssistantWorkspaceRepository().get_workspace(assistant_id)
            if not isinstance(row, dict):
                raise APIError(
                    code="AGENT_RUNTIME_ERROR",
                    message="sandbox backend resolution failed",
                    status_code=502,
                    debug_message="assistant runtime authority is unavailable",
                )
            require_environment_ownership(row)
            # The workspace records which box it runs in, not the backend that
            # holds it: the Session that builds or attaches the box carries the
            # persisted backend selected at its admission. No template or
            # request value participates.
            resolved_session = (
                dict(session)
                if isinstance(session, Mapping)
                else await SessionRepository().get_session(session_id)
            )
            if isinstance(resolved_session, dict):
                require_environment_ownership(resolved_session)
            backend = str((resolved_session or {}).get("sandbox_backend") or "").strip().lower()
            if not backend:
                raise APIError(
                    code="AGENT_RUNTIME_ERROR",
                    message="sandbox backend resolution failed",
                    status_code=502,
                    debug_message="assistant runtime has no persisted backend",
                )
            return backend

        row = (
            dict(session)
            if isinstance(session, Mapping)
            else await SessionRepository().get_session(session_id)
        )
        if not isinstance(row, dict):
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message="sandbox backend resolution failed",
                status_code=502,
                debug_message="session runtime authority is unavailable",
            )
        require_environment_ownership(row)
        backend = str(row.get("sandbox_backend") or "").strip().lower()
        if not backend:
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message="sandbox backend resolution failed",
                status_code=502,
                debug_message="session has no persisted backend",
            )
        return backend


    @staticmethod
    def _require_runtime_engine_manifest(
        runtime: SessionRuntime,
    ) -> EngineCapabilityManifest:
        try:
            return bound_engine_client_manifest(runtime)
        except TypeError as exc:
            raise APIError(
                code="ENGINE_CAPABILITY_CONTRACT_VIOLATION",
                message=str(exc),
                status_code=502,
            ) from exc
