"""Model endpoint seam and provider registry.

One provider resolves a requested model configuration to the wire endpoint the
runtime uses. It also owns endpoint-specific deployment validation and optional
HTTP request headers. The orchestrator carries those values without knowing the
gateway's configuration names or protocol vocabulary.

Providers register through the ``astrabox.providers.model`` entry-point group
or :func:`register_model_endpoint`. A provider may explicitly declare itself as
the deployment default. Name resolution fails on an unknown or ambiguous
selection.

This module imports only the standard library.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
import ipaddress
from typing import Any, Literal
from urllib.parse import urlsplit

#: Entry-point group an external package registers a provider under.
ENTRY_POINT_GROUP = "astrabox.providers.model"


ModelCredentialKind = Literal["api_key", "bearer"]
ModelInputModality = Literal["text", "image"]


@dataclass(frozen=True)
class ModelProfile:
    """What the model connection states about one model; ``None`` is unknown.

    The platform judges none of it. An engine adapter writes each known fact
    into its runtime's own model configuration and leaves an unknown one to
    the runtime's default; whatever the runtime then refuses reaches the user
    as the runtime's error.

    ``reasoning_efforts`` lists the effort levels the route accepts, spelled
    as the wire protocols spell them: OpenAI's ``reasoning_effort`` and
    Anthropic's ``output_config.effort`` (``none``, ``minimal``, ``low``,
    ``medium``, ``high``, ``xhigh``, ``max``). An empty tuple states that the
    route offers no effort control. ``default_reasoning_effort`` is the level
    the model uses when a request names none.
    """

    context_window: int | None = None
    max_output_tokens: int | None = None
    input_modalities: tuple[ModelInputModality, ...] | None = None
    reasoning_efforts: tuple[str, ...] | None = None
    default_reasoning_effort: str | None = None


@dataclass(frozen=True)
class ModelEndpoint:
    """The effective wire endpoint for the agent runtime's model traffic.

    ``None`` fields mean "no opinion — keep what the requested configuration
    resolved" (the ``direct`` provider returns all-``None``); non-``None``
    fields OVERRIDE the requested values.
    """

    base_url: str | None = None
    api_key: str | None = None
    model_name: str | None = None
    credential_kind: ModelCredentialKind | None = None


@dataclass(frozen=True)
class ResolvedModelAccess:
    """Engine-neutral model access resolved for one RuntimeProfile.

    ``configuration`` retains non-secret, provider- and engine-authored fields
    the selected adapter may understand. The remaining fields are the common
    transport facts every adapter needs. ``credential_kind`` describes HTTP
    authentication without naming any engine's environment variable; mapping
    it onto a CLI flag, profile key or environment variable belongs to the
    adapter.

    ``profile`` is ``None`` until :func:`describe_model_access` asks the
    endpoint provider about the model; every path that renders an engine's
    runtime configuration takes the described value.
    """

    configuration: Mapping[str, Any]
    base_url: str | None
    model_name: str | None
    credential: str | None
    credential_kind: ModelCredentialKind
    endpoint_provider: str
    profile: ModelProfile | None = None
    extra_headers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelRequestContext:
    """Identity and conversation metadata available for one model request."""

    conversation_id: str | None = None
    user_id: str | None = None
    #: The model account the conversation's Agent names, for a provider whose
    #: credential is the Session owner's; ``None`` means the owner's default.
    account_id: str | None = None
    #: For a provider whose credential is the Session owner's: renew the
    #: credential of the account the conversation spends now instead of
    #: choosing one. True while a response may be running, which must not
    #: change accounts.
    keep_account: bool = False
    #: True when the caller knows this conversation's derived Session key
    #: likely already exists at the gateway (dormant recovery or follow-up
    #: API calls such as transcription), so the provider checks ``/key/info``
    #: before falling back to ``/key/generate`` and avoids an expected 400.
    prefer_existing_credential: bool = False


class ModelEndpointConfigurationError(RuntimeError):
    """The selected provider cannot honor the deployment configuration."""


class ModelEndpointProvider(ABC):
    """One model gateway's integration: requested config → effective endpoint."""

    #: Registry key. Required, non-empty; lowercased when registered.
    name: str
    #: Exactly one built-in or deployment provider may declare the default.
    is_default: bool = False
    #: Whose credential a sandbox spends at this endpoint. ``deployment``:
    #: :meth:`resolve` carries one credential every Session may use.
    #: ``session_owner``: there is no such credential; each Session spends the
    #: one :meth:`ensure_session_credential` returns for its owner, which
    #: authorizes the request and can expire
    #: (:meth:`session_credential_expires_at`). ``sandbox``: the platform holds
    #: and delivers no credential at all; the runtime authenticates with a
    #: login its user makes inside the sandbox, which the platform never reads
    #: or keeps, and which lasts only as long as that sandbox.
    credential_owner: Literal["deployment", "session_owner", "sandbox"] = "deployment"
    #: The engines whose model wire this endpoint serves; empty for any engine.
    #: A RuntimeProfile that selects the endpoint for another engine is refused.
    engine_kinds: frozenset[str] = frozenset()
    #: Hosts other than the endpoint's own that a sandbox has to reach for the
    #: runtime to authenticate there, such as a vendor's sign-in service. A
    #: RuntimeProfile with limited networking must allow each of them.
    sandbox_hosts: tuple[str, ...] = ()

    @abstractmethod
    def resolve(self, *, requested: ModelEndpoint, settings: Any = None) -> ModelEndpoint:
        """Return the effective endpoint for a requested model configuration.

        ``requested`` carries what the template/environment/env resolution asked
        for (model name, and direct credentials when configured). A gateway
        provider typically keeps ``requested.model_name`` (its routing key) and
        overrides ``base_url``/``api_key`` with its own; it must fail loud when
        its own configuration is missing rather than degrade to passthrough.
        """

    def server_endpoint(self, *, settings: Any = None) -> ModelEndpoint:
        """Return the address and credential for the AstraBox server's own requests.

        Conversation titles and process summaries are completions the AstraBox
        server makes itself. :meth:`resolve` answers for a sandbox instead,
        whose gateway address can be a name only the sandbox's egress DNS
        resolves and whose credential can be held by its egress sidecar, so
        neither is usable from the server process.

        ``base_url`` and ``api_key`` are required; ``model_name`` stays
        ``None`` because the caller selects the route. Raise
        :class:`ModelEndpointConfigurationError` when the configuration does
        not determine them. This default raises, because a provider that
        declares no server-side endpoint has none the platform could reach.
        """

        _ = settings
        raise ModelEndpointConfigurationError(
            f"model endpoint provider {self.name!r} declares no server-side "
            "endpoint for the AstraBox server's own model requests"
        )

    def list_models(self, *, provider_access: Any = None, settings: Any = None) -> list[str]:
        """The model ids the console can offer for an agent on this gateway.

        ``provider_access`` is the environment's provider-owned access object.
        A provider with no authoritative registry returns ``[]`` and the
        console uses free-text entry. This is a best-effort config-time
        convenience: network or authorization failure returns ``[]``.
        """
        _ = (provider_access, settings)
        return []

    async def describe_model(self, *, model_name: str) -> ModelProfile:
        """Return what this connection states about ``model_name``.

        The model connection owns this metadata; an engine must not infer it
        from a gateway alias. A connection whose runtime already knows the
        vendor's models, or that has no catalog, returns the all-unknown
        default, which leaves every runtime default in place. A query failure
        raises rather than masquerading as an unknown model.
        """
        _ = model_name
        return ModelProfile()

    def request_headers(
        self,
        *,
        endpoint: ModelEndpoint,
        context: ModelRequestContext,
    ) -> Mapping[str, str]:
        """Return provider-owned HTTP headers for one runtime conversation."""

        _ = (endpoint, context)
        return {}

    def protocol_base_url(self, *, base_url: str, protocol: str) -> str:
        """Address a native protocol on the same configured gateway.

        Most protocols use the common base. A gateway may namespace a native
        provider's wire when resource paths would otherwise collide, such as
        OpenAI Files and DeepSeek's Anthropic-format Files. The protocol name
        comes from the runtime's native transport. The returned address must
        stay on the same origin and under the common base path so one scoped
        gateway credential can serve both native and generic model routes.
        """
        _ = protocol
        return base_url

    def session_credential(self, *, context: ModelRequestContext) -> str | None:
        """The credential one Session's own identity spends at this gateway.

        A gateway that can tell one conversation from another issues each
        Session its own credential; the platform hands that value to the
        Session's sandbox instead of the deployment-wide one, and the gateway
        attributes what it sees. ``None`` means this provider has no
        per-Session identity, and the caller keeps the shared credential. For
        a ``deployment`` provider the difference is attribution, never
        authorization; a ``session_owner`` or ``sandbox`` provider has no
        shared credential to keep.

        Derived rather than looked up: a replica that did not mint the
        credential still has to name it when it composes egress state.
        """

        _ = context
        return None

    async def ensure_session_credential(
        self, *, context: ModelRequestContext
    ) -> str | None:
        """Make :meth:`session_credential` usable, returning it.

        Called once on the path that binds a Session to its runtime, before
        any model request can be made under it. A provider that cannot honour
        the request raises; returning ``None`` means only that this provider
        has no per-Session identity to establish.
        """

        _ = context
        return None

    async def resolve_session_access(
        self,
        access: ResolvedModelAccess,
        *,
        context: ModelRequestContext,
    ) -> ResolvedModelAccess:
        """Resolve per-Session credential and optional endpoint/header overrides."""
        credential = await self.ensure_session_credential(context=context)
        return replace(access, credential=credential)

    async def session_credential_expires_at(
        self, *, context: ModelRequestContext
    ) -> datetime | None:
        """When the credential :meth:`ensure_session_credential` last returned stops working.

        ``None`` for a credential that does not expire. A running sandbox has
        to be given the renewed credential before this.
        """

        _ = context
        return None

    async def release_session_credential(
        self, *, context: ModelRequestContext
    ) -> bool:
        """Garbage-collect a finished Session's credential; True when removed.

        Best effort by contract: a leaked per-Session credential is scoped to
        the spend it could already make, so cleanup is never a correctness
        gate and must not fail a caller.
        """

        _ = context
        return False

    def validate_configuration(self, *, settings: Any = None) -> None:
        """Reject deployment settings this provider cannot honor."""

        if not bool(getattr(settings, "model_gateway_require_https", False)):
            return
        requested = ModelEndpoint(
            base_url=str(getattr(settings, "model_base_url", "") or "").strip()
            or None,
            model_name=str(getattr(settings, "model_name", "") or "").strip()
            or None,
        )
        resolved = self.resolve(requested=requested, settings=settings)
        base_url = str(resolved.base_url or requested.base_url or "").strip()
        parsed = urlsplit(base_url)
        host = str(parsed.hostname or "").strip().lower().rstrip(".")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ModelEndpointConfigurationError(
                f"model endpoint has an invalid port: {base_url!r}"
            ) from exc
        try:
            ipaddress.ip_address(host)
        except ValueError:
            host_is_ip = False
        else:
            host_is_ip = True
        if (
            parsed.scheme.lower() != "https"
            or not host
            or host_is_ip
            or "." not in host
            or (port is not None and port != 443)
        ):
            raise ModelEndpointConfigurationError(
                "the configured model endpoint must be an HTTPS FQDN on port "
                f"443; got {base_url!r}"
            )


_PROVIDERS: dict[str, ModelEndpointProvider] = {}
_DEFAULT_PROVIDER: str | None = None


def register_model_endpoint(provider: ModelEndpointProvider) -> None:
    """Register a provider under its name and publish its default declaration."""

    global _DEFAULT_PROVIDER
    name = str(getattr(provider, "name", "") or "").strip().lower()
    if not name:
        raise RuntimeError("model endpoint provider must have a non-empty name")
    _PROVIDERS[name] = provider
    if bool(getattr(provider, "is_default", False)):
        if _DEFAULT_PROVIDER not in {None, name}:
            raise RuntimeError(
                "multiple default model endpoint providers registered: "
                f"{_DEFAULT_PROVIDER!r} and {name!r}"
            )
        _DEFAULT_PROVIDER = name


def default_model_endpoint_name() -> str:
    """Return the declared default, or the sole provider, and fail on ambiguity."""

    if _DEFAULT_PROVIDER:
        return _DEFAULT_PROVIDER
    if len(_PROVIDERS) == 1:
        return next(iter(_PROVIDERS))
    raise RuntimeError(
        "model endpoint provider name is required: "
        f"{len(_PROVIDERS)} registered ({sorted(_PROVIDERS)})"
    )


def model_endpoint_for_name(name: str | None) -> ModelEndpointProvider:
    """Resolve a provider by name, using only an explicitly declared default."""

    wanted = str(name or "").strip().lower() or default_model_endpoint_name()
    provider = _PROVIDERS.get(wanted)
    if provider is None:
        raise RuntimeError(
            f"no ModelEndpointProvider registered for name={wanted!r} "
            f"(registered: {sorted(_PROVIDERS)})"
        )
    return provider


def registered_model_endpoint_names() -> list[str]:
    """The registered provider names, sorted (for schemas/diagnostics)."""
    return sorted(_PROVIDERS)


async def describe_model_access(access: ResolvedModelAccess) -> ResolvedModelAccess:
    """Return ``access`` with its endpoint provider's profile of the model."""

    model = str(access.model_name or "").strip()
    profile = (
        await model_endpoint_for_name(access.endpoint_provider).describe_model(model_name=model)
        if model
        else ModelProfile()
    )
    return replace(access, profile=profile)


def described_profile(access: ResolvedModelAccess) -> ModelProfile:
    """The profile :func:`describe_model_access` attached; raise when it never ran."""

    if access.profile is None:
        raise RuntimeError(
            "model access reached an engine's runtime configuration without "
            "describe_model_access"
        )
    return access.profile


__all__ = [
    "ENTRY_POINT_GROUP",
    "ModelEndpoint",
    "ModelEndpointConfigurationError",
    "ModelEndpointProvider",
    "ModelRequestContext",
    "ModelCredentialKind",
    "ModelInputModality",
    "ModelProfile",
    "ResolvedModelAccess",
    "default_model_endpoint_name",
    "describe_model_access",
    "described_profile",
    "register_model_endpoint",
    "model_endpoint_for_name",
    "registered_model_endpoint_names",
]
