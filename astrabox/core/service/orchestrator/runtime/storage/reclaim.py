"""Dual-channel reclamation of unclaimed prewarmed conversation workspaces."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import socket
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.core.service.orchestrator.runtime.sandbox_client import get_underlying_sandbox
from astrabox.persistence.repository.prepared_workspace_repository import (
    PreparedWorkspaceRepository,
)
from astrabox.seams.sandbox import (
    SANDBOX_LIFECYCLE_PROBE_NOT_FOUND,
    SandboxBackendDisabled,
    sandbox_for_name,
)
from astrabox.seams.storage import WorkspaceReclaimRequest, storage_provider

logger = get_logger(__name__)

_LIVE_CLEANUP_TIMEOUT_SECONDS = 60.0
_STALE_PROVISIONING_SECONDS = 600.0
_STALE_READY_MARGIN_SECONDS = 300.0
_OWNED_REFUSAL_RETRY_SECONDS = 86400.0
_MAX_OFFLINE_BACKOFF_SECONDS = 3600.0

_EMPTY_DIR_SCRIPT = (
    "import os, shutil, sys\n"
    "paths = sys.argv[1:]\n"
    "if not paths:\n"
    "    raise SystemExit('no box_paths provided')\n"
    "for p in paths:\n"
    "    if not os.path.isabs(p) or p == '/' or os.path.islink(p) or not os.path.isdir(p):\n"
    "        raise SystemExit(f'invalid workspace directory: {p!r}')\n"
    "    with os.scandir(p) as it:\n"
    "        for entry in it:\n"
    "            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):\n"
    "                os.unlink(entry.path)\n"
    "            else:\n"
    "                shutil.rmtree(entry.path)\n"
    "    leftover = os.listdir(p)\n"
    "    if leftover:\n"
    "        raise SystemExit(f'workspace directory not empty after cleanup: {p!r} ({len(leftover)} entries)')\n"
    "print('WORKSPACE_EMPTY_OK')\n"
)


def _reclaim_owner_id() -> str:
    host = socket.gethostname() or "host"
    return f"{host}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _error_summary(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


async def _close_sandbox_handle(handle: Any) -> None:
    for target in (get_underlying_sandbox(handle), handle):
        close = getattr(target, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                result = close()
                if asyncio.iscoroutine(result):
                    await result
            return


async def _empty_box_paths_in_sandbox(sandbox: Any, box_paths: Sequence[str]) -> None:
    """Delete all entries inside each mounted workspace directory and verify it is empty."""
    cleaned_paths = [str(path).strip() for path in box_paths if str(path).strip()]
    if not cleaned_paths:
        return
    for path in cleaned_paths:
        if not path.startswith("/") or path == "/":
            raise ValueError(f"refusing non-absolute or root workspace cleanup path: {path!r}")
    underlying = get_underlying_sandbox(sandbox)
    if underlying is None:
        raise RuntimeError("cannot empty workspace directory without a sandbox handle")
    quoted_args = " ".join(shlex.quote(path) for path in cleaned_paths)
    command = f"python3 -c {shlex.quote(_EMPTY_DIR_SCRIPT)} {quoted_args}"
    result = await underlying.commands.run(
        command,
        timeout=_LIVE_CLEANUP_TIMEOUT_SECONDS,
    )
    exit_code = getattr(result, "exit_code", 0)
    stdout = str(getattr(result, "stdout", "") or "")
    stderr = str(getattr(result, "stderr", "") or "")
    if exit_code != 0 or "WORKSPACE_EMPTY_OK" not in stdout:
        detail = (stderr or stdout).strip()[:400]
        raise RuntimeError(
            f"workspace directory cleanup failed (exit_code={exit_code}): {detail}"
        )


async def reclaim_live_sandbox_workspace(
    *,
    backend: Any,
    sandbox_id: str,
    sandbox: Any | None = None,
    workspace_id: str | None = None,
    repository: PreparedWorkspaceRepository | None = None,
) -> bool:
    """Fast path: empty an unclaimed workspace through its still-live sandbox before kill.

    Acquires an atomic reclaim lease in ``prepared_workspaces`` first so a
    concurrent Session claim wins exclusively or refuses reclamation. If live
    cleanup fails for any reason, transitions the record to ``pending_reclaim``
    for the cross-replica dead-box reconciler.
    """
    sid = str(sandbox_id or "").strip()
    wid_arg = str(workspace_id or "").strip() or None
    backend_name = str(getattr(backend, "name", "") or "").strip()
    if not wid_arg and not (backend_name and sid):
        return False

    repo = repository if repository is not None else PreparedWorkspaceRepository()
    owner = _reclaim_owner_id()
    row = await repo.begin_reclaim(
        workspace_id=wid_arg,
        sandbox_backend=backend_name or None,
        sandbox_id=sid or None,
        owner=owner,
        lease_seconds=120.0,
    )
    if row is None:
        return False

    wid = str(row["workspace_id"])
    if await repo.is_workspace_owned_by_any_subject(wid):
        logger.error(
            "refusing live workspace reclaim for owned workspace_id=%s sandbox=%s",
            wid,
            sid,
        )
        await repo.mark_pending_reclaim(
            wid,
            owner=owner,
            error="owned_by_subject_refusal",
            retry_after_seconds=_OWNED_REFUSAL_RETRY_SECONDS,
        )
        return False

    box_paths = tuple(str(path) for path in (row.get("box_paths") or ()) if str(path).strip())
    if not box_paths:
        await repo.mark_reclaimed(wid, owner=owner)
        return True

    connected_handle: Any = None
    target_sandbox = sandbox
    try:
        if target_sandbox is None:
            if not sid:
                raise RuntimeError("missing sandbox_id for live workspace cleanup")
            connected_handle = await backend.connect(sid)
            target_sandbox = connected_handle
        await _empty_box_paths_in_sandbox(target_sandbox, box_paths)
        await repo.mark_reclaimed(wid, owner=owner)
        logger.info(
            "reclaimed unclaimed workspace via live sandbox: workspace_id=%s sandbox_id=%s pool=%s",
            wid,
            sid,
            row.get("pool_name", ""),
        )
        return True
    except BaseException as exc:
        logger.warning(
            "live unclaimed workspace cleanup failed; scheduling offline reclaim: "
            "workspace_id=%s sandbox_id=%s error=%s",
            wid,
            sid,
            _error_summary(exc),
        )
        with contextlib.suppress(Exception):
            await repo.mark_pending_reclaim(
                wid,
                owner=owner,
                error=_error_summary(exc),
                retry_after_seconds=30.0,
            )
        if isinstance(exc, asyncio.CancelledError):
            raise
        return False
    finally:
        if connected_handle is not None:
            await _close_sandbox_handle(connected_handle)


async def reconcile_unclaimed_workspaces(
    *,
    repository: PreparedWorkspaceRepository | None = None,
    limit: int = 50,
) -> dict[str, int]:
    """Cross-replica dead-box fallback: reclaim unclaimed workspaces once their box is gone."""
    summary = {
        "unclaimed_workspaces_reclaimed": 0,
        "unclaimed_workspaces_reclaim_failed": 0,
        "unclaimed_workspaces_awaiting_sandbox_exit": 0,
        "unclaimed_workspaces_unsupported": 0,
    }
    if not load_astrabox_settings().sandbox_workspace_volume:
        return summary

    repo = repository if repository is not None else PreparedWorkspaceRepository()
    settings = load_astrabox_settings()
    now = datetime.now(timezone.utc)
    lease_seconds = int(getattr(settings, "sandbox_lease_seconds", 3600) or 3600)
    candidates = await repo.list_reclaimable(
        stale_provisioning_before=now - timedelta(seconds=_STALE_PROVISIONING_SECONDS),
        stale_ready_before=now - timedelta(seconds=lease_seconds + _STALE_READY_MARGIN_SECONDS),
        limit=limit,
    )
    if not candidates:
        return summary

    sem = asyncio.Semaphore(8)

    async def _reconcile_row(row: dict[str, Any]) -> tuple[int, int, int, int]:
        async with sem:
            wid = str(row["workspace_id"])
            backend_name = str(row.get("sandbox_backend") or "").strip()
            sandbox_id = str(row.get("sandbox_id") or "").strip()
            assignment_id = str(row.get("assignment_id") or "").strip()
            current_state = str(row.get("state") or "").strip()

            try:
                provider = sandbox_for_name(backend_name)
                # Never take a reclaim lease on a still-live provisioning/ready box;
                # doing so would race and lock out a valid Session claim.
                if current_state in {"provisioning", "ready"}:
                    if sandbox_id:
                        probe = await provider.probe(sandbox_id)
                        if probe.probe_status != SANDBOX_LIFECYCLE_PROBE_NOT_FOUND:
                            return 0, 0, 0, 0
                    elif assignment_id and bool(
                        getattr(provider, "supports_correlated_create", False)
                    ):
                        existing = await provider.find_sandbox_by_assignment(assignment_id)
                        if existing is not None:
                            return 0, 0, 0, 0
            except SandboxBackendDisabled as exc:
                logger.error(
                    "unclaimed workspace reclaim skipped (backend disabled): workspace_id=%s error=%s",
                    wid,
                    exc.message,
                )
                return 0, 1, 0, 0
            except Exception:
                logger.exception(
                    "unclaimed workspace pre-probe failed: workspace_id=%s sandbox_id=%s",
                    wid,
                    sandbox_id,
                )
                return 0, 1, 0, 0

            owner = _reclaim_owner_id()
            leased = await repo.begin_reclaim(
                workspace_id=wid,
                owner=owner,
                lease_seconds=180.0,
            )
            if leased is None:
                return 0, 0, 0, 0

            attempts = int(leased.get("reclaim_attempts") or 1)
            backoff_seconds = min(60.0 * (2 ** max(attempts - 1, 0)), _MAX_OFFLINE_BACKOFF_SECONDS)
            try:
                if await repo.is_workspace_owned_by_any_subject(wid):
                    logger.error(
                        "refusing offline reclaim for owned workspace_id=%s",
                        wid,
                    )
                    await repo.mark_pending_reclaim(
                        wid,
                        owner=owner,
                        error="owned_by_subject_refusal",
                        retry_after_seconds=_OWNED_REFUSAL_RETRY_SECONDS,
                    )
                    return 0, 0, 0, 0

                if sandbox_id:
                    probe = await provider.probe(sandbox_id)
                    if probe.probe_status != SANDBOX_LIFECYCLE_PROBE_NOT_FOUND:
                        await repo.mark_pending_reclaim(
                            wid,
                            owner=owner,
                            error="sandbox_still_alive",
                            retry_after_seconds=60.0,
                        )
                        return 0, 0, 1, 0

                storage = storage_provider(str(leased.get("storage_provider") or "").strip() or None)
                if not getattr(storage, "supports_workspace_reclaim", False):
                    await repo.mark_pending_reclaim(
                        wid,
                        owner=owner,
                        error="storage_provider_reclaim_unsupported",
                        retry_after_seconds=_MAX_OFFLINE_BACKOFF_SECONDS,
                    )
                    return 0, 0, 0, 1

                request = WorkspaceReclaimRequest(
                    workspace_id=wid,
                    storage_subpaths=tuple(
                        str(item) for item in (leased.get("storage_subpaths") or ())
                    ),
                    box_paths=tuple(str(item) for item in (leased.get("box_paths") or ())),
                    sandbox_backend=backend_name,
                    sandbox_id=sandbox_id or None,
                    pool_name=str(leased.get("pool_name") or ""),
                )
                done = await storage.reclaim_unclaimed_workspace(request)
                if done:
                    await repo.mark_reclaimed(wid, owner=owner)
                    logger.info(
                        "reclaimed unclaimed workspace offline: workspace_id=%s pool=%s attempts=%d",
                        wid,
                        leased.get("pool_name", ""),
                        attempts,
                    )
                    return 1, 0, 0, 0

                await repo.mark_pending_reclaim(
                    wid,
                    owner=owner,
                    error="storage_reclaim_returned_false",
                    retry_after_seconds=backoff_seconds,
                )
                return 0, 1, 0, 0
            except SandboxBackendDisabled as exc:
                logger.error(
                    "unclaimed workspace reclaim failed (backend disabled): workspace_id=%s error=%s",
                    wid,
                    exc.message,
                )
                with contextlib.suppress(Exception):
                    await repo.mark_pending_reclaim(
                        wid,
                        owner=owner,
                        error=exc.message,
                        retry_after_seconds=backoff_seconds,
                    )
                return 0, 1, 0, 0
            except Exception as exc:
                logger.exception(
                    "unclaimed workspace offline reclaim failed: workspace_id=%s",
                    wid,
                )
                with contextlib.suppress(Exception):
                    await repo.mark_pending_reclaim(
                        wid,
                        owner=owner,
                        error=_error_summary(exc),
                        retry_after_seconds=backoff_seconds,
                    )
                return 0, 1, 0, 0

    results = await asyncio.gather(*(_reconcile_row(row) for row in candidates))
    for reclaimed, failed, awaiting, unsupported in results:
        summary["unclaimed_workspaces_reclaimed"] += reclaimed
        summary["unclaimed_workspaces_reclaim_failed"] += failed
        summary["unclaimed_workspaces_awaiting_sandbox_exit"] += awaiting
        summary["unclaimed_workspaces_unsupported"] += unsupported
    return summary


__all__ = [
    "reclaim_live_sandbox_workspace",
    "reconcile_unclaimed_workspaces",
]
