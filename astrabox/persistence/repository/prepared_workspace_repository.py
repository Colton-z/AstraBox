"""Atomic lifecycle ledger for unclaimed prewarmed conversation workspaces."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.config.settings import get_settings, validate_environment_name
from astrabox.persistence.sql import execute, fetch_all, fetch_one, to_iso, transaction
from astrabox.persistence.sql.models.agents import AgentRuntime
from astrabox.persistence.sql.models.assistants import Assistant
from astrabox.persistence.sql.models.sandboxes import PreparedWorkspace
from astrabox.persistence.sql.models.sessions import Session
from astrabox.persistence.sql.runtime_expressions import json_literal
from astrabox.persistence.sql.statements import (
    TimestampAfter,
    insert_if_absent_primary_key,
)

_WORKSPACES = PreparedWorkspace.__table__
_SESSIONS = Session.__table__
_ASSISTANTS = Assistant.__table__
_AGENT_RUNTIMES = AgentRuntime.__table__

_CLAIMABLE_STATES = ("provisioning", "ready")
_RECLAIMABLE_IDLE_STATES = ("provisioning", "ready", "pending_reclaim")


def normalize_storage_subpath(subpath: object) -> str:
    """Return a canonical relative volume subpath without leading slashes."""
    return str(subpath or "").strip().lstrip("/")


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


class PreparedWorkspaceRepository:
    """Durable state machine coordinating Session claims vs. unclaimed workspace cleanup."""

    def __init__(self, *, environment_name: str | None = None) -> None:
        self.environment_name = validate_environment_name(
            get_settings().environment_name if environment_name is None else environment_name
        )

    async def register_provisioning(
        self,
        *,
        workspace_id: str,
        pool_name: str,
        sandbox_backend: str,
        storage_provider: str,
        slot_id: str,
        assignment_id: str,
        storage_subpaths: Sequence[str],
        box_paths: Sequence[str],
    ) -> dict[str, Any]:
        """Record an unclaimed prewarmed workspace before its sandbox is created."""
        wid = str(workspace_id or "").strip()
        if not wid:
            raise ValueError("workspace_id is required")
        values = {
            "workspace_id": wid,
            "environment_name": self.environment_name,
            "pool_name": str(pool_name or "").strip(),
            "sandbox_backend": str(sandbox_backend or "").strip(),
            "storage_provider": str(storage_provider or "").strip(),
            "slot_id": str(slot_id or "").strip(),
            "assignment_id": str(assignment_id or "").strip(),
            "sandbox_id": None,
            "storage_subpaths": [
                normalized
                for item in storage_subpaths
                if (normalized := normalize_storage_subpath(item))
            ],
            "box_paths": [str(item) for item in box_paths],
            "state": "provisioning",
            "claimed_session_id": None,
            "claimed_at": None,
            "reclaim_owner": None,
            "reclaim_lease_expires_at": None,
            "reclaim_attempts": 0,
            "next_reclaim_at": None,
            "reclaimed_at": None,
            "last_error": None,
        }

        async def work(conn: AsyncConnection) -> dict[str, Any]:
            await conn.execute(insert_if_absent_primary_key(conn, _WORKSPACES, values))
            row = (
                await conn.execute(select(_WORKSPACES).where(_WORKSPACES.c.workspace_id == wid))
            ).mappings().one()
            return dict(row)

        stored = _view(await transaction(work))
        assert stored is not None
        return stored

    async def attach_sandbox(self, workspace_id: str, *, sandbox_id: str) -> bool:
        """Record the sandbox carrying an unclaimed workspace while still claimable."""
        wid = str(workspace_id or "").strip()
        sid = str(sandbox_id or "").strip()
        if not wid or not sid:
            return False
        updated = await execute(
            update(_WORKSPACES)
            .where(
                _WORKSPACES.c.workspace_id == wid,
                _WORKSPACES.c.state.in_(_CLAIMABLE_STATES),
            )
            .values(sandbox_id=sid, updated_at=func.now())
        )
        return updated == 1

    async def mark_ready(self, workspace_id: str, *, sandbox_id: str | None = None) -> bool:
        """Promote a provisioning workspace to ready once its sandbox enters the pool."""
        wid = str(workspace_id or "").strip()
        if not wid:
            return False
        values: dict[str, Any] = {"state": "ready", "updated_at": func.now()}
        sid = str(sandbox_id or "").strip()
        if sid:
            values["sandbox_id"] = sid
        updated = await execute(
            update(_WORKSPACES)
            .where(
                _WORKSPACES.c.workspace_id == wid,
                _WORKSPACES.c.state == "provisioning",
            )
            .values(**values)
        )
        return updated == 1

    async def claim_workspace(
        self, workspace_id: str, *, session_id: str
    ) -> Literal["claimed", "conflict", "missing"]:
        """Atomically transfer a prewarmed workspace to ``session_id`` once.

        Returns ``"claimed"`` if this call (or a replay for the same session)
        now owns the workspace, ``"conflict"`` if reclamation or another session
        already took it, or ``"missing"`` if no ledger row exists.
        """
        wid = str(workspace_id or "").strip()
        sid = str(session_id or "").strip()
        if not wid or not sid:
            raise ValueError("claiming a prepared workspace requires workspace_id and session_id")

        async def work(conn: AsyncConnection) -> Literal["claimed", "conflict", "missing"]:
            res = await conn.execute(
                update(_WORKSPACES)
                .where(
                    _WORKSPACES.c.workspace_id == wid,
                    or_(
                        _WORKSPACES.c.state.in_(_CLAIMABLE_STATES),
                        and_(
                            _WORKSPACES.c.state == "pending_reclaim",
                            _WORKSPACES.c.reclaim_owner.is_(None),
                            _WORKSPACES.c.reclaimed_at.is_(None),
                        ),
                        and_(
                            _WORKSPACES.c.state == "claimed",
                            _WORKSPACES.c.claimed_session_id == sid,
                        ),
                    ),
                )
                .values(
                    state="claimed",
                    claimed_session_id=sid,
                    claimed_at=func.coalesce(_WORKSPACES.c.claimed_at, func.now()),
                    reclaim_owner=None,
                    reclaim_lease_expires_at=None,
                    next_reclaim_at=None,
                    last_error=None,
                    updated_at=func.now(),
                )
            )
            if res.rowcount == 1:
                return "claimed"
            row = (
                await conn.execute(
                    select(_WORKSPACES.c.workspace_id).where(_WORKSPACES.c.workspace_id == wid)
                )
            ).first()
            return "missing" if row is None else "conflict"

        return await transaction(work)

    async def begin_reclaim(
        self,
        *,
        workspace_id: str | None = None,
        sandbox_backend: str | None = None,
        sandbox_id: str | None = None,
        owner: str,
        lease_seconds: float = 120.0,
    ) -> dict[str, Any] | None:
        """Atomically acquire a reclaim lease if the workspace was never claimed.

        Never matches ``claimed`` or ``reclaimed`` rows. Returns the updated
        row when the lease was acquired, or ``None`` otherwise.
        """
        wid = str(workspace_id or "").strip()
        backend = str(sandbox_backend or "").strip()
        sid = str(sandbox_id or "").strip()
        if not wid and not (backend and sid):
            raise ValueError("begin_reclaim requires workspace_id or (sandbox_backend, sandbox_id)")
        lease_owner = str(owner or "").strip()
        if not lease_owner:
            raise ValueError("begin_reclaim requires owner")

        reclaimable = or_(
            _WORKSPACES.c.state.in_(_RECLAIMABLE_IDLE_STATES),
            and_(
                _WORKSPACES.c.state == "reclaiming",
                or_(
                    _WORKSPACES.c.reclaim_lease_expires_at.is_(None),
                    _WORKSPACES.c.reclaim_lease_expires_at < func.now(),
                ),
            ),
        )

        async def work(conn: AsyncConnection) -> dict[str, Any] | None:
            target_wid = wid
            if not target_wid:
                found = (
                    await conn.execute(
                        select(_WORKSPACES.c.workspace_id)
                        .where(
                            _WORKSPACES.c.environment_name == self.environment_name,
                            _WORKSPACES.c.sandbox_backend == backend,
                            _WORKSPACES.c.sandbox_id == sid,
                            reclaimable,
                        )
                        .limit(1)
                    )
                ).first()
                if found is None:
                    return None
                target_wid = str(found[0])
            res = await conn.execute(
                update(_WORKSPACES)
                .where(_WORKSPACES.c.workspace_id == target_wid, reclaimable)
                .values(
                    state="reclaiming",
                    reclaim_owner=lease_owner,
                    reclaim_lease_expires_at=TimestampAfter(func.now(), float(lease_seconds)),
                    reclaim_attempts=_WORKSPACES.c.reclaim_attempts + 1,
                    updated_at=func.now(),
                )
            )
            if res.rowcount != 1:
                return None
            row = (
                await conn.execute(
                    select(_WORKSPACES).where(_WORKSPACES.c.workspace_id == target_wid)
                )
            ).mappings().one()
            return dict(row)

        return _view(await transaction(work))

    async def mark_reclaimed(self, workspace_id: str, *, owner: str) -> bool:
        """Finalize reclamation for a lease still held by ``owner``."""
        wid = str(workspace_id or "").strip()
        lease_owner = str(owner or "").strip()
        if not wid or not lease_owner:
            return False
        updated = await execute(
            update(_WORKSPACES)
            .where(
                _WORKSPACES.c.workspace_id == wid,
                _WORKSPACES.c.state == "reclaiming",
                _WORKSPACES.c.reclaim_owner == lease_owner,
            )
            .values(
                state="reclaimed",
                reclaimed_at=func.now(),
                reclaim_owner=None,
                reclaim_lease_expires_at=None,
                next_reclaim_at=None,
                last_error=None,
                updated_at=func.now(),
            )
        )
        return updated == 1

    async def mark_pending_reclaim(
        self,
        workspace_id: str,
        *,
        owner: str | None = None,
        error: str | None = None,
        retry_after_seconds: float = 60.0,
        clear_sandbox_id: bool = False,
    ) -> bool:
        """Schedule offline/cross-replica reclamation without touching claimed rows."""
        wid = str(workspace_id or "").strip()
        if not wid:
            return False
        if owner is not None:
            guard = and_(
                _WORKSPACES.c.state == "reclaiming",
                _WORKSPACES.c.reclaim_owner == str(owner).strip(),
            )
        else:
            guard = _WORKSPACES.c.state.in_(_CLAIMABLE_STATES)
        values: dict[str, Any] = {
            "state": "pending_reclaim",
            "reclaim_owner": None,
            "reclaim_lease_expires_at": None,
            "next_reclaim_at": TimestampAfter(func.now(), max(0.0, float(retry_after_seconds))),
            "last_error": _truncate_error(error),
            "updated_at": func.now(),
        }
        if clear_sandbox_id:
            values["sandbox_id"] = None
        updated = await execute(
            update(_WORKSPACES)
            .where(_WORKSPACES.c.workspace_id == wid, guard)
            .values(**values)
        )
        return updated == 1

    async def mark_pool_pending_reclaim(self, pool_name: str, *, sandbox_backend: str) -> int:
        """Transition any remaining unclaimed entries of a retired pool to pending_reclaim."""
        name = str(pool_name or "").strip()
        backend = str(sandbox_backend or "").strip()
        if not name or not backend:
            return 0
        return await execute(
            update(_WORKSPACES)
            .where(
                _WORKSPACES.c.environment_name == self.environment_name,
                _WORKSPACES.c.pool_name == name,
                _WORKSPACES.c.sandbox_backend == backend,
                _WORKSPACES.c.state.in_(_CLAIMABLE_STATES),
            )
            .values(
                state="pending_reclaim",
                next_reclaim_at=func.now(),
                updated_at=func.now(),
            )
        )

    async def list_reclaimable(
        self,
        *,
        stale_provisioning_before: datetime,
        stale_ready_before: datetime,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List unclaimed workspaces eligible for offline reconciliation."""
        eligibility = or_(
            and_(
                _WORKSPACES.c.state == "pending_reclaim",
                or_(
                    _WORKSPACES.c.next_reclaim_at.is_(None),
                    _WORKSPACES.c.next_reclaim_at <= func.now(),
                ),
            ),
            and_(
                _WORKSPACES.c.state == "reclaiming",
                or_(
                    _WORKSPACES.c.reclaim_lease_expires_at.is_(None),
                    _WORKSPACES.c.reclaim_lease_expires_at < func.now(),
                ),
            ),
            and_(
                _WORKSPACES.c.state == "provisioning",
                _WORKSPACES.c.created_at < stale_provisioning_before,
            ),
            and_(
                _WORKSPACES.c.state == "ready",
                _WORKSPACES.c.created_at < stale_ready_before,
            ),
        )
        rows = await fetch_all(
            select(_WORKSPACES)
            .where(_WORKSPACES.c.environment_name == self.environment_name, eligibility)
            .order_by(_WORKSPACES.c.updated_at.asc())
            .limit(max(1, int(limit)))
        )
        return [view for row in rows if (view := _view(row)) is not None]

    async def mark_owned_skipped(
        self,
        workspace_id: str,
        *,
        owner: str,
        session_id: str | None = None,
        reason: str = "owned_by_subject",
    ) -> bool:
        """Converge a reclaimed-leased row that turned out to be owned to a terminal non-reclaimable state."""
        wid = str(workspace_id or "").strip()
        lease_owner = str(owner or "").strip()
        if not wid or not lease_owner:
            return False
        sid = str(session_id or "").strip()
        if sid:
            values: dict[str, Any] = {
                "state": "claimed",
                "claimed_session_id": sid,
                "claimed_at": func.coalesce(_WORKSPACES.c.claimed_at, func.now()),
                "reclaim_owner": None,
                "reclaim_lease_expires_at": None,
                "next_reclaim_at": None,
                "last_error": None,
                "updated_at": func.now(),
            }
        else:
            values = {
                "state": "owned_skipped",
                "reclaim_owner": None,
                "reclaim_lease_expires_at": None,
                "next_reclaim_at": None,
                "last_error": _truncate_error(reason),
                "updated_at": func.now(),
            }
        updated = await execute(
            update(_WORKSPACES)
            .where(
                _WORKSPACES.c.workspace_id == wid,
                _WORKSPACES.c.state == "reclaiming",
                _WORKSPACES.c.reclaim_owner == lease_owner,
            )
            .values(**values)
        )
        return updated == 1

    async def find_workspace_owner(self, workspace_id: str) -> tuple[str, str] | None:
        """Return ``(subject_kind, subject_id)`` if any Session, Assistant, or Agent owns this workspace."""
        wid = str(workspace_id or "").strip()
        if not wid:
            return None
        session_row = await fetch_one(
            select(_SESSIONS.c.session_id)
            .where(_SESSIONS.c.workspace_id == wid)
            .limit(1)
        )
        if session_row is not None:
            return ("session", str(session_row["session_id"]))
        assistant_row = await fetch_one(
            select(_ASSISTANTS.c.assistant_id)
            .where(_ASSISTANTS.c.workspace_id == wid)
            .limit(1)
        )
        if assistant_row is not None:
            return ("assistant", str(assistant_row["assistant_id"]))
        runtime_row = await fetch_one(
            select(_AGENT_RUNTIMES.c.agent_id)
            .where(_AGENT_RUNTIMES.c.workspace_id == wid)
            .limit(1)
        )
        if runtime_row is not None:
            return ("agent_runtime", str(runtime_row["agent_id"]))
        return None

    async def is_workspace_owned_by_any_subject(self, workspace_id: str) -> bool:
        """Check across all Sessions (including deleted), Assistants, and Agents."""
        return (await self.find_workspace_owner(workspace_id)) is not None

    async def is_sandbox_referenced_by_startup_allocation(self, sandbox_id: str) -> bool:
        """Return True if any Session still references ``sandbox_id`` via live binding or startup allocations."""
        sid = str(sandbox_id or "").strip()
        if not sid:
            return False
        direct = await fetch_one(
            select(_SESSIONS.c.session_id)
            .where(
                _SESSIONS.c.environment_name == self.environment_name,
                or_(
                    and_(_SESSIONS.c.sandbox_id == sid, _SESSIONS.c.deleted.is_(False)),
                    _SESSIONS.c.startup_allocation["sandbox_id"].as_string() == sid,
                ),
            )
            .limit(1)
        )
        if direct is not None:
            return True
        retained_rows = await fetch_all(
            select(_SESSIONS.c.retained_startup_allocations).where(
                _SESSIONS.c.environment_name == self.environment_name,
                _SESSIONS.c.retained_startup_allocations != json_literal([]),
            )
        )
        for row in retained_rows:
            retained = row.get("retained_startup_allocations")
            if isinstance(retained, list):
                for entry in retained:
                    if isinstance(entry, dict) and str(entry.get("sandbox_id") or "").strip() == sid:
                        return True
        return False

    async def get_by_workspace_id(self, workspace_id: str) -> dict[str, Any] | None:
        wid = str(workspace_id or "").strip()
        if not wid:
            return None
        return _view(
            await fetch_one(select(_WORKSPACES).where(_WORKSPACES.c.workspace_id == wid))
        )

    async def get_by_sandbox(
        self, sandbox_backend: str, sandbox_id: str
    ) -> dict[str, Any] | None:
        backend = str(sandbox_backend or "").strip()
        sid = str(sandbox_id or "").strip()
        if not backend or not sid:
            return None
        return _view(
            await fetch_one(
                select(_WORKSPACES)
                .where(
                    _WORKSPACES.c.environment_name == self.environment_name,
                    _WORKSPACES.c.sandbox_backend == backend,
                    _WORKSPACES.c.sandbox_id == sid,
                )
                .limit(1)
            )
        )


__all__ = ["PreparedWorkspaceRepository", "normalize_storage_subpath"]
