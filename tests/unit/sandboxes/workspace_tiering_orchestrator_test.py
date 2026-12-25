"""Unit tests for workspace tiering orchestrator and cold File Panel behavior."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext
from astrabox.core.service.orchestrator.runtime.storage import tiering
from astrabox.core.service.orchestrator.session_file_service import SessionFileService
from astrabox.seams.storage import (
    WorkspaceArchiveTooLargeError,
    WorkspaceColdArchive,
    WorkspaceManifest,
    WorkspaceManifestEntry,
)


class _InMemoryTierRepo:
    def __init__(self, rows: dict[str, dict[str, Any]] | None = None) -> None:
        self.rows: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (rows or {}).items()}
        self.live_owners: set[str] = set()
        self.events: list[str] = []

    async def get(self, wid: str) -> dict[str, Any] | None:
        row = self.rows.get(wid)
        return dict(row) if row is not None else None

    async def register_hot(
        self, wid: str, *, subject_kind: str, subject_id: str, storage_subpath: str
    ) -> dict[str, Any]:
        row = self.rows.setdefault(
            wid,
            {
                "workspace_id": wid,
                "subject_kind": subject_kind,
                "subject_id": subject_id,
                "storage_subpath": storage_subpath,
                "tier_state": "hot",
                "generation": 0,
                "active_leases": 0,
            },
        )
        return dict(row)

    async def touch_active(self, wid: str) -> None:
        self.events.append(f"touch:{wid}")

    async def has_live_sandbox_owner(self, wid: str) -> bool:
        return wid in self.live_owners

    async def begin_cooling(self, wid: str, *, owner: str, lease_seconds: float) -> dict[str, Any] | None:
        _ = lease_seconds
        row = self.rows.get(wid)
        if row is None or row["tier_state"] not in {"hot", "cool_skipped"} or row.get("active_leases", 0) > 0:
            return None
        row["tier_state"] = "cooling"
        row["lease_owner"] = owner
        row["generation"] = int(row.get("generation", 0)) + 1
        return dict(row)

    async def complete_cooling(self, wid: str, *, owner: str, **fields: Any) -> bool:
        row = self.rows.get(wid)
        if row is None or row["tier_state"] != "cooling" or row.get("lease_owner") != owner:
            return False
        self.events.append(f"commit_cold:{wid}")
        row.update(tier_state="cold", lease_owner=None, cool_requested_at=None, **fields)
        return True

    async def mark_cool_skipped(self, wid: str, *, owner: str, reason: str) -> bool:
        row = self.rows.get(wid)
        if row is None or row.get("lease_owner") != owner:
            return False
        row.update(tier_state="cool_skipped", lease_owner=None, last_error=reason)
        return True

    async def abort_cooling(self, wid: str, *, owner: str, error: str) -> bool:
        row = self.rows.get(wid)
        if row is None or row.get("lease_owner") != owner:
            return False
        row.update(tier_state="hot", lease_owner=None, last_error=error)
        return True

    async def begin_hydration(self, wid: str, *, owner: str, lease_seconds: float) -> dict[str, Any] | None:
        _ = lease_seconds
        row = self.rows.get(wid)
        if row is None or row["tier_state"] != "cold":
            return None
        row["tier_state"] = "hydrating"
        row["lease_owner"] = owner
        return dict(row)

    async def complete_hydration(self, wid: str, *, owner: str) -> bool:
        row = self.rows.get(wid)
        if row is None or row["tier_state"] != "hydrating" or row.get("lease_owner") != owner:
            return False
        row.update(tier_state="hot", lease_owner=None)
        return True

    async def abort_hydration(self, wid: str, *, owner: str, error: str) -> bool:
        row = self.rows.get(wid)
        if row is None or row.get("lease_owner") != owner:
            return False
        row.update(tier_state="cold", lease_owner=None, last_error=error)
        return True

    async def list_cooling_candidates(self, *, idle_cutoff: datetime, limit: int = 16) -> list[dict[str, Any]]:
        _ = idle_cutoff, limit
        return [dict(r) for r in self.rows.values() if r["tier_state"] == "hot" and r.get("active_leases", 0) == 0]

    async def list_expired_cold_archives(self, *, now: datetime, limit: int = 32) -> list[dict[str, Any]]:
        _ = now, limit
        return [dict(r) for r in self.rows.values() if r["tier_state"] == "cold" and r.get("cold_expires_at")]

    async def mark_cold_purged(self, wid: str, *, owner: str) -> bool:
        _ = owner
        row = self.rows.get(wid)
        if row is None or row["tier_state"] != "cold":
            return False
        row.update(tier_state="cold_purged", archive_key=None, manifest_key=None)
        return True


class _FakeTierStorage:
    supports_tiering = True

    def __init__(self, events: list[str], *, hot_root: Path | None = None) -> None:
        self.events = events
        self.hot_root = hot_root
        self.too_large = False
        self.fail_cool = False
        self.deleted_keys: list[tuple[str | None, str | None]] = []
        self.manifest: WorkspaceManifest | None = None

    async def cool_workspace(
        self, workspace_id: str, *, storage_subpath: str, generation: int, max_bytes: int
    ) -> WorkspaceColdArchive:
        _ = storage_subpath
        if self.too_large:
            raise WorkspaceArchiveTooLargeError(workspace_id, max_bytes + 1, max_bytes)
        if self.fail_cool:
            raise RuntimeError("s3 unavailable")
        self.events.append(f"upload:{workspace_id}")
        return WorkspaceColdArchive(
            archive_key=f"cold/{workspace_id}/gen-{generation}/workspace.tar.zst",
            manifest_key=f"cold/{workspace_id}/gen-{generation}/manifest.json",
            archive_sha256="a" * 64,
            archive_bytes=128,
            total_bytes=256,
            file_count=3,
            compression="zstd",
        )

    async def remove_hot_workspace(self, workspace_id: str, *, storage_subpath: str) -> None:
        _ = storage_subpath
        self.events.append(f"remove_hot:{workspace_id}")

    async def hydrate_workspace(self, workspace_id: str, **_kwargs: Any) -> None:
        self.events.append(f"hydrate:{workspace_id}")

    async def read_cold_manifest(self, workspace_id: str, *, manifest_key: str) -> WorkspaceManifest:
        _ = workspace_id, manifest_key
        assert self.manifest is not None
        return self.manifest

    async def delete_cold_archive(
        self, workspace_id: str, *, archive_key: str | None, manifest_key: str | None
    ) -> None:
        _ = workspace_id
        self.deleted_keys.append((archive_key, manifest_key))

    def resolve_hot_workspace_path(self, storage_subpath: str) -> Path | None:
        if self.hot_root is None:
            return None
        return self.hot_root / storage_subpath.lstrip("/")


async def test_cool_commits_cold_before_removing_hot_and_skips_live_or_oversized() -> None:
    repo = _InMemoryTierRepo(
        {
            "ws-ok": {
                "workspace_id": "ws-ok",
                "tier_state": "hot",
                "active_leases": 0,
                "storage_subpath": "workspaces/ws-ok/workspace",
                "generation": 0,
            }
        }
    )
    storage = _FakeTierStorage(repo.events)

    assert await tiering.cool_workspace_once("ws-ok", repo=repo, storage=storage, max_bytes=1024) == "cooled"  # type: ignore[arg-type]
    assert repo.events == ["upload:ws-ok", "commit_cold:ws-ok", "remove_hot:ws-ok"]
    assert repo.rows["ws-ok"]["tier_state"] == "cold"

    # Live sandbox owner blocks cooling.
    repo.rows["ws-live"] = {
        "workspace_id": "ws-live",
        "tier_state": "hot",
        "active_leases": 0,
        "storage_subpath": "workspaces/ws-live/workspace",
    }
    repo.live_owners.add("ws-live")
    assert await tiering.cool_workspace_once("ws-live", repo=repo, storage=storage, max_bytes=1024) == "busy"  # type: ignore[arg-type]
    assert repo.rows["ws-live"]["tier_state"] == "hot"

    # Oversized workspace marks cool_skipped without deleting hot data.
    repo.rows["ws-big"] = {
        "workspace_id": "ws-big",
        "tier_state": "hot",
        "active_leases": 0,
        "storage_subpath": "workspaces/ws-big/workspace",
    }
    storage.too_large = True
    assert (
        await tiering.cool_workspace_once("ws-big", repo=repo, storage=storage, max_bytes=1024)  # type: ignore[arg-type]
        == "skipped_too_large"
    )
    assert repo.rows["ws-big"]["tier_state"] == "cool_skipped"
    assert "remove_hot:ws-big" not in repo.events

    # Upload failure reverts cooling back to hot.
    repo.rows["ws-err"] = {
        "workspace_id": "ws-err",
        "tier_state": "hot",
        "active_leases": 0,
        "storage_subpath": "workspaces/ws-err/workspace",
    }
    storage.too_large = False
    storage.fail_cool = True
    assert await tiering.cool_workspace_once("ws-err", repo=repo, storage=storage, max_bytes=1024) == "failed"  # type: ignore[arg-type]
    assert repo.rows["ws-err"]["tier_state"] == "hot"


async def test_ensure_workspace_hot_hydrates_cold_and_refuses_purged() -> None:
    repo = _InMemoryTierRepo(
        {
            "ws-cold": {
                "workspace_id": "ws-cold",
                "tier_state": "cold",
                "archive_key": "k/a",
                "archive_sha256": "s",
                "compression": "zstd",
                "storage_subpath": "workspaces/ws-cold/workspace",
            },
            "ws-gone": {
                "workspace_id": "ws-gone",
                "tier_state": "cold_purged",
                "storage_subpath": "workspaces/ws-gone/workspace",
            },
        }
    )
    storage = _FakeTierStorage(repo.events)
    await tiering.ensure_workspace_hot(
        "ws-cold",
        subject_kind="deployment_conversation",
        subject_id="sess-1",
        storage_subpath="workspaces/ws-cold/workspace",
        repo=repo,  # type: ignore[arg-type]
        storage=storage,
    )
    assert repo.rows["ws-cold"]["tier_state"] == "hot"
    assert repo.events == ["hydrate:ws-cold"]

    with pytest.raises(APIError) as exc_info:
        await tiering.ensure_workspace_hot(
            "ws-gone",
            subject_kind="deployment_conversation",
            subject_id="sess-2",
            storage_subpath="workspaces/ws-gone/workspace",
            repo=repo,  # type: ignore[arg-type]
            storage=storage,
        )
    assert exc_info.value.status_code == 410
    assert exc_info.value.code == "WORKSPACE_ARCHIVED_EXPIRED"


async def test_reconcile_workspace_tiers_cools_and_purges_expired() -> None:
    repo = _InMemoryTierRepo(
        {
            "ws-idle": {
                "workspace_id": "ws-idle",
                "tier_state": "hot",
                "active_leases": 0,
                "storage_subpath": "workspaces/ws-idle/workspace",
            },
            "ws-exp": {
                "workspace_id": "ws-exp",
                "tier_state": "cold",
                "archive_key": "old/a",
                "manifest_key": "old/m",
                "cold_expires_at": datetime.now(timezone.utc).isoformat(),
            },
        }
    )
    storage = _FakeTierStorage(repo.events)
    summary = await tiering.reconcile_workspace_tiers(repo=repo, storage=storage)  # type: ignore[arg-type]
    assert summary["workspaces_cooled"] == 1
    assert summary["cold_archives_purged"] == 1
    assert repo.rows["ws-exp"]["tier_state"] == "cold_purged"
    assert storage.deleted_keys == [("old/a", "old/m")]


async def test_session_file_service_lists_cold_manifest_and_hydrates_on_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hot_root = tmp_path / "hot"
    ws_dir = hot_root / "workspaces" / "ws-cold" / "workspace"
    ws_dir.mkdir(parents=True)
    (ws_dir / "report.txt").write_text("cold file content", encoding="utf-8")

    repo = _InMemoryTierRepo(
        {
            "ws-cold": {
                "workspace_id": "ws-cold",
                "subject_kind": "deployment_conversation",
                "subject_id": "sess-1",
                "tier_state": "cold",
                "archive_key": "k/a",
                "manifest_key": "k/m",
                "archive_sha256": "s",
                "compression": "zstd",
                "storage_subpath": "workspaces/ws-cold/workspace",
            }
        }
    )
    storage = _FakeTierStorage(repo.events, hot_root=hot_root)
    storage.manifest = WorkspaceManifest(
        workspace_id="ws-cold",
        generation=1,
        total_bytes=17,
        file_count=1,
        created_at="2026-12-24T00:00:00+00:00",
        entries=(
            WorkspaceManifestEntry(path="docs", name="docs", kind="directory"),
            WorkspaceManifestEntry(path="docs/readme.md", name="readme.md", kind="file", size=10),
            WorkspaceManifestEntry(path="report.txt", name="report.txt", kind="file", size=17),
        ),
    )

    monkeypatch.setattr("astrabox.seams.storage.storage_provider", lambda: storage)
    monkeypatch.setattr(
        "astrabox.persistence.repository.workspace_tier_repository.WorkspaceTierRepository",
        lambda: repo,
    )
    monkeypatch.setattr(tiering, "WorkspaceTierRepository", lambda: repo)

    session_doc = {
        "session_id": "sess-1",
        "user_id": "u1",
        "session_kind": "agent_chat",
        "workspace_id": "ws-cold",
        "sandbox_id": None,
        "runtime_identity": {"file_root_dir": "/workspace"},
    }

    class _FakeSessionsRepo:
        async def get_session(self, _sid: str) -> dict[str, Any]:
            return session_doc

    class _ForbidRuntimeManager:
        async def connect_sandbox_only(self, _sb: str) -> Any:
            raise AssertionError("cold list_entries must not connect/wake a sandbox")

    svc = SessionFileService(
        sessions_repo=_FakeSessionsRepo(),
        agent_repo=object(),
        runtime_manager=_ForbidRuntimeManager(),
    )
    user = UserContext(user_id="u1")

    root_listing = await svc.list_entries(user, "sess-1")
    assert root_listing["storage_tier"] == "cold"
    assert [e["name"] for e in root_listing["entries"]] == ["docs", "report.txt"]

    nested = await svc.list_entries(user, "sess-1", path="/workspace/docs")
    assert [e["path"] for e in nested["entries"]] == ["/workspace/docs/readme.md"]

    with pytest.raises(APIError) as exc_info:
        await svc.list_entries(user, "sess-1", path="/workspace/missing")
    assert exc_info.value.status_code == 404

    download = await svc.download_file(user, "sess-1", path="/workspace/report.txt")
    chunks = [chunk async for chunk in download]
    await download.aclose()
    assert b"".join(chunks) == b"cold file content"
    assert repo.events == ["hydrate:ws-cold"]
    assert repo.rows["ws-cold"]["tier_state"] == "hot"
