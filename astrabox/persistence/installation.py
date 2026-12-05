"""The installation id: which AstraBox installation a database belongs to.

The one row of the ``installation`` table holds a random id, generated the
first time an installation's database is used. Every replica of the
installation reads the same database, so they share the id, and it survives
restarts and upgrades for as long as the database does. A second installation
has its own database and therefore its own id.

Sandboxes carry the id in their create metadata
(:data:`astrabox.seams.sandbox.SANDBOX_INSTALLATION_METADATA_KEY`), which is
how an installation tells its own boxes from another installation's when both
share one Docker daemon or Kubernetes namespace.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from astrabox.persistence.sql import fetch_value, transaction
from astrabox.persistence.sql.models.platform import Installation
from astrabox.persistence.sql.statements import insert_if_absent_primary_key

_INSTALLATION = Installation.__table__
_INSTALLATION_ID_CACHE: dict[str, str] = {}


def _cache_key() -> str | None:
    try:
        from astrabox.persistence.provider import get_persistence

        url = getattr(get_persistence(), "database_url", None)
        return str(url) if isinstance(url, str) and url else None
    except Exception:
        return None


def clear_installation_id_cache(database_url: str | None = None) -> None:
    """Drop cached installation ids on pool disposal or database reset."""
    if database_url is None:
        _INSTALLATION_ID_CACHE.clear()
        return
    _INSTALLATION_ID_CACHE.pop(database_url, None)


async def load_installation_id() -> str:
    """Return this database's installation id, creating it on first use.

    Replicas starting against a new database race to insert the singleton;
    each reads the winner's id on the same transaction connection.
    """
    cache_key = _cache_key()
    if cache_key is not None:
        cached = _INSTALLATION_ID_CACHE.get(cache_key)
        if cached:
            return cached
    stored = await fetch_value(select(_INSTALLATION.c.installation_id))
    if stored:
        identity = str(stored)
        if cache_key is not None:
            _INSTALLATION_ID_CACHE[cache_key] = identity
        return identity
    async def create(conn: AsyncConnection) -> str:
        await conn.execute(insert_if_absent_primary_key(
            conn, _INSTALLATION,
            {"singleton": True, "installation_id": uuid.uuid4().hex},
        ))
        identity = (await conn.execute(
            select(_INSTALLATION.c.installation_id).with_for_update(read=True)
        )).scalar_one_or_none()
        if not identity:
            raise RuntimeError(
                "the installation row disappeared while this replica read it; restore it "
                "from a backup of this database rather than generating a new id, which "
                "would orphan every sandbox this installation created"
            )
        return str(identity)

    identity = await transaction(create)
    if cache_key is not None:
        _INSTALLATION_ID_CACHE[cache_key] = identity
    return identity


__all__ = ["load_installation_id"]
