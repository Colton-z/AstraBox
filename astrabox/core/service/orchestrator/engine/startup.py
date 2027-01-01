"""Platform-owned runtime startup orchestration.

An engine declares the box it needs and activates its vendor protocol. The
platform alone decides whether to claim or create, prepares the workspace and
credentials, records cleanup ownership, and replenishes prepared capacity.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from astrabox.core.service.orchestrator.runtime.models import SessionRuntime

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.core.service.orchestrator.agent.prepared_boxes import (
    PLACEMENT_CONVERSATION_BOX,
    discard_prepared_box,
)
from astrabox.core.service.orchestrator.agent.prepared_slots import (
    bind_claimed_platform_mcp_binding,
    clear_claimed_slot,
    discard_prepared_slot,
)
from astrabox.core.service.orchestrator.engine.base import (
    EngineAdapter,
    EngineStartupContext,
    EngineStartupMaterialRequest,
    RuntimeStateSaveRequired,
)
from astrabox.core.service.orchestrator.engine.provisioning import (
    CREDENTIAL_VAULT_BINDINGS,
    ENVIRONMENT_CREDENTIAL_IDS,
    ENVIRONMENT_PLACEHOLDER_CONTEXT,
    credential_delivery_record,
    engine_service_credential,
    ProvisionedEngineSandbox,
    connect_engine_sandbox,
    plan_conversation_identity,
    prepare_platform_workspace,
    provision_engine_sandbox,
    resolve_model_credential_delivery,
    resolve_session_environment_credentials,
    session_credential_refresher,
    session_model_access,
    write_engine_env_file,
)
from astrabox.core.service.orchestrator.runtime.mcp_credentials import (
    resolve_mcp_credential_plan,
)
from astrabox.core.service.orchestrator.runtime.mcp_servers import (
    make_mcp_deployment_id,
    sandbox_mcp_egress_hosts,
    with_owner_personal_mcp_servers,
)
from astrabox.core.service.orchestrator.runtime.preparation import prepare_session_runtime_context
from astrabox.core.service.orchestrator.runtime.pty_terminal import resolve_sandbox_endpoint
from astrabox.seams.egress_credentials import SandboxEgressCredentialPlan
from astrabox.secrets import SecretProvider


#: What a box's credential delivery leaves in its runtime identity.
_BOX_DELIVERY_KEYS = (ENVIRONMENT_PLACEHOLDER_CONTEXT, ENVIRONMENT_CREDENTIAL_IDS, CREDENTIAL_VAULT_BINDINGS)


async def _with_assistant_box_delivery(
    identity: dict[str, Any], workspace_plan: Any, sandbox_id: str,
) -> dict[str, Any]:
    """``identity`` with the credential delivery its Assistant's box already holds.

    An Assistant's credentials belong to its one box, which all its Sessions
    share: a Session attaching to it composes them under the placeholder
    context the box's processes were started with, recorded with the box's
    identity, rather than as a box that received none.
    """

    from astrabox.persistence.repository.assistant_workspace_repository import (
        AssistantWorkspaceRepository,
    )

    row = await AssistantWorkspaceRepository().get_workspace(
        str(getattr(workspace_plan, "assistant_id", "") or "")
    )
    stored = (row or {}).get("runtime_identity")
    if not isinstance(stored, dict) or str(stored.get("sandbox_id") or "") != sandbox_id:
        return identity
    return {
        **identity,
        **{key: stored[key] for key in _BOX_DELIVERY_KEYS if key in stored and key not in identity},
    }


async def _report_progress(callback: Any, stage: str) -> None:
    if callback is None:
        return
    with contextlib.suppress(Exception):
        await callback(stage)


async def _activate_with_native_state_custody(
    adapter: EngineAdapter, context: EngineStartupContext,
) -> SessionRuntime:
    """Name a native profile's allocation before its first writer starts."""
    target = context.runtime_state_store or {}
    if target.get("owner", {}).get("subject_kind") != "assistant":
        return await adapter.activate_runtime(context)
    from astrabox.core.service.orchestrator.session_lifecycle.ownership import current_recovery

    ownership = current_recovery(context.session_id)
    if ownership is None:
        raise APIError(code="AGENT_RUNTIME_ERROR", message="native profile startup requires allocation ownership", status_code=500)
    source = await ownership.require_current()
    allocation = source.get("startup_allocation") or {}
    if allocation.get("sandbox_id") != context.sandbox_id or allocation.get("scope") != "sandbox":
        raise ownership.lost()
    record = {
        "allocation": allocation, "sandbox_generation": ownership.sandbox_generation,
        "assignment_id": ownership.assignment_id, "recovery_owner": ownership.owner,
        "native_state_save_required": True, "runtime_identity": context.runtime_identity,
    }
    await ownership.repository.retain_startup_allocation(context.session_id, record)
    await ownership.require_current()
    try:
        runtime = await adapter.activate_runtime(context)
    except RuntimeStateSaveRequired:
        raise
    except BaseException:
        # The adapter confirmed its failure barrier, or no native writer began.
        await ownership.repository.clear_retained_startup_allocation(context.session_id, record)
        raise
    await ownership.repository.clear_retained_startup_allocation(context.session_id, record)
    return runtime


def _workspace_capability_scope(workspace_plan: Any, user_id: str | None) -> Any:
    """Resolve the platform workspace policy before entering an engine."""

    from astrabox.core.service.orchestrator.workspace import workspace_from_subject_kind

    workspace = workspace_from_subject_kind(
        workspace_plan.subject_kind,
        user_id=user_id,
        agent_id=workspace_plan.agent_id,
        assistant_id=workspace_plan.assistant_id,
        engine_kind=workspace_plan.engine_kind,
    )
    return workspace.capability_scope()


def _startup_material_request(
    adapter: EngineAdapter,
    *,
    template: Any,
    model_access: Any,
    deployment_settings: Any,
) -> EngineStartupMaterialRequest:
    request = adapter.startup_material_request(
        template=template,
        model_access=model_access,
        deployment_settings=deployment_settings,
    )
    if not isinstance(request, EngineStartupMaterialRequest):
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message=(
                f"engine {adapter.engine_kind!r} returned an invalid startup material declaration"
            ),
            status_code=500,
        )
    normalized = tuple(str(name or "").strip() for name in request.secret_names)
    if request.runtime_state_scope not in {"workspace", "session"}:
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message=f"engine {adapter.engine_kind!r} declared an invalid native state scope",
            status_code=500,
        )
    if any(not name for name in normalized) or len(set(normalized)) != len(normalized):
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message=(
                f"engine {adapter.engine_kind!r} declared empty or duplicate platform secret names"
            ),
            status_code=500,
        )
    return EngineStartupMaterialRequest(
        transcript_store=bool(request.transcript_store),
        runtime_state_store=bool(request.runtime_state_store),
        runtime_state_scope=request.runtime_state_scope,
        sandbox_death_notice=bool(request.sandbox_death_notice),
        secret_names=normalized,
    )


def _runtime_state_target(
    request: EngineStartupMaterialRequest,
    *,
    session_id: str,
    sandbox_id: str,
    workspace_plan: Any,
    user_id: str | None,
    deployment_settings: Any,
) -> dict[str, Any] | None:
    """Bind database custody to the declared native profile's platform owner."""
    if not request.runtime_state_store:
        return None
    from dataclasses import asdict

    from astrabox.api.routes.transcript import CAPABILITY_PATH_PREFIX
    from astrabox.core.service.orchestrator.transcript_capability import (
        mint_runtime_state_capability_token,
    )
    from astrabox.core.service.orchestrator.workspace import workspace_from_subject_kind
    from astrabox.persistence.repository.runtime_state_snapshot_repository import (
        RuntimeStateOwner,
    )

    if request.runtime_state_scope == "session":
        owner = RuntimeStateOwner(
            user_id=str(user_id or ""), subject_kind="session",
            subject_id=session_id, engine_kind=str(workspace_plan.engine_kind),
        )
    else:
        workspace = workspace_from_subject_kind(
            workspace_plan.subject_kind,
            user_id=user_id,
            agent_id=workspace_plan.agent_id,
            assistant_id=workspace_plan.assistant_id,
            engine_kind=workspace_plan.engine_kind,
        )
        ref = workspace.ref
        owner = RuntimeStateOwner(
            user_id=str(ref.user_id or user_id or ""),
            subject_kind=ref.kind,
            subject_id=str(ref.assistant_id or ref.agent_id or ""),
            engine_kind=str(workspace_plan.engine_kind),
        )
    base = str(deployment_settings.mcp_proxy_base_url or "").strip().rstrip("/")
    if not base:
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message="native runtime state requires a sandbox-reachable backend URL",
            status_code=500,
        )
    token = mint_runtime_state_capability_token(owner.canonical_key())
    target: dict[str, Any] = {
        "base_url": f"{base}{CAPABILITY_PATH_PREFIX}/{token}/api/v1/runtime-state",
        "owner": asdict(owner),
    }
    if owner.subject_kind == "assistant":
        from astrabox.core.service.orchestrator.session_lifecycle.ownership import current_recovery

        ownership = current_recovery(session_id)
        if ownership is not None and ownership.owner and ownership.sandbox_generation:
            target["initialization"] = {
                "session_id": session_id,
                "recovery_owner": ownership.owner,
                "sandbox_generation": ownership.sandbox_generation,
                "sandbox_id": sandbox_id,
            }
    return target


def _resolve_declared_secrets(
    adapter: EngineAdapter,
    request: EngineStartupMaterialRequest,
) -> dict[str, str]:
    resolved: dict[str, str] = {}
    for name in request.secret_names:
        value = str(SecretProvider.get_secret(name) or "")
        if not value.strip():
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message=(
                    f"engine {adapter.engine_kind!r} requires unresolved platform secret {name!r}"
                ),
                status_code=500,
            )
        resolved[name] = value
    return resolved


async def _resolve_owner_secrets(adapter: EngineAdapter, workspace_plan: Any) -> dict[str, str]:
    """The credentials an Assistant's runtime is started with, as the adapter declares them.

    Each is the owner's own value, or the deployment's shared one
    (``deployment_secret``) when the owner set none. Every declared key must
    resolve: a runtime started without one could only fail somewhere further
    in, so the start is refused here with the key that is missing.
    """

    surface = adapter.capabilities.assistant
    if surface is None or not surface.owner_secrets:
        return {}
    if str(getattr(workspace_plan, "subject_kind", "") or "") != "assistant_runtime":
        return {}
    from astrabox.core.service.orchestrator.assistant.assistant_secrets import (
        AssistantOwnerSecrets,
    )

    assistant_id = str(getattr(workspace_plan, "assistant_id", "") or "").strip()
    keys = tuple(secret.key for secret in surface.owner_secrets)
    values = await AssistantOwnerSecrets().read(assistant_id, keys)
    for secret in surface.owner_secrets:
        if not str(values.get(secret.key) or "").strip() and secret.deployment_secret:
            shared = str(SecretProvider.get_secret(secret.deployment_secret) or "").strip()
            if shared:
                values[secret.key] = shared
    missing = [
        secret.key for secret in surface.owner_secrets
        if secret.required and not str(values.get(secret.key) or "").strip()
    ]
    if missing:
        labels = ", ".join(
            secret.label for secret in surface.owner_secrets if secret.key in missing
        )
        raise owner_secret_action(
            "owner_secret_required",
            f"Set {labels} in this Assistant's settings to start it.",
            keys=missing,
        )
    return values


def owner_secret_action(status: str, message: str, *, keys: list[str]) -> APIError:
    """A start only the Assistant's owner can unblock, by setting a credential.

    Raised as the platform's user-action refusal, so the starting Session
    records the action and the Assistant's read shows it to the owner.
    """

    from astrabox.seams.runtime_preparation import TURN_PREPARATION_USER_ACTION_REQUIRED

    return APIError(
        code=TURN_PREPARATION_USER_ACTION_REQUIRED,
        message=message,
        status_code=409,
        evidence={
            "reason": status,
            "user_action": {"status": status, "message": message, "url": None},
            "keys": keys,
        },
    )


def _platform_access_targets(
    request: EngineStartupMaterialRequest,
    *,
    session_id: str,
    sandbox_id: str,
    deployment_settings: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not request.transcript_store and not request.sandbox_death_notice:
        return None, None

    from astrabox.api.routes.transcript import (
        CAPABILITY_PATH_PREFIX,
        transcript_capability_required,
    )
    from astrabox.core.service.orchestrator.transcript_capability import (
        mint_sandbox_box_capability_token,
        mint_transcript_capability_token,
    )

    base = str(getattr(deployment_settings, "mcp_proxy_base_url", "") or "").strip().rstrip("/")
    if not base:
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message=(
                "an engine requested platform transcript access but no "
                "sandbox-reachable backend base url is configured"
            ),
            status_code=500,
        )

    store = None
    if request.transcript_store:
        store_base = base
        if transcript_capability_required():
            store_base = (
                f"{base}{CAPABILITY_PATH_PREFIX}/{mint_transcript_capability_token(session_id)}"
            )
        store = {"base_url": store_base}

    death_notice = None
    if request.sandbox_death_notice:
        target_sandbox = str(sandbox_id or "").strip()
        if not target_sandbox:
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message="sandbox death notice requires a platform sandbox id",
                status_code=500,
            )
        token = mint_sandbox_box_capability_token(target_sandbox)
        death_notice = {
            "url": (
                f"{base}{CAPABILITY_PATH_PREFIX}/{token}"
                f"/api/v1/sandbox/{target_sandbox}/terminating"
            )
        }
    return store, death_notice


async def _publish_platform_mcp_binding(
    *,
    template: Any,
    workspace_plan: Any,
    runtime_identity: dict[str, Any] | None,
    sandbox_id: str,
    user_id: str | None,
) -> str | None:
    """Publish an Assistant workspace's platform-MCP route.

    This is orchestration state, so the platform writes it before the engine
    receives the route identifier. Agent conversations use their Session or
    prepared-slot binding paths and deliberately do not enter this branch.
    """

    if str(getattr(workspace_plan, "subject_kind", "") or "") != "assistant_runtime":
        return None
    effective_user_id = str(getattr(workspace_plan, "user_id", None) or user_id or "").strip()
    assistant_id = str(getattr(workspace_plan, "assistant_id", "") or "").strip()
    target_sandbox = str(sandbox_id or "").strip()
    identity = dict(runtime_identity or {})
    if not effective_user_id or not assistant_id or not target_sandbox:
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message="Assistant platform-MCP routing identity is incomplete",
            status_code=500,
        )
    deployment_id = make_mcp_deployment_id(
        scope_kind="assistant_workspace",
        owner_id=assistant_id,
        user_id=effective_user_id,
    )
    from astrabox.persistence.repository.platform_mcp_binding_repository import (
        PlatformMCPBindingRepository,
    )

    await PlatformMCPBindingRepository().upsert_binding(
        {
            "deployment_id": deployment_id,
            "scope_kind": "assistant_workspace",
            "template_name": str(getattr(template, "name", "") or "").strip(),
            "user_id": effective_user_id,
            "conversation_user_id": (
                str(getattr(workspace_plan, "user_id", None) or "").strip() or None
            ),
            "assistant_id": assistant_id,
            "sandbox_id": target_sandbox,
            "root_path": str(
                identity.get("file_root_source_dir") or identity.get("workspace_source_dir") or ""
            ).strip(),
            "source": "platform_runtime",
        }
    )
    return deployment_id


async def _discard_claimed_unit(
    template: Any,
    manifest: dict[str, Any],
    *,
    reason: str,
    runtime_manager: Any,
) -> None:
    agent_id = str(getattr(template, "agent_id", "") or "").strip()
    if str(manifest.get("placement") or "") == PLACEMENT_CONVERSATION_BOX:
        await discard_prepared_box(agent_id, manifest, reason=reason)
        return
    if str(manifest.get("placement") or "") == "shared_slot":
        await discard_prepared_slot(
            agent_id, manifest, reason=reason, runtime_manager=runtime_manager
        )
        return
    raise APIError(
        code="AGENT_PREWARM_CONFIG_INVALID",
        message=(
            "claimed prepared runtime has no platform-owned placement kind; "
            "it cannot be cleaned up safely"
        ),
        status_code=500,
    )


async def start_platform_runtime(
    platform: Any,
    adapter: EngineAdapter,
    *,
    session_id: str,
    assignment_id: str,
    template: Any,
    workspace_plan: Any,
    user_id: str | None,
    permission_mode: str | None,
    progress_callback: Any,
    callback_url: str | None,
    session: Mapping[str, Any] | None = None,
    model_access: Any | None = None,
    runtime_generation_checked: bool = False,
) -> Any:
    """Run the one platform startup line, then hand activation to an engine."""

    if model_access is None:
        model_access = await session_model_access(
            platform, template, session_id=session_id, user_id=user_id, session=session
        )
    material_request = _startup_material_request(
        adapter,
        template=template,
        model_access=model_access,
        deployment_settings=platform.deployment_settings,
    )
    platform_secrets = _resolve_declared_secrets(adapter, material_request)
    owner_secrets = await _resolve_owner_secrets(adapter, workspace_plan)
    request = adapter.sandbox_request(
        template=template,
        model_access=model_access,
    )
    await _report_progress(progress_callback, "provisioning_container")
    provisioned: ProvisionedEngineSandbox = await provision_engine_sandbox(
        platform,
        session_id=session_id,
        assignment_id=assignment_id,
        template=template,
        workspace_plan=workspace_plan,
        user_id=user_id,
        callback_url=callback_url,
        request=request,
        progress_callback=progress_callback,
        model_access=model_access,
        session=session,
        runtime_generation_checked=runtime_generation_checked,
    )
    prepared = provisioned.prepared_manifest
    runtime = None
    try:
        if prepared is not None:
            # The route must name the Session before a retained child is
            # released from its activation barrier and starts connecting.
            _, platform_mcp_deployment_id = await asyncio.gather(
                bind_claimed_platform_mcp_binding(
                    template,
                    prepared,
                    session_id=session_id,
                    user_id=user_id,
                ),
                _publish_platform_mcp_binding(
                    template=template,
                    workspace_plan=workspace_plan,
                    runtime_identity=provisioned.runtime_identity,
                    sandbox_id=provisioned.sandbox_id,
                    user_id=user_id,
                ),
            )
            await _report_progress(progress_callback, "starting_agent")
        else:
            await _report_progress(progress_callback, "starting_agent")
            platform_mcp_deployment_id = await _publish_platform_mcp_binding(
                template=template,
                workspace_plan=workspace_plan,
                runtime_identity=provisioned.runtime_identity,
                sandbox_id=provisioned.sandbox_id,
                user_id=user_id,
            )
        transcript_store, sandbox_death_notice = _platform_access_targets(
            material_request,
            session_id=session_id,
            sandbox_id=provisioned.sandbox_id,
            deployment_settings=platform.deployment_settings,
        )
        prepared_session = provisioned.prepared_session
        context_template = (
            prepared_session.template if prepared_session is not None else template
        )
        owner_user_id = (
            str((session or {}).get("user_id") or user_id or "").strip() or None
        )
        context_template = await with_owner_personal_mcp_servers(
            context_template, user_id=owner_user_id
        )
        context_prepared = (
            None
            if (prepared_session is not None and prepared_session.cleared_prepared_manifest)
            else prepared
        )
        context_session_env = (
            prepared_session.session_env if prepared_session is not None else None
        )
        context_runtime_env = (
            dict(prepared_session.runtime_env)
            if prepared_session is not None
            else dict(provisioned.runtime_env)
        )
        runtime_context = EngineStartupContext(
            session_id=session_id,
            template=context_template,
            workspace_plan=workspace_plan,
            sandbox=provisioned.sandbox,
            sandbox_id=provisioned.sandbox_id,
            cwd=provisioned.cwd,
            runtime_identity=provisioned.runtime_identity,
            model_access=model_access,
            model_credential=provisioned.model_credential,
            resume_session_key=provisioned.resume_session_key,
            runtime_env=context_runtime_env,
            prepare_engine_input=provisioned.prepare_engine_input,
            prepared_manifest=context_prepared,
            service_credential=engine_service_credential(
                request, provisioned.runtime_identity
            ),
            runner_endpoint=provisioned.runner_endpoint,
            runner_link=provisioned.runner_link,
            user_id=user_id,
            permission_mode=permission_mode,
            deployment_settings=platform.deployment_settings,
            capability_scope=_workspace_capability_scope(
                workspace_plan,
                user_id,
            ),
            transcript_store=transcript_store,
            runtime_state_store=_runtime_state_target(
                material_request,
                session_id=session_id,
                sandbox_id=provisioned.sandbox_id,
                workspace_plan=workspace_plan,
                user_id=user_id,
                deployment_settings=platform.deployment_settings,
            ),
            sandbox_death_notice=sandbox_death_notice,
            platform_secrets=platform_secrets,
            owner_secrets=owner_secrets,
            platform_mcp_deployment_id=platform_mcp_deployment_id,
            session_env=context_session_env,
            session_prepared_at=(
                prepared_session.prepared_at if prepared_session is not None else None
            ),
            session_prepared_generation=(
                prepared_session.prepared_generation
                if prepared_session is not None
                else None
            ),
            prepared_session_applied=prepared_session is not None,
        )
        runtime_context = await prepare_session_runtime_context(
            runtime_context,
            session=session,
        )
        runtime = await _activate_with_native_state_custody(adapter, runtime_context)
        if getattr(runtime, "expires_at", None) is None and provisioned.expires_at is not None:
            runtime.expires_at = provisioned.expires_at
        if getattr(runtime, "session_prepared_at", None) is None:
            runtime.session_prepared_at = runtime_context.session_prepared_at
        if getattr(runtime, "session_prepared_generation", None) is None:
            runtime.session_prepared_generation = (
                runtime_context.session_prepared_generation
            )
        if (
            prepared is not None
            and str(prepared.get("placement") or "").strip() != "conversation_box"
        ):
            await clear_claimed_slot(
                agent_id=str(getattr(template, "agent_id", "") or ""),
                slot_id=str(prepared.get("slot_id") or ""),
                prepared_manifest=prepared,
            )
    except BaseException as exc:
        if runtime is not None:
            close = getattr(getattr(runtime, "engine_client", None), "close", None)
            if callable(close):
                with contextlib.suppress(BaseException):
                    await close()
        elif provisioned.runner_link is not None:
            with contextlib.suppress(BaseException):
                await provisioned.runner_link.close()
        if prepared is not None:
            # A bad prepared unit is never retried as a cold start in this
            # request. Destroy exactly what was claimed and let the caller
            # report the failed startup; the client pool replenishes on its own.
            await _discard_claimed_unit(
                template,
                prepared,
                runtime_manager=platform,
                reason=f"activation failed: {type(exc).__name__}: {exc}",
            )
        raise

    return runtime


async def attach_platform_runtime(
    platform: Any,
    adapter: EngineAdapter,
    *,
    session_id: str,
    sandbox_id: str,
    template: Any,
    workspace_plan: Any,
    user_id: str | None,
    engine_session_key: str | None,
    permission_mode: str | None,
    runtime_identity: dict[str, Any] | None,
    attach_mode: str,
    session: Mapping[str, Any] | None = None,
) -> Any:
    """Rebuild one engine client after the platform re-adopts its placement.

    A reattach is not an engine-owned shortcut around startup. The platform
    reconnects and verifies the box, refreshes every protected credential,
    restores an isolated placement when one exists, prepares the workspace on
    the full path, and resolves the service endpoint. The engine receives the
    same prepared context as an ordinary activation and chooses only its
    vendor reconnect handshake.
    """

    if attach_mode not in {"full", "lightweight"}:
        raise APIError(
            code="ENGINE_ATTACH_MODE_INVALID",
            message=f"unsupported runtime attach_mode: {attach_mode!r}",
            status_code=500,
        )
    target_sandbox = str(sandbox_id or "").strip()
    if not target_sandbox:
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message="runtime attach requires an existing sandbox id",
            status_code=400,
        )

    user_id = str(workspace_plan.user_id or user_id or "").strip() or None
    # The box may be in the middle of a response, which keeps its model account.
    model_access = await session_model_access(
        platform, template, session_id=session_id, user_id=user_id, keep_account=True,
        session=session,
    )
    material_request = _startup_material_request(
        adapter,
        template=template,
        model_access=model_access,
        deployment_settings=platform.deployment_settings,
    )
    platform_secrets = _resolve_declared_secrets(adapter, material_request)
    owner_secrets = await _resolve_owner_secrets(adapter, workspace_plan)
    request = adapter.sandbox_request(template=template, model_access=model_access)
    def _accepts_session(fn: Any) -> bool:
        try:
            return any(
                p.kind is inspect.Parameter.VAR_KEYWORD or p.name == "session"
                for p in inspect.signature(fn).parameters.values()
            )
        except (TypeError, ValueError):
            return False

    backend_kw: dict[str, Any] = {"workspace_plan": workspace_plan}
    if session is not None and _accepts_session(platform.resolve_runtime_sandbox_backend):
        backend_kw["session"] = session
    persisted_backend = await platform.resolve_runtime_sandbox_backend(
        session_id,
        **backend_kw,
    )
    from astrabox.seams.sandbox import sandbox_for_name

    backend_adapter = sandbox_for_name(persisted_backend)
    identity = dict(runtime_identity or {})
    if request.plan_identity and not identity:
        identity = dict(
            plan_conversation_identity(
                workspace_plan=workspace_plan,
                template=template,
                session_id=session_id,
                user_id=user_id,
            )
            or {}
        )
    identity["sandbox_id"] = target_sandbox
    identity["session_id"] = session_id
    delivery_before: dict[str, Any] | None = None
    if str(getattr(workspace_plan, "subject_kind", "") or "") == "assistant_runtime":
        identity = await _with_assistant_box_delivery(identity, workspace_plan, target_sandbox)
        delivery_before = {key: identity.get(key) for key in _BOX_DELIVERY_KEYS if key in identity}
    cwd = (
        str(identity.get("workspace_dir") or "").strip()
        or str(request.cwd or "").strip()
        or str(getattr(workspace_plan, "cwd", "") or "").strip()
    )
    if not cwd:
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message=f"runtime attach for Session {session_id!r} has no workspace",
            status_code=500,
        )

    vault_enabled = bool(
        getattr(load_astrabox_settings(), "sandbox_credential_vault_enabled", False)
    )
    from astrabox.core.service.orchestrator.engine.provisioning import require_live_credential_delivery

    require_live_credential_delivery(
        runtime_identity=identity, sandbox_id=target_sandbox, vault_enabled=vault_enabled,
    )
    owner_user_id = (
        str((session or {}).get("user_id") or user_id or "").strip() or None
    )
    template = await with_owner_personal_mcp_servers(template, user_id=owner_user_id)
    mcp_vault_write = await resolve_mcp_credential_plan(
        platform,
        session_id=session_id,
        template=template,
        vault_enabled=vault_enabled,
        session=session,
    )
    credential_slot_id = str(identity.get("credential_slot_id") or "").strip()
    environment_placeholder_context = (
        str(identity.get(ENVIRONMENT_PLACEHOLDER_CONTEXT) or "").strip() or None
    )
    delivered_environment = sorted(
        str(item) for item in identity.get(ENVIRONMENT_CREDENTIAL_IDS) or ()
    )
    from astrabox.seams.runtime_preparation import runtime_preparation_plan

    # A runtime initialized under provider delivery records
    # ``model_credential_id`` in the identity persisted for it, and only such
    # a runtime does. The process keeps the model credential it was started
    # with, so attaching under the other owner would bind a credential it
    # does not use. An identity planned here records nothing about that.
    initialized_by_provider = bool((runtime_identity or {}).get("model_credential_id"))
    if runtime_identity and initialized_by_provider != (
        runtime_preparation_plan(template).model_credential_delivery == "provider"
    ):
        raise APIError(
            code="RUNTIME_MODEL_DELIVERY_CHANGED", status_code=409,
            message="The runtime was initialized under the model delivery owner its configuration does not declare",
        )
    credential, network_policy, vault_write = resolve_model_credential_delivery(
        template=template,
        backend_adapter=backend_adapter,
        credential=request.credential,
        additional_vault_write=mcp_vault_write,
        required_hosts=tuple(request.required_network_hosts),
        mcp_hosts=tuple(sandbox_mcp_egress_hosts(getattr(template, "mcp_servers", None))),
        slot_id=credential_slot_id or None,
        workload_id=str(identity.get("model_credential_id") or "").strip() or None,
    )
    vault_write, runtime_env = await resolve_session_environment_credentials(
        platform,
        session_id=session_id,
        vault_enabled=vault_enabled,
        vault_write=vault_write,
        backend=backend_adapter,
        placeholder_context=environment_placeholder_context,
        session=session,
    )
    composed_environment = sorted(
        str(item.credential_id)
        for item in (vault_write.environment if vault_write is not None else ())
    )

    sandbox = await connect_engine_sandbox(
        platform,
        sandbox_id=target_sandbox,
        template=template,
    )
    try:
        # The box may predate what the template now reaches (an MCP server
        # added to a long-lived Assistant box); its policy must admit that
        # before the vault is refreshed, since the sidecar refuses a binding
        # for a host it does not allow.
        await backend_adapter.admit_runtime_egress(
            sandbox,
            network_policy=network_policy,
            vault_write=vault_write,
        )
        withdrawn = set(delivered_environment) - set(composed_environment)
        if (vault_write is not None and not vault_write.is_empty) or withdrawn:
            # Snapshot resume boots a fresh sidecar with no in-memory Vault.
            # This path has resolved the complete Session credential plan, so
            # it can recreate that Vault before activating the engine. Partial
            # per-turn MCP refreshes must remain patch-only. An environment
            # credential delivered earlier and archived or deleted since is
            # named so the backend stops delivering it, even when nothing else
            # is written.
            await backend_adapter.apply_credential_vault(
                sandbox,
                vault_write=(
                    vault_write if vault_write is not None else SandboxEgressCredentialPlan()
                ),
                managed_credential_names=tuple(delivered_environment),
                create_if_missing=(
                    bool(session.get("sandbox_resumed_at"))
                    if isinstance(session, Mapping)
                    else True
                ),
            )
        if credential_slot_id:
            from astrabox.core.service.orchestrator.agent.prepared_slots import (
                repoint_slot_gateway_credential,
            )

            # Re-composition above restores the prepared workload's shared
            # placeholder binding. Reapply the Session binding before the
            # resumed engine can send input, using the same claim path as the
            # initial host rather than letting attach invent another one.
            await repoint_slot_gateway_credential(
                sandbox,
                backend_provider=backend_adapter,
                credential_request=request.credential,
                template=template,
                claimed={
                    "slot_id": credential_slot_id,
                    "gateway_substitution": True,
                },
                session_id=session_id,
                user_id=user_id,
                prefer_existing=True,
            )
        identity.update(
            credential_delivery_record(
                vault_write,
                placeholder_context=environment_placeholder_context,
                vault_bindings=bool(identity.get(CREDENTIAL_VAULT_BINDINGS)),
            )
        )
        if str(getattr(workspace_plan, "subject_kind", "") or "") == "assistant_runtime":
            delivery_after = {key: identity[key] for key in _BOX_DELIVERY_KEYS if key in identity}
            if delivery_after != delivery_before:
                from astrabox.persistence.repository.assistant_workspace_repository import (
                    AssistantWorkspaceRepository,
                )

                await AssistantWorkspaceRepository().record_credential_delivery(
                    str(getattr(workspace_plan, "assistant_id", "") or ""),
                    sandbox_id=target_sandbox,
                    record=delivery_after,
                )

        shared = (
            workspace_plan.subject_kind == "deployment_conversation"
            and str(identity.get("sandbox_tenancy") or "").strip() == "agent"
        )
        placement = None
        if shared:
            from astrabox.core.service.orchestrator.runtime.shared_sandbox_lease import (
                SharedSandboxLease,
            )
            from astrabox.persistence.repository.agent_repository import AgentRepository

            required_identity = {
                "isolated_session_id",
                "home_dir",
                "workspace_dir",
                "workspace_source_dir",
                "uid",
                "gid",
            }
            missing = sorted(key for key in required_identity if identity.get(key) in (None, ""))
            if missing:
                raise APIError(
                    code="AGENT_RUNTIME_ERROR",
                    message=(
                        f"shared runtime attach has no persisted placement facts: {missing!r}"
                    ),
                    status_code=500,
                )
            lease = SharedSandboxLease(
                agent_repo=AgentRepository(),
                provider=backend_adapter,
            )

            async def record_recreated_placement(restored: Any) -> None:
                await platform.record_attached_runtime_identity(
                    session_id,
                    sandbox_id=target_sandbox,
                    runtime_identity={
                        **identity,
                        "isolated_session_id": restored.isolated_session_id,
                        "terminal_isolated_session_id": restored.terminal_isolated_session_id,
                    },
                )

            placement = await lease.restore_existing(
                sandbox_id=target_sandbox,
                isolated_session_id=str(identity["isolated_session_id"]),
                terminal_isolated_session_id=str(
                    identity.get("terminal_isolated_session_id") or ""
                ),
                home_dir=str(identity["home_dir"]),
                workspace_dir=str(identity["workspace_dir"]),
                workspace_source_dir=str(identity["workspace_source_dir"]),
                uid=int(identity["uid"]),
                gid=int(identity["gid"]),
                on_recreated=record_recreated_placement,
            )
            identity.update(
                {
                    "isolated_session_id": placement.isolated_session_id,
                    "terminal_isolated_session_id": (placement.terminal_isolated_session_id),
                    "uid": placement.uid,
                    "gid": placement.gid,
                }
            )

        if attach_mode == "full":
            identity_result, cwd = await prepare_platform_workspace(
                platform,
                sandbox,
                session_id=session_id,
                template=template,
                workspace_plan=workspace_plan,
                user_id=user_id,
                runtime_identity=identity or None,
                cwd=cwd,
            )
            identity = dict(identity_result or identity)

        async def _record_identity() -> None:
            if not identity:
                return
            id_kwargs: dict[str, Any] = {}
            if session is not None and _accepts_session(
                platform.record_attached_runtime_identity
            ):
                id_kwargs["session"] = session
            await platform.record_attached_runtime_identity(
                session_id,
                sandbox_id=target_sandbox,
                runtime_identity=identity,
                **id_kwargs,
            )

        runner_endpoint = None
        if placement is not None:
            await _record_identity()
            await write_engine_env_file(
                sandbox,
                request=request,
                credential=credential,
                cwd=cwd,
                runtime_identity=identity,
                owner_label=f"Session {session_id!r}",
                additional_env=runtime_env,
            )
            from astrabox.core.service.orchestrator.engine.runtime_profiles import (
                runner_port_for_uid,
            )

            port = int(
                await lease.start_runner(
                    placement,
                    launch=adapter.shared_conversation_service_launch(
                        home=placement.home_dir,
                        workspace=placement.workspace_dir,
                        port=runner_port_for_uid(placement.uid),
                    ),
                    engine_label=adapter.engine_kind,
                )
            )
            _, runner_endpoint, platform_mcp_deployment_id = await asyncio.gather(
                asyncio.sleep(0),
                resolve_sandbox_endpoint(sandbox, port),
                _publish_platform_mcp_binding(
                    template=template,
                    workspace_plan=workspace_plan,
                    runtime_identity=identity or None,
                    sandbox_id=target_sandbox,
                    user_id=user_id,
                ),
            )
        elif request.wait_for_inbox_service_port is not None:
            _, runner_endpoint, platform_mcp_deployment_id = await asyncio.gather(
                _record_identity(),
                resolve_sandbox_endpoint(
                    sandbox,
                    request.wait_for_inbox_service_port,
                ),
                _publish_platform_mcp_binding(
                    template=template,
                    workspace_plan=workspace_plan,
                    runtime_identity=identity or None,
                    sandbox_id=target_sandbox,
                    user_id=user_id,
                ),
            )
        else:
            _, platform_mcp_deployment_id = await asyncio.gather(
                _record_identity(),
                _publish_platform_mcp_binding(
                    template=template,
                    workspace_plan=workspace_plan,
                    runtime_identity=identity or None,
                    sandbox_id=target_sandbox,
                    user_id=user_id,
                ),
            )

        prepare_engine_input = session_credential_refresher(
            platform,
            session_id=session_id,
            template=template,
            backend_adapter=backend_adapter,
            sandbox=sandbox,
            runtime_identity=identity,
            initial_credential_plan=mcp_vault_write,
            vault_enabled=vault_enabled,
            session=session,
        )
        transcript_store, sandbox_death_notice = _platform_access_targets(
            material_request,
            session_id=session_id,
            sandbox_id=target_sandbox,
            deployment_settings=platform.deployment_settings,
        )
        runtime_context = EngineStartupContext(
            session_id=session_id,
            template=template,
            workspace_plan=workspace_plan,
            sandbox=sandbox,
            sandbox_id=target_sandbox,
            cwd=cwd,
            runtime_identity=identity or None,
            model_access=model_access,
            model_credential=credential,
            resume_session_key=engine_session_key,
            runtime_env=dict(runtime_env),
            service_credential=engine_service_credential(request, identity),
            prepare_engine_input=prepare_engine_input,
            runner_endpoint=runner_endpoint,
            user_id=user_id,
            permission_mode=permission_mode,
            deployment_settings=platform.deployment_settings,
            capability_scope=_workspace_capability_scope(
                workspace_plan,
                user_id,
            ),
            transcript_store=transcript_store,
            runtime_state_store=_runtime_state_target(
                material_request,
                session_id=session_id,
                sandbox_id=sandbox_id,
                workspace_plan=workspace_plan,
                user_id=user_id,
                deployment_settings=platform.deployment_settings,
            ),
            sandbox_death_notice=sandbox_death_notice,
            platform_secrets=platform_secrets,
            owner_secrets=owner_secrets,
            platform_mcp_deployment_id=platform_mcp_deployment_id,
            attach_mode=attach_mode,
        )
        runtime_context = await prepare_session_runtime_context(runtime_context)
        runtime = await adapter.activate_runtime(runtime_context)
        if getattr(runtime, "session_prepared_at", None) is None:
            runtime.session_prepared_at = runtime_context.session_prepared_at
        if getattr(runtime, "session_prepared_generation", None) is None:
            runtime.session_prepared_generation = (
                runtime_context.session_prepared_generation
            )
    except BaseException:
        with contextlib.suppress(BaseException):
            await sandbox.close()
        raise
    return runtime


__all__ = ["attach_platform_runtime", "start_platform_runtime"]
