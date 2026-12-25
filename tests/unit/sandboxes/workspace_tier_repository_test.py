"""Real database verification for WorkspaceTierRepository and migration 0038."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.repository.workspace_tier_repository import (
    WorkspaceTierRepository,
)

pytestmark = pytest.mark.usefixtures("database")


async def test_workspace_tier_repository_cas_leases_and_retention() -> None:
    repo = WorkspaceTierRepository()
    wid = "ws-pg-tier-1"

    first = await repo.register_hot(
        wid,
        subject_kind="deployment_conversation",
        subject_id="sess-pg-1",
        storage_subpath="astrabox/workspaces/ws-pg-tier-1/workspace",
    )
    assert first["tier_state"] == "hot"
    assert first["generation"] == 0
    assert first["active_leases"] == 0

    again = await repo.register_hot(
        wid,
        subject_kind="deployment_conversation",
        subject_id="sess-pg-1",
        storage_subpath="astrabox/workspaces/ws-pg-tier-1/workspace",
    )
    assert again["workspace_id"] == wid

    assert await repo.acquire_active_lease(wid) is True
    assert await repo.begin_cooling(wid, owner="w1", lease_seconds=60.0) is None
    await repo.release_active_lease(wid)

    # Concurrent begin_cooling must produce exactly one winner.
    attempts = await asyncio.gather(
        repo.begin_cooling(wid, owner="w1", lease_seconds=60.0),
        repo.begin_cooling(wid, owner="w2", lease_seconds=60.0),
        repo.begin_cooling(wid, owner="w3", lease_seconds=60.0),
    )
    winners = [item for item in attempts if item is not None]
    assert len(winners) == 1
    winner_owner = str(winners[0]["lease_owner"])
    assert winners[0]["generation"] == 1

    # Wrong owner cannot commit cooling.
    assert (
        await repo.complete_cooling(
            wid,
            owner="wrong-owner",
            archive_key="cold/a",
            manifest_key="cold/m",
            archive_sha256="a" * 64,
            archive_bytes=10,
            total_bytes=20,
            file_count=1,
            compression="zstd",
        )
        is False
    )
    assert (
        await repo.complete_cooling(
            wid,
            owner=winner_owner,
            archive_key="cold/a",
            manifest_key="cold/m",
            archive_sha256="a" * 64,
            archive_bytes=10,
            total_bytes=20,
            file_count=1,
            compression="zstd",
        )
        is True
    )
    cold = await repo.get(wid)
    assert cold is not None and cold["tier_state"] == "cold"

    # Cannot acquire active lease while cold.
    assert await repo.acquire_active_lease(wid) is False

    # Hydrate back to hot.
    hydrating = await repo.begin_hydration(wid, owner="h1", lease_seconds=60.0)
    assert hydrating is not None and hydrating["tier_state"] == "hydrating"
    assert await repo.complete_hydration(wid, owner="h1") is True
    hot = await repo.get(wid)
    assert hot is not None and hot["tier_state"] == "hot"

    # Immediate cool ordering puts requested rows before idle rows.
    await repo.register_hot(
        "ws-pg-idle",
        subject_kind="deployment_conversation",
        subject_id="sess-pg-idle",
        storage_subpath="astrabox/workspaces/ws-pg-idle/workspace",
    )
    assert await repo.request_immediate_cool(wid) is True
    candidates = await repo.list_cooling_candidates(
        idle_cutoff=datetime.now(timezone.utc) + timedelta(seconds=5),
        limit=10,
    )
    assert candidates[0]["workspace_id"] == wid

    # Cool again, request deletion with 0s retention, verify expired archive GC.
    cooling2 = await repo.begin_cooling(wid, owner="w-final", lease_seconds=60.0)
    assert cooling2 is not None
    assert (
        await repo.complete_cooling(
            wid,
            owner="w-final",
            archive_key="cold/a2",
            manifest_key="cold/m2",
            archive_sha256="b" * 64,
            archive_bytes=12,
            total_bytes=24,
            file_count=2,
            compression="zstd",
        )
        is True
    )
    assert await repo.mark_delete_requested(wid, retention_seconds=0.0) is True
    expired = await repo.list_expired_cold_archives(
        now=datetime.now(timezone.utc) + timedelta(seconds=5),
        limit=10,
    )
    assert [row["workspace_id"] for row in expired] == [wid]
    assert await repo.mark_cold_purged(wid, owner="gc-1") is True
    purged = await repo.get(wid)
    assert purged is not None
    assert purged["tier_state"] == "cold_purged"
    assert purged["archive_key"] is None
    assert purged["manifest_key"] is None


async def test_has_live_sandbox_owner_detects_bound_session() -> None:
    tier_repo = WorkspaceTierRepository()
    sessions = SessionRepository()
    wid = "ws-pg-live-owner"
    await tier_repo.register_hot(
        wid,
        subject_kind="deployment_conversation",
        subject_id="sess-live-1",
        storage_subpath=f"astrabox/workspaces/{wid}/workspace",
    )
    assert await tier_repo.has_live_sandbox_owner(wid) is False

    await sessions.create_session(
        {
            "session_id": "sess-live-1",
            "user_id": "owner-1",
            "session_kind": "agent_chat",
            "state": "READY",
            "workspace_id": wid,
            "sandbox_id": "sb-live-1",
        }
    )
    assert await tier_repo.has_live_sandbox_owner(wid) is True

    await sessions.update_session("sess-live-1", {"sandbox_id": None})
    assert await tier_repo.has_live_sandbox_owner(wid) is False
