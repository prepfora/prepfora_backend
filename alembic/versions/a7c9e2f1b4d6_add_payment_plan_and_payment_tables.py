"""add_payment_plan_and_payment_tables

Revision ID: a7c9e2f1b4d6
Revises: f4a8c91d2e3b
Create Date: 2026-12-07 15:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "a7c9e2f1b4d6"
down_revision: Union[str, Sequence[str], None] = "f4a8c91d2e3b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    # 1. Add plan_expiry_date to user table
    user_cols = [col["name"] for col in inspector.get_columns("user")]
    if "plan_expiry_date" not in user_cols:
        op.add_column(
            "user",
            sa.Column("plan_expiry_date", sa.DateTime(timezone=True), nullable=True),
        )

    # 2. Create payment_plan table
    if "payment_plan" not in existing_tables:
        op.create_table(
            "payment_plan",
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("description", sa.String(), nullable=False),
            sa.Column("benefits", postgresql.ARRAY(sa.String()), nullable=False),
            sa.Column(
                "duration",
                sa.Enum("monthly", "yearly", name="plan_duration"),
                nullable=False,
            ),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column("isDeleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_payment_plan_id"), "payment_plan", ["id"], unique=False)

    # 3. Create payment table
    if "payment" not in existing_tables:
        op.create_table(
            "payment",
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("payment_plan_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column(
                "status",
                sa.Enum("pending", "verified", "failed", name="payment_status"),
                nullable=False,
                server_default="pending",
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column("isDeleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["payment_plan_id"], ["payment_plan.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_payment_id"), "payment", ["id"], unique=False)
        op.create_index(op.f("ix_payment_payment_plan_id"), "payment", ["payment_plan_id"], unique=False)
        op.create_index(op.f("ix_payment_status"), "payment", ["status"], unique=False)
        op.create_index(op.f("ix_payment_user_id"), "payment", ["user_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "payment" in existing_tables:
        op.drop_index(op.f("ix_payment_user_id"), table_name="payment")
        op.drop_index(op.f("ix_payment_status"), table_name="payment")
        op.drop_index(op.f("ix_payment_payment_plan_id"), table_name="payment")
        op.drop_index(op.f("ix_payment_id"), table_name="payment")
        op.drop_table("payment")
        sa.Enum(name="payment_status").drop(conn, checkfirst=True)

    if "payment_plan" in existing_tables:
        op.drop_index(op.f("ix_payment_plan_id"), table_name="payment_plan")
        op.drop_table("payment_plan")
        sa.Enum(name="plan_duration").drop(conn, checkfirst=True)

    user_cols = [col["name"] for col in inspector.get_columns("user")]
    if "plan_expiry_date" in user_cols:
        op.drop_column("user", "plan_expiry_date")
