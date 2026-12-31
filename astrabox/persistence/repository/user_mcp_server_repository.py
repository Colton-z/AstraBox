"""Persistence for user-owned personal remote MCP servers."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.persistence.sql import (
    UniqueViolation,
    autocommit,
    fetch_all,
    fetch_one,
    to_iso,
    transaction,
)
from astrabox.persistence.sql.models.mcp import UserMCPServer

_TABLE = UserMCPServer.__table__
_FALLBACK = object()


class UserMCPServerNameTaken(Exception):
    """The user already has a personal MCP server with this name."""


def _view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        **row,
        "enabled": bool(row.get("enabled", True)),
        "created_at": to_iso(row["created_at"]),
        "updated_at": to_iso(row["updated_at"]),
    }


class UserMCPServerRepository:
    """Personal remote MCP servers, strictly scoped per ``owner_user_id``."""

    async def create(self, doc: dict[str, Any]) -> dict[str, Any]:
        values = {
            "server_id": str(doc.get("server_id") or f"umcp_{uuid.uuid4().hex}"),
            "org_id": str(doc["org_id"]),
            "owner_user_id": str(doc["owner_user_id"]),
            "name": str(doc["name"]),
            "url": str(doc["url"]),
            "transport": str(doc["transport"]),
            "auth_type": str(doc["auth_type"]),
            "header_name": doc.get("header_name"),
            "description": doc.get("description"),
            "enabled": bool(doc.get("enabled", True)),
        }

        async def _pg_add(conn: AsyncConnection) -> dict[str, Any] | object:
            if not conn.dialect.insert_returning:
                return _FALLBACK
            row = (
                await conn.execute(insert(_TABLE).values(**values).returning(*_TABLE.c))
            ).mappings().one()
            return dict(row)

        async def _add(conn: AsyncConnection) -> dict[str, Any]:
            await conn.execute(insert(_TABLE).values(**values))
            result = await conn.execute(
                select(_TABLE).where(_TABLE.c.server_id == values["server_id"])
            )
            return dict(result.mappings().one())

        try:
            fast = await autocommit(_pg_add)
            row = fast if fast is not _FALLBACK else await transaction(_add)
        except UniqueViolation as exc:
            raise UserMCPServerNameTaken(values["name"]) from exc
        stored = _view(row)  # type: ignore[arg-type]
        assert stored is not None
        return stored

    async def get_owned(self, server_id: str, owner_user_id: str) -> dict[str, Any] | None:
        return _view(
            await fetch_one(
                select(_TABLE).where(
                    _TABLE.c.server_id == server_id,
                    _TABLE.c.owner_user_id == owner_user_id,
                )
            )
        )

    async def list_for_user(
        self,
        owner_user_id: str,
        *,
        enabled_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        stmt = select(_TABLE).where(_TABLE.c.owner_user_id == owner_user_id)
        if enabled_only:
            stmt = stmt.where(_TABLE.c.enabled.is_(True))
        stmt = stmt.order_by(_TABLE.c.updated_at.desc(), _TABLE.c.server_id.asc()).limit(limit)
        rows = await fetch_all(stmt)
        return [view for view in map(_view, rows) if view is not None]

    async def update_owned(
        self,
        server_id: str,
        owner_user_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        allowed = {
            "name",
            "url",
            "transport",
            "auth_type",
            "header_name",
            "description",
            "enabled",
        }
        values = {key: value for key, value in updates.items() if key in allowed}
        if not values:
            return await self.get_owned(server_id, owner_user_id)

        async def _pg_change(conn: AsyncConnection) -> dict[str, Any] | None | object:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (
                await conn.execute(
                    update(_TABLE)
                    .where(
                        _TABLE.c.server_id == server_id,
                        _TABLE.c.owner_user_id == owner_user_id,
                    )
                    .values(**values, updated_at=func.now())
                    .returning(*_TABLE.c)
                )
            ).mappings().first()
            return dict(row) if row is not None else None

        async def _change(conn: AsyncConnection) -> dict[str, Any] | None:
            changed = await conn.execute(
                update(_TABLE)
                .where(
                    _TABLE.c.server_id == server_id,
                    _TABLE.c.owner_user_id == owner_user_id,
                )
                .values(**values, updated_at=func.now())
            )
            if changed.rowcount != 1:
                return None
            result = await conn.execute(
                select(_TABLE).where(
                    _TABLE.c.server_id == server_id,
                    _TABLE.c.owner_user_id == owner_user_id,
                )
            )
            return dict(result.mappings().one())

        try:
            fast = await autocommit(_pg_change)
            row = fast if fast is not _FALLBACK else await transaction(_change)
        except UniqueViolation as exc:
            raise UserMCPServerNameTaken(str(values.get("name") or "")) from exc
        return _view(row)  # type: ignore[arg-type]

    async def delete_owned(self, server_id: str, owner_user_id: str) -> dict[str, Any] | None:
        async def _op(conn: AsyncConnection) -> dict[str, Any] | None:
            existing = (
                await conn.execute(
                    select(_TABLE).where(
                        _TABLE.c.server_id == server_id,
                        _TABLE.c.owner_user_id == owner_user_id,
                    )
                )
            ).mappings().first()
            if existing is None:
                return None
            await conn.execute(
                delete(_TABLE).where(
                    _TABLE.c.server_id == server_id,
                    _TABLE.c.owner_user_id == owner_user_id,
                )
            )
            return dict(existing)

        return _view(await transaction(_op))


__all__ = ["UserMCPServerNameTaken", "UserMCPServerRepository"]
