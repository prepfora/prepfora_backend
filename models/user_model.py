from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING
import uuid

from sqlalchemy import Boolean, DateTime, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Enum as SQLEnum, Integer, String

from common.database import Base

if TYPE_CHECKING:
    from models.user_badge_model import UserBadge
    from models.activity_model import Activity
    from models.payment_model import Payment


class Examination(str, Enum):
    waec = "waec"
    neco = "neco"
    utme = "utme"
    jamb = "jamb"


class User(Base):
    __tablename__ = "user"

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), default=uuid.uuid4, primary_key=True, index=True)
    first_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    phone: Mapped[str] = mapped_column(String(255), nullable=True)
    state: Mapped[str | None] = mapped_column(String(255), nullable=True)
    university: Mapped[str | None] = mapped_column(String(255), nullable=True)
    examinations: Mapped[list[Examination] | None] = mapped_column(ARRAY(SQLEnum(Examination)), nullable=True)
    current_expectation: Mapped[str | None] = mapped_column(String(255), nullable=True)
    current_examination_date: Mapped[str | None] = mapped_column(String(255), nullable=True)
    prep_points: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    best_score: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    profile_picture: Mapped[str | None] = mapped_column(String(255), nullable=True)
    referral_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    plan_expiry_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    has_paid: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    has_active_subscription: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    subscription_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    subscription_expiry_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # 2. Relationship
    activities: Mapped[list["Activity"]] = relationship("Activity", back_populates="user", cascade="all, delete-orphan")
    badges: Mapped[list["UserBadge"]] = relationship("UserBadge", back_populates="user", cascade="all, delete-orphan")
    payments: Mapped[list["Payment"]] = relationship("Payment", back_populates="user", cascade="all, delete-orphan")


def resolve_user_subscription_expiry(user: User) -> datetime | None:
    return user.subscription_expiry_date or user.plan_expiry_date


def is_subscription_active(
    has_active_subscription: bool | None,
    expiry: datetime | None,
    now: datetime | None = None,
) -> bool:
    if not has_active_subscription or expiry is None:
        return False
    current = now or datetime.now(timezone.utc)
    expiry_utc = (
        expiry.replace(tzinfo=timezone.utc)
        if expiry.tzinfo is None
        else expiry.astimezone(timezone.utc)
    )
    return expiry_utc > current


def sync_user_subscription_status(user: User, now: datetime | None = None) -> bool:
    """Flip user.has_active_subscription to False if their subscription has expired.

    Returns True when the user record was modified.
    """
    expiry = resolve_user_subscription_expiry(user)
    if user.has_active_subscription and not is_subscription_active(True, expiry, now=now):
        user.has_active_subscription = False
        return True
    return False
