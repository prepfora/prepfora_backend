"""add_amount_to_payment_plan

Revision ID: b8d3f4a2c1e9
Revises: a7c9e2f1b4d6
Create Date: 2026-12-10 13:17:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b8d3f4a2c1e9"
down_revision: Union[str, Sequence[str], None] = "a7c9e2f1b4d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    plan_cols = [col["name"] for col in inspector.get_columns("payment_plan")]
    if "amount" not in plan_cols:
        op.add_column(
            "payment_plan",
            sa.Column("amount", sa.Float(), nullable=False, server_default="0.0"),
        )
        op.alter_column("payment_plan", "amount", server_default=None)


def downgrade() -> None:
    """Downgrade schema."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    plan_cols = [col["name"] for col in inspector.get_columns("payment_plan")]
    if "amount" in plan_cols:
        op.drop_column("payment_plan", "amount")
