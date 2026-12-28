"""Per-session remote MCP credential metadata (secrets live in SecretStore)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Index, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from astrabox.persistence.sql.base import Base
from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS, string_list_check
from astrabox.persistence.sql.types import KeyText, StringList, payload_text


class SessionMCPCredential(Base):
    """Metadata for a caller-bound credential attached to one Session and MCP server.

    Secret header values are never stored in this table: they live encrypted in
    the configured ``SecretStore`` under ``scope="session-mcp/<session_id>"`` and
    ``key="<credential_id>/headers"``.
    """

    __tablename__ = "session_mcp_credentials"
    __table_args__ = (
        UniqueConstraint("session_id", "server_name", name="uq_session_mcp_credentials_session_server"),
        Index(None, "session_id"),
        string_list_check("header_names"),
        string_list_check("allowed_tools"),
        MYSQL_TABLE_OPTIONS,
    )

    credential_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    session_id: Mapped[str] = mapped_column(KeyText(128))
    user_id: Mapped[str] = mapped_column(KeyText(512))
    server_name: Mapped[str] = mapped_column(KeyText(256))
    target_url: Mapped[str] = mapped_column(payload_text())
    auth_type: Mapped[str] = mapped_column(KeyText(64))
    header_names: Mapped[list[str]] = mapped_column(StringList())
    allowed_tools: Mapped[list[str] | None] = mapped_column(StringList(), nullable=True)
    expires_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
