"""Track unclaimed prewarmed conversation workspaces for safe reclamation.

Revision ID: 0033
Revises: 0032
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS, EmptyListDefault, string_list_check
from astrabox.persistence.sql.types import KeyText, StringList, UTCDateTime, payload_text

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "prepared_workspaces",
        sa.Column("workspace_id", KeyText(128), nullable=False),
        sa.Column("environment_name", KeyText(128), nullable=False),
        sa.Column("pool_name", KeyText(128), nullable=False),
        sa.Column("sandbox_backend", KeyText(128), nullable=False),
        sa.Column("storage_provider", KeyText(128), nullable=False),
        sa.Column("slot_id", KeyText(128), nullable=False),
        sa.Column("assignment_id", KeyText(128), nullable=False),
        sa.Column("sandbox_id", KeyText(128), nullable=True),
        sa.Column(
            "storage_subpaths",
            StringList(),
            nullable=False,
            server_default=EmptyListDefault(text_array=True),
        ),
        sa.Column(
            "box_paths",
            StringList(),
            nullable=False,
            server_default=EmptyListDefault(text_array=True),
        ),
        sa.Column("state", KeyText(32), nullable=False),
        sa.Column("claimed_session_id", KeyText(128), nullable=True),
        sa.Column("claimed_at", UTCDateTime(), nullable=True),
        sa.Column("reclaim_owner", KeyText(128), nullable=True),
        sa.Column("reclaim_lease_expires_at", UTCDateTime(), nullable=True),
        sa.Column(
            "reclaim_attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("next_reclaim_at", UTCDateTime(), nullable=True),
        sa.Column("reclaimed_at", UTCDateTime(), nullable=True),
        sa.Column("last_error", payload_text(), nullable=True),
        sa.Column(
            "created_at",
            UTCDateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            UTCDateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("workspace_id", name=op.f("pk_prepared_workspaces")),
        sa.CheckConstraint(
            "state IN ('provisioning', 'ready', 'claimed', 'reclaiming', 'pending_reclaim', 'reclaimed', 'owned_skipped')",
            name=op.f("ck_prepared_workspaces_state"),
        ),
        sa.CheckConstraint(
            "(state = 'claimed') = (claimed_session_id IS NOT NULL)",
            name=op.f("ck_prepared_workspaces_claimed_session"),
        ),
        sa.CheckConstraint(
            "(state = 'reclaimed') = (reclaimed_at IS NOT NULL)",
            name=op.f("ck_prepared_workspaces_reclaimed_at"),
        ),
        string_list_check("storage_subpaths"),
        string_list_check("box_paths"),
        **MYSQL_TABLE_OPTIONS,
    )
    op.create_index(
        "ix_prepared_workspaces_sandbox",
        "prepared_workspaces",
        ["sandbox_backend", "sandbox_id"],
    )
    op.create_index(
        "ix_prepared_workspaces_reclaim",
        "prepared_workspaces",
        ["environment_name", "state", "next_reclaim_at"],
    )
    op.create_index(
        "ix_prepared_workspaces_pool_state",
        "prepared_workspaces",
        ["environment_name", "pool_name", "state"],
    )


def downgrade() -> None:
    op.drop_index("ix_prepared_workspaces_pool_state", table_name="prepared_workspaces")
    op.drop_index("ix_prepared_workspaces_reclaim", table_name="prepared_workspaces")
    op.drop_index("ix_prepared_workspaces_sandbox", table_name="prepared_workspaces")
    op.drop_table("prepared_workspaces")
