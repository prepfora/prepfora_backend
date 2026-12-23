"""update notification body to text, add payment amount, and add question topic index

Revision ID: e5f8b3c2d1a4
Revises: d4e7a2b9c1f0
Create Date: 2026-12-23 08:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e5f8b3c2d1a4"
down_revision: Union[str, Sequence[str], None] = "d4e7a2b9c1f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema safely for notification body, payment amount, and question topic index."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if "notification" in tables:
        notif_cols = {c["name"]: c for c in inspector.get_columns("notification")}
        if "body" in notif_cols:
            op.alter_column(
                "notification",
                "body",
                existing_type=sa.String(length=255),
                type_=sa.Text(),
                existing_nullable=False,
            )

    if "payment" in tables:
        payment_cols = {c["name"] for c in inspector.get_columns("payment")}
        if "amount" not in payment_cols:
            op.add_column("payment", sa.Column("amount", sa.Float(), nullable=True))

    if "question" in tables:
        question_cols = {c["name"] for c in inspector.get_columns("question")}
        question_indexes = {idx["name"] for idx in inspector.get_indexes("question")}
        if "topic" in question_cols and "ix_question_topic" not in question_indexes:
            op.create_index("ix_question_topic", "question", ["topic"], unique=False)


def downgrade() -> None:
    """Downgrade schema safely."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if "question" in tables:
        question_indexes = {idx["name"] for idx in inspector.get_indexes("question")}
        if "ix_question_topic" in question_indexes:
            op.drop_index("ix_question_topic", table_name="question")

    if "payment" in tables:
        payment_cols = {c["name"] for c in inspector.get_columns("payment")}
        if "amount" in payment_cols:
            op.drop_column("payment", "amount")

    if "notification" in tables:
        notif_cols = {c["name"]: c for c in inspector.get_columns("notification")}
        if "body" in notif_cols:
            op.alter_column(
                "notification",
                "body",
                existing_type=sa.Text(),
                type_=sa.String(length=255),
                existing_nullable=False,
            )
