"""Track workspace hot/cold tiering state, leases, and archive metadata.

Revision ID: 0038
Revises: 0037
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS
from astrabox.persistence.sql.types import KeyText, UTCDateTime, payload_text

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "workspace_tiers",
        sa.Column("workspace_id", KeyText(128), nullable=False),
        sa.Column("environment_name", KeyText(128), nullable=False),
        sa.Column("subject_kind", KeyText(64), nullable=False),
        sa.Column("subject_id", KeyText(128), nullable=False),
        sa.Column("storage_subpath", payload_text(), nullable=False),
        sa.Column("tier_state", KeyText(32), nullable=False),
        sa.Column(
            "generation",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "active_leases",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("lease_owner", KeyText(128), nullable=True),
        sa.Column("lease_expires_at", UTCDateTime(), nullable=True),
        sa.Column("archive_key", payload_text(), nullable=True),
        sa.Column("manifest_key", payload_text(), nullable=True),
        sa.Column("archive_sha256", KeyText(128), nullable=True),
        sa.Column("archive_bytes", sa.BigInteger(), nullable=True),
        sa.Column("total_bytes", sa.BigInteger(), nullable=True),
        sa.Column("file_count", sa.Integer(), nullable=True),
        sa.Column("compression", KeyText(32), nullable=True),
        sa.Column(
            "last_active_at",
            UTCDateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("cooled_at", UTCDateTime(), nullable=True),
        sa.Column("cool_requested_at", UTCDateTime(), nullable=True),
        sa.Column("delete_requested_at", UTCDateTime(), nullable=True),
        sa.Column("cold_expires_at", UTCDateTime(), nullable=True),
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
        sa.PrimaryKeyConstraint("workspace_id", name=op.f("pk_workspace_tiers")),
        sa.CheckConstraint(
            "tier_state IN ('hot', 'cooling', 'cold', 'hydrating', 'cool_skipped', 'cold_purged')",
            name=op.f("ck_workspace_tiers_tier_state"),
        ),
        **MYSQL_TABLE_OPTIONS,
    )
    op.create_index(
        "ix_workspace_tiers_idle",
        "workspace_tiers",
        ["environment_name", "tier_state", "last_active_at"],
    )
    op.create_index(
        "ix_workspace_tiers_cool_req",
        "workspace_tiers",
        ["environment_name", "tier_state", "cool_requested_at"],
    )
    op.create_index(
        "ix_workspace_tiers_cold_exp",
        "workspace_tiers",
        ["environment_name", "tier_state", "cold_expires_at"],
    )
    op.create_index(
        "ix_workspace_tiers_subject",
        "workspace_tiers",
        ["subject_kind", "subject_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_workspace_tiers_subject", table_name="workspace_tiers")
    op.drop_index("ix_workspace_tiers_cold_exp", table_name="workspace_tiers")
    op.drop_index("ix_workspace_tiers_cool_req", table_name="workspace_tiers")
    op.drop_index("ix_workspace_tiers_idle", table_name="workspace_tiers")
    op.drop_table("workspace_tiers")
