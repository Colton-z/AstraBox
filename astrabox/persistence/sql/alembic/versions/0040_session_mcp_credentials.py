"""Create the ``session_mcp_credentials`` table for per-session remote MCP credentials.

Revision ID: 0040
Revises: 0039
"""

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS, string_list_check
from astrabox.persistence.sql.types import KeyText, StringList, UTCDateTime, payload_text

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "session_mcp_credentials",
        sa.Column("credential_id", KeyText(128), nullable=False),
        sa.Column("session_id", KeyText(128), nullable=False),
        sa.Column("user_id", KeyText(512), nullable=False),
        sa.Column("server_name", KeyText(256), nullable=False),
        sa.Column("target_url", payload_text(), nullable=False),
        sa.Column("auth_type", KeyText(64), nullable=False),
        sa.Column("header_names", StringList(), nullable=False),
        sa.Column("allowed_tools", StringList(), nullable=True),
        sa.Column("expires_at", UTCDateTime(), nullable=True),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        string_list_check("header_names"),
        string_list_check("allowed_tools"),
        sa.PrimaryKeyConstraint("credential_id", name=op.f("pk_session_mcp_credentials")),
        sa.UniqueConstraint(
            "session_id",
            "server_name",
            name=op.f("uq_session_mcp_credentials_session_server"),
        ),
        **MYSQL_TABLE_OPTIONS,
    )
    op.create_index(
        op.f("ix_session_mcp_credentials_session_id"),
        "session_mcp_credentials",
        ["session_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_session_mcp_credentials_session_id"),
        table_name="session_mcp_credentials",
    )
    op.drop_table("session_mcp_credentials")
