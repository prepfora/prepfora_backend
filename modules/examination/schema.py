from pydantic import BaseModel, ConfigDict, Field, AliasChoices, model_validator, field_validator, computed_field
from datetime import datetime
import uuid
import json
from models.examination_model import ExaminationType, Type
from modules.questions.schema import CreateCustomQuestion, QuestionItem
from modules.badges.schema import BadgeResponse


class CreateExamination(BaseModel):
    user_id: uuid.UUID
    type: Type
    subjects: list[str]
    total_question: int | None = None
    total_score: int | None = None
    score: float | None = None
    time: str | None = None
    total_questions_answered: int | None = 0
    total_questions_failed: int | None = 0
    questions_ids: list[int] | None = Field(
        default=None,
        validation_alias=AliasChoices("questions_ids", "question_ids"),
    )
    correct_questions: list[str] | None = None
    failed_questions: list[str] | None = None
    exam_year: str
    exam_type: ExaminationType | str
    topic: str | None = None


class AddExamQuestionsRequest(BaseModel):
    question_ids: list[int] | None = Field(
        default=None,
        validation_alias=AliasChoices("question_ids", "questions_ids", "ids"),
        description="Existing question IDs to attach to the examination",
    )
    questions: list[CreateCustomQuestion] | None = Field(
        default=None,
        description="New custom questions to create and attach to the examination",
    )
    replace: bool = Field(
        default=False,
        description="If true, replaces existing exam questions instead of appending",
    )


class UpdateExamination(BaseModel):
    type: Type | str | None = None
    subjects: list[str] | None = None
    total_question: int | None = None
    total_score: int | None = None
    score: float | None = None
    time: str | None = None
    total_questions_answered: int | None = None
    total_questions_failed: int | None = None
    questions_ids: list[int] | None = Field(
        default=None,
        validation_alias=AliasChoices("questions_ids", "question_ids"),
    )
    correct_questions: list[str] | None = None
    failed_questions: list[str] | None = None
    exam_year: str | None = None
    exam_type: ExaminationType | str | None = None


class AnswerReturn(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    examination_id: uuid.UUID
    user_id: uuid.UUID
    question_id: int
    picked_answer: str | None = None
    correct_answer: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    isDeleted: bool = False

    @computed_field
    @property
    def is_correct(self) -> bool:
        if self.picked_answer is not None and self.correct_answer is not None:
            return self.picked_answer.strip().lower() == self.correct_answer.strip().lower()
        return False


class ExaminationReturn(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    user_id: uuid.UUID
    type: Type | str
    subjects: list[str]
    total_question: int | None = None
    total_score: int | None = None
    score: float | None = None
    time: str | None = None
    total_questions_answered: int
    total_questions_failed: int
    questions_ids: list[int] | None = None
    question_ids: list[int] | None = None
    questions: list[QuestionItem] | None = None
    correct_questions: list[str] | None = None
    failed_questions: list[str] | None = None
    exam_year: str
    exam_type: ExaminationType | str
    topic: str | None = None


class AddExamQuestionsRequest(BaseModel):
    question_ids: list[int] | None = Field(
        default=None,
        validation_alias=AliasChoices("question_ids", "questions_ids", "ids"),
        description="Existing question IDs to attach to the examination",
    )
    questions: list[CreateCustomQuestion] | None = Field(
        default=None,
        description="New custom questions to create and attach to the examination",
    )
    replace: bool = Field(
        default=False,
        description="If true, replaces existing exam questions instead of appending",
    )
    is_completed: bool = False
    completed_at: datetime | None = None
    answers: list[AnswerReturn] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    isDeleted: bool = False

    @field_validator("questions_ids", "question_ids", "subjects", "correct_questions", "failed_questions", mode="before")
    @classmethod
    def parse_array_field(cls, v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except Exception:
                return [v]
        if isinstance(v, list) and v and isinstance(v[0], str) and v[0] == "[" and v[-1] == "]":
            try:
                return json.loads("".join(v))
            except Exception:
                pass
        return v

    @model_validator(mode="after")
    def sync_question_ids(self) -> "ExaminationReturn":
        if self.question_ids is None and self.questions_ids is not None:
            self.question_ids = self.questions_ids
        elif self.questions_ids is None and self.question_ids is not None:
            self.questions_ids = self.question_ids
        return self


class SubmitAnswer(BaseModel):
    question_id: int
    picked_answer: str
    correct_answer: str | None = None
    user_id: uuid.UUID | None = None


class CreateAnswer(BaseModel):
    examination_id: uuid.UUID
    question_id: int
    picked_answer: str
    correct_answer: str | None = None
    user_id: uuid.UUID | None = None


class SubjectScoreBreakdown(BaseModel):
    subject: str
    is_english: bool
    correct_answers: int
    total_questions_for_formula: int
    multiplier: float
    score: float


class JambScoreResponse(BaseModel):
    examination_id: uuid.UUID
    exam_type: str
    score: float
    max_score: float = 400.0
    total_correct_answers: int
    subject_breakdown: list[SubjectScoreBreakdown] = Field(default_factory=list)
    newly_earned_badges: list[BadgeResponse] = Field(default_factory=list)


class EndExaminationResponse(BaseModel):
    examination: ExaminationReturn
    score: float
    is_jamb: bool
    subject_breakdown: list[SubjectScoreBreakdown] | None = None
    newly_earned_badges: list[BadgeResponse] = Field(default_factory=list)


class ExaminationSubjectPerformance(BaseModel):
    subject: str
    total_questions: int
    answered: int
    correct: int
    failed: int
    unanswered: int
    accuracy_percentage: float
    score_percentage: float
    jamb_score: float | None = None


class ExaminationPerformanceResponse(BaseModel):
    examination_id: uuid.UUID
    user_id: uuid.UUID
    exam_type: str
    exam_year: str
    type: str
    is_completed: bool
    total_questions: int
    total_answered: int
    total_correct: int
    total_failed: int
    total_unanswered: int
    overall_accuracy_percentage: float
    overall_score_percentage: float
    score: float | None = None
    subjects: list[ExaminationSubjectPerformance] = Field(default_factory=list)


class TopicGapItem(BaseModel):
    subject: str = Field(description="Subject this topic belongs to")
    display_subject: str = Field(description="Formatted display name of the subject")
    canonical_subject: str = Field(description="Canonical lowercase subject identifier")
    topic: str = Field(description="Topic name where questions were missed")
    total_questions: int = Field(description="Total questions for this topic in the examination")
    correct: int = Field(description="Number of questions answered correctly")
    failed: int = Field(description="Number of questions answered incorrectly")
    unanswered: int = Field(description="Number of questions left unanswered")
    missed: int = Field(description="Total questions missed (failed + unanswered)")
    accuracy_percentage: float = Field(description="Percentage of questions in this topic answered correctly (0-100)")
    summary: str = Field(description="Human-readable summary, e.g. 'Missed 4 out of 5 questions.'")
    insight: str = Field(description="Actionable diagnostic note for this topic gap")
    missed_question_ids: list[int] = Field(
        default_factory=list,
        description="IDs of missed questions in this topic for targeted practice",
    )


class ExaminationSubjectAnalytics(BaseModel):
    subject: str = Field(description="Subject name as recorded on the examination")
    display_name: str = Field(description="Human-readable subject display name")
    canonical_subject: str = Field(description="Canonical lowercase subject identifier")
    total_questions: int = Field(description="Total questions in this subject")
    answered: int = Field(description="Number of questions answered in this subject")
    correct: int = Field(description="Number of questions answered correctly")
    failed: int = Field(description="Number of questions answered incorrectly")
    unanswered: int = Field(description="Number of questions left unanswered")
    missed: int = Field(description="Total questions missed (failed + unanswered)")
    accuracy_percentage: float = Field(description="Accuracy percentage among answered questions (0-100)")
    score_percentage: float = Field(description="Percentage of total subject questions answered correctly (0-100)")
    jamb_score: float | None = Field(
        default=None,
        description="JAMB scaled subject score (out of 100) for JAMB/UTME examinations",
    )
    time_spent: str = Field(description="Time spent on this subject formatted as MM:SS")
    time_spent_seconds: int = Field(description="Time spent on this subject in seconds")
    topic_gaps: list[TopicGapItem] = Field(
        default_factory=list,
        description="Topic gaps identified within this subject, ordered by severity",
    )


class ExaminationAnalyticsResponse(BaseModel):
    examination_id: uuid.UUID
    user_id: uuid.UUID
    title: str = Field(description="Display title for the examination result")
    exam_type: str
    exam_year: str
    type: str
    is_completed: bool
    completed_at: datetime | None = None
    created_at: datetime | None = None
    score: float = Field(description="Total examination score")
    max_score: float = Field(description="Maximum possible score (e.g. 400 for JAMB/UTME, 100 otherwise)")
    total_questions: int
    total_answered: int
    total_correct: int
    total_failed: int
    total_unanswered: int
    overall_accuracy_percentage: float
    overall_score_percentage: float
    score_summary: str = Field(description="Summary text, e.g. 'You got 43 out of 180 questions correct.'")
    time_spent: str = Field(description="Total exam time formatted as MM:SS")
    time_spent_seconds: int = Field(description="Total exam time in seconds")
    ai_strategy_advice: str = Field(description="Personalized strategy advice based on pacing, subjects, and topic gaps")
    subjects: list[ExaminationSubjectAnalytics] = Field(
        default_factory=list,
        description="Per-subject analytics breakdown",
    )
    topic_gaps: list[TopicGapItem] = Field(
        default_factory=list,
        description="Topic gaps across the examination (or filtered subject), ordered by severity",
    )

