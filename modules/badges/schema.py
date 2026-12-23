from datetime import datetime
from typing import Literal
import uuid
from pydantic import BaseModel, ConfigDict, Field


class CreateBadge(BaseModel):
    code: str | None = None
    title: str
    description: str
    image: str = ""
    points_required: int = 0
    is_active: bool = True


class UpdateBadge(BaseModel):
    code: str | None = None
    title: str | None = None
    description: str | None = None
    image: str | None = None
    points_required: int | None = None
    is_active: bool | None = None


class BadgeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str | None = None
    title: str
    description: str
    image: str
    points_required: int
    is_active: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


class UserBadgeDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    badge: BadgeResponse
    earned_at: datetime | None = None
    unlocked: bool = True
    is_locked: bool = False
    status: Literal["unlocked", "locked"] = "unlocked"


class UserDashboardBadgesResponse(BaseModel):
    total_badges: int = 0
    unlocked_count: int = 0
    locked_count: int = 0
    unlocked_badges: list[UserBadgeDetailResponse] = Field(default_factory=list)
    locked_badges: list[UserBadgeDetailResponse] = Field(default_factory=list)
    badges: list[UserBadgeDetailResponse] = Field(default_factory=list)
