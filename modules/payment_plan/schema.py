from datetime import datetime
import uuid
from pydantic import BaseModel, ConfigDict, Field

from models.payment_plan_model import PlanDuration


class CreatePaymentPlan(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(..., min_length=1)
    benefits: list[str] = Field(default_factory=list)
    duration: PlanDuration
    amount: float = Field(..., ge=0)
    is_active: bool = True


class UpdatePaymentPlan(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = Field(None, min_length=1)
    benefits: list[str] | None = None
    duration: PlanDuration | None = None
    amount: float | None = Field(None, ge=0)
    is_active: bool | None = None


class PaymentPlanResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    benefits: list[str]
    duration: PlanDuration
    amount: float
    currency: str = "NGN"
    billing_cycle: str = "monthly"
    formatted_price: str = ""
    monthly_equivalent: float = 0.0
    original_amount: float | None = None
    discount_amount: float = 0.0
    discount_percentage: float = 0.0
    discount_label: str | None = None
    is_active: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class ProPricingResponse(BaseModel):
    currency: str = "NGN"
    monthly: PaymentPlanResponse | None = None
    annual: PaymentPlanResponse | None = None
    plans: list[PaymentPlanResponse] = Field(default_factory=list)
