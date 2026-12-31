"""MCP servers an administrator registers, and the keys MCP clients authenticate with."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, Index, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from astrabox.persistence.sql.base import Base
from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS, boolean_checks
from astrabox.persistence.sql.types import KeyText, payload_text


class MCPServer(Base):
    """A remote MCP server registered for an organization.

    Names are unique per organization; the database enforces it, so two
    concurrent registrations of one name cannot both succeed.
    """

    __tablename__ = "mcp_servers"
    __table_args__ = (
        UniqueConstraint("org_id", "name"),
        Index(None, "org_id", "updated_at"),
        *boolean_checks("enabled"),
        MYSQL_TABLE_OPTIONS,
    )

    mcp_server_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    org_id: Mapped[str] = mapped_column(KeyText(512))
    name: Mapped[str] = mapped_column(KeyText(512))
    description: Mapped[str | None] = mapped_column(payload_text())
    url: Mapped[str] = mapped_column(payload_text())
    transport: Mapped[str] = mapped_column(payload_text())
    enabled: Mapped[bool]
    created_by: Mapped[str | None] = mapped_column(payload_text())
    updated_by: Mapped[str | None] = mapped_column(payload_text())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MCPClientToken(Base):
    """An issued MCP client key, stored as the digest of its secret.

    The row never holds the secret: verification hashes what the caller sent
    and looks the digest up, so a leaked backup holds no usable credential.
    """

    __tablename__ = "mcp_client_tokens"
    __table_args__ = (
        Index(None, "user_id", "created_at"),
        MYSQL_TABLE_OPTIONS,
    )

    token_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(KeyText(512))
    org_id: Mapped[str | None] = mapped_column(payload_text())
    name: Mapped[str] = mapped_column(payload_text())
    scope: Mapped[str] = mapped_column(payload_text())
    #: Unique because a digest collision would put two identities behind one secret.
    secret_digest: Mapped[str] = mapped_column(KeyText(64), unique=True)
    expires_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_used_at: Mapped[datetime | None]


class UserMCPServer(Base):
    """A personal remote MCP server owned by one signed-in user.

    Names are unique per owner. Write-only authentication secrets (Bearer token
    or custom static header value) are never stored in this table; they live
    encrypted in ``SecretStore`` under ``scope="user-mcp/<owner_user_id>"`` and
    ``key="<server_id>/secret"``.
    """

    __tablename__ = "user_mcp_servers"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "name", name="uq_user_mcp_servers_owner_name"),
        CheckConstraint(
            "transport IN ('streamable_http', 'sse')",
            name="known_transport",
        ),
        CheckConstraint(
            "auth_type IN ('none', 'bearer', 'header')",
            name="known_auth_type",
        ),
        Index(None, "owner_user_id", "updated_at"),
        *boolean_checks("enabled"),
        MYSQL_TABLE_OPTIONS,
    )

    server_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    org_id: Mapped[str] = mapped_column(KeyText(512))
    owner_user_id: Mapped[str] = mapped_column(KeyText(512))
    name: Mapped[str] = mapped_column(KeyText(128))
    url: Mapped[str] = mapped_column(payload_text())
    transport: Mapped[str] = mapped_column(KeyText(64))
    auth_type: Mapped[str] = mapped_column(KeyText(64))
    header_name: Mapped[str | None] = mapped_column(KeyText(256), nullable=True)
    description: Mapped[str | None] = mapped_column(payload_text(), nullable=True)
    enabled: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
