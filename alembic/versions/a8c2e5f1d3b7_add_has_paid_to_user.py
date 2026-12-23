"""add has_paid column to user table

Revision ID: a8c2e5f1d3b7
Revises: f6a9c4d3e2b5
Create Date: 2026-12-23 20:56:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a8c2e5f1d3b7"
down_revision: Union[str, Sequence[str], None] = "f6a9c4d3e2b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add has_paid to user table and backfill users with verified payments or subscriptions."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if "user" not in tables:
        return

    user_cols = {c["name"] for c in inspector.get_columns("user")}

    if "has_paid" not in user_cols:
        op.add_column(
            "user",
            sa.Column(
                "has_paid",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        )

    if "payment" in tables:
        conn.execute(
            sa.text(
                """
                UPDATE "user" AS u
                SET has_paid = TRUE
                WHERE EXISTS (
                    SELECT 1
                    FROM payment AS p
                    WHERE p.user_id = u.id
                      AND p.status = 'verified'
                      AND p."isDeleted" = FALSE
                )
                """
            )
        )

    conditions = []
    if "has_active_subscription" in user_cols:
        conditions.append("has_active_subscription = TRUE")
    if "subscription_expiry_date" in user_cols:
        conditions.append("subscription_expiry_date IS NOT NULL")
    if "plan_expiry_date" in user_cols:
        conditions.append("plan_expiry_date IS NOT NULL")

    if conditions:
        conn.execute(
            sa.text(
                f"""
                UPDATE "user"
                SET has_paid = TRUE
                WHERE {' OR '.join(conditions)}
                """
            )
        )


def downgrade() -> None:
    """Remove has_paid column from user table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if "user" not in tables:
        return

    user_cols = {c["name"] for c in inspector.get_columns("user")}
    if "has_paid" in user_cols:
        op.drop_column("user", "has_paid")
