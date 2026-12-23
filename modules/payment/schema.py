from datetime import datetime
import uuid
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from models.payment_model import PaymentStatus
from models.payment_plan_model import PlanDuration
from modules.payment_plan.schema import PaymentPlanResponse


class CreatePaymentRequest(BaseModel):
    payment_plan_id: uuid.UUID = Field(
        ...,
        validation_alias=AliasChoices("payment_plan_id", "paymentPlanId"),
    )
    callback_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("callback_url", "callbackUrl"),
    )


class PaymentUserSummary(BaseModel):
    id: uuid.UUID
    first_name: str | None = None
    last_name: str | None = None
    email: str
    plan_expiry_date: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class PaymentResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    payment_plan_id: uuid.UUID
    amount: float | None = None
    amount_kobo: int | None = None
    currency: str = "NGN"
    reference: str | None = None
    authorization_url: str | None = None
    access_code: str | None = None
    status: PaymentStatus
    payment_plan: PaymentPlanResponse | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class VerifyPaymentResponse(PaymentResponse):
    plan_expiry_date: datetime | None = None


class AdminPaymentResponse(PaymentResponse):
    user: PaymentUserSummary | None = None
