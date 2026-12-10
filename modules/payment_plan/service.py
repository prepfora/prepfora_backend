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
    UpdatePaymentPlan,
)


class PaymentPlanService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _get_plan_or_404(self, plan_id: UUID) -> PaymentPlan:
        stmt = select(PaymentPlan).where(
            PaymentPlan.id == plan_id,
            PaymentPlan.isDeleted == False,
        )
        plan = (await self.db.execute(stmt)).scalar_one_or_none()
        if not plan:
            raise NotFoundException("Payment plan not found")
        return plan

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

            return ReturnType[PaymentPlanResponse](
                success=True,
                message="Payment plan created successfully",
                data=PaymentPlanResponse.model_validate(plan),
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
                .order_by(PaymentPlan.created_at.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
            plans = (await self.db.execute(stmt)).scalars().all()

            return ReturnType[list[PaymentPlanResponse]](
                success=True,
                message="Payment plans retrieved successfully",
                data=[PaymentPlanResponse.model_validate(p) for p in plans],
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
            return ReturnType[PaymentPlanResponse](
                success=True,
                message="Payment plan retrieved successfully",
                data=PaymentPlanResponse.model_validate(plan),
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

            return ReturnType[PaymentPlanResponse](
                success=True,
                message="Payment plan updated successfully",
                data=PaymentPlanResponse.model_validate(plan),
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

            return ReturnType[PaymentPlanResponse](
                success=True,
                message="Payment plan deleted successfully",
                data=PaymentPlanResponse.model_validate(plan),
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
