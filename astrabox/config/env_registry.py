"""The env-var governance registry — one row per environment variable AstraBox reads.

This is a plain data list, not a config *source*: variables remain owned by
their ``os.getenv`` or pydantic-settings read sites. The registry gives every
``ASTRABOX_*`` and supported vendor/standard name one place documenting what it does,
what tier it belongs to, and where it is read — so :mod:`scripts.gen_config_docs`
can render :doc:`/docs/configuration`. Automated liveness checks reject both an
environment read without a registry row and a concrete row without a matching
read.

Tiers
-----
``tier`` is one of:

* ``public``   — operator-facing: a deployer plausibly sets this to configure a
  real deployment (credentials, endpoints, feature toggles, resource limits,
  security policy). ``.env.example`` is a hand-picked quickstart with deliberate
  non-default and Compose-only values, not a rendering of this tier.
* ``internal`` — tuning: a defensive default (timeout / retry / interval /
  threshold / pool size) almost no deployment needs to touch.
* ``injected`` — host->sandbox contract: read on the sandbox side of code that
  ships inside the ``astrabox`` tree (the in-box control sidecar, the Hermes
  profile/config-merge runtime), with a value the host computed and injected as
  container env. **Never rename these**: the name is the wire between host and
  box, an image built against one name keeps reading that name, and a rename
  therefore breaks every sandbox image not rebuilt in lockstep — with no error,
  because the variable is simply absent and the default takes over.
* ``dev``      — local/debug convenience, gated behind (or synonymous with)
  ``ASTRABOX_LOCAL_MODE``; never meaningful in a real deployment.
* ``test``     — E2E-only fault-injection switches; must never be set in
  production (the code that reads them says so explicitly at the read site).

``default`` conventions
------------------------
Always a string:

* a literal value, given exactly as the read site's own fallback
  (``"300"``, ``"true"``, ``"open_sandbox"``), or ``str()`` of the read site's
  own constant when it has one, so the two cannot differ;
* ``""`` for "unset means off / no override" (the generator renders this as
  *(none)* in the docs table);
* ``"derived"`` for a value computed from another setting rather than a fixed
  fallback (for example, a local metadata directory derived from ``state_dir``) —
  the row's description says what it derives from;
* ``"generated"`` for a value that is auto-created and persisted on first use
  (the vault master key).

``read_site`` is the dotted module path of the primary place the name is read
(``astrabox.common.utils.settings`` etc.); a name read at more than one site
names the primary one here and calls out the others in ``description``.

Patterns
--------
One row, :data:`SECRET_NAME_PATTERN_ROW`, is a *pattern* entry
(``is_pattern=True``): :class:`~astrabox.secrets.SecretProvider` maps an
operator-configured *secret name* (itself an ordinary registry entry, e.g.
``ASTRABOX_SANDBOX_API_KEY_SECRET_NAME``) to
``secret_name.upper().replace("-", "_")`` and reads *that* env var — a name with
no static literal, chosen entirely by the operator. It documents the mechanism
once instead of enumerating every secret-backed var a second time, and is exempt
from the "does this read site still exist" freshness check real entries get.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from astrabox.common.utils.settings import TITLE_MODEL_MAX_TOKENS

Tier = Literal["public", "internal", "injected", "dev", "test"]

_VALID_TIERS: frozenset[str] = frozenset({"public", "internal", "injected", "dev", "test"})


@dataclass(frozen=True)
class EnvVarSpec:
    """One registry row: a single environment variable (or dynamic pattern)."""

    name: str
    tier: Tier
    default: str
    description: str
    read_site: str
    is_pattern: bool = False

    def __post_init__(self) -> None:
        if self.tier not in _VALID_TIERS:
            raise ValueError(
                f"{self.name}: unknown tier {self.tier!r} (want one of {sorted(_VALID_TIERS)})"
            )
        if not self.name:
            raise ValueError("EnvVarSpec.name must be non-empty")
        if not self.read_site:
            raise ValueError(f"{self.name}: read_site must be non-empty")


# name, tier, default, description, read_site
_ROWS: tuple[tuple[str, Tier, str, str, str], ...] = (
    # ---- core LLM / agent-base config (pydantic AstraBoxSettings) ---------
    (
        "ANTHROPIC_BASE_URL",
        "public",
        "https://api.anthropic.com",
        "Base URL of the Anthropic-compatible LLM endpoint the agent loop calls; "
        "the one required setting for a bring-your-own-key install. Aliased with "
        "ASTRABOX_LLM_BASE_URL (same field, either name works).",
        "astrabox.config.settings",
    ),
    (
        "ANTHROPIC_AUTH_TOKEN",
        "public",
        "",
        "Bearer token for the Anthropic-compatible model endpoint. It shares a "
        "setting with ANTHROPIC_API_KEY and ASTRABOX_LLM_AUTH_TOKEN; the first "
        "configured value in that order takes precedence.",
        "astrabox.config.settings",
    ),
    (
        "ANTHROPIC_API_KEY",
        "public",
        "",
        "API key for the Anthropic-compatible model endpoint. Requests use the "
        "x-api-key header when neither bearer-token alias is configured.",
        "astrabox.config.settings",
    ),
    (
        "ANTHROPIC_MODEL",
        "public",
        "claude-opus-5-6",
        "Default model id passed to the agent loop. Aliased with ASTRABOX_LLM_MODEL "
        "(same field, either name works).",
        "astrabox.config.settings",
    ),
    (
        "DEEPSEEK_API_KEY",
        "public",
        "",
        "Provider API key for the bundled LiteLLM DeepSeek routes. When the "
        "single-endpoint setup points ANTHROPIC_BASE_URL at api.deepseek.com, the "
        "bundled gateway uses this credential for the DeepSeek route consumed by "
        "both supported client protocols.",
        "astrabox.deploy.onebox",
    ),
    (
        "OPENAI_API_KEY",
        "public",
        "",
        "Provider API key for the bundled LiteLLM OpenAI routes. It is read "
        "directly by the bundled LiteLLM configuration, not by AstraBox code.",
        "containers.litellm.config",
    ),
    (
        "GEMINI_API_KEY",
        "public",
        "",
        "Provider API key for the bundled LiteLLM Gemini routes. It is read "
        "directly by the bundled LiteLLM configuration, not by AstraBox code.",
        "containers.litellm.config",
    ),
    (
        "OPENAI_COMPATIBLE_BASE_URL",
        "public",
        "",
        "Base URL of the OpenAI-compatible service behind the bundled LiteLLM "
        "route `openai-compatible/*`; an Agent selects "
        "`openai-compatible/<model id>`. Set it together with "
        "OPENAI_COMPATIBLE_API_KEY. It is read directly by the bundled LiteLLM "
        "configuration, not by AstraBox code.",
        "containers.litellm.config",
    ),
    (
        "OPENAI_COMPATIBLE_API_KEY",
        "public",
        "",
        "API key for the OpenAI-compatible service at OPENAI_COMPATIBLE_BASE_URL. "
        "It is read directly by the bundled LiteLLM configuration, not by "
        "AstraBox code.",
        "containers.litellm.config",
    ),
    (
        "LANGFUSE_PUBLIC_KEY",
        "public",
        "",
        "Langfuse project public key for the bundled gateway's model-call "
        "traces (LiteLLM's langfuse_otel logger). Traces are sent only when "
        "both Langfuse keys are set; one key without the other stops the "
        "gateway at startup.",
        "containers.litellm.langfuse_tracing",
    ),
    (
        "LANGFUSE_SECRET_KEY",
        "public",
        "",
        "Langfuse project secret key for the bundled gateway's model-call "
        "traces (LiteLLM's langfuse_otel logger). Traces are sent only when "
        "both Langfuse keys are set; one key without the other stops the "
        "gateway at startup.",
        "containers.litellm.langfuse_tracing",
    ),
    (
        "LANGFUSE_HOST",
        "public",
        "",
        "Origin of the Langfuse deployment that receives the bundled gateway's "
        "traces, such as https://cloud.langfuse.com. Unset sends to Langfuse "
        "Cloud US (https://us.cloud.langfuse.com). Set without both Langfuse "
        "keys, it stops the gateway at startup.",
        "containers.litellm.langfuse_tracing",
    ),
    (
        "ASTRABOX_LLM_BASE_URL",
        "public",
        "https://api.anthropic.com",
        "AstraBox-namespaced alias of ANTHROPIC_BASE_URL — same field, either name works.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_LLM_AUTH_TOKEN",
        "public",
        "",
        "AstraBox-prefixed alias of ANTHROPIC_AUTH_TOKEN. Either name configures "
        "the same bearer-token setting.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_LLM_MODEL",
        "public",
        "claude-opus-5-6",
        "AstraBox-namespaced alias of ANTHROPIC_MODEL — same field, either name works.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_ENV",
        "public",
        "community",
        "Deployment environment label (diagnostic) and the app-{env}.yml YAML-overlay "
        "selector. Aliased with SERVER_ENV.",
        "astrabox.config.settings",
    ),
    (
        "SERVER_ENV",
        "public",
        "community",
        "Alias of ASTRABOX_ENV used by YAML overlay selection and administrator "
        "diagnostics.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_BACKEND",
        "public",
        "open_sandbox",
        "Name of the default sandbox backend: a RuntimeProfile that names no "
        "backend uses it, and the first Agent is seeded with it. Startup rejects "
        "a name that is not installed or not enabled.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_BACKENDS",
        "public",
        "derived",
        "Comma-separated names of the sandbox backends this deployment enables. "
        "Empty enables only ASTRABOX_SANDBOX_BACKEND. Installed backends outside "
        "this list are not offered to RuntimeProfiles, are not swept by background "
        "inventory or workspace-mount reconciliation, and records that name them "
        "fail with SANDBOX_BACKEND_DISABLED. Startup rejects a name that is not "
        "installed, a repeated name, and a list without ASTRABOX_SANDBOX_BACKEND.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_CPU_LIMIT",
        "public",
        "1",
        "CPU limit of a conversation's own box (RuntimeProfile "
        "sandbox_tenancy=conversation), as a Kubernetes quantity (2, 0.5, "
        "500m), for every such box: created on demand, prepared in a pool, or "
        "replacing a lost one. A backend that cannot honour it refuses the "
        "create with SANDBOX_RESOURCES_UNSUPPORTED before anything is "
        "allocated; the bundled OpenSandbox server on Docker lowers a CPU limit "
        "above the host's CPU count to that count. A RuntimeProfile's sandbox_cpu "
        "replaces it for that profile's boxes, and caps their CPU request.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_MEMORY_LIMIT",
        "public",
        "1Gi",
        "Memory limit of a conversation's own box, as a Kubernetes quantity "
        "(1Gi, 768Mi). Startup refuses a value that is not a quantity. A "
        "RuntimeProfile's sandbox_memory replaces it, and the memory request, for "
        "that profile's boxes.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_CPU_REQUEST",
        "public",
        "250m",
        "CPU request of a conversation's own box: the Kubernetes scheduler's "
        "reservation, not a ceiling. Startup refuses one above "
        "ASTRABOX_SANDBOX_CPU_LIMIT.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_MEMORY_REQUEST",
        "public",
        "1Gi",
        "Memory request of a conversation's own box: the Kubernetes scheduler's "
        "reservation, not a ceiling. Startup refuses one above "
        "ASTRABOX_SANDBOX_MEMORY_LIMIT.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SHARED_SANDBOX_CPU_LIMIT",
        "public",
        "4",
        "CPU limit of an Agent's shared box (RuntimeProfile "
        "sandbox_tenancy=agent), as a Kubernetes quantity, for every such box. "
        "A shared box admits another conversation while its free memory allows, "
        "so its size decides how many it holds. A RuntimeProfile's sandbox_cpu "
        "replaces it for that profile's boxes, and caps their CPU request.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SHARED_SANDBOX_MEMORY_LIMIT",
        "public",
        "4Gi",
        "Memory limit of an Agent's shared box, as a Kubernetes quantity. A "
        "RuntimeProfile's sandbox_memory replaces it, and the memory request, for "
        "that profile's boxes.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SHARED_SANDBOX_CPU_REQUEST",
        "public",
        "1",
        "CPU request of an Agent's shared box. Startup refuses one above "
        "ASTRABOX_SHARED_SANDBOX_CPU_LIMIT.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SHARED_SANDBOX_MEMORY_REQUEST",
        "public",
        "4Gi",
        "Memory request of an Agent's shared box. Startup refuses one above "
        "ASTRABOX_SHARED_SANDBOX_MEMORY_LIMIT.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_ASSISTANT_SANDBOX_CPU_LIMIT",
        "public",
        "1",
        "CPU limit of an Assistant's workspace box, as a Kubernetes quantity, "
        "for every such box. The box stays running between messages so the "
        "Assistant can answer its channels and run its scheduled jobs. A "
        "RuntimeProfile's sandbox_cpu replaces it for that profile's boxes, and "
        "caps their CPU request.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_ASSISTANT_SANDBOX_MEMORY_LIMIT",
        "public",
        "1Gi",
        "Memory limit of an Assistant's workspace box, as a Kubernetes quantity. "
        "Hermes and its desktop use about 860Mi when idle. A RuntimeProfile's "
        "sandbox_memory replaces it, and the memory request, for that profile's "
        "boxes.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_ASSISTANT_SANDBOX_CPU_REQUEST",
        "public",
        "100m",
        "CPU request of an Assistant's workspace box. An idle Assistant uses "
        "about 50m. Startup refuses one above ASTRABOX_ASSISTANT_SANDBOX_CPU_LIMIT.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_ASSISTANT_SANDBOX_MEMORY_REQUEST",
        "public",
        "1Gi",
        "Memory request of an Assistant's workspace box. Startup refuses one "
        "above ASTRABOX_ASSISTANT_SANDBOX_MEMORY_LIMIT.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_QUOTA_BOXES",
        "public",
        "",
        "Most sandboxes one sandbox backend runs for this deployment, counting "
        "boxes being created, prepared in pools and awaiting confirmed "
        "destruction. A create past it is refused with "
        "SANDBOX_CAPACITY_EXHAUSTED. Empty or unlimited sets no ceiling. "
        "Startup refuses a ceiling on a backend that cannot list its sandboxes.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_QUOTA_MEMORY",
        "public",
        "",
        "Most memory, summed over box limits and the egress sidecar each Docker "
        "box runs beside it, that one backend's sandboxes may hold (a "
        "Kubernetes quantity such as 12Gi). Empty: on the bundled Docker "
        "server, the Docker host's memory less 4Gi; elsewhere no ceiling. "
        "unlimited sets none. Startup logs the value in force and where it came "
        "from, and warns when it is derived from the host: the host's memory "
        "says nothing about other software running on it.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_QUOTA_CPU",
        "public",
        "",
        "Most CPU, summed over box limits and their sidecars, that one "
        "backend's sandboxes may hold (a Kubernetes quantity). Empty or "
        "unlimited sets no ceiling.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SANDBOX_QUOTA_CONCURRENT_CREATES",
        "public",
        "",
        "Most sandboxes one backend creates at once. Empty or unlimited sets no "
        "ceiling.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_STORAGE_PROVIDER",
        "public",
        "mounted_volume",
        "Name of the registered storage provider that confirms a box's durable "
        "workspace arrived. Independent of ASTRABOX_SANDBOX_BACKEND — where a "
        "workspace lives is a durability decision, not a sandbox runtime one. "
        "Startup rejects unknown names. 'mounted_volume' supplies the deployment's "
        "backing filesystem; each sandbox backend's workspace route brings it into "
        "boxes (the OpenSandbox backend's through host mergerfs views), "
        "independently of the selected medium. 'aws_efs' verifies an "
        "operator-owned EFS CSI-backed PVC on Kubernetes. Additional providers can "
        "be installed through the astrabox.providers.storage entry-point group, "
        "including custom cold/warm tiering providers implementing the tiering seam. "
        "For transparent POSIX tiering without custom code, mount a JuiceFS volume "
        "(fuse.juicefs) and keep 'mounted_volume'.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_WORKSPACE_COOL_IDLE_SECONDS",
        "public",
        "86400",
        "Idle seconds after which an inactive workspace is automatically cooled to "
        "cold storage when tiering is enabled.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_WORKSPACE_COLD_RETENTION_SECONDS",
        "public",
        "2592000",
        "Seconds a deleted session's cold workspace archive is retained before expiry GC.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_WORKSPACE_ARCHIVE_MAX_BYTES",
        "public",
        "10737418240",
        "Maximum total uncompressed workspace size in bytes eligible for cold archiving; "
        "larger workspaces are skipped and reported instead of truncated.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_EFS_FILE_SYSTEM_ID",
        "public",
        "",
        "Existing AWS EFS filesystem ID (fs-...), required when "
        "ASTRABOX_STORAGE_PROVIDER=aws_efs. The provider requires Kubernetes, "
        "shared workspace topology, and a Bound ReadWriteMany PVC configured by "
        "ASTRABOX_SANDBOX_WORKSPACE_VOLUME. Its PV must use efs.csi.aws.com, "
        "exactly this filesystem ID as volumeHandle, and encryption in transit. "
        "EFS resources, CSI installation and credentials remain deployment-owned.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_STATE_DIR",
        "public",
        "./.astrabox",
        "Private state directory for this Environment's generated keys, OpenSandbox "
        "metadata and local artifacts. Use a separate directory or volume for each "
        "Environment; retain its existing directory and keys during upgrades.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_SCHEDULER_PROVIDER",
        "public",
        "dbos",
        "Scheduler provider that runs scheduled Deployments (cron dispatch, Run "
        "ledger, retries and recovery); 'none' disables scheduled Deployments, "
        "and startup then refuses while an enabled one is stored. The built-in "
        "'dbos' keeps its state in the platform's PostgreSQL database. Other "
        "providers install through the astrabox.providers.scheduler entry-point "
        "group.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_ENVIRONMENT_NAME",
        "public",
        "astrabox",
        "Immutable Environment owning this process's Agent/Assistant definitions, "
        "profiles, credentials, authorization, history, native state and runtime resources. "
        "Replicas of one Environment use the same name; other Environments use different "
        "names, separate databases, database credentials, state directories and membership. "
        "A database accepts one persisted Environment name. Requires 3–30 lowercase "
        "letters, digits, underscores or hyphens, starting with a letter or digit.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_A2A_GRPC_CONFIG",
        "public",
        "",
        "Path to the A2A gRPC listener TOML file (listen, endpoint, http_base_url, tls_cert, tls_key). "
        "Requires TLS and scoped bearer authentication. Empty disables the listener.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_A2A_PUSH_URLS",
        "public",
        "",
        "Comma-separated exact public HTTPS callback URLs approved to receive A2A task updates. "
        "No credentials, query or fragment. Empty disables push notifications.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_AGENT_PREWARM_ENABLED",
        "public",
        "true",
        "Use prepared Agent capacity in this Environment. False selects cold admission "
        "and disables pool creation, refill and acquisition without changing the "
        "Agent's configured prepared_capacity. Retirement and cleanup apply only to "
        "this Environment's inventory.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_BACKGROUND_EXECUTION_ENABLED",
        "public",
        "true",
        "Run channel and scheduler workers in this Environment. False retains interactive "
        "work and Environment-owned runtime ingestion, recovery, cleanup and active sandbox keepalive; "
        "Agent prewarming is controlled separately.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_PERSISTENCE_PROVIDER",
        "public",
        "postgres",
        "Relational persistence provider registered in astrabox.providers.persistence. "
        "The built-in postgres provider uses SQLAlchemy and asyncpg. Providers supply "
        "compatible SQLAlchemy engines, native conflict operations, schema and physical "
        "coordination guarantees; repository "
        "workflows stay shared in the platform. Selecting a provider alone does not "
        "establish dialect support.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_DB_URL",
        "public",
        "",
        "Native connection URL for ASTRABOX_PERSISTENCE_PROVIDER; postgres uses "
        "postgresql://. The maintained local launchers "
        "populate it from generated service-scoped credentials; direct and external "
        "deployments must set it explicitly. The server does not start with any "
        "URL unsupported by the selected provider.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_DB_PASSWORD_FILE",
        "internal",
        "",
        "Compose secret file containing only the AstraBox PostgreSQL role password. "
        "The bundled launcher builds ASTRABOX_DB_URL at process start; an explicit "
        "URL takes precedence.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_DB_HOST",
        "internal",
        "postgres",
        "PostgreSQL service hostname used only with ASTRABOX_DB_PASSWORD_FILE.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_DB_PORT",
        "internal",
        "5432",
        "PostgreSQL service port used only with ASTRABOX_DB_PASSWORD_FILE.",
        "astrabox.deploy.onebox",
    ),
    (
        "LITELLM_DATABASE_PASSWORD_FILE",
        "internal",
        "",
        "Compose secret file containing only the LiteLLM PostgreSQL role password. "
        "The bundled launcher builds LiteLLM's DATABASE_URL at process start; an "
        "explicit DATABASE_URL takes precedence.",
        "astrabox.deploy.onebox",
    ),
    (
        "DATABASE_URL",
        "internal",
        "",
        "Database URL consumed by the embedded LiteLLM process. The maintained "
        "Compose launcher builds it from LiteLLM's service-scoped password file; "
        "an explicit value is reserved for externally managed deployments.",
        "astrabox.deploy.onebox",
    ),
    (
        "LITELLM_DATABASE_HOST",
        "internal",
        "postgres",
        "PostgreSQL service hostname used only with LITELLM_DATABASE_PASSWORD_FILE.",
        "astrabox.deploy.onebox",
    ),
    (
        "LITELLM_DATABASE_PORT",
        "internal",
        "5432",
        "PostgreSQL service port used only with LITELLM_DATABASE_PASSWORD_FILE.",
        "astrabox.deploy.onebox",
    ),
    # ---- model / sandbox credential resolution (runtime config resolver) ---
    (
        "ASTRABOX_MODEL_API_KEY",
        "public",
        "",
        "Operator override for the model credential used by Agent Sessions. It "
        "takes precedence over ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, and "
        "ASTRABOX_LLM_AUTH_TOKEN.",
        "astrabox.core.service.orchestrator.runtime.config_resolver",
    ),
    (
        "ASTRABOX_MODEL_API_KEY_SECRET_NAME",
        "public",
        "",
        "Name of the service-side secret entry that supplies the model API key. This "
        "keeps the credential out of plaintext deployment variables.",
        "astrabox.core.service.orchestrator.runtime.config_resolver",
    ),
    (
        "ASTRABOX_MODEL_BASE_URL",
        "public",
        "",
        "Model endpoint requested from the selected model-endpoint plugin when no "
        "plugin-specific endpoint replaces it. Built-in LiteLLM uses "
        "ASTRABOX_LITELLM_BASE_URL for Agent inference.",
        "astrabox.core.service.orchestrator.runtime.config_resolver",
    ),
    (
        "ASTRABOX_MODEL_NAME",
        "public",
        "",
        "Overrides the deployment's default model (ANTHROPIC_MODEL): the model an "
        "Assistant that selects none runs, title requests use when "
        "ASTRABOX_TITLE_MODEL_NAME is empty, and a new installation seeds its "
        "Agents with. Every Agent runs the model it names.",
        "astrabox.core.service.orchestrator.runtime.config_resolver",
    ),
    (
        "ASTRABOX_ACCOUNT_URL",
        "internal",
        "",
        "Optional external account page URL exposed to the console for navigation links.",
        "astrabox.api.routes.auth",
    ),
    (
        "ASTRABOX_BILLING_URL",
        "internal",
        "",
        "Optional external billing page URL exposed to the console for navigation links.",
        "astrabox.api.routes.auth",
    ),
    (
        "ASTRABOX_SUPPORT_URL",
        "internal",
        "",
        "Optional external support or help page URL exposed to the console for navigation links.",
        "astrabox.api.routes.auth",
    ),
    (
        "ASTRABOX_BYOK_ALLOW_PRIVATE_URLS",
        "internal",
        "false",
        "Allow private or loopback base URLs when validating personal BYOK model endpoints.",
        "astrabox.core.service.model_accounts.byok",
    ),
    (
        "ASTRABOX_CLOUD_MODELS_CATALOG_JSON",
        "internal",
        "",
        "Optional JSON catalog restricting and describing gateway-hosted models in the model picker.",
        "astrabox.providers.model",
    ),
    (
        "ASTRABOX_CLOUD_MODELS_DEFAULT_ID",
        "internal",
        "",
        "Optional default model ID selected from the configured model catalog.",
        "astrabox.providers.model",
    ),
    (
        "ASTRABOX_SANDBOX_API_KEY",
        "dev",
        "",
        "Plaintext sandbox API key override; only honored when "
        "allow_plaintext_sandbox_api_key() is true (local mode or "
        "ASTRABOX_ALLOW_PLAINTEXT_SANDBOX_API_KEY), else logged and ignored.",
        "astrabox.core.service.orchestrator.runtime.config_resolver",
    ),
    (
        "ASTRABOX_ALLOW_PLAINTEXT_MODEL_API_KEY",
        "dev",
        "false",
        "Gate that allows a plaintext model API key stored inside the environment's "
        "provider_access to be honored outside local mode (local mode already implies "
        "it).",
        "astrabox.core.service.orchestrator.runtime.config_resolver",
    ),
    (
        "ASTRABOX_ALLOW_PLAINTEXT_SANDBOX_API_KEY",
        "dev",
        "false",
        "Gate that allows a plaintext ASTRABOX_SANDBOX_API_KEY to be honored outside "
        "local mode (local mode already implies it).",
        "astrabox.core.service.orchestrator.runtime.config_resolver",
    ),
    (
        "ASTRABOX_LOCAL_MODE",
        "public",
        "false",
        "Enables local-development features: explicitly permitted plaintext model "
        "and sandbox keys, latest-version CLI installation, and per-Session debug "
        "paths. Standard bring-your-own-key deployments leave this false and use "
        "the regular credential settings.",
        "astrabox.core.service.orchestrator.runtime.config_resolver",
    ),
    (
        "ASTRABOX_REMOTE_CWD",
        "internal",
        "/workspace",
        "Overrides the in-sandbox working directory the agent runs in. The default "
        "matches the bundled image workspace; a custom value must remain writable "
        "by the image's workload account.",
        "astrabox.core.service.orchestrator.runtime.config_resolver",
    ),
    # ---- common/utils/settings.py: AstraBoxRuntimeSettings -----------------
    (
        "ASTRABOX_SANDBOX_OPENAPI_BASE_URL",
        "internal",
        "",
        "Base URL of the OpenSandbox lifecycle API, consumed by the open_sandbox "
        "backend (must carry an explicit http:// or https:// scheme — see "
        "docs/providers/opensandbox.md). Leave it unset to have the AstraBox image "
        "start a lifecycle server of its own alongside the app.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_ENDPOINT_VIA_SERVER_PROXY",
        "internal",
        "false",
        "How the open_sandbox backend reaches a sandbox. False (default) takes the "
        "direct route: AstraBox dials the endpoint the lifecycle server returns — "
        "on Docker, the sandbox's published execd port (ASTRABOX_PUBLISH_HOST_IP "
        "for the bundled server); "
        "on Kubernetes, the Pod or ingress address. The Compose deployment uses it, "
        "because its bundled lifecycle server shares AstraBox's network namespace. "
        "True asks for endpoints that point at the lifecycle server itself, which "
        "relays each request (HTTP, SSE and WebSocket) to the sandbox — only for a "
        "deployment whose AstraBox cannot reach those addresses. The relay drops "
        "Cookie and Authorization headers and replaces Host, so the DeepSeek "
        "Harness and Hermes engines, whose in-box services authenticate with them, "
        "cannot start through it.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_SECURE_ACCESS",
        "public",
        "false",
        "Protect browser-facing sandbox ports with OpenSandbox Secure Access. "
        "This requires the Kubernetes runtime, ingress.mode=gateway, and matching "
        "signing keys on the lifecycle server and the OpenSandbox ingress component. "
        "AstraBox opts cold-created and prewarmed sandboxes into protection and "
        "returns short-lived signed URLs. Docker does not support this setting and "
        "the bundled launcher refuses it there.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_EXECD_ACCESS_TOKEN",
        "public",
        "false",
        "Give each new Docker sandbox's execd a per-sandbox access token. Unset, "
        "a sandbox's execd answers anyone who reaches its published port on the "
        "Docker bridge gateway, so other containers on the bridge and processes "
        "on the host can run commands and read files in it. True closes that for "
        "sandboxes created afterwards. On the Docker runtime a browser reaches an "
        "in-box port only through execd and cannot send the token, so with true "
        "HTML preview, the Browser panel, exposed ports and Pi Agents that share "
        "a sandbox between conversations are unavailable. Applies only to the "
        "bundled lifecycle server on Docker; elsewhere true refuses every "
        "sandbox create.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_ENDPOINT_SCHEME",
        "public",
        "",
        "Scheme for OpenSandbox data-plane URLs: http or https. Leave unset when "
        "the lifecycle API and the ingress/execd endpoint use the same scheme. Set "
        "it when an internal HTTP lifecycle API returns routes served by an HTTPS "
        "ingress gateway.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_ENDPOINT_URL_TTL_SECONDS",
        "internal",
        "900",
        "Lifetime of a browser URL minted through OpenSandbox Secure Access. The "
        "accepted range is 60 to 86400 seconds; the default is 15 minutes.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_REQUEST_TIMEOUT_SECONDS",
        "internal",
        "15",
        "HTTP request timeout for the OpenSandbox lifecycle SDK client, consumed by "
        "the open_sandbox backend.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_READY_TIMEOUT_SECONDS",
        "internal",
        "120",
        "How long the open_sandbox backend waits for a newly created sandbox to report ready.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_RUNNER_INTERACTION_WAIT_SECONDS",
        "internal",
        "120",
        "How long the in-box runner keeps holding an answer slot for a host that is "
        "not connected, before it stops waiting. Sent to the runner on every "
        "activation.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_AGENT_PREWARM_REDIS_URL",
        "internal",
        "",
        "The OpenSandbox backend's pool coordination store: the Redis URL its "
        "official client-side pool keeps shared idle-capacity state in. Redis is "
        "not AstraBox's product database and stores no workspace, credential, "
        "Agent, or Session data. Without it the OpenSandbox client pool cannot "
        "run, so an Agent on that backend is refused prepared capacity and one "
        "created without choosing is stored with 0 (with it, 1); bundled Compose "
        "sets it.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_PREPARED_CAPACITY_LIMIT",
        "public",
        "0",
        "Ceiling on the sum of every Agent's prepared_capacity. Creating or "
        "updating an Agent that would raise the sum above it is refused. Set it "
        "where idle sandboxes reserve nothing, such as a Docker host, so one "
        "Agent's capacity cannot exhaust the host. 0 means no ceiling.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_API_KEY_SECRET_NAME",
        "public",
        "",
        "Name of the secret holding the OpenSandbox platform API key (resolved via "
        "SecretProvider).",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_GIT_HTTPS_TOKEN_SECRET_NAME",
        "public",
        "",
        "Name of the secret holding a Git host HTTPS access token. It is used "
        "only where a sandbox backend cannot reach Git over SSH and an SSH "
        "repository is cloned over HTTPS instead, and only for the host in "
        "ASTRABOX_GIT_HTTPS_TOKEN_HOST. Startup refuses it on a backend that "
        "clones over SSH. A repository declared as HTTPS never receives it; "
        "private HTTPS sources use an http_basic Vault credential.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_GIT_HTTPS_TOKEN_HOST",
        "public",
        "",
        "The one Git host ASTRABOX_GIT_HTTPS_TOKEN_SECRET_NAME authenticates to, "
        "for example github.com. Required with that setting and refused without "
        "it; a clone of any other host does not receive the token.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_DEPLOY_KEY_SECRET_NAMES",
        "public",
        "",
        "Comma-separated secret names that Agent and Assistant repositories and Skills may "
        "use as deploy_key_secret_name, for example your-repo-deploy-key. Each "
        "name resolves like every secret name (upper-cased, hyphens to "
        "underscores). Any other name is refused with "
        "AGENT_DEPLOY_KEY_NOT_ALLOWED, so an author cannot read an arbitrary "
        "server environment variable. Empty allows none.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SPEECH_INPUT_MODELS",
        "public",
        "[]",
        "JSON list of gateway transcription route names offered in voice input. "
        "The first is the default; empty disables voice input. Uses the existing "
        "model endpoint provider and session inference credentials.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_MODEL_ENDPOINT_PROVIDER",
        "public",
        "",
        "Selects the ModelEndpointProvider that decides the sandbox's wire endpoint. "
        "Empty selects the provider that declares itself as the deployment default.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_EXTENSION_PROVIDER",
        "public",
        "",
        "Selects the ExtensionProvider whose MCP server and Skill catalog Agents "
        "and Assistants select from, and which supplies runtime bindings and "
        "provider-owned MCP request authorization. Empty selects the provider "
        "that declares itself as the deployment default (litellm). 'none' runs no "
        "catalog: Agents and Assistants use only the MCP servers, Skills and "
        "packages written on them, and a record that still holds a catalog "
        "selection is named at startup and fails new work with "
        "EXTENSION_CATALOG_DISABLED until that selection is removed. Startup "
        "refuses a name no installed provider registers.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_MODEL_ACCOUNT_POOL_ENABLED",
        "public",
        "false",
        "Turn on the team pool of ChatGPT accounts. A conversation on a ChatGPT plan "
        "RuntimeProfile whose owner's account reported its plan usage limit spends, from "
        "its next response on, the owner's other accounts and then accounts other members "
        "of the organization shared with the team. False: a conversation spends only its "
        "owner's chosen account, and no account can be shared. YAML: "
        "astrabox.model_accounts.pool_enabled. Restart to apply.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_TITLE_MODEL_ENABLED",
        "public",
        "true",
        "Enable automatic conversation titles and process summaries. False sends no "
        "label-model requests; existing labels and normal Agent turns remain available. "
        "YAML: astrabox.title_model.enabled. Restart to apply.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_TITLE_MODEL_BASE_URL",
        "public",
        "",
        "Base URL of a separate model endpoint for titles and process summaries. "
        "Empty uses the model endpoint provider's server-side address (for LiteLLM: "
        "ASTRABOX_LITELLM_SERVER_BASE_URL, an external shared URL, or the embedded "
        "gateway's loopback), not the address sandboxes use. A URL that is not that "
        "address (compared by scheme, host, port and path) requires "
        "ASTRABOX_TITLE_MODEL_API_KEY or ASTRABOX_TITLE_MODEL_API_KEY_SECRET_NAME; "
        "startup refuses it without one.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_TITLE_MODEL_NAME",
        "public",
        "",
        "Model route for titles and process summaries. Empty uses the deployment's "
        "default model. With DeepSeek's endpoint "
        "and the bundled gateway, the entry point sets it to the native "
        "deepseek/<model> route, which disables DeepSeek's thinking; point it at a "
        "non-thinking route for any provider whose route cannot.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_TITLE_MODEL_API_KEY",
        "public",
        "",
        "API key for title and process-summary requests. Empty uses the model "
        "endpoint provider's server credential (for LiteLLM: "
        "ASTRABOX_LITELLM_API_KEY, else LITELLM_MASTER_KEY), which is sent only to "
        "the gateway's own server-side address. Required when "
        "ASTRABOX_TITLE_MODEL_BASE_URL names any other endpoint.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_TITLE_MODEL_API_KEY_SECRET_NAME",
        "public",
        "",
        "Name of the secret holding the title-generation model's API key.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_TITLE_MODEL_MAX_TOKENS",
        "internal",
        str(TITLE_MODEL_MAX_TOKENS),
        "Max output tokens for title and process-summary completions. They send "
        "reasoning_effort none; on a route that cannot disable reasoning, the "
        "reasoning counts against this cap, and a reply that runs out has no text.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_TITLE_MODEL_REQUEST_TIMEOUT_SECONDS",
        "public",
        "60",
        "Positive, finite HTTPX network inactivity timeout in seconds for title "
        "requests. YAML: astrabox.title_model.request_timeout_seconds. Does not "
        "limit the whole Agent turn or add retries. Restart to apply.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_MCP_PROXY_BASE_URL",
        "public",
        "",
        "Base URL sandboxes use for platform-MCP and Session callback requests. A "
        "container deployment derives the server's bridge address when empty; a "
        "host deployment sets it explicitly, for example "
        "http://host.docker.internal:8000.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_MCP_GATEWAY_URL",
        "public",
        "",
        "Optional URL of an external AgentGateway MCP data plane reachable by "
        "sandboxes (for example http://agentgateway:3000). When set, remote "
        "HTTP/SSE MCP servers are routed through this gateway with a signed "
        "per-session capability header instead of direct sandbox egress.",
        "astrabox.core.service.orchestrator.runtime.mcp_servers",
    ),
    (
        "ASTRABOX_MCP_GATEWAY_AUTH_SECRET",
        "public",
        "",
        "Optional shared secret required in the X-AstraBox-Gateway-Secret "
        "header on /api/v1/mcp-gateway/ext-authz calls from AgentGateway.",
        "astrabox.api.routes.mcp_gateway",
    ),
    (
        "ASTRABOX_MCP_GATEWAY_ALLOW_PRIVATE_TARGETS",
        "public",
        "",
        "Allow AgentGateway dynamic MCP forwarding to target private, loopback, "
        "or single-label internal hostnames. Defaults to false (SSRF protection).",
        "astrabox.api.routes.mcp_gateway",
    ),
    # ---- NAS-backed workspaces (backends that mount at runtime) -------------
    # The pair below applies only to a sandbox backend that performs the runtime
    # NFS mount, i.e. one leaving the seam's `uses_create_oss_mounts` at its
    # False default. The bundled `open_sandbox` backend declares that flag and
    # mounts at sandbox-create time instead, so setting the pair there is
    # refused at startup (astrabox.bootstrap) rather than ignored: it would move
    # the agent's cwd to /root/workspace with nothing mounted under it.
    # ASTRABOX_NAS_BASE_PATH is separate — it is the storage-tree prefix and is
    # read on every backend, including open_sandbox.
    (
        "ASTRABOX_NAS_ENABLED",
        "public",
        "false",
        "Enables the NAS-backed shared workspace mount, and moves the agent's cwd to "
        "the mount target (/root/workspace). Only honored by a sandbox backend that "
        "mounts at runtime; the bundled open_sandbox backend mounts at create time, "
        "and setting this with it selected is refused at startup.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_NAS_ENDPOINT",
        "public",
        "",
        "NAS endpoint address; required when ASTRABOX_NAS_ENABLED is set. Same "
        "backend condition as ASTRABOX_NAS_ENABLED.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_WORKSPACE_VOLUME",
        "public",
        "",
        "Optional platform volume that durable workspace files are mounted "
        "from — a PersistentVolumeClaim on Kubernetes, a named volume on Docker. "
        "Each Agent conversation and each Assistant is a subPath under it, so one "
        "volume serves the deployment and a pooled box (created before the "
        "conversation that borrows it) can still carry it. Empty leaves workspace "
        "files on the sandbox's temporary filesystem. Workspace file persistence "
        "is separate from database-backed SessionStore recovery.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_WORKSPACE_RECLAIM_LIVE_TIMEOUT_SECONDS",
        "public",
        "60",
        "Timeout in seconds for emptying an unclaimed prewarmed workspace inside a "
        "live sandbox before falling back to offline reclamation.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_ASSISTANT_PROFILE_ON_WORKSPACE_VOLUME",
        "public",
        "true",
        "When persistent workspace storage is enabled, also mount the Assistant's "
        "live engine profile on that volume. False mounts only workspace files "
        "and keeps the profile on the sandbox filesystem; native and profile "
        "snapshots still use the platform database and the same save barriers. "
        "A mounted profile requires the vendor's SQLite filesystem semantics.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_WORKSPACE_MOUNTER_IMAGE",
        "public",
        "derived",
        "Image built from containers/workspace-mounter/Dockerfile, used by the "
        "OpenSandbox backend's workspace route whenever "
        "ASTRABOX_SANDBOX_WORKSPACE_VOLUME is set; runs outside user sandboxes. "
        "Unset, it is the release image "
        "<ASTRABOX_IMAGE_PREFIX>workspace-mounter:<ASTRABOX_IMAGE_TAG>, which is "
        "published for amd64 only.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_WORKSPACE_STORAGE_TOPOLOGY",
        "public",
        "local",
        "Workspace storage topology: local for one sandbox host, shared for "
        "a filesystem shared by all eligible sandbox hosts. The OpenSandbox "
        "backend's mergerfs route rejects local storage on multi-node Kubernetes "
        "clusters.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_WORKSPACE_MOUNT_ROOT",
        "public",
        "/var/lib/astrabox/workspace-mounts",
        "Host-side root for mergerfs mount entries and their control state. "
        "Separate from the backing workspace volume; never a user workspace.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_NAS_BASE_PATH",
        "public",
        "/astrabox",
        "Base path under the NAS mount used for Session workspaces. It prefixes "
        "the persistent workspace path on every storage backend.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_AGENT_ENABLED",
        "public",
        "true",
        "Enables the Agent APIs and Session creation.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_AGENT_SANDBOX_RENEW_TTL_SECONDS",
        "internal",
        "604200",
        "Lease TTL an Assistant's workspace sandbox is created with and renewed to on activity; a conversation's sandbox uses ASTRABOX_SANDBOX_LEASE_SECONDS.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_EXPIRATION_WATCHER_INTERVAL_SECONDS",
        "internal",
        "300",
        "Poll interval for the background watcher that renews/expires sandboxes nearing lease end.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_EXPIRATION_WATCHER_THRESHOLD_SECONDS",
        "internal",
        "3600",
        "How far ahead of lease expiry the watcher treats a sandbox as due for renewal.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_REPROVISION_COOLDOWN_SECONDS",
        "internal",
        "600",
        "Minimum interval between reprovision attempts for the same session.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_LEASE_SECONDS",
        "internal",
        "14400",
        "The conversation sandbox lease; renewed while the runtime reports work "
        "(working, waiting or background), however long one response runs. An "
        "abandoned session dies roughly one lease after its last activity.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_IDLE_ACTION",
        "internal",
        "terminate",
        "Seeds a RuntimeProfile's own idle_action when one is created without "
        "stating it. Every RuntimeProfile then carries its own value, and that is "
        "what a lapsed lease acts on; this setting is not consulted again. "
        "'terminate' destroys the sandbox and its workspace, 'pause' commits "
        "the filesystem and frees the compute so the next turn resumes the same "
        "sandbox with its files. 'pause' is refused at startup unless the "
        "sandbox backend declares it can snapshot.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_PARKED_RETENTION_SECONDS",
        "internal",
        "604800",
        "Retention period for a paused sandbox whose RuntimeProfile uses "
        "idle_action=pause. Expiry deletes the sandbox record; configure the OCI "
        "registry with a matching policy for snapshot images.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_EGRESS_DNS_UPSTREAM",
        "internal",
        "",
        "Host-controlled DNS resolver passed only to the OpenSandbox outbound "
        "proxy. Maintained Compose points it at a DNS-only bridge container; "
        "the standalone server image uses its private CoreDNS listener. "
        "Sandbox Environment variables cannot set or override it because DNS "
        "controls where a credential-bound hostname is sent.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_EGRESS_DNS_UPSTREAM_DEFAULT",
        "internal",
        "",
        "Fallback DNS address used only when the bundled protected gateway "
        "actually starts and no dedicated DNS edge has supplied the active "
        "upstream. An external model gateway continues to use ordinary DNS.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_SANDBOX_GATEWAY_IP",
        "internal",
        "",
        "Private sandbox-edge address that the bundled CoreDNS resolver maps "
        "gateway.astrabox.test to. The maintained Compose launcher discovers "
        "it; source-development scripts set it for their temporary edge.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_SANDBOX_EDGE_SERVICE",
        "internal",
        "",
        "Compose service name of the single-purpose sandbox callback/model "
        "proxy. The bundled launcher discovers its bridge address from Docker labels. "
        "The all-in-one image creates this edge itself, sets the value and refuses "
        "a supplied one.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_SANDBOX_DNS_EDGE_SERVICE",
        "internal",
        "",
        "Compose service name of the DNS-only bridge forwarder used as the "
        "OpenSandbox egress DNS upstream. The bundled launcher discovers its "
        "address from Docker labels and routes sandbox DNS directly to it. The "
        "all-in-one image creates this edge itself, sets the value and refuses a "
        "supplied one.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_SANDBOX_EDGE_CALLBACK_PORT",
        "internal",
        "8000",
        "Port the sandbox-edge container exposes for capability-scoped "
        "platform callbacks; the maintained proxy listens on 8000.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_SANDBOX_EDGE_NETWORK",
        "internal",
        "",
        "Compose network key of the private internal network the sandbox edges "
        "reach the server on. The bundled launcher connects both edges to it, "
        "so no server port is published on the Docker bridge sandboxes share. "
        "Required whenever ASTRABOX_SANDBOX_EDGE_SERVICE is set. The all-in-one "
        "image creates this network itself, sets the value and refuses a supplied one.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_SANDBOX_EGRESS_DENY_CIDRS",
        "internal",
        "",
        "Comma-separated IP networks every sandbox's egress policy denies in "
        "every networking mode, ahead of every allow rule. Empty lets the "
        "bundled Docker launcher fill it with Docker's built-in bridge subnet "
        "minus the sandbox edge, so a sandbox cannot reach another sandbox or "
        "the bridge gateway where sandbox ports are published. An explicit value "
        "replaces that derived list.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_LEASE_RENEW_THRESHOLD_SECONDS",
        "internal",
        "3600",
        "Renew a conversation's sandbox lease only once less than this remains.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_ENABLED",
        "public",
        "true",
        "Master feature flag (is_astrabox_enabled()); false disables the feature wholesale.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_PORT",
        "public",
        "8000",
        "Listen port for `astrabox serve` / uvicorn. Also read (container-only) to "
        "derive the sandbox callback URL when ASTRABOX_MCP_PROXY_BASE_URL is unset.",
        "astrabox.cli.serve",
    ),
    # ---- serve / main.py bootstrap -----------------------------------------
    (
        "ASTRABOX_HOST",
        "public",
        "127.0.0.1",
        "Bind address for the `astrabox serve` / uvicorn entrypoint. Loopback by "
        "default (no API auth); the server container sets 0.0.0.0 explicitly.",
        "astrabox.cli.serve",
    ),
    (
        "ASTRABOX_LOG_LEVEL",
        "public",
        "info",
        "uvicorn log level for the `astrabox serve` / programmatic entrypoints. Also "
        "read by astrabox.deploy.sandbox_server, which upper-cases it into the "
        "OpenSandbox lifecycle server's log level so one setting covers both "
        "processes in the container.",
        "astrabox.cli.serve",
    ),
    (
        "ASTRABOX_ENV_FILE",
        "internal",
        ".env",
        "Path to the .env file loaded into the process environment at startup and "
        "read by the pydantic-settings dotenv source; lets an operator point at an "
        "alternate env file.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_CONFIG_FILE",
        "internal",
        "astrabox.toml",
        "Path to the optional TOML config file. If explicitly set, the file must "
        "exist or startup returns an error.",
        "astrabox.config.settings",
    ),
    # ---- identity: one HTTP resolver selection -----------------------------
    (
        "ASTRABOX_ENVIRONMENT_ENTRY_POLICY",
        "public",
        "authenticated",
        "Environment entry policy from astrabox.environment.entry. The default, "
        "authenticated, admits every identity the deployment's sign-in verifies. "
        "members admits only the Environment's member list, for an identity "
        "provider shared with other deployments; a deployment may also select an "
        "installed policy for verified enterprise identities. Does not grant "
        "resource permissions or roles. Unknown policies refuse startup; policy "
        "failures refuse entry.",
        "astrabox.providers.environment_entry",
    ),
    (
        "ASTRABOX_WEB_IDENTITY",
        "public",
        "local",
        "Identity profile for the web console and HTTP API: local, oidc, jwt, or "
        "trusted_header. Startup validates the selected name.",
        "astrabox.providers.identity",
    ),
    (
        "ASTRABOX_OIDC_ISSUER",
        "public",
        "",
        "OIDC issuer URL for the built-in login (ASTRABOX_WEB_IDENTITY=oidc): the "
        "browser-facing base the authorize redirect and id_token `iss` are validated "
        "against. Required (with the client id) when the oidc mode is selected.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_INTERNAL_ISSUER",
        "public",
        "",
        "Server-side base for discovery/token/JWKS calls when the IdP is reached "
        "differently from inside the deployment than from the browser (compose "
        "split-horizon: http://casdoor:8000). Empty = same as the issuer.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_CLIENT_ID",
        "public",
        "",
        "OAuth client id registered at the IdP for the AstraBox console.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_CLIENT_SECRET",
        "public",
        "",
        "OAuth client secret for the console token exchange. This setting and "
        "ASTRABOX_OIDC_CLIENT_SECRET_FILE are mutually exclusive.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_CLIENT_SECRET_FILE",
        "public",
        "",
        "File containing the OAuth client secret for the token exchange. The "
        "bundled Casdoor deployment uses this form so the value is absent from "
        "the server container environment. This setting and "
        "ASTRABOX_OIDC_CLIENT_SECRET are mutually exclusive.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_API_CLIENT_ID",
        "public",
        "",
        "OAuth client id for machine-to-machine AstraBox API access. When set "
        "with its secret, bearer tokens are checked through the provider's RFC "
        "7662 introspection endpoint and authorized by AstraBox API scopes.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_API_CLIENT_SECRET",
        "public",
        "",
        "Long-lived OAuth machine-client secret used to issue and introspect "
        "short-lived AstraBox API tokens. This setting and "
        "ASTRABOX_OIDC_API_CLIENT_SECRET_FILE are mutually exclusive.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_API_CLIENT_SECRET_FILE",
        "public",
        "",
        "File containing the long-lived OAuth machine-client secret. The bundled "
        "Casdoor deployment generates this file and mounts it only into Casdoor "
        "and AstraBox. This setting and ASTRABOX_OIDC_API_CLIENT_SECRET are "
        "mutually exclusive.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_SCOPES",
        "public",
        "openid profile email",
        "Scopes requested at authorization.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_GROUPS_CLAIM",
        "public",
        "groups",
        "ID-token claim read as the user's groups for role mapping.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_ADMIN_GROUP",
        "public",
        "astrabox-admin",
        "Group whose members get the admin role (same convention as the "
        "trusted_header/jwt resolvers).",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_STRICT",
        "public",
        "true",
        "Absent-session behaviour under the oidc resolver: strict (default) rejects "
        "with 401 AUTH_REQUIRED so the console redirects to login; an explicit "
        "falsey value leaves the request anonymous; protected API entry still "
        "requires an identity. "
        "A present-but-invalid session is always rejected regardless.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_OIDC_REDIRECT_URL",
        "public",
        "",
        "Explicit OAuth redirect URL override for deployments behind a proxy whose "
        "external base the server cannot derive from the request. Empty = derived "
        "as <request base>/api/v1/auth/callback.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_CASDOOR_ORGANIZATION",
        "public",
        "",
        "Casdoor organization whose accounts may use AstraBox when the OIDC provider "
        "is Casdoor; the bundled SSO overlay sets the one its seed creates, astrabox. "
        "AstraBox then refuses an ID token or access token whose Casdoor `owner` claim "
        "names another organization, such as `built-in`, whose administrators Casdoor "
        "lets sign in to every application, and a client-credentials token from any "
        "client but ASTRABOX_OIDC_API_CLIENT_ID. Access tokens must be Casdoor JWTs. "
        "Empty checks no organization, for a provider other than Casdoor.",
        "astrabox.identity.oidc",
    ),
    (
        "ASTRABOX_CASDOOR_ADMIN_URL",
        "public",
        "",
        "Browser-facing Casdoor management URL shown to platform administrators. "
        "The bundled SSO Compose overlay sets it to the public issuer. Leave it "
        "empty for another OIDC provider or when Casdoor management is not "
        "reachable from the browser.",
        "astrabox.deploy.admin_integrations",
    ),
    (
        "ASTRABOX_CASDOOR_API_ACCESS_URL",
        "public",
        "",
        "Browser-facing Casdoor application URL shown as the API-access "
        "management entry. It is exposed only when OIDC API credentials are "
        "configured; the bundled SSO overlay fills it automatically.",
        "astrabox.deploy.admin_integrations",
    ),
    (
        "ASTRABOX_AUTH_SESSION_SECRET",
        "public",
        "",
        "HS256 signing secret for the console session cookie. Empty = a key is "
        "generated once into <state_dir>/auth-session.key (mode 0600). "
        "Multi-replica deployments must set the same value in every replica.",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_AUTH_SESSION_TTL_SECONDS",
        "public",
        "604800",
        "Console session cookie lifetime in seconds (default 7 days).",
        "astrabox.providers.identity_oidc",
    ),
    (
        "ASTRABOX_ALLOW_UNAUTHENTICATED_BIND",
        "dev",
        "false",
        "Explicit override for the serve-time guard that refuses a non-loopback "
        "bind while no identity resolver is configured (the no-auth deployment "
        "drives a root-equivalent Docker socket). In-container the guard only "
        "logs CRITICAL — the published port decides exposure there.",
        "astrabox.cli.serve",
    ),
    # ---- CLI client (astrabox get / schema / apply / diff / destroy) --------
    (
        "ASTRABOX_SERVER_HOST_PORT",
        "public",
        "8088",
        "Host port the maintained local Compose deployment publishes AstraBox on "
        "(containers/compose.yaml maps 127.0.0.1:<this>:8000). The client "
        "subcommands derive their default endpoint from it, so moving the "
        "published port moves it for both. Distinct from ASTRABOX_PORT, which is "
        "the port the app binds inside the container.",
        "astrabox.cli.client",
    ),
    (
        "ASTRABOX_ENDPOINT",
        "public",
        "derived",
        "Deployment base URL the client subcommands call. Derived from "
        "ASTRABOX_SERVER_HOST_PORT as http://127.0.0.1:<port> when unset. A "
        "deployment started with `astrabox serve` directly binds ASTRABOX_PORT "
        "on the host instead, and needs this set. `--endpoint` takes precedence.",
        "astrabox.cli.client",
    ),
    (
        "ASTRABOX_URL",
        "public",
        "",
        "Fallback deployment base URL the client subcommands read when "
        "ASTRABOX_ENDPOINT is unset. Matches the snippet copied from the "
        "API keys console page. `--endpoint` and ASTRABOX_ENDPOINT take "
        "precedence.",
        "astrabox.cli.client",
    ),
    (
        "ASTRABOX_TOKEN",
        "public",
        "",
        "Bearer token the client subcommands send. Unset sends no Authorization "
        "header, which is what the default local identity mode expects. `--token` "
        "takes precedence, and a token set either way skips the client-credentials "
        "exchange below.",
        "astrabox.cli.client",
    ),
    (
        "ASTRABOX_API_KEY",
        "public",
        "",
        "Fallback bearer token (typically a personal scoped `astrabox_ak_...` "
        "API key) the client subcommands read when ASTRABOX_TOKEN is unset. "
        "Matches the snippet copied from the API keys console page. `--token` "
        "and ASTRABOX_TOKEN take precedence.",
        "astrabox.cli.client",
    ),
    (
        "ASTRABOX_CLIENT_ID",
        "public",
        "",
        "OAuth client id the client subcommands exchange for a short-lived bearer "
        "token when ASTRABOX_TOKEN is unset. Requires ASTRABOX_CLIENT_SECRET and "
        "ASTRABOX_TOKEN_URL; a partial set is refused rather than downgraded to an "
        "unauthenticated request.",
        "astrabox.cli.client",
    ),
    (
        "ASTRABOX_CLIENT_SECRET",
        "public",
        "",
        "OAuth client secret paired with ASTRABOX_CLIENT_ID for the "
        "client-credentials exchange.",
        "astrabox.cli.client",
    ),
    (
        "ASTRABOX_TOKEN_URL",
        "public",
        "",
        "Identity provider token endpoint the client-credentials exchange posts to.",
        "astrabox.cli.client",
    ),
    (
        "ASTRABOX_SCOPE",
        "public",
        "",
        "Space-separated scopes requested in the client-credentials exchange "
        "(astrabox:read, astrabox:write, astrabox:admin). Unset sends no scope "
        "parameter, letting the identity provider issue what the client is "
        "registered for.",
        "astrabox.cli.client",
    ),
    (
        "ASTRABOX_ADMIN_API_TOKEN",
        "public",
        "",
        "Optional bearer token locking the /api/v1/admin-api automation surface; unset keeps it open (single-tenant default).",
        "astrabox.common.utils.admin_api_auth",
    ),
    (
        "ASTRABOX_AUTH_EXEMPT_PREFIXES",
        "internal",
        "/api/v1/share/,/api/v1/artifact-share/,/api/v1/deployments/,/api/v1/prewarm-webhooks/,/api/v1/sandbox-callback/,/api/v1/sbxcap/,/api/v1/platform-mcp/",
        "Comma-separated path prefixes that REPLACE the default auth-exempt list "
        "wholesale (machine/capability surfaces that carry their own auth).",
        "astrabox.web.identity_middleware",
    ),
    (
        "ASTRABOX_LOG_FORMAT",
        "public",
        "",
        "AstraBox application logger output format. Unset/`text` = the human-readable "
        "line format; `json` emits one structured JSON object per record "
        "(ts/level/logger/msg/module/line/exc) for a log aggregator. Root, Uvicorn, "
        "and third-party loggers retain their own format.",
        "astrabox.common.logger.logger_factory",
    ),
    (
        "ASTRABOX_METRICS_ENABLED",
        "public",
        "true",
        "Serve the /metrics Prometheus endpoint with basic in-process counters. "
        "Set false to return 404.",
        "astrabox.api.app",
    ),
    (
        "ASTRABOX_METRICS_TOKEN",
        "public",
        "",
        "Optional bearer token for /metrics. Unset (default): the endpoint is "
        "unauthenticated, the usual scrape posture for counter names + integers. "
        "Set it when /metrics is reachable beyond the scrape network: requests "
        "must then send Authorization: Bearer <token> (Prometheus "
        "authorization.credentials) or get 401.",
        "astrabox.api.app",
    ),
    # ---- distributed tracing: OpenTelemetry OTLP exporter (BYO Langfuse) -----
    (
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "public",
        "",
        "OTLP/HTTP endpoint for AstraBox request and orchestration spans. Setting "
        "the endpoint enables OpenTelemetry export; an empty value disables it. "
        "For Langfuse, use <LANGFUSE_HOST>/api/public/otel and let the exporter "
        "append /v1/traces.",
        "astrabox.observability.tracing",
    ),
    (
        "OTEL_EXPORTER_OTLP_HEADERS",
        "public",
        "",
        "Extra headers the OTLP exporter sends (W3C key=value,key2=value2), "
        "typically the Authorization=Basic <...> credential for a BYO Langfuse "
        "endpoint. Startup diagnostics report whether headers are configured while "
        "keeping their values redacted. This setting takes effect when "
        "OTEL_EXPORTER_OTLP_ENDPOINT is set.",
        "astrabox.observability.tracing",
    ),
    (
        "OTEL_SERVICE_NAME",
        "public",
        "astrabox",
        "service.name stamped on the OpenTelemetry Resource of every exported "
        "span, so this service is distinguishable in the tracing backend; "
        "defaults to 'astrabox' when unset. Only read when "
        "OTEL_EXPORTER_OTLP_ENDPOINT turns tracing on.",
        "astrabox.observability.tracing",
    ),
    (
        "ASTRABOX_SHUTDOWN_DRAIN_SECONDS",
        "public",
        "0",
        "Seconds to keep services available for in-flight work after /readyz turns "
        "not ready during shutdown. Kubernetes deployments pair this with preStop "
        "and a terminationGracePeriodSeconds longer than the drain window.",
        "astrabox.api.app",
    ),
    (
        "ASTRABOX_WEBHOOK_HMAC_WINDOW_SECONDS",
        "public",
        "300",
        "Freshness window (seconds) for signed webhook requests (the hmac scene and "
        "signed generic_json channel requests): a request whose "
        "X-WEBHOOK-TIMESTAMP is outside +/- this is rejected 401, so a captured "
        "(timestamp, signature, body) triple expires. The signature binds the "
        "body, so it also cannot be replayed with a different body.",
        "astrabox.common.utils.webhook_signature",
    ),
    (
        "ASTRABOX_CHANNEL_CLAIM_STALE_SECONDS",
        "public",
        "900",
        "Lease lifetime in seconds for processing an inbound messaging-platform "
        "event. Active processing renews the lease; an event becomes eligible for "
        "retry after this interval without renewal. The minimum is 300 seconds.",
        "astrabox.persistence.repository.channel_repository",
    ),
    (
        "ASTRABOX_CHANNEL_FILE_MAX_BYTES",
        "public",
        "26214400",
        "Maximum bytes per ordinary file received from a messaging channel, including quoted history. "
        "Set 52428800 for 50 MiB. A turn carries up to 10 attachments and 250 MiB in total. "
        "Images, speech input and direct uploads keep their own limits.",
        "astrabox.config.settings",
    ),
    (
        "ASTRABOX_CHANNEL_RECONCILE_INTERVAL_SECONDS",
        "public",
        "5",
        "Interval in seconds for projecting Session output and retrying expired "
        "inbound events and unfinished outbound deliveries. Multiple replicas "
        "can run this recovery loop. The minimum is 1 second.",
        "astrabox.core.service.orchestrator.channel_spine_reconciler",
    ),
    (
        "ASTRABOX_CHANNEL_ACCOUNT_RESOLVER",
        "public",
        "links",
        "Which AstraBox account a messaging participant runs as when a trigger "
        "runs as linked accounts. links reads the links administrators keep on "
        "each trigger; an installed resolver can answer from a directory instead. "
        "Unknown names fail during startup.",
        "astrabox.seams.channel_accounts",
    ),
    (
        "ASTRABOX_TRANSCRIPT_CAPABILITY_REQUIRED",
        "public",
        "true",
        "Requires a per-Session capability token on sandbox-to-service transcript "
        "requests. A false value permits requests without this token and is intended "
        "only for network-isolated, single-tenant deployments.",
        "astrabox.api.routes.transcript",
    ),
    (
        "ASTRABOX_TRANSCRIPT_SIGNING_KEY",
        "public",
        "",
        "Shared secret keying the transcript capability HMAC (the tenant fence's "
        "trust root). Unset derives one (domain-separated) from "
        "ASTRABOX_VAULT_MASTER_KEY, else from the deployment master key generated "
        "once into <state_dir>/vault.key when ASTRABOX_SECRET_STORE=local — the "
        "zero-config single-node path. KMS-backed and other stateless deployments "
        "must set this variable to the same value on every replica.",
        "astrabox.core.service.orchestrator.transcript_capability",
    ),
    (
        "ASTRABOX_ALLOWED_HOSTS",
        "public",
        "localhost,127.0.0.1,[::1],testserver",
        "Comma-separated Host allowlist for the DNS-rebinding guard; REPLACES the "
        "default list wholesale. Exposing the console behind a real hostname means "
        "adding it here (and putting real authentication in front).",
        "astrabox.web.trusted_host_middleware",
    ),
    (
        "ASTRABOX_PUBLIC_PATH_PREFIX",
        "public",
        "",
        "The path browsers and API clients reach AstraBox under, such as /astrabox, "
        "when a gateway publishes it below a path of a shared host: a reverse proxy "
        "that removes the path before forwarding, or an ASGI host that mounts the "
        "application there. Every URL AstraBox gives a browser or client carries it, "
        "including the console's page, sign-in callbacks, cookie paths and share links. "
        "A leading slash and no trailing slash; empty publishes AstraBox at the root "
        "of its host.",
        "astrabox.deploy.public_path",
    ),
    (
        "ASTRABOX_DEFAULT_ORG",
        "internal",
        "default",
        "The implicit organization id every identity belongs to, absent a resolver override.",
        "astrabox.common.utils.user_context",
    ),
    # ---- identity: trusted-header SSO resolver -----------------------------
    (
        "ASTRABOX_TRUSTED_HEADER_USER",
        "public",
        "x-forwarded-user",
        "Header name carrying the authenticated user id, forwarded by the SSO proxy "
        "(oauth2-proxy / Authelia / Authentik / Cloudflare Access).",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_TRUSTED_HEADER_EMAIL",
        "public",
        "x-forwarded-email",
        "Header name carrying the user's email.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_TRUSTED_HEADER_NAME",
        "public",
        "x-forwarded-preferred-username",
        "Header name carrying the user's display name.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_TRUSTED_HEADER_GROUPS",
        "public",
        "x-forwarded-groups",
        "Header name carrying comma/whitespace-delimited group membership.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_TRUSTED_HEADER_ORG",
        "public",
        "",
        "Header name carrying the org id; unset falls back to the deployment default org.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_ADMIN_GROUP",
        "public",
        "astrabox-admin",
        "Group name mapped to the 'admin' role; shared by both SSO resolvers (trusted-header and JWT).",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_AUTHORING_ADMIN_ONLY",
        "public",
        "false",
        "When true, only holders of the administrator role create Agents and "
        "Assistants; everyone else gets 403 FORBIDDEN and can still use the "
        "Agents an administrator makes available. For a deployment whose users "
        "should only use published Agents, such as an open or public one. What "
        "any author's fields may reach is bounded either way.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_TRUSTED_HEADER_GATEWAY_SECRET",
        "public",
        "",
        "Shared secret the proxy must present (in "
        "ASTRABOX_TRUSTED_HEADER_GATEWAY_SECRET_HEADER) to prove a request transited "
        "it; empty disables the check (forwarded headers are then trusted unconditionally).",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_TRUSTED_HEADER_GATEWAY_SECRET_HEADER",
        "public",
        "x-astrabox-gateway-secret",
        "Header name the gateway secret is compared against.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_TRUSTED_HEADER_STRICT",
        "public",
        "true",
        "Strict (default): a missing user header is a 401. Set an explicit falsey "
        "value (0/false/no/off) to fall through anonymous instead.",
        "astrabox.providers.identity_sso",
    ),
    # ---- identity: verified-JWT SSO resolver -------------------------------
    (
        "ASTRABOX_JWT_USER_CLAIM",
        "public",
        "sub",
        "JWT claim mapped to the user id.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_EMAIL_CLAIM",
        "public",
        "email",
        "JWT claim mapped to the user's email.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_NAME_CLAIM",
        "public",
        "name",
        "JWT claim mapped to the user's display name.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_GROUPS_CLAIM",
        "public",
        "groups",
        "JWT claim mapped to group membership.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_ORG_CLAIM",
        "public",
        "",
        "JWT claim mapped to the org id; unset falls back to the deployment default org.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_JWKS_URL",
        "public",
        "",
        "JWKS URL used to verify the token signature (RS256/ES256); takes precedence "
        "over ASTRABOX_JWT_ISSUER and ASTRABOX_JWT_SECRET.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_ISSUER",
        "public",
        "",
        "OIDC issuer used for JWKS discovery when no JWKS URL is set; also checked "
        "as the expected `iss` claim whenever set, even alongside a JWKS URL.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_SECRET",
        "public",
        "",
        "HS256 shared secret used to verify the token signature when neither a JWKS "
        "URL nor an issuer is set.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_ALGORITHMS",
        "public",
        "RS256,ES256",
        "Comma-separated signature algorithms accepted; overrides the key-material "
        "path's default (RS256,ES256 for JWKS/OIDC, HS256 for the shared-secret path).",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_AUDIENCE",
        "public",
        "",
        "Expected `aud` claim; when set, audience verification is enforced.",
        "astrabox.providers.identity_sso",
    ),
    (
        "ASTRABOX_JWT_STRICT",
        "public",
        "true",
        "Strict (default): a missing bearer token is a 401. Set an explicit falsey "
        "value (0/false/no/off) to fall through anonymous instead.",
        "astrabox.providers.identity_sso",
    ),
    # ---- vault / secrets ----------------------------------------------------
    (
        "ASTRABOX_SECRET_STORE",
        "public",
        "local",
        "Credential secret-store provider. local encrypts values in the product "
        "database under a persistent deployment key; aws_kms uses AWS KMS envelope "
        "encryption for stateless replicas. Unknown providers fail during startup.",
        "astrabox.seams.secrets",
    ),
    (
        "ASTRABOX_AWS_KMS_KEY_ARN",
        "public",
        "",
        "Immutable symmetric AWS KMS key ARN used when ASTRABOX_SECRET_STORE=aws_kms. "
        "The workload identity needs kms:GenerateDataKey and kms:Decrypt; the value "
        "is rejected for every non-key ARN shape.",
        "astrabox.providers.secret_store_aws_kms",
    ),
    (
        "ASTRABOX_VAULT_MASTER_KEY",
        "public",
        "generated",
        "Urlsafe-base64 32-byte AES-GCM master key for the local secret vault; unset "
        "auto-generates and atomically persists one at <state_dir>/vault.key (0600). "
        "Only consumed when ASTRABOX_SECRET_STORE=local; must be the SAME value on "
        "every replica when that provider is used in a multi-replica deployment.",
        "astrabox.providers.secret_store",
    ),
    # ---- the agent sandbox image + its host-side publication -----------------
    (
        "ASTRABOX_IMAGE_PREFIX",
        "public",
        "ghcr.io/colton-z/astrabox-",
        "Repository prefix of every default AstraBox image; the component name "
        "(server, sandbox-claude-code, sandbox-hermes, workspace-mounter, ...) is "
        "appended. Set it to a registry mirror that holds the published images. "
        "scripts/compose.sh sets astrabox/, the prefix `make build-*` gives images "
        "built from a checkout. The Compose file applies it to the server image "
        "too.",
        "astrabox.config.release_images",
    ),
    (
        "ASTRABOX_IMAGE_TAG",
        "public",
        "derived",
        "Tag of every default AstraBox image. Unset, it is the installed AstraBox "
        "version, so a release runs the sandbox images published with it. "
        "scripts/install.sh writes the installed release; scripts/compose.sh sets "
        "latest for images built from a checkout. The Compose file applies it to "
        "the server image too.",
        "astrabox.config.release_images",
    ),
    (
        "ASTRABOX_AGENT_IMAGE",
        "public",
        "derived",
        "Agent sandbox container image, used by every Claude Code RuntimeProfile "
        "that pins none of its own. Unset, it is "
        "<ASTRABOX_IMAGE_PREFIX>sandbox-claude-code:<ASTRABOX_IMAGE_TAG>. The "
        "image must include @anthropic-ai/claude-code. Also read by `astrabox "
        "up`, which reports whether the image is present on the host rather than "
        "letting the first session fail to find it.",
        "astrabox.providers.sandbox_image",
    ),
    (
        "ASTRABOX_PLATFORM_MCP_SERVERS",
        "internal",
        "[]",
        "Platform MCP endpoints for image-owned Pi extensions and DeepSeek Harness "
        "native clients, as a JSON array of {name,url}. The platform supplies "
        "Session addresses on cold starts and slot addresses before preparation; "
        "claim binds the slot to its Session before user input.",
        "containers/sandbox-pi/astrabox-platform-mcp/index.js; "
        "containers/sandbox-deepseek-harness/platform-mcp.mjs",
    ),
    # The pi engine's three. All are set BY the platform on the sandbox it
    # creates, and read inside the box by the image's boot script — never by
    # an operator and never by host code. They exist because pi's models.json
    # interpolates the environment for `apiKey` only: a literal `baseUrl` is
    # required there, so the image renders that file at boot from these.
    (
        "ASTRABOX_PI_API_KEY",
        "internal",
        "",
        "Model gateway credential for a pi sandbox. The image writes "
        '"$ASTRABOX_PI_API_KEY" into pi\'s models.json rather than the value, so pi '
        "resolves it at request time and the credential never lands on disk. Under "
        "the Credential Vault this carries a placeholder the outbound proxy swaps "
        "for the real key.",
        "containers.pi.run",
    ),
    (
        "ASTRABOX_PI_BASE_URL",
        "internal",
        "",
        "OpenAI-compatible base URL of the model gateway a pi sandbox reaches. The "
        "image renders it into models.json at boot because pi accepts only a "
        "literal baseUrl there. Deployment-level input, so a prewarmed box is "
        "already complete before any session claims it.",
        "containers.pi.run",
    ),
    (
        "ASTRABOX_PI_MODEL",
        "internal",
        "",
        "Model id the pi sandbox publishes under its astrabox provider. The "
        "adapter starts pi with the matching provider/id reference.",
        "containers.pi.run",
    ),
    (
        "ASTRABOX_PI_MODEL_ENTRY",
        "internal",
        "",
        "The model's entry fields rendered from the model connection's profile "
        "(contextWindow, maxTokens, input, reasoning, thinkingLevelMap) as a "
        "JSON object, {} when nothing is known. The image merges it into the "
        "model's entry in models.json under the model id.",
        "containers.pi.run",
    ),
    (
        "ASTRABOX_SANDBOX_PIDS_LIMIT",
        "public",
        "512",
        "PID limit for each Docker sandbox container. Kubernetes applies PID limits "
        "through the kubelet podPidsLimit setting instead.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_ATTACHABLE_NETWORKS",
        "public",
        "",
        "Comma-separated Docker networks of this host that a RuntimeProfile may join "
        "its sandboxes to, so they reach services there (sandbox_networks). Empty "
        "allows none. A joined network's subnet is reachable from the sandbox in "
        "both network-access modes; connections from it into the sandbox are "
        "refused. Bundled OpenSandbox server on the Docker runtime only, with Docker "
        "Engine 28.0 (API 1.48) or later; on its Kubernetes runtime, name a cluster "
        "Service in a Limited RuntimeProfile's allowed hosts instead. Checked when "
        "a RuntimeProfile is saved and each time a sandbox is created; the "
        "lifecycle server checks it again.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_MOUNTABLE_HOST_PATHS",
        "public",
        "",
        "Comma-separated absolute host directories that a RuntimeProfile may mount "
        "into its sandboxes (sandbox_mounts), each named exactly; a sub-directory "
        "is not allowed by its parent. Empty allows none. A read-write mount gives "
        "the sandbox write access to that directory. On the bundled OpenSandbox "
        "server's Docker runtime a directory of this host; on its Kubernetes "
        "runtime a directory of the node that runs the sandbox's Pod, which "
        "Kubernetes creates, owned by root, when it is missing. The bundled "
        "server also renders the list as its storage.allowed_host_paths; an "
        "existing OpenSandbox service is refused.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_SANDBOX_MOUNTABLE_VOLUMES",
        "public",
        "",
        "Comma-separated named volumes that a RuntimeProfile may mount into its "
        "sandboxes (sandbox_mounts): Docker named volumes on the bundled "
        "OpenSandbox server's Docker runtime, PersistentVolumeClaims in the "
        "sandbox namespace on its Kubernetes runtime. Empty allows none. Each "
        "must already exist when a sandbox is created, and sandboxes never "
        "create or delete one; names use lowercase letters, digits and '-'. An "
        "existing OpenSandbox service is refused.",
        "astrabox.common.utils.settings",
    ),
    (
        "ASTRABOX_PUBLISH_HOST_IP",
        "public",
        "127.0.0.1",
        "IP address used for Docker-published sandbox ports and for the bundled "
        "lifecycle server's connection back to those ports. Keep 127.0.0.1 when "
        "AstraBox runs on the host. When AstraBox runs in a container, use a reachable "
        "Docker host address, normally the bridge gateway; the maintained Compose "
        "stack sets 172.17.0.1 by default. A 0.0.0.0 address requires a firewall or "
        "authenticated proxy around sandbox HTTP and execd ports. The value must be "
        "an IP address. This setting applies to Docker only.",
        "astrabox.deploy.sandbox_server",
    ),
    # ---- the bundled OpenSandbox lifecycle server (astrabox/deploy/) ---------
    # Only read when the open_sandbox backend runs its lifecycle API locally
    # (ASTRABOX_SANDBOX_BACKEND=open_sandbox with no
    # ASTRABOX_SANDBOX_OPENAPI_BASE_URL). The server's bind address is not a knob:
    # it is always 127.0.0.1, because the API has no authentication and can create
    # privileged containers on the host daemon. ASTRABOX_SANDBOX_SERVER_RUNTIME
    # picks which runtime it drives, and several rows below apply to only one of
    # them; each says which.
    (
        "ASTRABOX_SANDBOX_SERVER_RUNTIME",
        "public",
        "docker",
        "Runtime used by the bundled OpenSandbox lifecycle server: docker creates "
        "containers on the configured Docker daemon; kubernetes creates Pods through "
        "the selected OpenSandbox workload provider. ASTRABOX_SANDBOX_SERVER_KUBE_* "
        "settings apply to Kubernetes, while network mode, port range, PID limit, "
        "and publish-host settings apply to Docker.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_KUBECONFIG",
        "public",
        "",
        "Path inside the AstraBox container to the kubeconfig used by the bundled "
        "OpenSandbox server. An empty value selects in-cluster ServiceAccount "
        "credentials. The file must be readable by the astrabox user; startup "
        "validates the credentials and Kubernetes API connection.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_KUBE_API_SERVER",
        "public",
        "",
        "Kubernetes API server address to substitute into every cluster entry of the "
        "kubeconfig, for example https://10.0.1.7:6443. An empty value uses the "
        "address already present in the kubeconfig. Choose an address reachable from "
        "the container and covered by the API server certificate. AstraBox writes a "
        "0600 derived copy beside server.toml and leaves the source file unchanged.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_KUBE_CREATE_TIMEOUT_SECONDS",
        "public",
        "60",
        "Seconds the Kubernetes runtime waits for a new sandbox Pod to report an IP. "
        "Use a value of at least 1 and increase it for clusters that must add a node "
        "or pull a large Agent image before scheduling the Pod.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_KUBE_NAMESPACE",
        "public",
        "opensandbox",
        "Existing Kubernetes namespace where OpenSandbox creates sandbox Pods. This "
        "workload namespace is separate from the controller namespace. Startup "
        "checks that it exists and reports the command for creating it when absent.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_KUBE_WORKLOAD_PROVIDER",
        "public",
        "batchsandbox",
        "Kubernetes resource used for each sandbox: batchsandbox selects "
        "batchsandboxes.sandbox.opensandbox.io; agent-sandbox selects "
        "sandboxes.agents.x-k8s.io. Startup validates the selected value and CRD.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_CONTAINER_ENGINE_TUN_HOST_PATH",
        "public",
        "",
        "Kubernetes runtime of the bundled OpenSandbox server only: the absolute node "
        "path of a tun device node (mknod <path> c 10 200) on a filesystem that "
        "supports idmapped mounts, such as ext4, xfs or btrfs, present on every node "
        "that runs sandboxes. A box whose RuntimeProfile has sandbox_container_engine "
        "docker gets it at /dev/net/tun; the node's own /dev/net/tun cannot be used, "
        "because devtmpfs does not support idmapped mounts. Empty refuses such a "
        "RuntimeProfile on Kubernetes. The Docker runtime ignores it and warns.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_KUBE_IMAGE_PULL_POLICY",
        "internal",
        "IfNotPresent",
        "imagePullPolicy for the sandbox container on the kubernetes runtime: "
        "Always, IfNotPresent or Never. Validated at startup because upstream copies "
        "the string into the Pod spec unchecked, so a typo would otherwise be a "
        "rejected create.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_INGRESS_MODE",
        "public",
        "direct",
        "OpenSandbox endpoint mode for the bundled Kubernetes lifecycle server. "
        "Use direct only when AstraBox and its clients can route to sandbox Pod "
        "addresses. Use gateway for a multi-node deployment after installing the "
        "OpenSandbox ingress gateway chart with AstraBox's ingress image.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_INGRESS_GATEWAY_ADDRESS",
        "public",
        "",
        "Public host, host:port, or wildcard domain of the OpenSandbox ingress "
        "gateway. This value contains no URL scheme; configure the browser scheme "
        "with ASTRABOX_SANDBOX_ENDPOINT_SCHEME. Required in gateway mode.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_INGRESS_ROUTE_MODE",
        "public",
        "uri",
        "OpenSandbox gateway routing mode for browser links: uri or wildcard. "
        "AstraBox refuses header mode because a normal browser navigation cannot "
        "supply its required OpenSandbox-Ingress-To header.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_INGRESS_SIGNING_KEY",
        "public",
        "",
        "Base64 signing secret for short-lived OpenSandbox browser URLs. Required "
        "when ASTRABOX_SANDBOX_SECURE_ACCESS=true and written only to the generated "
        "0600 server.toml. Configure the same key on the separately deployed "
        "OpenSandbox ingress component.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_INGRESS_SIGNING_KEY_ID",
        "internal",
        "a",
        "One lowercase letter or digit identifying the active OpenSandbox ingress "
        "signing key. Change it as part of a coordinated key rotation.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_PORT",
        "internal",
        "8990",
        "Loopback port the bundled OpenSandbox lifecycle server listens on, inside "
        "the same container as AstraBox. Nothing outside that container can reach it, "
        "so this only needs changing if another process in the container wants the "
        "port.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_METADATA_DIR",
        "public",
        "derived",
        "Writable directory for OpenSandbox metadata, expiration updates, generated "
        "server.toml, and any derived kubeconfig. The default is "
        "<state_dir>/opensandbox/metadata. Docker deployments persist this directory "
        "so renewed sandbox leases survive a service restart; Kubernetes stores "
        "renewal state in the workload resource.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_NETWORK_MODE",
        "public",
        "bridge",
        "Docker network mode for sandboxes the bundled lifecycle server creates "
        "when ASTRABOX_SANDBOX_SERVER_RUNTIME=docker. OpenSandbox's protected "
        "credential component requires bridge; that is a provider "
        "topology constraint, not a RuntimeProfile networking rule. "
        "The fixed sandbox service ports make host, container:<id>, and none invalid "
        "for this deployment layout.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_CREDENTIAL_VAULT",
        "public",
        "true",
        "Keeps model, MCP, and assigned outbound credentials outside the sandbox "
        "and gives the Agent process placeholders. Enabled by default; the selected "
        "sandbox backend must implement protected credential delivery independently "
        "of RuntimeProfile networking. A false value passes the model credential to "
        "the Agent process and refuses managed outbound credentials, except "
        "environment credentials with header delivery, which need only a sandbox "
        "backend that declares it. A sandbox that received protected credentials "
        "while it was true is not reattached once it is false.",
        "astrabox.providers.open_sandbox.credential_vault",
    ),
    (
        "ASTRABOX_SANDBOX_EGRESS_IMAGE",
        "public",
        "derived",
        "OpenSandbox outbound proxy image used for provider network enforcement and "
        "protected credential injection. Unset, it is the release image "
        "<ASTRABOX_IMAGE_PREFIX>egress:<ASTRABOX_IMAGE_TAG>: OpenSandbox egress 1.2.1 "
        "with an addon that decrypts HTTPS only to hosts a protected credential is "
        "bound to, so every other connection, including those of containers an Agent "
        "runs in its sandbox, keeps the destination's own certificate. A missing "
        "image makes either requested OpenSandbox capability fail before allocation.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_EGRESS_MODE",
        "public",
        "dns+nft",
        "How the outbound proxy enforces network rules. Only 'dns+nft' is accepted: "
        "it filters names and enforces IP and CIDR rules with nftables. OpenSandbox's "
        "'dns' mode filters names only, so the cloud-metadata deny, the Docker bridge "
        "deny and address entries in Limited allow lists would reach no packet; the "
        "server refuses to start with it.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SECURE_RUNTIME",
        "public",
        "",
        "Deployment-wide sandbox runtime: gvisor, kata, firecracker, or empty for "
        "runc. The host or cluster must provide the selected runtime. Firecracker "
        "requires Kubernetes. OpenSandbox's outbound proxy, used by its networking "
        "and protected-delivery implementations, is incompatible with gVisor; use runc or "
        "Kata for that combination. Distinct runtime policies require separate "
        "AstraBox deployments.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_EXECD_IMAGE",
        "internal",
        "derived",
        "Image the lifecycle server copies the execd init binary from into every "
        "new sandbox, including prepared boxes. Unset, it is the release image "
        "<ASTRABOX_IMAGE_PREFIX>execd:<ASTRABOX_IMAGE_TAG>, which carries the "
        "streaming-upload patch over OpenSandbox execd 1.2.1. A custom value "
        "must provide the compatible execd init image layout.",
        "astrabox.deploy.sandbox_server",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_START_TIMEOUT_SECONDS",
        "internal",
        "300",
        "How long the container entry point waits for a bundled sidecar (the "
        "lifecycle server, channel gateway, or model gateway) to answer its health "
        "route before giving up. The default covers the model gateway's first "
        "boot, which runs its database migrations. A child that exits is reported "
        "immediately with its own redacted output.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_CHANNEL_GATEWAY_BASE_URL",
        "public",
        "",
        "Private channel-adapter gateway URL. Empty makes the server image run its "
        "bundled gateway on loopback. Multi-replica deployments set one shared HTTPS "
        "URL; plaintext HTTP is accepted only on loopback.",
        "astrabox.providers.channel_gateway",
    ),
    (
        "ASTRABOX_CHANNEL_GATEWAY_TOKEN",
        "public",
        "generated",
        "Service-to-service credential shared by AstraBox and the private channel "
        "gateway. The bundled deployment generates an ephemeral value. An external "
        "gateway uses the same operator-supplied value on both services; the value "
        "must contain at least 32 characters.",
        "astrabox.providers.channel_gateway",
    ),
    (
        "ASTRABOX_CHANNEL_GATEWAY_HOST",
        "internal",
        "127.0.0.1",
        "Bind host for the messaging-platform gateway process. The bundled process "
        "uses loopback; a separately deployed gateway may bind behind its own "
        "authenticated HTTPS boundary.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_CHANNEL_GATEWAY_PORT",
        "internal",
        "8765",
        "Loopback TCP port used by the bundled channel adapter gateway.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_CHANNEL_GATEWAY_MANIFEST",
        "internal",
        "/opt/astrabox/channel-gateway/channel_gateway_manifest.json",
        "Path to the shared concrete-provider manifest consumed by the channel "
        "gateway. The server image supplies it; override only when running the "
        "gateway as a separately packaged service.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_MODEL_GATEWAY_OIDC_CONFIG_FILE",
        "public",
        "",
        "Read-only YAML policy for independent employee OIDC applications using "
        "the bundled model gateway. Separate from console/API login clients. "
        "Mount the policy and its server-only introspection secret files into "
        "the gateway container. Policy changes apply to the next request; invalid "
        "edits refuse OIDC inference. Rejected when the bundled gateway is disabled.",
        "containers.litellm.custom_auth",
    ),
    (
        "LITELLM_MASTER_KEY",
        "public",
        "",
        "Private service credential for the embedded LiteLLM gateway. The container "
        "entry point reads it and defaults the sandbox-facing provider credential "
        "to it. Empty = a value is generated once into "
        "<state_dir>/litellm.key (mode 0600). Multi-replica deployments must set "
        "the same value in every replica. LiteLLM's own name, not ASTRABOX_* — it "
        "is the proxy's variable, forwarded verbatim. The provider adapter uses "
        "the same credential for server-side model and extension operations.",
        "astrabox.deploy.onebox",
    ),
    (
        "ASTRABOX_LITELLM_ADMIN_URL",
        "public",
        "",
        "Browser-facing management URL for an external LiteLLM deployment. "
        "When empty, external gateways have no console link; the bundled gateway "
        "always uses AstraBox's protected /litellm route and rejects this setting.",
        "astrabox.deploy.admin_integrations",
    ),
    (
        "ASTRABOX_SANDBOX_SERVER_PORT_RANGE",
        "public",
        "20000-32000",
        "Host port range ('min-max', both >= 1024, spanning >= 100) Docker publishes "
        "sandbox ports into. Each sandbox consumes 3 ports (execd, file server and "
        "egress API, all on its egress sidecar); narrow the range to match a firewall "
        "policy. Docker chooses each port itself in the host's network namespace: it "
        "skips ports it has published for any container and moves past ports a host "
        "process holds, trying up to ten per binding. Lifecycle servers that share one "
        "Docker daemon can therefore share the range. It must not overlap the kernel's "
        "ephemeral range (/proc/sys/net/ipv4/ip_local_port_range, 32768-60999 by "
        "default), where published ports and outgoing connections' source ports would "
        "contend for the same numbers; startup refuses an overlap it can read. The "
        "maintained Compose stack forwards this setting. "
        "ASTRABOX_SANDBOX_SERVER_RUNTIME=docker only — Kubernetes publishes no host "
        "ports at all.",
        "astrabox.deploy.sandbox_server",
    ),
    # ---- API / web app -------------------------------------------------------
    (
        "ASTRABOX_FRONTEND_DIST",
        "internal",
        "<repo>/frontend/dist",
        "Path to the built console SPA served at '/'; set in the server image. "
        "Absent means API-only (a from-source checkout that hasn't run `npm run build`).",
        "astrabox.api.app",
    ),
    (
        "ASTRABOX_LOGGING_PATH",
        "public",
        "",
        "Extra log directory the admin log viewer scans, in addition to ./logs.",
        "astrabox.api.routes.admin",
    ),
    # ---- session / runtime-manager tuning ------------------------------------
    (
        "ASTRABOX_SESSION_CREATION_TIMEOUT_SECONDS",
        "internal",
        "300",
        "Grace period before the startup sweep terminates a CREATING Session "
        "whose startup lock has no holder. Active startup owners are not timed out by age.",
        "astrabox.core.service.orchestrator.bootstrap_reconciler",
    ),
    (
        "ASTRABOX_SANDBOX_CONTROL_DEADLINE_S",
        "internal",
        "30",
        "Deadline in seconds for a sandbox probe, connection, or delete operation. "
        "Command and Agent streams use their own lifetimes.",
        "astrabox.core.service.orchestrator.runtime_manager",
    ),
    (
        "ASTRABOX_CONTAINER_ENGINE",
        "injected",
        "none",
        "Container engine the sandbox image starts at boot: docker starts a rootless "
        "Docker Engine as the workload account, none starts nothing. Set by the "
        "create of a box whose RuntimeProfile has sandbox_container_engine docker, "
        "and only then; the box is handed out once the engine answers.",
        "containers/container-engine/astrabox-container-engine (image: astrabox-container-engine)",
    ),
    (
        "ASTRABOX_RUNNER_PORT",
        "injected",
        "8000",
        "Port of the resident Agent runner's WebSocket endpoint inside the sandbox.",
        "astrabox.core.service.orchestrator.sandbox_runner",
    ),
    (
        "ASTRABOX_RUNNER_SPOOL_DIR",
        "injected",
        "/tmp/astrabox-runner-spool",
        "Sandbox directory that buffers Session event batches until they are saved "
        "to the platform store. A restarted runner resumes pending transfers from "
        "this directory.",
        "astrabox.core.service.orchestrator.sandbox_runner",
    ),
    (
        "ASTRABOX_RUNNER_TOKEN_FILE",
        "injected",
        "",
        "Sandbox file the platform writes the runner's credential into before its "
        "first prepare. Required: the runner refuses to start without it, and "
        "refuses every prepare while the file is absent or does not match. Set by "
        "the image's runner launcher and the shared-sandbox launch line.",
        "astrabox.core.service.orchestrator.sandbox_runner",
    ),
    (
        "ASTRABOX_TRANSCRIPT_MIRROR_ROOT",
        "injected",
        "",
        "Absolute directory in the box under which this image's engine writes "
        "its session logs. Set by the image, required: the relay holds no "
        "engine knowledge, and an unset root would mirror nothing while looking "
        "healthy.",
        "astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror",
    ),
    (
        "ASTRABOX_TRANSCRIPT_MIRROR_GLOB",
        "injected",
        "",
        "Filenames under the root that are session logs (the engine decides; "
        "both current images write `*.jsonl`). Set by the image, required.",
        "astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror",
    ),
    (
        "ASTRABOX_TRANSCRIPT_MIRROR_NAMESPACE",
        "injected",
        "",
        "Prefix every mirrored scope takes in the platform's transcript store, "
        "keeping one engine's logs apart from another's inside one session. "
        "Set by the image, required; the rest of a scope is the log's path "
        "relative to the root, which is what lets a restore be transcription.",
        "astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror",
    ),
    (
        "ASTRABOX_TRANSCRIPT_MIRROR_STATE_DIR",
        "injected",
        "/tmp/astrabox-transcript-mirror",
        "In-box directory where the transcript mirror records, per rollout "
        "file, the byte offset already stored and the range of any batch in "
        "flight. The in-flight record is written (fsync) before the request, so "
        "a restarted mirror re-sends that exact range under its original "
        "append_id rather than opening a gap or a duplicate.",
        "astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror",
    ),
    (
        "ASTRABOX_TRANSCRIPT_MIRROR_POLL_SECONDS",
        "injected",
        "0.5",
        "How long the transcript mirror waits after finding nothing new. "
        "It bounds how much of a session a reclaimed box can take with it, but "
        "not below one rollout item: Codex writes a line when an item completes, "
        "never per streamed delta.",
        "astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror",
    ),
    (
        "ASTRABOX_TRANSCRIPT_MIRROR_BATCH_BYTES",
        "injected",
        "1048576",
        "Cap on how many bytes of rollout the transcript mirror sends in "
        "one append. A cap, not a quantum: the batch is whatever whole lines fit "
        "under it, and its append_id names that exact byte range.",
        "astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror",
    ),
    (
        "ASTRABOX_TRANSCRIPT_MIRROR_TIMEOUT_SECONDS",
        "injected",
        "30",
        "Per-request timeout for the transcript mirror's appends. A "
        "timeout is retried from the same offset under the same append_id, which "
        "the store answers with the sequence it already assigned.",
        "astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror",
    ),
    (
        "ASTRABOX_TRANSCRIPT_MIRROR_TARGET_FILE",
        "injected",
        "",
        "In-box file the transcript mirror reads its per-session target from, "
        "for a box prepared before its Session exists: the create names this "
        "file instead of the three `_ASTRABOX_TRANSCRIPT_*` values, the claim "
        "writes the same values into it before the engine conversation is "
        "created, and the mirror relays nothing until the file holds a usable "
        "target. Mutually exclusive with the per-session variables.",
        "astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror",
    ),
    (
        "ASTRABOX_TRANSCRIPT_MIRROR_TARGET_GRACE_SECONDS",
        "injected",
        "120",
        "How long the transcript mirror lets a session log (or an unusable "
        "target file) exist without a usable deferred target before exiting "
        "FATAL. In a healthy claim the target is written before the engine "
        "conversation is created, so this clock never starts; expiring means "
        "conversation bytes exist with no destination, which must show as a "
        "failed service rather than an idle one.",
        "astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror",
    ),
    (
        "HOSTNAME",
        "internal",
        "",
        "Container hostname; names this replica in the agent pool's lease owner "
        "(socket.gethostname() when absent).",
        "astrabox.providers.open_sandbox.agent_pool",
    ),
    (
        "ASTRABOX_HERMES_WEBAPP_EMBEDDED",
        "public",
        "true",
        "Open Hermes inside the console. The HTTPS sandbox gateway must allow "
        "the exact console origin in the Hermes Webapp's frame-ancestors policy, "
        "and the gateway and console must be on the same site. Set false to "
        "open it in a new tab.",
        "astrabox.config.settings",
    ),
    # ---- Hermes engine: config-merge runtime (sandbox-side) -----------------
    (
        "ASTRABOX_HERMES_CONFIG_OVERWRITE",
        "injected",
        "",
        "Platform-owned JSON object force-merged (overwrite mode) into the Hermes "
        "profile's config.yaml at every nested key; lists replace wholesale.",
        "scripts/runtime/hermes_config_merge.py (image: astrabox-hermes-config-merge)",
    ),
    (
        "ASTRABOX_HERMES_CONFIG_DEFAULTS",
        "injected",
        "",
        "User-overridable JSON object merged (setdefault mode) into config.yaml; "
        "already-present keys are left untouched.",
        "scripts/runtime/hermes_config_merge.py (image: astrabox-hermes-config-merge)",
    ),
    (
        "ASTRABOX_HERMES_SOUL_B64",
        "injected",
        "",
        "Base64-encoded UTF-8 SOUL.md content: the Assistant's system prompt, "
        "written as the Hermes profile's SOUL.md identity. Absent when the "
        "Assistant sets none, which hands a SOUL.md the platform wrote back to "
        "Hermes' own default.",
        "scripts/runtime/hermes_config_merge.py (image: astrabox-hermes-config-merge)",
    ),
    (
        "HERMES_HOME",
        "injected",
        "/root/.hermes",
        "Root directory of the Hermes profile the config-merge runtime materializes into.",
        "scripts/runtime/hermes_config_merge.py (image: astrabox-hermes-config-merge)",
    ),
    (
        "ASTRABOX_HERMES_SKILLS_CACHE",
        "injected",
        "",
        "The box's Skill cache holding the Assistant's Skills, copied into the "
        "profile's skills/astrabox category. Absent when the Assistant has no "
        "Skills, which removes that category.",
        "scripts/runtime/hermes_config_merge.py (image: astrabox-hermes-config-merge)",
    ),
    (
        "ASTRABOX_HERMES_PLUGINS",
        "injected",
        "",
        "JSON list of the Assistant's packages ({kind, key, source}): each cached "
        "plugin directory is placed at plugins/<key>, enabled in config.yaml, and "
        "its declared Python dependencies installed. Absent when the Assistant has "
        "no packages, which removes the plugins the platform placed.",
        "scripts/runtime/hermes_config_merge.py (image: astrabox-hermes-config-merge)",
    ),
    (
        "ASTRABOX_HERMES_MANAGED_CONFIG",
        "injected",
        "",
        "JSON object of the Assistant owner's engine_options.config, written as "
        "config.yaml in Hermes' managed scope. Absent when the owner sets none, "
        "which empties the scope.",
        "astrabox/core/service/orchestrator/runtime/hermes-profile-setup (image: astrabox-hermes-profile-setup)",
    ),
    (
        "HERMES_MANAGED_DIR",
        "injected",
        "/etc/astrabox/hermes",
        "Hermes' own variable: its managed-scope directory, root-owned, whose "
        "config.yaml wins over the profile's key by key.",
        "astrabox/core/service/orchestrator/runtime/hermes-profile-setup (image: astrabox-hermes-profile-setup)",
    ),
    # ---- Hermes profile setup and gateway (sandbox-side) ---------------------
    (
        "ASTRABOX_HERMES_MODEL_API_KEY",
        "injected",
        "",
        "Credential value read by Hermes' configured custom model provider. With "
        "Credential Vault enabled this is a non-secret placeholder and the outbound "
        "proxy substitutes the operator-managed credential on the matching "
        "outbound request. An explicit Vault opt-out writes the real credential.",
        "astrabox.core.service.orchestrator.engine.hermes::"
        "_prepare_hermes_profile -> pinned Hermes custom provider",
    ),
    (
        "ASTRABOX_HERMES_WORKSPACE",
        "injected",
        "",
        "Absolute path of the profile workspace. The setup script creates it and "
        "the image's gateway launcher uses it as Hermes' working directory.",
        "astrabox.core.service.orchestrator.engine.hermes::"
        "_HERMES_PROFILE_SETUP_SCRIPT / containers/sandbox-hermes/astrabox-hermes-serve",
    ),
    (
        "ASTRABOX_HERMES_PROFILE_LINUX_USER",
        "injected",
        "",
        "Per-profile Linux account that owns the profile and runs Hermes' gateway, "
        "its state mirror and its bridge. Set from the provisioned runtime identity.",
        "astrabox.core.service.orchestrator.engine.hermes::"
        "_HERMES_PROFILE_SETUP_SCRIPT / containers/sandbox-hermes/astrabox-hermes-serve",
    ),
    (
        "ASTRABOX_HERMES_PROFILE_HOME",
        "injected",
        "",
        "Per-profile home directory prepared for the workload account before the "
        "image's Hermes gateway starts.",
        "astrabox.core.service.orchestrator.engine.hermes::"
        "_HERMES_PROFILE_SETUP_SCRIPT / containers/sandbox-hermes/astrabox-hermes-serve",
    ),
    # ---- Image-owned shared-workspace storage helper -----------------------
    (
        "ASTRABOX_STORAGE_LOCAL_ROOT",
        "injected",
        "",
        "Local mount root the image-owned assistant-workspace storage helper "
        "probes or verifies. The host supplies /home/conversations for the "
        "duration of one helper invocation.",
        "astrabox.core.service.orchestrator.runtime/"
        "astrabox-assistant-workspace-storage",
    ),
    (
        "ASTRABOX_STORAGE_PROFILE_ROOT",
        "injected",
        "",
        "Assistant profile directory the image-owned shared-workspace storage "
        "helper creates and verifies after the common storage root is mounted.",
        "astrabox.core.service.orchestrator.runtime/"
        "astrabox-assistant-workspace-storage",
    ),
    (
        "ASTRABOX_STORAGE_ENGINE_CONFIG_DIR",
        "injected",
        "",
        "Engine config directory name the image-owned shared-workspace storage "
        "helper creates beneath the assistant profile root.",
        "astrabox.core.service.orchestrator.runtime/"
        "astrabox-assistant-workspace-storage",
    ),
    # ---- Image-owned Hermes gateway -----------------------------------------
    (
        "ASTRABOX_HERMES_LISTEN_PORT",
        "internal",
        "9118",
        "In-box listening port of the Hermes bridge, which publishes the gateway "
        "to the platform host. Must match the endpoint port declared by the Hermes "
        "adapter; changing this image variable alone does not change the "
        "platform's endpoint declaration.",
        "containers/sandbox-hermes/astrabox-hermes-serve",
    ),
    (
        "HERMES_VENV",
        "internal",
        "/opt/hermes/.venv",
        "Virtual environment holding Hermes in the sandbox-hermes image, set by "
        "the image's Dockerfile. The in-box launcher runs Hermes' gateway, the "
        "state mirror and the bridge with its Python.",
        "containers/sandbox-hermes/astrabox-hermes-serve",
    ),
    (
        "ASTRABOX_WORKLOAD_USER",
        "internal",
        "",
        "Account an Agent sandbox image declares for its workload, set by the "
        "image's Dockerfile and created by the image's entrypoint. The "
        "conversation bootstrap waits for the entrypoint to create this account "
        "and creates only accounts the image does not declare.",
        "astrabox/core/service/orchestrator/runtime/provision-conversation",
    ),
    (
        "ASTRABOX_HERMES_PROFILE_WAIT_SECONDS",
        "internal",
        "1800",
        "Maximum seconds the image-owned Hermes launcher waits for a usable "
        "Assistant profile, account and workspace before exiting with status 75.",
        "containers/sandbox-hermes/astrabox-hermes-serve",
    ),
    (
        "ASTRABOX_DSH_SUPERAGENT_PROFILE_WAIT_SECONDS",
        "internal",
        "1800",
        "Maximum seconds the image-owned dsh-superagent launcher waits for a usable "
        "Assistant profile, account, workspace and this box's initialization before "
        "exiting with status 75.",
        "containers/sandbox-dsh-superagent/astrabox-dsh-superagent-serve",
    ),
    (
        "ASTRABOX_DSH_SUPERAGENT_GITHUB_TOKEN",
        "public",
        "",
        "Token of the GitHub agent account every dsh-superagent Assistant acts as "
        "unless its owner sets one of their own: a classic token with repo and "
        "notifications. Read through SecretProvider as the secret "
        "astrabox-dsh-superagent-github-token, the dsh_superagent engine's "
        "deployment_secret for its github_token.",
        "astrabox.core.service.orchestrator.engine.dsh_superagent",
    ),
    (
        "ASTRABOX_DSH_PROFILE_LINUX_USER",
        "injected",
        "",
        "The Assistant's Linux account in a dsh-superagent box, written into the "
        "profile env file at activation; the launcher runs the harness, the state "
        "mirror and the GitHub sign-in as this account.",
        "containers/sandbox-dsh-superagent/astrabox-dsh-superagent-serve",
    ),
    (
        "ASTRABOX_DSH_PROFILE_HOME",
        "injected",
        "",
        "The Assistant's home in a dsh-superagent box, written into the profile env "
        "file at activation; DSH_HOME and the harness's launch URL live under it.",
        "containers/sandbox-dsh-superagent/astrabox-dsh-superagent-serve",
    ),
    (
        "ASTRABOX_DSH_WORKSPACE",
        "injected",
        "",
        "The Assistant's workspace in a dsh-superagent box, written into the "
        "profile env file at activation; the harness runs with it as its working "
        "directory.",
        "containers/sandbox-dsh-superagent/astrabox-dsh-superagent-serve",
    ),
    (
        "ASTRABOX_HERMES_UPSTREAM_WAIT_SECONDS",
        "internal",
        "1800",
        "Maximum seconds the in-box Hermes bridge waits for the gateway's first "
        "readiness before publishing its listener or failing startup.",
        "containers/sandbox-hermes/astrabox-hermes-serve",
    ),
    (
        "HERMES_DASHBOARD_SESSION_TOKEN",
        "injected",
        "",
        "Credential the in-box Hermes bridge checks the host's WebSocket upgrade "
        "against (the X-AstraBox-Hermes-Token header), written into the "
        "Assistant profile's env file. The launcher removes it from the "
        "gateway's own environment: Hermes' dashboard reads this vendor name as "
        "its session token, and the agent's tools inherit the gateway's "
        "environment. The bridge refuses to start without it.",
        "astrabox.core.service.orchestrator.engine.hermes",
    ),
    # ---- Image-owned conversation bootstrap --------------------------------
    (
        "CONV_USER",
        "injected",
        "",
        "Linux account the image-owned conversation bootstrap verifies or creates.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_HOME",
        "injected",
        "",
        "Absolute home directory assigned to the conversation workload account.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_WORKSPACE",
        "injected",
        "",
        "Absolute writable workspace the conversation bootstrap prepares and verifies.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_CONFIG",
        "injected",
        "",
        "Optional conversation-scoped engine configuration directory prepared by the bootstrap.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_CACHE",
        "injected",
        "",
        "Conversation-scoped writable cache directory prepared by the bootstrap.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_TMP",
        "injected",
        "",
        "Conversation-scoped temporary directory prepared by the bootstrap.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_UID",
        "injected",
        "",
        "Numeric uid allocated for a shared Agent conversation or fixed for an "
        "Assistant profile across replacement boxes; supplied with CONV_GID.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_GID",
        "injected",
        "",
        "Numeric gid allocated for a shared Agent conversation or fixed for an "
        "Assistant profile across replacement boxes; supplied with CONV_UID.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_SKILL_MANIFEST_B64",
        "injected",
        "",
        "Base64-encoded Skill manifest used to verify and link the prepared Agent Skill cache.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_SKILL_CACHE_DIR",
        "injected",
        "/opt/conversation-runtime/claude-skills-cache",
        "Prepared Agent Skill cache directory linked at the conversation's Skills root.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_ENGINE_RESTART_B64",
        "injected",
        "",
        "Base64 bash script, from the engine adapter's resident_restart_script, run as "
        "root after an engine install on a box whose engine is the image's resident "
        "service, so that service reads the install (DeepSeek Harness Bundles).",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_ENGINE_INSTALL_B64",
        "injected",
        "",
        "Base64 bash script, from the engine adapter's conversation_install_script, that "
        "installs the extensions the engine installs itself (Codex plugins, DeepSeek "
        "Harness Bundles), run as the workload account before the engine starts.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_SKILL_TARGET",
        "injected",
        "",
        "Absolute path of the conversation engine's Skills root, as its adapter "
        "declares it (Claude Code: its configuration directory's skills; Codex, Pi "
        "and DeepSeek Harness: ~/.agents/skills). Required when the Agent has Skills.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_DEFAULT_REPO_URL",
        "injected",
        "",
        "Default repository URL cloned into a newly prepared conversation workspace.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_DEFAULT_REPO_TARGET",
        "injected",
        "derived",
        "Default repository checkout target, derived from CONV_WORKSPACE when omitted.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_DEFAULT_REPO_BRANCH",
        "injected",
        "",
        "Optional branch selected for the conversation's default repository clone.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_DEFAULT_REPO_DEPTH",
        "injected",
        "",
        "Optional positive clone depth for the conversation's default repository.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_DEFAULT_REPO_KEY_B64",
        "injected",
        "",
        "Base64-encoded SSH deploy key used only while cloning the default repository.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_DEFAULT_REPO_HTTPS_TOKEN",
        "injected",
        "",
        "HTTPS credential used only while cloning the default repository; bootstrap "
        "diagnostics redact it before reporting a failure.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_PLUGIN_LINKS_B64",
        "injected",
        "",
        "Base64-encoded table of prepared Agent plugin-cache paths linked into the "
        "conversation config tree.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_PLUGIN_CACHE_DIR",
        "injected",
        "",
        "Prepared Agent plugin cache directory verified before conversation links are made.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "CONV_PLUGIN_CACHE_HASH",
        "injected",
        "",
        "Expected content hash of the prepared Agent plugin cache.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "GIT_HTTPS_TOKEN",
        "injected",
        "",
        "Invocation-local copy of CONV_DEFAULT_REPO_HTTPS_TOKEN read by the temporary "
        "Git askpass helper; it is not a deployment setting.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    (
        "REDACT_SECRET",
        "injected",
        "",
        "Invocation-local secret used to redact the repository HTTPS credential from "
        "bootstrap diagnostics.",
        "astrabox.core.service.orchestrator.runtime/provision-conversation",
    ),
    # ---- LiteLLM model-endpoint provider -------------------------------------
    (
        "ASTRABOX_LITELLM_BASE_URL",
        "public",
        "",
        "Base URL of an EXTERNAL LiteLLM proxy (your own gateway). Unset (the "
        "default) means the embedded proxy: sandboxes get the platform callback "
        "host on HTTP port 80 so Credential Vault can match it, the server talks "
        "to it over loopback, and the image "
        "starts it automatically.",
        "astrabox.providers.model",
    ),
    (
        "ASTRABOX_MODEL_GATEWAY_REQUIRE_HTTPS",
        "public",
        "false",
        "Require the sandbox-facing model gateway to use an HTTPS fully qualified "
        "domain name on port 443. The embedded gateway is intentionally HTTP-only "
        "for single-host development, so enabling this setting also requires an "
        "external ASTRABOX_LITELLM_BASE_URL. This transport rule is independent of "
        "whether Credential Vault is enabled.",
        "astrabox.bootstrap",
    ),
    (
        "ASTRABOX_CONTEXTFORGE_API_URL",
        "public",
        "",
        "Where the AstraBox server reaches the connector hub's API (ContextForge), "
        "for example http://contextforge:4444. Unset with the other "
        "ASTRABOX_CONTEXTFORGE_* variables, the deployment runs no hub and offers no "
        "connectors; setting only some of them is refused on first use.",
        "astrabox.core.service.connectors.contextforge",
    ),
    (
        "ASTRABOX_CONTEXTFORGE_PUBLIC_URL",
        "public",
        "",
        "The connector hub's browser-facing address: the console's origin followed "
        "by /connector-hub, for example https://astrabox.example.com/connector-hub. "
        "A vendor returns the browser to <this>/oauth/callback, which AstraBox hands "
        "to the hub and which each vendor OAuth app registers as its redirect URI; "
        "the hub then returns the browser to the console. Vendors accept only an "
        "https address, or http at localhost.",
        "astrabox.core.service.connectors.contextforge",
    ),
    (
        "ASTRABOX_CONTEXTFORGE_JWT_SECRET",
        "public",
        "",
        "The connector hub's JWT_SECRET_KEY. AstraBox signs the session tokens that "
        "make the hub act as one of its users with it.",
        "astrabox.core.service.connectors.contextforge",
    ),
    (
        "ASTRABOX_CONTEXTFORGE_ADMIN_EMAIL",
        "public",
        "",
        "The connector hub's PLATFORM_ADMIN_EMAIL. AstraBox administers the hub as "
        "this user, and an administrator's verifying consent for a connector is "
        "stored under it.",
        "astrabox.core.service.connectors.contextforge",
    ),
    (
        "ASTRABOX_GMAIL_MCP_URL",
        "public",
        "",
        "Where the connector hub reaches this deployment's google_workspace_mcp "
        "instance for Gmail (TOOLS=gmail, external OAuth mode), for example "
        "http://gmail-mcp:8000/mcp. Unset leaves the Gmail connector unavailable.",
        "astrabox.core.service.connectors.presets",
    ),
    (
        "ASTRABOX_GOOGLE_CALENDAR_MCP_URL",
        "public",
        "",
        "Where the connector hub reaches this deployment's google_workspace_mcp "
        "instance for Google Calendar (TOOLS=calendar). Unset leaves the connector "
        "unavailable.",
        "astrabox.core.service.connectors.presets",
    ),
    (
        "ASTRABOX_GOOGLE_DRIVE_MCP_URL",
        "public",
        "",
        "Where the connector hub reaches this deployment's google_workspace_mcp "
        "instance for Google Drive (TOOLS=drive). Unset leaves the connector "
        "unavailable.",
        "astrabox.core.service.connectors.presets",
    ),
    (
        "ASTRABOX_LITELLM_SERVER_BASE_URL",
        "public",
        "",
        "Optional server-side URL for the same LiteLLM proxy. Set it only when "
        "the sandbox-facing URL uses private DNS or a different network path; "
        "the platform uses this address for its own gateway requests: model "
        "discovery, key management, titles and process summaries. Unset defaults "
        "to the external shared URL or embedded loopback.",
        "astrabox.providers.model",
    ),
    (
        "ASTRABOX_LITELLM_API_KEY",
        "public",
        "",
        "API key the sandbox sends to the LiteLLM proxy.",
        "astrabox.providers.model",
    ),
    # ---- local/dev debug identity -------------------------------------------
    (
        "ASTRABOX_LOCAL_DEBUG_USER_ENABLED",
        "dev",
        "false",
        "Enables the env-driven default debug user; only takes effect when "
        "ASTRABOX_LOCAL_MODE is also set.",
        "astrabox.common.utils.user_context",
    ),
    (
        "ASTRABOX_LOCAL_USER_ID",
        "dev",
        "",
        "User id for the default local identity; falls back to $USER, then 'local-user'.",
        "astrabox.common.utils.user_context",
    ),
    (
        "ASTRABOX_LOCAL_DISPLAY_NAME",
        "dev",
        "",
        "Display name for the default local identity; falls back to the resolved user id.",
        "astrabox.common.utils.user_context",
    ),
    (
        "ASTRABOX_LOCAL_EMAIL",
        "dev",
        "",
        "Email for the default local identity.",
        "astrabox.common.utils.user_context",
    ),
    (
        "ASTRABOX_LOCAL_AVATAR_URL",
        "dev",
        "",
        "Avatar URL for the default local identity.",
        "astrabox.common.utils.user_context",
    ),
    (
        "USER",
        "dev",
        "",
        "POSIX username; a fallback for the default local identity's user id.",
        "astrabox.common.utils.user_context",
    ),
    # ---- E2E-only fault injection (test tier) --------------------------------
    (
        "ASTRABOX_E2E_ASSISTANT_ENVIRONMENT",
        "test",
        "",
        "Required Assistant RuntimeProfile selected by the live E2E deployment. "
        "The browser fixture refuses an absent, disabled or non-Assistant profile.",
        "tests/e2e/ui/fixtures/astraApi.ts",
    ),
    (
        "ASTRABOX_E2E_CANDIDATE_COMPOSE_FILE",
        "test",
        "",
        "Task-owned candidate identity and Compose argv JSON used by the Vault "
        "configuration-transition E2E. The case verifies its server and project "
        "before changing the candidate; the original demo project is refused. "
        "The caller restores candidate configuration after collecting the case result.",
        "tests/e2e/ui/specs/vault-environment-survives-reattach.exclusive.spec.ts",
    ),
    (
        "ASTRABOX_E2E_FAULTS",
        "test",
        "false",
        "Arms E2E fault-injection support (reader part hold, "
        "transcript-append-5xx, sandbox-egress). This setting is reserved for the "
        "automated test deployment.",
        "astrabox.testing.e2e_faults",
    ),
    (
        "ASTRABOX_E2E_FAULT_FILE",
        "test",
        "/tmp/astrabox-e2e-faults.json",
        "Shared E2E fault-file base path; the backend also scans <base>.d/*.json. "
        "Only read when ASTRABOX_E2E_FAULTS is armed.",
        "astrabox.testing.e2e_faults",
    ),
)

#: The dynamic ``SecretProvider`` mechanism (see the module docstring) — one
#: documentary pattern row standing in for every ``*_secret_name``-configured var.
SECRET_NAME_PATTERN_ROW = EnvVarSpec(
    name="<SECRET_NAME_UPPER>",
    tier="public",
    default="",
    description=(
        "Dynamic: SecretProvider.get_secret(secret_name) reads "
        "secret_name.upper().replace('-', '_') from the environment for whatever "
        "secret_name a *_secret_name setting names "
        "(ASTRABOX_SANDBOX_API_KEY_SECRET_NAME, "
        "ASTRABOX_MODEL_API_KEY_SECRET_NAME, ASTRABOX_GIT_HTTPS_TOKEN_SECRET_NAME, "
        "ASTRABOX_TITLE_MODEL_API_KEY_SECRET_NAME, an environment's own "
        "provider_access.api_key_secret_name, or a repository deploy key listed "
        "in ASTRABOX_DEPLOY_KEY_SECRET_NAMES) — the operator picks the name, so no "
        "single literal env var represents it. A secret an engine declares as an "
        "Assistant's shared credential has a fixed name and a row of its own."
    ),
    read_site="astrabox.secrets",
    is_pattern=True,
)

ENV_REGISTRY: list[EnvVarSpec] = [EnvVarSpec(*row) for row in _ROWS] + [SECRET_NAME_PATTERN_ROW]

# Every concrete (non-pattern) name must be unique — a duplicate row is a
# registry bug (two conflicting descriptions for one var), not a valid way to
# document a var read at multiple sites (say so in one row's description instead).
_seen: set[str] = set()
for _spec in ENV_REGISTRY:
    if _spec.is_pattern:
        continue
    if _spec.name in _seen:
        raise ValueError(f"duplicate env_registry entry for {_spec.name!r}")
    _seen.add(_spec.name)
del _seen, _spec


#: Operator-facing names a client process reads (the developer CLI), which the
#: server never sees.
CLIENT_SIDE: frozenset[str] = frozenset(
    {
        "ASTRABOX_ENDPOINT",
        "ASTRABOX_URL",
        "ASTRABOX_TOKEN",
        "ASTRABOX_API_KEY",
        "ASTRABOX_CLIENT_ID",
        "ASTRABOX_CLIENT_SECRET",
        "ASTRABOX_TOKEN_URL",
        "ASTRABOX_SCOPE",
    }
)

#: Operator-facing server settings the Compose deployment decides itself, each
#: with what an operator sets instead.
COMPOSE_FIXED: dict[str, str] = {
    "ASTRABOX_HOST": "the server image listens on every interface inside its container; "
    "Compose publishes it on the host's loopback",
    "ASTRABOX_PORT": "the port inside the container is fixed; ASTRABOX_SERVER_HOST_PORT "
    "chooses the host port",
}

#: Settings whose default is a decision about this particular host or team, in
#: the order an installer presents them, each with why an operator looks at it
#: before the deployment takes work. A setting here is forwarded by Compose
#: whatever its tier.
SETUP_REVIEW: dict[str, str] = {
    "ASTRABOX_SANDBOX_QUOTA_MEMORY": "Sandboxes may take all of this host's memory but 4 GiB. "
    "Set a ceiling when the host runs anything else.",
    "ASTRABOX_SANDBOX_QUOTA_CPU": "Sandboxes may take every CPU of this host. "
    "Set a ceiling when the host runs anything else.",
    "ASTRABOX_SANDBOX_QUOTA_BOXES": "No limit on how many sandboxes run at once.",
    "ASTRABOX_SANDBOX_CPU_LIMIT": "CPU of each conversation's sandbox. Builds and test suites need more.",
    "ASTRABOX_SANDBOX_MEMORY_LIMIT": "Memory of each conversation's sandbox. Builds and test suites need more.",
    "ASTRABOX_SANDBOX_LEASE_SECONDS": "A conversation's sandbox, with the files in it, is removed "
    "this long after its last work.",
    "ASTRABOX_SANDBOX_IDLE_ACTION": "What new RuntimeProfiles do with an idle sandbox: "
    "terminate removes it when its lease ends, pause keeps it parked.",
    "ASTRABOX_AUTHORING_ADMIN_ONLY": "Every signed-in user may create Agents and Assistants.",
    "ASTRABOX_ENVIRONMENT_ENTRY_POLICY": "Every account the identity provider signs in may use "
    "this deployment; members admits only the Environment's member list.",
}


def compose_settable() -> list[EnvVarSpec]:
    """The settings an operator of the Compose deployment sets in ``containers/.env``.

    Every operator-facing setting the server reads and Compose does not decide
    itself, and every setting an installer asks an operator to review.
    """
    return sorted(
        (
            spec
            for spec in ENV_REGISTRY
            if not spec.is_pattern
            and spec.name not in CLIENT_SIDE
            and spec.name not in COMPOSE_FIXED
            and (spec.tier == "public" or spec.name in SETUP_REVIEW)
        ),
        key=lambda spec: spec.name,
    )


def by_tier(tier: Tier) -> list[EnvVarSpec]:
    """Registry rows for one tier, sorted by name."""
    return sorted((s for s in ENV_REGISTRY if s.tier == tier), key=lambda s: s.name)


def concrete_names() -> frozenset[str]:
    """Every literal (non-pattern) name in the registry."""
    return frozenset(s.name for s in ENV_REGISTRY if not s.is_pattern)
