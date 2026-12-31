"""Create the ``user_plugins`` table for personal reusable engine-native Plugins.

Revision ID: 0044
Revises: 0043
"""

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS
from astrabox.persistence.sql.types import KeyText, UTCDateTime, payload_text

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "user_plugins",
        sa.Column("plugin_id", KeyText(128), nullable=False),
        sa.Column("org_id", KeyText(512), nullable=False),
        sa.Column("owner_user_id", KeyText(512), nullable=False),
        sa.Column("name", KeyText(128), nullable=False),
        sa.Column("kind", KeyText(64), nullable=False),
        sa.Column("url", payload_text(), nullable=False),
        sa.Column("protocol", KeyText(16), nullable=False),
        sa.Column("branch", KeyText(256), nullable=True),
        sa.Column("depth", sa.Integer(), nullable=True),
        sa.Column("paths_json", payload_text(), nullable=True),
        sa.Column("description", payload_text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "protocol IN ('https', 'ssh')",
            name=op.f("ck_user_plugins_known_protocol"),
        ),
        sa.PrimaryKeyConstraint("plugin_id", name=op.f("pk_user_plugins")),
        sa.UniqueConstraint(
            "owner_user_id",
            "name",
            name=op.f("uq_user_plugins_owner_name"),
        ),
        **MYSQL_TABLE_OPTIONS,
    )
    op.create_index(
        op.f("ix_user_plugins_owner_user_id_updated_at"),
        "user_plugins",
        ["owner_user_id", "updated_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_user_plugins_owner_user_id_updated_at"),
        table_name="user_plugins",
    )
    op.drop_table("user_plugins")
