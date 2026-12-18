"""Keep the group prompt template on the binding and its accepted messages.

Revision ID: 0033
Revises: 0032
"""

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.types import payload_text

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    for table in ("deployments", "channel_inbound"):
        op.add_column(table, sa.Column("channel_prompt_template", payload_text(), nullable=True))


def downgrade() -> None:
    for table in ("channel_inbound", "deployments"):
        op.drop_column(table, "channel_prompt_template")
