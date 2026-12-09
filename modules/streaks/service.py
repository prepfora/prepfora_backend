from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from fastapi import Depends
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.classes.return_type import Pagination, ReturnType
from common.database import get_db
from common.exceptions.api_exception import APIException
from common.exceptions.bad_request_exception import BadRequestException
from common.exceptions.internal_server_exception import InternalServerException
from common.exceptions.not_found_expection import NotFoundException
from common.logger import logger
from models.examination_model import Examination
from models.user_model import User
from modules.streaks.schema import (
    AdminUserStreakItem,
    DailyStreakItem,
    StreakHistoryResponse,
    StreakSummaryResponse,
)


def _to_utc_date(dt: datetime) -> date:
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).date()
    return dt.date()


def calculate_streaks(dates: set[date], today: date | None = None) -> tuple[int, int]:
    """Return (current_streak, longest_streak) from a set of UTC activity dates."""
    if not dates:
        return 0, 0

    sorted_dates = sorted(dates)
    longest = 1
    run = 1
    for i in range(1, len(sorted_dates)):
        if (sorted_dates[i] - sorted_dates[i - 1]).days == 1:
            run += 1
            if run > longest:
                longest = run
        else:
            run = 1

    ref_day = today or datetime.now(timezone.utc).date()
    if ref_day in dates:
        cursor = ref_day
    elif (ref_day - timedelta(days=1)) in dates:
        cursor = ref_day - timedelta(days=1)
    else:
        return 0, longest

    current = 0
    while cursor in dates:
        current += 1
        cursor -= timedelta(days=1)

    return current, longest


def is_examination_passed(
    exam_type: str | None,
    score: float | None,
    total_score: int | None,
    pass_percentage: float = 50.0,
) -> bool:
    """Determine whether a completed examination meets the pass threshold."""
    effective_score = float(score) if score is not None else float(total_score or 0)
    is_jamb = str(exam_type or "").strip().lower() in ("jamb", "utme")
    max_score = 400.0 if is_jamb else 100.0
    threshold = (pass_percentage / 100.0) * max_score
    return effective_score >= threshold


class StreakService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _ensure_user_exists(self, user_id: UUID) -> User:
        stmt = select(User).where(User.id == user_id, User.isDeleted == False)
        user = (await self.db.execute(stmt)).scalar_one_or_none()
        if not user:
            raise NotFoundException("User not found")
        return user

    async def _fetch_user_examinations(
        self,
        user_id: UUID,
        mode: str | None = None,
        exam_type: str | None = None,
    ) -> list[Examination]:
        filters = [
            Examination.user_id == user_id,
            Examination.isDeleted == False,
        ]
        if mode and mode.strip():
            filters.append(func.lower(Examination.type) == mode.strip().lower())
        if exam_type and exam_type.strip():
            filters.append(func.lower(Examination.exam_type) == exam_type.strip().lower())

        stmt = select(Examination).where(*filters).order_by(Examination.created_at.asc())
        return list((await self.db.execute(stmt)).scalars().all())

    def _build_summary(
        self,
        user_id: UUID,
        exams: list[Examination],
        pass_percentage: float = 50.0,
        today: date | None = None,
    ) -> StreakSummaryResponse:
        ref_today = today or datetime.now(timezone.utc).date()
        creation_dates: set[date] = set()
        pass_dates: set[date] = set()

        total_completed = 0
        total_passed = 0

        for exam in exams:
            if exam.created_at is not None:
                creation_dates.add(_to_utc_date(exam.created_at))

            if exam.is_completed:
                total_completed += 1
                passed = is_examination_passed(
                    exam_type=exam.exam_type,
                    score=exam.score,
                    total_score=exam.total_score,
                    pass_percentage=pass_percentage,
                )
                if passed:
                    total_passed += 1
                    ts = exam.completed_at or exam.updated_at or exam.created_at
                    if ts is not None:
                        pass_dates.add(_to_utc_date(ts))

        current_streak, longest_streak = calculate_streaks(creation_dates, today=ref_today)
        current_pass_streak, longest_pass_streak = calculate_streaks(pass_dates, today=ref_today)
        total_failed = total_completed - total_passed
        pass_rate = round((total_passed / total_completed) * 100, 2) if total_completed > 0 else 0.0

        return StreakSummaryResponse(
            user_id=user_id,
            current_streak=current_streak,
            longest_streak=longest_streak,
            current_pass_streak=current_pass_streak,
            longest_pass_streak=longest_pass_streak,
            total_active_days=len(creation_dates),
            is_active_today=ref_today in creation_dates,
            last_activity_date=max(creation_dates) if creation_dates else None,
            total_examinations_created=len(exams),
            total_completed=total_completed,
            total_passed=total_passed,
            total_failed=total_failed,
            pass_rate=pass_rate,
        )

    async def get_user_streak_summary(
        self,
        user_id: UUID,
        mode: str | None = None,
        exam_type: str | None = None,
        pass_percentage: float = 50.0,
    ) -> ReturnType[StreakSummaryResponse]:
        try:
            await self._ensure_user_exists(user_id)
            exams = await self._fetch_user_examinations(user_id, mode=mode, exam_type=exam_type)
            summary = self._build_summary(user_id, exams, pass_percentage=pass_percentage)
            return ReturnType[StreakSummaryResponse](
                success=True,
                message="User streak summary retrieved successfully",
                data=summary,
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error computing streak summary for user {user_id}: {e}")
            raise InternalServerException("Failed to fetch streak summary")

    async def get_user_streak_history(
        self,
        user_id: UUID,
        days: int = 30,
        mode: str | None = None,
        exam_type: str | None = None,
        pass_percentage: float = 50.0,
    ) -> ReturnType[StreakHistoryResponse]:
        try:
            if days < 1 or days > 365:
                raise BadRequestException("days must be between 1 and 365")

            await self._ensure_user_exists(user_id)
            exams = await self._fetch_user_examinations(user_id, mode=mode, exam_type=exam_type)
            summary = self._build_summary(user_id, exams, pass_percentage=pass_percentage)

            end_date = datetime.now(timezone.utc).date()
            start_date = end_date - timedelta(days=days - 1)

            created_counts: dict[date, int] = defaultdict(int)
            completed_counts: dict[date, int] = defaultdict(int)
            passed_counts: dict[date, int] = defaultdict(int)
            failed_counts: dict[date, int] = defaultdict(int)

            for exam in exams:
                if exam.created_at is not None:
                    c_date = _to_utc_date(exam.created_at)
                    if start_date <= c_date <= end_date:
                        created_counts[c_date] += 1

                if exam.is_completed:
                    ts = exam.completed_at or exam.updated_at or exam.created_at
                    if ts is not None:
                        comp_date = _to_utc_date(ts)
                        if start_date <= comp_date <= end_date:
                            completed_counts[comp_date] += 1
                            if is_examination_passed(
                                exam_type=exam.exam_type,
                                score=exam.score,
                                total_score=exam.total_score,
                                pass_percentage=pass_percentage,
                            ):
                                passed_counts[comp_date] += 1
                            else:
                                failed_counts[comp_date] += 1

            history: list[DailyStreakItem] = []
            cursor = start_date
            while cursor <= end_date:
                created = created_counts[cursor]
                completed = completed_counts[cursor]
                passed = passed_counts[cursor]
                failed = failed_counts[cursor]
                history.append(
                    DailyStreakItem(
                        date=cursor,
                        examinations_created=created,
                        examinations_completed=completed,
                        examinations_passed=passed,
                        examinations_failed=failed,
                        has_activity=created > 0,
                    )
                )
                cursor += timedelta(days=1)

            return ReturnType[StreakHistoryResponse](
                success=True,
                message="User streak history retrieved successfully",
                data=StreakHistoryResponse(
                    user_id=user_id,
                    days=days,
                    start_date=start_date,
                    end_date=end_date,
                    current_streak=summary.current_streak,
                    longest_streak=summary.longest_streak,
                    total_examinations_created=sum(created_counts.values()),
                    total_passed=sum(passed_counts.values()),
                    history=history,
                ),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error computing streak history for user {user_id}: {e}")
            raise InternalServerException("Failed to fetch streak history")

    async def get_all_user_streaks(
        self,
        page: int = 1,
        limit: int = 20,
        search: str | None = None,
        pass_percentage: float = 50.0,
    ) -> ReturnType[list[AdminUserStreakItem]]:
        try:
            if page < 1:
                raise BadRequestException("Page must be greater than 0")
            if limit < 1:
                raise BadRequestException("Limit must be greater than 0")

            filters = [User.isDeleted == False]
            if search and search.strip():
                pattern = f"%{search.strip().lower()}%"
                filters.append(
                    or_(
                        func.lower(User.email).like(pattern),
                        func.lower(User.first_name).like(pattern),
                        func.lower(User.last_name).like(pattern),
                    )
                )

            total_stmt = select(func.count(User.id)).where(*filters)
            total = (await self.db.execute(total_stmt)).scalar() or 0

            users_stmt = (
                select(User)
                .where(*filters)
                .order_by(User.created_at.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
            users = list((await self.db.execute(users_stmt)).scalars().all())

            exams_by_user: dict[UUID, list[Examination]] = defaultdict(list)
            if users:
                user_ids = [u.id for u in users]
                exams_stmt = select(Examination).where(
                    Examination.user_id.in_(user_ids),
                    Examination.isDeleted == False,
                )
                for exam in (await self.db.execute(exams_stmt)).scalars().all():
                    exams_by_user[exam.user_id].append(exam)

            items: list[AdminUserStreakItem] = []
            for user in users:
                summary = self._build_summary(
                    user.id,
                    exams_by_user[user.id],
                    pass_percentage=pass_percentage,
                )
                items.append(
                    AdminUserStreakItem(
                        user_id=user.id,
                        first_name=user.first_name,
                        last_name=user.last_name,
                        email=user.email,
                        current_streak=summary.current_streak,
                        longest_streak=summary.longest_streak,
                        total_examinations_created=summary.total_examinations_created,
                        total_completed=summary.total_completed,
                        total_passed=summary.total_passed,
                        pass_rate=summary.pass_rate,
                        last_activity_date=summary.last_activity_date,
                        created_at=user.created_at,
                    )
                )

            return ReturnType[list[AdminUserStreakItem]](
                success=True,
                message="User streaks retrieved successfully",
                data=items,
                pagination=Pagination(total=total, page=page, per_page=limit),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching all user streaks: {e}")
            raise InternalServerException("Failed to fetch user streaks")


def get_streak_service(db: AsyncSession = Depends(get_db)) -> StreakService:
    return StreakService(db)
