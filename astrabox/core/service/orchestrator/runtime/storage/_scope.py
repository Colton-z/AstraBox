"""Storage scope objects and pure mount-planning helpers.

Stateless path math: no ``await``, no sandbox handle. Every function here is a
pure transformation of its own explicit parameters — the single source of truth
for where a subject's durable files live.

Storage paths are keyed by ``workspace_id``, independently of account names and
the Agent, Assistant or Session records that refer to the workspace. This keeps
the backing directory stable when a business record changes or is deleted.

This planner is the only thing that answers "where do this subject's files
live". The sandbox seam's `uses_create_oss_mounts = True` means "the create path
mounts this instead", so a create path that plans nothing leaves that flag
asserting a durability nothing provides — an empty overlay that reads exactly
like a working workspace.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.runtime.conversation_identity import (
    assistant_config_dir,
    assistant_workspace_dir,
    normalize_runtime_identity,
)
from astrabox.seams.storage import DYNAMIC_ROOT_PREFIX


def _template_default_repo(template: Any) -> Any:
    if isinstance(template, dict):
        return template.get("default_repo")
    return getattr(template, "default_repo", None)


def _safe_nas_segment(value: object, *, label: str) -> str:
    text = str(value or "").strip()
    if not text or not re.fullmatch(r"[A-Za-z0-9._@+:-]+", text):
        raise APIError(
            code="NAS_MOUNT_FAILED",
            message=f"unsafe NAS {label}: {text!r}",
            status_code=500,
        )
    return text


#: The only ``subject_kind`` values this planner recognises, kept as one tuple so
#: the unknown-kind error and any later exhaustiveness check share a source.
_KNOWN_SUBJECT_KINDS = (
    "deployment_conversation",
    "deployment_runtime",
    "assistant_runtime",
)


def workspace_storage_root(base: str, workspace_id: str) -> str:
    """Where a workspace lives on the medium, given its name.

    One function, because a second place composing this would be a second
    layout: a box built by one caller and rebuilt by another have to land on
    the same directory, and this is the only thing they share.
    """

    safe = _safe_nas_segment(workspace_id, label="workspace_id")
    return f"{str(base).rstrip('/')}/workspaces/{safe}"


def plan_subject_storage_mounts(
    *,
    subject_kind: str,
    settings: Any,
    workspace_id: str,
    agent_id: str | None = None,
    assistant_id: str | None = None,
    user_id: str | None = None,
    engine_kind: str | None = None,
    runtime_identity: dict[str, Any] | None = None,
) -> list[tuple[str, str]]:
    """The ``(box_path, storage_subpath)`` mounts for a runtime, by subject kind.

    One planner for every subject, so a deployment's files land in the same place
    whatever created the box — a cold create, a pool borrow, or a rebuild after
    the last one died.

    Every storage path sits under ``{base}/workspaces/{workspace_id}`` and names
    no Agent, Assistant or Session. Those are business records a developer
    creates and deletes, and the files under them are a user's to keep: a layout
    keyed by one leaves a tree that may not be deleted and cannot be attributed
    once the record is gone. The platform mints the name and the owning row
    points at it, so archiving is an operation over names the platform owns.

      - ``deployment_runtime`` — the whole conversations root at the profile's
        literal home prefix. One box serves many conversations of one Agent, and
        each conversation is a directory under that root.
      - ``deployment_conversation`` — this conversation's own workspace at the
        identity's ``workspace_source_dir``. That field is the PHYSICAL location
        (`conversation_identity` requires it under the home for an Agent-tenanted
        box, and equal to the visible workspace for a per-Session one), which is
        what makes one mount serve both tenancies without a bind.
      - ``assistant_runtime`` — one Assistant's workspace, with its live engine
        profile included when the deployment enables that mount.

    A ``subject_kind`` outside these raises rather than falling through to a
    default: a blank or misspelled kind that silently picked a path would put a
    user's files somewhere nothing later looks for them.
    """

    base = str(getattr(settings, "nas_base_path", "") or "").rstrip("/")
    if not base:
        raise APIError(
            code="NAS_MOUNT_FAILED",
            message=(
                "nas_base_path is required to plan durable storage for "
                f"subject_kind={subject_kind!r}"
            ),
            status_code=500,
        )
    kind = str(subject_kind or "").strip()
    root = workspace_storage_root(base, workspace_id)
    if kind == "deployment_runtime":
        # The root the profile's homes are rendered under, taken as the literal
        # prefix of `home_template` rather than assumed. A shared box serves
        # many conversations and a prepared one is created before any exists, so
        # nothing has rendered a home yet and the ROOT is the only mount that
        # can serve whichever conversation arrives.
        #
        # That is coarser than the per-conversation branch below, and the
        # difference is not free: mounting the root makes every conversation's
        # `.claude` durable as well, which the conversation branch deliberately
        # avoids. It is what a mount decided before its subject exists can
        # express, so it is taken knowingly rather than presented as the same
        # guarantee. The cost the measurement names is the medium's, not this
        # branch's: a block-backed claim does not incur it, a network one does.
        #
        # An administrator who configures a template with no literal prefix has
        # asked for something this cannot express, and is told so.
        return [(_agent_home_root(), root)]
    if kind == "deployment_conversation":
        identity = normalize_runtime_identity(runtime_identity)
        if not identity:
            raise APIError(
                code="NAS_MOUNT_FAILED",
                message=(
                    "deployment_conversation storage planning requires the "
                    "runtime identity that names the workspace"
                ),
                status_code=500,
            )
        # Mount only the workspace; adjacent engine state stays on the box's
        # disk. Native conversation state is mirrored to the platform database
        # and restored independently of this optional workspace volume.
        return [(str(identity["workspace_source_dir"]), f"{root}/workspace")]
    if kind == "assistant_runtime":
        # Native/profile snapshots retain engine state independently of these
        # mounts. A deployment may keep live SQLite on the sandbox filesystem
        # while routing only user workspace files through persistent storage.
        engine = str(engine_kind or "").strip()
        if not engine:
            raise APIError(
                code="NAS_MOUNT_FAILED",
                message=(
                    "assistant_runtime storage planning requires the Assistant's "
                    "engine_kind, whose profile renders its paths"
                ),
                status_code=500,
            )
        user, assistant = str(user_id or ""), str(assistant_id or "")
        mounts = [
            (assistant_workspace_dir(engine, user, assistant), f"{root}/workspace"),
        ]
        if settings.assistant_profile_on_workspace_volume:
            mounts.append((assistant_config_dir(engine, user, assistant), f"{root}/config"))
        return mounts
    raise APIError(
        code="NAS_MOUNT_FAILED",
        message=(
            f"unknown subject_kind {subject_kind!r}; expected one of "
            f"{_KNOWN_SUBJECT_KINDS}"
        ),
        status_code=500,
    )



def plan_dynamic_runtime_root() -> list[tuple[str, str]]:
    """Plan the ephemeral dynamic root for a shared Agent box."""
    root = _agent_home_root()
    leaf = PurePosixPath(root).name
    return [(root, f"{DYNAMIC_ROOT_PREFIX}{leaf}")]


def submount_paths_from_identity(
    runtime_identity: Mapping[str, Any] | None,
) -> tuple[str, str] | None:
    """Extract ``(box_root, relative_path)`` for a shared conversation workspace."""
    if not isinstance(runtime_identity, Mapping):
        return None
    home_dir = str(runtime_identity.get("home_dir") or "").strip()
    workspace_source_dir = str(runtime_identity.get("workspace_source_dir") or "").strip()
    if not home_dir or not workspace_source_dir:
        return None
    home_path = PurePosixPath(home_dir)
    source_path = PurePosixPath(workspace_source_dir)
    if not home_path.is_absolute() or not source_path.is_absolute():
        return None
    box_root_path = home_path.parent
    if box_root_path == PurePosixPath("/") or ".." in box_root_path.parts:
        return None
    try:
        rel = source_path.relative_to(box_root_path)
    except ValueError:
        return None
    if not rel.parts or any(part in {".", "..", ".mergerfs"} for part in rel.parts):
        return None
    return (str(box_root_path), str(rel))


async def plan_shared_conversation_submount(
    *,
    session_id: str,
    agent_id: str,
    runtime_identity: Mapping[str, Any],
    settings: Any | None = None,
    persisted_session: Mapping[str, Any] | None = None,
    workspace_id: str | None = None,
) -> tuple[str, str, str] | None:
    """Plan ``(box_root, relative_path, backing_subpath)`` for a shared conversation.

    Legacy shared sessions created before per-conversation dynamic mounts carry
    no ``sessions.workspace_id`` but already have a persisted ``linux_user``
    under the Agent's shared workspace root; they keep mounting that directory
    without requiring an offline migration.
    """
    from astrabox.common.utils.settings import load_astrabox_settings
    from astrabox.core.service.orchestrator.runtime.storage._identity import (
        WORKSPACE_ID_FIELD,
        ensure_workspace_id,
    )

    resolved_settings = settings if settings is not None else load_astrabox_settings()
    if not str(getattr(resolved_settings, "sandbox_workspace_volume", "") or "").strip():
        return None
    base = str(getattr(resolved_settings, "nas_base_path", "") or "").rstrip("/")
    if not base:
        raise APIError(
            code="NAS_MOUNT_FAILED",
            message="nas_base_path is required to plan shared conversation storage",
            status_code=500,
        )
    paths = submount_paths_from_identity(runtime_identity)
    if paths is None:
        raise APIError(
            code="NAS_MOUNT_FAILED",
            message=(
                f"shared conversation {session_id!r} carries no valid home/workspace "
                "paths for dynamic submounting"
            ),
            status_code=500,
        )
    box_root, relative_path = paths
    existing_wid = str(
        workspace_id or (persisted_session or {}).get(WORKSPACE_ID_FIELD) or ""
    ).strip()
    persisted_identity = (
        persisted_session.get("runtime_identity")
        if isinstance(persisted_session, Mapping)
        else None
    )
    is_legacy_shared_session = (
        not existing_wid
        and isinstance(persisted_identity, Mapping)
        and bool(str(persisted_identity.get("linux_user") or "").strip())
    )
    if is_legacy_shared_session and agent_id:
        from astrabox.persistence.repository.agent_repository import AgentRepository

        agent_row = await AgentRepository().get_agent(agent_id)
        agent_wid = str((agent_row or {}).get(WORKSPACE_ID_FIELD) or "").strip()
        if agent_wid:
            return (
                box_root,
                relative_path,
                f"{workspace_storage_root(base, agent_wid)}/{relative_path}",
            )
    resolved_wid = existing_wid or await ensure_workspace_id(
        subject_kind="deployment_conversation",
        session_id=session_id,
    )
    return (
        box_root,
        relative_path,
        f"{workspace_storage_root(base, resolved_wid)}/workspace",
    )


def _agent_home_root() -> str:
    """The literal directory an Agent conversation's home is rendered under.

    `home_template` is configuration, so this reads the template and takes the
    part before its first placeholder. A template that begins with one has no
    static root to mount, which is refused rather than guessed: a mount at the
    wrong root is a workspace nothing later looks in.
    """

    from astrabox.seams.sandbox import SANDBOX_TENANCY_AGENT
    from astrabox.core.service.orchestrator.engine.runtime_profiles import (
        composed_runtime_profile,
    )

    template = str(
        composed_runtime_profile("claude_code", SANDBOX_TENANCY_AGENT).home_template
        or ""
    )
    root = template.split("{", 1)[0].rstrip("/")
    if not root or root == "":
        raise APIError(
            code="NAS_MOUNT_FAILED",
            message=(
                "the Agent home template has no literal root to mount a prepared "
                f"box against: {template!r}"
            ),
            status_code=500,
        )
    return root
