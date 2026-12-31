"""Create the ``user_skills`` table for personal reusable Git Skill libraries.

Revision ID: 0043
Revises: 0042
"""

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS
from astrabox.persistence.sql.types import KeyText, UTCDateTime, payload_text

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "user_skills",
        sa.Column("skill_id", KeyText(128), nullable=False),
        sa.Column("org_id", KeyText(512), nullable=False),
        sa.Column("owner_user_id", KeyText(512), nullable=False),
        sa.Column("name", KeyText(128), nullable=False),
        sa.Column("source", payload_text(), nullable=False),
        sa.Column("description", payload_text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("skill_id", name=op.f("pk_user_skills")),
        sa.UniqueConstraint(
            "owner_user_id",
            "name",
            name=op.f("uq_user_skills_owner_name"),
        ),
        **MYSQL_TABLE_OPTIONS,
    )
    op.create_index(
        op.f("ix_user_skills_owner_user_id_updated_at"),
        "user_skills",
        ["owner_user_id", "updated_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_user_skills_owner_user_id_updated_at"),
        table_name="user_skills",
    )
    op.drop_table("user_skills")
