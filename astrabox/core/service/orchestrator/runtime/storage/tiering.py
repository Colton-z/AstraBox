"""Orchestration for workspace cold/warm storage tiering."""

from __future__ import annotations

import asyncio
import os
import re
import socket
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.config.settings import get_settings
from astrabox.persistence.repository.workspace_tier_repository import (
    WorkspaceTierRepository,
)
from astrabox.seams.storage import WorkspaceArchiveTooLargeError, storage_provider

logger = get_logger(__name__)

_COOL_LEASE_SECONDS = 1800.0
_HYDRATE_LEASE_SECONDS = 600.0
_HYDRATE_POLL_SECONDS = 0.25
_WORKSPACE_SEGMENT_RE = re.compile(r"(?:^|/)workspaces/([A-Za-z0-9._@+:-]+)(?:/|$)")

_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def _worker_owner_id() -> str:
    host = socket.gethostname() or "host"
    return f"{host}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def tiering_enabled() -> bool:
    """Return True when the active storage provider supports cold/warm tiering."""
    try:
        provider = storage_provider()
    except Exception:
        return False
    return bool(getattr(provider, "supports_tiering", False))


def extract_workspace_id_from_subpath(storage_subpath: str) -> str | None:
    """Extract the workspace ID segment from ``.../workspaces/<workspace_id>[/...]``."""
    cleaned = str(storage_subpath or "").strip().lstrip("/")
    match = _WORKSPACE_SEGMENT_RE.search(cleaned)
    if match is None:
        return None
    wid = match.group(1)
    return wid if wid and wid not in {".", ".."} else None


def _expired_error(workspace_id: str) -> APIError:
    return APIError(
        code="WORKSPACE_ARCHIVED_EXPIRED",
        message=f"workspace {workspace_id!r} cold archive has expired and was purged",
        status_code=410,
    )


async def ensure_workspace_hot(
    workspace_id: str,
    *,
    subject_kind: str,
    subject_id: str,
    storage_subpath: str,
    repo: WorkspaceTierRepository | None = None,
    storage: Any | None = None,
    wait_timeout_seconds: float = 120.0,
) -> None:
    """Ensure ``workspace_id`` is materialized on hot storage, hydrating if cold."""
    provider = storage if storage is not None else storage_provider()
    if not bool(getattr(provider, "supports_tiering", False)):
        return
    tier_repo = repo if repo is not None else WorkspaceTierRepository()
    row = await tier_repo.get(workspace_id)
    if row is None:
        await tier_repo.register_hot(
            workspace_id,
            subject_kind=subject_kind,
            subject_id=subject_id,
            storage_subpath=storage_subpath,
        )
        return
    state = str(row.get("tier_state") or "")
    if state in {"hot", "cool_skipped"}:
        await tier_repo.touch_active(workspace_id)
        return
    if state == "cold_purged":
        raise _expired_error(workspace_id)

    deadline = asyncio.get_running_loop().time() + max(5.0, float(wait_timeout_seconds))
    owner = _worker_owner_id()
    while True:
        claimed = await tier_repo.begin_hydration(
            workspace_id,
            owner=owner,
            lease_seconds=_HYDRATE_LEASE_SECONDS,
        )
        if claimed is not None:
            archive_key = str(claimed.get("archive_key") or "").strip()
            archive_sha256 = str(claimed.get("archive_sha256") or "").strip()
            compression = str(claimed.get("compression") or "zstd").strip() or "zstd"
            target_subpath = str(claimed.get("storage_subpath") or storage_subpath).strip()
            if not archive_key:
                await tier_repo.abort_hydration(
                    workspace_id, owner=owner, error="missing cold archive_key"
                )
                raise APIError(
                    code="WORKSPACE_HYDRATION_FAILED",
                    message=f"workspace {workspace_id!r} has no cold archive to hydrate",
                    status_code=500,
                )
            try:
                await provider.hydrate_workspace(
                    workspace_id,
                    storage_subpath=target_subpath,
                    archive_key=archive_key,
                    archive_sha256=archive_sha256,
                    compression=compression,
                )
            except BaseException as exc:
                await tier_repo.abort_hydration(
                    workspace_id, owner=owner, error=f"{type(exc).__name__}: {exc}"
                )
                raise
            completed = await tier_repo.complete_hydration(workspace_id, owner=owner)
            if not completed:
                raise RuntimeError(
                    f"lost hydration lease while completing workspace {workspace_id!r}"
                )
            return

        current = await tier_repo.get(workspace_id)
        if current is None:
            await tier_repo.register_hot(
                workspace_id,
                subject_kind=subject_kind,
                subject_id=subject_id,
                storage_subpath=storage_subpath,
            )
            return
        cur_state = str(current.get("tier_state") or "")
        if cur_state in {"hot", "cool_skipped"}:
            await tier_repo.touch_active(workspace_id)
            return
        if cur_state == "cold_purged":
            raise _expired_error(workspace_id)
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(
                f"timed out waiting for workspace {workspace_id!r} hydration (state={cur_state!r})"
            )
        await asyncio.sleep(_HYDRATE_POLL_SECONDS)


async def cool_workspace_once(
    workspace_id: str,
    *,
    repo: WorkspaceTierRepository | None = None,
    storage: Any | None = None,
    max_bytes: int | None = None,
) -> str:
    """Attempt to archive and cool one idle workspace. Returns a status label."""
    provider = storage if storage is not None else storage_provider()
    if not bool(getattr(provider, "supports_tiering", False)):
        return "noop"
    tier_repo = repo if repo is not None else WorkspaceTierRepository()
    existing = await tier_repo.get(workspace_id)
    if existing is None or str(existing.get("tier_state") or "") not in {"hot", "cool_skipped"}:
        return "noop"
    if int(existing.get("active_leases") or 0) > 0:
        return "busy"
    if await tier_repo.has_live_sandbox_owner(workspace_id):
        return "busy"

    previous_archive_key = str(existing.get("archive_key") or "").strip() or None
    previous_manifest_key = str(existing.get("manifest_key") or "").strip() or None
    owner = _worker_owner_id()
    claimed = await tier_repo.begin_cooling(
        workspace_id, owner=owner, lease_seconds=_COOL_LEASE_SECONDS
    )
    if claimed is None:
        return "busy"

    # Re-check live sandbox owners after acquiring the cooling lease.
    if await tier_repo.has_live_sandbox_owner(workspace_id):
        await tier_repo.abort_cooling(
            workspace_id, owner=owner, error="live sandbox owner attached before archive"
        )
        return "busy"

    limit = (
        int(max_bytes)
        if max_bytes is not None
        else int(get_settings().workspace_archive_max_bytes)
    )
    storage_subpath = str(claimed.get("storage_subpath") or "").strip()
    generation = int(claimed.get("generation") or 1)
    try:
        archive = await provider.cool_workspace(
            workspace_id,
            storage_subpath=storage_subpath,
            generation=generation,
            max_bytes=limit,
        )
    except WorkspaceArchiveTooLargeError as exc:
        logger.warning(
            "workspace cooling skipped (over size limit): workspace=%s size=%d max=%d",
            workspace_id,
            exc.total_bytes,
            exc.max_bytes,
        )
        await tier_repo.mark_cool_skipped(workspace_id, owner=owner, reason=str(exc))
        return "skipped_too_large"
    except Exception as exc:
        logger.exception("workspace cooling failed: workspace=%s", workspace_id)
        await tier_repo.abort_cooling(
            workspace_id, owner=owner, error=f"{type(exc).__name__}: {exc}"
        )
        return "failed"

    committed = await tier_repo.complete_cooling(
        workspace_id,
        owner=owner,
        archive_key=archive.archive_key,
        manifest_key=archive.manifest_key,
        archive_sha256=archive.archive_sha256,
        archive_bytes=archive.archive_bytes,
        total_bytes=archive.total_bytes,
        file_count=archive.file_count,
        compression=archive.compression,
    )
    if not committed:
        logger.error("lost cooling lease before commit: workspace=%s", workspace_id)
        return "failed"

    # Hot directory is removed only after cold upload AND DB cold commit succeed.
    try:
        await provider.remove_hot_workspace(workspace_id, storage_subpath=storage_subpath)
    except Exception:
        logger.exception(
            "failed to remove hot directory after cold commit: workspace=%s subpath=%s",
            workspace_id,
            storage_subpath,
        )

    if previous_archive_key and previous_archive_key != archive.archive_key:
        try:
            await provider.delete_cold_archive(
                workspace_id,
                archive_key=previous_archive_key,
                manifest_key=(
                    previous_manifest_key
                    if previous_manifest_key != archive.manifest_key
                    else None
                ),
            )
        except Exception:
            logger.warning(
                "could not delete superseded cold archive: workspace=%s key=%s",
                workspace_id,
                previous_archive_key,
            )
    return "cooled"


async def reconcile_workspace_tiers(
    *,
    repo: WorkspaceTierRepository | None = None,
    storage: Any | None = None,
) -> dict[str, int]:
    """Cool idle/requested workspaces and purge expired cold archives."""
    summary = {
        "workspaces_cooled": 0,
        "workspaces_cool_skipped": 0,
        "workspaces_cool_failed": 0,
        "cold_archives_purged": 0,
    }
    provider = storage if storage is not None else storage_provider()
    if not bool(getattr(provider, "supports_tiering", False)):
        return summary
    tier_repo = repo if repo is not None else WorkspaceTierRepository()
    settings = get_settings()
    now = datetime.now(timezone.utc)
    idle_cutoff = now - timedelta(seconds=max(1, int(settings.workspace_cool_idle_seconds)))
    candidates = await tier_repo.list_cooling_candidates(idle_cutoff=idle_cutoff, limit=16)

    sem = asyncio.Semaphore(2)

    async def _cool(row: dict[str, Any]) -> str:
        async with sem:
            return await cool_workspace_once(
                str(row["workspace_id"]), repo=tier_repo, storage=provider
            )

    if candidates:
        outcomes = await asyncio.gather(*(_cool(row) for row in candidates))
        for outcome in outcomes:
            if outcome == "cooled":
                summary["workspaces_cooled"] += 1
            elif outcome == "skipped_too_large":
                summary["workspaces_cool_skipped"] += 1
            elif outcome == "failed":
                summary["workspaces_cool_failed"] += 1

    expired = await tier_repo.list_expired_cold_archives(now=now, limit=32)
    owner = _worker_owner_id()
    for row in expired:
        wid = str(row["workspace_id"])
        try:
            await provider.delete_cold_archive(
                wid,
                archive_key=str(row.get("archive_key") or "").strip() or None,
                manifest_key=str(row.get("manifest_key") or "").strip() or None,
            )
            if await tier_repo.mark_cold_purged(wid, owner=owner):
                summary["cold_archives_purged"] += 1
        except Exception:
            logger.exception("failed to purge expired cold archive: workspace=%s", wid)
    return summary


async def request_and_schedule_immediate_cool(workspace_id: str) -> None:
    """Persist immediate cool request and trigger a best-effort background cool."""
    wid = str(workspace_id or "").strip()
    if not wid or not tiering_enabled():
        return
    repo = WorkspaceTierRepository()
    await repo.request_immediate_cool(wid)

    async def _run() -> None:
        try:
            await cool_workspace_once(wid, repo=repo)
        except Exception:
            logger.exception("immediate workspace cool failed: workspace=%s", wid)

    task = asyncio.create_task(_run())
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


async def mark_workspace_deleted(workspace_id: str) -> None:
    """Mark a deleted session's workspace to retain its cold archive until expiry."""
    wid = str(workspace_id or "").strip()
    if not wid or not tiering_enabled():
        return
    retention = int(get_settings().workspace_cold_retention_seconds)
    repo = WorkspaceTierRepository()
    await repo.mark_delete_requested(wid, retention_seconds=float(retention))
