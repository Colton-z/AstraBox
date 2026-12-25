"""Atomic state machine repository for workspace hot/cold tiering."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.config.settings import get_settings, validate_environment_name
from astrabox.persistence.sql import fetch_all, fetch_one, to_iso, transaction
from astrabox.persistence.sql.models.assistants import Assistant, AssistantWorkspace
from astrabox.persistence.sql.models.sandboxes import WorkspaceTier
from astrabox.persistence.sql.models.sessions import Session
from astrabox.persistence.sql.statements import insert_if_absent_primary_key

_TIERS = WorkspaceTier.__table__
_SESSIONS = Session.__table__
_ASSISTANTS = Assistant.__table__
_ASSISTANT_WORKSPACES = AssistantWorkspace.__table__


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        key: (to_iso(value) if isinstance(value, datetime) else value)
        for key, value in row.items()
    }


def _truncate_error(error: str | None) -> str | None:
    if error is None:
        return None
    text = str(error).strip()
    return text[:2000] if text else None


class WorkspaceTierRepository:
    """CAS-guarded persistence for workspace hot/cooling/cold/hydrating transitions."""

    def __init__(self, *, environment_name: str | None = None) -> None:
        self.environment_name = validate_environment_name(
            get_settings().environment_name if environment_name is None else environment_name
        )

    async def register_hot(
        self,
        workspace_id: str,
        *,
        subject_kind: str,
        subject_id: str,
        storage_subpath: str,
    ) -> dict[str, Any]:
        """Ensure a workspace tier row exists as hot and touch its activity timestamp."""
        wid = str(workspace_id or "").strip()
        if not wid:
            raise ValueError("workspace_id is required")
        now = _utcnow()
        values = {
            "workspace_id": wid,
            "environment_name": self.environment_name,
            "subject_kind": str(subject_kind or "").strip(),
            "subject_id": str(subject_id or "").strip(),
            "storage_subpath": str(storage_subpath or "").strip(),
            "tier_state": "hot",
            "generation": 0,
            "active_leases": 0,
            "lease_owner": None,
            "lease_expires_at": None,
            "last_active_at": now,
            "created_at": now,
            "updated_at": now,
        }

        async def work(conn: AsyncConnection) -> dict[str, Any]:
            await conn.execute(insert_if_absent_primary_key(conn, _TIERS, values))
            await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state.in_(("hot", "cool_skipped")),
                    )
                )
                .values(
                    storage_subpath=str(storage_subpath or "").strip(),
                    last_active_at=now,
                    updated_at=now,
                )
            )
            row = (
                await conn.execute(select(_TIERS).where(_TIERS.c.workspace_id == wid))
            ).mappings().one()
            return dict(row)

        stored = _view(await transaction(work))
        assert stored is not None
        return stored

    async def get(self, workspace_id: str) -> dict[str, Any] | None:
        wid = str(workspace_id or "").strip()
        if not wid:
            return None
        return _view(await fetch_one(select(_TIERS).where(_TIERS.c.workspace_id == wid)))

    async def get_by_subject(
        self, subject_kind: str, subject_id: str
    ) -> dict[str, Any] | None:
        return _view(
            await fetch_one(
                select(_TIERS)
                .where(
                    and_(
                        _TIERS.c.subject_kind == str(subject_kind or "").strip(),
                        _TIERS.c.subject_id == str(subject_id or "").strip(),
                    )
                )
                .order_by(_TIERS.c.updated_at.desc())
            )
        )

    async def touch_active(self, workspace_id: str) -> None:
        wid = str(workspace_id or "").strip()
        if not wid:
            return
        now = _utcnow()

        async def work(conn: AsyncConnection) -> None:
            await conn.execute(
                update(_TIERS)
                .where(_TIERS.c.workspace_id == wid)
                .values(last_active_at=now, updated_at=now)
            )

        await transaction(work)

    async def acquire_active_lease(self, workspace_id: str) -> bool:
        """Increment active_leases only when the workspace is hot or cool_skipped."""
        wid = str(workspace_id or "").strip()
        if not wid:
            return False
        now = _utcnow()

        async def work(conn: AsyncConnection) -> bool:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state.in_(("hot", "cool_skipped")),
                    )
                )
                .values(
                    active_leases=_TIERS.c.active_leases + 1,
                    last_active_at=now,
                    updated_at=now,
                )
            )
            return int(result.rowcount or 0) > 0

        return await transaction(work)

    async def release_active_lease(self, workspace_id: str) -> None:
        wid = str(workspace_id or "").strip()
        if not wid:
            return
        now = _utcnow()

        async def work(conn: AsyncConnection) -> None:
            await conn.execute(
                update(_TIERS)
                .where(_TIERS.c.workspace_id == wid)
                .values(
                    active_leases=case(
                        (_TIERS.c.active_leases > 0, _TIERS.c.active_leases - 1),
                        else_=0,
                    ),
                    last_active_at=now,
                    updated_at=now,
                )
            )

        await transaction(work)

    async def has_live_sandbox_owner(self, workspace_id: str) -> bool:
        """Cross-check live session/assistant bindings before cooling."""
        wid = str(workspace_id or "").strip()
        if not wid:
            return False
        session_row = await fetch_one(
            select(_SESSIONS.c.session_id)
            .where(
                and_(
                    _SESSIONS.c.workspace_id == wid,
                    _SESSIONS.c.sandbox_id.is_not(None),
                    _SESSIONS.c.deleted_at.is_(None),
                )
            )
            .limit(1)
        )
        if session_row is not None:
            return True
        assistant_row = await fetch_one(
            select(_ASSISTANTS.c.assistant_id)
            .select_from(
                _ASSISTANTS.join(
                    _ASSISTANT_WORKSPACES,
                    _ASSISTANTS.c.assistant_id == _ASSISTANT_WORKSPACES.c.assistant_id,
                )
            )
            .where(
                and_(
                    _ASSISTANTS.c.workspace_id == wid,
                    _ASSISTANT_WORKSPACES.c.current_sandbox_id.is_not(None),
                )
            )
            .limit(1)
        )
        return assistant_row is not None

    async def request_immediate_cool(self, workspace_id: str) -> bool:
        wid = str(workspace_id or "").strip()
        if not wid:
            return False
        now = _utcnow()

        async def work(conn: AsyncConnection) -> bool:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state.in_(("hot", "cool_skipped")),
                    )
                )
                .values(cool_requested_at=now, updated_at=now)
            )
            return int(result.rowcount or 0) > 0

        return await transaction(work)

    async def mark_delete_requested(
        self, workspace_id: str, *, retention_seconds: float
    ) -> bool:
        """Record delete timestamp and retain the cold archive until expiry."""
        wid = str(workspace_id or "").strip()
        if not wid:
            return False
        now = _utcnow()
        expires_at = now + timedelta(seconds=max(0.0, float(retention_seconds)))

        async def work(conn: AsyncConnection) -> bool:
            result = await conn.execute(
                update(_TIERS)
                .where(_TIERS.c.workspace_id == wid)
                .values(
                    delete_requested_at=now,
                    cold_expires_at=expires_at,
                    cool_requested_at=func.coalesce(_TIERS.c.cool_requested_at, now),
                    updated_at=now,
                )
            )
            return int(result.rowcount or 0) > 0

        return await transaction(work)

    async def begin_cooling(
        self, workspace_id: str, *, owner: str, lease_seconds: float
    ) -> dict[str, Any] | None:
        wid = str(workspace_id or "").strip()
        now = _utcnow()
        expires_at = now + timedelta(seconds=max(30.0, float(lease_seconds)))

        async def work(conn: AsyncConnection) -> dict[str, Any] | None:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state.in_(("hot", "cool_skipped")),
                        _TIERS.c.active_leases == 0,
                        or_(
                            _TIERS.c.lease_expires_at.is_(None),
                            _TIERS.c.lease_expires_at <= now,
                        ),
                    )
                )
                .values(
                    tier_state="cooling",
                    lease_owner=owner,
                    lease_expires_at=expires_at,
                    generation=_TIERS.c.generation + 1,
                    updated_at=now,
                )
            )
            if int(result.rowcount or 0) == 0:
                return None
            row = (
                await conn.execute(select(_TIERS).where(_TIERS.c.workspace_id == wid))
            ).mappings().one()
            return dict(row)

        return _view(await transaction(work))

    async def complete_cooling(
        self,
        workspace_id: str,
        *,
        owner: str,
        archive_key: str,
        manifest_key: str,
        archive_sha256: str,
        archive_bytes: int,
        total_bytes: int,
        file_count: int,
        compression: str,
    ) -> bool:
        wid = str(workspace_id or "").strip()
        now = _utcnow()

        async def work(conn: AsyncConnection) -> bool:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state == "cooling",
                        _TIERS.c.lease_owner == owner,
                    )
                )
                .values(
                    tier_state="cold",
                    lease_owner=None,
                    lease_expires_at=None,
                    cool_requested_at=None,
                    archive_key=archive_key,
                    manifest_key=manifest_key,
                    archive_sha256=archive_sha256,
                    archive_bytes=int(archive_bytes),
                    total_bytes=int(total_bytes),
                    file_count=int(file_count),
                    compression=compression,
                    cooled_at=now,
                    last_error=None,
                    updated_at=now,
                )
            )
            return int(result.rowcount or 0) > 0

        return await transaction(work)

    async def mark_cool_skipped(
        self, workspace_id: str, *, owner: str, reason: str
    ) -> bool:
        wid = str(workspace_id or "").strip()
        now = _utcnow()

        async def work(conn: AsyncConnection) -> bool:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state == "cooling",
                        _TIERS.c.lease_owner == owner,
                    )
                )
                .values(
                    tier_state="cool_skipped",
                    lease_owner=None,
                    lease_expires_at=None,
                    cool_requested_at=None,
                    last_error=_truncate_error(reason),
                    updated_at=now,
                )
            )
            return int(result.rowcount or 0) > 0

        return await transaction(work)

    async def abort_cooling(
        self, workspace_id: str, *, owner: str, error: str
    ) -> bool:
        wid = str(workspace_id or "").strip()
        now = _utcnow()

        async def work(conn: AsyncConnection) -> bool:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state == "cooling",
                        _TIERS.c.lease_owner == owner,
                    )
                )
                .values(
                    tier_state="hot",
                    lease_owner=None,
                    lease_expires_at=None,
                    last_error=_truncate_error(error),
                    updated_at=now,
                )
            )
            return int(result.rowcount or 0) > 0

        return await transaction(work)

    async def begin_hydration(
        self, workspace_id: str, *, owner: str, lease_seconds: float
    ) -> dict[str, Any] | None:
        wid = str(workspace_id or "").strip()
        now = _utcnow()
        expires_at = now + timedelta(seconds=max(30.0, float(lease_seconds)))

        async def work(conn: AsyncConnection) -> dict[str, Any] | None:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        or_(
                            _TIERS.c.tier_state == "cold",
                            and_(
                                _TIERS.c.tier_state == "hydrating",
                                or_(
                                    _TIERS.c.lease_expires_at.is_(None),
                                    _TIERS.c.lease_expires_at <= now,
                                ),
                            ),
                        ),
                    )
                )
                .values(
                    tier_state="hydrating",
                    lease_owner=owner,
                    lease_expires_at=expires_at,
                    updated_at=now,
                )
            )
            if int(result.rowcount or 0) == 0:
                return None
            row = (
                await conn.execute(select(_TIERS).where(_TIERS.c.workspace_id == wid))
            ).mappings().one()
            return dict(row)

        return _view(await transaction(work))

    async def complete_hydration(self, workspace_id: str, *, owner: str) -> bool:
        wid = str(workspace_id or "").strip()
        now = _utcnow()

        async def work(conn: AsyncConnection) -> bool:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state == "hydrating",
                        _TIERS.c.lease_owner == owner,
                    )
                )
                .values(
                    tier_state="hot",
                    lease_owner=None,
                    lease_expires_at=None,
                    last_error=None,
                    last_active_at=now,
                    updated_at=now,
                )
            )
            return int(result.rowcount or 0) > 0

        return await transaction(work)

    async def abort_hydration(
        self, workspace_id: str, *, owner: str, error: str
    ) -> bool:
        wid = str(workspace_id or "").strip()
        now = _utcnow()

        async def work(conn: AsyncConnection) -> bool:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state == "hydrating",
                        _TIERS.c.lease_owner == owner,
                    )
                )
                .values(
                    tier_state="cold",
                    lease_owner=None,
                    lease_expires_at=None,
                    last_error=_truncate_error(error),
                    updated_at=now,
                )
            )
            return int(result.rowcount or 0) > 0

        return await transaction(work)

    async def list_cooling_candidates(
        self, *, idle_cutoff: datetime, limit: int = 16
    ) -> list[dict[str, Any]]:
        rows = await fetch_all(
            select(_TIERS)
            .where(
                and_(
                    _TIERS.c.environment_name == self.environment_name,
                    _TIERS.c.tier_state == "hot",
                    _TIERS.c.active_leases == 0,
                    or_(
                        _TIERS.c.cool_requested_at.is_not(None),
                        _TIERS.c.last_active_at <= idle_cutoff,
                    ),
                )
            )
            .order_by(
                case((_TIERS.c.cool_requested_at.is_(None), 1), else_=0),
                _TIERS.c.cool_requested_at.asc(),
                _TIERS.c.last_active_at.asc(),
            )
            .limit(max(1, int(limit)))
        )
        return [view for row in rows if (view := _view(row)) is not None]

    async def list_expired_cold_archives(
        self, *, now: datetime, limit: int = 32
    ) -> list[dict[str, Any]]:
        rows = await fetch_all(
            select(_TIERS)
            .where(
                and_(
                    _TIERS.c.environment_name == self.environment_name,
                    _TIERS.c.tier_state == "cold",
                    _TIERS.c.cold_expires_at.is_not(None),
                    _TIERS.c.cold_expires_at <= now,
                )
            )
            .order_by(_TIERS.c.cold_expires_at.asc())
            .limit(max(1, int(limit)))
        )
        return [view for row in rows if (view := _view(row)) is not None]

    async def mark_cold_purged(self, workspace_id: str, *, owner: str) -> bool:
        _ = owner
        wid = str(workspace_id or "").strip()
        now = _utcnow()

        async def work(conn: AsyncConnection) -> bool:
            result = await conn.execute(
                update(_TIERS)
                .where(
                    and_(
                        _TIERS.c.workspace_id == wid,
                        _TIERS.c.tier_state == "cold",
                        _TIERS.c.cold_expires_at.is_not(None),
                        _TIERS.c.cold_expires_at <= now,
                    )
                )
                .values(
                    tier_state="cold_purged",
                    archive_key=None,
                    manifest_key=None,
                    archive_sha256=None,
                    lease_owner=None,
                    lease_expires_at=None,
                    updated_at=now,
                )
            )
            return int(result.rowcount or 0) > 0

        return await transaction(work)
