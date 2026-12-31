"""Starting a session's runtime: from ``CREATING`` to ``READY``.

One startup drives one session under a :class:`~.ownership.RecoveryOwnership`
claim. The session's runtime subject (``runtime_subject.py``) decides whether
it creates a runtime, attaches to one, or reuses a binding its owner already
prepared; the runtime manager does the sandbox work, a prepared-slot claim
included. The ``READY`` write publishes the box and sends the session's
``reader`` notice from the same statement, so a reader in any process starts
on the runtime as soon as it can be used. ``READY`` carries the verified
engine manifest; the engine's optional init snapshot (slash commands, Skills,
versions) is recorded afterwards by the connection that serves the session
(:func:`record_runtime_observation`), so a slow read never holds input back.

A startup that fails leaves the session marked: ``TERMINATED`` with its
error, or ``READY`` carrying the action only the user can take
(``startup_user_action``). The error is the failure's message
(``last_error``) and its registered code (``last_error_code``), which the
messages waiting for that start are failed with too. A box it created is released, or recorded on the
row's undestroyed ledger when its destruction is not confirmed.
"""

from __future__ import annotations

from astrabox.observability.startup import startup_stage

import asyncio
import contextlib
import inspect
import uuid
from collections.abc import Callable
from dataclasses import asdict, is_dataclass, replace
from datetime import datetime
from typing import Any

from astrabox.common.fault_injection import consume_fault
from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.time_utils import utcnow_iso
from astrabox.core.model import SessionState
from astrabox.core.service.orchestrator.chunk_processing import extract_agent_session_metadata
from astrabox.core.service.orchestrator.engine.base import (
    EngineCapabilityManifest,
    bound_engine_client_manifest,
)
from astrabox.core.service.orchestrator.runtime.preparation import require_session_user_prerequisites
from astrabox.core.service.orchestrator.runtime_binding import is_assistant_workspace_bootstrap
from astrabox.core.service.orchestrator.runtime_subject import (
    RuntimeStartupCleanup,
    RuntimeStartupTarget,
)
from astrabox.core.service.orchestrator.sandbox_lifecycle import (
    CALLBACK_SUBJECT_SESSION,
    build_sandbox_callback_url_from_record,
)
from astrabox.core.service.orchestrator.sandbox_names import (
    UNDESTROYED_SANDBOX_IDS,
    keep_name_updates,
    read_undestroyed,
)
from astrabox.core.service.orchestrator.session_lifecycle.ownership import RecoveryOwnership
from astrabox.seams.persistence_coordination import RuntimeLockCheck
from astrabox.seams.runtime_preparation import (
    TURN_PREPARATION_USER_ACTION_REQUIRED,
    validated_user_action,
)

logger = get_logger(__name__)

#: The code a failed start records when the failure has no registered code of its own.
RUNTIME_START_FAILED = "RUNTIME_START_FAILED"


def _supports_kwarg(fn: Any, name: str) -> bool:
    """Return True when ``fn`` accepts keyword argument ``name`` directly or via ``**kwargs``."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.kind is inspect.Parameter.VAR_KEYWORD or p.name == name
        for p in params
    )


class SessionStartup:
    """Runs one session startup to ``READY`` or to a recorded failure."""

    def __init__(
        self,
        *,
        sessions_repo: Any,
        agent_config: Any,
        runtime_manager: Any,
        runtime_subjects: Any,
        on_ready_published: Callable[[str], None] | None = None,
    ) -> None:
        self._sessions = sessions_repo
        self._agent_config = agent_config
        self._runtime_manager = runtime_manager
        self._runtime_subjects = runtime_subjects
        self._on_ready_published = on_ready_published

    async def run(
        self,
        *,
        session_id: str,
        owner: str | None,
        check_lock: RuntimeLockCheck,
        sandbox_generation: str,
        resume_engine_session_key: str | None,
        replacing: bool = False,
        prefetched_session: dict[str, Any] | None = None,
        prefetched_template: Any = None,
    ) -> dict[str, Any]:
        """Start the session's runtime; the row as the startup left it.

        ``replacing`` marks a start that replaces a runtime the conversation
        lost: its failure leaves the conversation open for a later message.
        A first start that fails with a retryable error leaves it open too,
        as a lost box: its waiting messages go to one replacement start.

        ``owner`` and ``sandbox_generation`` are the claim the caller made on
        the ``CREATING`` row. Each startup gets its own sandbox assignment, the
        identity the provider records on the box it creates or claims.
        """
        ownership = RecoveryOwnership(
            self._sessions,
            session_id,
            owner,
            check_lock,
            sandbox_generation=sandbox_generation,
            assignment_id=str(uuid.uuid4()),
        )
        if (
            isinstance(prefetched_session, dict)
            and not any(
                prefetched_session.get(key) != value
                for key, value in ownership.expected.items()
            )
        ):
            session = prefetched_session
        else:
            session = await ownership.require_current()
        with ownership.bind():
            return await self._start(
                session=session,
                ownership=ownership,
                resume_engine_session_key=resume_engine_session_key,
                replacing=replacing,
                prefetched_template=prefetched_template,
            )

    async def _start(
        self,
        *,
        session: dict[str, Any],
        ownership: RecoveryOwnership,
        resume_engine_session_key: str | None,
        replacing: bool,
        prefetched_template: Any = None,
    ) -> dict[str, Any]:
        session_id = ownership.session_id
        user_id = str(session.get("user_id") or "").strip()
        permission_mode = str(session.get("permission_mode") or "").strip() or None
        progress = _StartupProgress(
            ownership,
            initial=str(session.get("startup_progress") or "").strip(),
        )
        target: RuntimeStartupTarget | None = None

        async def release(
            failure_phase: str, created_sandbox_id: str | None = None
        ) -> RuntimeStartupCleanup:
            await ownership.require_current()
            cleanup = await self._runtime_subjects.cleanup_failed_startup_runtime(
                session_id=session_id,
                target=target,
                sandbox_id=created_sandbox_id,
            )
            created = (
                str(created_sandbox_id or "").strip()
                if target is not None and target.action == "create_runtime"
                else ""
            )
            current = await self._sessions.get_session(session_id)
            if not isinstance(current, dict):
                return cleanup
            with contextlib.suppress(BaseException):
                await self._runtime_subjects.converge_startup_failure(
                    session=target.session if target is not None else current,
                    failure_phase=failure_phase,
                    created_sandbox_id=created or None,
                    cleanup=cleanup.destruction,
                )
            return cleanup

        async def fail(
            error_text: str,
            failure_phase: str,
            created_sandbox_id: str | None = None,
            user_action: dict[str, Any] | None = None,
            *,
            error_code: str = RUNTIME_START_FAILED,
            retryable: bool = False,
        ) -> dict[str, Any]:
            cleanup = await release(failure_phase, created_sandbox_id)
            latest = await self._mark_failed(
                ownership,
                replacing=replacing,
                error_code=error_code,
                error_text=error_text,
                leaked_sandbox_id=cleanup.leaked_sandbox_id,
                user_action=user_action,
                retryable=retryable,
            )
            return latest or {"session_id": session_id}

        template: Any = None
        harness_resolved = False

        async def _check_prerequisites() -> Any:
            with startup_stage(session_id, "user_prerequisites"):
                return await require_session_user_prerequisites(session)

        async def _prepare_harness_and_subject() -> (
            tuple[Any, RuntimeStartupTarget | None, Any | None, bool]
        ):
            nonlocal harness_resolved
            if prefetched_template is not None:
                resolved_template = prefetched_template
                session_source_type = session.get("source_type")
                if (
                    session_source_type is not None
                    and is_dataclass(resolved_template)
                    and hasattr(resolved_template, "session_source_type")
                    and getattr(resolved_template, "session_source_type", None) != session_source_type
                ):
                    resolved_template = replace(
                        resolved_template, session_source_type=session_source_type
                    )
            else:
                with startup_stage(session_id, "resolve_session_harness"):
                    resolved_template = await self._agent_config.resolve_session_harness(
                        session
                    )
            harness_resolved = True
            if resolved_template is None:
                return None, None, None, False
            branch_target: RuntimeStartupTarget | None = None
            branch_model_access: Any | None = None
            branch_gen_checked = False
            if str(session.get("session_kind") or "") == "agent_chat":
                async def _acquire() -> RuntimeStartupTarget:
                    with startup_stage(session_id, "runtime_subject_acquire"):
                        return await self._runtime_subjects.acquire_startup(
                            session_id=session_id,
                            template=resolved_template,
                            sandbox_generation=ownership.sandbox_generation,
                            resume_engine_session_key=resume_engine_session_key,
                            on_progress=progress.emit,
                            session=session,
                        )

                async def _prepare_ro() -> tuple[Any | None, bool]:
                    if hasattr(self._runtime_manager, "prepare_readonly_startup"):
                        return await self._runtime_manager.prepare_readonly_startup(
                            resolved_template,
                            session_id=session_id,
                            user_id=user_id or None,
                        )
                    return None, False

                branch_target, (branch_model_access, branch_gen_checked) = (
                    await asyncio.gather(_acquire(), _prepare_ro())
                )
            return (
                resolved_template,
                branch_target,
                branch_model_access,
                branch_gen_checked,
            )

        try:
            prereq_result, prep_result = await asyncio.gather(
                _check_prerequisites(),
                _prepare_harness_and_subject(),
                return_exceptions=True,
            )
            if isinstance(prereq_result, asyncio.CancelledError):
                raise prereq_result
            if isinstance(prep_result, asyncio.CancelledError):
                raise prep_result
            if isinstance(prereq_result, BaseException):
                raise prereq_result
            if isinstance(prep_result, BaseException):
                if not harness_resolved:
                    if isinstance(prep_result, Exception):
                        return await self._fail_before_runtime(
                            ownership,
                            _failure_code(prep_result),
                            _failure_text(
                                prep_result, "failed to load the session's configuration"
                            ),
                            replacing=replacing,
                        )
                    raise prep_result
                raise prep_result
            template, target, model_access, runtime_generation_checked = prep_result
            if template is None:
                return await self._fail_before_runtime(
                    ownership,
                    RUNTIME_START_FAILED,
                    "the session's Agent or Assistant configuration was not found",
                    replacing=replacing,
                )
            if consume_fault(
                "runtime_start_unreachable",
                session_id=session_id,
                agent_id=str(session.get("agent_id") or ""),
            ):
                raise APIError(
                    code="SANDBOX_UNREACHABLE",
                    message="E2E fault: the sandbox could not be reached during startup",
                    status_code=503,
                )
            if target is None:
                with startup_stage(session_id, "runtime_subject_acquire"):
                    target = await self._runtime_subjects.acquire_startup(
                        session_id=session_id,
                        template=template,
                        sandbox_generation=ownership.sandbox_generation,
                        resume_engine_session_key=resume_engine_session_key,
                        on_progress=progress.emit,
                        session=session,
                    )
            plan = target.workspace_plan
            if target.action == "use_ready_binding":
                sandbox_id = str(plan.sandbox_id or "").strip()
                if not sandbox_id:
                    raise APIError(
                        code="RUNTIME_SUBJECT_INVALID",
                        message="A ready runtime binding has no sandbox_id",
                        status_code=500,
                    )
                with startup_stage(session_id, "startup_progress_drain"):
                    await progress.drain()
                ready = await self._publish_ready(
                    ownership,
                    {
                        "state": SessionState.READY.value,
                        "sandbox_id": sandbox_id,
                        "expires_at": target.binding_expires_at,
                        "runtime_unavailable": False,
                        "last_error": None,
                        "startup_progress": None,
                        "model_name": (
                            str(session.get("model_name") or "").strip()
                            or self._runtime_manager.resolve_template_model_name(template)
                        ),
                        "terminal_cwd": plan.cwd,
                    },
                    base_session=session,
                )
                logger.info(
                    "session startup reused a prepared runtime binding: "
                    "session=%s subject=%s sandbox=%s",
                    session_id,
                    plan.subject_kind,
                    sandbox_id,
                )
                return ready

            if target.action == "create_runtime":
                await progress.emit("creating_sandbox")
                create_kwargs: dict[str, Any] = {
                    "assignment_id": str(ownership.assignment_id),
                    "startup_guard": ownership.require_current,
                    "user_id": user_id,
                    "permission_mode": permission_mode,
                    "progress_callback": progress.emit,
                    "callback_url": build_sandbox_callback_url_from_record(
                        subject_type=CALLBACK_SUBJECT_SESSION,
                        subject_id=session_id,
                        record=target.session,
                    ),
                    "workspace_plan": plan,
                }
                if _supports_kwarg(self._runtime_manager.create_runtime, "session"):
                    create_kwargs["session"] = session
                if _supports_kwarg(self._runtime_manager.create_runtime, "model_access"):
                    create_kwargs["model_access"] = model_access
                if _supports_kwarg(
                    self._runtime_manager.create_runtime,
                    "runtime_generation_checked",
                ):
                    create_kwargs["runtime_generation_checked"] = (
                        runtime_generation_checked
                    )
                inner = asyncio.ensure_future(
                    self._runtime_manager.create_runtime(
                        session_id,
                        template,
                        **create_kwargs,
                    )
                )
            elif target.action == "attach_runtime":
                inner = asyncio.ensure_future(
                    self._runtime_manager.ensure_runtime(
                        session_id,
                        template,
                        sandbox_id=str(plan.sandbox_id or "").strip(),
                        startup_guard=ownership.require_current,
                        user_id=user_id,
                        permission_mode=permission_mode,
                        session_kind=plan.session_kind,
                        engine_session_key=plan.resume_engine_session_key,
                        workspace_plan=plan,
                    )
                )
            else:
                raise APIError(
                    code="RUNTIME_SUBJECT_INVALID",
                    message=f"Unknown runtime startup action: {target.action!r}",
                    status_code=500,
                )
            runtime = await _settled(inner, session_id)
        except APIError as exc:
            created_sandbox_id = ""
            if isinstance(exc.data, dict):
                created_sandbox_id = str(
                    exc.data.get("sandbox_id") or exc.data.get("leaked_sandbox_id") or ""
                ).strip()
            # A prerequisite only the user can complete is not a runtime fault:
            # the conversation stays open and shows the action, and a later
            # recovery starts the runtime once the provider reports it met.
            user_action = (
                validated_user_action((exc.evidence or {}).get("user_action"))
                if exc.code == TURN_PREPARATION_USER_ACTION_REQUIRED
                else None
            )
            return await fail(
                exc.message, "runtime_start_failed", created_sandbox_id or None, user_action,
                error_code=exc.code, retryable=exc.retryable,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error_text = f"failed to start remote-agent runtime: {exc}"
            cleanup = await release("runtime_start_failed")
            try:
                latest = await self._mark_failed(
                    ownership,
                    replacing=replacing,
                    error_code=RUNTIME_START_FAILED,
                    error_text=error_text,
                    leaked_sandbox_id=cleanup.leaked_sandbox_id,
                    user_action=None,
                    retryable=False,
                )
            except Exception:
                # Marking the failure is the last line between a failed startup
                # and a session left in CREATING with no error.
                logger.critical(
                    "session start-failed marking itself failed; the session may be "
                    "stuck CREATING: session=%s original_error=%s",
                    session_id,
                    error_text,
                    exc_info=True,
                )
                latest = None
            return latest or {"session_id": session_id}

        if str(session.get("session_kind") or "") != "agent_chat":
            current: dict[str, Any] = await ownership.require_current()
            if str((current or {}).get("state") or "") not in {
                SessionState.CREATING.value,
                SessionState.READY.value,
            }:
                aborted_sandbox_id = str(getattr(runtime, "sandbox_id", "") or "").strip() or None
                cleanup = await release("startup_aborted", aborted_sandbox_id)
                # Only a create action owns an allocation to release. An attach
                # points at a longer-lived subject runtime and cleanup returns no
                # destruction verdict for this session.
                keep = keep_name_updates(cleanup.destruction, row=current)
                if keep:
                    logger.error(
                        "aborted startup could not confirm the destruction of session=%s sandbox=%s: %s",
                        session_id,
                        aborted_sandbox_id,
                        cleanup.destruction.detail
                        if cleanup.destruction is not None
                        else "cleanup produced no verdict",
                    )
                    with contextlib.suppress(Exception):
                        await ownership.update(keep)
                return await self._sessions.get_session(session_id) or current or {"session_id": session_id}
        else:
            current = target.session

        sandbox_id = str(getattr(runtime, "sandbox_id", "") or "").strip()
        if not sandbox_id:
            return await fail("runtime startup returned no sandbox_id", "ready_precondition_failed")
        if target.renewal_ttl_seconds is not None:
            try:
                await self._runtime_manager.renew_sandbox_by_id(
                    sandbox_id, ttl_seconds=target.renewal_ttl_seconds
                )
            except Exception as exc:
                return await fail(
                    f"failed to renew runtime-subject sandbox session={session_id} "
                    f"sandbox={sandbox_id}: {exc}",
                    "renew_failed",
                    sandbox_id,
                )
        try:
            cached_expires_at = getattr(runtime, "expires_at", None)
            if target.renewal_ttl_seconds is None and isinstance(cached_expires_at, datetime):
                real_expires_at: datetime | None = cached_expires_at
            else:
                with startup_stage(session_id, "sandbox_expiry_read"):
                    real_expires_at = await self._runtime_manager.get_sandbox_expires_at(sandbox_id)
            expires_at = real_expires_at.isoformat() if real_expires_at is not None else None
            with startup_stage(session_id, "runtime_subject_ready"):
                await self._runtime_subjects.publish_runtime_ready(
                    session=target.session,
                    template=template,
                    sandbox_id=sandbox_id,
                    expires_at=expires_at,
                    runtime_identity=getattr(runtime, "runtime_identity", None),
                )
        except Exception as exc:
            return await fail(
                f"failed to publish runtime subject readiness: {exc}",
                "ready_publish_failed",
                sandbox_id,
            )
        updates: dict[str, Any] = {
            "state": SessionState.READY.value,
            "sandbox_id": sandbox_id,
            "startup_allocation": None,
            "expires_at": expires_at,
            "runtime_unavailable": False,
            "last_error": None,
            "startup_progress": None,
            "startup_user_action": None,
            "model_name": (
                str(current.get("model_name") or "").strip()
                or self._runtime_manager.resolve_template_model_name(template)
            ),
        }
        terminal_cwd = str(getattr(runtime, "terminal_cwd", "") or "").strip()
        if terminal_cwd:
            updates["terminal_cwd"] = terminal_cwd
        engine_session_key = str(getattr(runtime, "engine_session_key", "") or "").strip()
        if resume_engine_session_key or engine_session_key:
            updates["engine_session_key"] = engine_session_key or resume_engine_session_key
        runtime_identity = getattr(runtime, "runtime_identity", None)
        if target.persist_runtime_identity_on_session and runtime_identity:
            # A session-owned subject carries its recovery identity on the
            # session; shared subjects publish owner identity through their
            # provider instead.
            updates["runtime_identity"] = runtime_identity
        updates.update(runtime_engine_capabilities(session_id, runtime))
        with startup_stage(session_id, "startup_progress_drain"):
            await progress.drain()
        ready = await self._publish_ready(ownership, updates, base_session=current)
        self._runtime_manager.forget_published_startup_allocation(session_id, sandbox_id=sandbox_id)
        if is_assistant_workspace_bootstrap(target.session):
            # A workspace's own Session has prepared its box (a first
            # materialization or a profile refresh). Conversations attach on
            # their own and this Session has no reader, so it keeps no client;
            # this startup is the one connection that can record what the box runs.
            await record_runtime_observation(
                self._sessions, session_id, runtime, sandbox_generation=ownership.sandbox_generation,
            )
            await self._runtime_manager.evict_runtime(session_id)
        return ready

    async def _publish_ready(
        self,
        ownership: RecoveryOwnership,
        updates: dict[str, Any],
        *,
        base_session: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Write ``READY`` under the claim, announcing the runtime to every reader host."""
        with startup_stage(ownership.session_id, "session_ready_publish"):
            await ownership.update(updates, notify="reader")
        if self._on_ready_published is not None:
            self._on_ready_published(ownership.session_id)
        return {**dict(base_session or {}), "session_id": ownership.session_id, **updates}

    async def _fail_before_runtime(
        self, ownership: RecoveryOwnership, error_code: str, error_text: str, *, replacing: bool
    ) -> dict[str, Any]:
        """End a startup that failed before it reached the sandbox provider."""
        current = await ownership.require_current()
        with contextlib.suppress(BaseException):
            await self._runtime_subjects.converge_startup_failure(
                session=current,
                failure_phase="startup_precondition_failed",
                created_sandbox_id=None,
                cleanup=None,
            )
        latest = await self._mark_failed(
            ownership,
            replacing=replacing, error_code=error_code, error_text=error_text,
            leaked_sandbox_id=None, user_action=None, retryable=False,
        )
        if not isinstance(latest, dict):
            raise RuntimeError(error_text)
        return latest

    async def _mark_failed(
        self,
        ownership: RecoveryOwnership,
        *,
        error_code: str,
        error_text: str,
        leaked_sandbox_id: str | None,
        user_action: dict[str, Any] | None,
        replacing: bool,
        retryable: bool,
    ) -> dict[str, Any] | None:
        current = await self._sessions.get_session(ownership.session_id)
        if not current or str(current.get("state") or "") != SessionState.CREATING.value:
            return current
        # A lost box never ends a conversation: a failed replacement leaves it
        # READY, and the reader fails the messages that were waiting for it.
        # A Session that only starts an Assistant's workspace takes no messages,
        # so nothing would ever answer its action: it ends with the action
        # recorded, which the Assistant's read reports to its owner.
        lifecycle_only = (
            bool(current.get("hidden")) and current.get("owner_type") == "assistant_workspace"
        )
        # A first start that failed with a retryable error, one the same
        # request can get past, is a lost box too: the conversation stays
        # READY without a runtime, and the reader starts one replacement for
        # the messages waiting, as it does when a running box is lost.
        lost_box = retryable and not replacing and not user_action and not lifecycle_only
        stays_open = (bool(user_action) and not lifecycle_only) or replacing or lost_box
        updates: dict[str, Any] = {
            "state": SessionState.READY.value if stays_open else SessionState.TERMINATED.value,
            # A message sent while this is set is answered with the action.
            "startup_user_action": user_action,
            "last_error": error_text,
            "last_error_code": error_code,
            "runtime_unavailable": True,
            "startup_progress": None,
        }
        leaked = str(leaked_sandbox_id or "").strip()
        if leaked:
            # The pointer alone does not keep this box findable: TERMINATED
            # puts the row outside the dead-binding probe, which skips ended
            # sessions. The ledger records that this deployment created the
            # box and never confirmed it gone, whatever the row's state.
            updates["sandbox_id"] = leaked
            known = read_undestroyed(current)
            if leaked not in known:
                updates[UNDESTROYED_SANDBOX_IDS] = sorted({*known, leaked})
        if stays_open and not lost_box:
            # The messages waiting for this start get no second attempt, even
            # when the provider next reports its prerequisite met: a start
            # refused again would take and release another box for them.
            updates["runtime_start_failed_at"] = utcnow_iso()
        await ownership.update(updates, notify="reader")
        latest = await self._sessions.get_session(ownership.session_id)
        return latest if isinstance(latest, dict) else {**current, **updates}


def runtime_engine_capabilities(session_id: str, runtime: Any) -> dict[str, Any]:
    """The verified engine manifest a session stores when its runtime becomes ``READY``.

    The manifest is construction-time evidence and is stored with the session,
    so a host restart does not erase the operation vocabulary the page shows.
    The caller passes the runtime it just constructed; reading the
    process-local runtime map again would be a second, racy authority.

    Raises ``ENGINE_CAPABILITY_CONTRACT_VIOLATION`` when the runtime carries no
    verified manifest, or declares server info without implementing it.
    """
    return {"engine_capabilities": asdict(_verified_manifest(session_id, runtime))}


async def runtime_observation(session_id: str, runtime: Any) -> dict[str, Any]:
    """The engine's optional init snapshot: slash commands, Skills, model and component versions.

    Only an engine that declares server info is asked. A read that fails or
    times out leaves the commands as they are and records its reason in
    ``runtime_versions``.
    """
    manifest = _verified_manifest(session_id, runtime)
    observation: dict[str, Any] = {
        "observed_at": utcnow_iso(),
        "sandbox_id": runtime.sandbox_id,
        "runtime_generation": None,
        "components": [],
        "reason": "server_info_not_supported",
    }
    metadata: dict[str, Any] = {"runtime_versions": observation}
    if not manifest.supports_server_info:
        return metadata
    observation["reason"] = "engine_versions_not_reported"
    try:
        info = await runtime.engine_client.get_server_info()
    except Exception as exc:
        logger.warning(
            "runtime observation read failed session=%s err=%s", session_id, exc
        )
        info = None
        observation["reason"] = "server_info_unavailable"
    if isinstance(info, dict):
        metadata.update(extract_agent_session_metadata(info))
        versions = info.get("runtime_versions")
        if isinstance(versions, dict) and versions:
            components = versions.get("components")
            generation = versions.get("runtime_generation")
            if (
                isinstance(generation, str) and generation
                and isinstance(components, list) and components
                and all(isinstance(item, dict)
                        and isinstance(item.get("component"), str) and item["component"]
                        and isinstance(item.get("source"), str) and item["source"]
                        and (isinstance(item.get("version"), str) and item["version"]
                             or item.get("version") is None and isinstance(item.get("reason"), str) and item["reason"])
                        for item in components)
            ):
                observation.update(
                    runtime_generation=generation, reason=None,
                    components=[{key: item.get(key) for key in ("component", "version", "source", "reason")}
                                for item in components],
                )
            else:
                observation["reason"] = "invalid_engine_version_observation"
                logger.warning("invalid engine version observation session=%s", session_id)
    return metadata


async def record_runtime_observation(
    sessions: Any, session_id: str, runtime: Any, *, sandbox_generation: str | None,
) -> None:
    """Store :func:`runtime_observation` while the session is still ``READY`` on ``runtime``.

    Neither ``READY`` nor input delivery waits for this read. The write is
    fenced on the session's box and ``sandbox_generation``, so a read that
    completes after the session moved to another box or generation writes
    nothing. It sends the ``session`` notice, which an open page receives as
    ``data-session-changed`` and answers by reading the session again, so the
    slash commands reach the composer when they arrive. A failed write is
    logged: the snapshot is optional, and the next connection reads it again.
    """
    with startup_stage(session_id, "runtime_observation"):
        updates = await runtime_observation(session_id, runtime)
        try:
            applied = await sessions.compare_and_update_session(
                session_id,
                expected={
                    "state": SessionState.READY.value,
                    "sandbox_id": runtime.sandbox_id,
                    "sandbox_generation": sandbox_generation,
                },
                updates=updates,
                touch_updated_at=False,
                notify="session",
            )
        except Exception:
            logger.warning("runtime observation write failed session=%s", session_id, exc_info=True)
            return
    if not applied:
        logger.info(
            "runtime observation discarded: session=%s left sandbox=%s generation=%s",
            session_id, runtime.sandbox_id, sandbox_generation,
        )


def _verified_manifest(session_id: str, runtime: Any) -> EngineCapabilityManifest:
    """The runtime's construction-time manifest, refused when it breaks the capability contract."""
    try:
        manifest = bound_engine_client_manifest(runtime)
    except TypeError as exc:
        raise APIError(
            code="ENGINE_CAPABILITY_CONTRACT_VIOLATION",
            message=(
                "runtime startup completed without a verified engine manifest "
                f"(session={session_id}): {exc}"
            ),
            status_code=502,
        ) from exc
    if manifest.supports_server_info and not callable(
        getattr(getattr(runtime, "engine_client", None), "get_server_info", None)
    ):
        raise APIError(
            code="ENGINE_CAPABILITY_CONTRACT_VIOLATION",
            message=(
                "runtime declared server-info capability without a callable "
                f"implementation (session={session_id})"
            ),
            status_code=502,
        )
    return manifest


async def _settled(inner: asyncio.Future[Any], session_id: str) -> Any:
    """The runtime ``inner`` produces, even when this startup is cancelled meanwhile.

    The sandbox operation may already hold a box. Abandoning it on a
    cancellation would leave that box with no owner, so the cancellation is
    absorbed and the operation is waited out; the startup then settles the
    session as usual.
    """
    try:
        return await asyncio.shield(inner)
    except asyncio.CancelledError:
        task = asyncio.current_task()
        if task is not None:
            task.uncancel()
        logger.warning(
            "session startup absorbed external cancel; waiting for runtime creation: session=%s",
            session_id,
        )
        return await inner


class _StartupProgress:
    """Advisory ``startup_progress`` writes, overlapped with provisioning.

    Each new label is written by its own task, so a slow write never holds up
    the sandbox work; :meth:`drain` waits for them before the startup settles,
    so none lands after the ``READY`` write and brings a label back.
    """

    def __init__(self, ownership: RecoveryOwnership, *, initial: str = "") -> None:
        self._ownership = ownership
        self._last = initial
        self._tasks: list[asyncio.Task[None]] = []

    async def emit(self, progress: str) -> None:
        label = str(progress or "").strip()
        if not label or label == self._last:
            return
        self._last = label
        self._tasks.append(asyncio.create_task(self._write(label)))

    async def _write(self, label: str) -> None:
        try:
            await self._ownership.update_advisory({"startup_progress": label}, notify="session")
        except Exception as exc:
            logger.warning(
                "startup progress write failed session=%s progress=%s err=%s",
                self._ownership.session_id,
                label,
                exc,
            )

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()


def _failure_code(exc: Exception) -> str:
    """The registered code a failed start records: the error's own, or the start's."""
    return exc.code if isinstance(exc, APIError) else RUNTIME_START_FAILED


def _failure_text(exc: Exception, fallback: str) -> str:
    if isinstance(exc, APIError):
        return str(exc.message or "").strip() or fallback
    message = str(exc).strip()
    return f"{fallback}: {message}" if message else fallback
