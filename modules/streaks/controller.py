from uuid import UUID

from fastapi import APIRouter, Depends, Query

from common.classes.return_type import ReturnType
from common.exceptions.api_exception import APIException
from common.exceptions.bad_request_exception import BadRequestException
from common.logger import logger
from common.services.auth import verify_access_token
from modules.streaks.schema import (
    AdminUserStreakItem,
    StreakHistoryResponse,
    StreakSummaryResponse,
)
from modules.streaks.service import StreakService, get_streak_service
from modules.user.controller import require_admin_access

router = APIRouter(
    prefix="/streaks",
    tags=["Streaks"],
)

admin_streaks_router = APIRouter(
    prefix="/admin/streaks",
    tags=["Admin Streaks"],
    responses={403: {"description": "Forbidden"}},
)


@router.get("/me", response_model=ReturnType[StreakSummaryResponse], status_code=200)
async def get_my_streak_summary(
    mode: str | None = Query(None, description="Filter by exam mode (practice or mock)"),
    exam_type: str | None = Query(None, description="Filter by exam type (jamb, waec, neco, utme, post-utme)"),
    pass_percentage: float = Query(50.0, ge=0.0, le=100.0, description="Minimum percentage score to count as passed"),
    auth_data: dict = Depends(verify_access_token),
    service: StreakService = Depends(get_streak_service),
) -> ReturnType[StreakSummaryResponse]:
    """Get the authenticated user's examination creation streak and pass statistics."""
    try:
        user_id = UUID(str(auth_data.get("sub")))
        return await service.get_user_streak_summary(
            user_id=user_id,
            mode=mode,
            exam_type=exam_type,
            pass_percentage=pass_percentage,
        )
    except APIException:
        raise
    except (ValueError, TypeError):
        raise BadRequestException("Invalid user ID in token")
    except Exception as e:
        logger.error(f"Failed to fetch user streak summary: {e}")
        raise BadRequestException(str(e))


@router.get("/me/history", response_model=ReturnType[StreakHistoryResponse], status_code=200)
async def get_my_streak_history(
    days: int = Query(30, ge=1, le=365, description="Number of recent days to include"),
    mode: str | None = Query(None, description="Filter by exam mode (practice or mock)"),
    exam_type: str | None = Query(None, description="Filter by exam type (jamb, waec, neco, utme, post-utme)"),
    pass_percentage: float = Query(50.0, ge=0.0, le=100.0, description="Minimum percentage score to count as passed"),
    auth_data: dict = Depends(verify_access_token),
    service: StreakService = Depends(get_streak_service),
) -> ReturnType[StreakHistoryResponse]:
    """Get daily examination creation and pass history for the authenticated user."""
    try:
        user_id = UUID(str(auth_data.get("sub")))
        return await service.get_user_streak_history(
            user_id=user_id,
            days=days,
            mode=mode,
            exam_type=exam_type,
            pass_percentage=pass_percentage,
        )
    except APIException:
        raise
    except (ValueError, TypeError):
        raise BadRequestException("Invalid user ID in token")
    except Exception as e:
        logger.error(f"Failed to fetch user streak history: {e}")
        raise BadRequestException(str(e))


@router.get("/user/{user_id}", response_model=ReturnType[StreakSummaryResponse], status_code=200)
@admin_streaks_router.get("/user/{user_id}", response_model=ReturnType[StreakSummaryResponse], status_code=200)
async def get_user_streak_summary(
    user_id: UUID,
    mode: str | None = Query(None, description="Filter by exam mode (practice or mock)"),
    exam_type: str | None = Query(None, description="Filter by exam type (jamb, waec, neco, utme, post-utme)"),
    pass_percentage: float = Query(50.0, ge=0.0, le=100.0, description="Minimum percentage score to count as passed"),
    _admin: dict = Depends(require_admin_access),
    service: StreakService = Depends(get_streak_service),
) -> ReturnType[StreakSummaryResponse]:
    """Admin-only endpoint to monitor a specific user's examination streak and pass stats."""
    try:
        return await service.get_user_streak_summary(
            user_id=user_id,
            mode=mode,
            exam_type=exam_type,
            pass_percentage=pass_percentage,
        )
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to fetch streak summary for user {user_id}: {e}")
        raise BadRequestException(str(e))


@router.get("/user/{user_id}/history", response_model=ReturnType[StreakHistoryResponse], status_code=200)
@admin_streaks_router.get("/user/{user_id}/history", response_model=ReturnType[StreakHistoryResponse], status_code=200)
async def get_user_streak_history(
    user_id: UUID,
    days: int = Query(30, ge=1, le=365, description="Number of recent days to include"),
    mode: str | None = Query(None, description="Filter by exam mode (practice or mock)"),
    exam_type: str | None = Query(None, description="Filter by exam type (jamb, waec, neco, utme, post-utme)"),
    pass_percentage: float = Query(50.0, ge=0.0, le=100.0, description="Minimum percentage score to count as passed"),
    _admin: dict = Depends(require_admin_access),
    service: StreakService = Depends(get_streak_service),
) -> ReturnType[StreakHistoryResponse]:
    """Admin-only endpoint to monitor a user's daily examination creation and pass history."""
    try:
        return await service.get_user_streak_history(
            user_id=user_id,
            days=days,
            mode=mode,
            exam_type=exam_type,
            pass_percentage=pass_percentage,
        )
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to fetch streak history for user {user_id}: {e}")
        raise BadRequestException(str(e))


@admin_streaks_router.get("", response_model=ReturnType[list[AdminUserStreakItem]], status_code=200)
async def admin_get_all_user_streaks(
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page"),
    search: str | None = Query(None, description="Search users by email, first name, or last name"),
    pass_percentage: float = Query(50.0, ge=0.0, le=100.0, description="Minimum percentage score to count as passed"),
    _admin: dict = Depends(require_admin_access),
    service: StreakService = Depends(get_streak_service),
) -> ReturnType[list[AdminUserStreakItem]]:
    """Admin-only paginated overview of all users' examination streaks and pass metrics."""
    try:
        return await service.get_all_user_streaks(
            page=page,
            limit=limit,
            search=search,
            pass_percentage=pass_percentage,
        )
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to fetch admin user streaks: {e}")
        raise BadRequestException(str(e))
