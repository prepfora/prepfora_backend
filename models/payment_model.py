from enum import Enum
from typing import TYPE_CHECKING
import uuid

from sqlalchemy import Float, ForeignKey
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Enum as SQLEnum

from common.database import Base

if TYPE_CHECKING:
    from models.payment_plan_model import PaymentPlan
    from models.user_model import User


class PaymentStatus(str, Enum):
    pending = "pending"
    verified = "verified"
    failed = "failed"


class Payment(Base):
    __tablename__ = "payment"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        default=uuid.uuid4,
        primary_key=True,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user.id"),
        nullable=False,
        index=True,
    )
    payment_plan_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("payment_plan.id"),
        nullable=False,
        index=True,
    )
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[PaymentStatus] = mapped_column(
        SQLEnum(PaymentStatus, name="payment_status"),
        default=PaymentStatus.pending,
        nullable=False,
        index=True,
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="payments")
    payment_plan: Mapped["PaymentPlan"] = relationship("PaymentPlan", back_populates="payments")
