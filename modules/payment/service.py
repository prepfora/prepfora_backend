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
from models.user_model import User
from modules.payment.schema import (
    AdminPaymentResponse,
    CreatePaymentRequest,
    PaymentResponse,
    VerifyPaymentResponse,
)

PAYSTACK_VERIFY_URL = "https://api.paystack.co/transaction/verify/{reference}"


def _add_months(dt: datetime, months: int) -> datetime:
    month_index = dt.month - 1 + months
    year = dt.year + month_index // 12
    month = month_index % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def _calculate_plan_expiry(duration: PlanDuration, now: datetime | None = None) -> datetime:
    base = now or datetime.now(timezone.utc)
    if duration == PlanDuration.monthly:
        return _add_months(base, 1)
    return _add_months(base, 12)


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

            payment = Payment(
                user_id=user_id,
                payment_plan_id=plan.id,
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

            return ReturnType[PaymentResponse](
                success=True,
                message="Payment created successfully",
                data=PaymentResponse.model_validate(created_payment),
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
                response_data = VerifyPaymentResponse.model_validate(payment)
                response_data.plan_expiry_date = payment.user.plan_expiry_date if payment.user else None
                return ReturnType[VerifyPaymentResponse](
                    success=True,
                    message="Payment already verified",
                    data=response_data,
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
                payment.status = PaymentStatus.verified
                payment.updated_at = now
                if payment.user and payment.payment_plan:
                    payment.user.plan_expiry_date = _calculate_plan_expiry(
                        payment.payment_plan.duration,
                        now=now,
                    )
                    payment.user.updated_at = now

                await self.db.commit()
                await self.db.refresh(payment)

                response_data = VerifyPaymentResponse.model_validate(payment)
                response_data.plan_expiry_date = payment.user.plan_expiry_date if payment.user else None
                return ReturnType[VerifyPaymentResponse](
                    success=True,
                    message="Payment verified successfully",
                    data=response_data,
                )

            if paystack_ok and tx_status in {"pending", "ongoing", "queued"}:
                response_data = VerifyPaymentResponse.model_validate(payment)
                response_data.plan_expiry_date = payment.user.plan_expiry_date if payment.user else None
                return ReturnType[VerifyPaymentResponse](
                    success=False,
                    message=f"Payment is still {tx_status}",
                    data=response_data,
                )

            # Verification failed on Paystack
            payment.status = PaymentStatus.failed
            payment.updated_at = now
            await self.db.commit()
            await self.db.refresh(payment)

            failure_message = body.get("message") or "Payment verification failed"
            response_data = VerifyPaymentResponse.model_validate(payment)
            response_data.plan_expiry_date = payment.user.plan_expiry_date if payment.user else None
            return ReturnType[VerifyPaymentResponse](
                success=False,
                message=failure_message,
                data=response_data,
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
                data=[PaymentResponse.model_validate(p) for p in payments],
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
                data=[AdminPaymentResponse.model_validate(p) for p in payments],
                pagination=Pagination(total=total, page=page, per_page=limit),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching all payments: {e}")
            raise InternalServerException("Failed to fetch payments")


def get_payment_service(db: AsyncSession = Depends(get_db)) -> PaymentService:
    return PaymentService(db)
