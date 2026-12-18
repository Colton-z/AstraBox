"""Store independently revocable prewarm webhooks per Agent and Environment.

Revision ID: 0034
Revises: 0033
"""

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.types import KeyText, UTCDateTime, payload_json, payload_text

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "agent_prewarm_webhooks",
        sa.Column("webhook_id", KeyText(64), nullable=False),
        sa.Column("environment_name", KeyText(128), nullable=False),
        sa.Column("agent_id", KeyText(128), nullable=False),
        sa.Column("name", KeyText(512), nullable=False),
        sa.Column("sealed_secret", payload_text(), nullable=False),
        sa.Column("recent_deliveries", payload_json(), nullable=False),
        sa.Column("last_triggered_at", UTCDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("webhook_id", name=op.f("pk_agent_prewarm_webhooks")),
        sa.ForeignKeyConstraint(
            ["agent_id"], ["agents.agent_id"], ondelete="CASCADE",
            name=op.f("fk_agent_prewarm_webhooks_agent_id_agents"),
        ),
        sa.UniqueConstraint(
            "agent_id", "environment_name", "name", name="uq_prewarm_webhook_name",
        ),
        mysql_engine="InnoDB", mysql_row_format="DYNAMIC",
        mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin",
    )


def downgrade() -> None:
    op.drop_table("agent_prewarm_webhooks")
