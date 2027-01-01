"""Persistence for user-owned personal reusable engine-native Plugins."""

from __future__ import annotations

import json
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
from astrabox.persistence.sql.models.plugins import UserPlugin

_TABLE = UserPlugin.__table__
_FALLBACK = object()


class UserPluginNameTaken(Exception):
    """The user already has a personal Plugin with this name."""


def _decode_paths(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(p) for p in raw if str(p).strip()]
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(p) for p in parsed if str(p).strip()]


def _encode_paths(paths: Any) -> str | None:
    if not paths:
        return None
    cleaned = [str(p).strip() for p in paths if str(p).strip()]
    if not cleaned:
        return None
    return json.dumps(cleaned)


def _view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    paths_json = data.pop("paths_json", None)
    data["paths"] = _decode_paths(paths_json)
    data["created_at"] = to_iso(data["created_at"])
    data["updated_at"] = to_iso(data["updated_at"])
    return data


class UserPluginRepository:
    """Personal Git Plugins, strictly scoped per ``owner_user_id``."""

    async def create(self, doc: dict[str, Any]) -> dict[str, Any]:
        values = {
            "plugin_id": str(doc.get("plugin_id") or f"uplug_{uuid.uuid4().hex}"),
            "org_id": str(doc["org_id"]),
            "owner_user_id": str(doc["owner_user_id"]),
            "name": str(doc["name"]),
            "kind": str(doc["kind"]),
            "url": str(doc["url"]),
            "protocol": str(doc.get("protocol") or "https"),
            "branch": doc.get("branch"),
            "depth": doc.get("depth"),
            "paths_json": _encode_paths(doc.get("paths")),
            "description": doc.get("description"),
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
                select(_TABLE).where(_TABLE.c.plugin_id == values["plugin_id"])
            )
            return dict(result.mappings().one())

        try:
            fast = await autocommit(_pg_add)
            row = fast if fast is not _FALLBACK else await transaction(_add)
        except UniqueViolation as exc:
            raise UserPluginNameTaken(values["name"]) from exc
        stored = _view(row)  # type: ignore[arg-type]
        assert stored is not None
        return stored

    async def get_owned(self, plugin_id: str, owner_user_id: str) -> dict[str, Any] | None:
        return _view(
            await fetch_one(
                select(_TABLE).where(
                    _TABLE.c.plugin_id == plugin_id,
                    _TABLE.c.owner_user_id == owner_user_id,
                )
            )
        )

    async def list_for_user(
        self,
        owner_user_id: str,
        *,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        stmt = (
            select(_TABLE)
            .where(_TABLE.c.owner_user_id == owner_user_id)
            .order_by(_TABLE.c.updated_at.desc(), _TABLE.c.plugin_id.asc())
            .limit(limit)
        )
        rows = await fetch_all(stmt)
        return [view for view in map(_view, rows) if view is not None]

    async def update_owned(
        self,
        plugin_id: str,
        owner_user_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        allowed = {"name", "kind", "url", "protocol", "branch", "depth", "description"}
        values = {key: value for key, value in updates.items() if key in allowed}
        if "paths" in updates:
            values["paths_json"] = _encode_paths(updates["paths"])
        if not values:
            return await self.get_owned(plugin_id, owner_user_id)

        async def _pg_change(conn: AsyncConnection) -> dict[str, Any] | None | object:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (
                await conn.execute(
                    update(_TABLE)
                    .where(
                        _TABLE.c.plugin_id == plugin_id,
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
                    _TABLE.c.plugin_id == plugin_id,
                    _TABLE.c.owner_user_id == owner_user_id,
                )
                .values(**values, updated_at=func.now())
            )
            if changed.rowcount != 1:
                return None
            result = await conn.execute(
                select(_TABLE).where(
                    _TABLE.c.plugin_id == plugin_id,
                    _TABLE.c.owner_user_id == owner_user_id,
                )
            )
            return dict(result.mappings().one())

        try:
            fast = await autocommit(_pg_change)
            row = fast if fast is not _FALLBACK else await transaction(_change)
        except UniqueViolation as exc:
            raise UserPluginNameTaken(str(values.get("name") or "")) from exc
        return _view(row)  # type: ignore[arg-type]

    async def delete_owned(self, plugin_id: str, owner_user_id: str) -> dict[str, Any] | None:
        async def _op(conn: AsyncConnection) -> dict[str, Any] | None:
            existing = (
                await conn.execute(
                    select(_TABLE).where(
                        _TABLE.c.plugin_id == plugin_id,
                        _TABLE.c.owner_user_id == owner_user_id,
                    )
                )
            ).mappings().first()
            if existing is None:
                return None
            await conn.execute(
                delete(_TABLE).where(
                    _TABLE.c.plugin_id == plugin_id,
                    _TABLE.c.owner_user_id == owner_user_id,
                )
            )
            return dict(existing)

        return _view(await transaction(_op))


__all__ = ["UserPluginNameTaken", "UserPluginRepository"]
