"""update_default_badge_images

Revision ID: d4e7a2b9c1f0
Revises: c9e4f5a3b2d1
Create Date: 2026-12-17 15:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d4e7a2b9c1f0"
down_revision: Union[str, Sequence[str], None] = "c9e4f5a3b2d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEFAULT_BADGE_IMAGES = [
    (
        "profile_complete",
        "Profile Pioneer",
        "https://ryzly-apps.s3.eu-north-1.amazonaws.com/badges/profile_complete.png",
    ),
    (
        "first_practice",
        "First Practice",
        "https://ryzly-apps.s3.eu-north-1.amazonaws.com/badges/first_practice.png",
    ),
    (
        "five_practices",
        "Practice Pro",
        "https://ryzly-apps.s3.eu-north-1.amazonaws.com/badges/five_practices.png",
    ),
    (
        "mock_300_club",
        "300+ Mock Champion",
        "https://ryzly-apps.s3.eu-north-1.amazonaws.com/badges/mock_300_club.png",
    ),
    (
        "ten_day_streak",
        "10-Day Consistency Streak",
        "https://ryzly-apps.s3.eu-north-1.amazonaws.com/badges/ten_day_streak.png",
    ),
]


def upgrade() -> None:
    """Populate S3 badge image URLs for existing default badges."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "badge" not in inspector.get_table_names():
        return

    update_stmt = sa.text(
        """
        UPDATE badge
        SET image = :image
        WHERE ("isDeleted" = FALSE OR "isDeleted" IS NULL)
          AND (code = :code OR title = :title)
        """
    )
    for code, title, image_url in DEFAULT_BADGE_IMAGES:
        conn.execute(update_stmt, {"code": code, "title": title, "image": image_url})


def downgrade() -> None:
    """Revert default badge image URLs back to empty strings."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "badge" not in inspector.get_table_names():
        return

    revert_stmt = sa.text(
        """
        UPDATE badge
        SET image = ''
        WHERE (code = :code OR title = :title)
          AND image = :image
        """
    )
    for code, title, image_url in DEFAULT_BADGE_IMAGES:
        conn.execute(revert_stmt, {"code": code, "title": title, "image": image_url})
