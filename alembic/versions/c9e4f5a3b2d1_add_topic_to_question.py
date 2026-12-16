"""add_topic_to_question

Revision ID: c9e4f5a3b2d1
Revises: b8d3f4a2c1e9
Create Date: 2026-12-10 13:36:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c9e4f5a3b2d1"
down_revision: Union[str, Sequence[str], None] = "b8d3f4a2c1e9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    question_cols = [col["name"] for col in inspector.get_columns("question")]
    if "topic" not in question_cols:
        op.add_column(
            "question",
            sa.Column("topic", sa.String(length=255), nullable=True),
        )


def downgrade() -> None:
    """Downgrade schema."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    question_cols = [col["name"] for col in inspector.get_columns("question")]
    if "topic" in question_cols:
        op.drop_column("question", "topic")
