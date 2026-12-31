"""Create the ``user_api_keys`` table for personal scoped API keys.

Revision ID: 0039
Revises: 0038
"""

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS, string_list_check
from astrabox.persistence.sql.types import KeyText, StringList, UTCDateTime, payload_text

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "user_api_keys",
        sa.Column("key_id", KeyText(128), nullable=False),
        sa.Column("user_id", KeyText(512), nullable=False),
        sa.Column("org_id", payload_text(), nullable=True),
        sa.Column("name", payload_text(), nullable=False),
        sa.Column("key_prefix", KeyText(32), nullable=False),
        sa.Column("scopes", StringList(), nullable=False),
        sa.Column("secret_digest", KeyText(64), nullable=False),
        sa.Column("expires_at", UTCDateTime(), nullable=True),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("last_used_at", UTCDateTime(), nullable=True),
        string_list_check("scopes"),
        sa.PrimaryKeyConstraint("key_id", name=op.f("pk_user_api_keys")),
        sa.UniqueConstraint("secret_digest", name=op.f("uq_user_api_keys_secret_digest")),
        **MYSQL_TABLE_OPTIONS,
    )
    op.create_index(
        op.f("ix_user_api_keys_user_id_created_at"),
        "user_api_keys",
        ["user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_user_api_keys_user_id_created_at"), table_name="user_api_keys")
    op.drop_table("user_api_keys")
