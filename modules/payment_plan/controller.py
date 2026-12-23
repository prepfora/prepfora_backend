from uuid import UUID

from fastapi import APIRouter, Depends, Query

from common.classes.return_type import ReturnType
from common.exceptions.api_exception import APIException
from common.exceptions.bad_request_exception import BadRequestException
from common.logger import logger
from models.payment_plan_model import PlanDuration
from modules.payment_plan.schema import (
    CreatePaymentPlan,
    PaymentPlanResponse,
    ProPricingResponse,
    UpdatePaymentPlan,
)
from modules.payment_plan.service import (
    PaymentPlanService,
    enrich_payment_plan_response,
    get_payment_plan_service,
)
from modules.user.controller import require_admin_access

router = APIRouter(
    prefix="/payment-plans",
    tags=["Payment Plans"],
)

admin_payment_plans_router = APIRouter(
    prefix="/admin/payment-plans",
    tags=["Admin Payment Plans"],
    responses={403: {"description": "Forbidden"}},
)


@router.post("", response_model=ReturnType[PaymentPlanResponse], status_code=201)
@admin_payment_plans_router.post("", response_model=ReturnType[PaymentPlanResponse], status_code=201)
async def create_payment_plan(
    payload: CreatePaymentPlan,
    _admin: dict = Depends(require_admin_access),
    service: PaymentPlanService = Depends(get_payment_plan_service),
) -> ReturnType[PaymentPlanResponse]:
    """Admin-only endpoint to create a monthly or yearly payment plan."""
    try:
        return await service.create_plan(payload)
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to create payment plan: {e}")
        raise BadRequestException(str(e))


@router.get("", response_model=ReturnType[list[PaymentPlanResponse]], status_code=200)
async def get_payment_plans(
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page"),
    duration: PlanDuration | None = Query(None, description="Filter by duration (monthly or yearly)"),
    is_active: bool | None = Query(True, description="Filter by active status"),
    service: PaymentPlanService = Depends(get_payment_plan_service),
) -> ReturnType[list[PaymentPlanResponse]]:
    """Get paginated list of payment plans (defaults to active plans)."""
    try:
        return await service.get_plans(page=page, limit=limit, duration=duration, is_active=is_active)
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to fetch payment plans: {e}")
        raise BadRequestException(str(e))


@admin_payment_plans_router.get("", response_model=ReturnType[list[PaymentPlanResponse]], status_code=200)
async def admin_get_payment_plans(
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page"),
    duration: PlanDuration | None = Query(None, description="Filter by duration (monthly or yearly)"),
    is_active: bool | None = Query(None, description="Filter by active status"),
    _admin: dict = Depends(require_admin_access),
    service: PaymentPlanService = Depends(get_payment_plan_service),
) -> ReturnType[list[PaymentPlanResponse]]:
    """Admin-only endpoint to get all payment plans with optional filters."""
    try:
        return await service.get_plans(page=page, limit=limit, duration=duration, is_active=is_active)
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to fetch payment plans for admin: {e}")
        raise BadRequestException(str(e))


@router.get("/pricing", response_model=ReturnType[ProPricingResponse], status_code=200)
@router.get("/pro", response_model=ReturnType[ProPricingResponse], status_code=200)
async def get_pro_subscription_pricing(
    service: PaymentPlanService = Depends(get_payment_plan_service),
) -> ReturnType[ProPricingResponse]:
    """Get monthly (₦1,000) and annual (₦10,000) Pro subscription pricing options with discount details."""
    try:
        return await service.get_pro_pricing()
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to fetch Pro subscription pricing: {e}")
        raise BadRequestException(str(e))


@router.post("/seed", response_model=ReturnType[list[PaymentPlanResponse]], status_code=200)
@admin_payment_plans_router.post("/seed", response_model=ReturnType[list[PaymentPlanResponse]], status_code=200)
async def seed_pro_payment_plans(
    sync_prices: bool = Query(False, description="Also sync existing default plan amounts to ₦1,000 monthly / ₦10,000 annual"),
    _admin: dict = Depends(require_admin_access),
    service: PaymentPlanService = Depends(get_payment_plan_service),
) -> ReturnType[list[PaymentPlanResponse]]:
    """Admin-only endpoint to idempotently seed the default Pro Monthly and Pro Annual plans."""
    try:
        plans = await service.seed_default_pro_plans(sync_prices=sync_prices)
        return ReturnType[list[PaymentPlanResponse]](
            success=True,
            message="Default Pro subscription plans seeded successfully",
            data=[enrich_payment_plan_response(p) for p in plans],
        )
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to seed Pro payment plans: {e}")
        raise BadRequestException(str(e))


@router.get("/{id}", response_model=ReturnType[PaymentPlanResponse], status_code=200)
@admin_payment_plans_router.get("/{id}", response_model=ReturnType[PaymentPlanResponse], status_code=200)
async def get_payment_plan_by_id(
    id: UUID,
    service: PaymentPlanService = Depends(get_payment_plan_service),
) -> ReturnType[PaymentPlanResponse]:
    """Get a payment plan by ID."""
    try:
        return await service.get_plan_by_id(id)
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to fetch payment plan {id}: {e}")
        raise BadRequestException(str(e))


@router.put("/{id}", response_model=ReturnType[PaymentPlanResponse], status_code=200)
@admin_payment_plans_router.put("/{id}", response_model=ReturnType[PaymentPlanResponse], status_code=200)
async def update_payment_plan(
    id: UUID,
    payload: UpdatePaymentPlan,
    _admin: dict = Depends(require_admin_access),
    service: PaymentPlanService = Depends(get_payment_plan_service),
) -> ReturnType[PaymentPlanResponse]:
    """Admin-only endpoint to update a payment plan (including toggling active/inactive)."""
    try:
        return await service.update_plan(id, payload)
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to update payment plan {id}: {e}")
        raise BadRequestException(str(e))


@router.delete("/{id}", response_model=ReturnType[PaymentPlanResponse], status_code=200)
@admin_payment_plans_router.delete("/{id}", response_model=ReturnType[PaymentPlanResponse], status_code=200)
async def delete_payment_plan(
    id: UUID,
    _admin: dict = Depends(require_admin_access),
    service: PaymentPlanService = Depends(get_payment_plan_service),
) -> ReturnType[PaymentPlanResponse]:
    """Admin-only endpoint to soft-delete a payment plan."""
    try:
        return await service.delete_plan(id)
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to delete payment plan {id}: {e}")
        raise BadRequestException(str(e))
