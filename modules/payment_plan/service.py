from datetime import datetime, timezone
from uuid import UUID

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.classes.return_type import Pagination, ReturnType
from common.database import get_db
from common.exceptions.api_exception import APIException
from common.exceptions.bad_request_exception import BadRequestException
from common.exceptions.internal_server_exception import InternalServerException
from common.exceptions.not_found_expection import NotFoundException
from common.logger import logger
from models.payment_plan_model import PaymentPlan, PlanDuration
from modules.payment_plan.schema import (
    CreatePaymentPlan,
    PaymentPlanResponse,
    ProPricingResponse,
    UpdatePaymentPlan,
)

PRO_MONTHLY_PRICE = 1000.0
PRO_ANNUAL_PRICE = 10000.0

DEFAULT_PRO_PLANS: list[dict] = [
    {
        "name": "Pro Monthly",
        "description": "Full access to Prepfora Pro features, billed monthly at ₦1,000/month.",
        "benefits": [
            "Unlimited mock and practice examinations",
            "Topic-based practice questions across all subjects",
            "Detailed performance and topic-gap analytics",
            "Priority access to updated question banks",
        ],
        "duration": PlanDuration.monthly,
        "amount": PRO_MONTHLY_PRICE,
        "is_active": True,
    },
    {
        "name": "Pro Annual",
        "description": "Full access to Prepfora Pro features, billed annually at ₦10,000/year — save ₦2,000 (2 months free).",
        "benefits": [
            "Unlimited mock and practice examinations",
            "Topic-based practice questions across all subjects",
            "Detailed performance and topic-gap analytics",
            "Priority access to updated question banks",
            "Save ₦2,000 (2 months free) compared to monthly billing",
        ],
        "duration": PlanDuration.yearly,
        "amount": PRO_ANNUAL_PRICE,
        "is_active": True,
    },
]


def _format_naira(amount: float) -> str:
    if float(amount).is_integer():
        return f"₦{int(amount):,}"
    return f"₦{amount:,.2f}"


def enrich_payment_plan_response(
    plan: PaymentPlan,
    monthly_baseline: float = PRO_MONTHLY_PRICE,
) -> PaymentPlanResponse:
    amount = float(plan.amount or 0.0)
    is_yearly = plan.duration == PlanDuration.yearly
    billing_cycle = "annual" if is_yearly else "monthly"
    formatted_price = (
        f"{_format_naira(amount)}/year" if is_yearly else f"{_format_naira(amount)}/month"
    )
    monthly_equivalent = round(amount / 12.0, 2) if is_yearly else round(amount, 2)

    original_amount: float | None = None
    discount_amount = 0.0
    discount_percentage = 0.0
    discount_label: str | None = None

    if is_yearly and monthly_baseline > 0:
        yearly_at_monthly_rate = round(monthly_baseline * 12.0, 2)
        if yearly_at_monthly_rate > amount:
            original_amount = yearly_at_monthly_rate
            discount_amount = round(yearly_at_monthly_rate - amount, 2)
            discount_percentage = round((discount_amount / yearly_at_monthly_rate) * 100.0, 2)
            months_saved = round(discount_amount / monthly_baseline)
            if months_saved >= 1:
                month_word = "month" if months_saved == 1 else "months"
                discount_label = f"Save {_format_naira(discount_amount)} ({months_saved} {month_word} free)"
            else:
                discount_label = f"Save {_format_naira(discount_amount)} ({discount_percentage:.0f}% off)"

    return PaymentPlanResponse(
        id=plan.id,
        name=plan.name,
        description=plan.description,
        benefits=list(plan.benefits or []),
        duration=plan.duration,
        amount=amount,
        currency="NGN",
        billing_cycle=billing_cycle,
        formatted_price=formatted_price,
        monthly_equivalent=monthly_equivalent,
        original_amount=original_amount,
        discount_amount=discount_amount,
        discount_percentage=discount_percentage,
        discount_label=discount_label,
        is_active=plan.is_active,
        created_at=plan.created_at,
        updated_at=plan.updated_at,
    )


class PaymentPlanService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _get_monthly_baseline(self) -> float:
        stmt = (
            select(PaymentPlan.amount)
            .where(
                PaymentPlan.duration == PlanDuration.monthly,
                PaymentPlan.isDeleted == False,
                PaymentPlan.is_active == True,
            )
            .order_by(PaymentPlan.created_at.asc())
            .limit(1)
        )
        val = (await self.db.execute(stmt)).scalar_one_or_none()
        return float(val) if val and float(val) > 0 else PRO_MONTHLY_PRICE

    async def _get_plan_or_404(self, plan_id: UUID) -> PaymentPlan:
        stmt = select(PaymentPlan).where(
            PaymentPlan.id == plan_id,
            PaymentPlan.isDeleted == False,
        )
        plan = (await self.db.execute(stmt)).scalar_one_or_none()
        if not plan:
            raise NotFoundException("Payment plan not found")
        return plan

    async def seed_default_pro_plans(self, sync_prices: bool = False) -> list[PaymentPlan]:
        """
        Idempotently ensures both the Monthly (₦1,000) and Annual (₦10,000) Pro
        subscription plans exist in the database.
        """
        plans: list[PaymentPlan] = []
        changed = False
        now = datetime.now(timezone.utc)

        for spec in DEFAULT_PRO_PLANS:
            # First look for exact default name, then fallback to any active plan with same duration
            stmt = select(PaymentPlan).where(
                func.lower(PaymentPlan.name) == spec["name"].lower(),
                PaymentPlan.isDeleted == False,
            )
            plan = (await self.db.execute(stmt)).scalars().first()

            if plan is None:
                duration_stmt = (
                    select(PaymentPlan)
                    .where(
                        PaymentPlan.duration == spec["duration"],
                        PaymentPlan.isDeleted == False,
                        PaymentPlan.is_active == True,
                    )
                    .order_by(PaymentPlan.created_at.asc())
                    .limit(1)
                )
                plan = (await self.db.execute(duration_stmt)).scalars().first()

            if plan is None:
                plan = PaymentPlan(
                    name=spec["name"],
                    description=spec["description"],
                    benefits=list(spec["benefits"]),
                    duration=spec["duration"],
                    amount=spec["amount"],
                    is_active=spec["is_active"],
                )
                self.db.add(plan)
                changed = True
                logger.info(
                    f"Seeded default payment plan '{spec['name']}' "
                    f"({spec['duration'].value}, amount={spec['amount']})"
                )
            elif sync_prices:
                if float(plan.amount) != float(spec["amount"]):
                    plan.amount = spec["amount"]
                    plan.updated_at = now
                    changed = True
                if not plan.is_active:
                    plan.is_active = True
                    plan.updated_at = now
                    changed = True

            plans.append(plan)

        if changed:
            await self.db.commit()
            for plan in plans:
                await self.db.refresh(plan)

        return plans

    async def get_pro_pricing(self) -> ReturnType[ProPricingResponse]:
        """
        Returns monthly (₦1,000) and annual (₦10,000) Pro subscription pricing options
        with separate prices and annual discount breakdown.
        """
        try:
            await self.seed_default_pro_plans(sync_prices=False)
            stmt = (
                select(PaymentPlan)
                .where(
                    PaymentPlan.isDeleted == False,
                    PaymentPlan.is_active == True,
                )
                .order_by(PaymentPlan.amount.asc(), PaymentPlan.created_at.asc())
            )
            plans = list((await self.db.execute(stmt)).scalars().all())

            monthly_raw = next((p for p in plans if p.duration == PlanDuration.monthly), None)
            annual_raw = next((p for p in plans if p.duration == PlanDuration.yearly), None)
            monthly_baseline = (
                float(monthly_raw.amount)
                if monthly_raw and float(monthly_raw.amount) > 0
                else PRO_MONTHLY_PRICE
            )

            enriched_plans = [
                enrich_payment_plan_response(p, monthly_baseline=monthly_baseline)
                for p in plans
            ]
            monthly_resp = next(
                (p for p in enriched_plans if p.duration == PlanDuration.monthly),
                None,
            )
            annual_resp = next(
                (p for p in enriched_plans if p.duration == PlanDuration.yearly),
                None,
            )

            return ReturnType[ProPricingResponse](
                success=True,
                message="Pro subscription pricing retrieved successfully",
                data=ProPricingResponse(
                    currency="NGN",
                    monthly=monthly_resp,
                    annual=annual_resp,
                    plans=enriched_plans,
                ),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching Pro pricing: {e}")
            raise InternalServerException("Failed to fetch Pro subscription pricing")

    async def create_plan(self, payload: CreatePaymentPlan) -> ReturnType[PaymentPlanResponse]:
        try:
            plan = PaymentPlan(
                name=payload.name.strip(),
                description=payload.description.strip(),
                benefits=[b.strip() for b in payload.benefits if b.strip()],
                duration=payload.duration,
                amount=payload.amount,
                is_active=payload.is_active,
            )
            self.db.add(plan)
            await self.db.commit()
            await self.db.refresh(plan)

            baseline = await self._get_monthly_baseline()
            return ReturnType[PaymentPlanResponse](
                success=True,
                message="Payment plan created successfully",
                data=enrich_payment_plan_response(plan, monthly_baseline=baseline),
            )
        except APIException:
            await self.db.rollback()
            raise
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Error creating payment plan: {e}")
            raise InternalServerException("Failed to create payment plan")

    async def get_plans(
        self,
        page: int = 1,
        limit: int = 20,
        duration: PlanDuration | None = None,
        is_active: bool | None = None,
    ) -> ReturnType[list[PaymentPlanResponse]]:
        try:
            if page < 1:
                raise BadRequestException("Page must be greater than 0")
            if limit < 1:
                raise BadRequestException("Limit must be greater than 0")

            filters = [PaymentPlan.isDeleted == False]
            if duration is not None:
                filters.append(PaymentPlan.duration == duration)
            if is_active is not None:
                filters.append(PaymentPlan.is_active == is_active)

            total_stmt = select(func.count(PaymentPlan.id)).where(*filters)
            total = (await self.db.execute(total_stmt)).scalar() or 0

            stmt = (
                select(PaymentPlan)
                .where(*filters)
                .order_by(PaymentPlan.amount.asc(), PaymentPlan.created_at.asc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
            plans = (await self.db.execute(stmt)).scalars().all()
            baseline = await self._get_monthly_baseline()

            return ReturnType[list[PaymentPlanResponse]](
                success=True,
                message="Payment plans retrieved successfully",
                data=[enrich_payment_plan_response(p, monthly_baseline=baseline) for p in plans],
                pagination=Pagination(total=total, page=page, per_page=limit),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching payment plans: {e}")
            raise InternalServerException("Failed to fetch payment plans")

    async def get_plan_by_id(self, plan_id: UUID) -> ReturnType[PaymentPlanResponse]:
        try:
            plan = await self._get_plan_or_404(plan_id)
            baseline = await self._get_monthly_baseline()
            return ReturnType[PaymentPlanResponse](
                success=True,
                message="Payment plan retrieved successfully",
                data=enrich_payment_plan_response(plan, monthly_baseline=baseline),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching payment plan {plan_id}: {e}")
            raise InternalServerException("Failed to fetch payment plan")

    async def update_plan(
        self,
        plan_id: UUID,
        payload: UpdatePaymentPlan,
    ) -> ReturnType[PaymentPlanResponse]:
        try:
            plan = await self._get_plan_or_404(plan_id)
            update_data = payload.model_dump(exclude_unset=True)

            if "name" in update_data and update_data["name"] is not None:
                update_data["name"] = update_data["name"].strip()
            if "description" in update_data and update_data["description"] is not None:
                update_data["description"] = update_data["description"].strip()
            if "benefits" in update_data and update_data["benefits"] is not None:
                update_data["benefits"] = [b.strip() for b in update_data["benefits"] if b.strip()]

            for key, value in update_data.items():
                setattr(plan, key, value)

            plan.updated_at = datetime.now(timezone.utc)
            await self.db.commit()
            await self.db.refresh(plan)

            baseline = await self._get_monthly_baseline()
            return ReturnType[PaymentPlanResponse](
                success=True,
                message="Payment plan updated successfully",
                data=enrich_payment_plan_response(plan, monthly_baseline=baseline),
            )
        except APIException:
            await self.db.rollback()
            raise
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Error updating payment plan {plan_id}: {e}")
            raise InternalServerException("Failed to update payment plan")

    async def delete_plan(self, plan_id: UUID) -> ReturnType[PaymentPlanResponse]:
        try:
            plan = await self._get_plan_or_404(plan_id)
            now = datetime.now(timezone.utc)
            plan.isDeleted = True
            plan.deleted_at = now
            plan.updated_at = now
            await self.db.commit()
            await self.db.refresh(plan)

            baseline = await self._get_monthly_baseline()
            return ReturnType[PaymentPlanResponse](
                success=True,
                message="Payment plan deleted successfully",
                data=enrich_payment_plan_response(plan, monthly_baseline=baseline),
            )
        except APIException:
            await self.db.rollback()
            raise
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Error deleting payment plan {plan_id}: {e}")
            raise InternalServerException("Failed to delete payment plan")


def get_payment_plan_service(
    db: AsyncSession = Depends(get_db),
) -> PaymentPlanService:
    return PaymentPlanService(db)
