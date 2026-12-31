"""Assistant catalog service - CRUD + conversation startup.

An assistant is a single-owner, long-lived personal workspace: the owner's many
conversation sessions share one active runtime at a time. ``owner_id`` is the runtime
authorization boundary — every catalog and workspace operation requires the
caller to be the owner, and there is no cross-user sharing. The workspace row
is keyed by assistant definition and owns the current sandbox pointer plus the
durable profile carried between sandboxes; workspace wake is the provisioning
path.

An Assistant needs an engine that declares ``assistant_chat`` support.  Hermes
is the product default, but a third-party resident engine can implement the
same product without a core-code allowlist.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from astrabox.persistence.repository.assistant_catalog_repository import (
    LIST_STATUSES,
    AssistantCatalogRepository,
    AssistantRuntimeProfileMissing,
    AssistantExists,
    AssistantSandboxRetained,
    AssistantSessionMissing,
)
from astrabox.persistence.repository.keyset import (
    InvalidListCursor,
    decode_list_cursor,
    encode_list_cursor,
)
from astrabox.persistence.sql import from_iso
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.common.logger.logger_factory import get_logger
from astrabox.core.service.orchestrator.engine.capabilities import (
    capabilities_for_engine_kind,
    default_permission_mode_for_engine,
    engine_allowed_for_session_kind,
    unsupported_engine_configuration_inputs,
)
from astrabox.core.service.orchestrator.runtime.packages import (
    normalize_packages,
)
from astrabox.core.service.orchestrator.engine.registry import get_engine_adapter
from astrabox.core.service.orchestrator.schema_validation import validate_declared_config_bag
from astrabox.core.service.orchestrator.runtime.conversation_identity import (
    normalize_runtime_identity,
)
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.common.utils.time_utils import parse_iso, utcnow, utcnow_iso
from astrabox.common.utils.user_context import UserContext
from astrabox.core.service.orchestrator.agent_access import assert_may_author
from astrabox.core.service.orchestrator.author_boundary import (
    validate_author_declarations,
)
from astrabox.core.service.orchestrator.assistant.assistant_secrets import AssistantOwnerSecrets
from astrabox.secrets import SecretProvider
from astrabox.core.service.orchestrator.assistant.assistant_workspace_service import (
    AssistantWorkspaceService,
    get_assistant_profile_ready_marker,
)
from astrabox.seams.sandbox_disposal import SandboxDestruction, may_sever_last_name

logger = get_logger(__name__)

_ASSISTANT_LIST_CURSOR_KEYS = ("updated_at", "assistant_id")


def _version_conflict(assistant_id: str) -> APIError:
    return APIError(
        code="ASSISTANT_VERSION_CONFLICT",
        message=(
            f"assistant={assistant_id} was modified concurrently; retry with the "
            "latest version"
        ),
        status_code=409,
    )

# Engine validity comes from the single matrix (domain-model.md §2).
_IMMUTABLE_AFTER_MATERIALIZE = frozenset({"engine_kind", "runtime_profile_name", "owner_id"})

# A materializer Session in one of these has stopped driving the workspace: it
# cannot reach READY, so the materialization it claimed has no owner left.
_TERMINAL_SESSION_STATES = frozenset({"TERMINATED", "DELETED"})

#: How far past the sandbox READY timeout an untouched non-terminal materializer
#: row has to be before it is treated as abandoned, and the floor that applies
#: when the deployment configures no ready timeout at all. Both are generous on
#: purpose: the cost of waiting longer is a workspace that stays MATERIALIZING a
#: while, and the cost of being early is stealing a rebuild from a Session
#: that was merely slow. See ``_stalled_materializer_session``.
_MATERIALIZATION_STALL_READY_TIMEOUT_MULTIPLE = 3
_MATERIALIZATION_STALL_FLOOR_SECONDS = 900
#: How long a profile refresh has to publish before the same revision is claimed again.
_PROFILE_REFRESH_RETRY_SECONDS = 600


@dataclass(frozen=True)
class AssistantWorkspaceAcquisition:
    """The owner decision for one Session asking to use an Assistant workspace."""

    workspace: dict[str, Any]
    owns_materialization: bool
    response: dict[str, Any]


#: The one key an Assistant's model override has a reader for:
#: ``AgentConfigService._resolve_assistant_harness`` takes the model from it.
_MODEL_CONFIG_OVERRIDE_KEYS = frozenset({"model_name"})


def _normalize_timezone(value: Any) -> str | None:
    """An Assistant's IANA timezone, or ``None`` when it sets none."""

    if value is None:
        return None
    name = value.strip() if isinstance(value, str) else None
    if name is None:
        raise APIError(code="ASSISTANT_INVALID", message="timezone must be a string or null", status_code=400)
    if not name:
        return None
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise APIError(
            code="ASSISTANT_INVALID",
            message=f"timezone {name!r} is not an IANA timezone such as Europe/Berlin",
            status_code=400,
        ) from exc
    return name


def _normalize_system(value: Any) -> str | None:
    """An Assistant's system prompt, or ``None`` when it sets none.

    The same field an Agent carries: engine-neutral text each adapter applies
    through its own program's mechanism. Blank means unset, so clearing the
    field hands the identity back to the Agent program's own default.
    """

    if value is None:
        return None
    if not isinstance(value, str):
        raise APIError(
            code="ASSISTANT_INVALID",
            message="system must be a string or null",
            status_code=400,
        )
    return value.strip() or None


def _normalize_model_config_override(value: Any) -> dict[str, Any] | None:
    """Refuse model override keys nothing reads.

    Only ``model_name`` reaches the runtime; any other key was stored and then
    ignored, so a caller could believe it had configured something it had not.
    """

    if value is None:
        return None
    if not isinstance(value, dict):
        raise APIError(
            code="INVALID_REQUEST",
            message="model_config_override must be an object or null",
            status_code=400,
        )
    unsupported = sorted(set(value) - _MODEL_CONFIG_OVERRIDE_KEYS)
    if unsupported:
        raise APIError(
            code="INVALID_REQUEST",
            message=(
                "model_config_override accepts only model_name; unsupported "
                f"keys: {', '.join(unsupported)}"
            ),
            status_code=400,
        )
    model_name = value.get("model_name")
    if model_name is not None and not isinstance(model_name, str):
        raise APIError(
            code="INVALID_REQUEST",
            message="model_config_override.model_name must be a string",
            status_code=400,
        )
    return dict(value)


class AssistantService:
    @staticmethod
    def _validate_engine_configuration(
        engine_kind: str,
        values: dict[str, Any],
        engine_options: Any = None,
    ) -> None:
        """Refuse what the Assistant's engine would not read.

        ``engine_options`` holds the engine's native configuration documents,
        validated against what the engine declares and otherwise carried
        verbatim, as an Agent's are.
        """
        if engine_options is not None and not isinstance(engine_options, dict):
            raise APIError(
                code="INVALID_REQUEST",
                message="engine_options must be an object",
                status_code=400,
            )
        if engine_options:
            validate_declared_config_bag(
                engine_options,
                capabilities_for_engine_kind(engine_kind).extensions.native_config,
                bag_label="engine_options",
                owner_label=f"engine '{engine_kind}'",
            )
        unsupported = unsupported_engine_configuration_inputs(engine_kind, values)
        if unsupported:
            raise APIError(
                code="INVALID_REQUEST",
                message=(
                    f"engine '{engine_kind}' does not consume Assistant "
                    f"configuration fields: {', '.join(unsupported)}"
                ),
                status_code=400,
            )

    @staticmethod
    def _require_engine_kind(assistant: dict[str, Any]) -> str:
        assistant_id = str(assistant.get("assistant_id") or "").strip()
        engine_kind = str(assistant.get("engine_kind") or "").strip()
        if not engine_kind:
            raise APIError(
                code="ASSISTANT_INVALID",
                message=f"assistant={assistant_id!r} has no engine_kind",
                status_code=500,
            )
        if not engine_allowed_for_session_kind(engine_kind, "assistant_chat"):
            raise APIError(
                code="ASSISTANT_ENGINE_UNSUPPORTED",
                message=(
                    f"assistant={assistant_id!r} uses engine_kind={engine_kind!r}, "
                    "which is not installed with assistant_chat support"
                ),
                status_code=409,
            )
        return engine_kind

    @staticmethod
    def _resolve_permission_mode_default(
        engine_kind: str,
        value: Any,
        *,
        supplied: bool,
    ) -> str | None:
        capabilities = capabilities_for_engine_kind(engine_kind)
        requested = str(value or "").strip() or None
        if not capabilities.permission_modes:
            if supplied and requested is not None:
                raise APIError(
                    code="ENGINE_CAPABILITY_UNAVAILABLE",
                    message=(
                        f"engine_kind={engine_kind!r} has no permission-mode "
                        "configuration"
                    ),
                    status_code=400,
                )
            return None
        mode = requested or default_permission_mode_for_engine(
            engine_kind,
            "assistant_chat",
        )
        if mode is None:
            raise APIError(
                code="ENGINE_PERMISSION_MODE_REQUIRED",
                message=(
                    f"engine_kind={engine_kind!r} requires an explicit default "
                    "permission mode"
                ),
                status_code=400,
            )
        if mode not in capabilities.permission_modes:
            raise APIError(
                code="INVALID_REQUEST",
                message=(
                    f"permission_mode_default={mode!r} is not declared by "
                    f"engine_kind={engine_kind!r}; "
                    f"available={list(capabilities.permission_modes)!r}"
                ),
                status_code=400,
            )
        return mode

    def __init__(
        self,
        *,
        agent_config: Any,
        session_lifecycle: Any,
        runtime_manager: Any | None = None,
        catalog_repo: AssistantCatalogRepository | None = None,
        workspace_service: AssistantWorkspaceService | None = None,
        sessions_repo: SessionRepository | None = None,
        sandbox_lifecycle_service: Any | None = None,
        spawn_background_task: Callable[..., Any],
    ) -> None:
        self._agent_config = agent_config
        self._session_lifecycle = session_lifecycle
        self._runtime_manager = runtime_manager
        self._catalog_repo = catalog_repo or AssistantCatalogRepository()
        self._workspace_service = workspace_service or AssistantWorkspaceService()
        self._sandbox_lifecycle_service = sandbox_lifecycle_service
        # Parking commits a filesystem, which the backend does asynchronously
        # and can take minutes. Required rather than optional: a service that
        # cannot run it outside the request would have to hold one open for the
        # whole commit, and that is the shape this replaced.
        self._spawn_background_task = spawn_background_task
        # Read-only: wake needs to know whether the materializer Session
        # named by ``provisioning_session_id`` is still driving the workspace.
        self._sessions_repo = sessions_repo or SessionRepository()

    async def _converge_workspace_if_sandbox_dead(
        self,
        *,
        workspace: dict[str, Any],
        assistant_id: str,
        reason_prefix: str,
    ) -> dict[str, Any]:
        """Probe a named owner sandbox at a mutation boundary and converge death.

        Listing and other GETs stay read-only. Wake and conversation creation
        are resource-using mutations, so they are the right boundary to ask the
        provider whether a persisted READY pointer is still real. A transient
        probe is not terminal evidence and leaves the row untouched.
        """
        sandbox_id = str(workspace.get("current_sandbox_id") or "").strip()
        workspace_state = str(workspace.get("state") or "").strip()
        if workspace_state not in {"READY", "HIBERNATING"} or not sandbox_id:
            return workspace
        if self._runtime_manager is None:
            raise APIError(
                code="ASSISTANT_RUNTIME_MANAGER_UNAVAILABLE",
                message="cannot verify a ready Assistant workspace without runtime manager",
                status_code=500,
            )
        probe = await self._runtime_manager.get_sandbox_lifecycle_probe(sandbox_id)
        if not self._runtime_manager._is_terminal_sandbox_lifecycle_probe(probe):
            return workspace
        if self._sandbox_lifecycle_service is None:
            raise APIError(
                code="ASSISTANT_LIFECYCLE_UNAVAILABLE",
                message="cannot converge a dead Assistant workspace",
                status_code=500,
            )
        probe_status = str(getattr(probe, "probe_status", "") or "").strip()
        sandbox_state = str(getattr(probe, "sandbox_state", "") or "").strip()
        evidence = probe_status or "terminal_state"
        if sandbox_state:
            evidence = f"{evidence}:{sandbox_state}"
        await self._sandbox_lifecycle_service.converge_dead_sandbox_owners(
            sandbox_id,
            last_error="sandbox terminated",
            reason=f"{reason_prefix}:{evidence}",
        )
        refreshed = await self._workspace_service.get_owned_workspace(
            user_id=str(workspace.get("created_by_user_id") or "").strip(),
            assistant_id=assistant_id,
        )
        if refreshed is None:
            raise APIError(
                code="ASSISTANT_WORKSPACE_NOT_FOUND",
                message=f"assistant={assistant_id} workspace disappeared during convergence",
                status_code=500,
            )
        if (
            str(refreshed.get("state") or "").strip() == "READY"
            and str(refreshed.get("current_sandbox_id") or "").strip()
            == sandbox_id
        ):
            raise APIError(
                code="ASSISTANT_WORKSPACE_CONVERGENCE_FAILED",
                message=(
                    f"assistant={assistant_id} still names confirmed-dead sandbox "
                    f"{sandbox_id} after lifecycle convergence"
                ),
                status_code=503,
            )
        return refreshed

    async def create_assistant(
        self,
        user: UserContext,
        config: dict[str, Any],
        *,
        assistant_id: str | None = None,
        primary: bool = False,
    ) -> dict[str, Any]:
        """Create an Assistant the caller owns.

        ``primary`` marks the one the platform keeps for every user
        (:meth:`ensure_primary_assistant`); it authors nothing of its own, so
        a deployment that reserves authoring to administrators still gives
        each user one.
        """
        if not primary:
            assert_may_author(
                user.roles, admin_only=load_astrabox_settings().authoring_admin_only
            )
        display_name = str(config.get("display_name") or "").strip()
        runtime_profile_name = str(config.get("runtime_profile_name") or "").strip()
        if not display_name:
            raise APIError(
                code="ASSISTANT_INVALID",
                message="display_name is required",
                status_code=400,
            )
        if not runtime_profile_name:
            raise APIError(
                code="ASSISTANT_INVALID",
                message="runtime_profile_name is required",
                status_code=400,
            )
        # An Assistant is not an Agent: it selects a RuntimeProfile and applies
        # its own overrides. The Agent program comes from that RuntimeProfile.
        environment = await self._agent_config.get_runtime_profile(runtime_profile_name)
        if not environment or environment.get("enabled") is False:
            raise APIError(
                code="ASSISTANT_RUNTIME_PROFILE_MISSING",
                message=f"environment '{runtime_profile_name}' not found or disabled",
                status_code=403,
            )
        runtime_profile_engine_kind = str(environment.get("engine_kind") or "").strip()
        if not runtime_profile_engine_kind:
            raise APIError(
                code="ASSISTANT_RUNTIME_PROFILE_INVALID",
                message=f"environment {runtime_profile_name!r} has no engine_kind",
                status_code=500,
            )
        engine_kind = runtime_profile_engine_kind
        requested_engine_kind = str(config.get("engine_kind") or "").strip()
        if requested_engine_kind and not engine_allowed_for_session_kind(
            requested_engine_kind,
            "assistant_chat",
        ):
            raise APIError(
                code="ASSISTANT_ENGINE_UNSUPPORTED",
                message=(
                    f"engine_kind={requested_engine_kind!r} is not installed "
                    "with assistant_chat support"
                ),
                status_code=400,
            )
        if requested_engine_kind and requested_engine_kind != engine_kind:
            raise APIError(
                code="INVALID_REQUEST",
                message=(
                    f"environment {runtime_profile_name!r} uses engine_kind="
                    f"{engine_kind!r}, not {requested_engine_kind!r}"
                ),
                status_code=400,
            )
        if not engine_allowed_for_session_kind(engine_kind, "assistant_chat"):
            raise APIError(
                code="ASSISTANT_ENGINE_UNSUPPORTED",
                message=(
                    f"engine_kind={engine_kind!r} is not installed with "
                    "assistant_chat support"
                ),
                status_code=400,
            )
        assistant_id = assistant_id or f"asst_{uuid.uuid4().hex[:16]}"
        await self._refuse_inherited_server_names(user, config.get("mcp_servers"), owner=display_name)
        permission_mode_default = self._resolve_permission_mode_default(
            engine_kind,
            config.get("permission_mode_default"),
            supplied="permission_mode_default" in config,
        )
        packages = normalize_packages(
            config.get("packages")
        )
        self._validate_engine_configuration(
            engine_kind,
            {
                "mcp_servers": config.get("mcp_servers"),
                "skills": config.get("skills"),
                "packages": packages,
            },
            config.get("engine_options"),
        )
        await validate_author_declarations(
            owner=f"Assistant {display_name!r}",
            networking=environment.get("networking"),
            skills=config.get("skills"),
            packages=packages,
            mcp_servers=config.get("mcp_servers"),
        )
        payload = {
            "assistant_id": assistant_id,
            "owner_id": user.user_id,
            "org_id": user.org_id,
            "primary": primary,
            "display_name": display_name,
            "icon": str(config.get("icon") or "").strip() or None,
            "description": str(config.get("description") or "").strip() or None,
            "engine_kind": engine_kind,
            "runtime_profile_name": runtime_profile_name,
            "permission_mode_default": permission_mode_default,
            "system": _normalize_system(config.get("system")),
            "timezone": _normalize_timezone(config.get("timezone")),
            "model_config_override": _normalize_model_config_override(
                config.get("model_config_override")
            ),
            "mcp_servers": config.get("mcp_servers"),
            "packages": packages,
            "skills": config.get("skills"),
            "engine_options": dict(config.get("engine_options") or {}),
        }
        try:
            created = await self._catalog_repo.create_assistant(payload)
        except AssistantRuntimeProfileMissing:
            raise APIError(
                code="ASSISTANT_RUNTIME_PROFILE_MISSING",
                message=f"environment '{runtime_profile_name}' not found or disabled",
                status_code=403,
            ) from None
        # An Assistant is resident: its workspace is prepared now, so its
        # first conversation attaches to a running one.
        try:
            await self.wake_workspace(user, assistant_id)
        except Exception:
            logger.warning(
                "Assistant workspace was not prepared at creation; its first "
                "conversation prepares it assistant=%s",
                assistant_id, exc_info=True,
            )
        return self._sanitize_assistant(created)

    async def list_assistants(self, user: UserContext) -> list[dict[str, Any]]:
        """Every Assistant the caller owns, the most recently edited first."""

        rows = await self._catalog_repo.list_owner_assistants(user.user_id)
        return [self._listed(assistant, workspace) for assistant, workspace in rows]

    async def list_assistants_page(
        self,
        user: UserContext,
        *,
        limit: int,
        cursor: str | None = None,
        query: str = "",
        status: str = "all",
    ) -> dict[str, Any]:
        """One page of the caller's Assistants, the most recently edited first.

        ``query`` matches the display name, id, environment and engine,
        case-insensitively; ``status`` keeps Assistants whose workspace is
        ``ready`` or not (``dormant``). Both narrow the query that reads the
        page, so a page is short only at the end of the list. The first page
        (no ``cursor``) also counts every Assistant the caller owns, and how
        many of their workspaces are ready, whatever the narrowing.
        """

        if status not in LIST_STATUSES:
            raise APIError(
                code="INVALID_REQUEST",
                message=f"status must be one of {sorted(LIST_STATUSES)}",
                status_code=400,
            )
        after: tuple[datetime, str] | None = None
        try:
            decoded = decode_list_cursor(cursor, _ASSISTANT_LIST_CURSOR_KEYS)
            if decoded is not None:
                updated_at = from_iso(decoded[0])
                if updated_at is None:
                    raise InvalidListCursor("list cursor without a time")
                after = (updated_at, decoded[1])
        except (InvalidListCursor, ValueError) as exc:
            raise APIError(
                code="INVALID_REQUEST",
                message="cursor is not one this list returned",
                status_code=400,
            ) from exc
        page_size = max(1, int(limit))
        rows = await self._catalog_repo.list_owner_assistants_page(
            user.user_id,
            after=after,
            limit=page_size + 1,
            query=query,
            status=status,
        )
        has_more = len(rows) > page_size
        listed = [self._listed(assistant, workspace) for assistant, workspace in rows[:page_size]]
        page: dict[str, Any] = {
            "assistants": listed,
            "has_more": has_more,
            "next_cursor": (
                encode_list_cursor(
                    {
                        "updated_at": str(listed[-1].get("updated_at") or ""),
                        "assistant_id": str(listed[-1].get("assistant_id") or ""),
                    }
                )
                if has_more and listed
                else None
            ),
        }
        if after is None:
            page["total"], page["ready"] = await self._catalog_repo.count_owner_assistants(
                user.user_id
            )
        return page

    def _listed(
        self, assistant: dict[str, Any], workspace: dict[str, Any] | None
    ) -> dict[str, Any]:
        """A catalog row as the list renders it, with its workspace's posture."""

        item = self._sanitize_assistant(assistant)
        item["workspace_state"] = (
            str((workspace or {}).get("state") or "").strip() or "NOT_MATERIALIZED"
        )
        if workspace:
            item["current_sandbox_id"] = workspace.get("current_sandbox_id")
        return item

    async def get_assistant(
        self, user: UserContext, assistant_id: str
    ) -> dict[str, Any]:
        assistant = await self._must_use_assistant(user, assistant_id)
        workspace, inherited = await asyncio.gather(
            self._workspace_service.get_workspace(
                user_id=user.user_id,
                assistant_id=assistant_id,
            ),
            self._inherited_summary(assistant),
        )
        rendered = self._sanitize_assistant(assistant)
        rendered["workspace_state"] = (
            str(workspace.get("state") or "").strip() if workspace else "NOT_MATERIALIZED"
        )
        if workspace:
            rendered["current_sandbox_id"] = workspace.get("current_sandbox_id")
            rendered.update(await self._workspace_start_outcome(workspace))
        rendered["inherited"] = inherited
        return rendered

    async def _workspace_start_outcome(self, workspace: dict[str, Any]) -> dict[str, Any]:
        """Why a workspace that is not running failed its last start.

        The hidden Session that last tried to start it records either an action
        only the owner can take (a credential to set) or the error it ended
        with. A start that has not failed reports nothing.
        """

        if str(workspace.get("state") or "") in ("READY", "MATERIALIZING"):
            return {}
        session = await self._sessions_repo.latest_workspace_starter(
            str(workspace.get("assistant_id") or "")
        )
        if not session or not session.get("runtime_unavailable"):
            return {}
        action = session.get("startup_user_action")
        if isinstance(action, dict) and action.get("message"):
            return {"workspace_action": action}
        error = str(session.get("last_error") or "").strip()
        return {"workspace_error": error[:1000]} if error else {}

    async def _inherited_summary(self, assistant: dict[str, Any]) -> dict[str, Any]:
        """What the layers above an Assistant provide, for its owner to read.

        Names and sources only: a Credential Vault the deployment binds is
        mentioned by count, and nothing a layer stores is writable here. The
        Skills a layer writes itself and those it selects from the extension
        catalog are reported apart, as ``skills`` and ``catalog_skills``,
        because a deployment that runs no catalog provides only the first; a
        reader learns which is the case from ``/api/v1/extension-provider``.
        """

        from astrabox.core.service.orchestrator.assistant.assistant_layers import (
            inherited_layers,
            layers_for_engine,
        )
        from astrabox.core.service.orchestrator.mcp_assignments import normalize_assignments

        from astrabox.persistence.repository.runtime_profile_repository import RuntimeProfileRepository

        base_layers, profiles = await asyncio.gather(
            inherited_layers(),
            RuntimeProfileRepository().list_all(),
        )
        layers = await layers_for_engine(
            base_layers,
            self._require_engine_kind(assistant),
            profiles,
        )
        summary: dict[str, Any] = {
            "instructions": False,
            "skills": [],
            "catalog_skills": [],
            "mcp_servers": [],
            "catalog_mcp_servers": 0,
            "packages": [],
            "credential_vaults": 0,
        }
        for _label, layer in layers:
            summary["instructions"] = summary["instructions"] or bool(str(layer.get("instructions") or "").strip())
            catalog = layer.get("extension_catalog") if isinstance(layer.get("extension_catalog"), dict) else {}
            for key, skills in (("skills", layer.get("skills")), ("catalog_skills", catalog.get("skills"))):
                for skill in skills or []:
                    if skill not in summary[key]:
                        summary[key].append(skill)
            summary["mcp_servers"].extend(
                name for name in (layer.get("mcp_servers") or {}) if name not in summary["mcp_servers"]
            )
            summary["catalog_mcp_servers"] += len(normalize_assignments(layer.get("mcp_assignments")))
            summary["packages"].extend(
                {"kind": package.get("kind"), "url": package.get("url"), "paths": package.get("paths")}
                for package in normalize_packages(layer.get("packages"))
            )
            summary["credential_vaults"] += len(layer.get("credential_vault_ids") or [])
        return summary

    async def _refuse_inherited_server_names(
        self, user: UserContext, mcp_servers: Any, *, owner: str
    ) -> None:
        """Refuse an own MCP server named as one the Assistant already inherits."""

        from astrabox.core.service.orchestrator.assistant.assistant_layers import inherited_layers

        names = set(mcp_servers or {}) if isinstance(mcp_servers, dict) else set()
        if not names:
            return
        for label, layer in await inherited_layers():
            clash = sorted(names & set(layer.get("mcp_servers") or {}))
            if clash:
                raise APIError(
                    code="INVALID_REQUEST",
                    message=(
                        f"Assistant {owner!r} names MCP servers {clash} that {label} already "
                        "provide; rename them"
                    ),
                    status_code=400,
                )

    async def ensure_primary_assistant(
        self, user: UserContext, *, display_name: str, timezone: str | None
    ) -> tuple[dict[str, Any], bool]:
        """The caller's primary Assistant, created from the deployment's defaults when absent.

        Every user has one without setting anything up: it is created on first
        use with the RuntimeProfile the layers name (or the deployment's only
        Assistant RuntimeProfile), as a record only, so its workspace starts with
        its first conversation. A user whose Assistants predate this has their
        earliest marked primary instead. Its id is derived from the owner and
        how many primaries they have had, deleted ones included (deletion
        keeps the record), so a deleted primary is followed by a new one. An
        owner has at most one live primary: of concurrent calls one inserts it
        and the others read it. Answers the Assistant and whether this call
        created it.
        """

        primary_id = await self._live_primary_id(user.user_id)
        if primary_id is not None:
            return await self.get_assistant(user, primary_id), False
        from astrabox.core.service.orchestrator.assistant.assistant_layers import (
            default_runtime_profile_name,
            inherited_layers,
        )
        from astrabox.persistence.repository.runtime_profile_repository import RuntimeProfileRepository

        runtime_profile_name = await default_runtime_profile_name(
            await inherited_layers(), await RuntimeProfileRepository().list_all()
        )
        if not runtime_profile_name:
            raise APIError(
                code="ASSISTANT_DEFAULTS_UNAVAILABLE",
                message=(
                    "this deployment has no RuntimeProfile for Assistants: an administrator "
                    "chooses one in the Assistant defaults, or enables one that runs Assistants"
                ),
                status_code=409,
            )
        generation = await self._catalog_repo.count_owner_primaries(user.user_id)
        candidate = "asst_" + hashlib.sha256(
            f"primary:{user.user_id}:{generation}".encode()
        ).hexdigest()[:16]
        try:
            await self.create_assistant(
                user,
                {
                    "display_name": display_name,
                    "runtime_profile_name": runtime_profile_name,
                    "timezone": timezone,
                },
                assistant_id=candidate,
                primary=True,
            )
        except AssistantExists:
            # A concurrent call inserted this owner's primary first, under this
            # id or, having counted before this one's insert, under the next.
            winner = await self._catalog_repo.get_owner_primary(user.user_id)
            if winner is None:
                raise
            return await self.get_assistant(user, str(winner["assistant_id"])), False
        return await self.get_assistant(user, candidate), True

    async def _live_primary_id(self, owner_id: str) -> str | None:
        """The owner's live primary, marking their earliest Assistant when none is marked."""

        current = await self._catalog_repo.get_owner_primary(owner_id)
        if current is not None:
            return str(current["assistant_id"])
        try:
            return await self._catalog_repo.mark_earliest_primary(owner_id)
        except AssistantExists:
            # Another Assistant of the owner became the primary first.
            current = await self._catalog_repo.get_owner_primary(owner_id)
            return str(current["assistant_id"]) if current is not None else None

    async def open_main_conversation(self, user: UserContext, assistant_id: str) -> dict[str, Any]:
        """The Assistant's main conversation, started when it has none.

        Scheduled runs and proactive messages return here. A main conversation
        that was ended or deleted is replaced: ending it is how its owner
        starts afresh. The create is keyed by the conversation it replaces, so
        two concurrent opens start one.
        """

        assistant = await self._must_use_assistant(user, assistant_id)
        current = str(assistant.get("main_session_id") or "").strip()
        if current:
            session = await self._sessions_repo.get_session(current)
            if (
                session is not None
                and str(session.get("user_id") or "") == user.user_id
                and str(session.get("state") or "") not in _TERMINAL_SESSION_STATES
            ):
                return {**session, "session_id": current}
        started = await self.start_conversation(
            user, assistant_id, idempotency_key=f"assistant-main:{assistant_id}:{current or 'first'}"
        )
        try:
            await self._catalog_repo.set_main_session(assistant_id, str(started["session_id"]))
        except AssistantSessionMissing:
            raise APIError(
                code="SESSION_NOT_FOUND",
                message=(
                    f"assistant={assistant_id} main conversation {started['session_id']} "
                    "was deleted before it was recorded"
                ),
                status_code=404,
            ) from None
        return started

    async def update_assistant(
        self,
        user: UserContext,
        assistant_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        assistant = await self._must_use_assistant(user, assistant_id)
        has_workspace = await self._workspace_service.has_assistant_workspace(
            assistant_id=assistant_id,
        )
        if has_workspace:
            for key in _IMMUTABLE_AFTER_MATERIALIZE:
                if key in updates and updates[key] != assistant.get(key):
                    raise APIError(
                        code="ASSISTANT_IMMUTABLE_FIELD",
                        message=(
                            f"field={key!r} is immutable once workspace is materialized "
                            f"(assistant_id={assistant_id})"
                        ),
                        status_code=409,
                    )
        sanitized_updates = {
            k: v
            for k, v in updates.items()
            if k
            in {
                "display_name",
                "icon",
                "description",
                "permission_mode_default",
                "system",
                "timezone",
                "model_config_override",
                "mcp_servers",
                "packages",
                "skills",
                "engine_options",
            }
        }
        if "system" in sanitized_updates:
            sanitized_updates["system"] = _normalize_system(sanitized_updates["system"])
        if "timezone" in sanitized_updates:
            sanitized_updates["timezone"] = _normalize_timezone(sanitized_updates["timezone"])
        if "model_config_override" in sanitized_updates:
            sanitized_updates["model_config_override"] = (
                _normalize_model_config_override(
                    sanitized_updates["model_config_override"]
                )
            )
        if "permission_mode_default" in sanitized_updates:
            sanitized_updates["permission_mode_default"] = (
                self._resolve_permission_mode_default(
                    str(assistant.get("engine_kind") or "").strip(),
                    sanitized_updates["permission_mode_default"],
                    supplied=True,
                )
            )
        if "packages" in sanitized_updates:
            sanitized_updates["packages"] = normalize_packages(
                sanitized_updates["packages"]
            )
        effective = {
            name: sanitized_updates[name] if name in sanitized_updates else assistant.get(name)
            for name in ("mcp_servers", "skills", "packages")
        }
        if "mcp_servers" in sanitized_updates:
            await self._refuse_inherited_server_names(
                user,
                sanitized_updates["mcp_servers"],
                owner=str(assistant.get("display_name") or assistant_id),
            )
        self._validate_engine_configuration(
            str(assistant.get("engine_kind") or "").strip(),
            effective,
            sanitized_updates.get("engine_options", assistant.get("engine_options")),
        )
        runtime_profile_name = str(assistant.get("runtime_profile_name") or "").strip()
        environment = await self._agent_config.get_runtime_profile(runtime_profile_name)
        if not environment:
            raise APIError(
                code="ASSISTANT_RUNTIME_PROFILE_MISSING",
                message=f"environment '{runtime_profile_name}' not found",
                status_code=403,
            )
        await validate_author_declarations(
            owner=f"Assistant {str(assistant.get('display_name') or assistant_id)!r}",
            networking=environment.get("networking"),
            skills=effective["skills"],
            packages=effective["packages"],
            mcp_servers=effective["mcp_servers"],
        )
        if sanitized_updates:
            # The Assistant's definition changed only if an authored field did.
            changed = any(assistant.get(key) != value for key, value in sanitized_updates.items())
            if not await self._catalog_repo.update_definition(
                assistant_id,
                expected_version=int(assistant["version"]),
                values=sanitized_updates,
                touch=changed,
            ):
                raise _version_conflict(assistant_id)
            await self._refresh_workspace_profile_logged(user, assistant_id)
        refreshed = await self._catalog_repo.get_assistant(assistant_id)
        return self._sanitize_assistant(refreshed or assistant)

    async def panel(self, user: UserContext, assistant_id: str) -> dict[str, Any]:
        """A signed browser address for the Assistant runtime's own panel.

        Only the owner is issued one, only for a runtime that declares a panel,
        and only while its workspace is READY: the address names the box that
        serves it now. The path carries the runtime's own login, so the page
        opens signed in; ``expires_at`` is when the address stops routing.
        """

        assistant = await self._must_use_assistant(user, assistant_id)
        engine_kind = self._require_engine_kind(assistant)
        surface = capabilities_for_engine_kind(engine_kind).assistant
        if surface is None or surface.panel is None:
            raise APIError(
                code="ASSISTANT_PANEL_UNSUPPORTED",
                message=f"assistant={assistant_id} runs engine_kind={engine_kind!r}, which serves no panel",
                status_code=409,
            )
        if self._runtime_manager is None:
            raise APIError(
                code="ASSISTANT_RUNTIME_MANAGER_UNAVAILABLE",
                message="cannot open an assistant panel without runtime manager",
                status_code=500,
            )
        workspace = await self._workspace_service.get_owned_workspace(
            user_id=user.user_id, assistant_id=assistant_id
        )
        state = str((workspace or {}).get("state") or "").strip() or "NOT_MATERIALIZED"
        sandbox_id = str((workspace or {}).get("current_sandbox_id") or "").strip()
        identity = normalize_runtime_identity((workspace or {}).get("runtime_identity"))
        if state != "READY" or not sandbox_id or identity is None:
            raise APIError(
                code="ASSISTANT_WORKSPACE_NOT_READY",
                message=f"assistant={assistant_id} workspace is {state}; wake it and retry",
                status_code=409,
                data={"state": state},
            )
        from urllib.parse import urlsplit

        from astrabox.core.service.orchestrator.expose_port_service import resolve_browser_url

        provider = await self._runtime_manager.resolve_sandbox_provider(sandbox_id)
        endpoint = await resolve_browser_url(
            backend=provider.name, sandbox_id=sandbox_id, port=surface.panel.port
        )
        base = urlsplit(endpoint.endpoint)
        if surface.panel.requires_secure_access and (not endpoint.signed or base.scheme != "https"):
            raise APIError(
                code="ASSISTANT_PANEL_ROUTE_UNSUPPORTED",
                message="this Assistant requires an HTTPS sandbox gateway with OpenSandbox Secure Access",
                status_code=409,
            )
        if base.path not in ("", "/") or base.query:
            # A panel is a whole web application that addresses its own routes
            # from the root; under a path prefix every one of them misses.
            raise APIError(
                code="ASSISTANT_PANEL_ROUTE_UNSUPPORTED",
                message=(
                    "the sandbox gateway routes browser endpoints under a path prefix "
                    f"({base.path!r}); an Assistant panel needs the gateway's wildcard "
                    "route mode, which gives each endpoint its own hostname"
                ),
                status_code=409,
            )
        adapter = get_engine_adapter(engine_kind)
        box = await self._runtime_manager.connect_sandbox_only(sandbox_id)
        path = await adapter.panel_launch_path(box, runtime_identity=identity)
        if not path.startswith("/"):
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message=f"engine_kind={engine_kind!r} returned a panel path that is not absolute",
                status_code=502,
            )
        return {
            "url": f"{base.scheme}://{base.netloc}{path}",
            "expires_at": endpoint.expires_at.isoformat() if endpoint.expires_at else None,
        }

    async def user_action(
        self, user: UserContext, assistant_id: str, *, action_id: str | None = None
    ) -> dict[str, Any]:
        """What the owner must do before the Assistant can run, read without starting it.

        The deployment's runtime preparation provider answers for the
        Assistant and its owner, with no conversation (``session_id`` None),
        as it does for an Agent before its first conversation. ``action_id``
        performs an operation the current answer offers, such as issuing a
        new consent link after the last one expired.
        """

        from astrabox.core.service.orchestrator.user_actions import user_action_state
        from astrabox.seams.runtime_preparation import (
            PreparationSubject,
            SessionUserActionContext,
        )

        await self._must_use_assistant(user, assistant_id)
        return await user_action_state(
            SessionUserActionContext(
                session_id=None,
                principal_id=user.user_id,
                subject=PreparationSubject(kind="assistant", id=assistant_id),
            ),
            action_id=action_id,
        )

    async def set_owner_secret(
        self, user: UserContext, assistant_id: str, key: str, value: Any
    ) -> dict[str, Any]:
        """Set one credential the Assistant's runtime asks its owner for.

        The value goes to the secret store and is never returned; the row
        records only that it is set, which moves the Assistant's revision so a
        running workspace is prepared again with the new value.
        """

        assistant = await self._must_use_assistant(user, assistant_id)
        engine_kind = self._require_engine_kind(assistant)
        surface = capabilities_for_engine_kind(engine_kind).assistant
        declared = {secret.key for secret in (surface.owner_secrets if surface else ())}
        if key not in declared:
            raise APIError(
                code="INVALID_REQUEST",
                message=(
                    f"engine_kind={engine_kind!r} asks for no owner secret {key!r}; "
                    f"it declares {sorted(declared)}"
                ),
                status_code=400,
            )
        if not isinstance(value, str) or not value.strip():
            raise APIError(
                code="INVALID_REQUEST",
                message=f"owner secret {key!r} must be a non-empty string",
                status_code=400,
            )
        await AssistantOwnerSecrets().put(assistant_id, key, value.strip())
        records = dict(assistant.get("owner_secrets") or {})
        records[key] = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "updated_by": user.user_id,
        }
        if not await self._catalog_repo.set_owner_secret_record(
            assistant_id,
            expected_version=int(assistant["version"]),
            owner_secrets=records,
        ):
            raise _version_conflict(assistant_id)
        await self._refresh_workspace_profile_logged(user, assistant_id)
        refreshed = await self._catalog_repo.get_assistant(assistant_id)
        return self._sanitize_assistant(refreshed or assistant)

    async def _refresh_workspace_profile_logged(self, user: UserContext, assistant_id: str) -> None:
        try:
            await self.refresh_workspace_profile(user, assistant_id)
        except Exception:
            logger.warning(
                "Assistant workspace profile was not refreshed after an edit; the "
                "next conversation prepares it assistant=%s",
                assistant_id, exc_info=True,
            )

    async def set_connector_servers(
        self,
        user: UserContext,
        assistant_id: str,
        servers: dict[str, str],
        *,
        connectors_off: list[str] | None = None,
    ) -> dict[str, Any]:
        """Record the connector hub's server URL for each connector the Assistant uses.

        Only the connector service writes this field, and only with the hub's
        own URLs; an author cannot set it through :meth:`update_assistant`. It
        is part of the Assistant's revision, so the runtime is prepared again.
        ``connectors_off``, when given, replaces the apps the owner turned off
        here, which a new connection does not turn back on.
        """

        assistant = await self._must_use_assistant(user, assistant_id)
        engine_kind = self._require_engine_kind(assistant)
        if servers and not engine_takes_mcp_servers(engine_kind):
            raise APIError(
                code="INVALID_REQUEST",
                message=(
                    f"assistant={assistant_id} runs engine_kind={engine_kind!r}, which takes "
                    "no MCP servers, so it cannot use connectors"
                ),
                status_code=400,
            )
        updates: dict[str, Any] = {
            "connector_servers": {str(name): str(url) for name, url in servers.items()} or None
        }
        if connectors_off is not None:
            updates["connectors_off"] = sorted(set(connectors_off)) or None
        if any(assistant.get(key) != value for key, value in updates.items()):
            turned_off = updates.get("connectors_off", assistant.get("connectors_off"))
            if not await self._catalog_repo.set_connectors(
                assistant_id,
                expected_version=int(assistant["version"]),
                servers=updates["connector_servers"] or {},
                turned_off=list(turned_off or []),
            ):
                raise _version_conflict(assistant_id)
        refreshed = await self._catalog_repo.get_assistant(assistant_id)
        return self._sanitize_assistant(refreshed or assistant)

    async def get_extension_catalog(
        self, user: UserContext, assistant_id: str
    ) -> dict[str, Any]:
        """The deployment's extension catalog with this Assistant's selection marked."""

        from astrabox.core.service.orchestrator.agent_extension_service import (
            configured_extension_provider,
            extension_catalog_view,
            refuse_catalog_read,
        )

        assistant = await self._must_use_assistant(user, assistant_id)
        provider = configured_extension_provider()
        if provider is None:
            raise refuse_catalog_read()
        catalog = await provider.list_catalog(org_id=_assistant_org_id(user, assistant))
        return {
            "assistant_id": assistant_id,
            **extension_catalog_view(assistant, catalog, provider.name),
        }

    async def set_extension_assignment(
        self,
        user: UserContext,
        assistant_id: str,
        *,
        mcp_server_ids: list[str],
        skill_ids: list[str],
    ) -> dict[str, Any]:
        """Select catalog MCP servers and Skills for the Assistant, as an Agent does.

        The Assistant stores what an Agent stores: this provider's MCP
        assignment rows and the Skill descriptors. Both are part of its
        revision, so the runtime is prepared again. Without an extension
        catalog only an empty selection is accepted, and it removes every
        catalog selection the Assistant holds.
        """

        from astrabox.core.service.orchestrator.agent_extension_service import (
            AGENT_EXTENSION_CATALOG_FIELD,
            catalog_selection,
            clear_catalog_selection,
            compile_extension_selection,
            configured_extension_provider,
            extension_catalog_view,
        )
        from astrabox.core.service.orchestrator.mcp_assignments import (
            AGENT_MCP_ASSIGNMENTS_FIELD,
            replace_provider_assignments,
        )
        from astrabox.seams.extensions import ExtensionCatalog

        assistant = await self._must_use_assistant(user, assistant_id)
        provider = configured_extension_provider()
        if provider is None:
            cleared = clear_catalog_selection(mcp_server_ids=mcp_server_ids, skill_ids=skill_ids)
            if catalog_selection(assistant) and not await self._catalog_repo.set_extension_selection(
                assistant_id,
                expected_version=int(assistant["version"]),
                extension_catalog=cleared[AGENT_EXTENSION_CATALOG_FIELD],
                mcp_assignments=cleared[AGENT_MCP_ASSIGNMENTS_FIELD],
            ):
                raise _version_conflict(assistant_id)
            refreshed = await self._catalog_repo.get_assistant(assistant_id) or assistant
            return {
                "assistant_id": assistant_id,
                **extension_catalog_view(refreshed, ExtensionCatalog(), ""),
            }
        catalog, snapshot, selected_mcp = await compile_extension_selection(
            provider,
            org_id=_assistant_org_id(user, assistant),
            mcp_server_ids=mcp_server_ids,
            skill_ids=skill_ids,
        )
        updates = {
            AGENT_EXTENSION_CATALOG_FIELD: snapshot,
            # Only this provider's rows change.
            AGENT_MCP_ASSIGNMENTS_FIELD: replace_provider_assignments(
                assistant.get(AGENT_MCP_ASSIGNMENTS_FIELD), provider.name, selected_mcp
            ),
        }
        if any(
            assistant.get(key) != value for key, value in updates.items()
        ) and not await self._catalog_repo.set_extension_selection(
            assistant_id,
            expected_version=int(assistant["version"]),
            extension_catalog=updates[AGENT_EXTENSION_CATALOG_FIELD],
            mcp_assignments=updates[AGENT_MCP_ASSIGNMENTS_FIELD],
        ):
            raise _version_conflict(assistant_id)
        refreshed = await self._catalog_repo.get_assistant(assistant_id) or assistant
        return {
            "assistant_id": assistant_id,
            **extension_catalog_view(refreshed, catalog, provider.name),
        }

    async def delete_assistant(
        self, user: UserContext, assistant_id: str
    ) -> dict[str, Any]:
        """Delete the Assistant — but only once its sandbox is proven gone.

        Deleting is a name-severing act: the workspace row goes with the
        catalog row, and with it ``current_sandbox_id``, the only record of the
        box the workspace runs in. After it, every path that could act on that
        box — wake (the only retry of a pending destruction), hibernate, the
        console URL — answers 404.

        So the destruction happens first, and the delete is refused if it
        cannot be confirmed. That refusal is the conservative failure
        direction, and it is also the recoverable one: the Assistant stays
        resolvable, so the user (or wake) can retry. The deletion itself is one
        transaction that is refused the same way when a concurrent wake bound
        a new box after the destruction. A workspace that never held a sandbox
        deletes with no destroy at all.
        """
        await self._must_use_assistant(user, assistant_id)
        workspace = await self._workspace_service.get_owned_workspace(
            user_id=user.user_id,
            assistant_id=assistant_id,
        )
        sandbox_id = str((workspace or {}).get("current_sandbox_id") or "").strip()
        await self._workspace_service.mark_recovery_required(
            user_id=user.user_id,
            assistant_id=assistant_id,
            reason="catalog soft-deleted",
        )
        if sandbox_id:
            released = await self._retry_recovery_destruction(
                user_id=user.user_id,
                assistant_id=assistant_id,
                workspace=workspace or {},
                sandbox_id=sandbox_id,
            )
            if not released:
                raise APIError(
                    code="ASSISTANT_SANDBOX_UNDESTROYED",
                    message=(
                        f"assistant={assistant_id} still has sandbox {sandbox_id}, "
                        "whose destruction could not be confirmed; the assistant is "
                        "kept so the destruction stays retryable — retry the delete"
                    ),
                    status_code=409,
                    data={"sandbox_id": sandbox_id, "retryable": True},
                )
        try:
            deleted = await self._catalog_repo.delete_assistant(
                assistant_id, owner_id=user.user_id
            )
        except AssistantSandboxRetained as retained:
            raise APIError(
                code="ASSISTANT_SANDBOX_UNDESTROYED",
                message=(
                    f"assistant={assistant_id} workspace bound sandbox "
                    f"{retained.sandbox_id} while it was being deleted; the assistant "
                    "is kept so that box stays nameable — retry the delete"
                ),
                status_code=409,
                data={"sandbox_id": retained.sandbox_id, "retryable": True},
            ) from None
        if not deleted:
            raise APIError(
                code="ASSISTANT_NOT_FOUND",
                message=f"assistant={assistant_id} not found",
                status_code=404,
            )
        await AssistantOwnerSecrets().purge(assistant_id)
        return {"assistant_id": assistant_id, "deleted": True}

    async def acquire_workspace_for_session(
        self,
        user: UserContext,
        assistant_id: str,
        *,
        provisioning_session_id: str,
        provisioning_sandbox_generation: str,
    ) -> AssistantWorkspaceAcquisition:
        """Let an existing Session acquire or wait for the Assistant runtime.

        Conversation startup supplies its own Session id.  If the workspace
        needs a sandbox, that Session becomes the materializer and the ordinary
        lifecycle worker creates it.  No second, hidden Session is created.
        """

        session_id = str(provisioning_session_id or "").strip()
        if not session_id:
            raise APIError(
                code="ASSISTANT_WORKSPACE_INVALID_PROVISIONING_SESSION",
                message="Assistant workspace acquisition requires a Session id",
                status_code=500,
            )
        assistant = await self._must_use_assistant(user, assistant_id)
        acquisition = await self._acquire_workspace_materialization(
            user=user,
            assistant=assistant,
            assistant_id=assistant_id,
            provisioning_session_id=session_id,
        )

        if not acquisition.owns_materialization:
            return acquisition
        observed_generation = (acquisition.workspace or {}).get("provisioning_sandbox_generation")
        session = await self._sessions_repo.get_session(session_id)
        generation = str(provisioning_sandbox_generation or "").strip()
        if (
            not generation
            or not session
            or session.get("state") != "CREATING"
            or session.get("sandbox_generation") != generation
        ):
            raise APIError(
                code="RUNTIME_RECOVERY_SUPERSEDED",
                message="Assistant materializer startup generation changed",
                status_code=409,
            )
        claimed = await self._workspace_service.claim_materialization_generation(
            user_id=user.user_id,
            assistant_id=assistant_id,
            provisioning_session_id=session_id,
            observed_generation=observed_generation,
            sandbox_generation=generation,
        )
        if not claimed:
            raise APIError(
                code="ASSISTANT_WORKSPACE_READY_CONFLICT",
                message="Assistant materializer ownership changed before startup",
                status_code=409,
            )
        return acquisition

    async def publish_workspace_runtime_ready(
        self,
        user: UserContext,
        assistant_id: str,
        *,
        provisioning_session_id: str,
        provisioning_sandbox_generation: str,
        sandbox_id: str,
        configuration_revision: str,
        expires_at: str | None,
        runtime_identity: dict[str, Any] | None,
    ) -> None:
        """Publish profile readiness and, for the elected Session, owner readiness.

        ``configuration_revision`` is the Assistant revision the runtime was
        prepared from, recorded so a later conversation can tell whether that
        profile still describes the Assistant.
        """

        session_id = str(provisioning_session_id or "").strip()
        resolved_sandbox_id = str(sandbox_id or "").strip()
        if not user.user_id or not assistant_id or not session_id or not resolved_sandbox_id:
            raise APIError(
                code="ASSISTANT_PROFILE_MARKER_INVALID",
                message="Assistant runtime publication requires owner and runtime identities",
                status_code=500,
            )
        workspace = await self._workspace_service.get_owned_workspace(
            user_id=user.user_id,
            assistant_id=assistant_id,
        )
        owns_materialization = (
            str((workspace or {}).get("state") or "").strip() == "MATERIALIZING"
            and str((workspace or {}).get("provisioning_session_id") or "").strip() == session_id
            and (workspace or {}).get("provisioning_sandbox_generation")
            == provisioning_sandbox_generation
        )
        already_ready_on_runtime = (
            str((workspace or {}).get("state") or "").strip() == "READY"
            and str((workspace or {}).get("current_sandbox_id") or "").strip()
            == resolved_sandbox_id
        )
        if owns_materialization:
            await self._workspace_service.mark_ready(
                user_id=user.user_id,
                assistant_id=assistant_id,
                provisioning_session_id=session_id,
                provisioning_sandbox_generation=provisioning_sandbox_generation,
                sandbox_id=resolved_sandbox_id,
                configuration_revision=configuration_revision,
                expires_at=expires_at,
                runtime_identity=runtime_identity,
            )
            return
        if not already_ready_on_runtime:
            raise APIError(
                code="ASSISTANT_WORKSPACE_READY_CONFLICT",
                message=(
                    "Assistant runtime startup lost its workspace authority "
                    f"assistant={assistant_id} session={session_id} "
                    f"sandbox={resolved_sandbox_id}"
                ),
                status_code=409,
            )
        updated = await self._workspace_service.mark_assistant_profile_ready(
            user_id=user.user_id,
            assistant_id=assistant_id,
            sandbox_id=resolved_sandbox_id,
            configuration_revision=configuration_revision,
        )
        if not updated:
            raise APIError(
                code="ASSISTANT_PROFILE_MARKER_NOT_WRITTEN",
                message=(
                    "Failed to persist Assistant profile readiness for "
                    f"assistant={assistant_id} sandbox={resolved_sandbox_id}"
                ),
                status_code=409,
            )

    async def converge_workspace_startup_failure(
        self,
        user: UserContext,
        assistant_id: str,
        *,
        provisioning_session_id: str,
        provisioning_sandbox_generation: str,
        failure_phase: str,
        created_sandbox_id: str | None,
        cleanup: SandboxDestruction | None,
    ) -> bool:
        """Converge owner state after common startup cleanup has settled."""

        session_id = str(provisioning_session_id or "").strip()
        workspace = await self._workspace_service.get_owned_workspace(
            user_id=user.user_id,
            assistant_id=assistant_id,
        )
        workspace_state = str((workspace or {}).get("state") or "").strip()
        workspace_materializer = str(
            (workspace or {}).get("provisioning_session_id") or ""
        ).strip()
        workspace_sandbox_id = str(
            (workspace or {}).get("current_sandbox_id") or ""
        ).strip()
        resolved_created_sandbox_id = str(created_sandbox_id or "").strip()
        owns_materialization = (
            bool(session_id)
            and workspace_state == "MATERIALIZING"
            and workspace_materializer == session_id
            and (workspace or {}).get("provisioning_sandbox_generation")
            == provisioning_sandbox_generation
        )
        published_runtime = (
            workspace_state == "READY"
            and bool(resolved_created_sandbox_id)
            and workspace_sandbox_id == resolved_created_sandbox_id
        )
        if not owns_materialization and not published_runtime:
            return False
        if workspace_sandbox_id:
            if cleanup is not None and cleanup.outcome == "REFUSED":
                # The allocation belongs to a durable runtime owner now.
                # This Session's failed startup cannot retire that binding.
                return False
            return bool(
                await self._workspace_service.mark_post_commit_failure(
                    user_id=user.user_id,
                    assistant_id=assistant_id,
                    cleanup=cleanup,
                    sandbox_id=resolved_created_sandbox_id,
                    failure_phase=failure_phase,
                )
            )
        cleanup_confirmed = bool(
            resolved_created_sandbox_id
            and may_sever_last_name(
                cleanup,
                sandbox_id=resolved_created_sandbox_id,
            )
        )
        undestroyed = (
            None
            if cleanup_confirmed
            else (
                (cleanup.leaked_sandbox_id if cleanup is not None else None)
                or resolved_created_sandbox_id
                or None
            )
        )
        if undestroyed:
            source = await self._sessions_repo.get_session_including_deleted(session_id)
            pending_state = next((
                record for record in (source or {}).get("retained_startup_allocations") or ()
                if record.get("native_state_save_required")
                and record.get("sandbox_generation") == provisioning_sandbox_generation
                and (record.get("allocation") or {}).get("sandbox_id") == undestroyed
            ), None)
            logger.error(
                "Assistant materializer failed with an unconfirmed sandbox: "
                "session=%s assistant=%s sandbox=%s (%s)",
                session_id,
                assistant_id,
                undestroyed,
                cleanup.detail if cleanup is not None else "cleanup produced no verdict",
            )
            return bool(
                await self._workspace_service.adopt_undestroyed_sandbox(
                    user_id=user.user_id,
                    assistant_id=assistant_id,
                    sandbox_id=undestroyed,
                    reason=f"materialization_{failure_phase}_sandbox_undestroyed",
                    expected_owner={
                        "state": "MATERIALIZING",
                        "provisioning_session_id": session_id,
                        "provisioning_sandbox_generation": provisioning_sandbox_generation,
                    },
                    runtime_identity=pending_state.get("runtime_identity") if pending_state else None,
                    state_save_required=pending_state is not None,
                )
            )
        return bool(
            await self._workspace_service.mark_materialization_failed(
                user_id=user.user_id,
                assistant_id=assistant_id,
                provisioning_session_id=session_id,
                provisioning_sandbox_generation=provisioning_sandbox_generation,
                failure_phase=failure_phase,
            )
        )

    async def wake_workspace(self, user: UserContext, assistant_id: str) -> dict[str, Any]:
        """Make the workspace ready when no conversation Session exists yet.

        Explicit wake is the exceptional entry point that needs a hidden
        materializer.  Conversation startup calls
        :meth:`acquire_workspace_for_session` and uses its own Session instead.
        Both paths share the same owner claim and lifecycle state machine.
        """

        assistant = await self._must_use_assistant(user, assistant_id)
        candidate_session_id = str(uuid.uuid4())
        acquisition = await self._acquire_workspace_materialization(
            user=user,
            assistant=assistant,
            assistant_id=assistant_id,
            provisioning_session_id=candidate_session_id,
        )
        if not acquisition.owns_materialization:
            return acquisition.response
        await self._create_hidden_workspace_materializer(
            user=user,
            assistant=assistant,
            assistant_id=assistant_id,
            provisioning_session_id=candidate_session_id,
        )
        return acquisition.response

    async def refresh_workspace_profile(self, user: UserContext, assistant_id: str) -> bool:
        """Prepare a READY workspace's profile for the Assistant's current revision.

        The workspace keeps running; a workspace Session prepares the new
        revision on the same box, so the next conversation starts on a profile
        that is already current instead of preparing it itself. Returns whether
        a refresh was started. A workspace that is materializing, hibernated by
        its owner, or awaiting recovery is left to that lifecycle.
        """

        workspace = await self._workspace_service.get_owned_workspace(
            user_id=user.user_id, assistant_id=assistant_id,
        )
        if str((workspace or {}).get("state") or "").strip() != "READY":
            return False
        sandbox_id = str((workspace or {}).get("current_sandbox_id") or "").strip()
        view = await self._agent_config.resolve_session_harness(
            {"workspace_ref": {"kind": "assistant", "assistant_id": assistant_id}},
        )
        revision = str(getattr(view, "assistant_revision", None) or "").strip()
        if not sandbox_id or not revision or get_assistant_profile_ready_marker(
            workspace, user_id=user.user_id, assistant_id=assistant_id,
            sandbox_id=sandbox_id, configuration_revision=revision,
        ) is not None:
            return False
        session_id = str(uuid.uuid4())
        if not await self._workspace_service.claim_profile_refresh(
            user_id=user.user_id, assistant_id=assistant_id, sandbox_id=sandbox_id,
            revision=revision, session_id=session_id,
            retry_before=utcnow() - timedelta(seconds=_PROFILE_REFRESH_RETRY_SECONDS),
        ):
            return False
        assistant = await self._must_use_assistant(user, assistant_id)
        await self._create_workspace_session(
            user=user, assistant=assistant, assistant_id=assistant_id, session_id=session_id,
        )
        logger.info(
            "Assistant workspace profile refresh started assistant=%s sandbox=%s session=%s",
            assistant_id, sandbox_id, session_id,
        )
        return True

    async def _acquire_workspace_materialization(
        self,
        *,
        user: UserContext,
        assistant: dict[str, Any],
        assistant_id: str,
        provisioning_session_id: str,
    ) -> AssistantWorkspaceAcquisition:
        """Resolve owner state and atomically elect one Session to materialize it."""

        engine_kind = self._require_engine_kind(assistant)
        workspace = await self._workspace_service.materialize_workspace_if_absent(
            user_id=user.user_id,
            assistant_id=assistant_id,
            engine_kind=engine_kind,
            provisioning_session_id=provisioning_session_id,
        )
        sandbox_id = str(workspace.get("current_sandbox_id") or "").strip()
        workspace_state = str(workspace.get("state") or "").strip()
        if workspace_state == "READY" and sandbox_id:
            workspace = await self._converge_workspace_if_sandbox_dead(
                workspace=workspace,
                assistant_id=assistant_id,
                reason_prefix="assistant_workspace_wake",
            )
            sandbox_id = str(workspace.get("current_sandbox_id") or "").strip()
            workspace_state = str(workspace.get("state") or "").strip()
            if workspace_state == "READY" and sandbox_id:
                response = {
                    "assistant_id": assistant_id,
                    "state": "READY",
                    "engine_kind": workspace.get("engine_kind"),
                    "current_sandbox_id": sandbox_id,
                }
                return AssistantWorkspaceAcquisition(
                    workspace=workspace,
                    owns_materialization=False,
                    response=response,
                )
        if workspace_state == "HIBERNATING" and sandbox_id:
            # A process may have stopped after freezing the workspace but before
            # its storage commit reached the crash-safe release state. Re-drive
            # that exact step: prepare on the next box is only safe after this
            # box's files are durable and its destruction is confirmed.
            await self._complete_hibernation_release(
                user_id=user.user_id,
                assistant_id=assistant_id,
                sandbox_id=sandbox_id,
            )
            refreshed = await self._workspace_service.get_owned_workspace(
                user_id=user.user_id,
                assistant_id=assistant_id,
            )
            workspace = refreshed or workspace
            sandbox_id = str(workspace.get("current_sandbox_id") or "").strip()
            workspace_state = str(workspace.get("state") or "").strip()
            if workspace_state == "READY" and sandbox_id:
                return AssistantWorkspaceAcquisition(
                    workspace=workspace,
                    owns_materialization=False,
                    response={
                        "assistant_id": assistant_id,
                        "state": "READY",
                        "engine_kind": workspace.get("engine_kind"),
                        "current_sandbox_id": sandbox_id,
                    },
                )
            if workspace_state == "HIBERNATING" and sandbox_id:
                return AssistantWorkspaceAcquisition(
                    workspace=workspace,
                    owns_materialization=False,
                    response={
                        "assistant_id": assistant_id,
                        "state": "HIBERNATING",
                        "engine_kind": workspace.get("engine_kind"),
                        "current_sandbox_id": sandbox_id,
                        "retryable": True,
                    },
                )
        if workspace_state == "RECOVERY_REQUIRED" and sandbox_id:
            # The previous sandbox's destruction is not confirmed, and the
            # retained pointer is the only record of that sandbox's id. Wake is
            # the retry: destroy exactly that sandbox, and release the pointer
            # only once the kill is confirmed. Releasing it without a confirmed
            # kill would strand a running box nothing can name again; keeping it
            # forever without retrying would strand the workspace.
            released = await self._retry_recovery_destruction(
                user_id=user.user_id,
                assistant_id=assistant_id,
                workspace=workspace,
                sandbox_id=sandbox_id,
            )
            if not released:
                response = {
                    "assistant_id": assistant_id,
                    "state": "RECOVERY_REQUIRED",
                    "engine_kind": workspace.get("engine_kind"),
                    "recovery_pending_sandbox_id": sandbox_id,
                    "retryable": True,
                }
                return AssistantWorkspaceAcquisition(
                    workspace=workspace,
                    owns_materialization=False,
                    response=response,
                )
            # Completing a pending native save uses hibernation release, which
            # changes the state as well as clearing the old sandbox pointer.
            refreshed = await self._workspace_service.get_owned_workspace(
                user_id=user.user_id,
                assistant_id=assistant_id,
            )
            workspace = refreshed or workspace
            sandbox_id = str(workspace.get("current_sandbox_id") or "").strip()
            workspace_state = str(workspace.get("state") or "").strip()
        active_materializer_id = str(
            workspace.get("provisioning_session_id") or ""
        ).strip()
        owns_materialization = (
            workspace_state == "MATERIALIZING"
            and active_materializer_id == provisioning_session_id
        )
        if (
            workspace_state == "MATERIALIZING"
            and active_materializer_id
            and not owns_materialization
        ):
            # MATERIALIZING is a claim that one Session is driving the workspace
            # to READY, not a state the workspace can rest in. Honour the claim
            # only while its owner is still alive; a terminal (or vanished)
            # materializer means nothing is provisioning and the next acquirer
            # must re-drive it.
            stalled = await self._stalled_materializer_session(
                active_materializer_id,
                workspace=workspace,
            )
            if stalled is None:
                response = {
                    "assistant_id": assistant_id,
                    "state": "MATERIALIZING",
                    "engine_kind": workspace.get("engine_kind"),
                    "provisioning_session_id": active_materializer_id,
                }
                return AssistantWorkspaceAcquisition(
                    workspace=workspace,
                    owns_materialization=False,
                    response=response,
                )
            redriving = await self._redrive_stalled_materialization(
                user_id=user.user_id,
                assistant_id=assistant_id,
                provisioning_session_id=active_materializer_id,
                stalled_session=stalled,
                provisioning_sandbox_generation=workspace.get("provisioning_sandbox_generation"),
            )
            if redriving is not None:
                response = {
                    "assistant_id": assistant_id,
                    "engine_kind": workspace.get("engine_kind"),
                    **redriving,
                }
                return AssistantWorkspaceAcquisition(
                    workspace=workspace,
                    owns_materialization=False,
                    response=response,
                )
            active_materializer_id = ""
            owns_materialization = False
        if not owns_materialization:
            owns_materialization = await self._workspace_service.claim_materialization(
                user_id=user.user_id,
                assistant_id=assistant_id,
                expected_state=workspace_state,
                provisioning_session_id=provisioning_session_id,
            )
        if not owns_materialization:
            current = await self._workspace_service.get_owned_workspace(
                user_id=user.user_id,
                assistant_id=assistant_id,
            )
            current_state = str((current or {}).get("state") or "").strip()
            response = {
                "assistant_id": assistant_id,
                "state": current_state or workspace_state,
                "engine_kind": (current or workspace).get("engine_kind"),
                "current_sandbox_id": (current or {}).get("current_sandbox_id"),
                "provisioning_session_id": (current or {}).get(
                    "provisioning_session_id"
                ),
            }
            return AssistantWorkspaceAcquisition(
                workspace=current or workspace,
                owns_materialization=False,
                response=response,
            )
        current = await self._workspace_service.get_owned_workspace(
            user_id=user.user_id,
            assistant_id=assistant_id,
        )
        materializing = current or {
            **workspace,
            "state": "MATERIALIZING",
            "provisioning_session_id": provisioning_session_id,
        }
        response = {
            "assistant_id": assistant_id,
            "state": "MATERIALIZING",
            "engine_kind": materializing.get("engine_kind"),
            "provisioning_session_id": provisioning_session_id,
        }
        return AssistantWorkspaceAcquisition(
            workspace=materializing,
            owns_materialization=True,
            response=response,
        )

    async def _create_hidden_workspace_materializer(
        self,
        *,
        user: UserContext,
        assistant: dict[str, Any],
        assistant_id: str,
        provisioning_session_id: str,
    ) -> None:
        """Create the lifecycle Session used only by an explicit workspace wake."""

        try:
            await self._create_workspace_session(
                user=user, assistant=assistant, assistant_id=assistant_id,
                session_id=provisioning_session_id,
            )
        except BaseException as exc:
            mismatch = (
                isinstance(exc, APIError)
                and exc.code == "ASSISTANT_WORKSPACE_MATERIALIZER_IDENTITY_MISMATCH"
            )
            with contextlib.suppress(BaseException):
                await self._workspace_service.mark_materialization_failed(
                    user_id=user.user_id,
                    assistant_id=assistant_id,
                    provisioning_session_id=provisioning_session_id,
                    provisioning_sandbox_generation=None,
                    failure_phase=(
                        "session_identity_mismatch" if mismatch else "session_create_failed"
                    ),
                )
            raise

    async def _create_workspace_session(
        self,
        *,
        user: UserContext,
        assistant: dict[str, Any],
        assistant_id: str,
        session_id: str,
    ) -> None:
        """Create a hidden Session that prepares the workspace, not a conversation."""

        runtime_profile_name = str(assistant.get("runtime_profile_name") or "").strip()
        if not runtime_profile_name:
            raise APIError(
                code="ASSISTANT_INVALID",
                message=f"assistant={assistant_id} has no runtime_profile_name",
                status_code=500,
            )
        engine_kind = self._require_engine_kind(assistant)
        result = await self._session_lifecycle.create_session(
            user,
            permission_mode=(
                str(assistant.get("permission_mode_default") or "").strip()
                or None
            ),
            session_id=session_id,
            session_kind="assistant_chat",
            workspace_ref={
                "kind": "assistant",
                "user_id": user.user_id,
                "assistant_id": assistant_id,
                "engine_kind": engine_kind,
            },
            hidden=True,
            owner_type="assistant_workspace",
            owner_id=assistant_id,
        )
        if str(result.get("session_id") or "").strip() != session_id:
            raise APIError(
                code="ASSISTANT_WORKSPACE_MATERIALIZER_IDENTITY_MISMATCH",
                message=(
                    "Assistant workspace materializer did not use its claimed "
                    "Session identity"
                ),
                status_code=500,
            )

    async def _complete_hibernation_release(
        self,
        *,
        user_id: str,
        assistant_id: str,
        sandbox_id: str,
    ) -> dict[str, Any]:
        """Stop native writers and save after workspace admission is closed.

        Before RECOVERY_REQUIRED, recovery repeats the engine's save barrier.
        After it, the native state is durable and only destruction remains.
        """
        if self._runtime_manager is None:
            raise APIError(
                code="ASSISTANT_RUNTIME_MANAGER_UNAVAILABLE",
                message="cannot hibernate assistant workspace without runtime manager",
                status_code=500,
            )
        box = None
        phase = "runtime_identity"
        try:
            workspace = await self._workspace_service.get_owned_workspace(
                user_id=user_id,
                assistant_id=assistant_id,
            )
            identity = normalize_runtime_identity((workspace or {}).get("runtime_identity"))
            if identity is None:
                raise ValueError("workspace has no valid runtime identity")
            phase = "engine_capability"
            adapter = get_engine_adapter(self._require_engine_kind(workspace or {}))
            phase = "sandbox_connect"
            box = await self._runtime_manager.connect_sandbox_only(sandbox_id)
            phase = "native_state_save"
            await adapter.quiesce_and_save_runtime_state(box, runtime_identity=identity)
        except Exception as exc:
            data = exc.data if isinstance(exc, APIError) else None
            if isinstance(data, dict) and isinstance(data.get("phase"), str):
                phase = data["phase"]
            raise APIError(
                code="ASSISTANT_WORKSPACE_CONVERGENCE_FAILED",
                message=(
                    f"assistant={assistant_id} hibernation stopped during {phase}; "
                    f"sandbox {sandbox_id} is retained"
                ),
                status_code=503,
                data={"sandbox_id": sandbox_id, "retryable": True, "phase": phase},
            ) from exc
        finally:
            close = getattr(box, "close", None) if box is not None else None
            if callable(close):
                with contextlib.suppress(Exception):
                    await close()

        owns_release = await self._workspace_service.mark_hibernation_release_required(
            user_id=user_id,
            assistant_id=assistant_id,
            sandbox_id=sandbox_id,
        )
        if not owns_release:
            current = await self._workspace_service.get_owned_workspace(
                user_id=user_id,
                assistant_id=assistant_id,
            )
            current_state = str((current or {}).get("state") or "").strip()
            current_sandbox_id = str(
                (current or {}).get("current_sandbox_id") or ""
            ).strip()
            if current_state in {"RECOVERY_REQUIRED", "HIBERNATING"}:
                return {
                    "assistant_id": assistant_id,
                    "hibernated": not current_sandbox_id,
                    "released": not current_sandbox_id,
                    "recovery_required": current_state == "RECOVERY_REQUIRED",
                    "previous_sandbox_id": sandbox_id,
                    "sandbox_id": current_sandbox_id or None,
                }
            raise APIError(
                code="ASSISTANT_WORKSPACE_HIBERNATE_CONFLICT",
                message=(
                    f"assistant={assistant_id} workspace changed while releasing "
                    f"sandbox {sandbox_id}; the newer transition was left untouched"
                ),
                status_code=409,
            )

        destruction = await self._runtime_manager.destroy_sandbox_by_id(sandbox_id)
        if not may_sever_last_name(destruction, sandbox_id=sandbox_id):
            return {
                "assistant_id": assistant_id,
                "hibernated": False,
                "released": False,
                "recovery_required": True,
                "previous_sandbox_id": sandbox_id,
                "sandbox_id": sandbox_id,
            }
        finished = await self._workspace_service.finish_hibernation(
            user_id=user_id,
            assistant_id=assistant_id,
            destroyed_sandbox_id=sandbox_id,
            expected_state="RECOVERY_REQUIRED",
        )
        if not finished:
            raise APIError(
                code="ASSISTANT_WORKSPACE_HIBERNATE_CONFLICT",
                message=(
                    f"sandbox {sandbox_id} was destroyed after release was recorded, "
                    f"but assistant={assistant_id} workspace moved concurrently"
                ),
                status_code=409,
            )
        logger.info(
            "assistant hibernate released durable workspace box: assistant=%s sandbox=%s",
            assistant_id,
            sandbox_id,
        )
        return {
            "assistant_id": assistant_id,
            "hibernated": True,
            "released": True,
            "recovery_required": False,
            "previous_sandbox_id": sandbox_id,
            "sandbox_id": None,
        }

    async def _stalled_materializer_session(
        self,
        provisioning_session_id: str,
        *,
        workspace: dict[str, Any],
    ) -> dict[str, Any] | None:
        """The materializer Session row when it has stopped driving, else None.

        A materializer cannot publish READY in three cases:

        * the row is gone — nothing will publish READY from it;
        * the row reached TERMINATED / DELETED — its failure tail ran and said
          so. Conclusive, no timing involved.
        * **the process carrying it may have died mid-startup.** A stale
          CREATING row leaves the workspace MATERIALIZING without a process
          that can finish it, which is the failure the claim must survive.

        There is no liveness signal for a process that is gone; the only thing
        the row can offer is that it has not been touched. So the third case is
        judged on staleness, deliberately and with the trade stated: the bound
        is derived from the sandbox READY timeout (which is the longest a
        healthy Session can legitimately go without a write) with generous
        headroom, so a slow-but-alive materializer is not stolen from. Being wrong
        here costs nothing dangerous on its own: taking over a materialization
        only starts a rebuild, and the box the old materializer may still hold is
        protected by the caller's separate requirement to prove it destroyed
        before claiming (see :meth:`_redrive_stalled_materialization`).
        """
        session = await self._sessions_repo.get_session(provisioning_session_id)
        if not isinstance(session, dict):
            if self._materializer_session_is_stale(workspace):
                return {"session_id": provisioning_session_id}
            return None
        state = str(session.get("state") or "").strip()
        if state in _TERMINAL_SESSION_STATES:
            return session
        if self._materializer_session_is_stale(session):
            return session
        return None

    def _materializer_session_is_stale(self, session: dict[str, Any]) -> bool:
        """Has this non-terminal materializer gone untouched past every bound?"""
        raw = str(session.get("updated_at") or "").strip()
        try:
            updated_at = parse_iso(raw) if raw else None
        except (TypeError, ValueError):
            updated_at = None
        if updated_at is None:
            # No timestamp to judge by. "I cannot tell" is not "it is dead", so
            # the materializer keeps its claim and the workspace keeps reporting
            # MATERIALIZING — the conservative direction for a takeover.
            return False
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        ready_timeout = int(
            getattr(load_astrabox_settings(), "sandbox_ready_timeout_seconds", 0) or 0
        )
        bound = max(
            _MATERIALIZATION_STALL_FLOOR_SECONDS,
            ready_timeout * _MATERIALIZATION_STALL_READY_TIMEOUT_MULTIPLE,
        )
        age = (datetime.now(timezone.utc) - updated_at).total_seconds()
        return age > bound

    async def _redrive_stalled_materialization(
        self,
        *,
        user_id: str,
        assistant_id: str,
        provisioning_session_id: str,
        stalled_session: dict[str, Any],
        provisioning_sandbox_generation: str | None,
    ) -> dict[str, Any] | None:
        """Claim a stalled materialization; return None once wake owns the rebuild.

        A non-None return is the posture to report instead of rebuilding: the
        dead materializer left a sandbox whose destruction is not confirmed, or a
        concurrent wake claimed the rebuild first. Rebuilding over an
        unconfirmed sandbox would strand a running box that nothing names —
        the workspace pointer is empty here, so the dead session's row is the
        last record of that sandbox's id.
        """
        leaked_sandbox_id = str(stalled_session.get("sandbox_id") or "").strip()
        stalled_posture = {
            "state": "MATERIALIZING",
            "provisioning_session_id": provisioning_session_id,
            "retryable": True,
        }
        if leaked_sandbox_id:
            # Fence publication before supplier cleanup. The durable pointer
            # retains the orphan even if this host dies during destruction.
            adopted = await self._workspace_service.adopt_undestroyed_sandbox(
                user_id=user_id,
                assistant_id=assistant_id,
                sandbox_id=leaked_sandbox_id,
                reason="stalled_materializer_cleanup",
                expected_owner={
                    "state": "MATERIALIZING",
                    "provisioning_session_id": provisioning_session_id,
                    "provisioning_sandbox_generation": provisioning_sandbox_generation,
                },
            )
            if not adopted:
                return stalled_posture
            released = await self._retry_recovery_destruction(
                user_id=user_id,
                assistant_id=assistant_id,
                workspace={"provisioning_session_id": provisioning_session_id},
                sandbox_id=leaked_sandbox_id,
            )
            if not released:
                return {
                    "state": "RECOVERY_REQUIRED",
                    "retryable": True,
                    "recovery_pending_sandbox_id": leaked_sandbox_id,
                }
            reopened = await self._workspace_service.reopen_materialization(
                user_id=user_id, assistant_id=assistant_id
            )
            return None if reopened else stalled_posture
        claimed = await self._workspace_service.claim_stalled_materialization(
            user_id=user_id,
            assistant_id=assistant_id,
            provisioning_session_id=provisioning_session_id,
            provisioning_sandbox_generation=provisioning_sandbox_generation,
            last_error=(
                str(stalled_session.get("last_error") or "").strip()
                or (
                    "assistant workspace materializer Session "
                    f"{provisioning_session_id} ended without publishing READY"
                )
            ),
        )
        if not claimed:
            return stalled_posture
        return None

    async def _retry_recovery_destruction(
        self,
        *,
        user_id: str,
        assistant_id: str,
        workspace: dict[str, Any],
        sandbox_id: str,
    ) -> bool:
        """Retry the pending destruction of a RECOVERY_REQUIRED workspace's
        sandbox; return True once the pointer has been released.

        Only a confirmed kill releases the pointer, because the pointer is the
        sandbox's last surviving name: released early, the box would run out
        its lease with nothing able to address it. An unconfirmed kill leaves
        the workspace exactly as it was — still RECOVERY_REQUIRED, still
        pointing at that sandbox — so the next wake retries.
        """
        if not workspace.get("post_commit_cleanup_pending"):
            result = await self._complete_hibernation_release(
                user_id=user_id, assistant_id=assistant_id, sandbox_id=sandbox_id,
            )
            return bool(result.get("released"))
        if self._runtime_manager is None:
            logger.warning(
                "assistant workspace recovery cannot retry the destruction "
                "without a runtime manager: assistant=%s sandbox=%s",
                assistant_id,
                sandbox_id,
            )
            return False
        try:
            destruction = await self._runtime_manager.destroy_sandbox_by_id(sandbox_id)
        except Exception:
            logger.warning(
                "assistant workspace recovery kill raised: assistant=%s sandbox=%s",
                assistant_id,
                sandbox_id,
                exc_info=True,
            )
            return False
        # The pointer is released only by a confirmed destruction of this exact
        # box. Checking the id as well as the outcome is what keeps a proof about
        # an earlier sandbox from releasing a pointer that has since moved.
        if not may_sever_last_name(destruction, sandbox_id=sandbox_id):
            logger.warning(
                "assistant workspace recovery kept the pointer: assistant=%s "
                "sandbox=%s outcome=%s (%s)",
                assistant_id,
                sandbox_id,
                destruction.outcome,
                destruction.detail,
            )
            return False
        return await self._workspace_service.release_recovered_sandbox(
            user_id=user_id,
            assistant_id=assistant_id,
            sandbox_id=sandbox_id,
        )

    async def hibernate_workspace(
        self, user: UserContext, assistant_id: str
    ) -> dict[str, Any]:
        """Save the native runtime state and release the workspace's box.

        HIBERNATING closes workspace admission; the engine then stops native
        writers and confirms database storage before the platform releases
        compute. File persistence is separate and requires an optional workspace
        volume. A MATERIALIZING workspace has no completed runtime to save, so
        hibernate only stops that unpublished orphan and refuses to forget an
        unconfirmed survivor.
        """
        await self._must_use_assistant(user, assistant_id)
        workspace = await self._workspace_service.get_owned_workspace(
            user_id=user.user_id,
            assistant_id=assistant_id,
        )
        previous_sandbox_id = (
            str((workspace or {}).get("current_sandbox_id") or "").strip()
            or None
        )
        provisioning_session_id = str(
            (workspace or {}).get("provisioning_session_id") or ""
        ).strip()
        workspace_state = str((workspace or {}).get("state") or "").strip()
        if previous_sandbox_id:
            hibernated_at = (
                str((workspace or {}).get("hibernated_at") or "").strip()
                or utcnow_iso()
            )
            if workspace_state == "READY":
                marked = await self._workspace_service.begin_hibernation(
                    user_id=user.user_id,
                    assistant_id=assistant_id,
                    sandbox_id=previous_sandbox_id,
                    hibernated_at=hibernated_at,
                )
                if not marked:
                    raise APIError(
                        code="ASSISTANT_WORKSPACE_HIBERNATE_CONFLICT",
                        message=(
                            f"assistant={assistant_id} workspace moved while "
                            f"hibernating sandbox {previous_sandbox_id}"
                        ),
                        status_code=409,
                    )
            elif workspace_state not in {"HIBERNATING", "RECOVERY_REQUIRED"}:
                raise APIError(
                    code="ASSISTANT_WORKSPACE_HIBERNATE_CONFLICT",
                    message=(
                        f"assistant={assistant_id} workspace cannot hibernate from "
                        f"state={workspace_state!r}"
                    ),
                    status_code=409,
                )
            if workspace_state == "RECOVERY_REQUIRED":
                released = await self._retry_recovery_destruction(
                    user_id=user.user_id,
                    assistant_id=assistant_id,
                    workspace=workspace or {},
                    sandbox_id=previous_sandbox_id,
                )
                if released:
                    released = await self._workspace_service.finish_hibernation(
                        user_id=user.user_id,
                        assistant_id=assistant_id,
                        destroyed_sandbox_id=None,
                        expected_state="RECOVERY_REQUIRED",
                    )
                return {
                    "assistant_id": assistant_id,
                    "hibernated": released,
                    "released": released,
                    "recovery_required": not released,
                    "previous_sandbox_id": previous_sandbox_id,
                    "sandbox_id": None if released else previous_sandbox_id,
                    "hibernated_at": (workspace or {}).get("hibernated_at"),
                }
            result = await self._complete_hibernation_release(
                user_id=user.user_id,
                assistant_id=assistant_id,
                sandbox_id=previous_sandbox_id,
            )
            result["hibernated_at"] = hibernated_at
            return result

        needs_destroy = bool(
            workspace_state == "MATERIALIZING" and provisioning_session_id
        )
        destruction: SandboxDestruction | None = None
        if needs_destroy:
            if self._runtime_manager is None:
                raise APIError(
                    code="ASSISTANT_RUNTIME_MANAGER_UNAVAILABLE",
                    message="cannot hibernate assistant workspace without runtime manager",
                    status_code=500,
                )
            # No fallback id to offer: the pointer is empty in this branch, so
            # the runtime is the only thing that names the materializer's box.
            destruction = await self._runtime_manager.terminate_runtime(
                provisioning_session_id
            )
        undestroyed = (
            destruction.leaked_sandbox_id if destruction is not None else None
        )
        if undestroyed:
            # The materializer's box outlived its Session and the workspace never
            # named it. Give it the pointer, which is the one place a later wake
            # will look.
            adopted = await self._workspace_service.adopt_undestroyed_sandbox(
                user_id=user.user_id,
                assistant_id=assistant_id,
                sandbox_id=undestroyed,
                reason="hibernate_materializing_sandbox_undestroyed",
            )
            logger.error(
                "assistant hibernate could not confirm the destruction of the "
                "sandbox its materializer built: assistant=%s sandbox=%s adopted=%s (%s)",
                assistant_id,
                undestroyed,
                adopted,
                destruction.detail if destruction is not None else "",
            )
            return {
                "assistant_id": assistant_id,
                "hibernated": False,
                "released": False,
                "recovery_required": bool(adopted),
                "previous_sandbox_id": None,
                "sandbox_id": undestroyed,
            }
        hibernated_at = utcnow_iso()
        ok = await self._workspace_service.finish_hibernation(
            user_id=user.user_id,
            assistant_id=assistant_id,
            destroyed_sandbox_id=None,
            expected_state=workspace_state or "HIBERNATING",
        )
        return {
            "assistant_id": assistant_id,
            "hibernated": ok,
            "released": bool(destruction is not None and destruction.confirmed),
            "recovery_required": False,
            "previous_sandbox_id": None,
            "sandbox_id": None,
        }

    async def destroy_workspace(
        self, user: UserContext, assistant_id: str
    ) -> dict[str, Any]:
        """Destroy the Assistant's sandbox; its next conversation builds a fresh one.

        The workspace is left RECOVERY_REQUIRED with no sandbox, which no
        watcher wakes, so nothing starts a box until the owner returns. As in
        :meth:`delete_assistant`, the answer claims destruction only once the
        kill of that exact box is confirmed; otherwise the workspace keeps
        pointing at it and the call fails retryably.
        """
        await self._must_use_assistant(user, assistant_id)
        workspace = await self._workspace_service.get_owned_workspace(
            user_id=user.user_id,
            assistant_id=assistant_id,
        )
        sandbox_id = str((workspace or {}).get("current_sandbox_id") or "").strip()
        ok = await self._workspace_service.mark_recovery_required(
            user_id=user.user_id,
            assistant_id=assistant_id,
            reason="explicit destroy_workspace",
        )
        if ok and sandbox_id:
            released = await self._retry_recovery_destruction(
                user_id=user.user_id,
                assistant_id=assistant_id,
                workspace=workspace or {},
                sandbox_id=sandbox_id,
            )
            if not released:
                raise APIError(
                    code="ASSISTANT_SANDBOX_UNDESTROYED",
                    message=(
                        f"assistant={assistant_id} still has sandbox {sandbox_id}, "
                        "whose destruction could not be confirmed; retry the destroy"
                    ),
                    status_code=409,
                    data={"sandbox_id": sandbox_id, "retryable": True},
                )
        return {"assistant_id": assistant_id, "destroyed": ok}

    async def start_conversation(
        self,
        user: UserContext,
        assistant_id: str,
        *,
        permission_mode: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        assistant = await self._must_use_assistant(user, assistant_id)
        engine_kind = self._require_engine_kind(assistant)
        surface = capabilities_for_engine_kind(engine_kind).assistant
        if surface is None or not surface.conversations:
            # Its runtime serves the owner through its own panel; channels,
            # schedules and other conversation starts all arrive here.
            raise APIError(
                code="ASSISTANT_CONVERSATIONS_UNSUPPORTED",
                message=(
                    f"assistant={assistant_id} runs engine_kind={engine_kind!r}, "
                    "which hosts no conversations; open its panel instead"
                ),
                status_code=409,
                data={"engine_kind": engine_kind},
            )
        runtime_profile_name = str(assistant.get("runtime_profile_name") or "").strip()
        if not runtime_profile_name:
            raise APIError(
                code="ASSISTANT_INVALID",
                message=f"assistant={assistant_id} has no runtime_profile_name",
                status_code=500,
            )
        effective_permission_mode = (
            str(permission_mode or "").strip()
            or str(assistant.get("permission_mode_default") or "").strip()
            or None
        )
        # The workspace_ref names the Assistant this conversation runs as. Its
        # engine_kind is the Assistant's, which cannot change once the
        # workspace is materialized (see _IMMUTABLE_AFTER_MATERIALIZE at the
        # top of this module).
        create_options: dict[str, Any] = {
            "permission_mode": effective_permission_mode,
            "session_kind": "assistant_chat",
            "workspace_ref": {
                "kind": "assistant",
                "user_id": user.user_id,
                "assistant_id": assistant_id,
                "engine_kind": engine_kind,
            },
        }
        if idempotency_key is not None:
            create_options["idempotency_key"] = idempotency_key
        return await self._session_lifecycle.create_session(user, **create_options)

    async def _must_use_assistant(
        self, user: UserContext, assistant_id: str
    ) -> dict[str, Any]:
        """Resolve an assistant the caller owns.

        Missing and foreign assistants share one non-disclosing 404 (the same
        policy as webhook mutations): existence must not leak across owners.
        """
        assistant = await self._catalog_repo.get_assistant(assistant_id)
        owner_id = str((assistant or {}).get("owner_id") or "").strip()
        if assistant is None or not owner_id or owner_id != user.user_id:
            raise APIError(
                code="ASSISTANT_NOT_FOUND",
                message=f"assistant={assistant_id} not found",
                status_code=404,
            )
        return assistant

    @staticmethod
    def _sanitize_assistant(doc: dict[str, Any] | None) -> dict[str, Any]:
        if not doc:
            return {}
        clean = dict(doc)
        clean.pop("deleted", None)
        clean.pop("version", None)
        clean.pop("credential_vault_ids", None)
        clean.pop("credentials_updated_by", None)
        clean.pop("credentials_updated_at", None)
        records = clean.pop("owner_secrets", None) or {}
        clean["runtime"] = _runtime_surface(str(doc.get("engine_kind") or ""), records)
        return clean


def engine_takes_mcp_servers(engine_kind: str) -> bool:
    """Whether an Assistant on this runtime is given MCP servers, connectors included."""

    from astrabox.core.service.orchestrator.engine.extensions import (
        accepted_configuration_inputs,
    )

    return "mcp_servers" in accepted_configuration_inputs(
        capabilities_for_engine_kind(engine_kind).extensions
    )


def _runtime_surface(engine_kind: str, records: dict[str, Any]) -> dict[str, Any] | None:
    """How the Assistant's runtime serves its owner, for the console to render.

    ``None`` when the engine is not installed in this deployment.
    """

    from astrabox.core.service.orchestrator.engine.registry import EngineKindNotRegistered

    try:
        surface = capabilities_for_engine_kind(engine_kind).assistant
    except EngineKindNotRegistered:
        return None
    if surface is None:
        return None
    panel_available = surface.panel is not None
    if (
        panel_available
        and surface.panel is not None
        and surface.panel.requires_secure_access
        and surface.conversations
        and not bool(getattr(load_astrabox_settings(), "sandbox_secure_access_enabled", False))
    ):
        # Hermes exposes both AstraBox-hosted conversations and a Webapp panel
        # that requires HTTPS OpenSandbox Secure Access. On direct-ingress
        # deployments, fall back cleanly to native conversations.
        panel_available = False
    return {
        "conversations": surface.conversations,
        "panel": panel_available,
        "panel_opens_in_new_tab": bool(
            panel_available and surface.panel and surface.panel.opens_in_new_tab
        ),
        "owner_secrets": [
            {
                "key": secret.key,
                "label": secret.label,
                "help": secret.help,
                "configured": secret.key in records,
                "updated_at": (records.get(secret.key) or {}).get("updated_at"),
                # The deployment's shared value stands in while the owner sets none.
                "deployment_default": bool(
                    secret.deployment_secret
                    and str(SecretProvider.get_secret(secret.deployment_secret) or "").strip()
                ),
                "required": secret.required,
            }
            for secret in surface.owner_secrets
        ],
    }


def _assistant_org_id(user: UserContext, assistant: dict[str, Any]) -> str:
    """The tenant whose catalog applies: the Assistant's, which its owner uses."""

    from astrabox.common.utils.user_context import default_org_id

    return (
        str(assistant.get("org_id") or "").strip()
        or str(getattr(user, "org_id", None) or "").strip()
        or default_org_id()
    )
