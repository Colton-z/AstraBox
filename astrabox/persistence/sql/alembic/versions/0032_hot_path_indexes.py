"""Add hot-path indexes for session responses, interactions, and file-change output.

Revision ID: 0032
Revises: 0031
"""

from alembic import op
import sqlalchemy as sa

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_index(
        "ix_session_responses_session_seq_desc",
        "session_responses",
        ["session_id", sa.literal_column("seq DESC")],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.create_index(
            "ix_session_interactions_session_response",
            "session_interactions",
            ["session_id", "response_id"],
        )
        op.create_index(
            "ix_session_output_file_changes",
            "session_output",
            ["session_id", "response_id", "seq"],
            postgresql_where=sa.text("part->>'type' = 'data-file-changes'"),
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.drop_index("ix_session_output_file_changes", table_name="session_output")
        op.drop_index("ix_session_interactions_session_response", table_name="session_interactions")
    op.drop_index("ix_session_responses_session_seq_desc", table_name="session_responses")
