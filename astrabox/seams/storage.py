"""Storage seam — the ``StorageProvider`` contract and registry.

One provider owns the deployment's workspace medium. Dispatch is keyed by the
configured provider name (``ASTRABOX_STORAGE_PROVIDER``), and deliberately not
by which sandbox backend runs the box: where a workspace's files live is a
deployment decision about durability, so keying it to the backend would mean
changing sandbox runtime moved everyone's files, and a provider could only ever
be reached by a deployment running a same-named backend.

Reading a session's transcript back is not part of this seam: the conversation
transcript's authority is the configured database's durable mirror
(``persistence/repository/transcript_entry_repository.py``), which the backend
reads without the sandbox.

To add a provider: implement :class:`StorageProvider`, call
:func:`register_storage` at import, and advertise it under the
``astrabox.providers.storage`` entry-point group. An unknown name fails with
the registered names. When no name is configured, a sole registered provider
is selected; multiple providers require an explicit choice.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal, NamedTuple

#: Entry-point group an external package registers a storage backend under.
ENTRY_POINT_GROUP = "astrabox.providers.storage"

#: Sandbox metadata key carrying the storage assignment a box's persistent
#: workspace mounts were provisioned for. The platform writes it into the create
#: metadata and finds a box by it; a route may label its own per-box resources
#: with the same key.
WORKSPACE_ASSIGNMENT_METADATA_KEY = "astrabox.storage-assignment"

#: Sandbox metadata key marking a shared box whose conversation root is served
#: from ephemeral staging with per-conversation dynamic workspace sub-mounts.
WORKSPACE_DYNAMIC_SUBMOUNTS_METADATA_KEY = "astrabox.workspace-dynamic-submounts"

#: Storage subpath prefix denoting a dynamic ephemeral root served by a route.
DYNAMIC_ROOT_PREFIX = "@dynamic/"


def is_dynamic_root_subpath(subpath: str) -> bool:
    """Return True when ``subpath`` names a dynamic ephemeral root."""
    return str(subpath or "").startswith(DYNAMIC_ROOT_PREFIX)


def dynamic_root_leaf(subpath: str) -> str:
    """Extract and validate the single directory leaf of a dynamic root subpath."""
    text = str(subpath or "")
    if not text.startswith(DYNAMIC_ROOT_PREFIX):
        raise ValueError(f"not a dynamic root subpath: {subpath!r}")
    leaf = text[len(DYNAMIC_ROOT_PREFIX) :]
    parts = PurePosixPath(leaf)
    if (
        not leaf
        or "/" in leaf
        or leaf in {".", "..", ".mergerfs"}
        or parts.is_absolute()
        or str(parts) != leaf
    ):
        raise ValueError(f"invalid dynamic root leaf: {subpath!r}")
    return leaf


@dataclass(frozen=True)
class StorageMountPlan:
    """Backing filesystem and workspace paths supplied to a workspace route."""

    volume_name: str
    mounts: tuple[tuple[str, str], ...]


class WorkspaceArchiveTooLargeError(RuntimeError):
    """Raised when a workspace exceeds the configured cold-archive size limit."""

    def __init__(self, workspace_id: str, total_bytes: int, max_bytes: int) -> None:
        self.workspace_id = workspace_id
        self.total_bytes = total_bytes
        self.max_bytes = max_bytes
        super().__init__(
            f"workspace {workspace_id!r} exceeds archive limit "
            f"({total_bytes} > {max_bytes} bytes)"
        )


@dataclass(frozen=True)
class WorkspaceManifestEntry:
    """One directory entry captured in a cold workspace archive manifest."""

    path: str
    name: str
    kind: Literal["file", "directory", "symlink"]
    size: int = 0
    modified_at: str | None = None


@dataclass(frozen=True)
class WorkspaceManifest:
    """Lightweight directory listing stored beside a cold workspace archive."""

    workspace_id: str
    generation: int
    total_bytes: int
    file_count: int
    created_at: str
    entries: tuple[WorkspaceManifestEntry, ...]
    compression: str = "zstd"
    archive_key: str = ""
    archive_sha256: str = ""
    archive_bytes: int = 0


@dataclass(frozen=True)
class WorkspaceColdArchive:
    """Receipt returned after uploading a workspace archive and manifest."""

    archive_key: str
    manifest_key: str
    archive_sha256: str
    archive_bytes: int
    total_bytes: int
    file_count: int
    compression: str


@dataclass(frozen=True)
class WorkspaceReclaimRequest:
    """Backing target and context for reclaiming an unclaimed prepared workspace.

    ``storage_subpaths`` contains normalized relative volume subpaths without a
    leading ``/``.
    """

    workspace_id: str
    storage_subpaths: tuple[str, ...]
    box_paths: tuple[str, ...] = ()
    sandbox_backend: str = ""
    sandbox_id: str | None = None
    pool_name: str = ""


class WorkspaceRef(NamedTuple):
    """Which workspace, as the platform names it.

    The logical key names an Agent or Assistant and, when present, a
    conversation beneath it. Physical backing paths are planned separately
    from the durable ``workspace_id`` in ``runtime/storage/_scope.py``;
    this reference does not determine whether a persistent volume is enabled.

    The key is built here rather than by each provider, because two providers
    left to build their own would grow two key spaces for one concept.
    """

    subject_kind: str
    subject_id: str
    conversation_session_id: str | None = None

    def key(self) -> str:
        root = f"{_SUBJECT_ROOTS[self.subject_kind]}/{self.subject_id}"
        if self.conversation_session_id:
            return f"{root}/conversations/{self.conversation_session_id}"
        return root


#: One root per subject. A subject absent here is a product this seam does not
#: address, and asking for its key fails rather than inventing a root.
_SUBJECT_ROOTS = {"agent": "agents", "assistant": "assistants"}


class StorageProvider(ABC):
    """One storage medium, addressed by the name a deployment configures.

    Supply the backing filesystem and its workspace paths. How that medium
    reaches a box is the sandbox backend's :class:`WorkspaceRoute`; the
    platform owns box assignment and delivery ordering independently of which
    medium is selected. Writes reach the mounted medium without a per-turn
    copy or flush step.
    """

    name: str = ""
    #: Only pure read-only verifiers with no write or mount side effects may
    #: advertise True so workspace readiness can run concurrently with the route.
    supports_parallel_prepare: bool = False
    #: True when :meth:`reclaim_unclaimed_workspace` can delete an unclaimed
    #: workspace's backing files without needing a live sandbox mount.
    supports_workspace_reclaim: bool = False

    def validate_configuration(self) -> None:
        """Validate the selected provider's deployment requirements."""

    async def provision_mounts(
        self, assignment_id: str, mounts: tuple[tuple[str, str], ...]
    ) -> StorageMountPlan:
        """Provide backing resources to the sandbox backend's workspace route."""
        raise NotImplementedError(f"storage provider {self.name!r} cannot provision mounts")

    async def reclaim_unclaimed_workspace(
        self, request: WorkspaceReclaimRequest
    ) -> bool:
        """Delete backing files for a workspace confirmed never claimed by any owner.

        Called only after the platform verifies that the workspace was never
        bound to any Session, Assistant, or Agent runtime and that no sandbox
        mounts it. Returns True when the backing data is confirmed removed (or
        already absent), and False when this provider cannot reclaim offline.
        """
        _ = request
        return False

    async def reclaim_unclaimed_workspaces(
        self, requests: Sequence[WorkspaceReclaimRequest]
    ) -> Mapping[str, bool]:
        """Delete backing files for a batch of confirmed-unclaimed workspaces.

        Returns a mapping of ``workspace_id -> True`` for workspaces confirmed
        removed (or already absent), and ``False`` otherwise. Providers that
        only override :meth:`reclaim_unclaimed_workspace` inherit a sequential
        fallback.
        """
        results: dict[str, bool] = {}
        for request in requests:
            results[request.workspace_id] = bool(
                await self.reclaim_unclaimed_workspace(request)
            )
        return results

    #: True when the provider supports cold/warm workspace tiering operations.
    supports_tiering: bool = False

    async def cool_workspace(
        self,
        workspace_id: str,
        *,
        storage_subpath: str,
        generation: int,
        max_bytes: int,
    ) -> WorkspaceColdArchive:
        """Archive a hot workspace to cold storage and upload its manifest."""
        raise NotImplementedError("this storage provider does not support workspace tiering")

    async def remove_hot_workspace(
        self,
        workspace_id: str,
        *,
        storage_subpath: str,
    ) -> None:
        """Remove a workspace's hot directory after its cold archive is committed."""
        raise NotImplementedError("this storage provider does not support workspace tiering")

    async def hydrate_workspace(
        self,
        workspace_id: str,
        *,
        storage_subpath: str,
        archive_key: str,
        archive_sha256: str,
        compression: str = "zstd",
    ) -> None:
        """Restore a cold workspace archive back into its hot directory."""
        raise NotImplementedError("this storage provider does not support workspace tiering")

    async def read_cold_manifest(
        self,
        workspace_id: str,
        *,
        manifest_key: str,
    ) -> WorkspaceManifest:
        """Read a cold workspace's manifest without waking a sandbox."""
        raise NotImplementedError("this storage provider does not support workspace tiering")

    async def delete_cold_archive(
        self,
        workspace_id: str,
        *,
        archive_key: str | None,
        manifest_key: str | None,
    ) -> None:
        """Delete a cold workspace archive and manifest idempotently."""
        raise NotImplementedError("this storage provider does not support workspace tiering")

    def resolve_hot_workspace_path(self, storage_subpath: str) -> Path | None:
        """Return the local filesystem path for a hot workspace when directly accessible."""
        return None

    @abstractmethod
    async def prepare(
        self,
        ref: WorkspaceRef,
        *,
        box: Any,
        box_path: str,
        owner: str | None = None,
        group: str | None = None,
    ) -> None:
        """The workspace's files are present at `box_path`.

        Called for each planned mount during workspace preparation, before
        engine activation. The backend's workspace route separately verifies
        what it mounted, and binds an unassigned prepared entry before user
        input is delivered.

        `box` is the sandbox the orchestrator already holds. A provider whose
        medium the backend mounted has nothing to do with it; one that
        synchronizes reaches the box's files through it. The orchestrator learns
        nothing about the medium either way, which is the point — it hands over
        the box and the path and is told whether the workspace is there. A
        subject with more than one mount gets one call per path; `ref` names the
        subject, `box_path` names which of its directories this call is about.

        `owner` and `group` name the workload account that must be able to use
        the files. A provider that mounts has nothing to do with them — the
        medium arrived with its own ownership — while one that materializes
        files must hand them to that account, or the box boots with a workspace
        its own agent cannot write.

        A refusal means the box must not be used. An agent writing into the
        wrong directory looks exactly like an agent working.
        """

class WorkspaceRoute(ABC):
    """How one sandbox backend brings a storage medium into its boxes.

    A sandbox backend offers persistent workspaces by returning one from
    ``SandboxProvider.workspace_route()``. The platform keeps the workflow —
    which assignment a box gets, the order of provisioning, create, receipt,
    verification and binding, and when per-box resources may be released —
    and asks the box's own backend for each step. A route answers only how its
    runtime mounts: the bundled OpenSandbox backend routes through host
    mergerfs helpers; a platform that mounts its own storage at create time
    returns that mount as the create plan and has no per-box resources.

    Every method addresses a *storage assignment*: the platform's identity
    for one box's mounts, stable across a create that is retried.
    """

    #: The route can point an already created box at a workspace chosen after
    #: create (a prepared box claimed by a session that already has files).
    #: A route that cannot is never asked to: such a session gets a cold
    #: create carrying its own mounts.
    supports_late_binding: bool = False
    #: Only pure read-only route verifiers with no write or mount side effects
    #: may advertise True so readiness can run concurrently with StorageProvider.
    supports_parallel_prepare: bool = False
    #: The route can dynamically attach and detach per-conversation backing
    #: workspaces beneath an already-mounted shared root without recreating it.
    supports_dynamic_submounts: bool = False

    def validate_configuration(self) -> None:
        """Refuse at startup what the route needs and cannot reach."""

    @abstractmethod
    async def provision_mounts(
        self, assignment_id: str, backing: StorageMountPlan, *, sandbox_backend: str
    ) -> StorageMountPlan:
        """The volume and box paths a create of this backend mounts.

        Called before create. A route that creates per-box resources must
        leave a receipt that :meth:`unattached_mounts` reports, so a create
        that failed or never answered can still be released.
        """

    @abstractmethod
    async def attach_sandbox(
        self, assignment_id: str, *, sandbox_id: str, sandbox_backend: str
    ) -> None:
        """Record which box mounts an assignment. Idempotent; called again on replay."""

    @abstractmethod
    async def prepare(
        self,
        ref: WorkspaceRef,
        *,
        box: Any,
        box_path: str,
        owner: str | None = None,
        group: str | None = None,
    ) -> None:
        """Prove the box sees what this route mounted at ``box_path``.

        Called before engine activation, after the storage provider's own
        check. A refusal means the box must not be used.
        """

    async def bind(
        self, assignment_id: str, backing: StorageMountPlan, binding: str
    ) -> None:
        """Point a created box's mounts at ``binding``'s workspace, once, before delivery.

        Required when :attr:`supports_late_binding` is set.
        """
        raise NotImplementedError("this workspace route cannot bind after create")

    async def mount_subpath(
        self,
        assignment_id: str,
        *,
        box_root: str,
        relative_path: str,
        backing: StorageMountPlan,
        uid: int | None = None,
        gid: int | None = None,
    ) -> None:
        """Bind one conversation's backing workspace beneath a dynamic shared root."""
        raise NotImplementedError("this workspace route does not support dynamic submounts")

    async def unmount_subpath(
        self,
        assignment_id: str,
        *,
        box_root: str,
        relative_path: str,
    ) -> None:
        """Detach one conversation's dynamic submount beneath a shared root."""
        raise NotImplementedError("this workspace route does not support dynamic submounts")

    async def attached_mounts(self) -> list[tuple[str, str, str]]:
        """This installation's (storage assignment, sandbox backend, sandbox id) receipts."""
        return []

    async def unattached_mounts(self) -> list[tuple[str, str, datetime]]:
        """This installation's assignments no box was recorded for, with their age."""
        return []

    async def release_mounts(self, assignment_id: str) -> bool:
        """Release an assignment's per-box resources; never the backing data.

        Called only after the box is confirmed gone, or for an unattached
        assignment past its grace period. Returns False when the runtime is
        still letting go of the box (a backend can report a box gone while
        its container is still shutting down and mounts the view); the
        platform asks again on its next reconciliation. Raises when a consumer
        that is not going away still mounts the view.
        """
        return True


_PROVIDERS: dict[str, StorageProvider] = {}
_CONFIGURED: str = ""


def register_storage(name: str, provider: StorageProvider) -> None:
    """Register a storage provider under a name. Last registration wins."""
    _PROVIDERS[name.strip().lower()] = provider


def set_configured_storage_provider(name: str | None) -> None:
    """Publish the deployment's storage provider name.

    Called by the composition root at bootstrap with the settings value, which
    is the same shape :func:`astrabox.seams.sandbox.set_default_sandbox_backend`
    uses: the seam holds no opinion about configuration, and the composition
    root holds no opinion about providers.
    """
    global _CONFIGURED
    _CONFIGURED = str(name or "").strip().lower()


def storage_provider(name: str | None = None) -> StorageProvider:
    """Resolve a storage provider by name, defaulting to the configured one.

    Raises listing the registered names rather than falling back to any of them.
    A workspace written to the wrong medium is not a degraded success: the files
    are somewhere nobody will look for them, and nothing later can tell that
    from an empty workspace.
    """
    resolved = (name or _CONFIGURED or "").strip().lower()
    if not resolved and len(_PROVIDERS) == 1:
        # The unambiguous case, on the same terms as
        # :func:`astrabox.seams.sandbox.default_sandbox_backend`: with one
        # provider registered there is no second answer to choose wrongly
        # between. Two registered and none configured still fails.
        resolved = next(iter(_PROVIDERS))
    if not resolved:
        raise RuntimeError(
            "no storage provider configured; set ASTRABOX_STORAGE_PROVIDER "
            f"(registered: {sorted(_PROVIDERS)})"
        )
    provider = _PROVIDERS.get(resolved)
    if provider is None:
        raise RuntimeError(
            f"no StorageProvider registered under {resolved!r} "
            f"(registered: {sorted(_PROVIDERS)})"
        )
    return provider


__all__ = [
    "ENTRY_POINT_GROUP",
    "WORKSPACE_ASSIGNMENT_METADATA_KEY",
    "StorageProvider",
    "StorageMountPlan",
    "WorkspaceReclaimRequest",
    "WorkspaceRef",
    "WorkspaceRoute",
    "register_storage",
    "set_configured_storage_provider",
    "storage_provider",
]
