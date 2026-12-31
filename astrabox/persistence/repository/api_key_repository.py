"""Persistence for user-issued scoped API keys.

The row holds ``secret_digest`` and never the secret. Verification hashes the
presented bearer token and compares digests, so a leaked backup holds no usable
credential.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.common.logger.logger_factory import get_logger
from astrabox.persistence.sql import (
    autocommit,
    execute,
    fetch_all,
    fetch_one,
    from_iso,
    to_iso,
    transaction,
)
from astrabox.persistence.sql.models.api_keys import UserAPIKey

logger = get_logger(__name__)

_KEYS = UserAPIKey.__table__
_FALLBACK = object()


def _view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        **row,
        "scopes": list(row.get("scopes") or ()),
        "expires_at": to_iso(row["expires_at"]),
        "created_at": to_iso(row["created_at"]),
        "last_used_at": to_iso(row["last_used_at"]),
    }


class APIKeyRepository:
    """Rows for user-issued scoped API keys, looked up by digest on every call."""

    async def create(
        self,
        *,
        user_id: str,
        org_id: str | None,
        name: str,
        key_prefix: str,
        scopes: list[str],
        secret_digest: str,
        expires_at: str | None,
    ) -> dict[str, Any]:
        key_id = f"apk_{uuid.uuid4().hex}"
        values = {
            "key_id": key_id,
            "user_id": user_id,
            "org_id": org_id,
            "name": name,
            "key_prefix": key_prefix,
            "scopes": list(scopes),
            "secret_digest": secret_digest,
            "expires_at": from_iso(expires_at),
        }

        async def _pg_add(conn: AsyncConnection) -> dict[str, Any] | object:
            if not conn.dialect.insert_returning:
                return _FALLBACK
            row = (
                await conn.execute(insert(_KEYS).values(**values).returning(*_KEYS.c))
            ).mappings().one()
            return dict(row)

        async def add(conn: AsyncConnection) -> dict[str, Any]:
            await conn.execute(insert(_KEYS).values(**values))
            result = await conn.execute(select(_KEYS).where(_KEYS.c.key_id == key_id))
            return dict(result.mappings().one())

        fast = await autocommit(_pg_add)
        row = fast if fast is not _FALLBACK else await transaction(add)
        stored = _view(row)  # type: ignore[arg-type]
        assert stored is not None
        return stored

    async def list_for_user(self, user_id: str) -> list[dict[str, Any]]:
        rows = await fetch_all(
            select(_KEYS)
            .where(_KEYS.c.user_id == user_id)
            .order_by(_KEYS.c.created_at.desc(), _KEYS.c.key_id.asc())
        )
        return [row for row in map(_view, rows) if row is not None]

    async def find_by_digest(self, secret_digest: str) -> dict[str, Any] | None:
        return _view(
            await fetch_one(select(_KEYS).where(_KEYS.c.secret_digest == secret_digest))
        )

    async def delete(self, *, user_id: str, key_id: str) -> bool:
        """Delete this user's API key. False when the id is not theirs.

        The owner is part of the statement condition rather than checked after a
        read, so the delete cannot race into removing another user's row.
        """
        removed = await execute(
            delete(_KEYS).where(_KEYS.c.user_id == user_id, _KEYS.c.key_id == key_id)
        )
        return removed == 1

    async def touch(self, key_id: str) -> None:
        """Record use. Best-effort: a failure here must not refuse a valid call."""
        try:
            await execute(
                update(_KEYS)
                .where(_KEYS.c.key_id == key_id)
                .values(last_used_at=func.now())
            )
        except Exception:  # noqa: BLE001 - liveness reporting, never authorization
            logger.warning("API key use was not recorded key=%s", key_id, exc_info=True)
