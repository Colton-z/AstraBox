"""Task-scoped notification storage. Leases never hold a DB transaction across HTTP."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql import ColumnElement

from astrabox.persistence.sql import execute, fetch_all, fetch_one, transaction
from astrabox.persistence.sql.models.platform import AgentTaskPushConfig, AgentTaskReference
from astrabox.persistence.sql.models.sessions import SessionInput
from astrabox.persistence.sql.statements import TimestampAfter

_CONFIG = AgentTaskPushConfig.__table__
_REF = AgentTaskReference.__table__
_INPUT = SessionInput.__table__
_LIMIT = 32
_LEASE_SECONDS = 60


class A2APushRepository:
    def __init__(self, environment_name: str) -> None:
        self.environment = environment_name

    def _scope(self, task: str, key: str) -> ColumnElement[bool]:
        return and_(
            _CONFIG.c.environment_name == self.environment,
            _CONFIG.c.task_id == task, _CONFIG.c.config_id == key,
        )

    async def create(self, task: str, key: str, sealed: str) -> str | None:
        """Serialize configuration limits and retry conflicts on the owning task."""
        async def save(conn: AsyncConnection) -> str | None:
            locked = await conn.scalar(
                select(_REF.c.reference_id).where(
                    _REF.c.reference_id == task, _REF.c.kind == "task",
                ).with_for_update()
            )
            if not locked:
                return None
            old = await conn.scalar(select(_CONFIG.c.sealed_config).where(self._scope(task, key)))
            if old is not None:
                return str(old)
            count = await conn.scalar(select(func.count()).select_from(_CONFIG).where(
                _CONFIG.c.environment_name == self.environment, _CONFIG.c.task_id == task,
            ))
            if (count or 0) >= _LIMIT:
                return None
            await conn.execute(insert(_CONFIG).values(
                task_id=task, environment_name=self.environment, config_id=key,
                sealed_config=sealed, due_at=func.now(), failures=0,
            ))
            return sealed

        return await transaction(save)

    async def get(self, task: str, key: str) -> dict[str, Any] | None:
        return await fetch_one(select(_CONFIG).where(self._scope(task, key)))

    async def page(self, task: str, after: str, limit: int) -> list[dict[str, Any]]:
        return await fetch_all(
            select(_CONFIG).where(
                _CONFIG.c.environment_name == self.environment,
                _CONFIG.c.task_id == task, _CONFIG.c.config_id > after,
            ).order_by(_CONFIG.c.config_id).limit(limit)
        )

    async def remove(self, task: str, key: str) -> None:
        await execute(delete(_CONFIG).where(self._scope(task, key)))

    async def claim(self, limit: int) -> list[dict[str, Any]]:
        """Claim only accepted inputs, including abandoned leases after a process restart."""
        async def take(conn: AsyncConnection) -> list[dict[str, Any]]:
            selected = await conn.execute(
                select(_CONFIG, _REF.c.user_id, _REF.c.org_id, _REF.c.agent_id)
                .join(_REF, _REF.c.reference_id == _CONFIG.c.task_id)
                .join(_INPUT, and_(
                    _INPUT.c.session_id == _REF.c.session_id,
                    _INPUT.c.client_message_id == _REF.c.reference_id,
                ))
                .where(_CONFIG.c.environment_name == self.environment, _CONFIG.c.due_at <= func.now())
                .order_by(_CONFIG.c.due_at, _CONFIG.c.task_id, _CONFIG.c.config_id)
                .limit(limit).with_for_update(skip_locked=True, of=_CONFIG)
            )
            claimed = []
            for row in selected.mappings().all():
                lease_id = uuid.uuid4().hex
                await conn.execute(
                    update(_CONFIG).where(self._scope(row["task_id"], row["config_id"]))
                    .values(lease_id=lease_id, due_at=TimestampAfter(func.now(), _LEASE_SECONDS))
                )
                claimed.append({**row, "lease_id": lease_id})
            return claimed

        return await transaction(take)

    def _lease(self, row: dict[str, Any]) -> ColumnElement[bool]:
        return and_(
            self._scope(row["task_id"], row["config_id"]),
            _CONFIG.c.lease_id == row["lease_id"],
            _CONFIG.c.due_at > func.now(),
        )

    async def held(self, row: dict[str, Any]) -> bool:
        return bool(await fetch_one(select(_CONFIG.c.config_id).where(self._lease(row))))

    async def settle(
        self, row: dict[str, Any], *, digest: str | None, failures: int, delay: int | None,
    ) -> None:
        """A superseded worker cannot advance a replaced configuration."""
        await execute(update(_CONFIG).where(self._lease(row)).values(
            lease_id=None, last_digest=digest, failures=failures,
            due_at=TimestampAfter(func.now(), delay) if delay is not None else None,
        ))
