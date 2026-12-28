"""Persistence for per-session remote MCP credential metadata.

Stores only non-secret binding metadata (server name, target URL, header names,
optional tool allowlist, and expiry). Header values live in ``SecretStore``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, func, insert, select, update

from astrabox.persistence.sql import (
    execute,
    fetch_all,
    fetch_one,
    from_iso,
    to_iso,
    transaction,
)
from astrabox.persistence.sql.models.session_mcp_credentials import SessionMCPCredential

_TABLE = SessionMCPCredential.__table__


def _view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    raw_tools = row.get("allowed_tools")
    return {
        **row,
        "header_names": list(row.get("header_names") or ()),
        "allowed_tools": list(raw_tools) if isinstance(raw_tools, (list, tuple)) else None,
        "expires_at": to_iso(row["expires_at"]),
        "created_at": to_iso(row["created_at"]),
        "updated_at": to_iso(row["updated_at"]),
    }


class SessionMCPCredentialRepository:
    """CRUD helpers for ``session_mcp_credentials`` rows."""

    async def upsert(
        self,
        *,
        session_id: str,
        user_id: str,
        server_name: str,
        target_url: str,
        auth_type: str,
        header_names: list[str],
        allowed_tools: list[str] | None,
        expires_at: str | None,
        credential_id: str | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        """Insert or replace ``(session_id, server_name)``.

        Returns ``(saved_row, replaced_credential_id)`` so callers can delete an
        obsolete SecretStore slot when replacing a row with a new id.
        """
        new_id = credential_id or f"smc_{uuid.uuid4().hex}"
        parsed_expires = from_iso(expires_at)

        async def _op(conn: Any) -> tuple[dict[str, Any], str | None]:
            existing = (
                await conn.execute(
                    select(_TABLE).where(
                        _TABLE.c.session_id == session_id,
                        _TABLE.c.server_name == server_name,
                    )
                )
            ).mappings().first()
            replaced_id: str | None = None
            if existing is not None:
                old_id = str(existing["credential_id"])
                if old_id != new_id:
                    replaced_id = old_id
                await conn.execute(
                    update(_TABLE)
                    .where(_TABLE.c.credential_id == old_id)
                    .values(
                        credential_id=new_id,
                        user_id=user_id,
                        target_url=target_url,
                        auth_type=auth_type,
                        header_names=list(header_names),
                        allowed_tools=list(allowed_tools) if allowed_tools is not None else None,
                        expires_at=parsed_expires,
                        updated_at=func.now(),
                    )
                )
            else:
                await conn.execute(
                    insert(_TABLE).values(
                        credential_id=new_id,
                        session_id=session_id,
                        user_id=user_id,
                        server_name=server_name,
                        target_url=target_url,
                        auth_type=auth_type,
                        header_names=list(header_names),
                        allowed_tools=list(allowed_tools) if allowed_tools is not None else None,
                        expires_at=parsed_expires,
                    )
                )
            stored = (
                await conn.execute(
                    select(_TABLE).where(_TABLE.c.credential_id == new_id)
                )
            ).mappings().one()
            return dict(stored), replaced_id

        row, replaced_id = await transaction(_op)
        view = _view(row)
        assert view is not None
        return view, replaced_id

    async def list_for_session(self, session_id: str) -> list[dict[str, Any]]:
        rows = await fetch_all(
            select(_TABLE)
            .where(_TABLE.c.session_id == session_id)
            .order_by(_TABLE.c.server_name.asc())
        )
        return [view for view in map(_view, rows) if view is not None]

    async def get_by_session_and_server(
        self, session_id: str, server_name: str
    ) -> dict[str, Any] | None:
        return _view(
            await fetch_one(
                select(_TABLE).where(
                    _TABLE.c.session_id == session_id,
                    _TABLE.c.server_name == server_name,
                )
            )
        )

    async def delete_by_session_and_server(
        self, session_id: str, server_name: str
    ) -> dict[str, Any] | None:
        async def _op(conn: Any) -> dict[str, Any] | None:
            existing = (
                await conn.execute(
                    select(_TABLE).where(
                        _TABLE.c.session_id == session_id,
                        _TABLE.c.server_name == server_name,
                    )
                )
            ).mappings().first()
            if existing is None:
                return None
            await conn.execute(
                delete(_TABLE).where(
                    _TABLE.c.session_id == session_id,
                    _TABLE.c.server_name == server_name,
                )
            )
            return dict(existing)

        return _view(await transaction(_op))

    async def delete_for_session(self, session_id: str) -> int:
        return await execute(delete(_TABLE).where(_TABLE.c.session_id == session_id))
