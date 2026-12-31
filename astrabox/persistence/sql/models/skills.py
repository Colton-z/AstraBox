"""Personal reusable Skills saved by individual users."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Index, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from astrabox.persistence.sql.base import Base
from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS
from astrabox.persistence.sql.types import KeyText, payload_text


class UserSkill(Base):
    """A personal Git Skill descriptor owned by one signed-in user.

    Names are unique per owner so a user's Connections → Skills library stays
    clean and easy to pick from when creating or editing Agents.
    """

    __tablename__ = "user_skills"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "name", name="uq_user_skills_owner_name"),
        Index(None, "owner_user_id", "updated_at"),
        MYSQL_TABLE_OPTIONS,
    )

    skill_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    org_id: Mapped[str] = mapped_column(KeyText(512))
    owner_user_id: Mapped[str] = mapped_column(KeyText(512))
    name: Mapped[str] = mapped_column(KeyText(128))
    source: Mapped[str] = mapped_column(payload_text())
    description: Mapped[str | None] = mapped_column(payload_text(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
