from uuid import UUID

from fastapi import APIRouter, Depends, Query

from common.classes.return_type import ReturnType
from common.exceptions.api_exception import APIException
from common.exceptions.bad_request_exception import BadRequestException
from common.logger import logger
from common.services.auth import verify_access_token
from models.payment_model import PaymentStatus
from models.payment_plan_model import PlanDuration
from modules.payment.schema import (
    AdminPaymentResponse,
    CreatePaymentRequest,
    PaymentResponse,
    VerifyPaymentResponse,
)
from modules.payment.service import PaymentService, get_payment_service
from modules.user.controller import require_admin_access

router = APIRouter(
    prefix="/payments",
    tags=["Payments"],
)

admin_payments_router = APIRouter(
    prefix="/admin/payments",
    tags=["Admin Payments"],
    responses={403: {"description": "Forbidden"}},
)


@router.post("", response_model=ReturnType[PaymentResponse], status_code=201)
async def create_payment(
    payload: CreatePaymentRequest,
    auth_data: dict = Depends(verify_access_token),
    service: PaymentService = Depends(get_payment_service),
) -> ReturnType[PaymentResponse]:
    """Create a new pending payment for the authenticated user."""
    try:
        user_id = UUID(str(auth_data.get("sub")))
        return await service.create_payment(user_id=user_id, payload=payload)
    except APIException:
        raise
    except (ValueError, TypeError):
        raise BadRequestException("Invalid user ID in token")
    except Exception as e:
        logger.error(f"Failed to create payment: {e}")
        raise BadRequestException(str(e))


@router.post("/{id}/verify", response_model=ReturnType[VerifyPaymentResponse], status_code=200)
@router.get("/{id}/verify", response_model=ReturnType[VerifyPaymentResponse], status_code=200)
async def verify_payment(
    id: UUID,
    auth_data: dict = Depends(verify_access_token),
    service: PaymentService = Depends(get_payment_service),
) -> ReturnType[VerifyPaymentResponse]:
    """Verify a payment with Paystack using the payment ID as the transaction reference."""
    try:
        user_id = UUID(str(auth_data.get("sub")))
        role = str(auth_data.get("role", "")).lower()
        is_admin = role in ["admin", "superadmin", "super admin"] or auth_data.get("is_admin") is True
        return await service.verify_payment(payment_id=id, user_id=user_id, is_admin=is_admin)
    except APIException:
        raise
    except (ValueError, TypeError):
        raise BadRequestException("Invalid user ID in token")
    except Exception as e:
        logger.error(f"Failed to verify payment {id}: {e}")
        raise BadRequestException(str(e))


@router.get("", response_model=ReturnType[list[PaymentResponse]], status_code=200)
@router.get("/me", response_model=ReturnType[list[PaymentResponse]], status_code=200)
async def get_my_payments(
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page"),
    status: PaymentStatus | None = Query(None, description="Filter by status (pending, verified, failed)"),
    payment_plan_id: UUID | None = Query(None, description="Filter by payment plan ID"),
    duration: PlanDuration | None = Query(None, description="Filter by plan duration (monthly, yearly)"),
    auth_data: dict = Depends(verify_access_token),
    service: PaymentService = Depends(get_payment_service),
) -> ReturnType[list[PaymentResponse]]:
    """Get a paginated list of the authenticated user's payments."""
    try:
        user_id = UUID(str(auth_data.get("sub")))
        return await service.get_user_payments(
            user_id=user_id,
            page=page,
            limit=limit,
            status=status,
            payment_plan_id=payment_plan_id,
            duration=duration,
        )
    except APIException:
        raise
    except (ValueError, TypeError):
        raise BadRequestException("Invalid user ID in token")
    except Exception as e:
        logger.error(f"Failed to fetch user payments: {e}")
        raise BadRequestException(str(e))


@admin_payments_router.get("", response_model=ReturnType[list[AdminPaymentResponse]], status_code=200)
@router.get("/all", response_model=ReturnType[list[AdminPaymentResponse]], status_code=200)
async def admin_get_all_payments(
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page"),
    status: PaymentStatus | None = Query(None, description="Filter by status (pending, verified, failed)"),
    payment_plan_id: UUID | None = Query(None, description="Filter by payment plan ID"),
    user_id: UUID | None = Query(None, description="Filter by user ID"),
    duration: PlanDuration | None = Query(None, description="Filter by plan duration (monthly, yearly)"),
    search: str | None = Query(None, description="Search by user email, first name, or last name"),
    _admin: dict = Depends(require_admin_access),
    service: PaymentService = Depends(get_payment_service),
) -> ReturnType[list[AdminPaymentResponse]]:
    """Admin-only endpoint to get a paginated list of all payments with filters."""
    try:
        return await service.get_all_payments(
            page=page,
            limit=limit,
            status=status,
            payment_plan_id=payment_plan_id,
            user_id=user_id,
            duration=duration,
            search=search,
        )
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to fetch all payments for admin: {e}")
        raise BadRequestException(str(e))
