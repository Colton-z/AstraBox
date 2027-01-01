"""Permanent parity guard between OpenAPI HTTP endpoints and the native ``astrabox`` CLI.

Every user- and administrator-facing HTTP operation in ``tests/data/openapi_snapshot.json``
must map to a native CLI command whose parser path exists and whose implementing CLI
module references that route path. Infrastructure probes, internal/sandbox protocol routes,
and browser-only OAuth/HTML/audio/live-canvas endpoints are explicitly cataloged below so
any newly introduced user/admin API endpoint fails CI until a CLI command covers it.
"""

from __future__ import annotations

import json
from pathlib import Path

from astrabox.cli import _build_parser

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SNAPSHOT = _REPO_ROOT / "tests" / "data" / "openapi_snapshot.json"
_CLI_DIR = _REPO_ROOT / "astrabox" / "cli"

_EXEMPT_EXACT: frozenset[tuple[str, str]] = frozenset(
    {
        # Infrastructure health and Prometheus metrics probes (handled by `astrabox status` / infra).
        ("GET", "/healthz"),
        ("GET", "/readyz"),
        ("GET", "/metrics"),
        # Browser OAuth interactive login/callback HTML redirects & cookie logout.
        ("GET", "/api/v1/auth/login"),
        ("GET", "/api/v1/auth/callback"),
        ("POST", "/api/v1/auth/logout"),
        ("GET", "/connector-hub/oauth/callback"),
        # Console embedded extension session and browser speech upload.
        ("POST", "/api/v1/agents/{agent_id}/extension-console/session"),
        ("GET", "/api/v1/sessions/{session_id}/speech-input"),
        ("POST", "/api/v1/sessions/{session_id}/speech-input"),
        # MCP streamable HTTP.
        ("GET", "/api/v1/mcp"),
        ("POST", "/api/v1/mcp"),
        # Internal AgentGateway / Envoy ext_authz callbacks.
        ("GET", "/api/v1/mcp-gateway/ext-authz"),
        ("POST", "/api/v1/mcp-gateway/ext-authz"),
        # Mirrored by `/api/v1/admin/sessions/all` (covered by `astrabox session list --all`).
        ("GET", "/api/v1/admin-api/sessions/all"),
        # User-side mirrored alias for `/api/v1/admin/agent-schema` (covered by `astrabox schema agent` + `agent config-schema`).
        ("GET", "/api/v1/agent-configuration/schema"),
    }
)

_EXEMPT_PREFIXES: tuple[str, ...] = (
    "/api/v1/internal/",
    "/api/v1/sbxcap/",
    "/api/v1/sandbox-callback/",
    "/api/v1/transcript/",
    "/api/satori/",
    "/api/v1/assistant-a2a/",
    "/api/v1/platform-mcp/",
    "/api/v1/deployments/{deployment_id}/callback/",
    # Interactive canvas runtime APIs live inside browser artifact iframes / shared viewers.
    "/api/v1/artifacts/{artifact_id}/runtime",
    "/api/v1/artifact-share/{token}/runtime",
)

# Map each OpenAPI (METHOD, path) to:
#   (cli_module_filename_stem, subcommand_tuple_for_parser, route_fragment_in_module)
CLI_ROUTE_COVERAGE: dict[tuple[str, str], tuple[str, tuple[str, ...], str]] = {
    # Auth / User / System / Diagnostics
    ("GET", "/api/v1/user/current"): ("platform_resources", ("whoami",), "/api/v1/user/current"),
    ("GET", "/api/v1/auth/session"): ("platform_resources", ("whoami", "--session"), "/api/v1/auth/session"),
    # Personal MCP servers / Skills / Plugins
    ("GET", "/api/v1/me/mcp-servers"): ("platform_resources", ("my-mcp-server", "list"), "/api/v1/me/mcp-servers"),
    ("POST", "/api/v1/me/mcp-servers"): ("platform_resources", ("my-mcp-server", "create", "--from-file", "x.json"), "/api/v1/me/mcp-servers"),
    ("PATCH", "/api/v1/me/mcp-servers/{server_id}"): ("platform_resources", ("my-mcp-server", "update", "s1", "--from-file", "x.json"), "/api/v1/me/mcp-servers/"),
    ("DELETE", "/api/v1/me/mcp-servers/{server_id}"): ("platform_resources", ("my-mcp-server", "delete", "s1", "--yes"), "/api/v1/me/mcp-servers/"),
    ("GET", "/api/v1/me/skills"): ("platform_resources", ("skill", "list"), "/api/v1/me/skills"),
    ("POST", "/api/v1/me/skills"): ("platform_resources", ("skill", "create", "--from-file", "x.json"), "/api/v1/me/skills"),
    ("PATCH", "/api/v1/me/skills/{skill_id}"): ("platform_resources", ("skill", "update", "k1", "--from-file", "x.json"), "/api/v1/me/skills/"),
    ("DELETE", "/api/v1/me/skills/{skill_id}"): ("platform_resources", ("skill", "delete", "k1", "--yes"), "/api/v1/me/skills/"),
    ("GET", "/api/v1/me/plugins"): ("platform_resources", ("plugin", "list"), "/api/v1/me/plugins"),
    ("POST", "/api/v1/me/plugins"): ("platform_resources", ("plugin", "create", "--from-file", "x.json"), "/api/v1/me/plugins"),
    ("PATCH", "/api/v1/me/plugins/{plugin_id}"): ("platform_resources", ("plugin", "update", "p1", "--from-file", "x.json"), "/api/v1/me/plugins/"),
    ("DELETE", "/api/v1/me/plugins/{plugin_id}"): ("platform_resources", ("plugin", "delete", "p1", "--yes"), "/api/v1/me/plugins/"),
    # BYOK, Codex device-code auth, Session model switching & MCP credentials
    ("POST", "/api/v1/me/model-accounts/byok"): ("model_accounts", ("model-account", "add", "byok", "--provider", "openai"), "/api/v1/me/model-accounts/byok"),
    ("POST", "/api/v1/me/model-accounts/chatgpt/device-authorizations"): ("model_accounts", ("model-account", "device-login"), "/api/v1/me/model-accounts/chatgpt/device-authorizations"),
    ("POST", "/api/v1/me/model-accounts/chatgpt/device-authorizations/{authorization_id}/poll"): ("model_accounts", ("model-account", "device-poll", "a1"), "/poll"),
    ("GET", "/api/v1/sessions/{session_id}/models"): ("sessions", ("session", "models", "s1"), "/models"),
    ("POST", "/api/v1/sessions/{session_id}/model"): ("sessions", ("session", "set-model", "s1", "m1"), "/model"),
    ("GET", "/api/v1/sessions/{session_id}/mcp-credentials"): ("sessions", ("session", "mcp-credential", "list", "s1"), "/mcp-credentials"),
    ("PUT", "/api/v1/sessions/{session_id}/mcp-credentials/{server_name}"): ("sessions", ("session", "mcp-credential", "set", "s1", "srv", "--from-file", "x.json"), "/mcp-credentials/"),
    ("DELETE", "/api/v1/sessions/{session_id}/mcp-credentials/{server_name}"): ("sessions", ("session", "mcp-credential", "delete", "s1", "srv", "--yes"), "/mcp-credentials/"),
    ("GET", "/api/v1/admin/system/overview"): ("platform_resources", ("system", "overview"), "/api/v1/admin/system/overview"),
    ("GET", "/api/v1/admin/process/health"): ("platform_resources", ("system", "health"), "/api/v1/admin/process/health"),
    ("GET", "/api/v1/admin-api/process/health"): ("platform_resources", ("system", "health", "--admin-api"), "/api/v1/admin-api/process/health"),
    ("GET", "/api/v1/admin/errors"): ("platform_resources", ("system", "errors"), "/api/v1/admin/errors"),
    ("GET", "/api/v1/admin-api/errors"): ("platform_resources", ("system", "errors", "--admin-api"), "/api/v1/admin-api/errors"),
    ("GET", "/api/v1/admin/logs"): ("platform_resources", ("system", "logs"), "/api/v1/admin/logs"),
    ("GET", "/api/v1/admin/integrations"): ("platform_resources", ("system", "integrations"), "/api/v1/admin/integrations"),
    ("GET", "/api/v1/extension-provider"): ("platform_resources", ("system", "extension-provider"), "/api/v1/extension-provider"),
    ("GET", "/api/v1/admin/navigation-summary"): ("platform_resources", ("system", "navigation-summary"), "/api/v1/admin/navigation-summary"),
    # Schemas & Generic Get
    ("GET", "/api/v1/admin/agent-schema"): ("resources", ("schema", "agent"), "/api/v1/admin/agent-schema"),
    ("GET", "/api/v1/admin/deployment-schema"): ("resources", ("schema", "deployment"), "/api/v1/admin/deployment-schema"),
    ("GET", "/api/v1/admin/runtime-profile-schema"): ("resources", ("schema", "runtime_profile"), "/api/v1/admin/runtime-profile-schema"),
    # RuntimeProfiles
    ("GET", "/api/v1/admin/runtime-profiles"): ("platform_resources", ("runtime-profile", "list"), "/api/v1/admin/runtime-profiles"),
    ("PUT", "/api/v1/admin/runtime-profiles/{name}"): ("platform_resources", ("runtime-profile", "put", "rp", "--from-file", "x.json"), "/api/v1/admin/runtime-profiles/"),
    ("DELETE", "/api/v1/admin/runtime-profiles/{name}"): ("platform_resources", ("runtime-profile", "delete", "rp", "--yes"), "/api/v1/admin/runtime-profiles/"),
    ("GET", "/api/v1/admin/runtime-profiles/{name}/models"): ("platform_resources", ("runtime-profile", "models", "rp"), "/api/v1/admin/runtime-profiles/"),
    # Environments
    ("GET", "/api/v1/environments"): ("platform_resources", ("environment", "list"), "/api/v1/environments"),
    ("GET", "/api/v1/environments/current"): ("platform_resources", ("environment", "current"), "/api/v1/environments/current"),
    ("GET", "/api/v1/admin/environments"): ("platform_resources", ("environment", "list", "--admin"), "/api/v1/admin/environments"),
    ("GET", "/api/v1/admin/environments/{name}"): ("platform_resources", ("environment", "get", "default"), "/api/v1/admin/environments/"),
    ("PUT", "/api/v1/admin/environments/{name}"): ("platform_resources", ("environment", "update", "default", "--display-name", "D", "--version", "1"), "/api/v1/admin/environments/"),
    # Agents & Categories & Access & Vaults
    ("GET", "/api/v1/agents"): ("agents", ("agent", "list"), "/api/v1/agents"),
    ("POST", "/api/v1/agents"): ("agents", ("agent", "create", "--name", "a", "--model", "m", "--runtime-profile", "p"), "/api/v1/agents"),
    ("GET", "/api/v1/agents/{agent_id}"): ("agents", ("agent", "get", "a1"), "/api/v1/agents/"),
    ("PUT", "/api/v1/agents/{agent_id}"): ("agents", ("agent", "update", "a1", "--name", "a"), "/api/v1/agents/"),
    ("DELETE", "/api/v1/agents/{agent_id}"): ("agents", ("agent", "delete", "a1", "--yes"), "/api/v1/agents/"),
    ("PUT", "/api/v1/agents/{agent_id}/favorite"): ("agents", ("agent", "favorite", "a1"), "/favorite"),
    ("DELETE", "/api/v1/agents/{agent_id}/favorite"): ("agents", ("agent", "favorite", "a1", "--remove"), "/favorite"),
    ("GET", "/api/v1/agents/{agent_id}/sessions"): ("agents", ("agent", "sessions", "a1"), "/sessions"),
    ("POST", "/api/v1/agents/{agent_id}/conversations"): ("agents", ("agent", "start-conversation", "a1"), "/conversations"),
    ("POST", "/api/v1/agents/{agent_id}/a2a"): ("a2a", ("agent", "task", "start", "a1", "--message-id", "m1", "--message", "hi"), "/a2a"),
    ("POST", "/api/v1/agents/{agent_id}/a2a/message:send"): ("a2a", ("agent", "task", "start", "a1", "--message-id", "m1", "--message", "hi", "--binding", "http"), "/message:send"),
    ("POST", "/api/v1/agents/{agent_id}/a2a/message:stream"): ("a2a", ("agent", "task", "start", "a1", "--message-id", "m1", "--message", "hi", "--stream", "--binding", "http"), "/message:stream"),
    ("POST", "/api/v1/agents/{agent_id}/a2a/tasks/{id}:cancel"): ("a2a", ("agent", "task", "cancel", "a1", "t1", "--yes", "--binding", "http"), ":cancel"),
    ("POST", "/api/v1/agents/{agent_id}/a2a/tasks/{id}:subscribe"): ("a2a", ("agent", "task", "subscribe", "a1", "t1", "--binding", "http"), ":subscribe"),
    ("GET", "/api/v1/agents/{agent_id}/a2a/tasks/{id}"): ("a2a", ("agent", "task", "get", "a1", "t1", "--binding", "http"), "/tasks/"),
    ("GET", "/api/v1/agents/{agent_id}/a2a/tasks"): ("a2a", ("agent", "task", "list", "a1", "--binding", "http"), "/tasks"),
    ("GET", "/api/v1/agents/{agent_id}/a2a/extendedAgentCard"): ("a2a", ("agent", "task", "card", "a1", "--binding", "http"), "/extendedAgentCard"),
    ("GET", "/api/v1/agents/{agent_id}/a2a/tasks/{id}/pushNotificationConfigs/{push_id}"): ("a2a", ("agent", "task", "push", "get", "a1", "t1", "c1", "--binding", "http"), "/pushNotificationConfigs"),
    ("DELETE", "/api/v1/agents/{agent_id}/a2a/tasks/{id}/pushNotificationConfigs/{push_id}"): ("a2a", ("agent", "task", "push", "delete", "a1", "t1", "c1", "--yes", "--binding", "http"), "/pushNotificationConfigs"),
    ("GET", "/api/v1/agents/{agent_id}/a2a/tasks/{id}/pushNotificationConfigs"): ("a2a", ("agent", "task", "push", "list", "a1", "t1", "--binding", "http"), "/pushNotificationConfigs"),
    ("POST", "/api/v1/agents/{agent_id}/a2a/tasks/{id}/pushNotificationConfigs"): ("a2a", ("agent", "task", "push", "create", "a1", "t1", "--from-file", "-", "--binding", "http"), "/pushNotificationConfigs"),
    ("GET", "/api/v1/agents/{agent_id}/versions"): ("agents", ("agent", "versions", "a1"), "/versions"),
    ("GET", "/api/v1/agents/{agent_id}/versions/{version}"): ("agents", ("agent", "version-show", "a1", "1"), "/versions/"),
    ("GET", "/api/v1/agents/{agent_id}/versions/{version}/changes"): ("agents", ("agent", "version-diff", "a1", "2"), "/changes"),
    ("POST", "/api/v1/agents/{agent_id}/versions/{version}/restore"): ("agents", ("agent", "version-restore", "a1", "1"), "/restore"),
    ("GET", "/api/v1/agents/{agent_id}/prepared-runtime"): ("agents", ("agent", "prewarm", "status", "a1"), "/prepared-runtime"),
    ("POST", "/api/v1/agents/{agent_id}/prepared-runtime/refresh"): ("agents", ("agent", "prewarm", "refresh", "a1"), "/prepared-runtime/refresh"),
    ("GET", "/api/v1/agents/{agent_id}/prepared-runtime/webhooks"): ("agents", ("agent", "prewarm", "webhook", "list", "a1"), "/prepared-runtime/webhooks"),
    ("POST", "/api/v1/agents/{agent_id}/prepared-runtime/webhooks"): ("agents", ("agent", "prewarm", "webhook", "create", "a1", "--name", "ci"), "/prepared-runtime/webhooks"),
    ("POST", "/api/v1/agents/{agent_id}/prepared-runtime/webhooks/{webhook_id}/rotate"): ("agents", ("agent", "prewarm", "webhook", "rotate", "a1", "w1", "--yes"), "/rotate"),
    ("DELETE", "/api/v1/agents/{agent_id}/prepared-runtime/webhooks/{webhook_id}"): ("agents", ("agent", "prewarm", "webhook", "delete", "a1", "w1", "--yes"), "/prepared-runtime/webhooks"),
    ("POST", "/api/v1/prewarm-webhooks/{webhook_id}"): ("agents", ("agent", "prewarm", "webhook", "trigger", "w1", "--secret-file", "-"), "/api/v1/prewarm-webhooks/"),
    ("POST", "/api/v1/agents/{agent_id}/hibernate"): ("agents", ("agent", "hibernate", "a1"), "/hibernate"),
    ("POST", "/api/v1/agents/{agent_id}/wake"): ("agents", ("agent", "wake", "a1"), "/wake"),
    ("GET", "/api/v1/agents/{agent_id}/access"): ("agents", ("agent", "access", "show", "a1"), "/access"),
    ("PUT", "/api/v1/agents/{agent_id}/access"): ("agents", ("agent", "access", "set", "a1", "--visibility", "public", "--admins", "--allowed-user-ids"), "/access"),
    ("GET", "/api/v1/admin/agents/{agent_id}/mcp-servers"): ("agents", ("agent", "mcp-servers", "show", "a1"), "/mcp-servers"),
    ("PUT", "/api/v1/admin/agents/{agent_id}/mcp-servers"): ("agents", ("agent", "mcp-servers", "set", "a1", "--clear"), "/mcp-servers"),
    ("GET", "/api/v1/agents/{agent_id}/extensions"): ("agents", ("agent", "extensions", "show", "a1"), "/extensions"),
    ("PUT", "/api/v1/agents/{agent_id}/extensions"): ("agents", ("agent", "extensions", "set", "a1"), "/extensions"),
    ("GET", "/api/v1/agents/{agent_id}/connectors"): ("agents", ("agent", "connectors", "list", "a1"), "/connectors"),
    ("PUT", "/api/v1/agents/{agent_id}/connectors/{connector_id}"): ("agents", ("agent", "connectors", "bind", "a1", "c1"), "/connectors/"),
    ("DELETE", "/api/v1/agents/{agent_id}/connectors/{connector_id}"): ("agents", ("agent", "connectors", "unbind", "a1", "c1"), "/connectors/"),
    ("GET", "/api/v1/agents/{agent_id}/.well-known/agent-card.json"): ("agents", ("agent", "card", "a1"), "/.well-known/agent-card.json"),
    ("GET", "/api/v1/agent-tags"): ("agents", ("agent", "tags"), "/api/v1/agent-tags"),
    ("GET", "/api/v1/agent-categories"): ("resources", ("get", "agent-categories"), "/api/v1/agent-categories"),
    ("GET", "/api/v1/admin/agent-categories"): ("resources", ("get", "agent-categories"), "/api/v1/agent-categories"),
    ("POST", "/api/v1/admin/agent-categories"): ("agents", ("agent", "category", "create", "Cat"), "/api/v1/admin/agent-categories"),
    ("PUT", "/api/v1/admin/agent-categories/{category_id}"): ("agents", ("agent", "category", "rename", "c1", "Cat"), "/api/v1/admin/agent-categories"),
    ("PUT", "/api/v1/admin/agent-categories/order"): ("agents", ("agent", "category", "reorder", "c1"), "/order"),
    ("DELETE", "/api/v1/admin/agent-categories/{category_id}"): ("agents", ("agent", "category", "delete", "c1", "--yes"), "/api/v1/admin/agent-categories"),
    ("GET", "/api/v1/agent-configuration/runtime-profiles"): ("agents", ("agent", "config-profiles"), "/api/v1/agent-configuration/runtime-profiles"),
    ("GET", "/api/v1/agent-configuration/runtime-profiles/{name}/models"): ("agents", ("agent", "config-models", "default"), "/api/v1/agent-configuration/runtime-profiles/"),
    ("GET", "/api/v1/admin/agents/{agent_id}/credential-vaults"): ("vaults", ("agent", "vaults", "show", "a1"), "credential-vaults"),
    ("PUT", "/api/v1/admin/agents/{agent_id}/credential-vaults"): ("vaults", ("agent", "vaults", "set", "a1", "--vault", "v1"), "credential-vaults"),
    # Deployments / Webhooks / Channels / Personal Schedules
    ("GET", "/api/v1/channel-providers"): ("deployments", ("deployment", "providers"), "/api/v1/channel-providers"),
    ("GET", "/api/v1/admin/channel-providers"): ("deployments", ("deployment", "providers", "--admin"), "/api/v1/admin/channel-providers"),
    ("GET", "/api/v1/admin/deployments"): ("deployments", ("deployment", "list"), "/api/v1/admin/deployments"),
    ("GET", "/api/v1/admin/agents/{agent_id}/deployments"): ("deployments", ("deployment", "list", "--agent", "a1"), "/api/v1/admin/agents/"),
    ("POST", "/api/v1/admin/agents/{agent_id}/deployments"): ("deployments", ("deployment", "create", "--agent", "a1", "--scene", "hmac"), "/api/v1/admin/agents/"),
    ("PUT", "/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}"): ("deployments", ("deployment", "update", "d1", "--agent", "a1"), "/deployments"),
    ("DELETE", "/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}"): ("deployments", ("deployment", "delete", "d1", "--agent", "a1", "--yes"), "/deployments"),
    ("GET", "/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}/runs"): ("deployments", ("deployment", "runs", "d1", "--agent", "a1"), "/runs"),
    ("POST", "/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}/runs"): ("deployments", ("deployment", "trigger", "d1", "--agent", "a1"), "/runs"),
    ("POST", "/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}/runs/{run_id}/replay"): ("deployments", ("deployment", "replay", "d1", "r1", "--agent", "a1"), "/replay"),
    ("GET", "/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}/deliveries"): ("deployments", ("deployment", "deliveries", "d1", "--agent", "a1"), "/deliveries"),
    ("GET", "/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}/account-links"): ("deployments", ("deployment", "account-link", "list", "d1", "--agent", "a1"), "/account-links"),
    ("PUT", "/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}/account-links"): ("deployments", ("deployment", "account-link", "set", "d1", "--agent", "a1", "--participant", "p1", "--user-id", "u1"), "/account-links"),
    ("DELETE", "/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}/account-links"): ("deployments", ("deployment", "account-link", "delete", "d1", "--agent", "a1", "--participant", "p1", "--yes"), "/account-links"),
    ("GET", "/api/v1/assistants/{assistant_id}/deployments"): ("deployments", ("deployment", "list", "--assistant", "as1"), "/api/v1/assistants/"),
    ("POST", "/api/v1/assistants/{assistant_id}/deployments"): ("deployments", ("deployment", "create", "--assistant", "as1", "--scene", "hmac"), "/api/v1/assistants/"),
    ("PUT", "/api/v1/assistants/{assistant_id}/deployments/{deployment_id}"): ("deployments", ("deployment", "update", "d1", "--assistant", "as1"), "/deployments"),
    ("DELETE", "/api/v1/assistants/{assistant_id}/deployments/{deployment_id}"): ("deployments", ("deployment", "delete", "d1", "--assistant", "as1", "--yes"), "/deployments"),
    ("GET", "/api/v1/assistants/{assistant_id}/deployments/{deployment_id}/runs"): ("deployments", ("deployment", "runs", "d1", "--assistant", "as1"), "/runs"),
    ("POST", "/api/v1/assistants/{assistant_id}/deployments/{deployment_id}/runs"): ("deployments", ("deployment", "trigger", "d1", "--assistant", "as1"), "/runs"),
    ("POST", "/api/v1/assistants/{assistant_id}/deployments/{deployment_id}/runs/{run_id}/replay"): ("deployments", ("deployment", "replay", "d1", "r1", "--assistant", "as1"), "/replay"),
    ("GET", "/api/v1/assistants/{assistant_id}/deployments/{deployment_id}/deliveries"): ("deployments", ("deployment", "deliveries", "d1", "--assistant", "as1"), "/deliveries"),
    ("POST", "/api/v1/deployments/{deployment_id}/trigger"): ("deployments", ("deployment", "fire-webhook", "d1"), "/trigger"),
    ("GET", "/api/v1/exposed-ports/{deployment_id}/{port}/url"): ("deployments", ("deployment", "exposed-port-url", "d1", "8080"), "/api/v1/exposed-ports/"),
    ("GET", "/api/v1/me/schedules"): ("deployments", ("schedule", "list"), "/api/v1/me/schedules"),
    ("POST", "/api/v1/me/schedules"): ("deployments", ("schedule", "create", "--name", "s", "--schedule-cron", "* * * * *", "--schedule-timezone", "UTC", "--prompt-prefix", "hi", "--source-assistant", "as1"), "/api/v1/me/schedules"),
    ("PUT", "/api/v1/me/schedules/{deployment_id}"): ("deployments", ("schedule", "enable", "d1"), "/api/v1/me/schedules/"),
    ("DELETE", "/api/v1/me/schedules/{deployment_id}"): ("deployments", ("schedule", "delete", "d1", "--yes"), "/api/v1/me/schedules/"),
    ("GET", "/api/v1/me/schedules/{deployment_id}/runs"): ("deployments", ("schedule", "runs", "d1"), "/api/v1/me/schedules/"),
    ("POST", "/api/v1/me/schedules/{deployment_id}/runs"): ("deployments", ("schedule", "trigger", "d1"), "/api/v1/me/schedules/"),
    ("POST", "/api/v1/me/schedules/{deployment_id}/runs/{run_id}/replay"): ("deployments", ("schedule", "replay", "d1", "r1"), "/replay"),
    # Assistants & Defaults
    ("GET", "/api/v1/assistants"): ("assistants", ("assistant", "list"), "/api/v1/assistants"),
    ("POST", "/api/v1/assistants"): ("assistants", ("assistant", "create", "--display-name", "A", "--runtime-profile", "default"), "/api/v1/assistants"),
    ("POST", "/api/v1/assistants/primary"): ("assistants", ("assistant", "primary", "--display-name", "Main"), "/primary"),
    ("GET", "/api/v1/assistants/{assistant_id}"): ("assistants", ("assistant", "show", "as1"), "/api/v1/assistants"),
    ("PATCH", "/api/v1/assistants/{assistant_id}"): ("assistants", ("assistant", "set", "as1", "--model", "m"), "/api/v1/assistants"),
    ("DELETE", "/api/v1/assistants/{assistant_id}"): ("assistants", ("assistant", "delete", "as1", "--yes"), "/api/v1/assistants"),
    ("GET", "/api/v1/assistants/{assistant_id}/panel"): ("assistants", ("assistant", "panel", "as1"), "/panel"),
    ("GET", "/api/v1/assistants/{assistant_id}/user-action"): ("assistants", ("assistant", "user-action", "show", "as1"), "/user-action"),
    ("POST", "/api/v1/assistants/{assistant_id}/user-action"): ("assistants", ("assistant", "user-action", "complete", "as1", "--action-id", "act1"), "/user-action"),
    ("PUT", "/api/v1/assistants/{assistant_id}/owner-secrets/{key}"): ("assistants", ("assistant", "secret", "set", "as1", "KEY"), "/owner-secrets/"),
    ("GET", "/api/v1/assistants/{assistant_id}/extensions"): ("assistants", ("assistant", "extensions", "show", "as1"), "/extensions"),
    ("PUT", "/api/v1/assistants/{assistant_id}/extensions"): ("assistants", ("assistant", "extensions", "set", "as1"), "/extensions"),
    ("GET", "/api/v1/assistants/{assistant_id}/connectors"): ("assistants", ("assistant", "connectors", "list", "as1"), "/connectors"),
    ("PUT", "/api/v1/assistants/{assistant_id}/connectors/{connector_id}"): ("assistants", ("assistant", "connectors", "bind", "as1", "c1"), "/connectors/"),
    ("DELETE", "/api/v1/assistants/{assistant_id}/connectors/{connector_id}"): ("assistants", ("assistant", "connectors", "unbind", "as1", "c1"), "/connectors/"),
    ("POST", "/api/v1/assistants/{assistant_id}/main-conversation"): ("assistants", ("assistant", "main-conversation", "as1"), "/main-conversation"),
    ("POST", "/api/v1/assistants/{assistant_id}/conversations"): ("assistants", ("assistant", "start-conversation", "as1"), "/conversations"),
    ("DELETE", "/api/v1/assistants/{assistant_id}/workspace"): ("assistants", ("assistant", "workspace-delete", "as1", "--yes"), "/workspace"),
    ("POST", "/api/v1/assistants/{assistant_id}/workspace/hibernate"): ("assistants", ("assistant", "hibernate", "as1"), "/workspace/hibernate"),
    ("POST", "/api/v1/assistants/{assistant_id}/workspace/wake"): ("assistants", ("assistant", "wake", "as1"), "/workspace/wake"),
    ("POST", "/api/v1/admin-api/assistants/{assistant_id}/workspace/hibernate"): ("assistants", ("assistant", "hibernate", "as1", "--user-id", "u1"), "/workspace/hibernate"),
    ("POST", "/api/v1/admin-api/assistants/{assistant_id}/workspace/wake"): ("assistants", ("assistant", "wake", "as1", "--user-id", "u1"), "/workspace/wake"),
    ("GET", "/api/v1/admin/assistant-defaults"): ("assistants", ("assistant", "defaults", "show"), "/api/v1/admin/assistant-defaults"),
    ("PUT", "/api/v1/admin/assistant-defaults"): ("assistants", ("assistant", "defaults", "set", "--model", "m"), "/api/v1/admin/assistant-defaults"),
    ("GET", "/api/v1/admin/assistant-defaults/extensions"): ("assistants", ("assistant", "defaults-extensions", "show"), "/api/v1/admin/assistant-defaults/extensions"),
    ("PUT", "/api/v1/admin/assistant-defaults/extensions"): ("assistants", ("assistant", "defaults-extensions", "set"), "/api/v1/admin/assistant-defaults/extensions"),
    ("GET", "/api/v1/admin/assistants/{assistant_id}/credential-vaults"): ("vaults", ("assistant", "vaults", "show", "as1"), "credential-vaults"),
    ("PUT", "/api/v1/admin/assistants/{assistant_id}/credential-vaults"): ("vaults", ("assistant", "vaults", "set", "as1", "--vault", "v1"), "credential-vaults"),
    # Sessions (user + files + terminal + share + admin)
    ("GET", "/api/v1/sessions"): ("sessions", ("session", "list"), "/api/v1/sessions"),
    ("GET", "/api/v1/admin/sessions/all"): ("sessions", ("session", "list", "--all"), "/api/v1/admin/sessions/all"),
    ("GET", "/api/v1/sessions/{session_id}"): ("sessions", ("session", "get", "s1"), "/api/v1/sessions/"),
    ("GET", "/api/v1/admin/sessions/{session_id}/detail"): ("sessions", ("session", "get", "s1", "--admin"), "/detail"),
    ("PATCH", "/api/v1/sessions/{session_id}"): ("sessions", ("session", "rename", "s1", "--title", "T"), "/api/v1/sessions/"),
    ("DELETE", "/api/v1/sessions/{session_id}"): ("sessions", ("session", "delete", "s1", "--yes"), "/api/v1/sessions/"),
    ("POST", "/api/v1/sessions/{session_id}/archive"): ("sessions", ("session", "archive", "s1"), "archive"),
    ("POST", "/api/v1/sessions/{session_id}/recover"): ("sessions", ("session", "recover", "s1"), "recover"),
    ("POST", "/api/v1/sessions/{session_id}/interrupt"): ("sessions", ("session", "interrupt", "s1"), "interrupt"),
    ("POST", "/api/v1/sessions/{session_id}/conversation/end"): ("sessions", ("session", "end", "s1"), "conversation/end"),
    ("POST", "/api/v1/sessions/{session_id}/sandbox/terminate"): ("sessions", ("session", "terminate-sandbox", "s1", "--yes"), "/sandbox/terminate"),
    ("POST", "/api/v1/sessions/{session_id}/permission-mode"): ("sessions", ("session", "permission-mode", "s1", "default"), "/permission-mode"),
    ("POST", "/api/v1/sessions/{session_id}/read"): ("sessions", ("session", "mark-read", "s1"), "\"read\""),
    ("POST", "/api/v1/sessions/{session_id}/inputs"): ("sessions", ("session", "send", "s1", "hello"), "/inputs"),
    ("POST", "/api/v1/sessions/{session_id}/interactions/{interaction_id}/answer"): ("sessions", ("session", "answer", "s1", "i1", "--decision", "approve"), "/interactions/"),
    ("GET", "/api/v1/sessions/{session_id}/stream"): ("sessions", ("session", "stream", "s1"), "/stream"),
    ("GET", "/api/v1/sessions/{session_id}/messages"): ("sessions", ("session", "messages", "s1"), "/messages"),
    ("POST", "/api/v1/sessions/{session_id}/messages/{message_id}/process-summary"): ("sessions", ("session", "process-summary", "s1", "m1"), "/process-summary"),
    ("GET", "/api/v1/sessions/{session_id}/history-blocks"): ("sessions", ("session", "history", "s1"), "/history-blocks"),
    ("GET", "/api/v1/sessions/{session_id}/history-blocks/{block_id}"): ("sessions", ("session", "history-block", "s1", "b1"), "/history-blocks/"),
    ("GET", "/api/v1/admin/sessions/{session_id}/history-blocks"): ("sessions", ("session", "history", "s1", "--admin"), "/history-blocks"),
    ("GET", "/api/v1/admin/sessions/{session_id}/history-blocks/{block_id}"): ("sessions", ("session", "history-block", "s1", "b1", "--admin"), "/history-blocks/"),
    ("GET", "/api/v1/sessions/{session_id}/child-runs"): ("sessions", ("session", "child-runs", "s1"), "/child-runs"),
    ("GET", "/api/v1/sessions/{session_id}/child-runs/{child_run_id}/messages"): ("sessions", ("session", "child-run-messages", "s1", "c1"), "/child-runs/"),
    ("GET", "/api/v1/admin/sessions/{session_id}/child-runs"): ("sessions", ("session", "child-runs", "s1", "--admin"), "/child-runs"),
    ("GET", "/api/v1/admin/sessions/{session_id}/child-runs/{child_run_id}/messages"): ("sessions", ("session", "child-run-messages", "s1", "c1", "--admin"), "/child-runs/"),
    ("POST", "/api/v1/sessions/{session_id}/child-runs/{child_run_id}/stop"): ("sessions", ("session", "child-run-stop", "s1", "c1"), "/child-runs/"),
    ("POST", "/api/v1/sessions/{session_id}/background-tasks/{task_id}/stop"): ("sessions", ("session", "stop-task", "s1", "t1"), "/background-tasks/"),
    ("GET", "/api/v1/sessions/{session_id}/file-changes"): ("sessions", ("session", "file-changes", "s1"), "/file-changes"),
    ("POST", "/api/v1/sessions/{session_id}/files/list"): ("sessions", ("session", "files", "list", "s1"), "/files/list"),
    ("POST", "/api/v1/sessions/{session_id}/files/preview"): ("sessions", ("session", "files", "preview", "s1", "a.txt"), "/files/preview"),
    ("GET", "/api/v1/sessions/{session_id}/files/download"): ("sessions", ("session", "files", "download", "s1", "a.txt"), "/files/download"),
    ("POST", "/api/v1/sessions/{session_id}/attachments"): ("inputs", ("session", "send", "s1", "hi", "--attach", "a.txt"), "/attachments"),
    ("GET", "/api/v1/sessions/{session_id}/attachments/{attachment_id}"): ("sessions", ("session", "attachment", "s1", "a1"), "/attachments/"),
    ("POST", "/api/v1/sessions/{session_id}/files/upload"): ("sessions", ("session", "files", "upload", "s1", "a.txt"), "/files/upload"),
    ("POST", "/api/v1/sessions/{session_id}/files/mkdir"): ("sessions", ("session", "files", "mkdir", "s1", "dir"), "/files/mkdir"),
    ("POST", "/api/v1/sessions/{session_id}/files/move"): ("sessions", ("session", "files", "move", "s1", "a", "b"), "/files/move"),
    ("POST", "/api/v1/sessions/{session_id}/files/delete"): ("sessions", ("session", "files", "delete", "s1", "a", "--yes"), "/files/delete"),
    ("POST", "/api/v1/sessions/{session_id}/terminal/stream"): ("sessions", ("session", "exec", "s1", "ls"), "/terminal/stream"),
    ("GET", "/api/v1/sessions/{session_id}/terminal/stream"): ("sessions", ("session", "terminal-follow", "s1"), "/terminal/stream"),
    ("POST", "/api/v1/sessions/{session_id}/terminal/interrupt"): ("sessions", ("session", "terminal-interrupt", "s1"), "terminal/interrupt"),
    ("GET", "/api/v1/sessions/{session_id}/share"): ("sessions", ("session", "share", "show", "s1"), "/share"),
    ("POST", "/api/v1/sessions/{session_id}/share"): ("sessions", ("session", "share", "create", "s1"), "/share"),
    ("DELETE", "/api/v1/sessions/{session_id}/share"): ("sessions", ("session", "share", "delete", "s1", "--yes"), "/share"),
    ("GET", "/api/v1/share/{token}"): ("sessions", ("session", "share", "inspect", "tok1"), "/api/v1/share/"),
    ("GET", "/api/v1/share/{token}/messages"): ("sessions", ("session", "share", "messages", "tok1"), "/messages"),
    ("GET", "/api/v1/share/{token}/files/list"): ("sessions", ("session", "share", "files", "tok1"), "/files/list"),
    ("GET", "/api/v1/share/{token}/files/download"): ("sessions", ("session", "share", "download", "tok1", "a.txt"), "/files/download"),
    ("GET", "/api/v1/share/{token}/history-blocks"): ("sessions", ("session", "share", "history", "tok1"), "/history-blocks"),
    ("GET", "/api/v1/share/{token}/history-blocks/{block_id}"): ("sessions", ("session", "share", "history-block", "tok1", "b1"), "/history-blocks/"),
    ("GET", "/api/v1/sessions/{session_id}/user-action"): ("sessions", ("session", "user-action", "show", "s1"), "/user-action"),
    ("POST", "/api/v1/sessions/{session_id}/user-action"): ("sessions", ("session", "user-action", "complete", "s1", "--action-id", "a1"), "/user-action"),
    ("POST", "/api/v1/sessions/{session_id}/browser"): ("sessions", ("session", "browser", "s1"), "\"browser\""),
    ("GET", "/api/v1/sessions/{session_id}/webshell"): ("sessions", ("session", "webshell", "s1"), "/webshell"),
    ("POST", "/api/v1/admin/sessions/{session_id}/kill"): ("sessions", ("session", "kill", "s1", "--yes"), "/kill"),
    ("POST", "/api/v1/admin/sessions/{session_id}/evict-runtime"): ("sessions", ("session", "evict-runtime", "s1"), "evict-runtime"),
    ("GET", "/api/v1/admin/sessions/{session_id}/trace"): ("sessions", ("session", "trace", "s1"), "/trace"),
    ("GET", "/api/v1/admin/sessions/{session_id}/transcript"): ("sessions", ("session", "transcript", "s1"), "/transcript"),
    ("GET", "/api/v1/admin/sessions/transcripts"): ("sessions", ("session", "transcripts"), "/api/v1/admin/sessions/transcripts"),
    ("POST", "/api/v1/admin/sessions/{session_id}/history-import"): ("sessions", ("session", "history-import", "s1", "--file", "h.json"), "/history-import"),
    # Vaults & Credentials
    ("GET", "/api/v1/admin/vaults"): ("vaults", ("vault", "list"), "/api/v1/admin/vaults"),
    ("POST", "/api/v1/admin/vaults"): ("vaults", ("vault", "create", "V"), "/api/v1/admin/vaults"),
    ("GET", "/api/v1/admin/vaults/{vault_id}"): ("vaults", ("vault", "get", "v1"), "/api/v1/admin/vaults"),
    ("GET", "/api/v1/admin/vaults/{vault_id}/bindings"): ("vaults", ("vault", "bindings", "v1"), "/bindings"),
    ("DELETE", "/api/v1/admin/vaults/{vault_id}"): ("vaults", ("vault", "delete", "v1", "--yes"), "/api/v1/admin/vaults"),
    ("POST", "/api/v1/admin/vaults/{vault_id}/archive"): ("vaults", ("vault", "archive", "v1"), "/archive"),
    ("GET", "/api/v1/admin/vaults/{vault_id}/credentials"): ("vaults", ("vault", "credential", "list", "v1"), "/credentials"),
    ("POST", "/api/v1/admin/vaults/{vault_id}/credentials"): ("vaults", ("vault", "credential", "create", "v1", "--file", "s.json"), "/credentials"),
    ("PATCH", "/api/v1/admin/vaults/{vault_id}/credentials/{credential_id}"): ("vaults", ("vault", "credential", "update", "v1", "c1", "--file", "s.json"), "/credentials"),
    ("DELETE", "/api/v1/admin/vaults/{vault_id}/credentials/{credential_id}"): ("vaults", ("vault", "credential", "delete", "v1", "c1", "--yes"), "/credentials"),
    ("POST", "/api/v1/admin/vaults/{vault_id}/credentials/{credential_id}/archive"): ("vaults", ("vault", "credential", "archive", "v1", "c1"), "/archive"),
    # MCP Servers & MCP Tokens
    ("GET", "/api/v1/admin/mcp-servers"): ("platform_resources", ("mcp-server", "list"), "/api/v1/admin/mcp-servers"),
    ("POST", "/api/v1/admin/mcp-servers"): ("platform_resources", ("mcp-server", "create", "--name", "M", "--url", "https://m.example"), "/api/v1/admin/mcp-servers"),
    ("GET", "/api/v1/admin/mcp-servers/{mcp_server_id}"): ("platform_resources", ("mcp-server", "get", "m1"), "/api/v1/admin/mcp-servers/"),
    ("PATCH", "/api/v1/admin/mcp-servers/{mcp_server_id}"): ("platform_resources", ("mcp-server", "update", "m1", "--name", "M2"), "/api/v1/admin/mcp-servers/"),
    ("DELETE", "/api/v1/admin/mcp-servers/{mcp_server_id}"): ("platform_resources", ("mcp-server", "delete", "m1", "--yes"), "/api/v1/admin/mcp-servers/"),
    ("GET", "/api/v1/mcp-tokens"): ("platform_resources", ("mcp-token", "list"), "/api/v1/mcp-tokens"),
    ("POST", "/api/v1/mcp-tokens"): ("platform_resources", ("mcp-token", "create", "--name", "T"), "/api/v1/mcp-tokens"),
    ("DELETE", "/api/v1/mcp-tokens/{token_id}"): ("platform_resources", ("mcp-token", "delete", "t1", "--yes"), "/api/v1/mcp-tokens/"),
    # Personal scoped API keys
    ("GET", "/api/v1/api-keys"): ("platform_resources", ("api-key", "list"), "/api/v1/api-keys"),
    ("POST", "/api/v1/api-keys"): ("platform_resources", ("api-key", "create", "--name", "K"), "/api/v1/api-keys"),
    ("DELETE", "/api/v1/api-keys/{key_id}"): ("platform_resources", ("api-key", "delete", "k1", "--yes"), "/api/v1/api-keys/"),
    # Connectors
    ("GET", "/api/v1/connectors"): ("platform_resources", ("connector", "list"), "/api/v1/connectors"),
    ("GET", "/api/v1/admin/connectors"): ("platform_resources", ("connector", "list", "--admin"), "/api/v1/admin/connectors"),
    ("PUT", "/api/v1/admin/connectors/{connector_id}"): ("platform_resources", ("connector", "put", "c1", "--client-id", "id1"), "/api/v1/admin/connectors/"),
    ("DELETE", "/api/v1/admin/connectors/{connector_id}"): ("platform_resources", ("connector", "delete", "c1", "--yes"), "/api/v1/admin/connectors/"),
    ("POST", "/api/v1/admin/connectors/{connector_id}/verify"): ("platform_resources", ("connector", "verify", "c1"), "/api/v1/admin/connectors/"),
    ("POST", "/api/v1/admin/connectors/{connector_id}/publish"): ("platform_resources", ("connector", "publish", "c1"), "/api/v1/admin/connectors/"),
    ("POST", "/api/v1/connectors/{connector_id}/authorize"): ("platform_resources", ("connector", "authorize", "c1"), "/authorize"),
    ("DELETE", "/api/v1/connectors/{connector_id}/connection"): ("platform_resources", ("connector", "disconnect", "c1", "--yes"), "/connection"),
    ("POST", "/api/v1/connectors/{connector_id}/assistants"): ("platform_resources", ("connector", "bind-assistants", "c1"), "/assistants"),
    # Artifacts
    ("GET", "/api/v1/artifacts"): ("platform_resources", ("artifact", "list"), "/api/v1/artifacts"),
    ("GET", "/api/v1/artifacts/{artifact_id}"): ("platform_resources", ("artifact", "get", "art1"), "/api/v1/artifacts/"),
    ("PATCH", "/api/v1/artifacts/{artifact_id}"): ("platform_resources", ("artifact", "update", "art1", "--title", "T"), "/api/v1/artifacts/"),
    ("DELETE", "/api/v1/artifacts/{artifact_id}"): ("platform_resources", ("artifact", "delete", "art1", "--yes"), "/api/v1/artifacts/"),
    ("GET", "/api/v1/artifacts/{artifact_id}/versions"): ("platform_resources", ("artifact", "versions", "art1"), "/versions"),
    ("GET", "/api/v1/artifacts/{artifact_id}/versions/{version}"): ("platform_resources", ("artifact", "version-get", "art1", "1"), "/versions/"),
    ("POST", "/api/v1/artifacts/{artifact_id}/versions/{version}/restore"): ("platform_resources", ("artifact", "version-restore", "art1", "1"), "/restore"),
    ("GET", "/api/v1/artifacts/{artifact_id}/share"): ("platform_resources", ("artifact", "share", "show", "art1"), "/share"),
    ("POST", "/api/v1/artifacts/{artifact_id}/share"): ("platform_resources", ("artifact", "share", "create", "art1"), "/share"),
    ("DELETE", "/api/v1/artifacts/{artifact_id}/share"): ("platform_resources", ("artifact", "share", "delete", "art1", "--yes"), "/share"),
    # Model Accounts
    ("GET", "/api/v1/me/model-accounts"): ("model_accounts", ("model-account", "list"), "/api/v1/me/model-accounts"),
    ("POST", "/api/v1/me/model-accounts/anthropic"): ("model_accounts", ("model-account", "add", "anthropic"), "/anthropic"),
    ("POST", "/api/v1/me/model-accounts/chatgpt/authorizations"): ("model_accounts", ("model-account", "login", "chatgpt"), "/chatgpt/authorizations"),
    ("POST", "/api/v1/me/model-accounts/chatgpt/authorizations/{authorization_id}/callback"): ("model_accounts", ("model-account", "login", "chatgpt"), "/callback"),
    ("PATCH", "/api/v1/me/model-accounts/{account_id}"): ("model_accounts", ("model-account", "update", "acc1", "--label", "Work"), "/api/v1/me/model-accounts"),
    ("DELETE", "/api/v1/me/model-accounts/{account_id}"): ("model_accounts", ("model-account", "delete", "acc1", "--yes"), "/api/v1/me/model-accounts"),
    ("GET", "/api/v1/me/model-accounts/{account_id}/models"): ("model_accounts", ("model-account", "models", "acc1"), "/models"),
    ("GET", "/api/v1/me/model-accounts/team-pool"): ("model_accounts", ("model-account", "team-pool"), "/team-pool"),
    # Sandboxes
    ("GET", "/api/v1/admin/sandboxes"): ("platform_resources", ("sandbox", "list"), "/api/v1/admin/sandboxes"),
    ("GET", "/api/v1/admin/sandboxes/{sandbox_id}"): ("platform_resources", ("sandbox", "get", "sbx1"), "/api/v1/admin/sandboxes/"),
    ("GET", "/api/v1/admin/sandboxes/{sandbox_id}/security"): ("platform_resources", ("sandbox", "security", "sbx1"), "/security"),
    ("GET", "/api/v1/admin/sandboxes/{sandbox_id}/diagnostics/{scope}"): ("platform_resources", ("sandbox", "diagnostics", "sbx1", "env"), "/diagnostics/"),
    ("GET", "/api/v1/admin/sandbox-quota"): ("platform_resources", ("sandbox", "quota"), "/api/v1/admin/sandbox-quota"),
    ("GET", "/api/v1/admin/sandbox-idle-action"): ("platform_resources", ("sandbox", "idle-action"), "/api/v1/admin/sandbox-idle-action"),
    ("POST", "/api/v1/admin/sandbox-idle-sweep"): ("platform_resources", ("sandbox", "idle-sweep"), "/api/v1/admin/sandbox-idle-sweep"),
}


def _is_exempt(method: str, path: str) -> bool:
    if (method, path) in _EXEMPT_EXACT:
        return True
    return any(path.startswith(prefix) for prefix in _EXEMPT_PREFIXES)


def _openapi_operations() -> set[tuple[str, str]]:
    spec = json.loads(_SNAPSHOT.read_text(encoding="utf-8"))
    ops: set[tuple[str, str]] = set()
    for path, methods in spec["paths"].items():
        for method in methods:
            upper = method.upper()
            if upper in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                ops.add((upper, path))
    return ops


def test_every_non_exempt_openapi_operation_has_cli_parity() -> None:
    """Fail if any user/admin OpenAPI operation lacks a CLI command or mapping."""
    all_ops = _openapi_operations()
    required_ops = {op for op in all_ops if not _is_exempt(*op)}

    uncovered = sorted(required_ops - set(CLI_ROUTE_COVERAGE))
    assert not uncovered, (
        "OpenAPI operations missing CLI coverage in tests/unit/cli/cli_surface_parity_test.py: "
        f"{uncovered}"
    )

    stale = sorted(set(CLI_ROUTE_COVERAGE) - all_ops)
    assert not stale, (
        "Stale entries in CLI_ROUTE_COVERAGE no longer present in OpenAPI snapshot: "
        f"{stale}"
    )

    parser = _build_parser()
    source_cache: dict[str, str] = {}
    for op, (module_name, argv, route_fragment) in sorted(CLI_ROUTE_COVERAGE.items()):
        parsed = parser.parse_args(list(argv))
        assert callable(getattr(parsed, "func", None)), (
            f"CLI command {argv!r} for {op} has no callable handler"
        )
        source = source_cache.get(module_name)
        if source is None:
            source = (_CLI_DIR / f"{module_name}.py").read_text(encoding="utf-8")
            source_cache[module_name] = source
        assert route_fragment in source, (
            f"{module_name}.py must reference {route_fragment!r} for {op}"
        )
