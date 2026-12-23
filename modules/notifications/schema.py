from datetime import datetime
from uuid import UUID
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    body: str
    is_read: bool
    user_id: UUID | None = None
    is_for_admin: bool = False
    read_by: list[str] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CreateNotificationRequest(BaseModel):
    title: str
    body: str = Field(..., validation_alias=AliasChoices("body", "message"))
    user_id: UUID | None = None
    is_for_admin: bool = False

    @field_validator("title", "body")
    @classmethod
    def validate_non_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Field cannot be empty.")
        return v.strip()


class UnreadCountResponse(BaseModel):
    unread_count: int = 0


class MarkAllReadResponse(BaseModel):
    marked_count: int = 0
