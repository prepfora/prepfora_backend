"""add user subscription status and timestamp fields

Revision ID: f6a9c4d3e2b5
Revises: e5f8b3c2d1a4
Create Date: 2026-12-23 17:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f6a9c4d3e2b5"
down_revision: Union[str, Sequence[str], None] = "e5f8b3c2d1a4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add has_active_subscription, subscription_date, and subscription_expiry_date to user."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if "user" not in tables:
        return

    user_cols = {c["name"] for c in inspector.get_columns("user")}

    if "has_active_subscription" not in user_cols:
        op.add_column(
            "user",
            sa.Column(
                "has_active_subscription",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        )

    if "subscription_date" not in user_cols:
        op.add_column(
            "user",
            sa.Column("subscription_date", sa.DateTime(timezone=True), nullable=True),
        )

    if "subscription_expiry_date" not in user_cols:
        op.add_column(
            "user",
            sa.Column("subscription_expiry_date", sa.DateTime(timezone=True), nullable=True),
        )

    # Backfill existing subscribed users safely
    if "plan_expiry_date" in user_cols:
        conn.execute(
            sa.text(
                """
                UPDATE "user"
                SET subscription_expiry_date = plan_expiry_date
                WHERE subscription_expiry_date IS NULL
                  AND plan_expiry_date IS NOT NULL
                """
            )
        )

    if "payment" in tables:
        conn.execute(
            sa.text(
                """
                UPDATE "user" AS u
                SET subscription_date = latest.subscribed_at
                FROM (
                    SELECT user_id, MAX(COALESCE(updated_at, created_at)) AS subscribed_at
                    FROM payment
                    WHERE status = 'verified' AND "isDeleted" = FALSE
                    GROUP BY user_id
                ) AS latest
                WHERE u.id = latest.user_id
                  AND u.subscription_date IS NULL
                """
            )
        )

    expiry_expr = (
        "COALESCE(subscription_expiry_date, plan_expiry_date)"
        if "plan_expiry_date" in user_cols
        else "subscription_expiry_date"
    )
    conn.execute(
        sa.text(
            f"""
            UPDATE "user"
            SET has_active_subscription = TRUE
            WHERE {expiry_expr} > NOW()
            """
        )
    )


def downgrade() -> None:
    """Remove subscription status and timestamp columns from user."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if "user" not in tables:
        return

    user_cols = {c["name"] for c in inspector.get_columns("user")}

    if "subscription_expiry_date" in user_cols:
        op.drop_column("user", "subscription_expiry_date")

    if "subscription_date" in user_cols:
        op.drop_column("user", "subscription_date")

    if "has_active_subscription" in user_cols:
        op.drop_column("user", "has_active_subscription")
