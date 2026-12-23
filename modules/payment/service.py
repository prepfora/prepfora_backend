import calendar
from datetime import datetime, timezone
from uuid import UUID

from fastapi import Depends
import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from common.classes.return_type import Pagination, ReturnType
from common.config import settings
from common.database import get_db
from common.exceptions.api_exception import APIException
from common.exceptions.bad_request_exception import BadRequestException
from common.exceptions.forbidden_exception import ForbiddenException
from common.exceptions.internal_server_exception import InternalServerException
from common.exceptions.not_found_expection import NotFoundException
from common.logger import logger
from models.payment_model import Payment, PaymentStatus
from models.payment_plan_model import PaymentPlan, PlanDuration
from models.user_model import (
    User,
    is_subscription_active,
    resolve_user_subscription_expiry,
)
from modules.notifications.service import NotificationService
from modules.payment.schema import (
    AdminPaymentResponse,
    CreatePaymentRequest,
    PaymentResponse,
    PaymentUserSummary,
    VerifyPaymentResponse,
)
from modules.payment_plan.service import enrich_payment_plan_response

PAYSTACK_INITIALIZE_URL = "https://api.paystack.co/transaction/initialize"
PAYSTACK_VERIFY_URL = "https://api.paystack.co/transaction/verify/{reference}"


def _add_months(dt: datetime, months: int) -> datetime:
    month_index = dt.month - 1 + months
    year = dt.year + month_index // 12
    month = month_index % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def _calculate_plan_expiry(
    duration: PlanDuration,
    now: datetime | None = None,
    current_expiry: datetime | None = None,
) -> datetime:
    base = now or datetime.now(timezone.utc)
    if current_expiry is not None:
        exp_utc = (
            current_expiry.replace(tzinfo=timezone.utc)
            if current_expiry.tzinfo is None
            else current_expiry.astimezone(timezone.utc)
        )
        if exp_utc > base:
            base = exp_utc
    if duration == PlanDuration.monthly:
        return _add_months(base, 1)
    return _add_months(base, 12)


def _serialize_payment(
    payment: Payment,
    *,
    authorization_url: str | None = None,
    access_code: str | None = None,
) -> PaymentResponse:
    resolved_amount = (
        float(payment.amount)
        if payment.amount is not None
        else (float(payment.payment_plan.amount) if payment.payment_plan else None)
    )
    amount_kobo = int(round(resolved_amount * 100)) if resolved_amount is not None else None
    plan_resp = (
        enrich_payment_plan_response(payment.payment_plan)
        if payment.payment_plan is not None
        else None
    )
    return PaymentResponse(
        id=payment.id,
        user_id=payment.user_id,
        payment_plan_id=payment.payment_plan_id,
        amount=resolved_amount,
        amount_kobo=amount_kobo,
        currency="NGN",
        reference=str(payment.id),
        authorization_url=authorization_url,
        access_code=access_code,
        status=payment.status,
        payment_plan=plan_resp,
        created_at=payment.created_at,
        updated_at=payment.updated_at,
    )


def _serialize_verify_payment(payment: Payment) -> VerifyPaymentResponse:
    base = _serialize_payment(payment)
    user = payment.user
    expiry = resolve_user_subscription_expiry(user) if user else None
    active = is_subscription_active(user.has_active_subscription, expiry) if user else False
    return VerifyPaymentResponse(
        **base.model_dump(),
        has_paid=bool(user.has_paid) if user else False,
        has_active_subscription=active,
        subscription_date=user.subscription_date if user else None,
        subscription_expiry_date=expiry,
        plan_expiry_date=expiry,
    )


def _serialize_admin_payment(payment: Payment) -> AdminPaymentResponse:
    base = _serialize_payment(payment)
    user_summary = None
    if payment.user is not None:
        expiry = resolve_user_subscription_expiry(payment.user)
        user_summary = PaymentUserSummary(
            id=payment.user.id,
            first_name=payment.user.first_name,
            last_name=payment.user.last_name,
            email=payment.user.email,
            has_paid=bool(payment.user.has_paid),
            has_active_subscription=is_subscription_active(
                payment.user.has_active_subscription,
                expiry,
            ),
            subscription_date=payment.user.subscription_date,
            subscription_expiry_date=expiry,
            plan_expiry_date=expiry,
        )
    return AdminPaymentResponse(
        **base.model_dump(),
        user=user_summary,
    )


class PaymentService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create_payment(
        self,
        user_id: UUID,
        payload: CreatePaymentRequest,
    ) -> ReturnType[PaymentResponse]:
        try:
            user_stmt = select(User).where(User.id == user_id, User.isDeleted == False)
            user = (await self.db.execute(user_stmt)).scalar_one_or_none()
            if not user:
                raise NotFoundException("User not found")

            plan_stmt = select(PaymentPlan).where(
                PaymentPlan.id == payload.payment_plan_id,
                PaymentPlan.isDeleted == False,
            )
            plan = (await self.db.execute(plan_stmt)).scalar_one_or_none()
            if not plan:
                raise NotFoundException("Payment plan not found")
            if not plan.is_active:
                raise BadRequestException("Selected payment plan is not active")

            charged_amount = float(plan.amount)
            payment = Payment(
                user_id=user_id,
                payment_plan_id=plan.id,
                amount=charged_amount,
                status=PaymentStatus.pending,
            )
            self.db.add(payment)
            await self.db.commit()

            # Reload with payment_plan relationship
            stmt = (
                select(Payment)
                .options(selectinload(Payment.payment_plan))
                .where(Payment.id == payment.id)
            )
            created_payment = (await self.db.execute(stmt)).scalar_one()

            authorization_url: str | None = None
            access_code: str | None = None

            # Initialize Paystack transaction with exact selected plan amount (in kobo)
            if settings.paystack_secret_key and charged_amount > 0:
                amount_kobo = int(round(charged_amount * 100))
                init_body: dict = {
                    "email": user.email,
                    "amount": amount_kobo,
                    "reference": str(created_payment.id),
                    "currency": "NGN",
                    "metadata": {
                        "payment_id": str(created_payment.id),
                        "payment_plan_id": str(plan.id),
                        "plan_name": plan.name,
                        "duration": plan.duration.value,
                        "user_id": str(user.id),
                    },
                }
                if payload.callback_url and payload.callback_url.strip():
                    init_body["callback_url"] = payload.callback_url.strip()

                try:
                    headers = {
                        "Authorization": f"Bearer {settings.paystack_secret_key}",
                        "Content-Type": "application/json",
                    }
                    async with httpx.AsyncClient(timeout=15.0) as client:
                        resp = await client.post(
                            PAYSTACK_INITIALIZE_URL,
                            json=init_body,
                            headers=headers,
                        )
                    if resp.status_code == 200:
                        init_resp = resp.json()
                        if init_resp.get("status") is True:
                            init_data = init_resp.get("data") or {}
                            authorization_url = init_data.get("authorization_url")
                            access_code = init_data.get("access_code")
                    else:
                        logger.warning(
                            f"Paystack initialize returned HTTP {resp.status_code} "
                            f"for payment {created_payment.id}: {resp.text}"
                        )
                except Exception as init_err:
                    logger.warning(
                        f"Could not initialize Paystack checkout for payment {created_payment.id}: {init_err}"
                    )

            return ReturnType[PaymentResponse](
                success=True,
                message="Payment created successfully",
                data=_serialize_payment(
                    created_payment,
                    authorization_url=authorization_url,
                    access_code=access_code,
                ),
            )
        except APIException:
            await self.db.rollback()
            raise
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Error creating payment for user {user_id}: {e}")
            raise InternalServerException("Failed to create payment")

    async def verify_payment(
        self,
        payment_id: UUID,
        user_id: UUID,
        is_admin: bool = False,
    ) -> ReturnType[VerifyPaymentResponse]:
        try:
            stmt = (
                select(Payment)
                .options(
                    selectinload(Payment.payment_plan),
                    selectinload(Payment.user),
                )
                .where(Payment.id == payment_id, Payment.isDeleted == False)
            )
            payment = (await self.db.execute(stmt)).scalar_one_or_none()
            if not payment:
                raise NotFoundException("Payment not found")

            if not is_admin and payment.user_id != user_id:
                raise ForbiddenException("You are not authorized to verify this payment")

            if payment.status == PaymentStatus.verified:
                if payment.user:
                    now = datetime.now(timezone.utc)
                    updated_user = False
                    if not payment.user.has_paid:
                        payment.user.has_paid = True
                        updated_user = True
                    existing_expiry = resolve_user_subscription_expiry(payment.user)
                    sub_date = (
                        payment.user.subscription_date
                        or payment.updated_at
                        or payment.created_at
                        or now
                    )
                    if payment.user.subscription_date is None:
                        payment.user.subscription_date = sub_date
                        updated_user = True
                    if existing_expiry is None and payment.payment_plan:
                        existing_expiry = _calculate_plan_expiry(
                            payment.payment_plan.duration,
                            now=sub_date,
                            current_expiry=None,
                        )
                    if existing_expiry is not None:
                        if payment.user.subscription_expiry_date is None:
                            payment.user.subscription_expiry_date = existing_expiry
                            updated_user = True
                        if payment.user.plan_expiry_date is None:
                            payment.user.plan_expiry_date = existing_expiry
                            updated_user = True
                        should_be_active = is_subscription_active(True, existing_expiry, now=now)
                        if payment.user.has_active_subscription != should_be_active:
                            payment.user.has_active_subscription = should_be_active
                            updated_user = True
                    if updated_user:
                        payment.user.updated_at = now
                        await self.db.commit()

                return ReturnType[VerifyPaymentResponse](
                    success=True,
                    message="Payment already verified",
                    data=_serialize_verify_payment(payment),
                )

            if not settings.paystack_secret_key:
                raise InternalServerException("Paystack secret key is not configured")

            url = PAYSTACK_VERIFY_URL.format(reference=str(payment.id))
            headers = {
                "Authorization": f"Bearer {settings.paystack_secret_key}",
            }

            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=headers)

            try:
                body = resp.json()
            except ValueError:
                body = {}

            now = datetime.now(timezone.utc)
            paystack_ok = resp.status_code == 200 and body.get("status") is True
            tx_data = body.get("data") or {}
            tx_status = str(tx_data.get("status", "")).lower()

            if paystack_ok and tx_status == "success":
                expected_amount = (
                    float(payment.amount)
                    if payment.amount is not None
                    else (float(payment.payment_plan.amount) if payment.payment_plan else 0.0)
                )
                expected_kobo = int(round(expected_amount * 100))
                paid_kobo = tx_data.get("amount")

                if paid_kobo is not None and int(paid_kobo) < expected_kobo:
                    payment.status = PaymentStatus.failed
                    payment.updated_at = now
                    await self.db.commit()
                    await self.db.refresh(payment)
                    logger.warning(
                        f"Payment {payment.id} amount mismatch: paid={paid_kobo} kobo, "
                        f"expected={expected_kobo} kobo"
                    )
                    return ReturnType[VerifyPaymentResponse](
                        success=False,
                        message="Paid amount does not match the selected subscription plan price",
                        data=_serialize_verify_payment(payment),
                    )

                if payment.amount is None and expected_amount > 0:
                    payment.amount = expected_amount

                payment.status = PaymentStatus.verified
                payment.updated_at = now
                if payment.user:
                    payment.user.has_paid = True
                    if payment.payment_plan:
                        existing_expiry = resolve_user_subscription_expiry(payment.user)
                        expiry_date = _calculate_plan_expiry(
                            payment.payment_plan.duration,
                            now=now,
                            current_expiry=existing_expiry,
                        )
                        payment.user.has_active_subscription = True
                        payment.user.subscription_date = now
                        payment.user.subscription_expiry_date = expiry_date
                        payment.user.plan_expiry_date = expiry_date
                    payment.user.updated_at = now

                await self.db.commit()
                await self.db.refresh(payment)

                # Notify user and admins of successful Pro subscription payment
                try:
                    notif_service = NotificationService(self.db)
                    plan_name = payment.payment_plan.name if payment.payment_plan else "Pro"
                    expiry_str = (
                        payment.user.plan_expiry_date.strftime("%B %d, %Y")
                        if payment.user and payment.user.plan_expiry_date
                        else ""
                    )
                    await notif_service.trigger_notification(
                        title=f"{plan_name} Subscription Activated",
                        body=(
                            f"Your payment of ₦{expected_amount:,.0f} for {plan_name} was successful."
                            + (f" Your Pro access is active until {expiry_str}." if expiry_str else "")
                        ),
                        user_id=payment.user_id,
                        is_for_admin=False,
                    )
                    user_email = payment.user.email if payment.user else str(payment.user_id)
                    await notif_service.trigger_notification(
                        title=f"New Subscription Payment: {plan_name}",
                        body=f"{user_email} subscribed to {plan_name} (₦{expected_amount:,.0f}).",
                        user_id=None,
                        is_for_admin=True,
                    )
                except Exception as notif_err:
                    logger.error(f"Failed to trigger payment notification for {payment.id}: {notif_err}")

                return ReturnType[VerifyPaymentResponse](
                    success=True,
                    message="Payment verified successfully",
                    data=_serialize_verify_payment(payment),
                )

            if paystack_ok and tx_status in {"pending", "ongoing", "queued"}:
                return ReturnType[VerifyPaymentResponse](
                    success=False,
                    message=f"Payment is still {tx_status}",
                    data=_serialize_verify_payment(payment),
                )

            # Verification failed on Paystack
            payment.status = PaymentStatus.failed
            payment.updated_at = now
            await self.db.commit()
            await self.db.refresh(payment)

            failure_message = body.get("message") or "Payment verification failed"
            return ReturnType[VerifyPaymentResponse](
                success=False,
                message=failure_message,
                data=_serialize_verify_payment(payment),
            )
        except APIException:
            await self.db.rollback()
            raise
        except httpx.RequestError as e:
            await self.db.rollback()
            logger.error(f"Paystack request error verifying payment {payment_id}: {e}")
            raise InternalServerException("Unable to reach Paystack verification service")
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Error verifying payment {payment_id}: {e}")
            raise InternalServerException("Failed to verify payment")

    async def get_user_payments(
        self,
        user_id: UUID,
        page: int = 1,
        limit: int = 20,
        status: PaymentStatus | None = None,
        payment_plan_id: UUID | None = None,
        duration: PlanDuration | None = None,
    ) -> ReturnType[list[PaymentResponse]]:
        try:
            if page < 1:
                raise BadRequestException("Page must be greater than 0")
            if limit < 1:
                raise BadRequestException("Limit must be greater than 0")

            filters = [
                Payment.user_id == user_id,
                Payment.isDeleted == False,
            ]
            if status is not None:
                filters.append(Payment.status == status)
            if payment_plan_id is not None:
                filters.append(Payment.payment_plan_id == payment_plan_id)

            base_query = select(Payment).where(*filters)
            count_query = select(func.count(Payment.id)).where(*filters)

            if duration is not None:
                base_query = base_query.join(Payment.payment_plan).where(
                    PaymentPlan.duration == duration,
                    PaymentPlan.isDeleted == False,
                )
                count_query = count_query.join(Payment.payment_plan).where(
                    PaymentPlan.duration == duration,
                    PaymentPlan.isDeleted == False,
                )

            total = (await self.db.execute(count_query)).scalar() or 0

            stmt = (
                base_query.options(selectinload(Payment.payment_plan))
                .order_by(Payment.created_at.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
            payments = (await self.db.execute(stmt)).scalars().all()

            return ReturnType[list[PaymentResponse]](
                success=True,
                message="User payments retrieved successfully",
                data=[_serialize_payment(p) for p in payments],
                pagination=Pagination(total=total, page=page, per_page=limit),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching payments for user {user_id}: {e}")
            raise InternalServerException("Failed to fetch user payments")

    async def get_all_payments(
        self,
        page: int = 1,
        limit: int = 20,
        status: PaymentStatus | None = None,
        payment_plan_id: UUID | None = None,
        user_id: UUID | None = None,
        duration: PlanDuration | None = None,
        search: str | None = None,
    ) -> ReturnType[list[AdminPaymentResponse]]:
        try:
            if page < 1:
                raise BadRequestException("Page must be greater than 0")
            if limit < 1:
                raise BadRequestException("Limit must be greater than 0")

            filters = [Payment.isDeleted == False]
            if status is not None:
                filters.append(Payment.status == status)
            if payment_plan_id is not None:
                filters.append(Payment.payment_plan_id == payment_plan_id)
            if user_id is not None:
                filters.append(Payment.user_id == user_id)

            base_query = select(Payment).where(*filters)
            count_query = select(func.count(Payment.id)).where(*filters)

            if duration is not None:
                base_query = base_query.join(Payment.payment_plan).where(
                    PaymentPlan.duration == duration,
                    PaymentPlan.isDeleted == False,
                )
                count_query = count_query.join(Payment.payment_plan).where(
                    PaymentPlan.duration == duration,
                    PaymentPlan.isDeleted == False,
                )

            if search and search.strip():
                pattern = f"%{search.strip().lower()}%"
                user_search_filter = or_(
                    func.lower(User.email).like(pattern),
                    func.lower(User.first_name).like(pattern),
                    func.lower(User.last_name).like(pattern),
                )
                base_query = base_query.join(Payment.user).where(user_search_filter)
                count_query = count_query.join(Payment.user).where(user_search_filter)

            total = (await self.db.execute(count_query)).scalar() or 0

            stmt = (
                base_query.options(
                    selectinload(Payment.payment_plan),
                    selectinload(Payment.user),
                )
                .order_by(Payment.created_at.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
            payments = (await self.db.execute(stmt)).scalars().all()

            return ReturnType[list[AdminPaymentResponse]](
                success=True,
                message="All payments retrieved successfully",
                data=[_serialize_admin_payment(p) for p in payments],
                pagination=Pagination(total=total, page=page, per_page=limit),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching all payments: {e}")
            raise InternalServerException("Failed to fetch payments")


def get_payment_service(db: AsyncSession = Depends(get_db)) -> PaymentService:
    return PaymentService(db)
