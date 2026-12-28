"""A conversation's lifecycle: create, recover, take offline, end, and its permission mode.

The platform owns the box a conversation runs in; the agent runtime owns
whether it is working. These operations act on the box and on the session row
only, and consult the runtime's own reported status (``runtime_status``)
where taking a conversation offline could cut off its work.

Startups and recoveries run in background tasks, each under a claim on the
session row (:mod:`.ownership`). Writes that make a runtime usable, or declare
it gone, send the session's ``reader`` notice from the same statement; a
permission-mode change sends ``permission``.
"""

from __future__ import annotations

from astrabox.observability.startup import startup_stage

import asyncio
import contextlib
import dataclasses
import hashlib
import inspect
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext
from astrabox.core.model import SessionState
from astrabox.core.service.orchestrator.agent_config_service import AgentConversationAdmission
from astrabox.core.service.orchestrator.engine.runtime import RUNTIME_PROTOCOL_INCOMPATIBLE
from astrabox.core.service.orchestrator.runtime.environment_ownership import require_environment_ownership
from astrabox.core.service.orchestrator.runtime.preparation import require_session_user_prerequisites
from astrabox.core.service.orchestrator.engine_kind_utils import resolve_session_engine_kind
from astrabox.core.service.orchestrator.runtime_binding import (
    is_assistant_user_conversation,
    reconcile_session_runtime_binding,
)
from astrabox.core.service.orchestrator.sandbox_names import (
    keep_name_updates,
    release_name_updates,
)
from astrabox.core.service.orchestrator.session_lifecycle.permission_modes import (
    resolve_initial_mode,
    validate_mode_for_session,
)
from astrabox.core.service.orchestrator.session_lifecycle.recovery import SessionRecovery
from astrabox.core.service.orchestrator.session_lifecycle.startup import SessionStartup
from astrabox.core.service.orchestrator.session_service import SessionService
from astrabox.persistence.provider import get_persistence
from astrabox.seams.persistence_coordination import RuntimeLockCheck
from astrabox.seams.admission import (
    ADMISSION_KIND_SANDBOX,
    AdmissionRequest,
    enforce_admission,
)
from astrabox.seams.runtime_preparation import (
    validated_user_action,
)
from astrabox.seams.sandbox_disposal import (
    SANDBOX_DESTRUCTION_REFUSED,
    SANDBOX_DESTRUCTION_RETAINED,
    SANDBOX_DESTRUCTION_UNCONFIRMED,
    SandboxDestruction,
)

logger = get_logger(__name__)

#: The runtime status during which a conversation may not be taken offline.
#: What the runtime reports while work runs in its box: a response, or only background tasks.
_WORKING = frozenset({"working", "background"})


class SessionLifecycleService:
    def __init__(
        self,
        *,
        sessions_repo: Any,
        session_service: SessionService,
        agent_config: Any,
        runtime_manager: Any,
        runtime_subjects: Any,
        assistant_workspace_service: Any,
        spawn_background_task: Callable[..., asyncio.Task[Any]],
        on_ready_published: Callable[[str], None] | None = None,
    ) -> None:
        self._sessions = sessions_repo
        self._runtime_subjects = runtime_subjects
        self._session_service = session_service
        self._agent_config = agent_config
        self._runtime_manager = runtime_manager
        self._assistant_workspace_service = assistant_workspace_service
        self._spawn_background_task = spawn_background_task
        self._startup = SessionStartup(
            sessions_repo=sessions_repo,
            agent_config=agent_config,
            runtime_manager=runtime_manager,
            runtime_subjects=runtime_subjects,
            on_ready_published=on_ready_published,
        )
        self._recovery = SessionRecovery(
            sessions_repo=sessions_repo,
            agent_config=agent_config,
            runtime_manager=runtime_manager,
            runtime_subjects=runtime_subjects,
            startup=self._startup,
        )

    # -- create ------------------------------------------------------------

    async def create_session(
        self,
        user: UserContext,
        *,
        session_kind: str,
        workspace_ref: dict[str, Any],
        permission_mode: str | None = None,
        session_id: str | None = None,
        hidden: bool = False,
        owner_type: str | None = None,
        owner_id: str | None = None,
        source_type: str | None = None,
        agent_id: str | None = None,
        deployment_name: str | None = None,
        title: str | None = None,
        idempotency_key: str | None = None,
        agent_admission: AgentConversationAdmission | None = None,
    ) -> dict[str, Any]:
        """Create a conversation and start its runtime; the session as its owner sees it.

        The row is inserted ``CREATING`` and its startup runs in the
        background. With ``idempotency_key`` the session id is derived from the
        owner, the subject and the key, so a retried create answers with the
        conversation the first one made. Whichever create claims the row's
        startup starts the one runtime it gets.
        """
        from astrabox.core.service.environment_access import require_environment_access

        await require_environment_access(user, operation="create conversation")
        subject = str(
            agent_id
            or owner_id
            or workspace_ref.get("agent_id")
            or workspace_ref.get("assistant_id")
            or ""
        ).strip()
        if agent_admission is None:
            template = await self._agent_config.resolve_session_harness(
                {
                    "workspace_ref": workspace_ref,
                    "agent_id": agent_id,
                    "owner_id": owner_id,
                    "source_type": source_type,
                }
            )
        else:
            template = agent_admission.template
            if workspace_ref != {"kind": "agent", "agent_id": template.agent_id} or agent_id != template.agent_id:
                raise ValueError("Agent admission must match the conversation subject")
        if template is None:
            raise APIError(
                code="TEMPLATE_NOT_ALLOWED",
                message=f"agent '{subject}' not found or not permitted",
                status_code=403,
            )
        if (
            source_type is not None
            and dataclasses.is_dataclass(template)
            and hasattr(template, "session_source_type")
        ):
            template = dataclasses.replace(template, session_source_type=source_type)
        schedule_profile = getattr(self._session_service, "schedule_user_profile_record", None)
        if callable(schedule_profile):
            schedule_profile(user)
        else:
            await self._session_service.record_user_profile(user)
        key = str(idempotency_key or "").strip() or None
        if session_id is not None and key is not None:
            raise ValueError("session_id and idempotency_key are mutually exclusive")
        resolved_session_id = session_id or (
            _idempotent_session_id(user.user_id, subject, key) if key is not None else str(uuid.uuid4())
        )
        if key is not None:
            existing = await self._sessions.get_session_including_deleted(resolved_session_id)
            if existing is not None:
                _require_same_create(existing, user=user, subject=subject)
                await self._start(existing, prefetched_template=template)
                return _owner_view(existing)
        initial_owner = str(uuid.uuid4())
        create_kwargs: dict[str, Any] = {
            "permission_mode": permission_mode,
            "session_id": resolved_session_id,
            "session_kind": session_kind,
            "workspace_ref": workspace_ref,
            "hidden": hidden,
            "owner_type": owner_type,
            "owner_id": owner_id,
            "source_type": source_type,
            "agent_id": agent_id,
            "deployment_name": deployment_name,
            "title": title,
            "resolved_template": template,
            "expected_agent_version": agent_admission.definition_version if agent_admission else None,
            "skip_environment_access_check": True,
        }
        if _accepts_kwarg(self._session_service.create_session_record, "sanitize"):
            create_kwargs["sanitize"] = False
        if _accepts_kwarg(self._session_service.create_session_record, "runtime_recovery_owner"):
            create_kwargs["runtime_recovery_owner"] = initial_owner
        with startup_stage(
            resolved_session_id, "session_create_record" if agent_admission is None else "agent_start_to_session_insert",
            started_at=agent_admission.started_at if agent_admission else None,
        ):
            created = await self._session_service.create_session_record(user, **create_kwargs)
        if str(created.get("runtime_recovery_owner") or "") == initial_owner:
            require_environment_ownership(created)
            if (
                str(created.get("state") or "") == SessionState.CREATING.value
                and str(created.get("sandbox_generation") or "")
            ):
                self._spawn_startup(
                    created,
                    owner=initial_owner,
                    prefetched_template=template,
                )
        else:
            if key is not None:
                _require_same_create(created, user=user, subject=subject)
            await self._start(created, prefetched_template=template)
        return _owner_view(created)

    def _spawn_startup(
        self,
        session: dict[str, Any],
        *,
        owner: str,
        prefetched_template: Any = None,
    ) -> None:
        session_id = str(session["session_id"])
        generation = str(session.get("sandbox_generation") or "")
        run_kwargs: dict[str, Any] = {}
        if _accepts_kwarg(self._startup.run, "prefetched_template") and prefetched_template is not None:
            run_kwargs["prefetched_template"] = prefetched_template
        self._spawn(
            f"session-startup-{session_id}",
            session_id,
            lambda check_lock: self._startup.run(
                session_id=session_id,
                owner=owner,
                check_lock=check_lock,
                sandbox_generation=generation,
                resume_engine_session_key=None,
                prefetched_session=session,
                **run_kwargs,
            ),
        )

    async def _start(
        self,
        session: dict[str, Any],
        *,
        prefetched_template: Any = None,
    ) -> None:
        """Claim a new row's startup and run it in the background.

        A row whose startup another create already claimed, or that left
        ``CREATING``, is not started again.
        """
        require_environment_ownership(session)
        session_id = str(session["session_id"])
        generation = str(session.get("sandbox_generation") or "")
        if str(session.get("state") or "") != SessionState.CREATING.value or not generation:
            return
        owner = str(uuid.uuid4())
        with startup_stage(session_id, "startup_owner_cas"):
            claimed = await self._sessions.compare_and_update_session(
                session_id,
                expected={
                    "state": SessionState.CREATING.value,
                    "runtime_recovery_owner": None,
                    "sandbox_generation": generation,
                },
                updates={"runtime_recovery_owner": owner},
            )
        if not claimed:
            return
        started_session = {**session, "runtime_recovery_owner": owner}
        self._spawn_startup(
            started_session,
            owner=owner,
            prefetched_template=prefetched_template,
        )

    # -- recover -------------------------------------------------------------

    async def converge_abandoned_startup(
        self, session: dict[str, Any], cleanup: SandboxDestruction | None,
    ) -> None:
        """Converge the runtime subject before an unowned startup is ended."""
        allocation = session.get("startup_allocation")
        await self._runtime_subjects.converge_startup_failure(
            session=session,
            failure_phase="startup_owner_exited",
            created_sandbox_id=allocation.get("sandbox_id") if isinstance(allocation, dict) else None,
            cleanup=cleanup,
        )

    async def recover_session(self, user: UserContext, session_id: str) -> dict[str, Any]:
        """Recover the owner's conversation; the session as it stands once recovery started.

        Recovery provisions a box, so it passes the same sandbox admission as
        a create: looping it must not get around a per-user cap.
        """
        session = await self._session_service.must_get_owned_session(user, session_id)
        await enforce_admission(
            AdmissionRequest(
                kind=ADMISSION_KIND_SANDBOX,
                user_id=str(user.user_id or ""),
                session_id=session_id,
                agent_id=str(session.get("agent_id") or "").strip() or None,
            )
        )
        started = await self._recover(session)
        return _owner_view(started)

    async def replace_runtime(self, session_id: str) -> None:
        """Start the recovery of a session whose runtime is gone, for the platform itself.

        Returns once the recovery task runs; ``READY`` arrives later with the
        session's ``reader`` notice. Safe to call concurrently: one call
        claims the recovery and the others find it in progress. Raises the
        user-action refusal while the startup waits on something only the
        user can do.
        """
        session = await self._sessions.get_session(session_id)
        if session is None:
            raise APIError(code="SESSION_NOT_FOUND", message="session not found", status_code=404)
        await self._recover(session)

    async def _recover(self, session: dict[str, Any]) -> dict[str, Any]:
        require_environment_ownership(session)
        session_id = str(session["session_id"])
        session, _binding = await reconcile_session_runtime_binding(
            session=session,
            sessions_repo=self._sessions,
            assistant_workspace_service=self._assistant_workspace_service,
            persist=True,
        )
        state = str(session.get("state") or "")
        observed = state
        if state == SessionState.CREATING.value:
            # Only the startup sweep can end an abandoned claim, after it
            # excludes a live driver through the shared startup lock.
            return session
        elif state not in {SessionState.READY.value, SessionState.TERMINATED.value}:
            raise APIError(
                code="INVALID_REQUEST",
                message=f"session state is {state}, recovery only applies to TERMINATED or READY sessions",
                status_code=409,
            )
        await self._refuse_while_startup_waits_on_user(session)
        owner = str(uuid.uuid4())
        updates = {
            "state": SessionState.CREATING.value,
            "runtime_recovery_owner": owner,
            "startup_user_action": None,
        }
        claimed = await self._sessions.compare_and_update_session(
            session_id,
            expected={
                "state": state,
                "sandbox_generation": session.get("sandbox_generation"),
                "runtime_recovery_owner": session.get("runtime_recovery_owner"),
            },
            updates=updates,
        )
        if not claimed:
            current = await self._sessions.get_session(session_id)
            if current is None:
                raise APIError(code="SESSION_NOT_FOUND", message="session not found", status_code=404)
            if current.get("state") == SessionState.CREATING.value:
                return current
            raise APIError(
                code="RUNTIME_RECOVERY_SUPERSEDED",
                message=f"concurrent recovery changed the Session to {current.get('state')}",
                status_code=409,
            )
        observed_session = {**session, "state": observed}
        self._spawn(
            f"session-recovery-{session_id}",
            session_id,
            lambda check_lock: self._recovery.run(session=observed_session, owner=owner, check_lock=check_lock),
        )
        return {**session, **updates}

    async def _refuse_while_startup_waits_on_user(self, session: dict[str, Any]) -> None:
        """Answer with the action the last startup is waiting on, before taking a box.

        The deployment's provider is asked first, so a recovery requested
        after the user acted starts the runtime, and one requested before
        does not take and release a box for a startup bound to stop again.
        """
        if validated_user_action(session.get("startup_user_action")) is None:
            return
        await require_session_user_prerequisites(session)

    # -- take offline and end -----------------------------------------------

    async def delete_session(self, user: UserContext, session_id: str) -> dict[str, Any]:
        session = await self._session_service.must_get_owned_session(user, session_id)
        require_environment_ownership(session)
        _refuse_while_working(session, "delete session")
        if is_assistant_user_conversation(session):
            sandbox_id = await self._dispose_conversation_runtime(
                session_id, session=session
            )
            await self._sessions.soft_delete(session_id, user.user_id)
            from astrabox.core.service.orchestrator.session_mcp_credential_service import (
                SessionMCPCredentialService,
            )

            await SessionMCPCredentialService().purge_for_session(session_id)
            return {
                "session_id": session_id,
                "deleted": True,
                "sandbox_id": sandbox_id,
                "status": "conversation-deleted",
                "killed": False,
            }
        sandbox_id = str(session.get("sandbox_id") or "").strip() or None
        destruction = await self._runtime_manager.terminate_runtime(
            session_id, fallback_sandbox_id=sandbox_id
        )
        leaked_sandbox_id = destruction.leaked_sandbox_id
        if leaked_sandbox_id is not None:
            # A deleted row is hidden from every cleanup path that finds a box
            # through its session. Keep the row and the box's name visible so
            # the same DELETE can be retried.
            keep = keep_name_updates(destruction, row=session)
            logger.error(
                "session delete refused to soft-delete session=%s because sandbox=%s "
                "may still be running: %s",
                session_id,
                leaked_sandbox_id,
                destruction.detail,
            )
            if keep:
                await self._sessions.update_session(session_id, keep)
            error_data = {
                "failed_operations": ["destroy sandbox"],
                "sandbox_id": leaked_sandbox_id,
                "destruction_outcome": destruction.outcome,
            }
            if destruction.outcome == SANDBOX_DESTRUCTION_UNCONFIRMED:
                raise APIError(
                    code="SESSION_SANDBOX_DESTRUCTION_UNCONFIRMED",
                    message="sandbox destruction was attempted but not confirmed",
                    status_code=502,
                    data=error_data,
                )
            if destruction.outcome == SANDBOX_DESTRUCTION_REFUSED:
                raise APIError(
                    code="SESSION_SANDBOX_DESTRUCTION_REFUSED",
                    message="sandbox destruction was refused before it was attempted",
                    status_code=502,
                    data=error_data,
                )
            raise RuntimeError(
                "a leaking sandbox destruction must be UNCONFIRMED or REFUSED, "
                f"not {destruction.outcome!r}"
            )
        deleted = await self._sessions.soft_delete(
            session_id, user.user_id,
            expected={
                "sandbox_id": {"$in": [session.get("sandbox_id"), None]},
                "undestroyed_sandbox_ids": session.get("undestroyed_sandbox_ids", []),
            },
            updates=release_name_updates(destruction, sandbox_id=sandbox_id, row=session),
        )
        if not deleted:
            raise APIError(
                code="SESSION_NOT_READY",
                message="session runtime binding changed during deletion",
                status_code=409,
            )
        wid = str(session.get("workspace_id") or "").strip()
        if wid:
            from astrabox.core.service.orchestrator.runtime.storage.tiering import (
                mark_workspace_deleted,
            )

            with contextlib.suppress(Exception):
                await mark_workspace_deleted(wid)
        from astrabox.core.service.orchestrator.session_mcp_credential_service import (
            SessionMCPCredentialService,
        )

        await SessionMCPCredentialService().purge_for_session(session_id)
        return {"session_id": session_id, "deleted": True}

    async def archive_session(self, user: UserContext, session_id: str) -> dict[str, Any]:
        async with get_persistence().coordination.runtime_lock(session_id) as check_lock:
            session = await self._session_service.must_get_owned_session(user, session_id)
            require_environment_ownership(session)
            if is_assistant_user_conversation(session):
                _refuse_while_working(session, "archive session")
                sandbox_id = await self._dispose_conversation_runtime(
                    session_id, session=session
                )
                result: dict[str, Any] = {
                    "session_id": session_id,
                    "sandbox_id": sandbox_id,
                    "status": "conversation-archived",
                    "killed": False,
                }
            else:
                # An Agent conversation owns its runtime allocation, so archiving
                # releases it: a dedicated box is destroyed, an isolated placement
                # in the Agent's shared box is released.
                result = await self._reclaim_sandbox(session, before_publish=check_lock)
            await check_lock()
            await self._sessions.archive_session(session_id, user.user_id)
            from astrabox.core.service.orchestrator.session_mcp_credential_service import (
                SessionMCPCredentialService,
            )

            await SessionMCPCredentialService().purge_for_session(session_id)
            wid = str(session.get("workspace_id") or "").strip()
            if wid:
                from astrabox.core.service.orchestrator.runtime.storage.tiering import (
                    request_and_schedule_immediate_cool,
                )

                with contextlib.suppress(Exception):
                    await request_and_schedule_immediate_cool(wid)
            return {**result, "session_id": session_id, "archived": True}

    async def terminate_sandbox(self, user: UserContext, session_id: str) -> dict[str, Any]:
        session = await self._session_service.must_get_owned_session(user, session_id)
        return await self._reclaim_sandbox(session)

    async def end_conversation(self, user: UserContext, session_id: str) -> dict[str, Any]:
        async with get_persistence().coordination.runtime_lock(session_id) as check_lock:
            session = await self._session_service.must_get_owned_session(user, session_id)
            require_environment_ownership(session)
            if not is_assistant_user_conversation(session):
                raise APIError(
                    code="INVALID_REQUEST",
                    message="end conversation is only supported for assistant conversations",
                    status_code=409,
                )
            _refuse_while_working(session, "end conversation")
            sandbox_id = await self._dispose_conversation_runtime(
                session_id, session=session
            )
            await check_lock()
            await self._sessions.update_session(
                session_id,
                {
                    "state": SessionState.TERMINATED.value,
                    "runtime_unavailable": False,
                    "last_error": "assistant conversation ended by user",
                },
            )
            return {
                "session_id": session_id,
                "sandbox_id": sandbox_id,
                "status": "conversation-ended",
                "killed": False,
            }

    async def kill_session(self, session: dict[str, Any]) -> dict[str, Any]:
        """End a session for an administrator, destroying its box.

        ``TERMINATED`` takes the row out of the dead-binding probe, so a box
        whose destruction is not confirmed goes onto the row's undestroyed
        ledger in the same write and is reported to the operator.
        """
        require_environment_ownership(session)
        session_id = str(session["session_id"])
        if is_assistant_user_conversation(session):
            raise APIError(
                code="ASSISTANT_WORKSPACE_SHARED_RUNTIME",
                message=(
                    "assistant user conversations share an assistant workspace sandbox; "
                    "kill the workspace owner runtime instead"
                ),
                status_code=409,
            )
        sandbox_id = str(session.get("sandbox_id") or "").strip() or None
        try:
            destruction = await self._runtime_manager.terminate_runtime(
                session_id, fallback_sandbox_id=sandbox_id
            )
        except Exception as exc:
            logger.warning("admin kill failed session=%s err=%s", session_id, exc)
            raise APIError(
                code="ADMIN_KILL_FAILED",
                message=f"failed to terminate session runtime: {exc}",
                status_code=502,
            ) from exc
        keep = keep_name_updates(destruction, row=session)
        if keep:
            logger.error(
                "admin kill could not confirm the destruction of session=%s sandbox=%s; "
                "it is recorded as undestroyed: %s",
                session_id,
                sandbox_id,
                destruction.detail,
            )
        await self._sessions.update_session(
            session_id,
            {
                **keep,
                "state": SessionState.TERMINATED.value,
                "runtime_unavailable": True,
                "last_error": "killed by admin",
            },
            notify="session",
        )
        return {
            "session_id": session_id,
            "sandbox_id": sandbox_id,
            "killed": destruction.confirmed,
            "destruction": destruction.outcome,
            "destruction_detail": destruction.detail,
        }

    async def release_deleted_agent_conversation(self, session: dict[str, Any]) -> None:
        """Release the box of a conversation whose Agent is being deleted.

        Such a conversation keeps its history and takes no new messages
        (``AGENT_DELETED``), so its box serves nothing. A response it was still
        running fails as one whose box died, with its history kept.
        """
        await self._reclaim_sandbox(session, while_working=True)

    async def _reclaim_sandbox(
        self,
        session: dict[str, Any],
        *,
        before_publish: Callable[[], Awaitable[None]] | None = None,
        while_working: bool = False,
    ) -> dict[str, Any]:
        """Release an Agent conversation's box; the conversation stays ``READY``.

        The conversation keeps its history and is woken by its next message
        on a new box, which resumes the engine's session. Only archive and
        delete take a conversation out of the active set. A working
        conversation is refused unless ``while_working``.
        """
        require_environment_ownership(session)
        session_id = str(session["session_id"])
        if not while_working:
            _refuse_while_working(session, "terminate sandbox")
        if is_assistant_user_conversation(session):
            raise APIError(
                code="INVALID_REQUEST",
                message=(
                    "assistant conversation cannot terminate the shared sandbox; "
                    "use the end conversation API"
                ),
                status_code=409,
            )
        sandbox_id = str(session.get("sandbox_id") or "").strip() or None
        runtime = self._runtime_manager.get_runtime(session_id, sandbox_id=sandbox_id)
        if not sandbox_id and runtime is not None:
            sandbox_id = str(getattr(runtime, "sandbox_id", "") or "").strip() or None
        if not sandbox_id and runtime is None:
            # No pointer and no runtime here: nothing to destroy or sever. A
            # runtime missing from this process alone proves nothing (another
            # replica may serve the session), so both are required.
            if before_publish is not None:
                await before_publish()
            await self._sessions.update_session(
                session_id,
                {
                    "state": SessionState.READY.value,
                    "runtime_unavailable": True,
                    "sandbox_id": None,
                    "last_error": None,
                },
                notify="reader",
            )
            return {
                "session_id": session_id,
                "sandbox_id": None,
                "status": "sandbox-reclaimed",
                "killed": False,
            }
        try:
            destruction = await self._runtime_manager.terminate_runtime(
                session_id, fallback_sandbox_id=sandbox_id
            )
        except Exception as exc:
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message=f"failed to terminate sandbox {sandbox_id}: {exc}",
                status_code=502,
            ) from exc
        killed = destruction.confirmed
        # RETAINED is a release: this call closed the placement it owned and
        # left the box running for a longer-lived owner, such as an Agent's
        # shared box carrying other conversations.
        released = killed or destruction.outcome == SANDBOX_DESTRUCTION_RETAINED
        if sandbox_id and not released:
            # The pointer stays: nobody established this box's death.
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message=(
                    f"failed to terminate sandbox {sandbox_id}: "
                    f"{destruction.outcome} — {destruction.detail}"
                ),
                status_code=502,
            )
        binding = (
            # RETAINED: clear this conversation's binding, not the box's
            # identity, which its longer-lived owner still holds.
            {"sandbox_id": None}
            if destruction.outcome == SANDBOX_DESTRUCTION_RETAINED
            and destruction.sandbox_id == sandbox_id
            else release_name_updates(destruction, sandbox_id=sandbox_id, row=session)
        )
        if before_publish is not None:
            await before_publish()
        await self._sessions.update_session(
            session_id,
            {
                **binding,
                "state": SessionState.READY.value,
                "runtime_unavailable": True,
                "last_error": None,
            },
            notify="reader",
        )
        return {
            "session_id": session_id,
            "sandbox_id": sandbox_id,
            "status": "sandbox-reclaimed",
            "killed": bool(killed),
        }

    async def _dispose_conversation_runtime(
        self,
        session_id: str,
        *,
        session: dict[str, Any] | None = None,
    ) -> str | None:
        """End an Assistant conversation's processes; the shared workspace box stays.

        Ordinary eviction only disconnects a client so another process can
        resume it. Ending a conversation for good closes its engine session
        through its client or the adapter's recorded native identity, and its
        terminal shell through the shell the terminal recorded. A supplier
        failure in that finalizer refuses completion.

        The processes are in the box the Assistant's workspace binds now. The
        conversation's row records a box only as of its last reconciliation,
        and has none when the conversation has not run since the workspace last
        changed boxes. Returns the box the processes were ended in.
        """
        from astrabox.persistence.repository.terminal_repository import TerminalRepository

        failed_operations: list[str] = []
        sandbox_id: str | None = None
        if session is None:
            session = await self._sessions.get_session(session_id)
        shell_task = asyncio.create_task(TerminalRepository().shell(session_id))
        binding = None
        resolved_session = session
        try:
            if resolved_session is None:
                raise RuntimeError("conversation record is unavailable for final disposal")
            resolved_session, binding = await reconcile_session_runtime_binding(
                session=resolved_session,
                sessions_repo=self._sessions,
                assistant_workspace_service=self._assistant_workspace_service,
            )
            sandbox_id = binding.sandbox_id
        except Exception as exc:
            failed_operations.append("stop agent process")
            logger.error(
                "resident engine process disposal failed: session=%s sandbox=%s err=%s",
                session_id,
                sandbox_id,
                exc,
            )
        shell = await shell_task

        async def _stop_engine() -> None:
            if binding is None or resolved_session is None:
                return
            try:
                await self._runtime_manager.dispose_runtime_session(
                    session_id,
                    sandbox_id=sandbox_id,
                    runtime_identity=binding.owner_runtime_identity,
                    engine_kind=resolve_session_engine_kind(resolved_session),
                    engine_session_key=resolved_session.get("engine_session_key"),
                    runtime_cursor=resolved_session.get("reader_cursor"),
                    workspace_ref=resolved_session.get("workspace_ref"),
                )
            except Exception as exc:
                failed_operations.append("stop agent process")
                logger.error(
                    "resident engine process disposal failed: session=%s sandbox=%s err=%s",
                    session_id,
                    sandbox_id,
                    exc,
                )

        async def _stop_terminal() -> None:
            try:
                await self._runtime_manager.dispose_terminal_session(
                    session_id, sandbox_id=sandbox_id, pty_session_id=shell
                )
            except Exception as exc:
                failed_operations.append("stop terminal process")
                logger.error(
                    "conversation terminal PTY disposal failed: session=%s sandbox=%s pty=%s err=%s",
                    session_id,
                    sandbox_id,
                    shell,
                    exc,
                )

        await asyncio.gather(_stop_engine(), _stop_terminal())
        if failed_operations:
            # The success state is not written. Both disposals are idempotent,
            # so the caller can retry and finish whichever did not complete.
            raise APIError(
                code="SESSION_PROCESS_CLEANUP_FAILED",
                message="one or more session processes could not be stopped",
                status_code=502,
                data={"failed_operations": failed_operations},
            )
        return sandbox_id

    # -- permission mode -------------------------------------------------------

    async def update_session_permission_mode(
        self, user: UserContext, session_id: str, permission_mode: str
    ) -> dict[str, Any]:
        """Store the mode the owner chose; the session's reader applies it to the runtime."""
        session = await self._session_service.must_get_owned_session(user, session_id)
        state = str(session.get("state") or "")
        if state == SessionState.CREATING.value:
            raise APIError(
                code="SESSION_BUSY",
                message="session is still creating, please retry",
                status_code=409,
            )
        if state in {SessionState.TERMINATED.value, SessionState.DELETED.value}:
            raise APIError(
                code="INVALID_REQUEST",
                message=f"cannot update permission mode when session state is {state}",
                status_code=409,
            )
        mode = validate_mode_for_session(permission_mode, session=session)
        previous = str(session.get("permission_mode") or "").strip() or None
        if not await self._sessions.set_permission_mode(session_id, mode):
            raise APIError(code="SESSION_NOT_FOUND", message="session not found", status_code=404)
        return {
            "session_id": session_id,
            "permission_mode": mode,
            "previous_permission_mode": previous,
            "changed": mode != previous,
        }

    # -- tasks -------------------------------------------------------------------

    def _spawn(self, name: str, session_id: str, work: Callable[[RuntimeLockCheck], Awaitable[Any]]) -> None:
        async def run() -> None:
            try:
                async with get_persistence().coordination.startup_lock(session_id) as check_lock:
                    await work(check_lock)
            except asyncio.CancelledError:
                raise
            except APIError as exc:
                if exc.code == "RUNTIME_RECOVERY_SUPERSEDED":
                    logger.info("%s superseded session=%s: %s", name, session_id, exc.message)
                else:
                    logger.error("%s failed session=%s: %s %s", name, session_id, exc.code, exc.message)
            except Exception:
                logger.exception("%s failed session=%s", name, session_id)

        self._spawn_background_task(run(), name=name)


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
    )


def _idempotent_session_id(user_id: str, subject: str, key: str) -> str:
    digest = hashlib.sha256(f"conversation-create\0{user_id}\0{subject}\0{key}".encode()).hexdigest()
    return str(uuid.UUID(digest[:32]))


def _require_same_create(existing: dict[str, Any], *, user: UserContext, subject: str) -> None:
    """A key replays only the create it was first used for, and only while it lives."""
    existing_subject = str(
        existing.get("agent_id") or existing.get("owner_id") or existing.get("assistant_id") or ""
    ).strip()
    if str(existing.get("user_id") or "") != str(user.user_id or "") or existing_subject != subject:
        raise APIError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key is already bound to another conversation",
            status_code=409,
        )
    if existing.get("deleted"):
        raise APIError(
            code="IDEMPOTENCY_KEY_RETIRED",
            message="Idempotency-Key belongs to a deleted conversation",
            status_code=409,
        )


def _refuse_while_working(session: dict[str, Any], operation: str) -> None:
    """Refuse to take a conversation offline while its runtime reports it is working.

    A runtime waiting for an answer is not working: nothing runs that taking
    the conversation offline would cut off. Neither is a runtime the platform
    has confirmed gone (``runtime_unavailable``): its last report describes a
    process that died with its box, and honouring it would keep the
    conversation from ever being taken offline. A protocol fault prevents further
    status reads, so its last working snapshot cannot veto explicit disposal;
    the finalizer must still confirm that disposal before ending the Session.
    """
    status = str(session.get("runtime_status") or "")
    if (
        status not in _WORKING
        or session.get("runtime_unavailable")
        or session.get("recovery_reason") == RUNTIME_PROTOCOL_INCOMPATIBLE
    ):
        return
    logger.info("reject %s while the runtime is working session=%s", operation, session.get("session_id"))
    raise APIError(
        code="SESSION_BUSY",
        message=f"cannot {operation} while the agent is working",
        status_code=409,
        data={"runtime_status": status},
    )


def _owner_view(session: dict[str, Any]) -> dict[str, Any]:
    from astrabox.core.service.orchestrator.session_runtime.views import session_detail_fields

    return session_detail_fields(SessionService._sanitize_session(session))
