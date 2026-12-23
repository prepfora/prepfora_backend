import uuid
from uuid import UUID
from fastapi import Depends
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.classes.return_type import Pagination, ReturnType
from common.database import get_db
from common.exceptions.bad_request_exception import BadRequestException
from common.exceptions.internal_server_exception import InternalServerException
from common.exceptions.not_found_expection import NotFoundException
from common.logger import logger
from common.services.event_emitters import Send_Email_Payload, ee
from models.badge_model import Badge
from models.examination_model import Examination
from models.user_badge_model import UserBadge
from models.user_model import (
    User,
    is_subscription_active,
    resolve_user_subscription_expiry,
    sync_user_subscription_status,
)
from modules.user.schema import (
    UserBadgeResponse,
    UserBestScoreResponse,
    UserDetailResponse,
    UserListItemResponse,
)


class UserManagementService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_all_users(
        self,
        page: int = 1,
        limit: int = 20,
        search: str | None = None,
    ) -> ReturnType[list[UserListItemResponse]]:
        """
        Retrieves a paginated list of all users on the platform.
        Supports searching across email, first name, last name, and full name.
        """
        try:
            if page < 1:
                raise BadRequestException("Page must be greater than 0")
            if limit < 1:
                raise BadRequestException("Limit must be greater than 0")

            filters = [User.isDeleted == False]

            if search and search.strip():
                clean_term = search.strip().lower()
                pattern = f"%{clean_term}%"
                full_name_expr = func.concat(
                    func.coalesce(User.first_name, ""),
                    " ",
                    func.coalesce(User.last_name, ""),
                )
                filters.append(
                    or_(
                        func.lower(User.email).like(pattern),
                        func.lower(User.first_name).like(pattern),
                        func.lower(User.last_name).like(pattern),
                        func.lower(full_name_expr).like(pattern),
                    )
                )

            # Total count
            total_stmt = select(func.count(User.id)).where(*filters)
            total = (await self.db.execute(total_stmt)).scalar() or 0

            # Users page
            users_stmt = (
                select(User)
                .where(*filters)
                .order_by(User.created_at.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
            users = (await self.db.execute(users_stmt)).scalars().all()

            expired_updated = [u for u in users if sync_user_subscription_status(u)]
            if expired_updated:
                await self.db.commit()

            # Batch load total_exams count for users on this page
            exam_counts: dict[UUID, int] = {}
            if users:
                user_ids = [u.id for u in users]
                exam_stmt = (
                    select(Examination.user_id, func.count(Examination.id))
                    .where(
                        Examination.user_id.in_(user_ids),
                        Examination.isDeleted == False,
                    )
                    .group_by(Examination.user_id)
                )
                exam_results = (await self.db.execute(exam_stmt)).all()
                exam_counts = {uid: count for uid, count in exam_results}

            user_items = []
            for u in users:
                expiry = resolve_user_subscription_expiry(u)
                user_items.append(
                    UserListItemResponse(
                        id=u.id,
                        first_name=u.first_name,
                        last_name=u.last_name,
                        email=u.email,
                        phone=u.phone,
                        state=u.state,
                        university=u.university,
                        examinations=u.examinations,
                        current_expectation=u.current_expectation,
                        current_examination_date=u.current_examination_date,
                        prep_points=u.prep_points or 0,
                        best_score=u.best_score or 0,
                        profile_picture=u.profile_picture,
                        referral_code=u.referral_code,
                        has_paid=bool(u.has_paid),
                        has_active_subscription=is_subscription_active(
                            u.has_active_subscription,
                            expiry,
                        ),
                        subscription_date=u.subscription_date,
                        subscription_expiry_date=expiry,
                        plan_expiry_date=expiry,
                        total_exams=exam_counts.get(u.id, 0),
                        created_at=u.created_at,
                        updated_at=u.updated_at,
                    )
                )

            return ReturnType[list[UserListItemResponse]](
                success=True,
                message="Users retrieved successfully",
                data=user_items,
                pagination=Pagination(
                    total=total,
                    page=page,
                    per_page=limit,
                ),
            )

        except BadRequestException:
            raise
        except Exception as e:
            logger.error(f"Error in get_all_users: {e}")
            raise InternalServerException(str(e))

    async def get_user_by_id(self, user_id: UUID) -> ReturnType[UserDetailResponse]:
        """
        Retrieves user details by user ID along with their exam and badge statistics:
        - total exams taken
        - total mock exams taken
        - total practice exams taken
        - total badges earned (and badge list)
        """
        try:
            # 1. Fetch user
            user_stmt = select(User).where(User.id == user_id, User.isDeleted == False)
            user = (await self.db.execute(user_stmt)).scalars().first()

            if user is None:
                raise NotFoundException(f"User with ID '{user_id}' not found")

            if sync_user_subscription_status(user):
                await self.db.commit()

            # 2. Single query for total, mock, and practice exam counts
            exam_counts_stmt = (
                select(
                    func.count(Examination.id).label("total"),
                    func.count().filter(func.lower(Examination.type) == "mock").label("mock"),
                    func.count().filter(func.lower(Examination.type) == "practice").label("practice"),
                )
                .where(
                    Examination.user_id == user_id,
                    Examination.isDeleted == False,
                )
            )
            exam_row = (await self.db.execute(exam_counts_stmt)).first()
            total_exams = exam_row.total if exam_row else 0
            total_mock_exams = exam_row.mock if exam_row else 0
            total_practice_exams = exam_row.practice if exam_row else 0

            # 3. Fetch badges earned by user
            badges_stmt = (
                select(Badge)
                .join(UserBadge, UserBadge.badge_id == Badge.id)
                .where(
                    UserBadge.user_id == user_id,
                    UserBadge.isDeleted == False,
                    Badge.isDeleted == False,
                )
            )
            badges = (await self.db.execute(badges_stmt)).scalars().all()
            total_badges = len(badges)

            expiry = resolve_user_subscription_expiry(user)
            response_data = UserDetailResponse(
                id=user.id,
                first_name=user.first_name,
                last_name=user.last_name,
                email=user.email,
                phone=user.phone,
                state=user.state,
                university=user.university,
                examinations=user.examinations,
                current_expectation=user.current_expectation,
                current_examination_date=user.current_examination_date,
                prep_points=user.prep_points or 0,
                best_score=user.best_score or 0,
                profile_picture=user.profile_picture,
                referral_code=user.referral_code,
                has_paid=bool(user.has_paid),
                has_active_subscription=is_subscription_active(
                    user.has_active_subscription,
                    expiry,
                ),
                subscription_date=user.subscription_date,
                subscription_expiry_date=expiry,
                plan_expiry_date=expiry,
                created_at=user.created_at,
                updated_at=user.updated_at,
                total_exams=total_exams,
                total_mock_exams=total_mock_exams,
                total_practice_exams=total_practice_exams,
                total_badges=total_badges,
                badges=[UserBadgeResponse.model_validate(b) for b in badges],
            )

            return ReturnType[UserDetailResponse](
                success=True,
                message="User details retrieved successfully",
                data=response_data,
            )

        except (BadRequestException, NotFoundException):
            raise
        except Exception as e:
            logger.error(f"Error in get_user_by_id: {e}")
            raise InternalServerException(str(e))

    async def get_user_best_score(self, user_id: UUID) -> ReturnType[UserBestScoreResponse]:
        """
        Retrieves the best score for a given user.
        """
        try:
            user_stmt = select(User).where(User.id == user_id, User.isDeleted == False)
            user = (await self.db.execute(user_stmt)).scalars().first()
            if user is None:
                raise NotFoundException(f"User with ID '{user_id}' not found")

            return ReturnType[UserBestScoreResponse](
                success=True,
                message="User best score retrieved successfully",
                data=UserBestScoreResponse(
                    user_id=user.id,
                    best_score=user.best_score or 0,
                ),
            )
        except NotFoundException:
            raise
        except Exception as e:
            logger.error(f"Error in get_user_best_score: {e}")
            raise InternalServerException(str(e))

    async def send_email_to_users(
        self,
        emails: list[str],
        message: str,
        subject: str,
    ) -> ReturnType[str]:
        """
        Sends an email to the provided list of user emails.
        If the email list is empty, fetches all active (non-deleted) platform users and sends to them.
        """
        try:
            raw_emails = [e.strip() for e in (emails or []) if e and e.strip()]

            if not raw_emails:
                logger.info("No emails provided, fetching all active platform user emails")
                stmt = select(User.email).where(
                    User.isDeleted == False,
                    User.email.is_not(None),
                )
                result = await self.db.execute(stmt)
                raw_emails = [e.strip() for e in result.scalars().all() if e and e.strip()]

                if not raw_emails:
                    logger.info("No active users found on the platform")
                    raise BadRequestException("No active users found to send email to")

            # Deduplicate emails case-insensitively while preserving order
            seen: set[str] = set()
            recipient_emails: list[str] = []
            for email in raw_emails:
                key = email.lower()
                if key not in seen:
                    seen.add(key)
                    recipient_emails.append(email)

            payload = Send_Email_Payload(
                emails=recipient_emails,
                message=message,
                subject=subject,
            )
            ee.emit("send_emails", payload)

            msg = f"Email sent successfully to {len(recipient_emails)} recipient(s)"
            logger.info(msg)
            return ReturnType[str](
                success=True,
                message=msg,
                data=msg,
            )
        except BadRequestException:
            raise
        except Exception as e:
            logger.error(f"Error in send_email_to_users: {e}")
            raise InternalServerException(str(e))


def get_user_management_service(
    db: AsyncSession = Depends(get_db),
) -> UserManagementService:
    return UserManagementService(db)
