"""Prewarm webhooks and the atomic boundary between delivery receipts and rebuilds."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.persistence.repository.agent_repository import (
    _definition_holds,
    _runtime_owner,
    set_prewarm_revision,
)
from astrabox.persistence.sql import fetch_all, fetch_one, to_iso, transaction
from astrabox.persistence.sql.models.agents import Agent, AgentPrewarmWebhook
from astrabox.persistence.sql.models.runtime_profiles import RuntimeProfile
from astrabox.persistence.sql.statements import insert_if_absent

_HOOKS = AgentPrewarmWebhook.__table__
_AGENTS = Agent.__table__
_PROFILES = RuntimeProfile.__table__


class PrewarmWebhookRepository:
    """A callback ID is meaningful only on the Environment that issued it."""

    def __init__(self, environment_name: str) -> None:
        self.environment_name = environment_name

    async def list_for_agent(self, agent_id: str) -> list[dict[str, Any]]:
        rows = await fetch_all(
            select(
                _HOOKS.c.webhook_id, _HOOKS.c.name, _HOOKS.c.last_triggered_at,
            ).where(_runtime_owner(_HOOKS, agent_id, self.environment_name)).order_by(_HOOKS.c.name)
        )
        return [{**row, "last_triggered_at": to_iso(row["last_triggered_at"])} for row in rows]

    async def get(self, webhook_id: str) -> dict[str, Any] | None:
        return await fetch_one(select(_HOOKS).where(
            _HOOKS.c.webhook_id == webhook_id,
            _HOOKS.c.environment_name == self.environment_name,
        ))

    async def create(
        self, agent_id: str, version: int, webhook_id: str,
        name: str, sealed: str,
    ) -> bool:
        async def write(conn: AsyncConnection) -> bool:
            if not await _definition_holds(
                conn, agent_id, _AGENTS.c.state == "ACTIVE", _AGENTS.c.version == version,
            ):
                return False
            return await insert_if_absent(
                conn, _HOOKS,
                {
                    "webhook_id": webhook_id, "agent_id": agent_id,
                    "environment_name": self.environment_name, "name": name,
                    "sealed_secret": sealed, "recent_deliveries": [],
                },
                index_columns=["agent_id", "environment_name", "name"],
            )
        return await transaction(write)

    async def change(
        self, agent_id: str, version: int, hook: dict[str, Any], *,
        replacement: str | None = None,
    ) -> bool:
        """Revoke or replace only the credential the manager just read."""
        async def write(conn: AsyncConnection) -> bool:
            if not await _definition_holds(conn, agent_id, _AGENTS.c.version == version):
                return False
            condition = (
                _runtime_owner(_HOOKS, agent_id, self.environment_name),
                _HOOKS.c.webhook_id == hook["webhook_id"],
                _HOOKS.c.sealed_secret == hook["sealed_secret"],
            )
            if replacement is None:
                result = await conn.execute(delete(_HOOKS).where(*condition))
            else:
                result = await conn.execute(
                    update(_HOOKS).where(*condition)
                    .values(sealed_secret=replacement)
                )
            return result.rowcount == 1
        return await transaction(write)

    async def accept(
        self, hook: dict[str, Any], version: int, *, fingerprint: str | None,
    ) -> Literal["accepted", "duplicate", "revoked", "conflict", "disabled"]:
        """Commit a receipt and a new prewarm revision together across all replicas."""
        agent_id = hook["agent_id"]

        async def write(conn: AsyncConnection) -> Literal[
            "accepted", "duplicate", "revoked", "conflict", "disabled"
        ]:
            if not await _definition_holds(
                conn, agent_id, _AGENTS.c.version == version, _AGENTS.c.state == "ACTIVE",
                _AGENTS.c.enabled.is_(True), _AGENTS.c.prepared_capacity > 0,
            ):
                return "conflict"
            enabled = await conn.scalar(
                select(_PROFILES.c.enabled).where(
                    _PROFILES.c.name == select(_AGENTS.c.runtime_profile_name)
                    .where(_AGENTS.c.agent_id == agent_id).scalar_subquery()
                ).with_for_update(read=True)
            )
            if not enabled:
                return "disabled"
            condition = (
                _runtime_owner(_HOOKS, agent_id, self.environment_name),
                _HOOKS.c.webhook_id == hook["webhook_id"],
            )
            row = (await conn.execute(
                select(_HOOKS).where(*condition).with_for_update()
            )).mappings().first()
            if row is None or row["sealed_secret"] != hook["sealed_secret"]:
                return "revoked"
            recent = row["recent_deliveries"]
            if fingerprint and fingerprint in recent:
                return "duplicate"
            if not await set_prewarm_revision(conn, agent_id, self.environment_name, uuid.uuid4().hex):
                return "conflict"
            await conn.execute(
                update(_HOOKS).where(*condition).values(
                    recent_deliveries=[*recent[-63:], fingerprint] if fingerprint else recent,
                    last_triggered_at=func.now(),
                )
            )
            return "accepted"
        return await transaction(write)
