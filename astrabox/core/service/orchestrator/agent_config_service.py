from __future__ import annotations

from astrabox.seams.skills import SkillDescriptor
from astrabox.core.service.orchestrator.runtime.skill_sources import normalize_skills

import asyncio
import hashlib
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass, replace
from typing import Any

from astrabox.persistence.repository.agent_repository import AgentRepository
from astrabox.persistence.repository.runtime_profile_repository import RuntimeProfileRepository
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.repository.agent_repository import AgentReferenceMissing
from astrabox.persistence.repository.agent_version_repository import AgentVersionRepository
from astrabox.persistence.repository.assistant_catalog_repository import (
    AssistantCatalogRepository,
)
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext, default_org_id
from astrabox.core.model import AgentView
from astrabox.core.service.orchestrator.agent_access import (
    VISIBILITY_PRIVATE,
    agent_admins,
    agent_allowed_user_ids,
    agent_created_by,
    assert_may_author,
    can_manage_agent,
    can_view_agent,
    is_platform_admin,
    normalize_visibility,
    sanitize_access_control_payload,
)
from astrabox.core.service.orchestrator.schema_validation import (
    invalid_request,
    validate_declared_config_bag,
)
from astrabox.core.service.orchestrator.agent.agent_catalog import normalize_catalog_fields
from astrabox.core.service.orchestrator.agent_schema import (
    AGENT_EDITABLE_REQUEST_FIELDS,
    AGENT_FIELD_SCHEMA,
    AGENT_PRIVATE_STORED_FIELDS,
    agent_artifacts_enabled,
    default_prepared_capacity,
    validate_agent_payload,
)
from astrabox.core.service.orchestrator.agent_version_changes import definition_changes
from astrabox.core.service.orchestrator.author_boundary import (
    refuse_reserved_mcp_fields,
    validate_author_declarations,
)
from astrabox.core.service.orchestrator.runtime_profile_schema import (
    normalize_runtime_profile_payload,
    validate_runtime_profile_capacity,
    validate_runtime_profile_payload,
)
from astrabox.core.service.orchestrator.engine.capabilities import (
    SessionKind,
    capabilities_for_engine_kind,
    engine_allowed_for_session_kind,
    unsupported_engine_configuration_inputs,
)
from astrabox.core.service.orchestrator.engine.registry import (
    EngineKindNotRegistered,
)
from astrabox.core.service.orchestrator.engine.extensions import extensions_projection
from astrabox.core.service.orchestrator.agent_extension_service import (
    catalog_selection_in_use,
)
from astrabox.core.service.orchestrator.mcp_assignments import (
    AGENT_MCP_ASSIGNMENTS_FIELD,
    normalize_assignments,
)
from astrabox.core.service.orchestrator.runtime.packages import normalize_packages
from astrabox.core.service.orchestrator.sandbox_names import read_undestroyed
from astrabox.core.service.orchestrator.runtime.mcp_servers import CONNECTOR_PLATFORM_SERVER
from astrabox.seams.extensions import extension_provider_for_name

# What of an Assistant its runtime view is built from (``_resolve_assistant_harness``),
# and so what its revision covers. The rest of the row is bookkeeping or
# presentation: writing it prepares no runtime again.
_ASSISTANT_RUNTIME_FIELDS = (
    "owner_id",
    "org_id",
    "engine_kind",
    "runtime_profile_name",
    "display_name",
    "system",
    "timezone",
    "model_config_override",
    "mcp_servers",
    "skills",
    "packages",
    "engine_options",
    "extension_catalog",
    "mcp_assignments",
    "connector_servers",
    "credential_vault_ids",
    "owner_secrets",
)


def _apply_session_model_override(view: AgentView, session: Mapping[str, Any]) -> AgentView:
    """Apply a session's persisted model choice over its Agent's default model."""
    session_model = str(session.get("model_name") or "").strip()
    if not session_model or session_model == view.model:
        return view
    model_config = {**(view.model_config or {}), "model_name": session_model}
    return replace(view, model=session_model, model_config=model_config)


def _session_has_runtime_reference(session: dict[str, Any]) -> bool:
    return bool(
        str(session.get("sandbox_id") or "").strip()
        or read_undestroyed(session)
        or session.get("state") == "CREATING"
        # Failed or superseded startup may retain scope without a main pointer.
        or session.get("startup_allocation")
        or session.get("retained_startup_allocations")
    )


def _authored_change(existing: dict[str, Any], updates: dict[str, Any]) -> bool:
    """Whether a write changes any of the authored fields it carries.

    An Agent's ``version``, ``updated_at`` and ``updated_by`` move with every
    change to its definition. Saving a form unchanged changes no definition and
    writes nothing.
    """

    return any(existing.get(key) != value for key, value in updates.items())


#: How many times a write that replaces a whole field re-reads after another
#: write moved the Agent's version. Such a write does not depend on what it
#: read, so it may be applied again on top of the newer definition.
_REPLACING_WRITE_ATTEMPTS = 3


def _version_conflict() -> APIError:
    return APIError(
        code="AGENT_VERSION_CONFLICT",
        message="agent was modified concurrently; retry with the latest version",
        status_code=409,
    )


def _version_not_found(version: int) -> APIError:
    return APIError(
        code="AGENT_VERSION_NOT_FOUND",
        message=f"the Agent's history has no version {version}",
        status_code=404,
    )


def _marked_restorable(changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``changes``, each saying whether restoring a version writes its field."""
    return [
        {**change, "restorable": change["path"][0] in AGENT_EDITABLE_REQUEST_FIELDS}
        for change in changes
    ]


def _reference_missing(error: AgentReferenceMissing) -> APIError:
    """The API error for an Agent write naming a record that does not exist."""
    if error.reference == "environment":
        return APIError(
            code="RUNTIME_PROFILE_NOT_FOUND",
            message="environment no longer exists; reload its configuration",
            status_code=404,
        )
    if error.reference == "category":
        return invalid_request("an Agent category this Agent names was deleted; reload the categories")
    return invalid_request(f"the Agent names a {error.reference} that does not exist")


@dataclass(frozen=True)
class AgentConversationAdmission:
    template: AgentView
    definition_version: int
    started_at: float


class AgentConfigService:
    """Store Agent configuration and resolve it into runtime views.

    One ``agents`` collection, keyed by ``agent_id``, holds the model, system
    prompt, extensions, authorization, and selected RuntimeProfile. This service
    creates and updates those records and resolves the in-memory
    :class:`AgentView` consumed by the runtime.

    Resolution merges the agent doc with its named environment: the environment
    contributes the sandbox runtime fields and ``provider_access``, from which
    ``AgentView.model_config`` is synthesized (see the class docstring on
    ``AgentView``). An **assistant** is not an agent — it names an environment and
    carries its own overrides; :meth:`resolve_session_harness` builds its view
    from those.
    """

    def __init__(
        self,
        agent_repo: AgentRepository,
        runtime_profile_repo: RuntimeProfileRepository,
        *,
        assistant_repo: AssistantCatalogRepository | None = None,
        sessions_repo: SessionRepository | None = None,
        spawn_background_task: Callable[..., Any] | None = None,
    ) -> None:
        self._agent_repo = agent_repo
        self._agent_versions = AgentVersionRepository()
        self._runtime_profile_repo = runtime_profile_repo
        self._sessions_repo = sessions_repo or SessionRepository()
        # The runtime-view resolver reads the Assistant catalog directly. An
        # Assistant view combines its RuntimeProfile with its own overrides; using
        # the repository here avoids a service-construction cycle.
        self._assistant_repo = assistant_repo or AssistantCatalogRepository()
        # A bound method of the still-constructing AgentPlatformService facade
        # (same inversion-of-control wiring as DeploymentService's
        # stream_message_events_ds/spawn_background_task pair).
        self._spawn_background_task = spawn_background_task

    # ── Resolution: agent/assistant doc → runtime AgentView ────────────────

    async def resolve_agent_harness(
        self,
        agent_id: str,
        *,
        viewer_user_id: str | None = None,
        viewer_roles: Sequence[str] | None = None,
        require_enabled_runtime_profile: bool = True,
    ) -> AgentView | None:
        """Resolve one Agent's runtime view by ``agent_id``.

        With ``viewer_user_id`` set, an agent the viewer can't see resolves to
        ``None``. Create/start gates translate that result into the literal
        ``TEMPLATE_NOT_ALLOWED`` authorization error code.
        """
        target = str(agent_id or "").strip()
        if not target:
            return None
        item = await self._agent_repo.get_agent(target)
        if item is None:
            return None
        if viewer_user_id is not None and not can_view_agent(
            item, viewer_user_id, viewer_roles or ()
        ):
            return None
        return await self.resolve_agent_definition(
            item, require_enabled_runtime_profile=require_enabled_runtime_profile,
        )

    async def resolve_agent_definition(
        self, item: dict[str, Any], *, require_enabled_runtime_profile: bool = True,
    ) -> AgentView:
        """Build the runtime view from an already loaded Agent definition."""
        return await self._build_agent_view(
            item, {}, require_enabled_runtime_profile=require_enabled_runtime_profile
        )

    async def resolve_session_harness(
        self, session: dict[str, Any], *, require_enabled_runtime_profile: bool = True
    ) -> AgentView | None:
        """Resolve the runtime view for an existing Session.

        A Session resolves its Agent or Assistant by identity, not by a mutable
        display name: an Agent Session carries ``agent_id`` (resolved from the
        ``agents`` collection); an Assistant Session carries an Assistant
        ``workspace_ref`` (resolved from the Assistant's RuntimeProfile and
        overrides). This is the one entry point the session kernel
        (startup / recover / runtime_ensure) calls.
        """
        if not isinstance(session, dict):
            return None
        workspace_ref = session.get("workspace_ref")
        kind = ""
        if isinstance(workspace_ref, dict):
            kind = str(workspace_ref.get("kind") or "").strip()
        assistant_id = ""
        if kind == "assistant":
            assistant_id = str(
                (workspace_ref or {}).get("assistant_id")
                or session.get("owner_id")
                or ""
            ).strip()
        if assistant_id:
            return await self._resolve_assistant_harness(
                assistant_id, require_enabled_runtime_profile=require_enabled_runtime_profile
            )
        agent_id = str(
            (workspace_ref or {}).get("agent_id")
            if isinstance(workspace_ref, dict)
            else ""
        ).strip() or str(session.get("agent_id") or "").strip()
        if not agent_id:
            return None
        view = await self.resolve_agent_harness(
            agent_id, require_enabled_runtime_profile=require_enabled_runtime_profile
        )
        if view is None:
            return None
        # The engine withholds what a channel conversation may not use
        # (runtime.mcp_servers.binding_mcp_server_definitions); the view stays
        # the Agent's, which its runtime generation is computed from.
        return _apply_session_model_override(
            replace(view, session_source_type=session.get("source_type")), session
        )

    async def resolve_bound_session_harness(self, session: dict[str, Any]) -> AgentView | None:
        """Resolve the runtime view a Session's bound sandbox was prepared from.

        Reconnecting to that sandbox launches the engine over what its
        preparation installed there, Plugin checkouts included, so an Agent
        Session resolves the Agent version its capability plan records: the
        editable fields that version stored, with access settings and the
        bindings made through their own endpoints as they are now, the same
        split restoring that version makes. A new sandbox is prepared from the
        latest version instead (:meth:`resolve_session_harness`), as is every
        Assistant Session, which keeps no Agent version.
        """
        if not isinstance(session, dict) or session.get("session_kind") != "agent_chat":
            return await self.resolve_session_harness(session)
        identity = session.get("runtime_identity")
        plan = identity.get("capability_plan") if isinstance(identity, dict) else None
        version = plan.get("agent_version") if isinstance(plan, dict) else None
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise APIError(
                code="CONVERSATION_IDENTITY_REQUIRED",
                message=(
                    "the Session's capability plan names no Agent version, so the "
                    "configuration its sandbox was prepared from is unknown"
                ),
                status_code=409,
            )
        agent_id = str(session.get("agent_id") or "").strip()
        item = await self._agent_repo.get_agent(agent_id) if agent_id else None
        if item is None:
            return None
        if int(item["version"]) != version:
            stored = await self._agent_versions.get(agent_id, version)
            if stored is None:
                raise _version_not_found(version)
            definition = stored["definition"]
            item = {
                **item,
                **{field: definition.get(field) for field in AGENT_EDITABLE_REQUEST_FIELDS},
                "version": version,
            }
        view = await self._build_agent_view(item, {})
        return _apply_session_model_override(
            replace(view, session_source_type=session.get("source_type")), session
        )

    async def _resolve_assistant_harness(
        self, assistant_id: str, *, require_enabled_runtime_profile: bool = True
    ) -> AgentView | None:
        """Build an Assistant Session's runtime view from its layers, RuntimeProfile and own fields.

        The layers above the Assistant (assistant_layers) come first and its
        own fields stack on top; see that module for how each field combines.
        A catalog selection the deployment cannot resolve, on a layer or on the
        Assistant, is treated as in :meth:`_build_agent_view`.
        """
        from astrabox.core.service.orchestrator.assistant.assistant_layers import (
            inherited_layers,
            joined_instructions,
            layers_for_engine,
            merged_engine_options,
            narrowest,
        )

        assistant = await self._assistant_repo.get_assistant(assistant_id)
        if assistant is None:
            return None
        env_name = str(assistant.get("runtime_profile_name") or "").strip()
        env = await self._require_runtime_profile(
            env_name, ref=f"assistant '{assistant_id}'", require_enabled=require_enabled_runtime_profile
        )
        layers = await layers_for_engine(
            await inherited_layers(),
            str(env.get("engine_kind") or "").strip(),
            await self._runtime_profile_repo.list_all(),
        )
        model_override = assistant.get("model_config_override") or {}
        model = (
            str(model_override.get("model_name") or "").strip()
            or narrowest(layers, "model_name")
            or None
        )
        own_mcp_servers = self._normalize_mcp_servers(assistant.get("mcp_servers"))
        assistant_ref = f"assistant '{assistant_id}'"
        refuse_reserved_mcp_fields(own_mcp_servers, owner=assistant_ref)
        # Each record's catalog selection is checked before anything resolves,
        # so a deployment without a catalog refuses the view whole.
        selecting = [
            record
            for label, record in [*layers, (assistant_ref, assistant)]
            if catalog_selection_in_use(
                record, owner=label, admits_work=require_enabled_runtime_profile
            )
        ]
        selecting_sources: dict[int, list[tuple[str, dict[str, Any]]]] = {}
        if selecting:
            resolved_lists = await asyncio.gather(
                *(self._resolve_assigned_mcp_servers(record) for record in selecting)
            )
            selecting_sources = {
                id(record): resolved for record, resolved in zip(selecting, resolved_lists, strict=True)
            }
        sources: list[tuple[str, dict[str, Any]]] = []
        for label, layer in layers:
            layer_servers = self._normalize_mcp_servers(layer.get("mcp_servers")) or {}
            refuse_reserved_mcp_fields(layer_servers, owner=label)
            sources.append((label, layer_servers))
            if id(layer) in selecting_sources:
                sources.extend(selecting_sources[id(layer)])
        mcp_servers = self._merge_mcp_servers(
            [
                *sources,
                ("the Assistant's own MCP servers", own_mcp_servers or {}),
                *selecting_sources.get(id(assistant), []),
                ("its connectors", self._connector_servers(assistant)),
            ],
            ref=assistant_ref,
        ) or None
        records = [layer for _label, layer in layers] + [assistant]
        catalog_skills = normalize_skills([
            skill
            for record in selecting
            for skill in self._normalize_skills(
                (record.get("extension_catalog") if isinstance(record.get("extension_catalog"), dict) else {})
                .get("skills")
            )
        ])
        view = AgentView(
            agent_id=None,
            assistant_id=assistant_id,
            name=str(assistant.get("display_name") or assistant_id),
            model=model,
            model_config=self._synthesize_model_config(model, env),
            system=joined_instructions(layers, assistant.get("system")),
            timezone=str(assistant.get("timezone") or "").strip() or None,
            mcp_servers=mcp_servers,
            skills=normalize_skills(
                [
                    *(skill for record in records for skill in self._normalize_skills(record.get("skills"))),
                    *catalog_skills,
                ]
            ),
            catalog_skills=tuple(catalog_skills),
            packages=[
                package for record in records for package in normalize_packages(record.get("packages"))
            ],
            engine_options=merged_engine_options(layers, assistant.get("engine_options")),
            credential_vault_ids=self._dedupe_strings(
                [
                    vault_id
                    for record in records
                    for vault_id in self._normalize_credential_vault_ids(record.get("credential_vault_ids"))
                ]
            ),
            runtime_profile_name=env_name,
            assistant_revision=self._assistant_revision(assistant, env, layers=layers),
        )
        self._overlay_runtime_profile(view, env)
        if require_enabled_runtime_profile:
            from astrabox.seams.runtime_preparation import resolve_runtime_preparation_plan

            view.runtime_preparation = await resolve_runtime_preparation_plan(view)
        return view

    @staticmethod
    def _assistant_revision(
        assistant: dict[str, Any],
        env: dict[str, Any],
        *,
        layers: list[tuple[str, dict[str, Any]]],
    ) -> str:
        """The identity of what an Assistant's runtime is prepared from.

        The Assistant's fields its runtime view is built from
        (``_ASSISTANT_RUNTIME_FIELDS``), the runtime fields of the layers as
        this Assistant receives them (``assistant_layers.layers_for_engine``),
        and the RuntimeProfile's revision.
        Bookkeeping (the main conversation, the workspace id, the primary mark,
        versions and timestamps) is left out, so writing it prepares nothing
        again. It says only that the definition moved; which change matters to
        the Agent program's profile is the adapter's call when it prepares that
        profile again.
        """

        from astrabox.core.service.orchestrator.assistant.assistant_layers import LAYER_RUNTIME_FIELDS

        definition = {field: assistant.get(field) for field in _ASSISTANT_RUNTIME_FIELDS}
        payload = json.dumps(
            {
                "assistant": definition,
                "layers": [
                    {field: layer.get(field) for field in LAYER_RUNTIME_FIELDS}
                    for _label, layer in layers
                ],
                "runtime_profile_updated_at": str(env.get("updated_at") or ""),
            },
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    async def _build_agent_view(
        self, item: dict[str, Any], env_cache: dict[str, dict[str, Any]],
        *, require_enabled_runtime_profile: bool = True,
    ) -> AgentView:
        """Merge an agent doc with its named environment into an AgentView.

        ``require_enabled_runtime_profile=False`` builds a view that only reads (a
        session page, an admin detail, the idle sweep). Such a view also leaves
        out a catalog selection the deployment cannot resolve, which a view that
        admits work refuses (``catalog_selection_in_use``).

        Raises ``AGENT_MODEL_REQUIRED`` for an Agent that names no model, blank
        included. The resolver fills a configuration without a model from the
        deployment's default (``RuntimeConfigResolver.default_model_name``):
        right for an Assistant, while for an Agent it would run a model nobody
        chose for it.
        """
        agent_ref = f"agent '{item.get('agent_id') or item.get('name')}'"
        env_name = str(item.get("runtime_profile_name") or "").strip()
        if env_name not in env_cache:
            env_cache[env_name] = await self._require_runtime_profile(
                env_name, ref=agent_ref, require_enabled=require_enabled_runtime_profile,
            )
        env = env_cache[env_name]
        display_meta = item.get("display_meta") or {}
        model = str(item.get("model") or "").strip()
        if not model:
            raise APIError(
                code="AGENT_MODEL_REQUIRED",
                message=f"{agent_ref} names no model; set the Agent's model",
                status_code=409,
            )
        extension_catalog = (
            item.get("extension_catalog")
            if isinstance(item.get("extension_catalog"), dict)
            else {}
        )
        own_mcp_servers = self._normalize_mcp_servers(item.get("mcp_servers")) or {}
        # Only a catalog assignment below may carry `provider` or
        # `credential_target_url`. Saving refuses them on the Agent's own
        # servers; this refuses a definition saved before that check.
        refuse_reserved_mcp_fields(own_mcp_servers, owner=agent_ref)
        selecting = catalog_selection_in_use(
            item, owner=agent_ref, admits_work=require_enabled_runtime_profile
        )
        resolved_mcp_servers = self._merge_mcp_servers(
            [
                ("the Agent's own mcp_servers", own_mcp_servers),
                *(await self._resolve_assigned_mcp_servers(item) if selecting else []),
                ("its connectors", self._connector_servers(item)),
            ],
            ref=agent_ref,
        )
        from astrabox.core.service.orchestrator.agent.agent_collaboration import collaboration_access
        from astrabox.core.service.orchestrator.runtime.mcp_servers import AGENTS_PLATFORM_SERVER

        if collaboration_access(item)[0] != "disabled":
            if AGENTS_PLATFORM_SERVER in resolved_mcp_servers:
                raise APIError(
                    code="AGENT_MCP_NAME_CONFLICT", message="The MCP name agents belongs to A2A collaboration",
                    status_code=409,
                )
            resolved_mcp_servers[AGENTS_PLATFORM_SERVER] = {"platform_server": AGENTS_PLATFORM_SERVER}
        catalog_skills = (
            self._normalize_skills(extension_catalog.get("skills")) if selecting else []
        )
        resolved_skills = normalize_skills(
            [
                *self._normalize_skills(item.get("skills")),
                *catalog_skills,
            ]
        )
        view = AgentView(
            agent_id=str(item.get("agent_id") or "").strip() or None,
            name=str(item.get("name") or "").strip(),
            description=item.get("description"),
            model=model,
            model_config=self._synthesize_model_config(model, env),
            system=item.get("system"),
            mcp_servers=resolved_mcp_servers or None,
            artifacts_enabled=agent_artifacts_enabled(item),
            skills=resolved_skills,
            engine_options=item.get("engine_options"),
            default_repo=self._normalize_default_repo(item.get("default_repo")),
            packages=normalize_packages(item.get("packages")),
            catalog_skills=tuple(catalog_skills),
            credential_vault_ids=self._normalize_credential_vault_ids(
                item.get("credential_vault_ids")
            ),
            runtime_profile_name=env_name,
            exposure_mode=str(item.get("exposure_mode") or "").strip() or None,
            model_account_id=str(item.get("model_account_id") or "").strip() or None,
            model_account_owner_id=str(item.get("created_by") or "").strip() or None,
            idle_hibernate_seconds=self._coerce_positive_int(item.get("idle_hibernate_seconds")),
            terminal_panel=bool(item.get("terminal_panel", False)),
            diff_panel=bool(item.get("diff_panel", False)),
            prepared_capacity=int(item.get("prepared_capacity") or 0),
            seats_per_box=int(item.get("_seats_per_box") or 0),
            version=self._coerce_positive_int(item.get("version")),
            display_name=display_meta.get("display_name") or str(item.get("name") or ""),
            icon=display_meta.get("icon"),
            use_cases=self._normalize_use_cases(item.get("use_cases")),
            runtime_generation=(
                str(item.get("_runtime_generation") or "").strip() or None
            ),
            sandbox_generation=(
                str(item.get("_sandbox_generation") or "").strip() or None
            ),
            client_pool_epoch=(
                str(item.get("_client_pool_epoch") or "").strip() or None
            ),
            prewarm_revision=(
                str(item.get("_prewarm_revision") or "").strip() or None
            ),
        )
        self._overlay_runtime_profile(view, env)
        if require_enabled_runtime_profile:
            from astrabox.seams.runtime_preparation import resolve_runtime_preparation_plan

            view.runtime_preparation = await resolve_runtime_preparation_plan(view)
        return view

    def _overlay_runtime_profile(self, view: AgentView, env: dict[str, Any]) -> None:
        """Overlay the environment's sandbox runtime fields onto the view."""
        # RuntimeProfile writes and the built-in seed validate this required field.
        # The read projection carries that established invariant; it is not a
        # second schema validator whose answer can drift from the write path.
        view.engine_kind = str(env["engine_kind"]).strip()
        # Carried as written, empty included: empty means "follow the deployment"
        # and only resolve_runtime_template_name decides what that resolves to.
        # Substituting the environment's own name here would hand the create
        # path a container image called "claude-code".
        view.runtime_template_name = str(
            env.get("runtime_template_name") or ""
        ).strip()
        view.sandbox_backend = self._normalize_sandbox_backend(env.get("sandbox_backend"))
        # Runtime resolvers are the one place that decide what an unset or
        # unknown value means. An overlay that defaulted either field here
        # would be a second answer to that question.
        view.sandbox_tenancy = str(env.get("sandbox_tenancy") or "").strip() or None
        view.sandbox_permission_level = (
            str(env.get("sandbox_permission_level") or "").strip() or None
        )
        view.sandbox_container_engine = (
            str(env.get("sandbox_container_engine") or "").strip() or None
        )
        view.sandbox_cpu = str(env.get("sandbox_cpu") or "").strip() or None
        view.sandbox_memory = str(env.get("sandbox_memory") or "").strip() or None
        networks = env.get("sandbox_networks")
        view.sandbox_networks = list(networks) if isinstance(networks, list) else None
        mounts = env.get("sandbox_mounts")
        view.sandbox_mounts = list(mounts) if isinstance(mounts, list) else None
        networking = env.get("networking")
        view.networking = networking if isinstance(networking, dict) else None
        # One parser decides what a valid tracing document is, and it runs at
        # write time and again at session start.
        tracing = env.get("tracing")
        view.tracing = tracing if isinstance(tracing, dict) else None
        view.endpoint_provider = str(env.get("endpoint_provider") or "").strip() or None
        # Empty stays None rather than becoming the default here: the sweeper is
        # the one place that resolves "the environment does not say" against the
        # deployment's own setting, so an overlay that filled it in would be a
        # second answer to the same question.
        view.idle_action = str(env.get("idle_action") or "").strip().lower() or None
        view.runtime_profile_updated_at = str(env.get("updated_at") or "").strip() or None

    @staticmethod
    def _synthesize_model_config(
        model: str | None, env: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Synthesize the runtime model_config transport dict from the model id +
        the environment's provider_access + its endpoint_provider. This is the
        resolution-boundary insulation: config_resolver / claude_code_runtime /
        hermes consume a ``model_config`` dict, so where its values are stored
        can change without reaching them (``docs/domain-model.md``).
        ``endpoint_provider`` rides in the dict so the model-endpoint override is
        a per-environment single read, with no extra parameter threaded through
        the runtime."""
        provider = env.get("provider_access") if isinstance(env, dict) else None
        provider = provider if isinstance(provider, dict) else {}
        model_config: dict[str, Any] = {}
        if model:
            model_config["model_name"] = model
        base_url = str(provider.get("base_url") or "").strip()
        if base_url:
            model_config["base_url"] = base_url
        api_key = str(provider.get("api_key") or "").strip()
        if api_key:
            model_config["api_key"] = api_key
        secret_name = str(provider.get("api_key_secret_name") or "").strip()
        if secret_name:
            model_config["api_key_secret_name"] = secret_name
        endpoint_provider = str(env.get("endpoint_provider") or "").strip() if isinstance(env, dict) else ""
        if endpoint_provider:
            model_config["endpoint_provider"] = endpoint_provider
        return model_config or None

    async def _require_runtime_profile(
        self, env_name: str, *, ref: str, require_enabled: bool = True
    ) -> dict[str, Any]:
        if not env_name:
            raise APIError(
                code="AGENT_RUNTIME_PROFILE_REQUIRED",
                message=f"{ref} has no runtime_profile_name",
                status_code=500,
            )
        env = await self._runtime_profile_repo.get_with_secrets(env_name)
        if not env:
            raise APIError(
                code="AGENT_RUNTIME_PROFILE_MISSING",
                message=f"{ref} references environment '{env_name}' which is missing",
                status_code=500,
            )
        if require_enabled and env.get("enabled") is False:
            raise APIError(
                code="AGENT_RUNTIME_PROFILE_DISABLED",
                message=f"{ref} references disabled environment '{env_name}'",
                status_code=409,
            )
        return env

    # ── Access-doc reads (raw docs, ownership/visibility intact) ───────────

    async def get_agent_access_doc(self, agent_id: str) -> dict[str, Any] | None:
        """Return the raw agent doc (with created_by/admins/visibility) by id.

        Unlike :meth:`resolve_agent_harness` (a runtime-resolved ``AgentView``
        stripped of access-control fields), this returns the stored document so
        authorization checks can read its ownership/visibility. No viewer filter —
        the caller decides access from the returned fields.
        """
        target = str(agent_id or "").strip()
        if not target:
            return None
        return await self._agent_repo.get_agent(target)

    async def get_agent_access(
        self, user: UserContext, agent_id: str
    ) -> dict[str, Any]:
        """Return Agent authorization settings after the management check."""

        agent = await self._must_manage_agent_access(user, agent_id)
        return self._agent_access_view(agent)

    async def set_agent_access(
        self,
        user: UserContext,
        agent_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Write named access fields through the dedicated policy operation.

        The request replaces the named fields whole, so a write that loses the
        version race to another edit re-reads and applies it again.
        """

        updates = sanitize_access_control_payload(payload)
        for _ in range(_REPLACING_WRITE_ATTEMPTS):
            agent = await self._must_manage_agent_access(user, agent_id)
            if not _authored_change(agent, updates):
                return self._agent_access_view(agent)
            written = await self._agent_repo.update_definition(
                str(agent["agent_id"]),
                expected_version=int(agent["version"]),
                changes=updates,
                updated_by=user.user_id,
            )
            if written is not None:
                return self._agent_access_view(written)
        raise _version_conflict()

    async def _must_manage_agent_access(
        self, user: UserContext, agent_id: str
    ) -> dict[str, Any]:
        target = str(agent_id or "").strip()
        if not target:
            raise APIError(
                code="INVALID_REQUEST",
                message="agent_id is required",
                status_code=400,
            )
        agent = await self._agent_repo.get_agent(target)
        if agent is None or not can_view_agent(
            agent, user.user_id, user.roles
        ):
            raise APIError(
                code="AGENT_NOT_FOUND",
                message="agent not found",
                status_code=404,
            )
        if not can_manage_agent(agent, user.user_id, user.roles):
            raise APIError(
                code="FORBIDDEN",
                message="only an Agent manager may edit access",
                status_code=403,
            )
        return agent

    @staticmethod
    def _agent_access_view(agent: dict[str, Any]) -> dict[str, Any]:
        return {
            "created_by": agent_created_by(agent),
            "visibility": normalize_visibility(agent.get("visibility")),
            "admins": agent_admins(agent),
            "allowed_user_ids": agent_allowed_user_ids(agent),
        }

    async def count_visible_agents(self, user: UserContext | None) -> int:
        """How many Agents ``user`` may see."""
        total, _enabled = await self._agent_repo.count_visible_agents(
            str(getattr(user, "user_id", "") or ""),
            platform_admin=is_platform_admin(getattr(user, "roles", ()) or ()),
        )
        return total

    async def manageable_agent_ids(self, user: UserContext | None) -> list[str]:
        """The ids of the Agents ``user`` may manage."""
        return await self._agent_repo.manageable_agent_ids(
            str(getattr(user, "user_id", "") or ""),
            platform_admin=is_platform_admin(getattr(user, "roles", ()) or ()),
        )

    async def get_runtime_profile(self, name: str) -> dict[str, Any] | None:
        """Return the environment doc by name, credentials masked (None if missing)."""
        target = str(name or "").strip()
        if not target:
            return None
        return await self._runtime_profile_repo.get_any_by_name(target)

    async def list_runtime_profile_models(self, name: str) -> list[str]:
        """The model ids the console can offer for agents on this environment.

        Resolves the environment's ``endpoint_provider`` and asks it to
        enumerate. Providers without an authoritative catalog return ``[]``,
        which enables free-text entry. The blocking provider call runs off the
        event loop.
        """
        import asyncio

        from astrabox.common.utils.settings import load_astrabox_settings
        from astrabox.seams.model import model_endpoint_for_name

        target = str(name or "").strip()
        env = await self._runtime_profile_repo.get_with_secrets(target) if target else None
        if not env:
            return []
        settings = load_astrabox_settings()
        provider_name = (
            str(env.get("endpoint_provider") or "").strip()
            or str(getattr(settings, "model_endpoint_provider", "") or "").strip()
        )
        try:
            provider = model_endpoint_for_name(provider_name)
        except Exception:
            return []
        return await asyncio.to_thread(
            provider.list_models,
            provider_access=env.get("provider_access"),
            settings=settings,
        )

    @staticmethod
    def sanitize_agent_doc(doc: Any | None) -> dict[str, Any]:
        if not doc:
            return {}
        if isinstance(doc, dict):
            clean = dict(doc)
        elif is_dataclass(doc) and not isinstance(doc, type):
            clean = asdict(doc)
        else:
            clean = dict(doc)
        return {
            key: value
            for key, value in clean.items()
            if not str(key).startswith("_") and key not in AGENT_PRIVATE_STORED_FIELDS
        }

    async def list_agent_configs(self, user: UserContext) -> list[dict[str, Any]]:
        # Management console: only agents the user can manage — the deployment's
        # admins, plus each agent's own creator/admins.
        configs = await self._agent_repo.list_manageable_agents(
            user.user_id, platform_admin=is_platform_admin(user.roles)
        )
        return [self.sanitize_agent_doc(c) for c in configs]

    # ── Mutation: create (mint id, version=1) + update (version CAS) ────────

    async def _validate_engine_configuration(
        self,
        *,
        runtime_profile_name: str,
        engine_options: Any,
        configuration_inputs: dict[str, Any],
    ) -> dict[str, Any]:
        """Write-side gate for the Agent's RuntimeProfile and engine inputs.

        The bag's keys mean nothing to the platform; the environment's engine
        declares what it accepts (``EngineExtensions.native_config``)
        and carries accepted values verbatim. Platform configuration fields are
        also checked against the adapter's declared consumers so a saved value
        cannot become an inert knob. Every Agent write checks the RuntimeProfile
        even when those optional inputs are empty: an engine that cannot run
        ``agent_chat`` must be refused before it becomes a broken Agent record.
        """
        bag = engine_options if isinstance(engine_options, dict) else {}
        env_name = str(runtime_profile_name or "").strip()
        if not env_name:
            raise invalid_request(
                "Agent configuration requires runtime_profile_name"
            )
        env = await self._runtime_profile_repo.get_any_by_name(env_name)
        if not isinstance(env, dict):
            raise invalid_request(
                f"Agent environment '{env_name}' does not exist"
            )
        engine_kind = str(env.get("engine_kind") or "").strip()
        if not engine_allowed_for_session_kind(engine_kind, "agent_chat"):
            raise invalid_request(
                f"environment '{env_name}' uses engine '{engine_kind}', which "
                "does not support Agent sessions (session_kind='agent_chat')"
            )
        capabilities = capabilities_for_engine_kind(engine_kind)
        if bag:
            validate_declared_config_bag(
                bag,
                capabilities.extensions.native_config,
                bag_label="engine_options",
                owner_label=f"engine '{engine_kind}'",
            )
        unsupported = unsupported_engine_configuration_inputs(
            engine_kind,
            configuration_inputs,
        )
        if unsupported:
            raise invalid_request(
                f"engine '{engine_kind}' does not consume Agent configuration "
                f"fields: {', '.join(unsupported)}"
            )
        return env

    async def create_agent_config(
        self, user: UserContext, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Create one Agent, mint ``agent_id``, and start ``version`` at 1."""
        from astrabox.common.utils.settings import load_astrabox_settings

        assert_may_author(
            user.roles, admin_only=load_astrabox_settings().authoring_admin_only
        )
        name = str(payload.get("name") or "").strip()
        if not name:
            raise APIError(code="INVALID_REQUEST", message="name is required", status_code=400)
        editable = await normalize_catalog_fields(validate_agent_payload({**payload, "name": name}))
        packages = editable.get("packages")
        if packages is not None:
            editable["packages"] = normalize_packages(packages)
        env = await self._validate_engine_configuration(
            runtime_profile_name=str(editable.get("runtime_profile_name") or ""),
            engine_options=editable.get("engine_options"),
            configuration_inputs={
                "mcp_servers": editable.get("mcp_servers"),
                "skills": editable.get("skills"),
                "packages": editable.get("packages"),
            },
        )
        await validate_author_declarations(
            owner=f"Agent {name!r}",
            networking=env.get("networking"),
            skills=editable.get("skills"),
            packages=editable.get("packages"),
            mcp_servers=editable.get("mcp_servers"),
            default_repo=editable.get("default_repo"),
        )
        if editable.get("prepared_capacity") is None:
            # Written, not assumed on read: the capacity sweep selects Agents
            # whose stored value is positive, so an absent key would stay cold.
            editable["prepared_capacity"] = (
                0
                if self._model_credential_owner(env) != "deployment"
                else default_prepared_capacity(str(env.get("sandbox_backend") or ""))
            )
        self._check_prepared_capacity_owner(int(editable["prepared_capacity"]), environment=env)
        self._check_prepared_capacity_backend(
            int(editable["prepared_capacity"]),
            sandbox_backend=str(env.get("sandbox_backend") or ""),
        )
        await self._check_prepared_capacity_limit(
            int(editable["prepared_capacity"]), agent_id=""
        )
        self._check_terminal_panel_backend(bool(editable.get("terminal_panel")), environment=env)
        self._check_sign_in_terminal(bool(editable.get("terminal_panel")), environment=env)

        agent_id = str(uuid.uuid4())
        doc = {
            "agent_id": agent_id,
            "enabled": True,
            "created_by": user.user_id,
            "org_id": str(getattr(user, "org_id", None) or "").strip() or default_org_id(),
            "updated_by": user.user_id,
            "visibility": VISIBILITY_PRIVATE,
            **editable,
        }
        try:
            stored = await self._agent_repo.create_agent(doc)
        except AgentReferenceMissing as exc:
            raise _reference_missing(exc) from None
        return self.sanitize_agent_doc(stored)

    async def set_agent_connector_servers(
        self, user: UserContext, agent_id: str, servers: dict[str, str]
    ) -> dict[str, Any]:
        """Record the connector hub's server URL for each connector the Agent offers.

        Only the connector service writes this field, with the hub's own URLs.
        A change is a new Agent version, as any change to what its runtime
        resolves is, so prepared runtimes are replaced.
        """

        target = str(agent_id or "").strip()
        existing = await self._agent_repo.get_agent(target)
        if existing is None:
            raise APIError(code="AGENT_NOT_FOUND", message="agent not found", status_code=404)
        if not can_manage_agent(existing, user.user_id, user.roles):
            raise APIError(
                code="FORBIDDEN",
                message="only the creator or an admin may edit this agent",
                status_code=403,
            )
        value = {str(name): str(url) for name, url in servers.items()} or None
        if existing.get("connector_servers") == value:
            return self.sanitize_agent_doc(existing)
        written = await self._agent_repo.update_definition(
            target,
            expected_version=int(existing["version"]),
            changes={"connector_servers": value},
            updated_by=user.user_id,
        )
        if written is None:
            raise _version_conflict()
        return self.sanitize_agent_doc(written)

    async def list_agent_versions(
        self, user: UserContext, agent_id: str, *, before: int | None, limit: int
    ) -> dict[str, Any]:
        """One page of the Agent's versions, newest first, for a manager of it.

        Each version names the authored fields that differ from the version
        before it; the oldest version an Agent kept has none to compare with.
        ``before`` continues after a page's last version.
        """
        agent = await self._must_manage_agent_access(user, agent_id)
        rows = await self._agent_versions.list_for_agent(
            str(agent["agent_id"]), before=before, limit=limit + 1, definitions=True
        )
        versions = []
        for row, older in zip(rows[:limit], [*rows[1:], None]):
            definition = row.pop("definition")
            row["changed_fields"] = (
                sorted({change["path"][0] for change in definition_changes(older["definition"], definition)})
                if older is not None
                else []
            )
            versions.append(row)
        return {
            "current_version": int(agent["version"]),
            "versions": versions,
            "has_more": len(rows) > limit,
        }

    async def get_agent_version(
        self, user: UserContext, agent_id: str, version: int
    ) -> dict[str, Any]:
        """One version of the Agent with the definition it stored."""
        agent = await self._must_manage_agent_access(user, agent_id)
        stored = await self._agent_versions.get(str(agent["agent_id"]), version)
        if stored is None:
            raise _version_not_found(version)
        return stored

    async def get_agent_version_changes(
        self, user: UserContext, agent_id: str, version: int, *, base: int | None
    ) -> dict[str, Any]:
        """What ``version`` changed from ``base``, or from the version before it.

        ``base_version`` is ``None``, with no changes, for the oldest version
        the Agent kept. Each change says whether restoring a version writes it.
        """
        target = await self.get_agent_version(user, agent_id, version)
        if base is None:
            earlier = await self._agent_versions.get_preceding(target["agent_id"], version)
        else:
            earlier = await self._agent_versions.get(target["agent_id"], base)
            if earlier is None:
                raise _version_not_found(base)
        return {
            "version": version,
            "base_version": earlier["version"] if earlier is not None else None,
            "changes": _marked_restorable(
                definition_changes(earlier["definition"], target["definition"])
                if earlier is not None
                else []
            ),
        }

    async def restore_agent_version(
        self, user: UserContext, agent_id: str, version: int, *, expected_version: int
    ) -> dict[str, Any]:
        """Save the Agent with the editable fields ``version`` stored.

        The write is an ordinary Agent update of every field the authoring
        endpoint accepts, so it is validated against the existing RuntimeProfiles,
        categories and limits, applies only while the Agent is at
        ``expected_version``, and becomes a new version naming ``version``.
        Access settings and the bindings made through their own endpoints
        (vaults, catalog selections, connectors) stay as they are.
        """
        stored = await self.get_agent_version(user, agent_id, version)
        definition = stored["definition"]
        return await self.upsert_agent_config(
            user,
            agent_id,
            {
                **{field: definition.get(field) for field in AGENT_EDITABLE_REQUEST_FIELDS},
                "version": expected_version,
            },
            restored_from_version=version,
        )

    async def upsert_agent_config(
        self,
        user: UserContext,
        agent_id: str,
        payload: dict[str, Any],
        *,
        restored_from_version: int | None = None,
    ) -> dict[str, Any]:
        """Update one Agent by id with optimistic concurrency.

        Only the creator or an admin may edit. ``version`` moves with every
        change to the definition; a save that changes nothing writes nothing.
        If the payload supplies a ``version``, it must match the stored version
        (409 on mismatch); either way the write applies only while the Agent is
        still at the version this request read.
        """
        target = str(agent_id or "").strip()
        if not target:
            raise APIError(code="INVALID_REQUEST", message="agent_id is required", status_code=400)

        existing = await self._agent_repo.get_agent(target)
        if existing is None:
            raise APIError(code="AGENT_NOT_FOUND", message="agent not found", status_code=404)
        me = user.user_id
        if not can_manage_agent(existing, me, user.roles):
            raise APIError(
                code="FORBIDDEN",
                message="only the creator or an admin may edit this agent",
                status_code=403,
            )

        # Partial updates omit unchanged required fields; fill them from existing
        # only when absent so explicit blank/null values in payload still fail.
        omitted_required: dict[str, Any] = {}
        for field in AGENT_FIELD_SCHEMA:
            if not field.get("required") or field.get("path"):
                continue
            key = str(field["key"])
            if key not in payload:
                omitted_required[key] = existing.get(key)
        validated = validate_agent_payload(
            {**omitted_required, **payload}, allow_version=True
        )
        for key in omitted_required:
            validated.pop(key, None)
        updates = await normalize_catalog_fields(validated)
        name = str(updates.get("name") or existing.get("name") or "").strip()
        # The effective (environment, bag) pair after this update must satisfy
        # the engine's declaration: an environment switch alone can pair the
        # stored bag with an engine that declares none of its keys.
        effective_environment = str(
            updates.get("runtime_profile_name")
            or existing.get("runtime_profile_name")
            or ""
        )
        effective_bag = (
            updates["engine_options"]
            if "engine_options" in updates
            else existing.get("engine_options")
        )
        if "packages" in updates:
            updates["packages"] = normalize_packages(
                updates["packages"]
            )
        effective = {
            field: updates[field] if field in updates else existing.get(field)
            for field in ("mcp_servers", "skills", "packages", "default_repo")
        }
        env = await self._validate_engine_configuration(
            runtime_profile_name=effective_environment,
            engine_options=effective_bag,
            configuration_inputs={
                field: effective[field]
                for field in ("mcp_servers", "skills", "packages")
            },
        )
        if "prepared_capacity" in updates or "runtime_profile_name" in updates:
            self._check_prepared_capacity_owner(
                int(
                    updates["prepared_capacity"]
                    if "prepared_capacity" in updates
                    else existing.get("prepared_capacity") or 0
                ),
                environment=env,
            )
            self._check_prepared_capacity_backend(
                int(
                    updates["prepared_capacity"]
                    if "prepared_capacity" in updates
                    else existing.get("prepared_capacity") or 0
                ),
                sandbox_backend=str(env.get("sandbox_backend") or ""),
            )
        if "prepared_capacity" in updates:
            await self._check_prepared_capacity_limit(
                int(updates["prepared_capacity"]), agent_id=target
            )
        if "terminal_panel" in updates or "runtime_profile_name" in updates:
            effective_terminal_panel = bool(
                updates["terminal_panel"]
                if "terminal_panel" in updates
                else existing.get("terminal_panel")
            )
            self._check_terminal_panel_backend(effective_terminal_panel, environment=env)
            self._check_sign_in_terminal(effective_terminal_panel, environment=env)
        # The whole effective definition, not only the changed fields: moving
        # an Agent to a stricter RuntimeProfile must meet that RuntimeProfile too.
        await validate_author_declarations(
            owner=f"Agent {name!r}",
            networking=env.get("networking"),
            skills=effective["skills"],
            packages=effective["packages"],
            mcp_servers=effective["mcp_servers"],
            default_repo=effective["default_repo"],
        )
        stored_version = self._coerce_positive_int(existing.get("version")) or 1
        supplied_version = payload.get("version")
        if supplied_version is not None:
            try:
                supplied_int = int(supplied_version)
            except (TypeError, ValueError):
                supplied_int = -1
            if supplied_int != stored_version:
                raise APIError(
                    code="AGENT_VERSION_CONFLICT",
                    message=(
                        f"agent version mismatch: supplied {supplied_version}, "
                        f"stored {stored_version}"
                    ),
                    status_code=409,
                )

        if not _authored_change(existing, updates):
            return self.sanitize_agent_doc(existing)
        try:
            written = await self._agent_repo.update_definition(
                target,
                expected_version=stored_version,
                changes=updates,
                updated_by=me,
                restored_from_version=restored_from_version,
            )
        except AgentReferenceMissing as exc:
            raise _reference_missing(exc) from None
        if written is None:
            # A concurrent writer moved the version between the read and this
            # write, so nothing here was written, a name or a category no less
            # than a runtime field.
            raise _version_conflict()
        return self.sanitize_agent_doc(written)

    @staticmethod
    def _model_credential_owner(environment: Mapping[str, Any]) -> str:
        """Whose credential the RuntimeProfile's model endpoint spends (``credential_owner``)."""
        from astrabox.seams.model import model_endpoint_for_name

        name = str(environment.get("endpoint_provider") or "").strip()
        return model_endpoint_for_name(name).credential_owner if name else "deployment"

    @classmethod
    def _check_prepared_capacity_owner(
        cls, capacity: int, *, environment: Mapping[str, Any]
    ) -> None:
        """Refuse prepared capacity where the model credential is not the deployment's.

        A box prepared before a conversation claims it has no owner whose
        account its model requests could spend. Where the runtime signs in
        inside its box there is no credential at all, and a prepared box is
        claimed by re-pointing a deployment credential it holds.
        """
        if capacity <= 0:
            return
        owner = cls._model_credential_owner(environment)
        provider = environment.get("endpoint_provider")
        if owner == "session_owner":
            raise invalid_request(
                "prepared_capacity must be 0 on a RuntimeProfile whose model endpoint "
                f"({provider!r}) is paid by each conversation's owner: "
                "a box prepared before a conversation exists has no owner"
            )
        if owner == "sandbox":
            raise invalid_request(
                "prepared_capacity must be 0 on a RuntimeProfile whose model endpoint "
                f"({provider!r}) has the runtime sign in inside each conversation's sandbox: "
                "a prepared box is claimed by re-pointing a deployment model credential, "
                "and this endpoint has none"
            )

    @classmethod
    def _check_sign_in_terminal(cls, terminal_panel: bool, *, environment: Mapping[str, Any]) -> None:
        """Refuse an Agent without a terminal where its users sign in from the terminal.

        On a RuntimeProfile whose runtime signs in inside the sandbox
        (``credential_owner`` ``sandbox``) each conversation's user signs in
        from the conversation's terminal, and without the panel they cannot.
        """
        if terminal_panel or cls._model_credential_owner(environment) != "sandbox":
            return
        raise invalid_request(
            "terminal_panel must be true on a RuntimeProfile whose model endpoint "
            f"({environment.get('endpoint_provider')!r}) has the runtime sign in inside each "
            "conversation's sandbox: its users sign in from the conversation's terminal"
        )

    @staticmethod
    def _check_prepared_capacity_backend(capacity: int, *, sandbox_backend: str) -> None:
        """Check pool support when this Environment uses prepared capacity.

        A cold-only target can edit shared authored capacity without requiring
        pool credentials. A target that uses that capacity validates its own
        backend again when it builds the pool plan.
        """
        from astrabox.config.settings import get_settings

        if capacity <= 0 or not get_settings().agent_prewarm_enabled:
            return
        from astrabox.seams.sandbox import sandbox_for_name, unsupported_sandbox_feature

        provider = sandbox_for_name(sandbox_backend)
        refusal = unsupported_sandbox_feature(
            provider, feature="prepared capacity", flags=("supports_client_pool",)
        )
        if refusal is None:
            readiness = provider.client_pool_readiness()
            if readiness.available:
                return
            refusal = (
                f"sandbox backend {provider.name!r} cannot run its client pool in "
                f"this deployment: {readiness.detail}"
            )
        raise APIError(
            code="AGENT_PREWARM_UNSUPPORTED",
            message=f"{refusal}; set prepared_capacity to 0",
            status_code=409,
        )

    @staticmethod
    def _check_terminal_panel_backend(
        terminal_panel: bool, *, environment: dict[str, Any]
    ) -> None:
        """Refuse a terminal panel where a conversation's own box cannot keep its shell.

        The terminal of a conversation with its own box is one of the box's
        long-lived processes, which the next command attaches to again; under
        shared tenancy it is an isolated session instead, which the
        RuntimeProfile's own check already requires. Checked when the panel is
        turned on or the Agent moves to another RuntimeProfile.
        """

        if not terminal_panel:
            return
        from astrabox.seams.sandbox import (
            SANDBOX_TENANCY_CONVERSATION,
            sandbox_for_name,
            unsupported_sandbox_feature,
        )

        tenancy = str(
            environment.get("sandbox_tenancy") or SANDBOX_TENANCY_CONVERSATION
        ).strip().lower()
        if tenancy != SANDBOX_TENANCY_CONVERSATION:
            return
        refusal = unsupported_sandbox_feature(
            sandbox_for_name(str(environment.get("sandbox_backend") or "")),
            feature="the terminal panel of a conversation with its own box",
            flags=("supports_process_sessions",),
        )
        if refusal is None:
            return
        raise APIError(
            code="INVALID_REQUEST",
            message=f"{refusal}; set terminal_panel to false",
            status_code=400,
        )

    async def _check_prepared_capacity_limit(self, capacity: int, *, agent_id: str) -> None:
        """Refuse a capacity that would lift the deployment's sum over its ceiling."""

        from astrabox.common.utils.settings import load_astrabox_settings

        limit = int(load_astrabox_settings().prepared_capacity_limit)
        if not limit or capacity == 0:
            return
        others = await self._agent_repo.total_prepared_capacity(excluding_agent_id=agent_id)
        if others + capacity > limit:
            raise APIError(
                code="PREPARED_CAPACITY_LIMIT_EXCEEDED",
                message=(
                    f"prepared_capacity {capacity} would raise this deployment's total "
                    f"to {others + capacity}, above ASTRABOX_PREPARED_CAPACITY_LIMIT={limit}; "
                    f"other Agents hold {others}"
                ),
                status_code=409,
            )

    # ── RuntimeProfile config (carries provider_access; credentials are write-only) ──

    async def list_runtime_profile_configs(self, user: UserContext) -> list[dict[str, Any]]:
        # The repository masks every stored credential, so these documents
        # never carry a credential's value to the client.
        return [
            self._runtime_profile_with_engine_capabilities(config)
            for config in await self._runtime_profile_repo.list_all()
        ]

    async def count_runtime_profile_configs(self) -> int:
        return await self._runtime_profile_repo.count_all()

    @staticmethod
    def _runtime_profile_with_engine_capabilities(
        environment: dict[str, Any],
    ) -> dict[str, Any]:
        """Attach installed-engine facts without exposing engine internals.

        Stored runtime_profiles survive plugin removal, so the admin catalogue
        must still render them.  ``engine_available=False`` explains why one
        cannot currently be selected; it never silently turns that environment
        into a Claude environment.
        """

        rendered = dict(environment)
        engine_kind = str(rendered.get("engine_kind") or "").strip()
        try:
            capabilities = capabilities_for_engine_kind(engine_kind)
        except EngineKindNotRegistered:
            rendered["engine_available"] = False
            rendered["supported_session_kinds"] = []
            rendered["permission_modes"] = []
            return rendered
        rendered["engine_available"] = True
        rendered["supported_session_kinds"] = sorted(
            capabilities.supported_session_kinds
        )
        # The modes a form may offer for this RuntimeProfile's program, in the
        # program's own vocabulary; empty means the program has none to choose.
        rendered["permission_modes"] = list(capabilities.permission_modes)
        # What the program lets an Agent or Assistant add to it, so a form
        # renders only the extension fields this RuntimeProfile's program reads.
        rendered["engine_options_schema"] = [
            dict(field) for field in capabilities.extensions.native_config
        ]
        rendered["extensions"] = extensions_projection(capabilities.extensions)
        return rendered

    async def list_runtime_profile_options(
        self, session_kind: SessionKind
    ) -> list[dict[str, Any]]:
        """Return the small, secret-free RuntimeProfile catalog a product form needs.

        Agent authors and Assistant owners need to choose a runnable
        RuntimeProfile, but they must not receive the administrator's complete
        RuntimeProfile documents (network policy, provider settings, and
        write-only credential metadata).  Keep this projection deliberately
        narrow and exclude disabled runtime_profiles and those whose installed
        engine does not declare ``session_kind``.
        """
        configs = await self._runtime_profile_repo.list_all()
        options: list[dict[str, Any]] = []
        for config in configs:
            if not isinstance(config, dict) or config.get("enabled") is False:
                continue
            engine_kind = str(config.get("engine_kind") or "").strip()
            if not engine_allowed_for_session_kind(engine_kind, session_kind):
                continue
            name = str(config.get("name") or "").strip()
            if not name:
                continue
            capabilities = capabilities_for_engine_kind(engine_kind)
            options.append(
                {
                    "name": name,
                    "display_name": str(config.get("display_name") or "").strip() or name,
                    "engine_kind": engine_kind,
                    "enabled": True,
                    "engine_available": True,
                    "supported_session_kinds": sorted(capabilities.supported_session_kinds),
                    # The modes the form may offer, in the program's own
                    # vocabulary; empty means the program has none to choose.
                    "permission_modes": list(capabilities.permission_modes),
                    # The model endpoint provider, so the form asks for what
                    # it needs: a ChatGPT plan one spends a linked account.
                    # None when the deployment's default serves the profile.
                    "endpoint_provider": str(config.get("endpoint_provider") or "").strip()
                    or None,
                    # The engine's declared engine_options shape, carried so
                    # the Agent form can render the bag's fields for the
                    # chosen environment. Empty means the engine takes no bag
                    # and the form shows no group.
                    "engine_options_schema": [
                        dict(field) for field in capabilities.extensions.native_config
                    ],
                    # What else the engine accepts, so the form shows only
                    # the extension fields this RuntimeProfile's engine reads.
                    "extensions": extensions_projection(capabilities.extensions),
                }
            )
        return sorted(options, key=lambda item: (str(item["display_name"]).lower(), item["name"]))

    async def list_agent_runtime_profile_models(self, name: str) -> list[str]:
        """List models only for a RuntimeProfile offered by the Agent form."""
        target = str(name or "").strip()
        environment = await self.get_runtime_profile(target)
        if (
            not environment
            or environment.get("enabled") is False
            or not engine_allowed_for_session_kind(
                str(environment.get("engine_kind") or "").strip(),
                "agent_chat",
            )
        ):
            return []
        return await self.list_runtime_profile_models(target)

    async def list_agent_runtime_profile_model_choices(
        self,
        name: str,
        *,
        user: UserContext | None = None,
    ) -> dict[str, Any]:
        """List rich model choices (hosted gateway + user's active BYOK) and default_model."""
        from astrabox.common.utils.settings import load_astrabox_settings
        from astrabox.core.service.model_accounts.byok import litellm_byok_server_config
        from astrabox.core.service.model_accounts.service import (
            VENDOR_ANTHROPIC_API_KEY,
            VENDOR_CHATGPT_PLAN,
            get_model_account_service,
        )
        from astrabox.core.service.orchestrator.runtime.config_resolver import (
            RuntimeConfigResolver,
        )

        target = str(name or "").strip()
        environment = await self.get_runtime_profile(target)
        if (
            not environment
            or environment.get("enabled") is False
            or not engine_allowed_for_session_kind(
                str(environment.get("engine_kind") or "").strip(),
                "agent_chat",
            )
        ):
            return {"models": [], "choices": [], "default_model": None}

        settings = load_astrabox_settings()
        endpoint_provider = (
            str(environment.get("endpoint_provider") or "").strip()
            or str(getattr(settings, "model_endpoint_provider", "") or "").strip()
        )
        engine_kind = str(environment.get("engine_kind") or "").strip().lower() or None

        choices: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        gateway_ids = await self.list_runtime_profile_models(target)
        for mid in gateway_ids:
            clean = str(mid or "").strip()
            if clean and clean not in seen_ids:
                seen_ids.add(clean)
                choices.append({"id": clean, "display_name": clean, "source": "hosted"})

        if user is not None and endpoint_provider not in (
            VENDOR_CHATGPT_PLAN,
            VENDOR_ANTHROPIC_API_KEY,
        ):
            gateway_configured = litellm_byok_server_config() is not None
            try:
                byok_rows = await get_model_account_service().list_byok_session_models(
                    user,
                    use_gateway_alias=gateway_configured,
                    engine_kind=None if gateway_configured else engine_kind,
                )
            except Exception:  # noqa: BLE001 - degraded BYOK lookup still serves hosted models
                byok_rows = []
            for row in byok_rows:
                rid = str(row.get("id") or "").strip()
                if not rid or rid in seen_ids:
                    continue
                seen_ids.add(rid)
                choices.append(
                    {
                        "id": rid,
                        "display_name": str(row.get("display_name") or rid).strip(),
                        "source": "byok",
                    }
                )

        if (
            user is not None
            and engine_kind == "codex"
            and endpoint_provider not in (VENDOR_CHATGPT_PLAN, VENDOR_ANTHROPIC_API_KEY)
        ):
            try:
                chatgpt_rows = await get_model_account_service().list_chatgpt_session_models(user)
            except Exception:  # noqa: BLE001 - degraded ChatGPT lookup still serves hosted + BYOK
                chatgpt_rows = []
            for row in chatgpt_rows:
                rid = str(row.get("id") or "").strip()
                if not rid or rid in seen_ids:
                    continue
                seen_ids.add(rid)
                choices.append(
                    {
                        "id": rid,
                        "display_name": str(row.get("display_name") or rid).strip(),
                        "source": "chatgpt_plan",
                    }
                )

        if (
            user is not None
            and engine_kind == "claude_code"
            and endpoint_provider not in (VENDOR_CHATGPT_PLAN, VENDOR_ANTHROPIC_API_KEY)
        ):
            try:
                anthropic_rows = await get_model_account_service().list_anthropic_session_models(user)
            except Exception:  # noqa: BLE001 - degraded Anthropic lookup still serves hosted + BYOK
                anthropic_rows = []
            for row in anthropic_rows:
                rid = str(row.get("id") or "").strip()
                if not rid or rid in seen_ids:
                    continue
                seen_ids.add(rid)
                choices.append(
                    {
                        "id": rid,
                        "display_name": str(row.get("display_name") or rid).strip(),
                        "source": "anthropic_api_key",
                    }
                )

        ids = [item["id"] for item in choices]
        configured_default = RuntimeConfigResolver(settings).default_model_name()
        default_model = (
            configured_default
            if configured_default and configured_default in seen_ids
            else (ids[0] if ids else None)
        )
        return {"models": ids, "choices": choices, "default_model": default_model}

    async def upsert_runtime_profile_config(
        self,
        user: UserContext,
        name: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if not name:
            raise APIError(
                code="INVALID_REQUEST",
                message="environment name is required",
                status_code=400,
            )

        # Persist a concrete idle_action before validation because sandbox
        # cleanup reads this field directly from the stored RuntimeProfile.
        payload = normalize_runtime_profile_payload(payload)
        # Schema validation (types / required / enum / no undeclared fields);
        # does not rewrite the payload.
        validate_runtime_profile_payload({**payload, "name": name})
        await validate_runtime_profile_capacity(payload)
        # The request is the whole RuntimeProfile: a field it leaves out is
        # cleared, and a credential sent back masked keeps the stored one.
        return await self._runtime_profile_repo.put(
            name,
            {key: value for key, value in payload.items() if key != "name"},
            updated_by=user.user_id,
        )

    async def delete_runtime_profile_config(
        self, user: UserContext, name: str,
    ) -> dict[str, Any]:
        """Remove an unreferenced preset through the administrator HTTP surface.

        The RuntimeProfile row stays locked from the reference check to the
        delete (``RuntimeProfileRepository.delete_after_reference_check``), and
        every owner that names a RuntimeProfile does so through a foreign key, so
        a binding either commits before the check reads or waits for the delete.
        """
        target = str(name or "").strip()
        if not target:
            raise invalid_request("environment name is required")

        async def check_references(connection: Any) -> None:
            agents = await self._agent_repo.list_agents_by_runtime_profile(target, conn=connection)
            deleted_agent_ids = [
                str(agent["agent_id"]) for agent in agents if agent.get("state") == "DELETED"
            ]
            sessions = await self._sessions_repo.list_agent_runtime_references(
                deleted_agent_ids, connection=connection,
            )
            agents_with_session_runtime = {
                str(session["agent_id"]) for session in sessions
                if _session_has_runtime_reference(session)
            }
            agents = [
                agent for agent in agents
                if agent.get("state") != "DELETED"
                # A claimed manifest may survive Agent deletion while its
                # Session publishes ownership; pools may still be retiring.
                or agent["holds_compute"]
                or str(agent["agent_id"]) in agents_with_session_runtime
            ]
            # A deleted Assistant holds no workspace (its deletion removes it), so
            # the compute it can still own is in the conversations it left.
            assistants = await self._assistant_repo.list_assistants_by_runtime_profile(
                target, connection=connection,
            )
            deleted_assistant_ids = [
                str(assistant["assistant_id"]) for assistant in assistants if assistant.get("deleted") is True
            ]
            assistant_sessions = await self._sessions_repo.list_assistant_runtime_references(
                deleted_assistant_ids, connection=connection,
            )
            assistants_with_runtime = {
                str(session["assistant_id"]) for session in assistant_sessions
                if _session_has_runtime_reference(session)
            }
            assistants = [
                assistant for assistant in assistants
                if assistant.get("deleted") is not True
                or str(assistant["assistant_id"]) in assistants_with_runtime
            ]
            holders = [
                {
                    "target_type": "agent",
                    "target_id": str(agent["agent_id"]),
                    "target_name": str(
                        (agent.get("display_meta") or {}).get("display_name")
                        or agent.get("name") or agent["agent_id"]
                    ),
                }
                for agent in agents
            ]
            holders.extend(
                {
                    "target_type": "assistant",
                    "target_id": str(assistant["assistant_id"]),
                    "target_name": str(assistant.get("display_name") or assistant["assistant_id"]),
                }
                for assistant in assistants
            )
            from astrabox.persistence.repository.assistant_defaults_repository import (
                AssistantDefaultsRepository,
            )

            holders.extend(
                {
                    "target_type": "assistant_defaults",
                    "target_id": str(layer["scope"]),
                    "target_name": "Assistant defaults",
                }
                for layer in await AssistantDefaultsRepository().list_by_runtime_profile(
                    target, connection=connection,
                )
            )
            if holders:
                shown = ", ".join(
                    f"{holder['target_type']} '{holder['target_name']}'" for holder in holders[:5]
                )
                suffix = f", and {len(holders) - 5} more" if len(holders) > 5 else ""
                raise APIError(
                    code="RUNTIME_PROFILE_IN_USE",
                    message=(
                        f"RuntimeProfile is still used by {shown}{suffix}. "
                        "Move or delete these Agents and Assistants, point the Assistant "
                        "defaults elsewhere, and finish any pending sandbox cleanup, before "
                        "deleting the RuntimeProfile."
                    ),
                    status_code=409,
                    data={"holders": holders},
                )

        await self._runtime_profile_repo.delete_after_reference_check(target, check_references)
        return {"name": target, "deleted": True}

    # ── Normalizers ────────────────────────────────────────────────────────

    @staticmethod
    def _normalize_mcp_servers(raw: Any) -> dict[str, Any] | None:
        """The stored mcp_servers is a name-keyed map of server defs. Accept a
        bare map, or the ``{"mcp_servers": {...}}`` wrapper an assistant override
        may nest them under, and return the flat name→def map."""
        if not isinstance(raw, dict):
            return None
        inner = raw.get("mcp_servers") if isinstance(raw.get("mcp_servers"), dict) else raw
        servers = {
            str(name).strip(): cfg
            for name, cfg in inner.items()
            if str(name).strip()
        }
        return servers or None

    async def _resolve_assigned_mcp_servers(
        self, item: dict[str, Any]
    ) -> list[tuple[str, dict[str, Any]]]:
        """Resolve the Agent's assignments, one labelled map per provider.

        Every catalog is reached through the extension seam, including the one
        AstraBox stores itself, so a deployment's own MCP registry resolves by
        the same path as the bundled ones. Only the providers this Agent is
        actually assigned from are contacted.
        """
        assignments = normalize_assignments(item.get(AGENT_MCP_ASSIGNMENTS_FIELD))
        if not assignments:
            return []
        org_id = str(item.get("org_id") or "").strip() or default_org_id()
        by_provider: dict[str, list[str]] = {}
        for provider_name, item_id in assignments:
            by_provider.setdefault(provider_name, []).append(item_id)

        providers: list[tuple[str, Any, list[str]]] = []
        for provider_name, item_ids in by_provider.items():
            try:
                provider = extension_provider_for_name(provider_name)
            except RuntimeError as exc:
                # The Agent names a catalog this deployment does not have.
                # Starting without those servers would run the Agent with fewer
                # tools than it is configured for and no indication why.
                raise APIError(
                    code="AGENT_EXTENSION_PROVIDER_MISSING",
                    message=(
                        f"agent '{item.get('agent_id') or item.get('name')}' is "
                        f"assigned MCP servers from '{provider_name}', which is "
                        "not registered in this deployment"
                    ),
                    status_code=500,
                ) from exc
            providers.append((provider_name, provider, item_ids))

        batches = await asyncio.gather(
            *(provider.resolve_mcp_servers(org_id=org_id, item_ids=item_ids) for _n, provider, item_ids in providers)
        )
        resolved: list[tuple[str, dict[str, Any]]] = []
        for (provider_name, _provider, _item_ids), batch in zip(providers, batches, strict=True):
            servers: dict[str, Any] = {}
            for server in batch:
                config: dict[str, Any] = {
                    # Which catalog resolved this entry. The runtime asks that
                    # provider — and only that one — for the credential its
                    # gateway needs, so a deployment running one provider never
                    # has to have another one configured.
                    "provider": provider_name,
                    "type": server.transport,
                    "url": server.url,
                }
                if server.credential_target_url is not None:
                    config["credential_target_url"] = server.credential_target_url
                if server.headers:
                    config["headers"] = dict(server.headers)
                servers[server.name] = config
            if servers:
                resolved.append((f"the '{provider_name}' catalog", servers))
        return resolved

    @staticmethod
    def _connector_servers(record: dict[str, Any]) -> dict[str, Any]:
        """The connectors an Agent or Assistant offers, as platform MCP servers.

        The connector service records each connector's virtual server in the
        hub; the platform's MCP route relays to it as the Session's person.
        """

        return {
            str(connector_id): {"platform_server": CONNECTOR_PLATFORM_SERVER, "hub_server": str(server_id)}
            for connector_id, server_id in (record.get("connector_servers") or {}).items()
        }

    @staticmethod
    def _merge_mcp_servers(
        sources: list[tuple[str, dict[str, Any]]], *, ref: str
    ) -> dict[str, Any]:
        """Fold labelled server maps into one, refusing a name claimed twice.

        A tool call names one server, so two sources offering the same name is
        not a precedence question — it is a configuration the runtime cannot
        carry out. Picking a winner here would hand the Agent a different tool
        than the assignment says, visible only as wrong results inside a
        conversation.
        """
        resolved: dict[str, Any] = {}
        claimed_by: dict[str, str] = {}
        for label, servers in sources:
            for name, config in servers.items():
                if name in resolved:
                    raise APIError(
                        code="AGENT_MCP_NAME_CONFLICT",
                        message=(
                            f"{ref} resolves two MCP servers named '{name}': one "
                            f"from {claimed_by[name]}, one from {label}. Rename or "
                            "unassign one of them."
                        ),
                        status_code=500,
                    )
                resolved[name] = config
                claimed_by[name] = label
        return resolved

    @staticmethod
    def _coerce_positive_int(raw: Any) -> int | None:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    @staticmethod
    def _normalize_sandbox_backend(raw: Any) -> str | None:
        value = str(raw or "").strip().lower()
        return value or None

    @staticmethod
    def _normalize_use_cases(raw: Any) -> list[str]:
        if isinstance(raw, list):
            return [str(s).strip().lower() for s in raw if str(s).strip()]
        if isinstance(raw, str) and raw.strip():
            return [raw.strip().lower()]
        return []

    @staticmethod
    def _normalize_skills(raw: Any) -> list[SkillDescriptor]:
        return normalize_skills(raw)

    @staticmethod
    def _dedupe_strings(raw: list[str]) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for value in raw:
            item = str(value or "").strip()
            if not item or item in seen:
                continue
            seen.add(item)
            result.append(item)
        return result

    @staticmethod
    def _normalize_credential_vault_ids(raw: Any) -> list[str]:
        if not isinstance(raw, list):
            return []
        result: list[str] = []
        seen: set[str] = set()
        for value in raw:
            vault_id = str(value or "").strip()
            if not vault_id or vault_id in seen:
                continue
            seen.add(vault_id)
            result.append(vault_id)
        return result

    @staticmethod
    def _normalize_default_repo(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        url = str(raw.get("url") or "").strip()
        if not url:
            return None
        protocol = str(raw.get("protocol") or "ssh").strip().lower()
        secret_name = str(raw.get("deploy_key_secret_name") or "").strip()
        normalized: dict[str, Any] = {
            "url": url,
            "protocol": protocol,
            "deploy_key_secret_name": secret_name,
        }
        branch = str(raw.get("branch") or "").strip()
        if branch:
            normalized["branch"] = branch
        depth = raw.get("depth")
        if isinstance(depth, int) and depth > 0:
            normalized["depth"] = depth
        return normalized
