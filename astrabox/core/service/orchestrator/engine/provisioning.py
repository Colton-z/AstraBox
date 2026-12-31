"""Sandbox provisioning as a contract: the adapter declares, the platform composes.

Every other part of the engine seam is declared. Capabilities are a dataclass
the registry validates, optional powers are protocols the platform asks about,
and an engine's own knobs are a schema the console renders. Provisioning is
declared the same way: an adapter states what a box must be — its entrypoint,
its environment, where its model credential rides, which gateway paths the
sidecar may inject into — and :func:`provision_engine_sandbox` resolves the
backend, plans the conversation identity, composes the vault delivery, builds
the create spec, creates and tracks, in that order. An adapter cannot forget a
step it never performs.

Three requirements are implicit in the running box and explicit here, because
each is missed the same way: the box reaches READY and then fails somewhere
else entirely.

* The create spec's ``entrypoint=None`` default resolves to the Claude agent
  image's boot script, so another image would exit 127 at boot. Every request
  therefore declares an entrypoint.
* Turn dispatch requires ``runtime_identity`` on the session row before it
  even consults the runtime registry; without it a session reaches READY and
  every turn dies reporting an attach failure.
* Networking and protected credential delivery are independent create inputs.
  Every backend must enforce the RuntimeProfile's reachability and, when enabled,
  translate the same provider-neutral credential plan without letting either
  input widen, narrow, enable, or disable the other.

What stays with the adapter is engine semantics: which base URL its wire needs
(Hermes rejects an Anthropic-shaped one; the harness takes the gateway as-is),
what its image calls the credential variable, and what its own error
vocabulary says when an environment supplies neither.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import shlex
import time
from collections.abc import Awaitable, Callable, Mapping
import dataclasses
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from astrabox.common.utils.errors import APIError
from astrabox.persistence.repository.session_repository import (
    SessionRepository,
)
from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.common.utils.time_utils import parse_iso
from astrabox.observability.startup import startup_stage
from astrabox.core.service.orchestrator.runtime.config_resolver import (
    required_network_host,
    resolve_network_policy,
    resolve_runtime_template_name,
)
from astrabox.core.service.orchestrator.runtime.sandbox_client import (
    extract_sandbox_id,
)
from astrabox.core.service.orchestrator.runtime.storage import (
    WORKSPACE_ID_FIELD,
    claim_workspace_id,
    mint_workspace_id,
)
from astrabox.core.service.orchestrator.runtime.storage.mounts import (
    bind_prepared_workspace,
    create_sandbox_with_storage,
)
from astrabox.core.service.orchestrator.runtime.runtime_profile import (
    resolve_sandbox_container_engine,
    resolve_sandbox_mounts,
    resolve_sandbox_networks,
    resolve_sandbox_permission_level,
    resolve_sandbox_size,
    resolve_sandbox_tenancy,
)
from astrabox.core.service.orchestrator.runtime.mcp_credentials import (
    resolve_agent_mcp_credential_plan,
    resolve_mcp_credential_plan,
)
from astrabox.core.service.orchestrator.runtime.mcp_servers import (
    prepared_runtime_serves,
    sandbox_mcp_egress_hosts,
    with_owner_personal_mcp_servers,
)
from astrabox.core.service.orchestrator.runtime.packages import (
    package_egress_hosts,
)
from astrabox.providers.sandbox_image import sandbox_boot_env
from astrabox.config.settings import get_settings
from astrabox.seams.egress_credentials import (
    ACCESS_TOKEN_RENEWAL_WINDOW_S,
    DELIVERY_HEADER,
    EGRESS_HELD_PLACEHOLDER,
    ModelEgressCredential,
    ModelEgressCredentialSubstitution,
    SandboxEgressCredentialPlan,
    credential_request_path,
    merge_credential_plans,
    workload_placeholder_context,
    workload_credential_name,
    workload_model_placeholder,
)
from astrabox.core.service.orchestrator.runtime.pty_terminal import (
    resolve_sandbox_endpoint,
)
from astrabox.seams.sandbox_data import SandboxEndpoint
from astrabox.seams.sandbox import (
    SANDBOX_LIFECYCLE_PROBE_NOT_FOUND,
    SANDBOX_PERMISSION_LEVEL_ADVANCED,
    SANDBOX_PERMISSION_LEVEL_DEFAULT,
    SANDBOX_PERMISSION_LEVELS,
    SANDBOX_TENANCY_AGENT,
    SANDBOX_TENANCY_CONVERSATION,
    SandboxAllocation,
    SandboxCreateSpec,
    SandboxNetworkPolicy,
)
from astrabox.core.service.orchestrator.engine import transcript_mirror
from astrabox.core.service.orchestrator.session_lifecycle.ownership import (
    current_recovery,
)
from astrabox.seams.model import ResolvedModelAccess


logger = get_logger(__name__)


def _accepts_kwarg(fn: Any, name: str) -> bool:
    """Return True when ``fn`` accepts keyword argument ``name`` or ``**kwargs``."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.kind is inspect.Parameter.VAR_KEYWORD or p.name == name
        for p in params
    )


def sandbox_create_resources(
    template: Any | None, *, shared: bool, assistant: bool = False,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(limits, requests)`` for one box of ``template``'s RuntimeProfile.

    ``shared`` selects an Agent's shared box and ``assistant`` an Assistant's
    workspace box, otherwise a conversation's own box. A deployment sizes each
    kind with ``ASTRABOX_SANDBOX_*``, ``ASTRABOX_SHARED_SANDBOX_*`` and
    ``ASTRABOX_ASSISTANT_SANDBOX_*`` (defaults in
    :class:`~astrabox.config.settings.AstraBoxSettings`). The RuntimeProfile's
    ``sandbox_cpu`` and ``sandbox_memory`` replace that kind's limit for every
    box of the profile, whichever kind it is (``resolve_sandbox_size``).

    Limits are the ceiling; requests are only the Kubernetes scheduling
    reservation. A profile's memory is also its boxes' memory request, so a
    node reserves the memory such a box may use. A profile's CPU caps the
    deployment's CPU request, which Kubernetes refuses above the limit, and
    otherwise leaves it as the deployment set it: a box that finds the CPU busy
    only runs slower. Every create passes the result through its backend's
    ``fit_resources``, which refuses what that runtime cannot honour.
    """
    from astrabox.config.settings import cpu_quantity, get_settings

    settings = get_settings()
    prefix = "shared_sandbox" if shared else "assistant_sandbox" if assistant else "sandbox"
    limits = {
        "cpu": getattr(settings, f"{prefix}_cpu_limit"),
        "memory": getattr(settings, f"{prefix}_memory_limit"),
    }
    requests = {
        "cpu": getattr(settings, f"{prefix}_cpu_request"),
        "memory": getattr(settings, f"{prefix}_memory_request"),
    }
    size = resolve_sandbox_size(template)
    if "cpu" in size:
        limits["cpu"] = size["cpu"]
        if cpu_quantity(requests["cpu"]) > cpu_quantity(size["cpu"]):
            requests["cpu"] = size["cpu"]
    if "memory" in size:
        limits["memory"] = requests["memory"] = size["memory"]
    return limits, requests


def _slot_model_substitution(
    slot_id: str, shared_credential: str
) -> tuple[ModelEgressCredentialSubstitution, ...]:
    return (
        ModelEgressCredentialSubstitution(
            name=workload_credential_name(slot_id),
            secret_value=shared_credential,
            placeholder=workload_model_placeholder(slot_id),
        ),
    )


@dataclass(frozen=True)
class ModelCredentialRequest:
    """How one engine's model access is delivered to its box.

    Its own contract rather than part of the create, because the decision is
    needed without a create: re-attaching to a running box refreshes the
    sidecar's write from exactly these inputs.
    """

    #: The platform-resolved access value. The adapter decides how its engine
    #: consumes these neutral facts and declares only the HTTP paths the
    #: credential vault must bind.
    access: ResolvedModelAccess
    #: Gateway paths, relative to ``model_base_url``, the sidecar may inject
    #: the credential into — the engine's own wire, e.g. ``chat/completions``.
    request_paths: tuple[str, ...]
    #: The error this engine raises when its environment supplies no model
    #: access. Owned by the adapter: it is the adapter's error vocabulary.
    missing_code: str
    missing_message: str
    missing_status: int = 409
    header: str = "Authorization"
    request_methods: tuple[str, ...] = ("POST",)


def model_credential_plan(
    credential: ModelCredentialRequest,
    *,
    substitutions: tuple[ModelEgressCredentialSubstitution, ...] = (),
) -> SandboxEgressCredentialPlan:
    """Build the provider-neutral model Vault plan for one engine wire."""

    model_api_key = str(credential.access.credential or "").strip()
    model_base_url = str(credential.access.base_url or "").strip()
    if not model_api_key or not model_base_url:
        raise APIError(
            code=credential.missing_code,
            message=credential.missing_message,
            status_code=credential.missing_status,
        )
    return SandboxEgressCredentialPlan(
        model=(
            ModelEgressCredential(
                name="astrabox-model-gateway",
                secret_value=model_api_key,
                credential_header=credential.header,
                base_url=model_base_url,
                request_methods=tuple(credential.request_methods),
                request_paths=tuple(
                    credential_request_path(model_base_url, path)
                    for path in credential.request_paths
                ),
                substitutions=substitutions,
            ),
        )
    )


@dataclass(frozen=True)
class EngineSandboxRequest:
    """What a box must be for one engine. Data, not a procedure."""

    #: The image's own entrypoint. Required, and required to be explicit: the
    #: provider's ``None`` default is the Claude agent image's boot script, so
    #: an omission is not "the image default" but "another engine's default".
    entrypoint: tuple[str, ...]
    credential: ModelCredentialRequest
    #: Everything else the image needs. The credential variable is composed in
    #: and must not appear here.
    env: Mapping[str, str] = field(default_factory=dict)
    #: The image consumes the platform MCP array before its resident engine boots.
    platform_mcp_servers_env: bool = False
    #: The variable the engine's image reads its model credential from, when it
    #: reads one from the environment at all. Under the vault this carries a
    #: placeholder and the sidecar injects the real value. ``None`` for an
    #: engine that receives its credential another way — Hermes writes it into
    #: a profile file after the box exists — and the resolved value still comes
    #: back on the result for that engine to place.
    credential_env_var: str | None = None
    #: Request a platform-owned credential for the isolated runtime's control
    #: service. It is separate from model access and remains stable on claim.
    isolated_service_auth: bool = False
    #: Whether the platform plans this conversation's POSIX identity before
    #: create. ``False`` for an engine that provisions its own inside the box;
    #: the result then carries no plan rather than an unused one.
    plan_identity: bool = True
    #: The box's working directory. ``None`` takes the planned conversation
    #: workspace, which is what an engine wants unless its image needs the
    #: shared root left root-owned at boot.
    cwd: str | None = None
    #: The variable the image reads its working directory from, when it has
    #: one. The engine names the variable; the platform fills the value,
    #: because the platform is what decides the directory.
    cwd_env_var: str | None = None
    publish_ports: tuple[int, ...] = ()
    #: Hosts required by this engine's image preparation in addition to the
    #: model endpoint. The platform combines them with RuntimeProfile policy; the
    #: adapter declares destinations but never applies policy itself.
    required_network_hosts: tuple[str, ...] = ()
    #: An in-box service port whose first accepted connection means the box is
    #: usable. The create blocks on it and kills a box that never serves, so an
    #: engine whose runtime starts at boot declares readiness here instead of
    #: discovering it on the first turn — a box that reached READY and cannot
    #: answer is the failure shape this whole contract exists to prevent.
    wait_for_inbox_service_port: int | None = None


@dataclass(frozen=True)
class ProvisionedEngineSandbox:
    """A created, tracked box and the facts an adapter needs to publish it."""

    sandbox: Any
    sandbox_id: str
    #: The planned conversation identity. Turn dispatch requires this on the
    #: session row, so the adapter must carry it onto the SessionRuntime; the
    #: startup worker persists it from there.
    runtime_identity: dict[str, Any] | None
    #: The directory the box actually starts in.
    cwd: str
    #: The credential the image will see: a placeholder under the vault.
    model_credential: str
    #: Direct MCP bindings installed at create. Their stable names let the
    #: refresh path identify the Session's destination and Vault scope.
    mcp_vault_write: SandboxEgressCredentialPlan | None = None
    #: Re-resolve and atomically reconcile MCP credentials before each new
    #: root input. The callback refuses a missing process-local Vault instead
    #: of creating an incomplete one without the model credential beside it.
    prepare_engine_input: Callable[..., Awaitable[None]] | None = None
    #: The conversation this box can actually rejoin. For an engine whose
    #: transcript the platform moves (``session_log``), this is the planned key
    #: only when the store had something to put back; when it had nothing the
    #: key is dropped and the engine starts a new conversation in this box. For
    #: every other engine it is the planned key unchanged — that transcript is
    #: not the platform's to judge.
    resume_session_key: str | None = None
    #: Opaque environment placeholders minted with the platform Vault write.
    #: Engine activation may pass these to its child, but never sees the secret
    #: values behind them.
    runtime_env: Mapping[str, str] = field(default_factory=dict)
    #: The platform manifest consumed when this runtime was claimed from a
    #: prepared unit.  Only engine-authored evidence is interpreted by the
    #: adapter; allocation and cleanup stay in the platform.
    prepared_manifest: dict[str, Any] | None = None
    #: A platform-resolved endpoint to an already prepared runner, when the
    #: unit includes one, with the headers a connection to it carries.
    runner_endpoint: SandboxEndpoint | None = field(default=None, repr=False)
    #: Authoritative control-plane lease expiry observed during provisioning,
    #: when returned alongside a handoff without an extra inspect call.
    expires_at: datetime | None = None
    #: Per-session preparation result resolved during warm-claim setup.
    prepared_session: Any = None
    #: Pre-connected runner link established concurrently during warm-claim setup.
    runner_link: Any = None


def plan_conversation_identity(
    *, workspace_plan: Any, template: Any, session_id: str, user_id: str | None
) -> dict[str, Any] | None:
    """The workspace's own plan for this conversation's POSIX identity."""

    from astrabox.core.service.orchestrator.workspace import (
        workspace_from_subject_kind,
    )

    workspace = workspace_from_subject_kind(
        workspace_plan.subject_kind,
        user_id=user_id,
        agent_id=workspace_plan.agent_id,
        assistant_id=workspace_plan.assistant_id,
        engine_kind=workspace_plan.engine_kind,
    )
    planner = getattr(workspace, "plan_runtime_identity", None)
    if not callable(planner):
        return None
    planned = planner(template=template, session_id=session_id, user_id=user_id)
    return dict(planned) if isinstance(planned, dict) else None


def resolve_model_credential_delivery(
    *,
    template: Any,
    backend_adapter: Any,
    credential: ModelCredentialRequest,
    additional_vault_write: SandboxEgressCredentialPlan | None = None,
    required_hosts: tuple[str, ...] = (),
    mcp_hosts: tuple[str, ...] = (),
    slot_id: str | None = None,
    workload_id: str | None = None,
    substitutions: tuple[ModelEgressCredentialSubstitution, ...] = (),
) -> tuple[str, SandboxNetworkPolicy, SandboxEgressCredentialPlan | None]:
    """Resolve independent networking and credential-delivery inputs.

    Networking is derived solely from the RuntimeProfile plus platform-known
    runtime destinations. Protected delivery independently chooses whether the
    image receives the real credential or a placeholder backed by Vault. No
    binding host is copied into the RuntimeProfile-derived policy; the provider
    later admits only the exact destinations named by attached bindings in its
    effective policy. No network mode enables or disables Vault.

    ``slot_id`` marks a box prepared under slot identity, before any Session
    exists. The box then receives the slot's OWN placeholder, the binding
    carries a substitution from it to a per-slot vault credential (written
    with the shared key, so a first call racing the claim's replace still
    authenticates), and the claim swaps that credential for a Session-scoped
    key without touching the box. Platform-owned slot preparation is refused when
    the vault is off — that path would fix the real key inside an unclaimed
    box — and when the credential rides a non-Authorization header, because
    header substitution is the only mechanism that can re-point an already
    -running child's identity. Provider-owned model delivery instead supplies
    only a workload placeholder and leaves its protected binding to Session
    preparation, independently of the platform Vault switch.

    A model endpoint whose runtime signs in inside its sandbox
    (``credential_owner`` ``sandbox``) has nothing to deliver: its endpoint is
    admitted to the network policy, the image receives no credential, and no
    binding is written for it.
    """

    from astrabox.seams.model import model_endpoint_for_name
    from astrabox.seams.runtime_preparation import runtime_preparation_plan

    preparation = runtime_preparation_plan(template)
    model_api_key = str(credential.access.credential or "").strip()
    model_base_url = str(credential.access.base_url or "").strip()
    signs_in_inside = (
        model_endpoint_for_name(credential.access.endpoint_provider).credential_owner == "sandbox"
    )
    if not model_base_url or (
        preparation.model_credential_delivery == "platform"
        and not model_api_key
        and not signs_in_inside
    ):
        raise APIError(
            code=credential.missing_code,
            message=credential.missing_message,
            status_code=credential.missing_status,
        )
    network_policy = resolve_network_policy(
        template,
        required_hosts=(
            required_network_host(model_base_url, label="model endpoint"),
            *required_hosts,
        ),
        mcp_hosts=mcp_hosts,
    )
    vault_enabled = bool(
        getattr(load_astrabox_settings(), "sandbox_credential_vault_enabled", False)
    )
    engine_kind = str(getattr(template, "engine_kind", "") or "engine")
    target_slot = str(slot_id or "").strip() or None
    if not bool(getattr(backend_adapter, "supports_create_network_policy", False)):
        raise NotImplementedError(
            f"sandbox backend {backend_adapter.name!r} cannot enforce the "
            f"{engine_kind} RuntimeProfile's networking contract"
        )
    if signs_in_inside:
        return "", network_policy, additional_vault_write
    if preparation.model_credential_delivery == "provider":
        identity = target_slot or str(workload_id or "").strip()
        if not identity:
            raise APIError(code="RUNTIME_PREPARATION_FAILED", status_code=409,
                           message="Provider model delivery requires the runtime's workload identity")
        return workload_model_placeholder(identity), network_policy, additional_vault_write
    if target_slot and not vault_enabled and preparation.session_bound:
        return "", network_policy, None
    if target_slot and not vault_enabled:
        raise APIError(
            code="AGENT_PREWARM_UNSUPPORTED",
            message=(
                "engine slot preparation requires protected credential "
                "delivery so a model secret is not fixed in an unclaimed box"
            ),
            status_code=409,
        )
    if target_slot and str(credential.header or "").strip().lower() in (
        "x-api-key",
        "api-key",
    ):
        # An api-key binding rewrites its header box-wide and does not select
        # among placeholder substitutions. The claim could replace a named
        # credential, but the running child would still spend the shared one.
        raise APIError(
            code="AGENT_PREWARM_UNSUPPORTED",
            message=(
                f"engine slot preparation cannot ride the {credential.header!r} "
                "header: per-slot identity needs Authorization-header "
                "substitution"
            ),
            status_code=409,
        )
    if not vault_enabled:
        return model_api_key, network_policy, None
    if not bool(getattr(backend_adapter, "supports_egress_credential_injection", False)):
        raise NotImplementedError(
            f"sandbox backend {backend_adapter.name!r} cannot keep the "
            f"{engine_kind} model credential outside the sandbox. Use a backend "
            "with egress credential injection, or turn "
            "ASTRABOX_SANDBOX_CREDENTIAL_VAULT off explicitly."
        )
    model_vault_write = model_credential_plan(
        credential,
        substitutions=(
            (*substitutions, *_slot_model_substitution(target_slot, model_api_key))
            if target_slot
            else substitutions
        ),
    )
    vault_write = merge_credential_plans(model_vault_write, additional_vault_write)
    if target_slot:
        return workload_model_placeholder(target_slot), network_policy, vault_write
    return EGRESS_HELD_PLACEHOLDER, network_policy, vault_write


#: Runtime-identity key: the context the environment placeholders in this
#: workload's process were minted under. Every later composition for the same
#: live sandbox mints with it, so the backend binds the placeholders the
#: process holds.
ENVIRONMENT_PLACEHOLDER_CONTEXT = "environment_placeholder_context"
#: Runtime-identity key: the ``credential_id`` of each environment credential
#: delivered to this workload's sandbox. A later composition names them to the
#: backend, which stops delivering each one that composition leaves out.
ENVIRONMENT_CREDENTIAL_IDS = "environment_credential_ids"
#: Runtime-identity key: whether the platform credential vault installed
#: bindings in this workload's sandbox. With ``ASTRABOX_SANDBOX_CREDENTIAL_VAULT``
#: off nothing manages them, so such a sandbox is not reattached.
CREDENTIAL_VAULT_BINDINGS = "credential_vault_bindings"


def holds_credential_vault_bindings(plan: SandboxEgressCredentialPlan | None) -> bool:
    """Whether ``plan`` installs anything only the platform credential vault delivers."""

    if plan is None:
        return False
    return bool(plan.model or plan.mcp) or _requires_platform_vault(
        list(plan.environment), list(plan.http_basic)
    )


def credential_delivery_record(
    plan: SandboxEgressCredentialPlan | None,
    *,
    placeholder_context: str | None,
    vault_bindings: bool = False,
) -> dict[str, Any]:
    """The runtime-identity facts a later composition for this sandbox needs.

    ``vault_bindings`` carries bindings an earlier delivery installed; they stay
    in the sandbox whatever ``plan`` holds. A ``placeholder_context`` of
    ``None`` leaves the recorded one, or its absence, as it is.
    """

    record: dict[str, Any] = {
        ENVIRONMENT_CREDENTIAL_IDS: sorted(
            str(item.credential_id) for item in (plan.environment if plan is not None else ())
        ),
        CREDENTIAL_VAULT_BINDINGS: vault_bindings or holds_credential_vault_bindings(plan),
    }
    if placeholder_context is not None:
        record[ENVIRONMENT_PLACEHOLDER_CONTEXT] = placeholder_context
    return record


async def reconcile_sandbox_credentials(
    platform: Any,
    *,
    session_id: str,
    template: Any,
    backend_adapter: Any,
    sandbox: Any,
    placeholder_context: str | None,
    delivered: set[str],
    bindings: set[str],
    vault_enabled: bool,
    with_mcp: bool = True,
    session: Mapping[str, Any] | None = None,
) -> tuple[set[str], set[str], datetime | None]:
    """Write a running sandbox's protected credentials again; what it now delivers.

    It composes the Session's whole outbound plan (MCP destinations,
    environment and HTTP Basic credentials) under the placeholder context the
    sandbox's processes were started with, so a rotated value reaches the same
    placeholder, and names every credential delivered earlier (``delivered``,
    environment ``credential_id``s; ``bindings``, MCP binding names), so an
    archived, deleted or unassigned one stops being delivered. A credential
    added since a process started has no variable in it; its runtime's next
    start gives it one. Returns the environment credentials and MCP bindings
    the sandbox delivers afterwards, and when the first of the access tokens
    it delivers expires, if it delivers any. ``with_mcp=False`` leaves the MCP
    bindings to the runtimes that refresh them before each turn.
    """

    resolved_session: Mapping[str, Any] | None = (
        session if isinstance(session, Mapping) else await SessionRepository().get_session(session_id)
    )
    mcp_plan = await resolve_mcp_credential_plan(
        platform,
        session_id=session_id,
        template=template,
        vault_enabled=vault_enabled,
        session=resolved_session,
    ) if with_mcp else None
    plan, _environment = await resolve_session_environment_credentials(
        platform,
        session_id=session_id,
        vault_enabled=vault_enabled,
        vault_write=mcp_plan,
        backend=backend_adapter,
        placeholder_context=placeholder_context,
        session=resolved_session,
    )
    environment = plan.environment if plan is not None else ()
    composed = {str(item.credential_id) for item in environment}
    expiries = [parse_iso(item.expires_at) for item in environment if item.expires_at]
    token_expiry = min(expiries) if expiries else None
    has_active_mcp = any(
        bool(item.headers) or item.name in bindings
        for item in (plan.mcp if plan is not None else ())
    )
    has_other_plan = bool(
        plan is not None and (plan.model or plan.environment or plan.http_basic or has_active_mcp)
    )
    if not has_other_plan and not (delivered - composed):
        return composed, bindings, token_expiry
    await backend_adapter.apply_credential_vault(
        sandbox,
        vault_write=plan if plan is not None else SandboxEgressCredentialPlan(),
        managed_credential_names=tuple(sorted(delivered)),
        managed_binding_names=tuple(sorted(bindings)),
        create_if_missing=False,
    )
    return composed, bindings | {
        item.name
        for item in (plan.mcp if plan is not None else ())
        if item.name.startswith("astrabox-mcp-") and item.headers
    }, token_expiry


def session_model_context(
    template: Any, *, session_id: str, user_id: str | None, keep_account: bool = False
) -> Any:
    """Who a Session's model requests are made for.

    ``keep_account`` asks for the account the Session spends now instead of a
    new choice; see :attr:`~astrabox.seams.model.ModelRequestContext.keep_account`.
    """
    from astrabox.seams.model import ModelRequestContext

    return ModelRequestContext(
        conversation_id=str(session_id or "").strip() or None,
        user_id=str(user_id or "").strip() or None,
        # An Agent names one of its creator's accounts; anyone else's
        # conversation with it spends their own default account.
        account_id=(
            str(getattr(template, "model_account_id", "") or "").strip() or None
            if user_id and str(user_id) == str(getattr(template, "model_account_owner_id", "") or "")
            else None
        ),
        keep_account=keep_account,
    )


async def session_model_access(
    platform: Any,
    template: Any,
    *,
    session_id: str,
    user_id: str | None,
    keep_account: bool = False,
    session: Mapping[str, Any] | None = None,
) -> ResolvedModelAccess:
    """A Session's model access, with its owner's credential where the endpoint has no other.

    A model endpoint whose credential is the Session owner's
    (``credential_owner``) resolves with none; the owner's is obtained here,
    for the Session that is starting or being attached to. ``keep_account``
    keeps the model account the Session spends now (a box being attached to
    may be in the middle of a response).

    When the session's effective ``model_name`` references a user BYOK route
    (``byok/<account_id>/<model>``), dynamically routes through ``user_byok``
    regardless of the Agent's base ``endpoint_provider``, normalizing any
    LiteLLM gateway ``base_url`` for the target ``engine_kind``.
    """
    import dataclasses

    from astrabox.core.service.model_accounts.byok import (
        byok_gateway_base_url_for_engine,
        parse_anthropic_model_ref,
        parse_byok_model_ref,
        parse_chatgpt_model_ref,
    )
    from astrabox.seams.model import (
        ModelRequestContext,
        default_model_endpoint_name,
        describe_model_access,
        model_endpoint_for_name,
    )

    raw_access: ResolvedModelAccess = platform.resolve_model_access(template.model_config or {})
    if isinstance(session, Mapping):
        session_model = str(session.get("model_name") or "").strip()
        if session_model and session_model != raw_access.model_name:
            raw_access = dataclasses.replace(raw_access, model_name=session_model)

    parsed_byok = parse_byok_model_ref(raw_access.model_name)
    if parsed_byok is not None:
        byok_provider = model_endpoint_for_name("user_byok")
        byok_access = dataclasses.replace(raw_access, endpoint_provider="user_byok")
        byok_context = ModelRequestContext(
            conversation_id=str(session_id or "").strip() or None,
            user_id=str(user_id or "").strip() or None,
            # Always bind the explicit BYOK account id, never the Agent's
            # unrelated provider account (e.g. a ChatGPT plan account).
            account_id=parsed_byok[0],
            keep_account=keep_account,
        )
        resolved = await byok_provider.resolve_session_access(
            byok_access, context=byok_context
        )
        if resolved.endpoint_provider != "user_byok":
            resolved = dataclasses.replace(resolved, endpoint_provider="user_byok")
        if str(resolved.model_name or "").startswith("byok/") and resolved.base_url:
            resolved = dataclasses.replace(
                resolved,
                base_url=byok_gateway_base_url_for_engine(
                    resolved.base_url, getattr(template, "engine_kind", None)
                ),
            )
        return await describe_model_access(resolved)

    parsed_chatgpt = parse_chatgpt_model_ref(raw_access.model_name)
    if parsed_chatgpt is not None:
        acc_id, upstream_model = parsed_chatgpt
        chatgpt_provider = model_endpoint_for_name("chatgpt_plan")
        chatgpt_access = dataclasses.replace(
            raw_access, endpoint_provider="chatgpt_plan", model_name=upstream_model
        )
        chatgpt_context = ModelRequestContext(
            conversation_id=str(session_id or "").strip() or None,
            user_id=str(user_id or "").strip() or None,
            account_id=None if acc_id == "default" else acc_id,
            keep_account=keep_account,
        )
        resolved = await chatgpt_provider.resolve_session_access(
            chatgpt_access, context=chatgpt_context
        )
        if resolved.endpoint_provider != "chatgpt_plan" or resolved.model_name != upstream_model:
            resolved = dataclasses.replace(
                resolved,
                endpoint_provider="chatgpt_plan",
                model_name=upstream_model,
            )
        return await describe_model_access(resolved)

    parsed_anthropic = parse_anthropic_model_ref(raw_access.model_name)
    if parsed_anthropic is not None:
        acc_id, upstream_model = parsed_anthropic
        anthropic_provider = model_endpoint_for_name("anthropic_api_key")
        anthropic_access = dataclasses.replace(
            raw_access, endpoint_provider="anthropic_api_key", model_name=upstream_model
        )
        anthropic_context = ModelRequestContext(
            conversation_id=str(session_id or "").strip() or None,
            user_id=str(user_id or "").strip() or None,
            account_id=None if acc_id == "default" else acc_id,
            keep_account=keep_account,
        )
        resolved = await anthropic_provider.resolve_session_access(
            anthropic_access, context=anthropic_context
        )
        if resolved.endpoint_provider != "anthropic_api_key" or resolved.model_name != upstream_model:
            resolved = dataclasses.replace(
                resolved,
                endpoint_provider="anthropic_api_key",
                model_name=upstream_model,
            )
        return await describe_model_access(resolved)

    access: ResolvedModelAccess = await describe_model_access(raw_access)
    provider = model_endpoint_for_name(access.endpoint_provider)
    if provider.credential_owner != "session_owner":
        from astrabox.core.service.model_accounts.service import get_model_account_service

        await get_model_account_service().release_session_account(session_id)
        clean_session_id = str(session_id or "").strip()
        clean_user_id = str(user_id or "").strip()
        if (
            clean_session_id
            and clean_user_id
            and str(os.environ.get("LITELLM_MASTER_KEY") or "").strip()
        ):
            session_key = await provider.ensure_session_credential(
                context=ModelRequestContext(
                    conversation_id=clean_session_id,
                    user_id=clean_user_id,
                    prefer_existing_credential=True,
                )
            )
            if session_key:
                access = dataclasses.replace(access, credential=session_key)
        return access
    try:
        resolved = await provider.resolve_session_access(
            access,
            context=session_model_context(
                template, session_id=session_id, user_id=user_id, keep_account=keep_account
            ),
        )
        return resolved if resolved.profile is not None else await describe_model_access(resolved)
    except APIError as exc:
        if (
            exc.code == "MODEL_ACCOUNT_REQUIRED"
            and raw_access.model_name
            and parse_byok_model_ref(raw_access.model_name) is None
            and parse_chatgpt_model_ref(raw_access.model_name) is None
            and parse_anthropic_model_ref(raw_access.model_name) is None
        ):
            default_endpoint = default_model_endpoint_name()
            if default_endpoint and default_endpoint != access.endpoint_provider:
                fallback_raw = platform.resolve_model_access(
                    {
                        **(template.model_config or {}),
                        "endpoint_provider": default_endpoint,
                        "model_name": raw_access.model_name,
                    }
                )
                fallback_access = await describe_model_access(fallback_raw)
                if fallback_access.base_url and fallback_access.credential:
                    from astrabox.core.service.model_accounts.service import (
                        get_model_account_service,
                    )

                    await get_model_account_service().release_session_account(session_id)
                    return fallback_access
        raise


def _owner_model_renewal(
    platform: Any, *, session_id: str, template: Any, backend_adapter: Any, sandbox: Any,
) -> Callable[[bool], Awaitable[datetime | None]] | None:
    """Write the Session owner's renewed model credential to its running sandbox.

    ``None`` for a model endpoint with a deployment credential, which does not
    expire. The process keeps the placeholder it started with; only the value
    behind it at the egress boundary changes, and only when it has. The
    returned call takes ``choose_account``: True lets the model-account
    service choose the account (before a response), False renews the one the
    Session spends.
    """
    from astrabox.core.service.model_accounts.byok import (
        parse_anthropic_model_ref,
        parse_byok_model_ref,
        parse_chatgpt_model_ref,
    )
    from astrabox.core.service.orchestrator.engine.registry import get_engine_adapter
    from astrabox.seams.model import ModelRequestContext, model_endpoint_for_name

    resolved_base = platform.resolve_model_access(template.model_config or {})
    provider = model_endpoint_for_name(resolved_base.endpoint_provider)
    if (
        provider.credential_owner != "session_owner"
        and parse_byok_model_ref(resolved_base.model_name) is None
        and parse_chatgpt_model_ref(resolved_base.model_name) is None
        and parse_anthropic_model_ref(resolved_base.model_name) is None
    ):
        return None
    written: list[str] = []

    async def renew(choose_account: bool) -> datetime | None:
        session = await SessionRepository().get_session(session_id)
        user_id = str((session or {}).get("user_id") or "").strip() or None
        access = await session_model_access(
            platform, template, session_id=session_id, user_id=user_id,
            keep_account=not choose_account,
            session=session,
        )
        if written != [access.credential]:
            request = get_engine_adapter(str(template.engine_kind)).sandbox_request(
                template=template, model_access=access
            )
            await backend_adapter.apply_credential_vault(
                sandbox,
                vault_write=model_credential_plan(request.credential),
                create_if_missing=False,
            )
            written[:] = [str(access.credential)]
        active_provider = model_endpoint_for_name(access.endpoint_provider)
        ctx = session_model_context(
            template, session_id=session_id, user_id=user_id, keep_account=True
        )
        if active_provider.name == "chatgpt_plan":
            parsed_chatgpt = parse_chatgpt_model_ref(
                (session or {}).get("model_name") or resolved_base.model_name
            )
            if parsed_chatgpt is not None:
                acc_id = parsed_chatgpt[0]
                ctx = ModelRequestContext(
                    conversation_id=ctx.conversation_id,
                    user_id=ctx.user_id,
                    account_id=None if acc_id == "default" else acc_id,
                    keep_account=True,
                )
        return await active_provider.session_credential_expires_at(context=ctx)

    return renew


class SessionCredentialRefresh:
    """The refresh of a running Session's protected credentials.

    Calling it writes the sandbox's credentials again
    (:func:`reconcile_sandbox_credentials`) and keeps what the sandbox
    delivers between calls. It runs before each turn. A credential whose value
    is an access token the platform obtains also has to be written again
    before that token expires, however long a turn runs: :meth:`due` says when.
    ``choose_account=True`` is for an input no response is running for: the
    model-account service may then give the Session another model account
    (:meth:`~astrabox.core.service.model_accounts.service.ModelAccountService.conversation_token`).
    Every other call renews the account the Session spends.
    """

    def __init__(
        self,
        reconcile: Callable[
            [set[str], set[str]], Awaitable[tuple[set[str], set[str], datetime | None]]
        ],
        *,
        delivered: set[str],
        bindings: set[str],
        model: Callable[[bool], Awaitable[datetime | None]] | None = None,
    ) -> None:
        self._reconcile = reconcile
        self._delivered = delivered
        self._bindings = bindings
        self._model = model
        # A model credential's expiry is learned by the first refresh.
        self._token_expiry: datetime | None = datetime.now(timezone.utc) if model else None
        self._lock = asyncio.Lock()

    async def __call__(self, *, choose_account: bool = False) -> None:
        async with self._lock:
            self._delivered, self._bindings, expiry = await self._reconcile(
                self._delivered, self._bindings
            )
            if self._model is not None:
                model_expiry = await self._model(choose_account)
                if model_expiry is not None and (expiry is None or model_expiry < expiry):
                    expiry = model_expiry
            self._token_expiry = expiry

    def due(self) -> bool:
        """Whether a delivered access token is inside its renewal window."""
        return self._token_expiry is not None and self._token_expiry <= datetime.now(
            timezone.utc
        ) + timedelta(seconds=ACCESS_TOKEN_RENEWAL_WINDOW_S)


def session_credential_refresher(
    platform: Any,
    *,
    session_id: str,
    template: Any,
    backend_adapter: Any,
    sandbox: Any,
    runtime_identity: Mapping[str, Any] | None,
    initial_credential_plan: SandboxEgressCredentialPlan | None,
    vault_enabled: bool,
    session: Mapping[str, Any] | None = None,
) -> SessionCredentialRefresh | None:
    """The refresh of a running Session's protected credentials; ``None`` for a sandbox nothing can deliver to."""

    identity = dict(runtime_identity or {})
    placeholder_context = str(identity.get(ENVIRONMENT_PLACEHOLDER_CONTEXT) or "").strip() or None
    delivered = {str(item) for item in identity.get(ENVIRONMENT_CREDENTIAL_IDS) or ()}
    bindings = {
        item.name
        for item in (initial_credential_plan.mcp if initial_credential_plan is not None else ())
        if item.name.startswith("astrabox-mcp-") and item.headers
    }
    if not vault_enabled and not bool(
        getattr(backend_adapter, "supports_header_placeholder_credentials", False)
    ):
        return None

    async def reconcile(
        delivered: set[str], bindings: set[str]
    ) -> tuple[set[str], set[str], datetime | None]:
        return await reconcile_sandbox_credentials(
            platform,
            session_id=session_id,
            template=template,
            backend_adapter=backend_adapter,
            sandbox=sandbox,
            placeholder_context=placeholder_context,
            delivered=delivered,
            bindings=bindings,
            vault_enabled=vault_enabled,
            session=session,
        )

    model = _owner_model_renewal(
        platform, session_id=session_id, template=template,
        backend_adapter=backend_adapter, sandbox=sandbox,
    ) if vault_enabled else None
    if (
        isinstance(session, Mapping)
        and not str(session.get("assistant_id") or "").strip()
        and not session.get("vault_ids")
        and not delivered
        and not bindings
        and model is None
    ):
        return None
    refresh = SessionCredentialRefresh(
        reconcile, delivered=delivered, bindings=bindings, model=model
    )
    if model is None:
        # A sandbox starts with the tokens its plan carried; their expiry is
        # the first renewal's.
        expiries = [
            parse_iso(item.expires_at)
            for item in (
                initial_credential_plan.environment if initial_credential_plan is not None else ()
            )
            if item.expires_at
        ]
        refresh._token_expiry = min(expiries) if expiries else None
    return refresh


def require_live_credential_delivery(
    *, runtime_identity: dict[str, Any] | None, sandbox_id: str, vault_enabled: bool,
) -> None:
    """Refuse workload access to bindings outside the deployment's managed set."""
    if vault_enabled or not (runtime_identity or {}).get(CREDENTIAL_VAULT_BINDINGS):
        return
    raise APIError(
        code="SANDBOX_CREDENTIAL_VAULT_DISABLED",
        message=(
            f"sandbox {sandbox_id!r} holds credential bindings the platform "
            "credential vault installed, and ASTRABOX_SANDBOX_CREDENTIAL_VAULT "
            "is now off, so nothing would manage or revoke them; the sandbox is "
            "not reattached. Turn the setting back on, or move the "
            "conversation to a new sandbox."
        ),
        status_code=400,
    )


def _require_header_delivery(environment: list[Any], *, backend: Any) -> None:
    """Refuse header-delivery credentials ``backend`` cannot deliver, before allocation."""

    if bool(getattr(backend, "supports_header_placeholder_credentials", False)):
        return
    for item in environment:
        if item.delivery == DELIVERY_HEADER:
            raise APIError(
                code="VAULT_ENV_CREDENTIAL_UNSUPPORTED",
                message=(
                    f"environment credential {item.secret_name!r} is delivered in "
                    f"its {item.header_name!r} request header, which sandbox backend "
                    f"{getattr(backend, 'name', '')!r} does not support "
                    "(SandboxProvider.supports_header_placeholder_credentials). Use a "
                    "backend that declares header delivery, or remove that "
                    "credential from the runtime binding."
                ),
                status_code=400,
            )


def _requires_platform_vault(environment: list[Any], http_basic: list[Any]) -> bool:
    """Whether any resolved outbound credential needs ``ASTRABOX_SANDBOX_CREDENTIAL_VAULT``.

    Header delivery is the backend's own mechanism. An HTTP Basic selection
    that names no credential carries nothing to deliver.
    """

    return any(item.delivery != DELIVERY_HEADER for item in environment) or any(
        group.credentials for group in http_basic
    )


async def resolve_session_environment_credentials(
    manager: Any,
    *,
    session_id: str,
    vault_enabled: bool,
    vault_write: SandboxEgressCredentialPlan | None,
    backend: Any,
    placeholder_context: str | None = None,
    session: Mapping[str, Any] | None = None,
) -> tuple[SandboxEgressCredentialPlan | None, dict[str, str]]:
    """Compose Session outbound credentials and return only safe environment values.

    A header-delivery credential needs only ``backend``'s
    ``supports_header_placeholder_credentials``, so it joins the plan whether
    or not the platform vault is on. Every other outbound credential needs the
    vault. With the vault off there is no protected binding to revoke, so an
    HTTP Basic selection that names no credential stays out of the plan.

    ``placeholder_context`` is the context the workload's process holds its
    environment placeholders under (:data:`ENVIRONMENT_PLACEHOLDER_CONTEXT`).
    Composing environment credentials without one is refused: placeholders
    minted under another context would match nothing the process sends.
    """

    egress_kwargs: dict[str, Any] = {}
    if placeholder_context is not None:
        egress_kwargs["placeholder_context"] = placeholder_context
    if session is not None and _accepts_kwarg(
        manager.resolve_session_egress_credentials, "session"
    ):
        egress_kwargs["session"] = session
    credentials = await manager.resolve_session_egress_credentials(
        session_id,
        **egress_kwargs,
    )
    if not credentials:
        return vault_write, {}
    from astrabox.seams.egress_credentials import HTTPBasicEgressCredentialSet

    environment = [item for item in credentials if not isinstance(item, HTTPBasicEgressCredentialSet)]
    http_basic = [item for item in credentials if isinstance(item, HTTPBasicEgressCredentialSet)]
    _require_header_delivery(environment, backend=backend)
    if not vault_enabled:
        if _requires_platform_vault(environment, http_basic):
            raise APIError(
                code="SANDBOX_CREDENTIAL_VAULT_DISABLED",
                message=(
                    "The managed Agent or Assistant uses an outbound credential, "
                    "which requires protected delivery. Set "
                    "ASTRABOX_SANDBOX_CREDENTIAL_VAULT=1, or remove that credential "
                    "from the runtime binding."
                ),
                status_code=400,
            )
        http_basic = []
    if environment and not str(placeholder_context or "").strip():
        raise APIError(
            code="SANDBOX_CREDENTIAL_CONTEXT_UNAVAILABLE",
            message=(
                f"Session {session_id!r} uses environment credentials, but its "
                "runtime records no environment placeholder context, so the "
                "placeholders its process holds cannot be reproduced; the "
                "conversation needs a new sandbox."
            ),
            status_code=409,
        )
    if not environment and not http_basic:
        return vault_write, {}
    combined = merge_credential_plans(
        vault_write,
        SandboxEgressCredentialPlan(
            environment=tuple(environment),
            http_basic=tuple(http_basic),
        ),
    )
    return combined, {str(item.secret_name): str(item.placeholder) for item in environment}


def environment_credential_contract(
    plan: SandboxEgressCredentialPlan | None,
) -> list[dict[str, Any]]:
    """Persist the non-secret shape a prepared process and Vault agreed on."""

    if plan is None:
        return []
    environment = [
        {
            "credential_id": str(item.credential_id),
            "secret_name": str(item.secret_name),
            "placeholder": str(item.placeholder),
            "delivery": str(item.delivery),
            "header_name": str(item.header_name),
            "networking": dict(item.networking),
            "injection_location": dict(item.injection_location),
            "allow_insecure_http": bool(item.allow_insecure_http),
            "allowed_requests": dict(item.allowed_requests),
        }
        for item in sorted(
            plan.environment,
            key=lambda credential: (
                str(credential.secret_name),
                str(credential.credential_id),
            ),
        )
    ]
    return [
        *environment,
        *(
            {
                "type": "http_basic", "credential_id": item.credential_id,
                "url": item.url, "username": item.username,
            }
            for group in plan.http_basic
            for item in sorted(group.credentials, key=lambda credential: credential.url)
        ),
    ]


async def resolve_prepared_environment_credentials(
    template: Any,
    *,
    slot_id: str,
    vault_enabled: bool,
    vault_write: SandboxEgressCredentialPlan | None,
    backend: Any,
) -> tuple[SandboxEgressCredentialPlan | None, dict[str, str]]:
    """Compose Agent-bound outbound credentials before a Session exists.

    Header-delivery credentials join the plan whenever ``backend`` declares
    them, the platform vault on or off, so the claim finds the contract it
    composes itself. With the vault off, any other outbound credential refuses
    the prepared runtime, except under Session-bound preparation, which leaves
    those credentials to the claim.
    """

    from astrabox.seams.runtime_preparation import runtime_preparation_plan

    vault_ids = [
        str(item).strip()
        for item in (getattr(template, "credential_vault_ids", None) or [])
        if str(item or "").strip()
    ]
    if not vault_ids:
        return vault_write, {}
    from astrabox.core.service.orchestrator.vault_service import VaultService
    from astrabox.seams.egress_credentials import HTTPBasicEgressCredentialSet, workload_placeholder_context

    credentials = await VaultService().resolve_egress_credentials(
        vault_ids,
        placeholder_context=workload_placeholder_context(slot_id),
    )
    environment = [item for item in credentials if not isinstance(item, HTTPBasicEgressCredentialSet)]
    http_basic = [item for item in credentials if isinstance(item, HTTPBasicEgressCredentialSet)]
    _require_header_delivery(environment, backend=backend)
    if not vault_enabled:
        if (
            _requires_platform_vault(environment, http_basic)
            and not runtime_preparation_plan(template).session_bound
        ):
            raise APIError(
                code="AGENT_PREWARM_UNSUPPORTED",
                message=(
                    "prepared runtimes with outbound credentials require "
                    "protected credential delivery"
                ),
                status_code=409,
            )
        environment = [item for item in environment if item.delivery == DELIVERY_HEADER]
        http_basic = []
    if not environment and not http_basic:
        return vault_write, {}
    combined = merge_credential_plans(
        vault_write,
        SandboxEgressCredentialPlan(
            environment=tuple(environment),
            http_basic=tuple(http_basic),
        ),
    )
    return combined, {str(item.secret_name): str(item.placeholder) for item in environment}


def _session_log_declaration(template: Any) -> Any:
    """The engine's session-log declaration, or None when it hands one over."""

    from astrabox.core.service.orchestrator.engine.registry import get_engine_adapter

    kind = str(getattr(template, "engine_kind", "") or "").strip()
    if not kind:
        return None
    return getattr(get_engine_adapter(kind).capabilities, "session_log", None)


async def workspace_is_ready(
    box: Any, planned: tuple[tuple[str, str], ...], *, ref: Any, backend: Any,
) -> None:
    """Verify the storage medium and the backend's route for each planned mount.

    Called during workspace preparation before engine activation. The storage
    provider verifies its medium, then the box's backend verifies what its
    workspace route mounted. An empty plan needs no persistent storage. A
    nonempty plan requires an owning subject, and any failed check prevents
    use of that workspace.
    """

    if not planned:
        return
    if ref is None:
        raise RuntimeError("workspace mounts were planned without an owning subject")
    from astrabox.seams.storage import storage_provider

    provider = storage_provider()
    from astrabox.core.service.orchestrator.runtime.storage.mounts import workspace_route_for

    workspace_router = workspace_route_for(backend)
    parallel = bool(
        getattr(provider, "supports_parallel_prepare", False)
        and getattr(workspace_router, "supports_parallel_prepare", False)
    )
    if parallel and len(planned) > 1:
        async def _prepare_one(box_path: str) -> None:
            await provider.prepare(ref, box=box, box_path=box_path)
            await workspace_router.prepare(ref, box=box, box_path=box_path)

        await asyncio.gather(*(_prepare_one(box_path) for box_path, _subpath in planned))
        return
    for box_path, _subpath in planned:
        await provider.prepare(ref, box=box, box_path=box_path)
        await workspace_router.prepare(ref, box=box, box_path=box_path)


async def prepare_platform_workspace(
    manager: Any,
    sandbox: Any,
    *,
    session_id: str,
    template: Any,
    workspace_plan: Any,
    user_id: str | None,
    runtime_identity: dict[str, Any] | None,
    cwd: str,
) -> tuple[dict[str, Any] | None, str]:
    """Materialize the platform workspace before an engine is activated.

    Sandbox creation supplies any configured workspace mounts. This step owns
    the product-level preparation that is the same for every engine: establish
    the conversation identity, install the Agent's declared capabilities, and
    materialize the default repository when the workspace plan asks for it.
    Engine adapters receive the resulting identity and directory; they do not
    choose or prepare storage.
    """

    from astrabox.core.service.orchestrator.workspace import (
        workspace_from_subject_kind,
    )

    workspace = workspace_from_subject_kind(
        str(getattr(workspace_plan, "subject_kind", "") or ""),
        user_id=user_id,
        agent_id=str(getattr(workspace_plan, "agent_id", "") or "") or None,
        assistant_id=(str(getattr(workspace_plan, "assistant_id", "") or "") or None),
        engine_kind=str(getattr(workspace_plan, "engine_kind", "") or ""),
    )
    await workspace.mount_and_provision(
        manager,
        sandbox,
        template=template,
        session_id=session_id,
        user_id=user_id,
        runtime_identity=runtime_identity,
    )
    provisioned_identity = getattr(workspace, "provisioned_runtime_identity", None)
    if isinstance(provisioned_identity, dict):
        runtime_identity = {
            **(runtime_identity or {}),
            **{key: value for key, value in provisioned_identity.items() if value is not None},
        }
    realized_cwd = str((runtime_identity or {}).get("workspace_dir") or cwd).strip()
    if getattr(workspace_plan, "materialize_default_repo", False):
        await manager.clone_default_repo(
            sandbox,
            template,
            str(getattr(workspace_plan, "default_repo_target_cwd", "") or "").strip(),
            str(getattr(workspace_plan, "conversation_session_id", "") or session_id),
            runtime_identity=runtime_identity,
        )
    return runtime_identity, realized_cwd


def workspace_ref_for_subject(
    *,
    subject_kind: str,
    agent_id: str | None,
    assistant_id: str | None,
    session_id: str | None = None,
) -> Any:
    """The workspace a create-time plan belongs to, from the subject's own facts.

    The create path is the only place this is asked, so it is built from the
    subject's own facts rather than from a session row: at create there is no
    row yet, and for a prepared slot there is no conversation at all — the mount
    is the Agent's root, which is what makes the box lendable to whichever
    conversation arrives.
    """

    from astrabox.seams.storage import WorkspaceRef

    kind = str(subject_kind or "").strip()
    if kind == "assistant_runtime":
        subject_id = str(assistant_id or "").strip()
        if not subject_id:
            return None
        return WorkspaceRef(subject_kind="assistant", subject_id=subject_id)
    if kind in {"deployment_conversation", "deployment_runtime"}:
        subject_id = str(agent_id or "").strip()
        if not subject_id:
            return None
        conversation = str(session_id or "").strip() if kind == "deployment_conversation" else ""
        return WorkspaceRef(
            subject_kind="agent",
            subject_id=subject_id,
            conversation_session_id=conversation or None,
        )
    return None


async def plan_workspace_mounts(
    *,
    subject_kind: str,
    session_id: str,
    agent_id: str | None,
    assistant_id: str | None,
    user_id: str | None,
    runtime_identity: dict[str, Any] | None,
    workspace_id: str | None = None,
    engine_kind: str | None = None,
    dynamic_submounts: bool = False,
) -> tuple[tuple[str, str], ...]:
    """Plan optional workspace mounts before the box starts.

    An empty volume setting requests a temporary workspace. Native session
    recovery uses the platform database independently of this mount plan.
    """
    kind = str(subject_kind or "").strip()
    if not kind:
        return ()
    from astrabox.common.utils.settings import load_astrabox_settings
    from astrabox.core.service.orchestrator.runtime.storage import (
        ensure_workspace_id,
        plan_dynamic_runtime_root,
        plan_subject_storage_mounts,
    )

    settings = load_astrabox_settings()
    if not str(getattr(settings, "sandbox_workspace_volume", "") or "").strip():
        return ()
    if kind == "deployment_runtime" and dynamic_submounts:
        planned_dynamic = plan_dynamic_runtime_root()
        return tuple((str(box_path), str(subpath)) for box_path, subpath in planned_dynamic)
    # Resolved once, here, because it is the same question for every subject and
    # every rung: what does the platform call this workspace. Minting it further
    # in would give one box a name the next box cannot find.
    resolved = workspace_id or await ensure_workspace_id(
        subject_kind=kind,
        session_id=session_id,
        agent_id=str(agent_id or "").strip() or None,
        assistant_id=str(assistant_id or "").strip() or None,
    )
    planned = plan_subject_storage_mounts(
        subject_kind=kind,
        workspace_id=resolved,
        # The runtime settings, which is where `nas_base_path` lives — the
        # process-wide `config.settings` object is a different one and does not
        # carry it.
        settings=settings,
        agent_id=str(agent_id or "").strip() or None,
        assistant_id=str(assistant_id or "").strip() or None,
        user_id=str(user_id or "").strip() or None,
        engine_kind=str(engine_kind or "").strip() or None,
        runtime_identity=runtime_identity,
    )
    return tuple((str(box_path), str(subpath)) for box_path, subpath in planned)


def _with_provider_model_credential_id(
    runtime_identity: Mapping[str, Any] | None,
    *,
    template: Any,
    session_id: str,
    prepared_manifest: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Populate ``model_credential_id`` when the preparation provider owns model credentials."""
    from astrabox.seams.runtime_preparation import runtime_preparation_plan

    if runtime_preparation_plan(template).model_credential_delivery != "provider":
        return dict(runtime_identity) if runtime_identity is not None else None
    model_identity = (
        str(prepared_manifest["slot_id"])
        if prepared_manifest is not None and prepared_manifest["engine_initialized"]
        else session_id
    )
    return {**dict(runtime_identity or {}), "model_credential_id": model_identity}


async def _assemble_provisioned_sandbox(
    sandbox: Any,
    *,
    manager: Any,
    backend_adapter: Any,
    sandbox_id: str,
    session_id: str,
    template: Any,
    workspace_plan: Any,
    runtime_identity: dict[str, Any] | None,
    cwd: str,
    credential: str,
    session_log: Any,
    mcp_vault_write: Any = None,
    vault_enabled: bool = False,
    runtime_env: Mapping[str, str] | None = None,
    prepared_manifest: dict[str, Any] | None = None,
    runner_endpoint: SandboxEndpoint | None = None,
    expires_at: datetime | None = None,
    prepared_session: Any = None,
    runner_link: Any = None,
    session: Mapping[str, Any] | None = None,
) -> ProvisionedEngineSandbox:
    """The tenancy-agnostic tail: transcript restore, then the result.

    Both provisioning paths end here — a box of the conversation's own and
    a placement in its Agent's shared box — because what happens after a
    box exists does not depend on how it came to exist: an engine that
    rebuilds its conversation from a file needs that file back before
    anything asks it to rejoin, wherever its home is.
    """

    runtime_identity = _with_provider_model_credential_id(
        runtime_identity,
        template=template,
        session_id=session_id,
        prepared_manifest=prepared_manifest,
    )
    resume_key = str(getattr(workspace_plan, "resume_engine_session_key", "") or "").strip()
    honoured_resume_key: str | None = resume_key or None
    if session_log is not None and resume_key:
        # A new box for a conversation that already exists. Its engine rebuilds
        # that conversation from a file it expects to find, so the file goes
        # back before anything asks the engine to rejoin — after that, the
        # engine has already answered that it knows no such conversation.
        identity_home = str((runtime_identity or {}).get("home_dir") or "").strip()
        restored = await transcript_mirror.restore_mirrored_logs(
            sandbox,
            session_id,
            namespace=session_log.namespace,
            # Resolve the log root with this conversation's runtime identity so
            # shared-tenancy restore writes into the correct private home.
            root=session_log.rendered_root(home=identity_home),
            owner=str((runtime_identity or {}).get("linux_user") or "").strip() or None,
        )
        if not restored:
            # Nothing was ever mirrored for this conversation, so there is no
            # history to lose and no file for the engine to find. Naming the
            # planned key anyway would make the engine refuse the box outright
            # (Codex: `no rollout found for thread id`; pi exits with `No
            # session found matching`), which ends the session instead of
            # answering the next message. The box starts a fresh conversation
            # and the engine mints its own key; this line is the only place that
            # observes it, so it is logged rather than silent.
            logger.warning(
                "session %s carries resume key %s but the transcript store "
                "holds nothing to put back; starting a new %s conversation in "
                "this box",
                session_id,
                resume_key,
                str(getattr(template, "engine_kind", "") or "unknown"),
            )
            honoured_resume_key = None

    return ProvisionedEngineSandbox(
        sandbox=sandbox,
        sandbox_id=sandbox_id,
        runtime_identity=runtime_identity,
        cwd=cwd,
        model_credential=credential,
        mcp_vault_write=mcp_vault_write,
        prepare_engine_input=session_credential_refresher(
            manager,
            session_id=session_id,
            template=template,
            backend_adapter=backend_adapter,
            sandbox=sandbox,
            runtime_identity=runtime_identity,
            initial_credential_plan=mcp_vault_write,
            vault_enabled=vault_enabled,
            session=session,
        ),
        resume_session_key=honoured_resume_key,
        runtime_env=dict(runtime_env or {}),
        prepared_manifest=prepared_manifest,
        runner_endpoint=runner_endpoint,
        expires_at=expires_at,
        prepared_session=prepared_session,
        runner_link=runner_link,
    )


ENGINE_ENV_FILE_NAME = ".astrabox-engine-env"
SERVICE_CREDENTIAL_FILE_NAME = ".astrabox-service-credential"


def engine_service_credential(
    request: EngineSandboxRequest, runtime_identity: dict[str, Any] | None
) -> str | None:
    """Authenticate one physical runtime without binding it to its future claimant."""
    identity = dict(runtime_identity or {})
    if not request.isolated_service_auth or identity.get("sandbox_tenancy") != "agent":
        return None
    subject = [
        str(identity.get(key) or "").strip()
        for key in ("sandbox_id", "isolated_session_id")
    ]
    if not all(subject):
        raise RuntimeError(
            "isolated service authentication requires a complete runtime identity"
        )
    from astrabox.core.service.orchestrator.platform_secret import (
        derive_platform_key,
        platform_secret_root,
    )

    return derive_platform_key(
        platform_secret_root(),
        domain="astrabox-isolated-runtime-control",
        subject=json.dumps(subject, separators=(",", ":")),
    ).hex()


def in_box_service_token(
    *,
    purpose: str,
    sandbox_id: str,
    runtime_identity: Mapping[str, Any] | None,
) -> str:
    """The credential one in-box service demands of the host for one seat.

    Keyed by the deployment's own secret (:func:`derive_platform_key` under
    :func:`platform_secret_root`), so a peer that knows every platform id —
    session, sandbox, account — still cannot compute it. That peer exists: on
    Kubernetes a sandbox Pod has no ingress policy of OpenSandbox's making, so
    any pod in the cluster can route to its ports, and under the shared
    tenancy sibling conversations share the box's network namespace.

    The subject is what stays fixed from a slot's preparation through every
    later connection to it: the box, and the account and home the service
    runs as. So preparation, a claim and a reconnect after a server restart
    all compute the same value, and nothing stores it.
    """

    identity = dict(runtime_identity or {})
    subject = [
        str(sandbox_id or "").strip(),
        str(identity.get("linux_user") or "").strip(),
        str(identity.get("home_dir") or "").strip(),
    ]
    if not all(subject):
        raise RuntimeError(
            f"the {purpose} credential requires the sandbox id and the "
            "runtime account and home"
        )
    from astrabox.core.service.orchestrator.platform_secret import (
        derive_platform_key,
        platform_secret_root,
    )

    return derive_platform_key(
        platform_secret_root(),
        domain=f"astrabox-{purpose}",
        subject=json.dumps(subject, separators=(",", ":")),
    ).hex()


async def deliver_in_box_service_token(
    sandbox: Any,
    runtime_identity: Mapping[str, Any] | None,
    *,
    file_name: str,
    token: str,
) -> None:
    """Write one in-box service's credential into its seat's home.

    The service reads it on each connection, because it starts before any
    credential exists and admits nothing until the file does. Written where a
    seat is first set up — its preparation, or a start that claimed nothing —
    and kept for the life of the box, so a claim or a reconnect presents the
    derived value without writing again. Owner-only, like the rest of that home.
    """

    identity = dict(runtime_identity or {})
    home_dir = str(identity.get("home_dir") or "").strip()
    linux_user = str(identity.get("linux_user") or "").strip()
    if not home_dir or not linux_user:
        raise RuntimeError(
            f"the seat carries no home or account to deliver {file_name} into"
        )
    await sandbox.files.write_bytes(
        f"{home_dir.rstrip('/')}/{file_name}",
        token.encode("ascii"),
        mode=0o600,
        owner=linux_user,
        group=linux_user,
    )


async def write_engine_env_file(
    sandbox: Any,
    *,
    request: "EngineSandboxRequest",
    credential: str,
    cwd: str,
    runtime_identity: dict[str, Any],
    owner_label: str,
    additional_env: Mapping[str, str] | None = None,
) -> None:
    """Write one conversation seat's engine environment into its home.

    The ONE composer for both writers — the live shared placement and a
    prewarmed slot's mint. A second hand-rolled copy is how the two paths
    drift: the slot's serve-conversation sources this file at pre-start, so a
    key present on one path and absent on the other fails only when pooling
    is switched on. The credential is whatever the caller resolved — a real
    value on the live path, the slot's vault placeholder on the mint path —
    and the file never needs rewriting on claim, because the egress sidecar
    substitutes placeholders per request.
    """

    engine_env: dict[str, str] = {
        **{str(key): str(value) for key, value in dict(request.env).items()},
        **{str(key): str(value) for key, value in dict(additional_env or {}).items()},
        **({request.credential_env_var: credential} if request.credential_env_var else {}),
        **({request.cwd_env_var: cwd} if request.cwd_env_var else {}),
    }
    home_dir = str(runtime_identity.get("home_dir") or "").strip()
    linux_user = str(runtime_identity.get("linux_user") or "").strip()
    if not home_dir or not linux_user:
        raise RuntimeError(
            f"{owner_label} placement carries no home/account to "
            "deliver the engine environment into"
        )
    service_credential = engine_service_credential(request, runtime_identity)
    if service_credential is not None:
        await sandbox.files.write_bytes(
            f"{home_dir.rstrip('/')}/{SERVICE_CREDENTIAL_FILE_NAME}",
            service_credential.encode("ascii"),
            mode=0o600,
            owner=linux_user,
            group=linux_user,
        )
    body = "".join(
        f"export {key}={shlex.quote(value)}\n" for key, value in sorted(engine_env.items())
    ).encode("utf-8")
    await sandbox.files.write_bytes(
        f"{home_dir.rstrip('/')}/{ENGINE_ENV_FILE_NAME}",
        body,
        mode=0o600,
        owner=linux_user,
        group=linux_user,
    )


def engine_create_spec(
    *,
    backend: Any,
    session_id: str,
    assignment_id: str,
    template: Any,
    request: EngineSandboxRequest,
    cwd: str,
    credential: str,
    mirror_env: Mapping[str, str],
    runtime_env: Mapping[str, str],
    network_policy: Any,
    permission_level: str,
    vault_write: Any,
    planned_mounts: tuple[tuple[str, str], ...],
    callback_url: str | None,
    shared: bool,
    assistant: bool = False,
) -> SandboxCreateSpec:
    """What a box must BE, separate from where it comes from.

    The platform answers the second question — claim a prepared unit, place a
    conversation in its Agent's box, or create a box — and only the create needs
    this recipe. It is composed once for every engine and every placement so
    boxes of the same RuntimeProfile cannot disagree on their boot environment or
    durable mounts. ``backend``, the provider that creates the box, fits the
    resource recipe to what its runtime can honour.
    """

    resource_limits, resource_requests = backend.fit_resources(
        *sandbox_create_resources(template, shared=shared, assistant=assistant)
    )
    container_engine = resolve_sandbox_container_engine(template)
    return SandboxCreateSpec(
        session_id=session_id,
        assignment_id=assignment_id,
        environment_name=get_settings().environment_name,
        resource_limits=resource_limits,
        resource_requests=resource_requests,
        image=resolve_runtime_template_name(template),
        entrypoint=tuple(request.entrypoint),
        cwd=cwd,
        env={
            **sandbox_boot_env(shared=shared, container_engine=container_engine),
            **dict(request.env),
            **dict(mirror_env),
            **dict(runtime_env),
            **({request.credential_env_var: credential} if request.credential_env_var else {}),
            **({request.cwd_env_var: cwd} if request.cwd_env_var else {}),
        },
        publish_ports=tuple(request.publish_ports),
        wait_for_inbox_service_port=request.wait_for_inbox_service_port,
        # Every box the platform hands to a conversation has commands run in it
        # before its engine starts — the mount check, the workspace
        # provisioning, the identity script. Proving the channel at create puts
        # that failure where the box is still just a box, instead of in the
        # first thing that tried to use it.
        requires_command_channel=True,
        death_callback_url=callback_url,
        network_policy=network_policy,
        permission_level=permission_level,
        container_engine=container_engine,
        networks=resolve_sandbox_networks(template),
        shared_mounts=resolve_sandbox_mounts(template),
        vault_write=vault_write,
        workspace_mounts=planned_mounts,
    )


async def create_shared_agent_sandbox(
    backend_adapter: Any,
    *,
    assignment_id: str,
    template: Any,
    request: EngineSandboxRequest,
    runtime_identity: dict[str, Any],
    cwd: str,
    credential: str,
    runtime_env: Mapping[str, str],
    network_policy: Any,
    vault_write: Any,
    on_created: Callable[[str], Awaitable[None]] | None = None,
) -> tuple[Any, str]:
    """Create and prove the Agent-owned base box for shared placement.

    This is the only create recipe for that box, whether a Session needs the
    first one now or the platform prepares it before any Session exists.  The
    provider receives one complete create request and never decides whether
    the box should be shared, prepared, or claimed.
    """

    agent_id = str(getattr(template, "agent_id", "") or "").strip()
    if not agent_id:
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message="shared Agent-box creation requires an Agent id",
            status_code=500,
        )
    from astrabox.core.service.orchestrator.runtime.storage.mounts import (
        route_supports_dynamic_submounts,
    )

    planned_mounts = await plan_workspace_mounts(
        subject_kind="deployment_runtime",
        session_id="",
        agent_id=agent_id,
        assistant_id=None,
        user_id=None,
        runtime_identity=runtime_identity,
        dynamic_submounts=route_supports_dynamic_submounts(backend_adapter),
    )
    workspace_ref = workspace_ref_for_subject(
        subject_kind="deployment_runtime",
        agent_id=agent_id,
        assistant_id=None,
    )
    from astrabox.core.service.orchestrator.agent.runtime_generation import (
        agent_runtime_owner_id,
    )

    candidate = await create_sandbox_with_storage(
        backend_adapter,
        engine_create_spec(
            backend=backend_adapter,
            session_id=agent_runtime_owner_id(agent_id),
            assignment_id=assignment_id,
            template=template,
            request=request,
            cwd=cwd,
            credential=credential,
            mirror_env={},
            runtime_env=runtime_env,
            network_policy=network_policy,
            permission_level=resolve_sandbox_permission_level(template),
            vault_write=vault_write,
            planned_mounts=planned_mounts,
            callback_url=None,
            shared=True,
        ),
        reason="agent-shared",
        agent_id=agent_id,
    )
    candidate_id = extract_sandbox_id(candidate)
    try:
        if on_created is not None:
            await on_created(candidate_id)
        await workspace_is_ready(
            candidate, planned_mounts, ref=workspace_ref, backend=backend_adapter,
        )
    except BaseException:
        destruction = await backend_adapter.confirm_destroyed(candidate_id)
        if not destruction.confirmed:
            logger.error(
                "shared Agent-box candidate cleanup was not confirmed: sandbox=%s detail=%s",
                candidate_id,
                destruction.detail,
            )
        raise
    return candidate, candidate_id


async def _provision_shared_conversation(
    manager: Any,
    backend_adapter: Any,
    *,
    session_id: str,
    assignment_id: str,
    template: Any,
    workspace_plan: Any,
    user_id: str | None,
    request: EngineSandboxRequest,
    runtime_identity: dict[str, Any],
    cwd: str,
    credential: str,
    runtime_env: Mapping[str, str],
    network_policy: Any,
    vault_write: Any,
    session_log: Any,
    progress_callback: Callable[[str], Awaitable[None]] | None = None,
    recover_assignment: bool = False,
) -> tuple[Any, str, dict[str, Any], SandboxEndpoint]:
    """Place one conversation into its Agent's shared box and start its service.

    The Agent-shared tenancy is a platform capability — an application of
    OpenSandbox isolated sessions — so the placement recipe lives here once,
    for every engine this module provisions, instead of being copied into
    each adapter. The platform owns the box decision and isolated-session
    placement; the engine contributes only its launch line
    (``shared_conversation_service_launch``) and its process environment
    (:class:`EngineSandboxRequest`), which cannot ride box-create env here —
    the box may predate this Session — and so is written into the
    conversation's home for the launch script to source, the same channel
    the deferred mirror target already uses.

    Returns ``(sandbox_handle, sandbox_id, runtime_identity, service_uri)`` with the
    identity carrying the realized placement (box, uid/gid, isolated
    sessions); the caller's transcript-restore and result assembly are
    tenancy-agnostic and continue on top.
    """

    from astrabox.core.service.orchestrator.runtime.conversation_identity import (
        conversation_identity_from_plan,
    )
    from astrabox.core.service.orchestrator.runtime.shared_sandbox_lease import (
        SharedSandboxLease,
    )
    from astrabox.persistence.repository.agent_repository import AgentRepository

    # A claimed slot's account and paths were named before its Session existed.
    # Retain that complete filesystem identity on re-borrow: combining its UID
    # with a newly rendered username collides with the account in a shared box.
    persisted = await SessionRepository().get_session(session_id)
    persisted_identity = (
        (persisted or {}).get("runtime_identity") if isinstance(persisted, dict) else None
    )
    if isinstance(persisted_identity, dict):
        for key in (
            "linux_user", "home_dir", "workspace_dir", "workspace_source_dir",
            "file_root_dir", "file_root_source_dir", "config_dir", "cache_dir",
            "temp_dir", "uid", "gid",
        ):
            value = persisted_identity.get(key)
            if value is not None:
                runtime_identity[key] = value
        from astrabox.core.service.orchestrator.runtime.runtime_profile import (
            assert_identity_boundary_complete,
            plan_capabilities,
        )

        capability_plan = plan_capabilities(template, runtime_identity)
        assert_identity_boundary_complete(runtime_identity, capability_plan)
        runtime_identity["capability_plan"] = capability_plan
    conversation = conversation_identity_from_plan(runtime_identity, workspace_plan)
    if conversation is None:
        raise RuntimeError(
            f"session {session_id!r} resolved the agent tenancy but its "
            "identity plan carries no shareable conversation (agent/home/"
            "workspace incomplete); refusing a placement that would guess"
        )
    agent_id = str(getattr(template, "agent_id", "") or "").strip()
    if not agent_id:
        raise RuntimeError(f"session {session_id!r} resolved Agent tenancy without an Agent id")
    from astrabox.core.service.orchestrator.runtime.storage.mounts import (
        attach_shared_conversation_workspace,
        detach_shared_conversation_workspace,
    )

    async def _attach_submount(target_sandbox_id: str, uid: int) -> None:
        await attach_shared_conversation_workspace(
            backend=backend_adapter,
            sandbox_id=target_sandbox_id,
            session_id=session_id,
            agent_id=agent_id,
            runtime_identity=runtime_identity,
            persisted_session=persisted,
            uid=uid,
            gid=uid,
        )

    async def _rollback_submount(target_sandbox_id: str, _uid: int) -> None:
        await detach_shared_conversation_workspace(
            backend=backend_adapter,
            sandbox_id=target_sandbox_id,
            runtime_identity=runtime_identity,
        )

    lease = SharedSandboxLease(
        agent_repo=AgentRepository(),
        provider=backend_adapter,
    )
    placed = None
    candidate_allocation: SandboxAllocation | None = None
    if not recover_assignment:
        placed = await lease.place_in_agent_box(
            agent_id=agent_id,
            home_dir=str(getattr(conversation, "home_dir", "") or ""),
            workspace_dir=str(getattr(conversation, "workspace_dir", "") or ""),
            workspace_source_dir=str(getattr(conversation, "workspace_source_dir", "") or ""),
            expected_runtime_generation=str(
                getattr(template, "runtime_generation", "") or ""
            ).strip()
            or None,
            expected_sandbox_generation=str(
                getattr(template, "sandbox_generation", "") or ""
            ).strip()
            or None,
            session_id=session_id,
            requested_uid=(
                int(runtime_identity["uid"]) if runtime_identity.get("uid") is not None else None
            ),
            before_open_session=_attach_submount,
            on_open_session_failed=_rollback_submount,
        )
    candidate: Any | None = None
    candidate_id = ""
    create_seam_carried_vault = False
    if placed is None:
        # No Agent box has room. The platform creates one complete candidate,
        # including the Agent-owned durable root, then atomically offers it to
        # the Agent row. Boxes in the Agent's client pool are full of prepared
        # seats and reach a conversation only through a seat claim, so a cold
        # conversation never takes one. A correlated create recovery converges
        # on its existing box through the same create contract.
        candidate, candidate_id = await create_shared_agent_sandbox(
            backend_adapter,
            assignment_id=assignment_id,
            template=template,
            request=request,
            runtime_identity=runtime_identity,
            cwd=cwd,
            credential=credential,
            runtime_env=runtime_env,
            network_policy=network_policy,
            vault_write=vault_write,
        )
        # ``vault_write`` is part of SandboxCreateSpec's required result,
        # including when a provider converges an exact-assignment replay
        # onto its existing resource. The create seam has therefore
        # established this candidate's Vault before returning it.
        create_seam_carried_vault = True
        recorded = (persisted or {}).get("startup_allocation")
        if isinstance(recorded, dict) and recorded.get("sandbox_id") == candidate_id:
            candidate_allocation = SandboxAllocation.from_record(recorded)
        try:
            placed = await lease.place_in_agent_box(
                agent_id=agent_id,
                home_dir=str(getattr(conversation, "home_dir", "") or ""),
                workspace_dir=str(getattr(conversation, "workspace_dir", "") or ""),
                workspace_source_dir=str(getattr(conversation, "workspace_source_dir", "") or ""),
                candidate=candidate_id,
                expected_runtime_generation=str(
                    getattr(template, "runtime_generation", "") or ""
                ).strip()
                or None,
                expected_sandbox_generation=str(
                    getattr(template, "sandbox_generation", "") or ""
                ).strip()
                or None,
                session_id=session_id,
                requested_uid=(
                    int(runtime_identity["uid"])
                    if runtime_identity.get("uid") is not None
                    else None
                ),
                before_open_session=_attach_submount,
                on_open_session_failed=_rollback_submount,
            )
            if placed is None:
                raise APIError(
                    code="SANDBOX_ISOLATION_UNSUPPORTED",
                    message=(
                        f"sandbox {candidate_id!r} cannot host the Agent-shared "
                        "conversation requested by this RuntimeProfile"
                    ),
                    status_code=409,
                )
        except BaseException:
            agent_row = await AgentRepository().get_agent(agent_id)
            published = str((agent_row or {}).get("sandbox_id") or "").strip()
            if published != candidate_id:
                destruction = await backend_adapter.confirm_destroyed(candidate_id)
                if not destruction.confirmed:
                    logger.error(
                        "unadopted Agent-box candidate survived failed placement: "
                        "sandbox=%s detail=%s",
                        candidate_id,
                        destruction.detail,
                    )
            raise

    sandbox_id = str(placed.sandbox_id)
    isolated_session_ids = tuple(
        str(value or "").strip()
        for value in (
            placed.isolated_session_id,
            placed.terminal_isolated_session_id,
        )
        if str(value or "").strip()
    )
    allocation = SandboxAllocation(
        sandbox_id=sandbox_id,
        sandbox_backend=str(backend_adapter.name),
        scope="isolated_sessions",
        isolated_session_ids=isolated_session_ids,
    )
    unused_candidate_id = (
        candidate_id
        if candidate is not None and candidate_id and candidate_id != sandbox_id
        else ""
    )
    try:
        # Placement has already opened both isolated sessions. Name that exact
        # scope before any later provider or workspace operation can fail. The
        # manager remembers the allocation before its durable write, so even a
        # failed record is released by startup rollback without guessing at the
        # longer-lived Agent box.
        if candidate_allocation is not None:
            await manager.record_startup_allocation(
                session_id, allocation, replaces=candidate_allocation,
            )
        else:
            await manager.record_startup_allocation(session_id, allocation)
    finally:
        if unused_candidate_id and candidate_allocation is None:
            # Another concurrent creator won the Agent-row CAS. Its box is the
            # one this Session joined; this unpublished candidate has no owner.
            # Cleanup is independent of connect and of allocation persistence:
            # neither failure may strand the candidate.
            destruction = await backend_adapter.confirm_destroyed(unused_candidate_id)
            if not destruction.confirmed:
                raise APIError(
                    code="SANDBOX_CLEANUP_UNCONFIRMED",
                    message=(
                        f"unused Agent-box candidate {unused_candidate_id!r} could not "
                        f"be destroyed: {destruction.detail}"
                    ),
                    status_code=502,
                    data={"leaked_sandbox_id": unused_candidate_id},
                )

    if candidate is not None and candidate_id == sandbox_id:
        sandbox = candidate
    else:
        sandbox = await backend_adapter.connect(sandbox_id)
    if vault_write is not None and not (
        create_seam_carried_vault
        and candidate is sandbox
        and candidate_id == sandbox_id
    ):
        await backend_adapter.apply_credential_vault(
            sandbox,
            vault_write=vault_write,
            create_if_missing=False,
        )
    runtime_identity = {
        **runtime_identity,
        "sandbox_id": sandbox_id,
        "uid": int(placed.uid),
        "gid": int(placed.gid),
        "isolated_session_id": str(placed.isolated_session_id),
        "terminal_isolated_session_id": str(placed.terminal_isolated_session_id),
    }
    if progress_callback is not None:
        with contextlib.suppress(Exception):
            await progress_callback("mounting_nas")
    runtime_identity, cwd = await prepare_platform_workspace(
        manager,
        sandbox,
        session_id=session_id,
        template=template,
        workspace_plan=workspace_plan,
        user_id=user_id,
        runtime_identity=runtime_identity,
        cwd=cwd,
    )

    # The engine's process environment, sourced by its launch script. It
    # cannot ride the box (which may predate this Session) and there is no
    # host-config channel on this path, so the home — created by the
    # placement above, owned by the conversation account — is the channel.
    await write_engine_env_file(
        sandbox,
        request=request,
        credential=credential,
        cwd=cwd,
        runtime_identity=runtime_identity,
        owner_label=f"session {session_id!r}",
        additional_env=runtime_env,
    )
    home_dir = str(runtime_identity.get("home_dir") or "").strip()
    linux_user = str(runtime_identity.get("linux_user") or "").strip()

    if session_log is not None:
        # A mirror-file engine's per-conversation relay starts with the
        # launch below and reads its destination from the deferred target
        # file in this home (the launch script names it); written first so
        # the relay's fail-loud grace clock never starts in a healthy
        # placement.
        await transcript_mirror.bind_mirror_target(
            sandbox,
            manager,
            session_id,
            target_file=f"{home_dir.rstrip('/')}/.astrabox-mirror-target",
            owner=linux_user,
        )

    # Starts (or adopts) this conversation's own service through the engine's
    # launch declaration and waits for its port to listen. Endpoint resolution
    # is platform work too: the engine receives a ready address, not a provider
    # handle it must interpret.
    from astrabox.core.service.orchestrator.engine.registry import (
        get_engine_adapter,
    )
    from astrabox.core.service.orchestrator.engine.runtime_profiles import (
        runner_port_for_uid,
    )

    engine_kind = str(getattr(template, "engine_kind", "") or "").strip()
    adapter = get_engine_adapter(engine_kind)
    runner_port = int(
        await lease.start_runner(
            placed,
            launch=adapter.shared_conversation_service_launch(
                home=placed.home_dir,
                workspace=placed.workspace_dir,
                port=runner_port_for_uid(placed.uid),
            ),
            engine_label=engine_kind,
        )
    )
    runner_endpoint = await resolve_sandbox_endpoint(sandbox, runner_port)
    return sandbox, sandbox_id, runtime_identity, runner_endpoint


async def require_engine_sandbox_permission(
    sandbox: Any,
    *,
    sandbox_id: str,
    template: Any,
) -> None:
    """Require a connected box to attest the RuntimeProfile's current grant."""

    from astrabox.seams.sandbox import sandbox_for_sandbox

    permission_level = resolve_sandbox_permission_level(template)
    if permission_level == SANDBOX_PERMISSION_LEVEL_DEFAULT:
        return
    if permission_level not in SANDBOX_PERMISSION_LEVELS:
        raise APIError(
            code="UNSUPPORTED_SANDBOX_PERMISSION_LEVEL",
            message=(
                f"sandbox_permission_level {permission_level!r} is not one of "
                f"{', '.join(repr(item) for item in SANDBOX_PERMISSION_LEVELS)}"
            ),
            status_code=409,
        )
    provider = sandbox_for_sandbox(sandbox)
    if provider is None:
        raise APIError(
            code="UNSUPPORTED_SANDBOX_PERMISSION_LEVEL",
            message=(
                f"sandbox {sandbox_id!r} cannot be mapped to a provider that "
                f"can attest sandbox_permission_level {permission_level!r}"
            ),
            status_code=409,
        )
    supported = tuple(
        getattr(
            provider,
            "supported_permission_levels",
            (SANDBOX_PERMISSION_LEVEL_DEFAULT,),
        )
    )
    if permission_level not in supported:
        raise APIError(
            code="UNSUPPORTED_SANDBOX_PERMISSION_LEVEL",
            message=(
                f"sandbox backend {provider.name!r} cannot attest "
                f"sandbox_permission_level {permission_level!r}"
            ),
            status_code=409,
        )
    if permission_level == SANDBOX_PERMISSION_LEVEL_ADVANCED:
        reported = await provider.read_isolation_capability(sandbox_id)
        if reported.available:
            return
        raise APIError(
            code="SANDBOX_ISOLATION_UNSUPPORTED",
            message=(
                f"sandbox {sandbox_id!r} does not provide the requested "
                f"'advanced' permission level: "
                f"{reported.detail or 'isolation capability unavailable'}"
            ),
            status_code=409,
            data={
                "sandbox_id": sandbox_id,
                "sandbox_permission_level": permission_level,
            },
        )
    # No registered in-tree provider reaches this branch. Keep the refusal
    # explicit: supporting a value and proving it are separate contracts.
    raise APIError(
        code="UNSUPPORTED_SANDBOX_PERMISSION_LEVEL",
        message=(
            f"sandbox backend {provider.name!r} does not expose an attestation "
            f"for sandbox_permission_level {permission_level!r}"
        ),
        status_code=409,
    )


async def connect_engine_sandbox(
    manager: Any,
    *,
    sandbox_id: str,
    template: Any,
) -> Any:
    """Reattach an engine only after its running box proves the requested grant.

    A persisted sandbox id proves identity, not posture. The RuntimeProfile may
    have changed since this box was created, and a provider pool recipe may
    have drifted independently. Reattachment therefore asks the running box
    the same question the create path asks before an engine can use it.
    """

    sandbox = await manager.connect_sandbox_only(sandbox_id)
    try:
        await require_engine_sandbox_permission(
            sandbox,
            sandbox_id=sandbox_id,
            template=template,
        )
        return sandbox
    except BaseException:
        with contextlib.suppress(Exception):
            await sandbox.close()
        raise


async def claim_prepared_engine_sandbox(
    manager: Any,
    *,
    session_id: str,
    assignment_id: str,
    template: Any,
    workspace_plan: Any,
    user_id: str | None,
    request: EngineSandboxRequest,
    backend_adapter: Any,
    credential: str,
    mcp_vault_write: SandboxEgressCredentialPlan | None,
    vault_enabled: bool,
    session_log: Any,
    prepared_claim: dict[str, Any] | None = None,
    claimed_sandbox: Any = None,
    claimed_expires_at: datetime | None = None,
    allocation_recorded: bool = False,
    session: Mapping[str, Any] | None = None,
    model_access: Any | None = None,
    workspace_id: str | None = None,
    pool_workspace_id: str | None = None,
) -> ProvisionedEngineSandbox | None:
    """Claim one platform-prepared unit, or report that none is available.

    This function owns the entire hand-off before engine activation: the Agent
    manifest CAS, provider identity adoption, durable cleanup record, credential
    re-point, workspace proof, transcript target, and prepared-runner endpoint.
    An adapter receives only the resulting box and its own opaque evidence.
    """
    from astrabox.seams.runtime_preparation import runtime_preparation_plan
    from astrabox.core.service.orchestrator.agent.client_pool import prepared_capacity


    if not prepared_runtime_serves(template):
        # Prepared native processes froze their platform MCP servers before any Session existed.
        logger.info(
            "%s Session %s is given other platform tools than a prepared runtime holds; it starts its own",
            getattr(template, "session_source_type", None), session_id,
        )
        return None

    if (
        (
            str(getattr(workspace_plan, "resume_engine_session_key", "") or "").strip()
            or bool(str(workspace_id or (session or {}).get(WORKSPACE_ID_FIELD) or "").strip())
        )
        and str(load_astrabox_settings().sandbox_workspace_volume or "").strip()
        and prepared_claim is None
    ):
        # Only a dedicated entry can be rebound before delivery. A returning
        # shared session keeps its persisted workspace and uid on the cold path.
        return None
    agent_id = str(getattr(template, "agent_id", "") or "").strip()
    generation = str(getattr(template, "runtime_generation", "") or "").strip()
    if not agent_id or not generation or (prepared_claim is None and prepared_capacity(template) <= 0):
        return None

    from astrabox.core.service.orchestrator.agent.prepared_boxes import (
        PLACEMENT_CONVERSATION_BOX,
        adopt_claimed_box,
    )
    from astrabox.core.service.orchestrator.agent.prepared_slots import (
        claim_prepared_seat,
        repoint_slot_gateway_credential,
    )

    claimed = prepared_claim
    if claimed is None:
        claimed = await claim_prepared_seat(
            template,
            session_id=session_id,
            runtime_manager=manager,
        )
    if claimed is None:
        # This Session paid the cold-start cost because eligible prepared
        # capacity was empty; the client pool replenishes on its own.
        from astrabox.core.service.orchestrator.agent.prepared_capacity import (
            record_prepared_capacity_miss,
        )

        # Only an Agent-shared box's seat is claimed here; a conversation box
        # arrives as ``prepared_claim`` from its own pool.
        await record_prepared_capacity_miss(
            agent_id, tenancy=SANDBOX_TENANCY_AGENT, session_id=session_id
        )
        return None
    expected_engine = str(getattr(template, "engine_kind", "") or "").strip()
    actual_engine = str(claimed.get("engine_kind") or "").strip()
    if actual_engine != expected_engine:
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message=(
                f"prepared runtime belongs to engine {actual_engine!r}, not "
                f"the selected engine {expected_engine!r}"
            ),
            status_code=409,
        )
    slot_id = str(claimed.get("slot_id") or "").strip()
    if not slot_id:
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message="claimed prepared runtime carries no workload id",
            status_code=500,
        )
    environment_plan, claimed_runtime_env = (
        await resolve_session_environment_credentials(
            manager,
            session_id=session_id,
            vault_enabled=vault_enabled,
            vault_write=None,
            backend=backend_adapter,
            placeholder_context=workload_placeholder_context(slot_id),
            session=session,
        )
    )
    expected_environment_contract = claimed.get("environment_credential_contract")
    if not isinstance(expected_environment_contract, list):
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message=(
                "claimed prepared runtime carries no environment-credential "
                "contract"
            ),
            status_code=409,
        )
    current_environment_contract = environment_credential_contract(environment_plan)
    prepared_runtime_env = claimed.get("runtime_env")
    # The box's egress policy was frozen with its inventory either way; only a
    # process born in inventory also froze its environment.
    if expected_environment_contract != current_environment_contract or (
        claimed["engine_initialized"]
        and (
            not isinstance(prepared_runtime_env, dict)
            or prepared_runtime_env != claimed_runtime_env
        )
    ):
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message=(
                "the Session's protected environment credentials no longer "
                "match the process and network policy frozen into this "
                "prepared runtime"
            ),
            status_code=409,
        )

    placement = str(claimed.get("placement") or "")
    identity = dict(claimed.get("runtime_identity") or {})
    identity["session_id"] = session_id
    sandbox_id = str(claimed.get("sandbox_id") or "").strip()
    identity["sandbox_id"] = sandbox_id
    if bool(claimed.get("gateway_substitution")):
        # The process in a prepared unit keeps spending the placeholder it was
        # born with. Persist which platform credential scope backs that
        # placeholder so a later host can reconstruct the same Vault binding
        # without the now-consumed prepared manifest.
        identity["credential_slot_id"] = str(claimed.get("slot_id") or "")
    if placement == PLACEMENT_CONVERSATION_BOX:
        sandbox = claimed_sandbox
        if sandbox is None:
            sandbox = await adopt_claimed_box(
                template,
                claimed,
                session_id=session_id,
                assignment_id=assignment_id,
            )
        allocation = SandboxAllocation(
            sandbox_id=sandbox_id,
            sandbox_backend=str(backend_adapter.name),
            scope="sandbox",
        )
    elif placement == "shared_slot":
        if not str(identity.get("home_dir") or "").strip() or not str(
            identity.get("linux_user") or ""
        ).strip():
            raise APIError(
                code="AGENT_PREWARM_CONFIG_INVALID",
                message="claimed shared slot carries no home/account identity",
                status_code=500,
            )
        try:
            sandbox = await backend_adapter.connect(sandbox_id)
        except APIError as exc:
            if exc.code != "SANDBOX_GONE":
                raise
            # SANDBOX_GONE also describes paused or outdated wiring. Only
            # control-plane absence permits abandoning this prepared claim
            # and continuing through the ordinary cold allocation path.
            probe = await backend_adapter.probe(sandbox_id)
            if probe.probe_status != SANDBOX_LIFECYCLE_PROBE_NOT_FOUND:
                raise
            from astrabox.persistence.repository.agent_repository import AgentRepository

            await AgentRepository().clear_resident_sandbox_binding(
                agent_id, sandbox_id=sandbox_id,
                sandbox_backend=str(backend_adapter.name),
            )
            await _discard_failed_prepared_claim(
                manager, session_id=session_id, template=template,
                reason="prepared sandbox disappeared before hand-off",
            )
            return None
        isolated_session_ids = tuple(
            value
            for value in (
                str(claimed.get("isolated_session_id") or "").strip(),
                str(claimed.get("terminal_isolated_session_id") or "").strip(),
            )
            if value
        )
        allocation = SandboxAllocation(
            sandbox_id=sandbox_id,
            sandbox_backend=str(backend_adapter.name),
            scope="isolated_sessions",
            isolated_session_ids=isolated_session_ids,
        )
    else:
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message=f"prepared runtime names unknown placement {placement!r}",
            status_code=500,
        )
    await require_engine_sandbox_permission(
        sandbox,
        sandbox_id=sandbox_id,
        template=template,
    )
    if not (allocation_recorded and placement == PLACEMENT_CONVERSATION_BOX):
        await manager.record_startup_allocation(session_id, allocation)

    if bool(claimed.get("gateway_substitution")):
        # Record the Session's ledger entry BEFORE minting or repointing its
        # gateway key below. Losing either network call without it would leave
        # that key with no durable GC owner; with it, a claim that then fails
        # is collected through the same terminal or missing-Session path as any
        # other abandoned key.
        from astrabox.core.service.orchestrator.agent.prepared_slots import (
            record_gateway_entry,
            schedule_gateway_entry_prune,
        )
        from astrabox.persistence.repository.agent_repository import AgentRepository

        model_config = getattr(template, "model_config", None) or {}
        await record_gateway_entry(
            AgentRepository(), agent_id, slot_id=slot_id, session_id=session_id,
            endpoint_provider=(
                str(model_config.get("endpoint_provider") or "").strip() or None
                if isinstance(model_config, dict)
                else None
            ),
        )
        schedule_gateway_entry_prune(agent_id)

    cwd = (
        str(identity.get("workspace_dir") or "").strip()
        or str(claimed.get("cwd") or "").strip()
        or str(getattr(workspace_plan, "cwd", "") or "").strip()
    )
    workspace_kind = (
        "deployment_runtime"
        if placement == "shared_slot"
        else str(getattr(workspace_plan, "subject_kind", "") or "")
    )
    runner_port = int(claimed.get("runner_port") or 0)
    supplemental = merge_credential_plans(mcp_vault_write, environment_plan)

    # The process keeps the placeholders the slot started with, whether or
    # not its model credential rides the slot's gateway substitution, so later
    # compositions for this box mint under the slot's context.
    identity.update(
        credential_delivery_record(
            environment_plan,
            placeholder_context=workload_placeholder_context(slot_id),
            vault_bindings=bool(claimed.get("gateway_substitution"))
            or holds_credential_vault_bindings(supplemental),
        )
    )
    identity_with_model = _with_provider_model_credential_id(
        identity,
        template=template,
        session_id=session_id,
        prepared_manifest=claimed,
    )
    if identity_with_model is not None:
        identity = identity_with_model
    if bool(claimed.get("gateway_substitution")) or (
        claimed["engine_initialized"]
        and runtime_preparation_plan(template).model_credential_delivery == "provider"
    ):
        credential = workload_model_placeholder(str(claimed.get("slot_id") or ""))

    workspace_ready = asyncio.Event()
    workspace_ok = False

    async def _apply_credentials() -> None:
        if _accepts_kwarg(repoint_slot_gateway_credential, "additional_vault_write"):
            await repoint_slot_gateway_credential(
                sandbox,
                backend_provider=backend_adapter,
                credential_request=request.credential,
                template=template,
                claimed=claimed,
                session_id=session_id,
                user_id=user_id,
                additional_vault_write=supplemental,
            )
            return
        if supplemental is not None and not supplemental.is_empty:
            await backend_adapter.apply_credential_vault(
                sandbox,
                vault_write=supplemental,
                create_if_missing=False,
            )
        await repoint_slot_gateway_credential(
            sandbox,
            backend_provider=backend_adapter,
            credential_request=request.credential,
            template=template,
            claimed=claimed,
            session_id=session_id,
            user_id=user_id,
        )

    async def _prepare_workspace() -> None:
        nonlocal workspace_ok
        try:
            effective_workspace_id = (
                workspace_id
                or str((session or {}).get(WORKSPACE_ID_FIELD) or "").strip()
                or None
            )
            from astrabox.core.service.orchestrator.runtime.storage.mounts import (
                attach_shared_conversation_workspace,
                route_supports_dynamic_submounts,
            )

            planned_mounts = await plan_workspace_mounts(
                subject_kind=workspace_kind,
                session_id=session_id,
                agent_id=agent_id,
                assistant_id=str(getattr(workspace_plan, "assistant_id", "") or ""),
                user_id=str(getattr(workspace_plan, "user_id", "") or user_id or ""),
                runtime_identity=identity,
                workspace_id=effective_workspace_id,
                engine_kind=str(getattr(workspace_plan, "engine_kind", "") or ""),
                dynamic_submounts=(
                    placement == "shared_slot" and route_supports_dynamic_submounts(backend_adapter)
                ),
            )
            if placement == "shared_slot":
                await attach_shared_conversation_workspace(
                    backend=backend_adapter,
                    sandbox_id=sandbox_id,
                    session_id=session_id,
                    agent_id=agent_id,
                    runtime_identity=identity,
                    persisted_session=session,
                    workspace_id=effective_workspace_id,
                    uid=int(identity["uid"]) if identity.get("uid") is not None else None,
                    gid=int(identity["gid"]) if identity.get("gid") is not None else None,
                )
            if placement == PLACEMENT_CONVERSATION_BOX:
                superseded_pool_wid = (
                    str(pool_workspace_id or "").strip()
                    if pool_workspace_id
                    and effective_workspace_id
                    and str(pool_workspace_id).strip() != str(effective_workspace_id).strip()
                    else ""
                )
                reclaimed_old_live = False
                if superseded_pool_wid and planned_mounts:
                    from astrabox.core.service.orchestrator.runtime.storage.reclaim import (
                        reclaim_live_sandbox_workspace,
                    )
                    from astrabox.seams.storage import storage_provider

                    try:
                        storage = storage_provider()
                        if not getattr(storage, "supports_workspace_reclaim", False):
                            reclaimed_old_live = await reclaim_live_sandbox_workspace(
                                backend=backend_adapter,
                                sandbox_id=sandbox_id,
                                sandbox=sandbox,
                                workspace_id=superseded_pool_wid,
                            )
                    except Exception as exc:
                        logger.warning(
                            "pre-bind live reclaim of superseded pool workspace failed: "
                            "session=%s pool_workspace=%s err=%s",
                            session_id,
                            superseded_pool_wid,
                            exc,
                        )
                await bind_prepared_workspace(
                    backend=backend_adapter,
                    sandbox_id=sandbox_id,
                    session_id=session_id,
                    mounts=planned_mounts,
                )
                if superseded_pool_wid and not reclaimed_old_live:
                    from astrabox.persistence.repository.prepared_workspace_repository import (
                        PreparedWorkspaceRepository,
                    )

                    with contextlib.suppress(Exception):
                        await PreparedWorkspaceRepository().mark_pending_reclaim(
                            superseded_pool_wid,
                            error="superseded_by_late_binding",
                            retry_after_seconds=0.0,
                            clear_sandbox_id=True,
                        )
            await workspace_is_ready(
                sandbox,
                planned_mounts,
                ref=workspace_ref_for_subject(
                    subject_kind=workspace_kind,
                    agent_id=agent_id,
                    assistant_id=str(getattr(workspace_plan, "assistant_id", "") or ""),
                    session_id=session_id,
                ),
                backend=backend_adapter,
            )
            workspace_ok = True
        finally:
            workspace_ready.set()

    async def _wait_workspace_ready() -> bool:
        await workspace_ready.wait()
        return workspace_ok

    async def _bind_mirror() -> None:
        if session_log is None:
            return
        home_dir = str(identity.get("home_dir") or "").strip().rstrip("/")
        await transcript_mirror.bind_mirror_target(
            sandbox,
            manager,
            session_id,
            **(
                {
                    "target_file": f"{home_dir}/.astrabox-mirror-target",
                    "owner": str(identity.get("linux_user") or "").strip() or None,
                }
                if placement == "shared_slot"
                else {}
            ),
        )

    async def _resolve_runner() -> tuple[SandboxEndpoint | None, Any | None]:
        if not runner_port:
            return None, None
        endpoint = await resolve_sandbox_endpoint(sandbox, runner_port)
        preconnected_link: Any | None = None
        if (
            str(getattr(endpoint, "url", "") or "").strip()
            and bool(claimed.get("engine_initialized"))
            and str(getattr(template, "engine_kind", "") or "").strip() == "claude_code"
        ):
            from astrabox.core.service.orchestrator.engine.runner_link import (
                RunnerLink,
                runner_activation_token,
            )

            token = runner_activation_token(sandbox_id, identity)
            link: Any = None
            try:
                link = RunnerLink(endpoint, activation_token=token)
                await link.__aenter__()
            except Exception:
                if link is not None:
                    with contextlib.suppress(Exception):
                        await link.close()
                preconnected_link = None
            else:
                preconnected_link = link
        return endpoint, preconnected_link

    async def _prepare_session_materials() -> Any:
        from astrabox.core.service.orchestrator.runtime.preparation import (
            prepare_claimed_session_materials,
        )

        return await prepare_claimed_session_materials(
            session_id=session_id,
            user_id=user_id,
            template=template,
            sandbox=sandbox,
            sandbox_id=sandbox_id,
            runtime_identity=identity,
            model_access=model_access,
            model_credential=credential,
            runtime_env=claimed_runtime_env,
            prepared_manifest=claimed,
            session=session,
            before_deliver=_wait_workspace_ready,
        )

    runner_link: Any | None = None
    with startup_stage(session_id, "warm_claim_prepare"):
        gather_results = await asyncio.gather(
            _apply_credentials(),
            _prepare_workspace(),
            _bind_mirror(),
            _resolve_runner(),
            _prepare_session_materials(),
            return_exceptions=True,
        )
        runner_res = gather_results[3]
        if not isinstance(runner_res, BaseException) and isinstance(runner_res, tuple):
            _, runner_link = runner_res
        first_exc = next((item for item in gather_results if isinstance(item, BaseException)), None)
        if first_exc is not None:
            if runner_link is not None:
                with contextlib.suppress(Exception):
                    await runner_link.close()
            raise first_exc
        _, _, _, (runner_endpoint, runner_link), prepared_session = gather_results  # type: ignore[misc]

    final_runtime_env = (
        dict(prepared_session.runtime_env)
        if prepared_session is not None
        else dict(claimed_runtime_env)
    )
    try:
        if not claimed["engine_initialized"]:
            await write_engine_env_file(
                sandbox, request=request, credential=credential, cwd=cwd,
                runtime_identity=identity, owner_label=f"Session {session_id!r}",
                additional_env=final_runtime_env,
            )
        return await _assemble_provisioned_sandbox(
            sandbox,
            manager=manager,
            backend_adapter=backend_adapter,
            sandbox_id=sandbox_id,
            session_id=session_id,
            template=template,
            workspace_plan=workspace_plan,
            runtime_identity=identity,
            cwd=cwd,
            credential=credential,
            session_log=session_log,
            mcp_vault_write=mcp_vault_write,
            vault_enabled=vault_enabled,
            prepared_manifest=claimed,
            runtime_env=final_runtime_env,
            runner_endpoint=runner_endpoint,
            expires_at=claimed_expires_at,
            prepared_session=prepared_session,
            runner_link=runner_link,
            session=session,
        )
    except BaseException:
        if runner_link is not None:
            with contextlib.suppress(Exception):
                await runner_link.close()
        raise


async def _discard_failed_prepared_claim(
    manager: Any,
    *,
    session_id: str,
    template: Any,
    reason: str,
) -> None:
    """Dispose the exact seat claim left by a failed pre-activation handoff."""

    from astrabox.core.service.orchestrator.agent.prepared_slots import (
        discard_prepared_slot,
        release_claimed_slot_allocation,
    )
    from astrabox.persistence.repository.agent_repository import AgentRepository

    agent_id = str(getattr(template, "agent_id", "") or "").strip()
    if not agent_id:
        return
    manifest = next(
        (
            item
            for item in await AgentRepository().list_slots(agent_id)
            if str(item.get("state") or "") == "claimed"
            and str(item.get("claimed_session_id") or "").strip() == session_id
        ),
        None,
    )
    if manifest is None:
        return
    await discard_prepared_slot(agent_id, manifest, reason=reason, runtime_manager=manager)
    await release_claimed_slot_allocation(session_id, manifest)


@dataclass(frozen=True)
class _ConversationPoolClaim:
    sandbox: Any
    sandbox_id: str
    workload_id: str
    workspace_id: str
    pool_workspace_id: str | None = None
    expires_at: datetime | None = None
    prepared_runtime_receipt: Mapping[str, Any] | None = None
    allocation_recorded: bool = False


async def _claim_conversation_pool_box(
    manager: Any,
    *,
    session_id: str,
    assignment_id: str,
    template: Any,
    backend_adapter: Any,
    workspace_plan: Any,
    recovered_assignment: Any,
    session: Mapping[str, Any] | None = None,
) -> _ConversationPoolClaim | None:
    """Recover or atomically acquire the Session's official-pool box."""

    if recovered_assignment is None and not prepared_runtime_serves(template):
        return None

    from astrabox.core.service.orchestrator.agent.client_pool import (
        acquire_agent_client_pool,
        conversation_pool_receipt,
    )

    resolved_session: Mapping[str, Any] | None = (
        session if isinstance(session, Mapping) else await SessionRepository().get_session(session_id)
    )
    existing_workspace_id = str((resolved_session or {}).get(WORKSPACE_ID_FIELD) or "").strip()

    if recovered_assignment is not None:
        receipt = conversation_pool_receipt(recovered_assignment.metadata)
        if receipt is None:
            return None
        ownership = await backend_adapter.claim_of(
            recovered_assignment.sandbox_id,
            expected_session_id=session_id,
        )
        if not ownership.may_destroy:
            raise APIError(
                code="SANDBOX_ASSIGNMENT_CONFLICT",
                message=(
                    f"recovered client-pool sandbox {recovered_assignment.sandbox_id!r} "
                    f"is not owned by Session {session_id!r}: {ownership.detail}"
                ),
                status_code=409,
            )
        workload_id, workspace_id = receipt
        return _ConversationPoolClaim(
            sandbox=await backend_adapter.connect(recovered_assignment.sandbox_id),
            sandbox_id=recovered_assignment.sandbox_id,
            workload_id=workload_id,
            workspace_id=existing_workspace_id or workspace_id,
            pool_workspace_id=workspace_id,
        )

    has_workspace_volume = bool(
        str(load_astrabox_settings().sandbox_workspace_volume or "").strip()
    )
    if existing_workspace_id and has_workspace_volume:
        route = backend_adapter.workspace_route()
        if route is None or not route.supports_late_binding:
            # A prepared box mounts the workspace it was created with. This
            # Session already owns another, and this backend cannot re-point
            # a created box, so it gets a cold create carrying its own mounts.
            return None
    acquired = await acquire_agent_client_pool(
        template,
        runtime_manager=manager,
        session_id=session_id,
        assignment_id=assignment_id,
    )
    if acquired is None:
        return None
    workload_id = str(acquired.workload_id or "").strip()
    workspace_id = str(acquired.workspace_id or "").strip()
    if not workload_id or not workspace_id:
        raise APIError(
            code="AGENT_PREWARM_CONFIG_INVALID",
            message=(
                f"client-pool sandbox {acquired.sandbox_id!r} returned no "
                "conversation claim receipt"
            ),
            status_code=500,
        )
    if not existing_workspace_id and has_workspace_volume:
        from astrabox.persistence.repository.prepared_workspace_repository import (
            PreparedWorkspaceRepository,
        )

        claim_outcome = await PreparedWorkspaceRepository().claim_workspace(
            workspace_id, session_id=session_id
        )
        if claim_outcome == "conflict":
            logger.warning(
                "conversation pool box workspace already claimed or reclaimed; "
                "falling back to cold create: session=%s sandbox=%s workspace=%s",
                session_id,
                acquired.sandbox_id,
                workspace_id,
            )
            if acquired.allocation_recorded:
                with contextlib.suppress(Exception):
                    sess_repo = SessionRepository()
                    row = await sess_repo.get_session_including_deleted(session_id)
                    allocation = (row or {}).get("startup_allocation")
                    if (
                        isinstance(allocation, dict)
                        and str(allocation.get("sandbox_id") or "").strip() == acquired.sandbox_id
                    ):
                        await sess_repo.clear_startup_allocation(session_id, allocation=allocation)
            with contextlib.suppress(Exception):
                await backend_adapter.confirm_destroyed(acquired.sandbox_id)
            return None
    return _ConversationPoolClaim(
        sandbox=acquired.sandbox,
        sandbox_id=acquired.sandbox_id,
        workload_id=workload_id,
        # Borrowing replacement compute must not replace the Session's file
        # identity. The storage entry is bound before engine activation.
        workspace_id=existing_workspace_id or workspace_id,
        pool_workspace_id=workspace_id,
        expires_at=acquired.expires_at,
        prepared_runtime_receipt=acquired.prepared_runtime_receipt,
        allocation_recorded=acquired.allocation_recorded,
    )


async def provision_engine_sandbox(
    manager: Any,
    *,
    session_id: str,
    assignment_id: str,
    template: Any,
    workspace_plan: Any,
    user_id: str | None,
    callback_url: str | None,
    request: EngineSandboxRequest,
    progress_callback: Callable[[str], Awaitable[None]] | None = None,
    model_access: Any | None = None,
    session: Mapping[str, Any] | None = None,
    runtime_generation_checked: bool = False,
) -> ProvisionedEngineSandbox:
    """Create and track one engine's box from its declaration.

    The order is the contract: the platform decides where, the workspace plans
    who, the vault decides what the box may see, and only then asks the backend
    to create the declared resource. The allocation is tracked before anything
    downstream can fail and orphan it.
    """

    from astrabox.seams.sandbox import sandbox_for_name
    from astrabox.seams.runtime_preparation import runtime_preparation_plan

    backend_kw: dict[str, Any] = {"workspace_plan": workspace_plan}
    if session is not None and _accepts_kwarg(
        manager.resolve_runtime_sandbox_backend, "session"
    ):
        backend_kw["session"] = session
    persisted_backend = await manager.resolve_runtime_sandbox_backend(
        session_id, **backend_kw
    )
    composed = {request.credential_env_var, request.cwd_env_var} - {None}
    conflicting = sorted(composed & set(request.env))
    if conflicting:
        raise RuntimeError(
            f"engine env must not set {conflicting}: the platform composes "
            "those, so a value declared here would either disagree with the "
            "sidecar's real credential or name a directory the box is not in"
        )

    # Shared placement must remain compatible even when proactive preparation
    # is disabled. Publish the platform generation on the authoritative Session
    # path too, closing the race between an Agent edit and its background
    # reconciliation before any prepared unit or resident box is considered.
    if str(getattr(template, "agent_id", "") or "").strip() and not runtime_generation_checked:
        from astrabox.core.service.orchestrator.agent.runtime_generation import (
            reconcile_runtime_generation,
        )

        with startup_stage(session_id, "runtime_generation_check"):
            await reconcile_runtime_generation(
                template, runtime_manager=manager, model_access=model_access
            )

    owner_user_id = (
        str((session or {}).get("user_id") or user_id or "").strip() or None
    )
    template = await with_owner_personal_mcp_servers(template, user_id=owner_user_id)

    backend_adapter = sandbox_for_name(persisted_backend)

    # Recovery precedes every placement or pool claim. A worker may have
    # created this command's exact box and died before publishing it; taking a
    # different prepared unit first would strand that box and let one durable
    # command own two resources. The later create path reconnects and re-proves
    # the correlated box through the provider's normal create contract. Its
    # runtime-owner metadata is provider wire data, so ownership comparison also
    # stays in that create contract rather than being reimplemented here.
    # Only an execution that is not the command's first can find such a box,
    # and the provider lookup lists every sandbox on the backend, so a first
    # execution records itself and skips the lookup. Outside a startup command
    # there is no durable record of earlier executions, and the lookup runs.
    #
    # A backend that cannot look a box up by its assignment cannot answer
    # whether an earlier execution made one. Such an execution is refused
    # rather than allowed to make a second box on a guess; the person starts
    # the conversation again, as a new command.
    ownership = current_recovery(session_id)
    first_execution = (
        ownership is not None
        and ownership.assignment_id == assignment_id
        and await ownership.claim_first_provider_attempt()
    )
    if bool(getattr(backend_adapter, "supports_correlated_create", False)):
        recovered_assignment = (
            None
            if first_execution
            else await backend_adapter.find_sandbox_by_assignment(assignment_id)
        )
    elif ownership is not None and not first_execution:
        raise APIError(
            code="SANDBOX_CREATE_INTERRUPTED",
            message=(
                f"an earlier start of this conversation reached sandbox backend "
                f"{backend_adapter.name!r} and did not finish, and the backend cannot "
                "look up whether it made a box; start the conversation again"
            ),
            status_code=409,
        )
    else:
        recovered_assignment = None

    runtime_identity = (
        plan_conversation_identity(
            workspace_plan=workspace_plan,
            template=template,
            session_id=session_id,
            user_id=user_id,
        )
        if request.plan_identity
        else None
    )
    cwd = str(request.cwd or "").strip()
    if not cwd and runtime_identity:
        cwd = str(runtime_identity.get("workspace_dir") or "").strip()
    if not cwd:
        cwd = str(getattr(workspace_plan, "cwd", "") or "").strip()
    if not cwd:
        raise RuntimeError(f"engine sandbox for session {session_id!r} has no working directory")

    tenancy = resolve_sandbox_tenancy(template)
    conversation_pool_claim = (
        await _claim_conversation_pool_box(
            manager,
            session_id=session_id,
            assignment_id=assignment_id,
            template=template,
            backend_adapter=backend_adapter,
            workspace_plan=workspace_plan,
            recovered_assignment=recovered_assignment,
            session=session,
        )
        if tenancy == SANDBOX_TENANCY_CONVERSATION
        else None
    )
    vault_enabled = bool(
        getattr(load_astrabox_settings(), "sandbox_credential_vault_enabled", False)
    )
    prefetched_prepared: dict[str, Any] | None = None
    if conversation_pool_claim is not None:
        from astrabox.core.service.orchestrator.agent.runtime_preparation import (
            read_pool_runtime_receipt,
            validate_pool_runtime_receipt,
        )

        # The supplier has already removed this box from shared inventory and
        # adopted it to the Session's durable create assignment. Record the
        # exact cleanup address before any credential or workspace hand-off can
        # fail, then commit workspace ownership alongside receipt & MCP reads.
        if not conversation_pool_claim.allocation_recorded:
            await manager.record_startup_allocation(
                session_id,
                SandboxAllocation(
                    sandbox_id=conversation_pool_claim.sandbox_id,
                    sandbox_backend=str(backend_adapter.name),
                    scope="sandbox",
                ),
            )
        pool_claim = conversation_pool_claim

        async def _commit_workspace() -> None:
            ws_kwargs: dict[str, Any] = {}
            if session is not None and _accepts_kwarg(claim_workspace_id, "session"):
                ws_kwargs["session"] = session
            await claim_workspace_id(
                session_id, pool_claim.workspace_id, **ws_kwargs
            )
            logger.info(
                "warm_sandbox_assignment_committed session_id=%s sandbox_id=%s assignment_id=%s sandbox_generation=%s at_unix_ms=%d",
                session_id,
                pool_claim.sandbox_id,
                assignment_id,
                str(getattr(template, "sandbox_generation", "") or ""),
                int(time.time() * 1000),
            )

        async def _load_or_validate_receipt() -> dict[str, Any]:
            if pool_claim.prepared_runtime_receipt is not None:
                return validate_pool_runtime_receipt(
                    pool_claim.prepared_runtime_receipt,
                    sandbox_id=pool_claim.sandbox_id,
                    workload_id=pool_claim.workload_id,
                    generation=str(getattr(template, "runtime_generation", "") or ""),
                )
            return await read_pool_runtime_receipt(
                pool_claim.sandbox,
                sandbox_id=pool_claim.sandbox_id,
                workload_id=pool_claim.workload_id,
                generation=str(getattr(template, "runtime_generation", "") or ""),
            )

        _, mcp_vault_write, prefetched_prepared = await asyncio.gather(
            _commit_workspace(),
            resolve_mcp_credential_plan(
                manager,
                session_id=session_id,
                template=template,
                vault_enabled=vault_enabled,
            ),
            _load_or_validate_receipt(),
        )
    else:
        mcp_vault_write = await resolve_mcp_credential_plan(
            manager,
            session_id=session_id,
            template=template,
            vault_enabled=vault_enabled,
        )
    mcp_hosts = tuple(sandbox_mcp_egress_hosts(getattr(template, "mcp_servers", None)))
    credential, network_policy, vault_write = resolve_model_credential_delivery(
        template=template,
        backend_adapter=backend_adapter,
        credential=request.credential,
        additional_vault_write=mcp_vault_write,
        required_hosts=(
            *tuple(request.required_network_hosts),
            *package_egress_hosts(template),
        ),
        mcp_hosts=mcp_hosts,
        slot_id=(
            conversation_pool_claim.workload_id
            if conversation_pool_claim is not None
            and not runtime_preparation_plan(template).session_bound
            else None
        ),
        workload_id=session_id,
    )
    runtime_env: dict[str, str] = {}
    if conversation_pool_claim is None:
        ctx_kwargs: dict[str, Any] = {}
        if session is not None and _accepts_kwarg(
            manager.session_placeholder_context, "session"
        ):
            ctx_kwargs["session"] = session
        environment_placeholder_context = await manager.session_placeholder_context(
            session_id, **ctx_kwargs
        )
        vault_write, runtime_env = await resolve_session_environment_credentials(
            manager,
            session_id=session_id,
            vault_enabled=vault_enabled,
            vault_write=vault_write,
            backend=backend_adapter,
            placeholder_context=environment_placeholder_context,
            session=session,
        )
        if runtime_identity is not None:
            runtime_identity.update(
                credential_delivery_record(
                    vault_write, placeholder_context=environment_placeholder_context
                )
            )

    # An engine that keeps its transcript to itself is mirrored by the platform,
    # not by its adapter: the adapter declares where the logs are, and every
    # engine that declares it gets the same treatment on the same seam. Composed
    # into the box's environment because the in-box relay reads it there, and
    # because this is where an engine's per-session facts already travel.
    session_log = _session_log_declaration(template)
    mirror_env: dict[str, str] = (
        transcript_mirror.mirror_env(manager, session_id)
        if session_log is not None
        else {}
    )

    claimed = None
    if tenancy == SANDBOX_TENANCY_AGENT and recovered_assignment is None:
        try:
            claimed = await claim_prepared_engine_sandbox(
                manager,
                session_id=session_id,
                assignment_id=assignment_id,
                template=template,
                workspace_plan=workspace_plan,
                user_id=user_id,
                request=request,
                backend_adapter=backend_adapter,
                credential=credential,
                mcp_vault_write=mcp_vault_write,
                vault_enabled=vault_enabled,
                session_log=session_log,
                session=session,
                model_access=model_access,
            )
        except BaseException as exc:
            await _discard_failed_prepared_claim(
                manager,
                session_id=session_id,
                template=template,
                reason=(
                    "pre-activation handoff failed: "
                    f"{getattr(exc, 'code', None) or type(exc).__name__}"
                ),
            )
            raise
    if claimed is not None:
        return claimed

    if conversation_pool_claim is not None:
        assert prefetched_prepared is not None
        prepared = {
            **prefetched_prepared, "state": "claimed", "claimed_session_id": session_id,
            "claimed_at": datetime.now(timezone.utc).isoformat(),
        }
        result = await claim_prepared_engine_sandbox(
            manager,
            session_id=session_id,
            assignment_id=assignment_id,
            template=template,
            workspace_plan=workspace_plan,
            user_id=user_id,
            request=request,
            backend_adapter=backend_adapter,
            credential=credential,
            mcp_vault_write=mcp_vault_write,
            vault_enabled=vault_enabled,
            session_log=session_log,
            prepared_claim=prepared,
            claimed_sandbox=conversation_pool_claim.sandbox,
            claimed_expires_at=conversation_pool_claim.expires_at,
            allocation_recorded=True,
            session=session,
            model_access=model_access,
            workspace_id=conversation_pool_claim.workspace_id,
            pool_workspace_id=conversation_pool_claim.pool_workspace_id,
        )
        if result is None:
            raise APIError(
                code="AGENT_PREWARM_CONFIG_INVALID",
                message="acquired prepared runtime could not be activated",
                status_code=409,
            )
        return result
    from astrabox.core.service.orchestrator.engine.platform_mcp import request_with_platform_mcp

    request = request_with_platform_mcp(
        request, template=template, deployment_settings=getattr(manager, "deployment_settings", None),
        deployment_id=session_id,
    )
    if (
        workspace_plan.subject_kind == "deployment_conversation"
        and tenancy == SANDBOX_TENANCY_AGENT
    ):
        # The Agent-shared tenancy: the conversation gets a place in a box,
        # not a box, and its engine service starts inside its own isolated
        # session. The box-create recipe below cannot express any of that,
        # so the placement path takes over here and rejoins at the
        # tenancy-agnostic tail (transcript restore, result assembly).
        sandbox, sandbox_id, runtime_identity, runner_endpoint = await _provision_shared_conversation(
            manager,
            backend_adapter,
            session_id=session_id,
            assignment_id=assignment_id,
            template=template,
            workspace_plan=workspace_plan,
            user_id=user_id,
            request=request,
            runtime_identity=dict(runtime_identity or {}),
            cwd=cwd,
            credential=credential,
            runtime_env=runtime_env,
            network_policy=network_policy,
            vault_write=vault_write,
            session_log=session_log,
            progress_callback=progress_callback,
            recover_assignment=recovered_assignment is not None,
        )
        return await _assemble_provisioned_sandbox(
            sandbox,
            manager=manager,
            backend_adapter=backend_adapter,
            sandbox_id=sandbox_id,
            session_id=session_id,
            template=template,
            workspace_plan=workspace_plan,
            runtime_identity=runtime_identity,
            cwd=cwd,
            credential=credential,
            session_log=session_log,
            mcp_vault_write=mcp_vault_write,
            vault_enabled=vault_enabled,
            runtime_env=runtime_env,
            runner_endpoint=runner_endpoint,
            session=session,
        )

    planned_mounts = await plan_workspace_mounts(
        subject_kind=str(getattr(workspace_plan, "subject_kind", "") or ""),
        session_id=session_id,
        agent_id=str(getattr(workspace_plan, "agent_id", "") or ""),
        assistant_id=str(getattr(workspace_plan, "assistant_id", "") or ""),
        user_id=str(getattr(workspace_plan, "user_id", "") or user_id or ""),
        runtime_identity=runtime_identity,
        workspace_id=str((session or {}).get(WORKSPACE_ID_FIELD) or "").strip() or None,
        engine_kind=str(getattr(workspace_plan, "engine_kind", "") or ""),
    )
    # The platform has already made every placement decision before it invokes
    # this capability.  A provider receives one complete, immutable box recipe;
    # it does not choose between reuse, pooling and creation on AstraBox's behalf.
    create_spec = engine_create_spec(
        backend=backend_adapter,
        session_id=session_id,
        assignment_id=assignment_id,
        template=template,
        request=request,
        cwd=cwd,
        credential=credential,
        mirror_env=mirror_env,
        runtime_env=runtime_env,
        network_policy=network_policy,
        permission_level=resolve_sandbox_permission_level(template),
        vault_write=vault_write,
        planned_mounts=planned_mounts,
        callback_url=callback_url,
        shared=False,
        assistant=str(getattr(workspace_plan, "subject_kind", "") or "") == "assistant_runtime",
    )
    sandbox = await create_sandbox_with_storage(
        backend_adapter,
        create_spec,
        reason="conversation",
        check_existing_assignment=not first_execution,
        user_id=str(getattr(workspace_plan, "user_id", "") or user_id or "") or None,
        org_id=str((session or {}).get("org_id") or "").strip() or None,
        agent_id=str(getattr(workspace_plan, "agent_id", "") or (session or {}).get("agent_id") or "").strip() or None,
    )
    # Recorded before the caller can fail: an unrecorded box that fails during
    # engine start is a leak nothing later can name.
    sandbox_id = extract_sandbox_id(sandbox)
    track_metering = getattr(manager, "track_sandbox_metering", None)
    if callable(track_metering):
        track_metering(
            sandbox_id,
            user_id=str(getattr(workspace_plan, "user_id", "") or user_id or "") or None,
            org_id=str((session or {}).get("org_id") or "").strip() or None,
            agent_id=str(getattr(workspace_plan, "agent_id", "") or (session or {}).get("agent_id") or "").strip() or None,
            session_id=session_id,
            backend=str(getattr(backend_adapter, "name", "") or "").strip().lower() or None,
        )
    await manager.record_startup_allocation(
        session_id,
        SandboxAllocation(
            sandbox_id=sandbox_id,
            sandbox_backend=str(backend_adapter.name),
            scope="sandbox",
        ),
    )
    # Readiness, before the engine is started against it. A box whose durable
    # mounts did not arrive still boots, still answers, and writes everything to
    # a disk that dies with it — so the refusal has to happen here, while the
    # box is still just a box and nothing has been promised about its files.
    await workspace_is_ready(
        sandbox,
        planned_mounts,
        ref=workspace_ref_for_subject(
            subject_kind=str(getattr(workspace_plan, "subject_kind", "") or ""),
            agent_id=str(getattr(workspace_plan, "agent_id", "") or ""),
            assistant_id=str(getattr(workspace_plan, "assistant_id", "") or ""),
            session_id=session_id,
        ),
        backend=backend_adapter,
    )

    if progress_callback is not None:
        with contextlib.suppress(Exception):
            await progress_callback("mounting_nas")
    runtime_identity, cwd = await prepare_platform_workspace(
        manager,
        sandbox,
        session_id=session_id,
        template=template,
        workspace_plan=workspace_plan,
        user_id=user_id,
        runtime_identity=runtime_identity,
        cwd=cwd,
    )

    runner_endpoint = (
        await resolve_sandbox_endpoint(sandbox, int(request.wait_for_inbox_service_port))
        if request.wait_for_inbox_service_port is not None
        else None
    )
    return await _assemble_provisioned_sandbox(
        sandbox,
        manager=manager,
        backend_adapter=backend_adapter,
        sandbox_id=sandbox_id,
        session_id=session_id,
        template=template,
        workspace_plan=workspace_plan,
        runtime_identity=runtime_identity,
        cwd=cwd,
        credential=credential,
        session_log=session_log,
        mcp_vault_write=mcp_vault_write,
        vault_enabled=vault_enabled,
        runtime_env=runtime_env,
        runner_endpoint=runner_endpoint,
        session=session,
    )
