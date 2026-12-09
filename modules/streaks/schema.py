from datetime import date, datetime
import uuid
from pydantic import BaseModel


class StreakSummaryResponse(BaseModel):
    user_id: uuid.UUID
    current_streak: int = 0
    longest_streak: int = 0
    current_pass_streak: int = 0
    longest_pass_streak: int = 0
    total_active_days: int = 0
    is_active_today: bool = False
    last_activity_date: date | None = None
    total_examinations_created: int = 0
    total_completed: int = 0
    total_passed: int = 0
    total_failed: int = 0
    pass_rate: float = 0.0


class DailyStreakItem(BaseModel):
    date: date
    examinations_created: int = 0
    examinations_completed: int = 0
    examinations_passed: int = 0
    examinations_failed: int = 0
    has_activity: bool = False


class StreakHistoryResponse(BaseModel):
    user_id: uuid.UUID
    days: int
    start_date: date
    end_date: date
    current_streak: int = 0
    longest_streak: int = 0
    total_examinations_created: int = 0
    total_passed: int = 0
    history: list[DailyStreakItem] = []


class AdminUserStreakItem(BaseModel):
    user_id: uuid.UUID
    first_name: str | None = None
    last_name: str | None = None
    email: str
    current_streak: int = 0
    longest_streak: int = 0
    total_examinations_created: int = 0
    total_completed: int = 0
    total_passed: int = 0
    pass_rate: float = 0.0
    last_activity_date: date | None = None
    created_at: datetime | None = None
