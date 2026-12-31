"""Personal reusable engine-native Plugins saved by individual users."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, Index, Integer, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from astrabox.persistence.sql.base import Base
from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS
from astrabox.persistence.sql.types import KeyText, payload_text


class UserPlugin(Base):
    """A personal Git Plugin descriptor owned by one signed-in user.

    Names are unique per owner so a user's Connections → Plugins library stays
    clean and easy to pick from when creating or editing Agents.
    """

    __tablename__ = "user_plugins"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "name", name="uq_user_plugins_owner_name"),
        CheckConstraint(
            "protocol IN ('https', 'ssh')",
            name="known_protocol",
        ),
        Index(None, "owner_user_id", "updated_at"),
        MYSQL_TABLE_OPTIONS,
    )

    plugin_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    org_id: Mapped[str] = mapped_column(KeyText(512))
    owner_user_id: Mapped[str] = mapped_column(KeyText(512))
    name: Mapped[str] = mapped_column(KeyText(128))
    kind: Mapped[str] = mapped_column(KeyText(64))
    url: Mapped[str] = mapped_column(payload_text())
    protocol: Mapped[str] = mapped_column(KeyText(16))
    branch: Mapped[str | None] = mapped_column(KeyText(256), nullable=True)
    depth: Mapped[int | None] = mapped_column(Integer, nullable=True)
    paths_json: Mapped[str | None] = mapped_column(payload_text(), nullable=True)
    description: Mapped[str | None] = mapped_column(payload_text(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
