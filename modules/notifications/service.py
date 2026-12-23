from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from fastapi import Depends
from sqlalchemy import and_, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from common.classes.return_type import Pagination, ReturnType
from common.database import get_db
from common.exceptions.api_exception import APIException
from common.exceptions.bad_request_exception import BadRequestException
from common.exceptions.internal_server_exception import InternalServerException
from common.exceptions.not_found_expection import NotFoundException
from common.logger import logger
from models.notification_model import Notification
from models.user_model import User
from modules.notifications.schema import (
    MarkAllReadResponse,
    NotificationResponse,
    UnreadCountResponse,
)


class NotificationService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _serialize_for_user(notification: Notification, user_id_str: str) -> NotificationResponse:
        read_by_list = list(notification.read_by or [])
        if notification.user_id is None:
            is_read = user_id_str in read_by_list
        else:
            is_read = bool(notification.is_read) or (user_id_str in read_by_list)

        return NotificationResponse(
            id=notification.id,
            title=notification.title,
            body=notification.body,
            is_read=is_read,
            user_id=notification.user_id,
            is_for_admin=notification.is_for_admin,
            read_by=read_by_list,
            created_at=notification.created_at,
            updated_at=notification.updated_at,
        )

    @staticmethod
    def _serialize_for_admin(notification: Notification, admin_id_str: str) -> NotificationResponse:
        read_by_list = list(notification.read_by or [])
        is_read = admin_id_str in read_by_list
        return NotificationResponse(
            id=notification.id,
            title=notification.title,
            body=notification.body,
            is_read=is_read,
            user_id=notification.user_id,
            is_for_admin=notification.is_for_admin,
            read_by=read_by_list,
            created_at=notification.created_at,
            updated_at=notification.updated_at,
        )

    @staticmethod
    def _user_visibility_condition(parsed_user_id: UUID):
        """Matches direct notifications for this user as well as platform-wide user broadcasts."""
        return and_(
            Notification.is_for_admin == False,
            Notification.isDeleted == False,
            or_(
                Notification.user_id == parsed_user_id,
                Notification.user_id.is_(None),
            ),
        )

    @staticmethod
    def _user_unread_condition(parsed_user_id: UUID, user_id_str: str):
        not_in_read_by = or_(
            Notification.read_by.is_(None),
            not_(Notification.read_by.any(user_id_str)),
        )
        return or_(
            and_(
                Notification.user_id == parsed_user_id,
                Notification.is_read == False,
                not_in_read_by,
            ),
            and_(
                Notification.user_id.is_(None),
                not_in_read_by,
            ),
        )

    async def trigger_notification(
        self,
        title: str,
        body: str,
        user_id: Optional[UUID | str] = None,
        is_for_admin: bool = False,
        commit: bool = True,
    ) -> ReturnType[NotificationResponse]:
        """
        Creates and persists a notification for a specific user, all users (broadcast when
        user_id is None and is_for_admin is False), or admins (is_for_admin=True).
        """
        try:
            clean_title = (title or "").strip()
            clean_body = (body or "").strip()
            if not clean_title:
                raise BadRequestException("Notification title cannot be empty")
            if not clean_body:
                raise BadRequestException("Notification body cannot be empty")

            parsed_user_id: Optional[UUID] = None
            if user_id is not None and str(user_id).strip() != "":
                try:
                    parsed_user_id = (
                        UUID(str(user_id)) if not isinstance(user_id, UUID) else user_id
                    )
                except (ValueError, TypeError):
                    raise BadRequestException("Invalid user_id format")

                user_stmt = select(User.id).where(
                    User.id == parsed_user_id,
                    User.isDeleted == False,
                )
                existing_user_id = (await self.db.execute(user_stmt)).scalar_one_or_none()
                if existing_user_id is None:
                    raise NotFoundException(f"Target user '{parsed_user_id}' not found")

            logger.info(
                f"Triggering notification: '{clean_title}' "
                f"(user_id={parsed_user_id}, is_for_admin={is_for_admin})"
            )

            notification = Notification(
                title=clean_title[:255],
                body=clean_body,
                user_id=parsed_user_id,
                is_for_admin=is_for_admin,
                is_read=False,
                read_by=[],
            )

            self.db.add(notification)
            if commit:
                await self.db.commit()
                await self.db.refresh(notification)
            else:
                await self.db.flush()

            return ReturnType[NotificationResponse](
                success=True,
                message="Notification triggered successfully",
                data=NotificationResponse.model_validate(notification),
            )
        except APIException:
            if commit:
                await self.db.rollback()
            raise
        except Exception as e:
            logger.error(f"Error triggering notification: {str(e)}")
            if commit:
                await self.db.rollback()
            raise InternalServerException(str(e))

    async def get_user_notifications(
        self,
        user_id: UUID | str,
        page: int = 1,
        limit: int = 20,
        unread_only: bool | None = None,
    ) -> ReturnType[list[NotificationResponse]]:
        try:
            if page < 1:
                raise BadRequestException("Page must be greater than 0")
            if limit < 1:
                raise BadRequestException("Limit must be greater than 0")

            try:
                parsed_user_id = UUID(str(user_id)) if not isinstance(user_id, UUID) else user_id
            except (ValueError, TypeError):
                raise BadRequestException("Invalid user ID")

            user_id_str = str(parsed_user_id)
            logger.info(
                f"Fetching notifications for user: {user_id_str} "
                f"(page={page}, limit={limit}, unread_only={unread_only})"
            )

            filters = [self._user_visibility_condition(parsed_user_id)]
            if unread_only is True:
                filters.append(self._user_unread_condition(parsed_user_id, user_id_str))
            elif unread_only is False:
                filters.append(not_(self._user_unread_condition(parsed_user_id, user_id_str)))

            count_stmt = select(func.count()).select_from(Notification).where(*filters)
            total = (await self.db.execute(count_stmt)).scalar_one()

            stmt = (
                select(Notification)
                .where(*filters)
                .order_by(Notification.created_at.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
            notifications = (await self.db.execute(stmt)).scalars().all()
            data = [self._serialize_for_user(n, user_id_str) for n in notifications]

            return ReturnType[list[NotificationResponse]](
                success=True,
                message="User notifications fetched successfully",
                data=data,
                pagination=Pagination(
                    total=total,
                    page=page,
                    per_page=limit,
                ),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching user notifications: {str(e)}")
            raise InternalServerException(str(e))

    async def get_user_unread_count(
        self,
        user_id: UUID | str,
    ) -> ReturnType[UnreadCountResponse]:
        try:
            try:
                parsed_user_id = UUID(str(user_id)) if not isinstance(user_id, UUID) else user_id
            except (ValueError, TypeError):
                raise BadRequestException("Invalid user ID")

            user_id_str = str(parsed_user_id)
            stmt = (
                select(func.count())
                .select_from(Notification)
                .where(
                    self._user_visibility_condition(parsed_user_id),
                    self._user_unread_condition(parsed_user_id, user_id_str),
                )
            )
            unread_count = (await self.db.execute(stmt)).scalar_one()
            return ReturnType[UnreadCountResponse](
                success=True,
                message="Unread notification count fetched successfully",
                data=UnreadCountResponse(unread_count=unread_count),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching unread notification count: {str(e)}")
            raise InternalServerException(str(e))

    async def mark_user_notification_as_read(
        self,
        notification_id: UUID | str,
        user_id: UUID | str,
    ) -> ReturnType[NotificationResponse]:
        try:
            try:
                parsed_notification_id = (
                    UUID(str(notification_id))
                    if not isinstance(notification_id, UUID)
                    else notification_id
                )
                parsed_user_id = UUID(str(user_id)) if not isinstance(user_id, UUID) else user_id
            except (ValueError, TypeError):
                raise BadRequestException("Invalid notification or user ID")

            user_id_str = str(parsed_user_id)
            logger.info(
                f"Marking notification {parsed_notification_id} as read for user {user_id_str}"
            )

            stmt = select(Notification).where(
                Notification.id == parsed_notification_id,
                self._user_visibility_condition(parsed_user_id),
            )
            notification = (await self.db.execute(stmt)).scalar_one_or_none()
            if not notification:
                raise NotFoundException("Notification not found")

            read_by_list = list(notification.read_by or [])
            if user_id_str not in read_by_list:
                read_by_list.append(user_id_str)
                notification.read_by = read_by_list
                flag_modified(notification, "read_by")

            if notification.user_id == parsed_user_id:
                notification.is_read = True

            notification.updated_at = datetime.now(timezone.utc)
            await self.db.commit()
            await self.db.refresh(notification)

            return ReturnType[NotificationResponse](
                success=True,
                message="Notification marked as read",
                data=self._serialize_for_user(notification, user_id_str),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error marking notification as read: {str(e)}")
            await self.db.rollback()
            raise InternalServerException(str(e))

    async def mark_all_user_notifications_as_read(
        self,
        user_id: UUID | str,
    ) -> ReturnType[MarkAllReadResponse]:
        try:
            try:
                parsed_user_id = UUID(str(user_id)) if not isinstance(user_id, UUID) else user_id
            except (ValueError, TypeError):
                raise BadRequestException("Invalid user ID")

            user_id_str = str(parsed_user_id)
            stmt = select(Notification).where(
                self._user_visibility_condition(parsed_user_id),
                self._user_unread_condition(parsed_user_id, user_id_str),
            )
            unread_notifications = list((await self.db.execute(stmt)).scalars().all())
            now = datetime.now(timezone.utc)

            for notification in unread_notifications:
                read_by_list = list(notification.read_by or [])
                if user_id_str not in read_by_list:
                    read_by_list.append(user_id_str)
                    notification.read_by = read_by_list
                    flag_modified(notification, "read_by")
                if notification.user_id == parsed_user_id:
                    notification.is_read = True
                notification.updated_at = now

            if unread_notifications:
                await self.db.commit()

            return ReturnType[MarkAllReadResponse](
                success=True,
                message=f"Marked {len(unread_notifications)} notification(s) as read",
                data=MarkAllReadResponse(marked_count=len(unread_notifications)),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error marking all notifications as read: {str(e)}")
            await self.db.rollback()
            raise InternalServerException(str(e))

    async def delete_user_notification(
        self,
        notification_id: UUID | str,
        user_id: UUID | str,
    ) -> ReturnType[NotificationResponse]:
        try:
            try:
                parsed_notification_id = (
                    UUID(str(notification_id))
                    if not isinstance(notification_id, UUID)
                    else notification_id
                )
                parsed_user_id = UUID(str(user_id)) if not isinstance(user_id, UUID) else user_id
            except (ValueError, TypeError):
                raise BadRequestException("Invalid notification or user ID")

            stmt = select(Notification).where(
                Notification.id == parsed_notification_id,
                Notification.user_id == parsed_user_id,
                Notification.is_for_admin == False,
                Notification.isDeleted == False,
            )
            notification = (await self.db.execute(stmt)).scalar_one_or_none()
            if not notification:
                raise NotFoundException("Notification not found")

            now = datetime.now(timezone.utc)
            notification.isDeleted = True
            notification.deleted_at = now
            notification.updated_at = now
            await self.db.commit()
            await self.db.refresh(notification)

            return ReturnType[NotificationResponse](
                success=True,
                message="Notification deleted successfully",
                data=self._serialize_for_user(notification, str(parsed_user_id)),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error deleting notification: {str(e)}")
            await self.db.rollback()
            raise InternalServerException(str(e))

    async def get_admin_notifications(
        self,
        admin_id: UUID | str,
        page: int = 1,
        limit: int = 20,
        include_read: bool = False,
    ) -> ReturnType[list[NotificationResponse]]:
        try:
            if page < 1:
                raise BadRequestException("Page must be greater than 0")
            if limit < 1:
                raise BadRequestException("Limit must be greater than 0")

            admin_id_str = str(admin_id)
            logger.info(
                f"Fetching admin notifications for admin: {admin_id_str} "
                f"(page={page}, limit={limit}, include_read={include_read})"
            )

            filters = [
                Notification.is_for_admin == True,
                Notification.isDeleted == False,
            ]
            if not include_read:
                filters.append(
                    or_(
                        Notification.read_by.is_(None),
                        not_(Notification.read_by.any(admin_id_str)),
                    )
                )

            count_stmt = select(func.count()).select_from(Notification).where(*filters)
            total = (await self.db.execute(count_stmt)).scalar_one()

            stmt = (
                select(Notification)
                .where(*filters)
                .order_by(Notification.created_at.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
            notifications = (await self.db.execute(stmt)).scalars().all()
            data = [self._serialize_for_admin(n, admin_id_str) for n in notifications]

            return ReturnType[list[NotificationResponse]](
                success=True,
                message="Admin notifications fetched successfully",
                data=data,
                pagination=Pagination(
                    total=total,
                    page=page,
                    per_page=limit,
                ),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error fetching admin notifications: {str(e)}")
            raise InternalServerException(str(e))

    async def mark_admin_notification_as_read(
        self,
        notification_id: UUID | str,
        admin_id: UUID | str,
    ) -> ReturnType[NotificationResponse]:
        try:
            try:
                parsed_notification_id = (
                    UUID(str(notification_id))
                    if not isinstance(notification_id, UUID)
                    else notification_id
                )
            except (ValueError, TypeError):
                raise BadRequestException("Invalid notification ID")

            admin_id_str = str(admin_id)
            logger.info(
                f"Marking admin notification {parsed_notification_id} as read for admin {admin_id_str}"
            )

            stmt = select(Notification).where(
                Notification.id == parsed_notification_id,
                Notification.is_for_admin == True,
                Notification.isDeleted == False,
            )
            notification = (await self.db.execute(stmt)).scalar_one_or_none()
            if not notification:
                raise NotFoundException("Admin notification not found")

            read_by_list = list(notification.read_by or [])
            if admin_id_str not in read_by_list:
                read_by_list.append(admin_id_str)
                notification.read_by = read_by_list
                flag_modified(notification, "read_by")

            notification.updated_at = datetime.now(timezone.utc)
            await self.db.commit()
            await self.db.refresh(notification)

            return ReturnType[NotificationResponse](
                success=True,
                message="Admin notification marked as read",
                data=self._serialize_for_admin(notification, admin_id_str),
            )
        except APIException:
            raise
        except Exception as e:
            logger.error(f"Error marking admin notification as read: {str(e)}")
            await self.db.rollback()
            raise InternalServerException(str(e))


def get_notification_service(db: AsyncSession = Depends(get_db)) -> NotificationService:
    return NotificationService(db)
