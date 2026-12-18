"""Keep an attachment's bytes as chunks, and only while the file is on its way to the workspace.

One file in one column value made a database's single-statement limit the
file-size limit (MySQL's ``max_allowed_packet``), and kept every file in the
database for as long as its Session. The bytes of a file the runtime does not
hold yet, staged or sent by an input still waiting, failed or withdrawn, move
to one chunk each; the rest are already in their workspace.

Revision ID: 0037
Revises: 0036
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.schema import MYSQL_TABLE_OPTIONS
from astrabox.persistence.sql.types import KeyText, binary_payload

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "input_attachment_chunks",
        sa.Column("attachment_id", KeyText(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("data", binary_payload(), nullable=False),
        sa.PrimaryKeyConstraint("attachment_id", "seq", name=op.f("pk_input_attachment_chunks")),
        sa.ForeignKeyConstraint(
            ["attachment_id"], ["input_attachments.attachment_id"], ondelete="CASCADE",
            name=op.f("fk_input_attachment_chunks_attachment_id_input_attachments"),
        ),
        **MYSQL_TABLE_OPTIONS,
    )
    op.add_column(
        "input_attachments",
        sa.Column("sent_inline", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.execute(
        "INSERT INTO input_attachment_chunks (attachment_id, seq, data) "
        "SELECT a.attachment_id, 0, a.data FROM input_attachments a "
        "WHERE a.session_id IS NULL OR EXISTS ("
        " SELECT 1 FROM session_inputs i"
        " WHERE i.session_id = a.session_id AND i.input_id = a.input_id"
        " AND i.state <> 'admitted')"
    )
    op.drop_column("input_attachments", "data")


def downgrade() -> None:
    # The bytes already handed to workspaces are not in the database to restore.
    op.add_column("input_attachments", sa.Column("data", binary_payload(), nullable=True))
    op.drop_column("input_attachments", "sent_inline")
    op.drop_table("input_attachment_chunks")
