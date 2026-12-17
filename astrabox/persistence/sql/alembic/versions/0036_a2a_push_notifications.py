"""Persist A2A task callbacks and their delivery checkpoints.

Revision ID: 0036
Revises: 0035
"""

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.types import KeyText, UTCDateTime, payload_json, payload_text

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("agent_task_references", sa.Column("request_data", payload_json(), nullable=True))
    op.create_table(
        "agent_task_push_configs",
        sa.Column("task_id", KeyText(1024), nullable=False),
        sa.Column("environment_name", KeyText(128), nullable=False),
        sa.Column("config_id", KeyText(128), nullable=False),
        sa.Column("sealed_config", payload_text(), nullable=False),
        sa.Column("lease_id", KeyText(32), nullable=True),
        sa.Column("due_at", UTCDateTime(), nullable=True),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("last_digest", KeyText(64), nullable=True),
        sa.PrimaryKeyConstraint("task_id", "environment_name", "config_id", name=op.f("pk_agent_task_push_configs")),
        sa.ForeignKeyConstraint(
            ["task_id"], ["agent_task_references.reference_id"], ondelete="CASCADE",
            name=op.f("fk_agent_task_push_configs_task_id_agent_task_references"),
        ),
        mysql_engine="InnoDB", mysql_row_format="DYNAMIC",
        mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )
    op.create_index("ix_a2a_push_due", "agent_task_push_configs", ["environment_name", "due_at"])


def downgrade() -> None:
    op.drop_table("agent_task_push_configs")
    op.drop_column("agent_task_references", "request_data")
