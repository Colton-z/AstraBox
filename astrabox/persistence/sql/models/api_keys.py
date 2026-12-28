"""User-issued scoped API keys for REST, WebSocket, and A2A authentication."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Index, func
from sqlalchemy.orm import Mapped, mapped_column

from astrabox.persistence.sql.base import Base
from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS, string_list_check
from astrabox.persistence.sql.types import KeyText, StringList, payload_text


class UserAPIKey(Base):
    """A personal scoped API key, stored as the digest of its secret.

    The row never holds the secret: verification hashes what the caller sent
    and looks the digest up, so a leaked backup holds no usable credential.
    """

    __tablename__ = "user_api_keys"
    __table_args__ = (
        Index(None, "user_id", "created_at"),
        string_list_check("scopes"),
        MYSQL_TABLE_OPTIONS,
    )

    key_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(KeyText(512))
    org_id: Mapped[str | None] = mapped_column(payload_text())
    name: Mapped[str] = mapped_column(payload_text())
    key_prefix: Mapped[str] = mapped_column(KeyText(32))
    scopes: Mapped[list[str]] = mapped_column(StringList())
    #: Unique because a digest collision would put two identities behind one secret.
    secret_digest: Mapped[str] = mapped_column(KeyText(64), unique=True)
    expires_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_used_at: Mapped[datetime | None]
