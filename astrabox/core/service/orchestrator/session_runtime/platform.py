"""The reader's connections to the rest of the platform.

* :class:`PlatformRuntimeConnector` finds a session's live runtime through
  :class:`~astrabox.core.service.orchestrator.runtime_ensure.RuntimeEnsure`.
* :func:`reader_hooks` gives a reader what it needs per session: the
  deployment's preparation before each engine write, the box lease renewal
  while the runtime works, permission-mode changes, the model account a
  response that met its usage limit spent, and the consumers of recorded
  facts.
"""

from __future__ import annotations

from astrabox.observability.startup import startup_stage

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.time_utils import parse_iso
from astrabox.core.model import SessionState
from astrabox.core.service.orchestrator.engine.runtime import (
    RUNTIME_PROTOCOL_INCOMPATIBLE,
    ResponseEnded,
    RuntimeClient,
    RuntimeInput,
    RuntimeModelSwitchRestartRequired,
)
from astrabox.core.service.orchestrator.runtime.environment_ownership import (
    require_environment_ownership,
)
from astrabox.core.service.orchestrator.session_lifecycle.startup import (
    record_runtime_observation,
    runtime_engine_capabilities,
)
from astrabox.core.service.orchestrator.session_runtime.host import (
    ConnectedRuntime,
    RuntimeAttachRefused,
    RuntimeEnded,
    RuntimeGone,
    RuntimeNotReady,
    RuntimeStartFailed,
)
from astrabox.core.service.orchestrator.session_runtime.reader import InputPreparationRefused, ReaderHooks
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.provider import get_persistence
from astrabox.persistence.repository.session_runtime_repository import (
    FactBatch,
    ResponseEnd,
    SessionRuntimeRepository,
)
from astrabox.seams.admission import (
    ADMISSION_KIND_TURN,
    AdmissionRequest,
    enforce_turn_admission,
)
from astrabox.seams.runtime_preparation import (
    TURN_PREPARATION_FAILED,
    TURN_PREPARATION_USER_ACTION_REQUIRED,
    PreparationUserActionRequired,
    RuntimeMaterials,
    TurnPreparationContext,
    prepares_turns,
    runtime_preparation_provider,
    validated_user_action,
)
from astrabox.seams.sandbox import sandbox_for_name
from astrabox.seams.usage_metering import (
    USAGE_KIND_LLM_USAGE,
    UsageEvent,
    build_usage_event_id,
    emit_usage_event,
    is_usage_metering_enabled,
    utc_now_iso,
)

logger = get_logger(__name__)

_LLM_USAGE_COMPONENT_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "reasoning_tokens",
)


def _finite_non_negative(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")) or number < 0.0:
        return None
    return number


def summarize_llm_usage(usage: Any) -> tuple[float, dict[str, Any]]:
    """Extract a normalized token quantity and metadata from a response usage dict."""
    if not isinstance(usage, dict):
        return 0.0, {"usage_reported": False}
    meta: dict[str, Any] = {"usage_reported": True}
    for key in (*_LLM_USAGE_COMPONENT_KEYS, "total_tokens", "api_calls", "total_cost_usd"):
        number = _finite_non_negative(usage.get(key))
        if number is not None:
            meta[key] = usage[key]
    total_tokens = _finite_non_negative(usage.get("total_tokens"))
    if total_tokens is not None:
        quantity = total_tokens
    else:
        quantity = sum(
            number
            for key in _LLM_USAGE_COMPONENT_KEYS
            if (number := _finite_non_negative(usage.get(key))) is not None
        )
    meta["raw_usage"] = dict(usage)
    return quantity, meta

#: Runtime statuses during which a response runs.
_RESPONDING = frozenset({"working", "waiting"})

#: How long the deployment's preparation may take before an input is refused.
PREPARATION_TIMEOUT_S = 30.0

FactConsumer = Callable[[str, FactBatch], Awaitable[None]]


def conversation_ended(session: dict[str, Any]) -> bool:
    """Whether a Session takes no more input: archived, terminated or deleted.

    Inputs sent to such a Session fail with ``CONVERSATION_ENDED``; a caller
    that routes new input to a Session asks this before choosing it.
    """
    return bool(session.get("archived_at")) or session.get("state") in (
        SessionState.TERMINATED.value, SessionState.DELETED.value,
    )


def recorded_failure(session: dict[str, Any] | None) -> dict[str, Any] | None:
    """The error the session last recorded, as ``{code, message}``, when it has a registered code."""
    if session is None:
        return None
    code = str(session.get("last_error_code") or "").strip()
    if not code:
        return None
    return {"code": code, "message": str(session.get("last_error") or "")}


#: What the inputs of a failed start get when the session's last error has no code.
_START_FAILED = {
    "code": "RUNTIME_START_FAILED",
    "message": "the conversation's runtime could not be started; send the message again to retry",
}


def _attach_is_current(session: dict[str, Any], sandbox_id: str) -> bool:
    """Whether an attach made outside the runtime lock still describes the conversation."""
    return (
        not conversation_ended(session)
        and session.get("state") == SessionState.READY.value
        and session.get("recovery_reason") != RUNTIME_PROTOCOL_INCOMPATIBLE
        and not session.get("sandbox_parked_at")
        and (not sandbox_id or str(session.get("sandbox_id") or "") == sandbox_id)
    )


class PlatformRuntimeConnector:
    def __init__(
        self,
        *,
        sessions: SessionRepository,
        facts: SessionRuntimeRepository,
        runtime_ensure: Any,
        runtime_manager: Any,
        replace: Callable[[str], Awaitable[None]],
    ) -> None:
        self._sessions = sessions
        self._facts = facts
        self._ensure = runtime_ensure
        self._runtime_manager = runtime_manager
        self._replace = replace

    async def connect(self, session_id: str) -> ConnectedRuntime:
        """Attach the session's runtime for its reader.

        Accepting an input takes the runtime lock, and an attach can wait
        minutes for a box or its engine, so the lock is held only to decide
        and to wake a parked box, and again to publish the attach. In between
        the conversation may be archived, ended or parked, or its box replaced;
        an attach that does not match the conversation by then is evicted, and
        the reader does not receive it. The engine's optional init snapshot is
        read by the connection's ``observe``, beside the reader, so neither the
        lock nor the first input waits for it.
        """
        coordination = get_persistence().coordination
        async with coordination.runtime_lock(session_id):
            session = await self._attachable(session_id)
            if (
                str(session.get("session_kind") or "") == "agent_chat"
                and not session.get("sandbox_parked_at")
            ):
                sandbox_id = str(session.get("sandbox_id") or "").strip()
                get_runtime = getattr(self._runtime_manager, "get_runtime", None)
                local_runtime = (
                    get_runtime(session_id, sandbox_id=sandbox_id)
                    if sandbox_id and callable(get_runtime)
                    else None
                )
                if local_runtime is not None:
                    require_environment_ownership(session)
                    local_client = local_runtime.engine_client
                    attached_sandbox = str(local_runtime.sandbox_id or "")
                    if isinstance(local_client, RuntimeClient) and _attach_is_current(
                        session, attached_sandbox
                    ):
                        runtime_engine_capabilities(session_id, local_runtime)
                        generation = session.get("sandbox_generation")

                        async def observe_local() -> None:
                            await record_runtime_observation(
                                self._sessions,
                                session_id,
                                local_runtime,
                                sandbox_generation=generation,
                            )

                        return ConnectedRuntime(
                            client=local_client,
                            sandbox_id=attached_sandbox or sandbox_id,
                            sandbox_handle=local_runtime.sandbox,
                            runtime_identity=dict(local_runtime.runtime_identity or {}),
                            engine_kind=str(local_runtime.engine_kind),
                            refresh=local_runtime.prepare_engine_input,
                            observe=observe_local,
                            session_prepared_at=getattr(
                                local_runtime, "session_prepared_at", None
                            ),
                            session_prepared_generation=getattr(
                                local_runtime, "session_prepared_generation", None
                            ),
                            session=dict(session),
                        )
        with startup_stage(session_id, "reader_ensure_runtime"):
            result = await self._ensure.ensure_runtime(session)
            runtime = result.runtime
            if runtime is None:
                if result.sandbox_gone:
                    raise RuntimeGone(session_id, reason="sandbox_lost")
                if result.delivery_changed:
                    raise RuntimeGone(session_id, reason="model_delivery_changed")
                if result.protocol_incompatible:
                    raise RuntimeGone(session_id, reason="runner_protocol_incompatible")
                if result.refusal is not None:
                    raise RuntimeAttachRefused(session_id, failure=result.refusal)
                raise RuntimeError(result.error_text or f"session {session_id} runtime could not be attached")
        client = runtime.engine_client
        if not isinstance(client, RuntimeClient):
            raise TypeError(f"the {runtime.engine_kind} adapter does not serve the runtime contract")
        async with coordination.runtime_lock(session_id):
            current = await self._sessions.get_session(session_id)
            attached = str(runtime.sandbox_id or "")
            if current is None or not _attach_is_current(current, attached):
                await self._runtime_manager.evict_runtime_if_current(session_id, runtime)
                if current is None or conversation_ended(current):
                    raise RuntimeEnded(session_id, failure=recorded_failure(current))
                raise RuntimeNotReady(session_id)
            runtime_engine_capabilities(session_id, runtime)
        generation = current.get("sandbox_generation")

        async def observe() -> None:
            await record_runtime_observation(
                self._sessions, session_id, runtime, sandbox_generation=generation,
            )

        return ConnectedRuntime(
            client=client,
            sandbox_id=attached or str(current.get("sandbox_id") or ""),
            sandbox_handle=runtime.sandbox,
            runtime_identity=dict(runtime.runtime_identity or {}),
            engine_kind=str(runtime.engine_kind),
            refresh=runtime.prepare_engine_input,
            observe=observe,
            session_prepared_at=getattr(runtime, "session_prepared_at", None),
            session_prepared_generation=getattr(
                runtime, "session_prepared_generation", None
            ),
            session=dict(current),
        )

    async def _attachable(self, session_id: str) -> dict[str, Any]:
        """The session as its runtime may be attached now, after waking a parked box for an input."""
        session = await self._sessions.get_session(session_id)
        if session is None or conversation_ended(session):
            raise RuntimeEnded(session_id, failure=recorded_failure(session))
        if session.get("state") != SessionState.READY.value:
            raise RuntimeNotReady(session_id)
        if session.get("recovery_reason") == RUNTIME_PROTOCOL_INCOMPATIBLE:
            raise RuntimeNotReady(session_id)
        if session.get("recovery_reason") == "model_changed":
            raise RuntimeGone(session_id, reason="model_changed")
        if not session.get("sandbox_id"):
            if session.get("runtime_unavailable"):
                raise RuntimeGone(session_id, reason="sandbox_lost")
            raise RuntimeNotReady(session_id)
        if session.get("sandbox_parked_at"):
            # A parked box wakes for an input and for nothing else.
            if not await self._facts.undelivered_inputs(session_id):
                raise RuntimeNotReady(session_id)
            try:
                await self._runtime_manager.wake_parked_session(session)
            except APIError as exc:
                if exc.code != "SANDBOX_UNREACHABLE":
                    raise
                # The control plane is still pausing or restoring the box. The
                # input stays waiting, so the host's sweep starts this reader
                # again and the next attempt wakes the same box.
                logger.info("session %s parked box not wakeable yet: %s", session_id, exc.message)
                raise RuntimeNotReady(session_id) from exc
            session = await self._sessions.get_session(session_id)
            if session is None:
                raise RuntimeNotReady(session_id)
        return session

    async def replace(self, session_id: str) -> None:
        """Start a replacement runtime for the waiting inputs, unless a start already failed for them.

        Inputs accepted before the last failed start get no second attempt:
        the user-action refusal when that start waits on the user, otherwise
        :class:`RuntimeStartFailed`. A newer input starts another.
        """
        session = await self._sessions.get_session(session_id) or {}
        failed_at = session.get("runtime_start_failed_at")
        if failed_at:
            waiting = await self._facts.undelivered_inputs(session_id)
            if waiting and all(parse_iso(str(row["created_at"])) <= parse_iso(str(failed_at)) for row in waiting):
                action = validated_user_action(session.get("startup_user_action"))
                if action is not None:
                    raise APIError(
                        code=TURN_PREPARATION_USER_ACTION_REQUIRED, status_code=409,
                        message=action["message"],
                        evidence={"reason": "user_action_required", "user_action": action, "session_id": session_id},
                    )
                raise RuntimeStartFailed(
                    session_id, failure=recorded_failure(session) or dict(_START_FAILED)
                )
        await self._replace(session_id)

    async def release(self, session_id: str) -> None:
        # The client was this process's only reason to hold the runtime; the
        # box and the engine in it are untouched.
        await self._runtime_manager.evict_runtime(session_id)

    async def sessions_needing_readers(self) -> list[str]:
        return await self._facts.sessions_needing_readers()


def committed_facts(consumers: list[FactConsumer]) -> Callable[[str, FactBatch], Awaitable[None]]:
    """Run every consumer of recorded facts for one batch; one failing consumer does not stop the rest."""

    async def run(session_id: str, batch: FactBatch) -> None:
        for consumer in consumers:
            try:
                await consumer(session_id, batch)
            except Exception:
                logger.exception("session %s fact consumer %r failed", session_id, consumer)

    return run


def reader_hooks(
    *,
    sessions: SessionRepository,
    runtime_manager: Any,
    realign_live_sandbox_owners: Callable[[str], Awaitable[object]],
    committed: Callable[[str, FactBatch], Awaitable[None]],
    deliver_attachments: Callable[[dict[str, Any], RuntimeInput], Awaitable[RuntimeInput]],
) -> Callable[[str, ConnectedRuntime], ReaderHooks]:
    def build(session_id: str, connected: ConnectedRuntime) -> ReaderHooks:
        #: The runtime's status as the reader last reported it.
        reported: list[str | None] = [None]

        async def _session_snapshot() -> dict[str, Any] | None:
            if isinstance(connected.session, dict):
                return connected.session
            return await sessions.get_session(session_id)

        async def prepare(item: RuntimeInput) -> RuntimeInput:
            session = await _session_snapshot()
            if session is None:
                raise InputPreparationRefused({"code": "SESSION_NOT_FOUND", "message": "session not found"})
            try:
                await enforce_turn_admission(
                    AdmissionRequest(
                        kind=ADMISSION_KIND_TURN,
                        user_id=str(session.get("user_id") or ""),
                        session_id=session_id,
                        agent_id=str(session.get("agent_id") or "").strip() or None,
                        metadata={
                            "input_id": item.input_id,
                            "sandbox_id": connected.sandbox_id,
                            "org_id": session.get("org_id"),
                        },
                    )
                )
            except APIError as exc:
                failure: dict[str, Any] = {
                    "code": exc.code,
                    "message": exc.message,
                    "status_code": exc.status_code,
                }
                if getattr(exc, "data", None):
                    failure["data"] = dict(exc.data)
                raise InputPreparationRefused(failure) from exc
            item = await deliver_attachments(session, item)
            await prepare_input(session, connected, item)
            if connected.refresh is not None:
                try:
                    # An input that arrives while a response runs queues
                    # behind it, and the running response keeps its model
                    # account; only an idle runtime's input may change it.
                    await connected.refresh(choose_account=reported[0] not in _RESPONDING)
                except APIError as exc:
                    # A credential the turn needs could not be obtained (a
                    # token endpoint that refuses, a model account to sign in
                    # to again): this input fails with that reason, and the
                    # conversation stays usable for the next one.
                    failure: dict[str, Any] = {
                        "code": exc.code, "message": exc.message, "status_code": exc.status_code,
                    }
                    if exc.evidence:
                        failure["evidence"] = exc.evidence
                    raise InputPreparationRefused(failure) from exc
            expiry = session.get("expires_at")
            if (
                expiry
                and str(session.get("sandbox_id") or "") == connected.sandbox_id
                and parse_iso(str(expiry)) <= datetime.now(timezone.utc)
            ):
                # A connected box can outlive its stored lease projection.
                # Reuse lifecycle realignment without renewing a healthy lease.
                try:
                    await realign_live_sandbox_owners(connected.sandbox_id)
                except Exception:
                    logger.exception("live lease realignment failed session=%s", session_id)
            return item

        recorded_key: list[str | None] = [
            str((connected.session or {}).get("engine_session_key") or "").strip() or None
        ]

        async def on_commit(batch: FactBatch) -> None:
            # The runtime names its own conversation once it has one; a
            # replacement resumes that conversation by this key, so it is kept
            # with the session as soon as the runtime reports it.
            key = connected.client.engine_session_key
            if key and key != recorded_key[0]:
                await sessions.compare_and_update_session(
                    session_id,
                    expected={"engine_session_key": {"$ne": key}},
                    updates={"engine_session_key": key},
                    touch_updated_at=False,
                )
                recorded_key[0] = key
            await committed(session_id, batch)
            if is_usage_metering_enabled() and any(
                isinstance(fact, ResponseEnd) for fact in batch.facts
            ):
                session = await _session_snapshot()
                user_id = str((session or {}).get("user_id") or "")
                org_id = str((session or {}).get("org_id") or "").strip() or None
                agent_id = str((session or {}).get("agent_id") or "").strip() or None
                model_name = str((session or {}).get("model_name") or "").strip() or None
                for fact in batch.facts:
                    if not isinstance(fact, ResponseEnd):
                        continue
                    quantity, usage_meta = summarize_llm_usage(fact.usage)
                    await emit_usage_event(
                        UsageEvent(
                            event_id=build_usage_event_id(
                                USAGE_KIND_LLM_USAGE,
                                "response_ended",
                                session_id,
                                fact.response_id,
                            ),
                            occurred_at=utc_now_iso(),
                            user_id=user_id,
                            org_id=org_id,
                            session_id=session_id,
                            sandbox_id=connected.sandbox_id or None,
                            agent_id=agent_id,
                            kind=USAGE_KIND_LLM_USAGE,
                            quantity=quantity,
                            unit="tokens",
                            metadata={
                                "response_id": fact.response_id,
                                "outcome": fact.outcome,
                                "native_reason": fact.native_reason,
                                "engine_kind": connected.engine_kind,
                                "model_name": model_name,
                                "model_account_id": str((session or {}).get("model_account_id") or "").strip() or None,
                                **usage_meta,
                            },
                        )
                    )

        async def status(value: str) -> None:
            reported[0] = value
            # The reader repeats the status while it holds, so a response of
            # any length keeps its box; the renewal reaches the backend only
            # once the lease is inside its renewal threshold. Background work
            # runs in the box too, so it keeps the lease as a response does.
            if value in ("working", "waiting", "background"):
                await runtime_manager.maybe_renew_lease_on_activity(session_id)
                # An access token the platform obtains can expire within one
                # response; the box gets the renewed one while it works.
                due = getattr(connected.refresh, "due", None)
                if connected.refresh is not None and callable(due) and due():
                    try:
                        await connected.refresh()
                    except Exception:
                        logger.exception("credential renewal failed session=%s", session_id)

        async def permission_mode() -> None:
            runtime = runtime_manager.get_runtime(session_id)
            if runtime is not None and getattr(runtime, "permission_mode_verified", False):
                setattr(runtime, "permission_mode_verified", False)
                return
            session = await sessions.get_session(session_id)
            mode = str((session or {}).get("permission_mode") or "").strip()
            setter = getattr(connected.client, "set_permission_mode", None)
            if mode and callable(setter):
                await setter(mode)

        initial_model = str((connected.session or {}).get("model_name") or "").strip() or None
        applied_model: list[str | None] = [initial_model]
        from astrabox.core.service.model_accounts.byok import model_endpoint_key

        applied_endpoint_key: list[tuple[str, str | None]] = [
            model_endpoint_key(initial_model)
        ]

        async def model() -> None:
            session = await sessions.get_session(session_id)
            target = str((session or {}).get("model_name") or "").strip()
            if not target or target == applied_model[0]:
                return
            target_endpoint_key = model_endpoint_key(target)
            if target_endpoint_key != applied_endpoint_key[0]:
                await sessions.update_session(
                    session_id,
                    {"runtime_unavailable": True, "recovery_reason": "model_changed"},
                    touch_updated_at=False,
                )
                raise RuntimeModelSwitchRestartRequired(
                    f"switching model endpoint from {applied_endpoint_key[0]!r} "
                    f"to {target_endpoint_key!r} requires a runtime restart"
                )
            setter = getattr(connected.client, "set_model", None)
            if not callable(setter):
                raise RuntimeModelSwitchRestartRequired(
                    f"the {connected.engine_kind} runtime does not support live set_model"
                )
            await setter(target)
            applied_model[0] = target
            applied_endpoint_key[0] = target_endpoint_key

        async def usage_limited(ended: ResponseEnded) -> ResponseEnded:
            # The session names the model account its sandbox spends, which a
            # running response never changes; a session on a model endpoint
            # paid by the deployment names none, and its ending is recorded
            # as the runtime reported it.
            session = await _session_snapshot()
            account_id = str((session or {}).get("model_account_id") or "").strip()
            if not account_id:
                return ended
            from astrabox.core.service.model_accounts.service import get_model_account_service

            reading = await get_model_account_service().record_usage_limit(account_id)
            return dataclasses.replace(ended, error={**(ended.error or {}), **reading})

        return ReaderHooks(
            prepare=prepare,
            committed=on_commit,
            status=status,
            permission_mode=permission_mode,
            usage_limited=usage_limited,
            model=model,
        )

    return build


async def prepare_input(session: dict[str, Any], connected: ConnectedRuntime, item: RuntimeInput) -> None:
    """Run the deployment's turn preparation for one engine write, and deliver its files.

    Refuses the input (:class:`InputPreparationRefused`) when the deployment
    cannot prepare it; a person-actionable refusal carries the provider's
    validated message and URL.
    """
    provider = runtime_preparation_provider()
    if provider is None or not prepares_turns(provider):
        return
    context = TurnPreparationContext(
        sandbox_backend=str(session.get("sandbox_backend") or "").strip().lower(),
        sandbox_id=connected.sandbox_id,
        session_id=str(session["session_id"]),
        principal_id=str(session.get("user_id") or ""),
        turn_id=item.input_id,
        engine_kind=connected.engine_kind,
        dispatch_attempt_id=item.input_id,
        runtime_identity=connected.runtime_identity,
        sandbox_handle=connected.sandbox_handle,
        session_prepared_at=connected.session_prepared_at,
        session_prepared_generation=connected.session_prepared_generation,
    )
    try:
        backend = sandbox_for_name(context.sandbox_backend)
        if not bool(getattr(backend, "sandbox_is_profile_exclusive", False)):
            raise ValueError("turn preparation requires a profile-exclusive sandbox")
        with startup_stage(context.session_id, "prepare_turn"):
            await asyncio.wait_for(
                _prepare_and_deliver(provider, context),
                timeout=PREPARATION_TIMEOUT_S,
            )
    except asyncio.CancelledError:
        raise
    except PreparationUserActionRequired as exc:
        action = validated_user_action(
            {
                "message": getattr(exc, "message", None),
                "status": getattr(exc, "status", "user_action_required"),
                "url": getattr(exc, "url", None),
            }
        )
        if action is not None:
            raise InputPreparationRefused(
                {"code": TURN_PREPARATION_USER_ACTION_REQUIRED, "message": action["message"], "user_action": action}
            ) from None
        raise InputPreparationRefused(_failure()) from None
    except Exception:
        # Provider errors can carry secrets; the person sees the code only.
        logger.exception("turn preparation failed session=%s input=%s", context.session_id, item.input_id)
        raise InputPreparationRefused(_failure()) from None


def _failure() -> dict[str, Any]:
    return {"code": TURN_PREPARATION_FAILED, "message": "sandbox turn preparation failed"}


async def _prepare_and_deliver(provider: Any, context: TurnPreparationContext) -> None:
    from astrabox.core.service.orchestrator.runtime.preparation import deliver_runtime_files

    materials = await provider.prepare_turn(context=context)
    if not isinstance(materials, RuntimeMaterials) or materials.environment:
        raise ValueError("turn preparation returns files only")
    if materials.files:
        if context.sandbox_handle is None:
            raise ValueError("turn materials require the live sandbox")
        await deliver_runtime_files(
            context.sandbox_handle,
            runtime_identity=context.runtime_identity,
            session_id=context.session_id,
            sandbox_id=context.sandbox_id,
            files=materials.files,
        )
