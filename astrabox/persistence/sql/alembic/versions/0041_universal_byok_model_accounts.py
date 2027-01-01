"""Expand model_accounts to support universal BYOK API key providers.

Revision ID: 0041
Revises: 0040
"""

from alembic import op
import sqlalchemy as sa

from astrabox.persistence.sql.types import KeyText, payload_text

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | None = None
depends_on: str | None = None

_OLD_VENDOR_CHECK = "vendor IN ('chatgpt_plan', 'anthropic_api_key')"
_NEW_VENDOR_CHECK = "vendor IN ('chatgpt_plan', 'anthropic_api_key', 'byok_api_key')"
_CONSTRAINT_NAME = "ck_model_accounts_known_vendor"


def _constraint_name() -> str:
    return op.f(_CONSTRAINT_NAME)


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    if dialect == "sqlite":
        with op.batch_alter_table("model_accounts", recreate="auto") as batch_op:
            batch_op.drop_constraint(_CONSTRAINT_NAME, type_="check")
            batch_op.create_check_constraint(_CONSTRAINT_NAME, _NEW_VENDOR_CHECK)
            batch_op.add_column(sa.Column("provider_type", KeyText(64), nullable=True))
            batch_op.add_column(sa.Column("base_url", payload_text(), nullable=True))
            batch_op.add_column(sa.Column("model_ids_json", payload_text(), nullable=True))
            batch_op.add_column(sa.Column("gateway_meta_json", payload_text(), nullable=True))
        return

    name = _constraint_name()
    op.drop_constraint(name, "model_accounts", type_="check")
    op.create_check_constraint(name, "model_accounts", _NEW_VENDOR_CHECK)
    op.add_column("model_accounts", sa.Column("provider_type", KeyText(64), nullable=True))
    op.add_column("model_accounts", sa.Column("base_url", payload_text(), nullable=True))
    op.add_column("model_accounts", sa.Column("model_ids_json", payload_text(), nullable=True))
    op.add_column("model_accounts", sa.Column("gateway_meta_json", payload_text(), nullable=True))


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM model_accounts WHERE vendor = 'byok_api_key'"))
    bind = op.get_bind()
    dialect = bind.dialect.name
    if dialect == "sqlite":
        with op.batch_alter_table("model_accounts", recreate="auto") as batch_op:
            batch_op.drop_column("gateway_meta_json")
            batch_op.drop_column("model_ids_json")
            batch_op.drop_column("base_url")
            batch_op.drop_column("provider_type")
            batch_op.drop_constraint(_CONSTRAINT_NAME, type_="check")
            batch_op.create_check_constraint(_CONSTRAINT_NAME, _OLD_VENDOR_CHECK)
        return

    name = _constraint_name()
    op.drop_column("model_accounts", "gateway_meta_json")
    op.drop_column("model_accounts", "model_ids_json")
    op.drop_column("model_accounts", "base_url")
    op.drop_column("model_accounts", "provider_type")
    op.drop_constraint(name, "model_accounts", type_="check")
    op.create_check_constraint(name, "model_accounts", _OLD_VENDOR_CHECK)
