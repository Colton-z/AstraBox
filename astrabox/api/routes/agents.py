"""Controller for Agent CRUD and lifecycle operations."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import Body, Header, Request
from pydantic import BaseModel, ConfigDict, Field

from astrabox.api.documentation import form_schema, query_parameter, request_body
from astrabox.api.routes._shared import list_page_limit
from astrabox.api.routes.conversation_models import (
    conversation_idempotency_key,
)
from astrabox.api.routes.session_mcp_credentials import SessionMCPCredentialUpsert


class StartAgentConversationRequest(BaseModel):
    """Agent conversation start body with optional per-session MCP credentials and model."""

    model_config = ConfigDict(extra="forbid")

    mcp_credentials: dict[str, SessionMCPCredentialUpsert] | None = None
    model_name: str | None = None
from astrabox.api.routes.prewarm_webhooks import register_prewarm_webhook_routes
from astrabox.api.routes.response_envelope import ApiEnvelope
from astrabox.api.routes.sessions import SessionRecord
from astrabox.common.utils.api_response import success_response
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import get_current_user_context
from astrabox.core.service.orchestrator.agent.agent_service import AGENT_LIST_SORTS
from astrabox.core.service.orchestrator.agent_schema import AGENT_FIELD_SCHEMA, get_agent_schema
from astrabox.core.service.orchestrator.engine.capabilities import (
    SESSION_KINDS,
    require_session_kind,
)
from astrabox.core.service.orchestrator.service_registry import (
    get_agent_service,
    get_platform_service,
)
from astrabox.seams.skills import SkillDescriptor

_registered_on: int | None = None


class SetAgentAccessRequest(BaseModel):
    """The complete policy accepted by the dedicated Agent access endpoint."""

    model_config = ConfigDict(extra="forbid")

    visibility: Literal["public", "private", "allowlist"]
    admins: list[str] = Field(default_factory=list)
    allowed_user_ids: list[str] = Field(default_factory=list)


class AgentRecord(BaseModel):
    """One stored Agent as these routes project it.

    The Agent document is open — ``AgentService._sanitize`` passes through
    every key that is not internal — so the fields named here are the ones the
    console addresses by name, and ``extra="allow"`` carries the rest. Their
    types are the ones ``agent_schema.AGENT_FIELD_SCHEMA`` enforces on write,
    plus the identity and ownership fields ``AgentConfigService`` stamps.
    ``artifacts_enabled`` is always present because a read reports the switch
    as it takes effect, including for an Agent stored without it.

    ``can_manage`` is computed per viewer and therefore present only on the
    reads that compute it (list and get), not on a write's echo of the record;
    ``favorited`` and ``can_start_conversation`` are present on the full list.
    The latter reports configured admission eligibility, not runtime health.
    """

    # `model` is an Agent field; pydantic's default
    # `model_` protected namespace would refuse the second one.
    model_config = ConfigDict(extra="allow", protected_namespaces=())

    agent_id: str
    name: str | None = None
    description: str | None = None
    use_cases: list[str] | None = None
    #: Ids of the Agent categories it is listed under.
    categories: list[str] | None = None
    display_meta: dict[str, Any] | None = None
    model: str | None = None
    system: str | None = None
    claude_options: dict[str, Any] | None = None
    skills: list[SkillDescriptor] | None = None
    mcp_servers: dict[str, Any] | None = None
    #: MCP servers selected from extension catalogs, as stored:
    #: ``{provider, item_id}`` rows. Written only through ``/extensions``.
    mcp_assignments: list[dict[str, Any]] | None = None
    #: Skills selected from the extension catalog, as stored: ``skill_ids``
    #: and the Git ``skills`` they compiled to. Written only through
    #: ``/extensions``.
    extension_catalog: dict[str, Any] | None = None
    artifacts_enabled: bool | None = None
    default_repo: dict[str, Any] | None = None
    packages: list[dict[str, Any]] | None = None
    runtime_profile_name: str | None = None
    exposure_mode: str | None = None
    model_account_id: str | None = None
    idle_hibernate_seconds: int | None = None
    prepared_capacity: int | None = None
    enabled: bool | None = None
    created_by: str | None = None
    visibility: str | None = None
    admins: list[str] | None = None
    allowed_user_ids: list[str] | None = None
    version: int | None = None
    state: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    can_manage: bool | None = None
    #: Whether the caller has favorited it; on the full list only.
    favorited: bool | None = None
    #: Configured eligibility for a new conversation; on the full list only.
    can_start_conversation: bool | None = None


class AgentVersionRecord(BaseModel):
    """One version of an Agent's definition, without the definition.

    ``operation`` is ``create``, ``update``, ``restore`` (with the version it
    reapplied in ``restored_from_version``) or ``baseline``: the definition the
    Agent had when version history began, whose earlier versions were not kept.
    ``changed_fields`` names the authored fields that differ from the version
    before it, and is present on the version list only.
    """

    model_config = ConfigDict(extra="forbid")

    agent_id: str
    version: int
    operation: Literal["create", "update", "restore", "baseline"]
    restored_from_version: int | None = None
    author_user_id: str | None = None
    created_at: str
    changed_fields: list[str] | None = None


class AgentVersionDetail(AgentVersionRecord):
    """One version with every authored field it stored, by name."""

    definition: dict[str, Any]


class AgentVersionPage(BaseModel):
    """One page of an Agent's versions, newest first.

    ``current_version`` is the Agent's version now. Pass the last version of a
    page as ``before`` to read the next one while ``has_more`` is true.
    """

    model_config = ConfigDict(extra="forbid")

    current_version: int
    versions: list[AgentVersionRecord]
    has_more: bool


class AgentVersionChange(BaseModel):
    """One value that differs between two versions.

    ``path`` leads to the value from the authored field's name, descending into
    objects. ``restorable`` says whether restoring a version writes the field.
    """

    model_config = ConfigDict(extra="forbid")

    path: list[str]
    before: Any = None
    after: Any = None
    restorable: bool


class AgentVersionChanges(BaseModel):
    """What ``version`` holds that ``base_version`` does not.

    ``base_version`` is ``null``, with no changes, when ``version`` is the
    oldest the Agent kept and no base was named.
    """

    model_config = ConfigDict(extra="forbid")

    version: int
    base_version: int | None = None
    changes: list[AgentVersionChange]


class RestoreAgentVersionRequest(BaseModel):
    """The Agent version the caller compared the restored one against."""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)


class AgentListPage(BaseModel):
    """One page of the Agents the caller may see, by name regardless of case.

    ``next_cursor`` is the value to pass back as ``cursor``; it is ``null`` on
    the last page, which ``has_more`` reports independently. ``total`` and
    ``enabled`` count every Agent the caller may see, whatever ``q`` and
    ``status`` narrowed, and come with the first page only.
    """

    model_config = ConfigDict(extra="forbid")

    agents: list[AgentRecord]
    has_more: bool
    next_cursor: str | None = None
    total: int | None = None
    enabled: int | None = None


class AgentAccess(BaseModel):
    """The Agent authorization settings returned by ``_agent_access_view``.

    ``created_by`` is stamped on insert and is absent from documents seeded
    without an owner, so it is the one optional member of the response.
    """

    model_config = ConfigDict(extra="allow")

    created_by: str | None = None
    visibility: Literal["public", "private", "allowlist"]
    admins: list[str]
    allowed_user_ids: list[str]


class AgentFormField(BaseModel):
    """One field of the Agent authoring form, as ``agent_schema`` declares it.

    ``key`` and ``type`` are the two members every entry carries; the optional
    presentation and validation members (``group``, ``required``, ``enum``,
    ``path``, ``complex``, ``advanced``) appear per field. ``item_schema``
    describes the sub-fields of a nested object with this same grammar.
    ``default`` is the value an Agent created without the field has. Two
    fields carry one: ``prepared_capacity``, whose value follows the
    deployment, and ``artifacts_enabled``, which is on.
    """

    model_config = ConfigDict(extra="allow")

    key: str
    type: str
    group: str | None = None
    required: bool | None = None
    enum: list[str] | None = None
    path: str | None = None
    complex: bool | None = None
    advanced: bool | None = None
    default: Any = None
    item_schema: list["AgentFormField"] | None = None


class AgentFormGroup(BaseModel):
    """One form section. ``id`` is the contract; the label is frontend i18n."""

    model_config = ConfigDict(extra="allow")

    id: str


class AgentFormSchema(BaseModel):
    """The editable shape of an Agent, as the console's form editor reads it."""

    model_config = ConfigDict(extra="allow")

    version: int
    groups: list[AgentFormGroup]
    fields: list[AgentFormField]


class AgentRuntimeProfileOption(BaseModel):
    """One RuntimeProfile an Agent author or Assistant owner may choose, without its secrets."""

    model_config = ConfigDict(extra="allow")

    name: str
    display_name: str
    engine_kind: str
    enabled: bool
    #: The products the installed engine serves.
    supported_session_kinds: list[str] = []
    #: The permission modes the engine declares; empty when it has none.
    permission_modes: list[str] = []
    #: The RuntimeProfile's model endpoint provider; null when the
    #: deployment's default serves it.
    endpoint_provider: str | None = None
    #: The engine's declared engine_options field schema (may be empty). The
    #: platform carries the declaration for form rendering and interprets none
    #: of its keys.
    engine_options_schema: list[dict[str, Any]] = []
    #: The engine's extension surface: author MCP transports, whether it loads
    #: Skills, its native package kinds, and whether it sends telemetry.
    extensions: dict[str, Any] = {}


class AgentRuntimeProfileModels(BaseModel):
    """The model ids a RuntimeProfile's gateway offers. Empty when it offers none."""

    model_config = ConfigDict(extra="allow")

    models: list[str]


class StartedAgentConversation(BaseModel):
    """The conversation a caller just created, addressed by ``session_id``."""

    model_config = ConfigDict(extra="allow")

    session_id: str
    agent_id: str
    deployment_name: str | None = None


class AgentPreparedRuntimeStatus(BaseModel):
    """Platform-owned capacity waiting for this Agent's next conversation."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    environment_name: str
    prewarm_enabled: bool
    configured_target: int
    #: Prepared capacity selected by this Environment, independently of Agent enablement.
    target: int
    ready: bool
    #: Prepared units a new conversation can take right now.
    prepared_count: int
    #: When a new conversation last found no prepared unit and started cold.
    last_miss_at: str | None = None
    state: str | None = None
    placement: str | None = None
    runtime_generation: str | None = None
    client_pool_name: str | None = None
    sandbox_id: str | None = None
    prepared_at: str | None = None
    last_error: str | None = None


def _version_parameter(request: Request, name: str) -> int | None:
    """An optional Agent version number given as a query parameter."""

    raw = request.query_params.get(name)
    if raw in (None, ""):
        return None
    try:
        value = int(str(raw).strip())
    except ValueError:
        value = 0
    if value < 1:
        raise APIError(
            code="INVALID_REQUEST",
            message=f"{name} must be a version number",
            status_code=400,
        )
    return value


def register_agent_routes(app: Any) -> None:
    global _registered_on
    if _registered_on == id(app):
        return
    _registered_on = id(app)

    _service = get_agent_service()
    register_prewarm_webhook_routes(app, _service)

    async def _resolve_user(request: Request):
        """Return the identity already verified by the configured provider.

        Agent handlers pass only ``UserContext`` into the service layer. They
        must not read, persist, or forward the browser/IdP bearer token because
        it authenticates the request and is not a managed Agent credential.
        """
        return await get_current_user_context(request)

    @app.post(
        "/api/v1/agents",
        response_model=ApiEnvelope[AgentRecord],
        response_model_exclude_unset=True,
        openapi_extra=request_body(form_schema(AGENT_FIELD_SCHEMA)),
    )
    async def create_agent(request: Request, payload: dict[str, Any] = Body(...)):
        user = await _resolve_user(request)
        result = await _service.create_agent(user, payload)
        return success_response(result)

    @app.get(
        "/api/v1/agents",
        # Two shapes, like GET /api/v1/sessions: `page=1` answers one page
        # (limit, cursor, q, status) for the console's Agent list; without it
        # the answer is every visible Agent with can_start_conversation,
        # for pickers and scripts that want the whole list.
        response_model=ApiEnvelope[AgentListPage] | ApiEnvelope[list[AgentRecord]],
        response_model_exclude_unset=True,
        openapi_extra={
            "parameters": [
                query_parameter(
                    "page",
                    "integer",
                    "Set to 1 for a cursor page; omitted returns all visible Agents.",
                    enum=[1],
                ),
                query_parameter("limit", "integer", "Page size, clamped to 1..100.", default=50),
                query_parameter("cursor", "string", "Opaque next_cursor from the previous page."),
                query_parameter("q", "string", "Case-insensitive Agent search."),
                query_parameter("status", "string", "Agent availability filter.", default="all"),
                query_parameter(
                    "sort",
                    "string",
                    "List order: a column, with a leading '-' for descending. A cursor "
                    "continues only the order it was returned in.",
                    default="name",
                    enum=sorted(AGENT_LIST_SORTS),
                ),
            ]
        },
    )
    async def list_agents(request: Request):
        user = await _resolve_user(request)
        params = request.query_params
        if str(params.get("page") or "").strip() == "1":
            page = await _service.list_agents_page(
                user,
                limit=list_page_limit(params.get("limit")),
                cursor=params.get("cursor"),
                query=str(params.get("q") or ""),
                status=str(params.get("status") or "all").strip() or "all",
                sort=str(params.get("sort") or "name").strip() or "name",
            )
            return success_response(page)
        result = await _service.list_agents(user)
        return success_response(result)

    @app.get(
        "/api/v1/agent-configuration/schema",
        response_model=ApiEnvelope[AgentFormSchema],
        response_model_exclude_unset=True,
    )
    async def get_agent_configuration_schema(request: Request):
        """Agent form structure for any signed-in Agent author."""
        await _resolve_user(request)
        return success_response(get_agent_schema())

    @app.get(
        "/api/v1/agent-configuration/runtime-profiles",
        response_model=ApiEnvelope[list[AgentRuntimeProfileOption]],
        response_model_exclude_unset=True,
        openapi_extra={
            "parameters": [
                query_parameter(
                    "session_kind",
                    "string",
                    "The product being configured: agent_chat for an Agent, "
                    "assistant_chat for an Assistant.",
                    default="agent_chat",
                    enum=sorted(SESSION_KINDS),
                ),
            ]
        },
    )
    async def list_agent_configuration_runtime_profiles(request: Request):
        """Secret-free RuntimeProfile choices for the Agent and Assistant forms."""
        await _resolve_user(request)
        try:
            session_kind = require_session_kind(
                request.query_params.get("session_kind", "agent_chat")
            )
        except ValueError as exc:
            raise APIError(code="INVALID_REQUEST", message=str(exc), status_code=400) from exc
        result = await get_platform_service().list_runtime_profile_options(session_kind)
        return success_response(result)

    @app.get(
        "/api/v1/agent-configuration/runtime-profiles/{name}/models",
        response_model=ApiEnvelope[AgentRuntimeProfileModels],
        response_model_exclude_unset=True,
    )
    async def list_agent_configuration_models(name: str, request: Request):
        """Searchable model ids & rich choices exposed by the RuntimeProfile and user accounts."""
        user = await _resolve_user(request)
        platform = get_platform_service()
        rich = getattr(platform, "list_agent_runtime_profile_model_choices", None)
        if callable(rich):
            payload = await rich(name, user=user)
            return success_response(payload)
        models = await platform.list_agent_runtime_profile_models(name)
        return success_response({"models": models})

    @app.get(
        "/api/v1/agents/{agent_id}",
        response_model=ApiEnvelope[AgentRecord],
        response_model_exclude_unset=True,
    )
    async def get_agent(agent_id: str, request: Request):
        user = await _resolve_user(request)
        result = await _service.get_agent(user, agent_id)
        return success_response(result)

    @app.get(
        "/api/v1/agents/{agent_id}/access",
        response_model=ApiEnvelope[AgentAccess],
        response_model_exclude_unset=True,
    )
    async def get_agent_access(agent_id: str, request: Request):
        user = await _resolve_user(request)
        result = await _service.get_agent_access(user, agent_id)
        return success_response(result)

    @app.get(
        "/api/v1/agents/{agent_id}/prepared-runtime",
        response_model=ApiEnvelope[AgentPreparedRuntimeStatus],
        response_model_exclude_unset=True,
    )
    async def get_agent_prepared_runtime(agent_id: str, request: Request):
        """The platform unit, if any, waiting for this Agent's next Session."""

        user = await _resolve_user(request)
        result = await _service.get_prepared_runtime_status(user, agent_id)
        return success_response(result)

    @app.post(
        "/api/v1/agents/{agent_id}/prepared-runtime/refresh",
        response_model=ApiEnvelope[AgentPreparedRuntimeStatus],
        response_model_exclude_unset=True,
    )
    async def refresh_agent_prepared_runtime(agent_id: str, request: Request):
        user = await _resolve_user(request)
        result = await _service.refresh_prepared_runtime(user, agent_id)
        return success_response(result)

    @app.put(
        "/api/v1/agents/{agent_id}/access",
        response_model=ApiEnvelope[AgentAccess],
        response_model_exclude_unset=True,
    )
    async def set_agent_access(
        agent_id: str,
        request: Request,
        body: SetAgentAccessRequest,
    ):
        user = await _resolve_user(request)
        result = await _service.set_agent_access(
            user,
            agent_id,
            body.model_dump(),
        )
        return success_response(result)

    @app.put(
        "/api/v1/agents/{agent_id}",
        response_model=ApiEnvelope[AgentRecord],
        response_model_exclude_unset=True,
        openapi_extra=request_body(
            {
                **form_schema(AGENT_FIELD_SCHEMA),
                "properties": {
                    **form_schema(AGENT_FIELD_SCHEMA)["properties"],
                    "version": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Current optimistic-concurrency version from the Agent read.",
                    },
                },
            }
        ),
    )
    async def update_agent(agent_id: str, request: Request, payload: dict[str, Any] = Body(...)):
        # This is the Agent authoring path. Its version check prevents one
        # concurrent edit from silently replacing another.
        user = await _resolve_user(request)
        result = await _service.update_agent(user, agent_id, payload)
        return success_response(result)

    @app.get(
        "/api/v1/agents/{agent_id}/versions",
        response_model=ApiEnvelope[AgentVersionPage],
        response_model_exclude_unset=True,
        openapi_extra={
            "parameters": [
                query_parameter(
                    "limit", "integer", "Versions per page.", default=50, minimum=1, maximum=100,
                ),
                query_parameter(
                    "before", "integer", "Read the versions below this one.", minimum=1,
                ),
            ]
        },
    )
    async def list_agent_versions(agent_id: str, request: Request):
        """The Agent's versions, newest first, for a manager of the Agent."""

        user = await _resolve_user(request)
        result = await _service.list_agent_versions(
            user,
            agent_id,
            before=_version_parameter(request, "before"),
            limit=list_page_limit(request.query_params.get("limit")),
        )
        return success_response(result)

    @app.get(
        "/api/v1/agents/{agent_id}/versions/{version}",
        response_model=ApiEnvelope[AgentVersionDetail],
        response_model_exclude_unset=True,
    )
    async def get_agent_version(agent_id: str, version: int, request: Request):
        user = await _resolve_user(request)
        result = await _service.get_agent_version(user, agent_id, version)
        return success_response(result)

    @app.get(
        "/api/v1/agents/{agent_id}/versions/{version}/changes",
        response_model=ApiEnvelope[AgentVersionChanges],
        response_model_exclude_unset=True,
        openapi_extra={
            "parameters": [
                query_parameter(
                    "base", "integer",
                    "The version to compare against; the version before this one when omitted.",
                    minimum=1,
                ),
            ]
        },
    )
    async def get_agent_version_changes(agent_id: str, version: int, request: Request):
        """What a version changed, value by value.

        Naming the Agent's current version as ``base`` shows what restoring
        ``version`` would change.
        """

        user = await _resolve_user(request)
        result = await _service.get_agent_version_changes(
            user, agent_id, version, base=_version_parameter(request, "base")
        )
        return success_response(result)

    @app.post(
        "/api/v1/agents/{agent_id}/versions/{version}/restore",
        response_model=ApiEnvelope[AgentRecord],
        response_model_exclude_unset=True,
    )
    async def restore_agent_version(
        agent_id: str, version: int, request: Request, body: RestoreAgentVersionRequest
    ):
        """Save the Agent with the editable fields ``version`` stored.

        The body names the Agent version the caller compared against; a change
        made since answers ``AGENT_VERSION_CONFLICT`` and writes nothing.
        """

        user = await _resolve_user(request)
        result = await _service.restore_agent_version(
            user, agent_id, version, expected_version=body.version
        )
        return success_response(result)

    @app.post(
        "/api/v1/agents/{agent_id}/wake",
        response_model=ApiEnvelope[AgentRecord],
        response_model_exclude_unset=True,
    )
    async def wake_agent(agent_id: str, request: Request):
        user = await _resolve_user(request)
        result = await _service.wake_agent(user, agent_id)
        return success_response(result)

    @app.post(
        "/api/v1/agents/{agent_id}/hibernate",
        response_model=ApiEnvelope[AgentRecord],
        response_model_exclude_unset=True,
    )
    async def hibernate_agent(agent_id: str, request: Request):
        user = await _resolve_user(request)
        result = await _service.hibernate_agent(user, agent_id)
        return success_response(result)

    @app.delete(
        "/api/v1/agents/{agent_id}",
        response_model=ApiEnvelope[AgentRecord],
        response_model_exclude_unset=True,
    )
    async def delete_agent(agent_id: str, request: Request):
        user = await _resolve_user(request)
        result = await _service.delete_agent(user, agent_id)
        return success_response(result)

    # Reuse the session projection as metadata without rewriting stored rows.
    @app.get(
        "/api/v1/agents/{agent_id}/sessions",
        response_model=ApiEnvelope[list[dict[str, Any]]],
        response_model_exclude_unset=True,
        openapi_extra={
            "parameters": [
                query_parameter(
                    "limit",
                    "integer",
                    "Maximum visible conversations to return, capped at 1000.",
                    default=500,
                )
            ]
        },
        responses={200: {"model": ApiEnvelope[list[SessionRecord]]}},
    )
    async def list_agent_sessions(agent_id: str, request: Request):
        # All conversations under one agent (agent_id-keyed). Requires the caller
        # to manage the agent (server enforces; 403 otherwise).
        user = await _resolve_user(request)
        limit = int(request.query_params.get("limit", "500") or "500")
        result = await get_platform_service().admin_list_agent_sessions(
            user, agent_id, limit=min(limit, 1000)
        )
        return success_response(result)

    @app.post(
        "/api/v1/agents/{agent_id}/conversations",
        response_model=ApiEnvelope[StartedAgentConversation],
        response_model_exclude_unset=True,
    )
    async def start_agent_conversation(
        agent_id: str,
        request: Request,
        body: StartAgentConversationRequest | None = Body(default=None),
        idempotency_key: str | None = Header(
            default=None,
            alias="Idempotency-Key",
            description="Opaque retry key for one conversation-create operation.",
        ),
    ):
        user = await _resolve_user(request)
        key = conversation_idempotency_key(idempotency_key)
        mcp_credentials = (
            {name: item.model_dump() for name, item in body.mcp_credentials.items()}
            if body is not None and body.mcp_credentials is not None
            else None
        )
        kwargs: dict[str, Any] = {}
        if key is not None:
            kwargs["idempotency_key"] = key
        if mcp_credentials is not None:
            kwargs["mcp_credentials"] = mcp_credentials
        if body is not None and body.model_name is not None:
            kwargs["model_name"] = body.model_name
        result = await _service.start_conversation(user, agent_id, **kwargs)
        return success_response(result)
