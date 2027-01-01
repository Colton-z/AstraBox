"""Create the ``user_mcp_servers`` table for personal self-serve remote MCP servers.

Revision ID: 0042
Revises: 0041
"""

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS, boolean_checks
from astrabox.persistence.sql.types import KeyText, UTCDateTime, payload_text

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "user_mcp_servers",
        sa.Column("server_id", KeyText(128), nullable=False),
        sa.Column("org_id", KeyText(512), nullable=False),
        sa.Column("owner_user_id", KeyText(512), nullable=False),
        sa.Column("name", KeyText(128), nullable=False),
        sa.Column("url", payload_text(), nullable=False),
        sa.Column("transport", KeyText(64), nullable=False),
        sa.Column("auth_type", KeyText(64), nullable=False),
        sa.Column("header_name", KeyText(256), nullable=True),
        sa.Column("description", payload_text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "transport IN ('streamable_http', 'sse')",
            name=op.f("ck_user_mcp_servers_known_transport"),
        ),
        sa.CheckConstraint(
            "auth_type IN ('none', 'bearer', 'header')",
            name=op.f("ck_user_mcp_servers_known_auth_type"),
        ),
        *boolean_checks("enabled"),
        sa.PrimaryKeyConstraint("server_id", name=op.f("pk_user_mcp_servers")),
        sa.UniqueConstraint(
            "owner_user_id",
            "name",
            name=op.f("uq_user_mcp_servers_owner_name"),
        ),
        **MYSQL_TABLE_OPTIONS,
    )
    op.create_index(
        op.f("ix_user_mcp_servers_owner_user_id_updated_at"),
        "user_mcp_servers",
        ["owner_user_id", "updated_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_user_mcp_servers_owner_user_id_updated_at"),
        table_name="user_mcp_servers",
    )
    op.drop_table("user_mcp_servers")
