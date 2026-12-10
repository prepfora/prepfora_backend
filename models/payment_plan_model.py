from enum import Enum
from typing import TYPE_CHECKING
import uuid

from sqlalchemy import Boolean, Float
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Enum as SQLEnum, String

from common.database import Base

if TYPE_CHECKING:
    from models.payment_model import Payment


class PlanDuration(str, Enum):
    monthly = "monthly"
    yearly = "yearly"


class PaymentPlan(Base):
    __tablename__ = "payment_plan"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        default=uuid.uuid4,
        primary_key=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(String, nullable=False)
    benefits: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    duration: Mapped[PlanDuration] = mapped_column(
        SQLEnum(PlanDuration, name="plan_duration"),
        nullable=False,
    )
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Relationships
    payments: Mapped[list["Payment"]] = relationship(
        "Payment",
        back_populates="payment_plan",
        cascade="all, delete-orphan",
    )
