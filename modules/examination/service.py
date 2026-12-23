from collections import Counter
from datetime import datetime, timedelta, timezone
import re
from fastapi import Depends
from sqlalchemy import select, func, or_
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from common.classes.return_type import ReturnType, Pagination
from common.database import get_db
from common.logger import logger
from common.exceptions.bad_request_exception import BadRequestException
from common.exceptions.not_found_expection import NotFoundException
import json
import uuid
from sqlalchemy.orm.attributes import flag_modified
from models.examination_model import Examination
from models.answer_model import Answer
from models.question_model import Question
from models.user_model import User
from modules.questions.service import (
    canonicalize_subject,
    get_subject_variants,
    get_examtype_variants,
    QuestionsService,
)
from modules.questions.schema import QuestionItem
from modules.badges.schema import BadgeResponse
from modules.badges.service import BadgeService
from modules.notifications.service import NotificationService
from modules.examination.schema import (
    AddExamQuestionsRequest,
    CreateExamination,
    UpdateExamination,
    ExaminationReturn,
    CreateAnswer,
    AnswerReturn,
    SubjectScoreBreakdown,
    JambScoreResponse,
    EndExaminationResponse,
    ExaminationSubjectPerformance,
    ExaminationPerformanceResponse,
    TopicGapItem,
    ExaminationSubjectAnalytics,
    ExaminationAnalyticsResponse,
)

SUBJECT_DISPLAY_NAMES: dict[str, str] = {
    "english": "English",
    "mathematics": "Mathematics",
    "physics": "Physics",
    "chemistry": "Chemistry",
    "biology": "Biology",
    "economics": "Economics",
    "government": "Government",
    "commerce": "Commerce",
    "accounting": "Accounting",
    "crs": "CRS",
    "irs": "IRS",
    "geography": "Geography",
    "civiceducation": "Civic Education",
    "insurance": "Insurance",
    "currentaffairs": "Current Affairs",
    "history": "History",
    "literature": "Literature",
    "agricultural-science": "Agricultural Science",
}

CALCULATION_SUBJECTS: set[str] = {
    "mathematics",
    "physics",
    "chemistry",
    "accounting",
    "economics",
}

_INSTRUCTION_PREFIXES: tuple[str, ...] = (
    "in each of",
    "from the words",
    "choose the",
    "use the",
    "read the",
    "answer the",
    "in the following",
    "after each of",
    "select the",
    "identify the",
)


def _format_subject_display_name(subject: str) -> str:
    canonical = canonicalize_subject(subject)
    if canonical in SUBJECT_DISPLAY_NAMES:
        return SUBJECT_DISPLAY_NAMES[canonical]
    cleaned = (subject or "").strip().replace("-", " ").replace("_", " ")
    return " ".join(part.capitalize() for part in cleaned.split()) or "Unknown"


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_duration_seconds(time_str: str | None) -> int | None:
    if not time_str or not str(time_str).strip():
        return None
    raw = str(time_str).strip().lower()

    # Formats like "HH:MM:SS" or "MM:SS"
    if ":" in raw:
        parts = raw.split(":")
        try:
            nums = [int(float(p.strip())) for p in parts]
        except ValueError:
            return None
        if any(n < 0 for n in nums):
            return None
        if len(nums) == 2:
            return nums[0] * 60 + nums[1]
        if len(nums) == 3:
            return nums[0] * 3600 + nums[1] * 60 + nums[2]
        return None

    # Formats with units like "2h 30m", "120 mins", "90s"
    unit_matches = re.findall(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", raw)
    if unit_matches:
        total = 0.0
        for val_str, unit in unit_matches:
            val = float(val_str)
            if unit.startswith("h"):
                total += val * 3600
            elif unit.startswith("m"):
                total += val * 60
            else:
                total += val
        return max(0, int(round(total)))

    # Bare numeric value treated as minutes (standard for exam durations e.g. "120")
    try:
        val = float(raw)
        if val < 0:
            return None
        return int(round(val * 60))
    except ValueError:
        return None


def _format_duration_mmss(seconds: int | float | None) -> str:
    total_secs = max(0, int(round(seconds or 0)))
    mins, secs = divmod(total_secs, 60)
    return f"{mins:02d}:{secs:02d}"


def _extract_question_topic(q_obj: Question | None, display_subject: str) -> str:
    if q_obj is not None:
        if q_obj.topic and q_obj.topic.strip():
            return q_obj.topic.strip()
        if q_obj.section and q_obj.section.strip():
            sec = q_obj.section.strip()
            sec_lower = sec.lower()
            if len(sec) <= 60 and not any(sec_lower.startswith(p) for p in _INSTRUCTION_PREFIXES):
                return sec
    return f"{display_subject} General"


def _build_topic_gap_insight(
    canonical_subject: str,
    failed: int,
    unanswered: int,
    accuracy_pct: float,
) -> str:
    if unanswered > 0 and unanswered >= failed:
        return "Most missed questions were left unanswered; focus on pacing for this topic."
    if unanswered > 0 and failed > 0:
        return "Mix of incorrect answers and skipped questions; review core concepts and time management."
    if accuracy_pct == 0.0:
        if canonical_subject in CALCULATION_SUBJECTS:
            return "Formulas and core problem-solving steps need focused revision."
        return "Foundational concepts in this topic need focused review before practicing again."
    if accuracy_pct < 40.0:
        if canonical_subject in CALCULATION_SUBJECTS:
            return "Formulas or calculation steps frequently misapplied; practice worked examples."
        return "Low accuracy indicates conceptual gaps; review explanations for the missed questions."
    if accuracy_pct < 70.0:
        return "Inconsistent accuracy; review the missed questions to close remaining gaps."
    return "Minor errors detected; a quick revision should help you master this topic."


def _build_exam_title(
    exam_type: str,
    mode: str,
    subject_display_names: list[str],
    filtered_subject_display: str | None = None,
) -> str:
    et_clean = (exam_type or "").strip().lower()
    et_map = {
        "utme": "UTME",
        "jamb": "JAMB",
        "post-utme": "Post-UTME",
        "post_utme": "Post-UTME",
        "postutme": "Post-UTME",
        "waec": "WAEC",
        "neco": "NECO",
    }
    et_label = et_map.get(et_clean, (exam_type or "Exam").strip().upper())
    mode_label = (mode or "Exam").strip().capitalize()

    if filtered_subject_display:
        return f"{et_label} {mode_label} ({filtered_subject_display})"
    if len(subject_display_names) == 1:
        return f"{et_label} {mode_label} ({subject_display_names[0]})"
    return f"{et_label} {mode_label}"


def _generate_strategy_advice(
    subjects: list[ExaminationSubjectAnalytics],
    topic_gaps: list[TopicGapItem],
    timed_answers: list[tuple[datetime, str, bool]],
    total_questions: int,
    total_answered: int,
    total_correct: int,
    total_unanswered: int,
) -> str:
    if total_answered == 0:
        return (
            "You have not answered any questions in this examination yet. "
            "Attempt the questions to receive personalized pacing and topic strategy advice."
        )

    if total_questions > 0 and total_correct >= total_questions:
        return (
            "Outstanding performance! You answered every question correctly. "
            "Continue taking timed mock exams to maintain your accuracy and speed."
        )

    # 1. Check for late-exam accuracy drop-off when answer timestamps span enough duration
    if len(timed_answers) >= 6:
        sorted_timed = sorted(timed_answers, key=lambda x: x[0])
        span_seconds = (sorted_timed[-1][0] - sorted_timed[0][0]).total_seconds()
        if span_seconds >= 120:
            if span_seconds >= 2700:
                cutoff = sorted_timed[-1][0] - timedelta(minutes=30)
                window_label = "the final 30 minutes"
            else:
                cutoff = sorted_timed[0][0] + timedelta(seconds=span_seconds * 0.7)
                window_label = "the final stretch of the exam"

            early = [item for item in sorted_timed if item[0] < cutoff]
            late = [item for item in sorted_timed if item[0] >= cutoff]
            if len(early) >= 3 and len(late) >= 3:
                early_acc = (sum(1 for _, _, ok in early if ok) / len(early)) * 100.0
                late_acc = (sum(1 for _, _, ok in late if ok) / len(late)) * 100.0
                late_mistake_subjects = [subj for _, subj, ok in late if not ok]
                if late_acc <= early_acc - 10.0 and len(late_mistake_subjects) >= 2:
                    late_weak_subj = Counter(late_mistake_subjects).most_common(1)[0][0]
                    canon_late = canonicalize_subject(late_weak_subj)
                    focus_area = (
                        f"{late_weak_subj} calculations"
                        if canon_late in CALCULATION_SUBJECTS
                        else late_weak_subj
                    )
                    return (
                        f"You are losing most points in {window_label}, specifically in {focus_area}. "
                        "Focus on pacing early in the exam to leave buffer time."
                    )

    active_subjects = [s for s in subjects if s.total_questions > 0]
    weakest = (
        min(active_subjects, key=lambda s: (s.score_percentage, -s.missed, s.display_name))
        if active_subjects
        else None
    )
    strongest = (
        max(active_subjects, key=lambda s: (s.score_percentage, s.correct, s.display_name))
        if active_subjects
        else None
    )

    # 2. Significant unanswered questions indicate pacing / time-management issue
    if total_questions > 0 and total_unanswered >= max(3, int(total_questions * 0.15)):
        most_unanswered = (
            max(active_subjects, key=lambda s: (s.unanswered, -s.score_percentage))
            if active_subjects
            else None
        )
        if most_unanswered and most_unanswered.unanswered > 0:
            return (
                f"You left {total_unanswered} out of {total_questions} questions unanswered, "
                f"with the largest gap in {most_unanswered.display_name} ({most_unanswered.unanswered} unanswered). "
                "Focus on steady pacing early in the exam and move past tricky questions to return to them later."
            )
        return (
            f"You left {total_unanswered} out of {total_questions} questions unanswered. "
            "Improve your exam pacing so you have time to attempt every question."
        )

    # 3. Targeted advice from top topic gap and weakest subject
    if topic_gaps and weakest is not None:
        top_gap = topic_gaps[0]
        is_generic_topic = top_gap.topic.lower().endswith(" general")
        if not is_generic_topic:
            first_sentence = (
                f"You are losing the most points in {top_gap.display_subject}, "
                f"especially on {top_gap.topic} (missed {top_gap.missed} of {top_gap.total_questions})."
            )
        else:
            focus_area = (
                f"{weakest.display_name} calculations"
                if weakest.canonical_subject in CALCULATION_SUBJECTS
                else weakest.display_name
            )
            first_sentence = (
                f"You are losing the most points in {focus_area}, "
                f"scoring {weakest.correct} out of {weakest.total_questions} ({round(weakest.score_percentage)}%)."
            )

        if (
            strongest is not None
            and strongest.display_name != weakest.display_name
            and strongest.score_percentage >= 70.0
        ):
            second_sentence = (
                f"Maintain your strong performance in {strongest.display_name} while dedicating extra "
                f"practice sessions to {weakest.display_name} topic gaps."
            )
        else:
            second_sentence = (
                f"Prioritize targeted practice on your {top_gap.display_subject} topic gaps "
                "and review missed solutions before your next timed mock."
            )
        return f"{first_sentence} {second_sentence}"

    if weakest is not None:
        return (
            f"Your lowest score was in {weakest.display_name} "
            f"({weakest.correct}/{weakest.total_questions}, {round(weakest.score_percentage)}%). "
            "Review missed questions and take focused practice sessions to boost your accuracy."
        )

    return "Review your missed questions and practice consistently under timed conditions to improve your score."


def get_all_subject_variants(subjects: list[str]) -> set[str]:
    variants = set()
    for s in subjects:
        if not s or not s.strip():
            continue
        cleaned = s.strip().lower()
        variants.add(cleaned)
        variants.add(cleaned.replace("-", " "))
        variants.add(cleaned.replace(" ", "-"))
        variants.add(cleaned.replace("-", ""))
        variants.add(cleaned.replace(" ", ""))
        for v in get_subject_variants(cleaned):
            v_clean = v.strip().lower()
            variants.add(v_clean)
            variants.add(v_clean.replace("-", " "))
            variants.add(v_clean.replace(" ", "-"))
            variants.add(v_clean.replace("-", ""))
            variants.add(v_clean.replace(" ", ""))
    return variants


def _parse_str_list(val) -> list[str]:
    if not val:
        return []
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except Exception:
            pass
        return [val]
    if isinstance(val, list):
        if val and isinstance(val[0], str) and val[0] == "[" and val[-1] == "]":
            try:
                parsed = json.loads("".join(val))
                if isinstance(parsed, list):
                    return [str(x) for x in parsed]
            except Exception:
                pass
        return [str(x) for x in val]
    return [str(x) for x in val]


class ExaminationService:
    def __init__(self, db: AsyncSession | None = None):
        self.db = db

    async def fetch_question_ids_for_examination(
        self,
        subjects: list[str],
        count_per_subject: int,
        exam_type: str | None = None,
        exam_year: str | None = None,
        topic: str | None = None,
    ) -> list[int]:
        """
        Efficiently fetches question IDs for each subject based on count_per_subject.
        Selects only Question.id to minimize memory and network overhead.
        Only fetches questions for the specified subjects.
        Includes fallback stages if specific year or exam body has fewer questions.
        """
        if not self.db:
            raise BadRequestException("Database session not initialized")

        clean_subjects: list[str] = []
        for s in subjects:
            if s and s.strip():
                s_clean = s.strip()
                if s_clean not in clean_subjects:
                    clean_subjects.append(s_clean)

        if not clean_subjects or count_per_subject <= 0:
            return []

        type_variants = get_examtype_variants(exam_type) if exam_type else []

        is_valid_year = bool(
            exam_year
            and str(exam_year).strip().lower() not in ["all", "any", "random", "mixed", "none", ""]
        )
        clean_year = str(exam_year).strip() if is_valid_year else None

        all_ids: list[int] = []

        for subject in clean_subjects:
            subj_variants = get_subject_variants(subject)
            subj_condition = or_(
                func.lower(Question.subject).in_(subj_variants),
                (
                    or_(Question.subject.is_(None), Question.subject == "")
                    & func.lower(Question.category).in_(subj_variants)
                ),
            )

            # Base filters for subject
            base_filters = [
                Question.isDeleted == False,
                subj_condition,
            ]
            clean_topic = topic.strip().lower() if topic and topic.strip() else None
            if clean_topic:
                base_filters.append(func.lower(func.trim(Question.topic)) == clean_topic)
            if type_variants:
                base_filters.append(func.lower(Question.examtype).in_(type_variants))

            # Exclude already picked questions across all subjects to prevent duplicates
            if all_ids:
                base_filters.append(Question.id.not_in(all_ids))

            # Primary attempt: Filter by subject, type and specific year (if given)
            filters_q1 = list(base_filters)
            if clean_year:
                filters_q1.append(func.trim(Question.examyear) == clean_year)

            stmt1 = (
                select(Question.id)
                .where(*filters_q1)
                .order_by(func.random())
                .limit(count_per_subject)
            )
            result1 = await self.db.execute(stmt1)
            subj_ids: list[int] = list(result1.scalars().all())

            # Fallback 1: If clean_year did not yield enough questions, supplement across any year
            if clean_year and len(subj_ids) < count_per_subject:
                remaining = count_per_subject - len(subj_ids)
                filters_q2 = list(base_filters)
                exclude_ids = list(all_ids) + list(subj_ids)
                if exclude_ids:
                    filters_q2.append(Question.id.not_in(exclude_ids))
                stmt2 = (
                    select(Question.id)
                    .where(*filters_q2)
                    .order_by(func.random())
                    .limit(remaining)
                )
                result2 = await self.db.execute(stmt2)
                subj_ids.extend(result2.scalars().all())

            # Fallback 2: If exam_type did not yield enough questions, supplement across any exam type
            if type_variants and len(subj_ids) < count_per_subject:
                remaining = count_per_subject - len(subj_ids)
                filters_q3 = [
                    Question.isDeleted == False,
                    subj_condition,
                ]
                if clean_topic:
                    filters_q3.append(func.lower(func.trim(Question.topic)) == clean_topic)
                exclude_ids = list(all_ids) + list(subj_ids)
                if exclude_ids:
                    filters_q3.append(Question.id.not_in(exclude_ids))
                stmt3 = (
                    select(Question.id)
                    .where(*filters_q3)
                    .order_by(func.random())
                    .limit(remaining)
                )
                result3 = await self.db.execute(stmt3)
                subj_ids.extend(result3.scalars().all())

            logger.info(
                f"Selected {len(subj_ids)} questions for subject '{subject}' "
                f"(requested: {count_per_subject}, exam_type: {exam_type}, exam_year: {exam_year})"
            )
            all_ids.extend(subj_ids)

        if not all_ids:
            logger.warning(f"No questions found in database for subjects: {clean_subjects}")
            raise BadRequestException(f"No questions found for the selected subject(s): {', '.join(clean_subjects)}")

        return all_ids

    async def create_examination(
        self, body: CreateExamination
    ) -> ReturnType[ExaminationReturn]:
        if not self.db:
            raise BadRequestException("Database session not initialized")

        clean_subjects: list[str] = []
        for s in (body.subjects or []):
            if s and s.strip():
                s_clean = s.strip()
                if s_clean not in clean_subjects:
                    clean_subjects.append(s_clean)

        if not clean_subjects:
            raise BadRequestException("At least one subject must be specified")

        exam_type_str = (
            body.exam_type.value
            if hasattr(body.exam_type, "value")
            else str(body.exam_type)
        )
        type_str = body.type.value if hasattr(body.type, "value") else str(body.type)

        # Determine questions IDs: only subjects listed in subject array are fetched
        if (body.total_question and body.total_question > 0) or not body.questions_ids:
            count_per_subject = body.total_question if (body.total_question and body.total_question > 0) else 10
            raw_questions_ids = await self.fetch_question_ids_for_examination(
                subjects=clean_subjects,
                count_per_subject=count_per_subject,
                exam_type=exam_type_str,
                exam_year=body.exam_year,
                topic=body.topic,
            )
        elif body.questions_ids:
            raw_questions_ids = list(body.questions_ids)
        else:
            raw_questions_ids = []

        # Before sending back the response, remove any question that does not match the selected subjects
        allowed_variants = get_all_subject_variants(clean_subjects)

        filtered_questions_ids: list[int] = []
        filtered_question_items: list[QuestionItem] = []

        if raw_questions_ids:
            unique_qids = list(dict.fromkeys(raw_questions_ids))
            q_stmt = select(Question).where(
                Question.id.in_(unique_qids),
                Question.isDeleted == False,
            )
            q_res = await self.db.execute(q_stmt)
            fetched_questions = list(q_res.scalars().all())

            # Fallback for external_id if any IDs were not resolved by primary key id
            found_ids = {q.id for q in fetched_questions}
            missing_ids = [qid for qid in unique_qids if qid not in found_ids]
            if missing_ids:
                stmt_ext = select(Question).where(
                    Question.external_id.in_(missing_ids),
                    Question.isDeleted == False,
                )
                result_ext = await self.db.execute(stmt_ext)
                fetched_questions.extend(result_ext.scalars().all())

            valid_questions_by_id: dict[int, Question] = {}
            for q in fetched_questions:
                q_subj = (q.subject or "").strip().lower()
                q_cat = (q.category or "").strip().lower()

                matches = False
                if q_subj:
                    if q_subj in allowed_variants or any(v in allowed_variants for v in get_subject_variants(q_subj)):
                        matches = True
                elif q_cat:
                    if q_cat in allowed_variants or any(v in allowed_variants for v in get_subject_variants(q_cat)):
                        matches = True

                if matches:
                    valid_questions_by_id[q.id] = q
                    if q.external_id is not None:
                        valid_questions_by_id[q.external_id] = q

            seen_ids = set()
            for qid in raw_questions_ids:
                q_obj = valid_questions_by_id.get(qid)
                if q_obj and q_obj.id not in seen_ids:
                    filtered_questions_ids.append(q_obj.id)
                    filtered_question_items.append(QuestionsService._to_question_item(q_obj))
                    seen_ids.add(q_obj.id)

        if not filtered_questions_ids:
            logger.warning(f"No questions found matching selected subjects: {clean_subjects}")
            raise BadRequestException(f"No questions found matching selected subject(s): {', '.join(clean_subjects)}")

        total_question_val = len(filtered_questions_ids)

        examination = Examination(
            user_id=body.user_id,
            type=type_str,
            subjects=clean_subjects,
            total_question=total_question_val,
            total_score=body.total_score,
            score=body.score,
            time=body.time,
            total_questions_answered=body.total_questions_answered or 0,
            total_questions_failed=body.total_questions_failed or 0,
            questions_ids=filtered_questions_ids,
            correct_questions=body.correct_questions,
            failed_questions=body.failed_questions,
            exam_year=body.exam_year,
            exam_type=exam_type_str,
        )
        self.db.add(examination)
        score_for_best = body.score if body.score is not None else body.total_score
        if score_for_best is not None:
            await self._update_user_best_score(examination.user_id, float(score_for_best))
        await self.db.commit()
        await self.db.refresh(examination)
        examination.questions = filtered_question_items

        logger.info(f"Examination created with id={examination.id}, total questions={len(filtered_questions_ids)}")

        ret_data = ExaminationReturn.model_validate(examination)
        ret_data.questions = filtered_question_items

        return ReturnType[ExaminationReturn](
            success=True,
            message="Examination created successfully",
            data=ret_data,
        )

    async def update_examination(
        self, id: uuid.UUID, body: UpdateExamination
    ) -> ReturnType[ExaminationReturn]:
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == id, Examination.isDeleted == False)
        )
        result = await self.db.execute(stmt)
        examination = result.scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={id}")
            raise BadRequestException(f"Examination with id {id} not found")

        if body.type is not None:
            examination.type = (
                body.type.value if hasattr(body.type, "value") else str(body.type)
            )
        if body.subjects is not None:
            examination.subjects = body.subjects
        if body.total_question is not None:
            examination.total_question = body.total_question
        if body.total_score is not None:
            examination.total_score = body.total_score
        if body.score is not None:
            examination.score = body.score
        if body.time is not None:
            examination.time = body.time
        if body.total_questions_answered is not None:
            examination.total_questions_answered = body.total_questions_answered
        if body.total_questions_failed is not None:
            examination.total_questions_failed = body.total_questions_failed
        if body.questions_ids is not None:
            examination.questions_ids = list(body.questions_ids)
            flag_modified(examination, "questions_ids")
            if body.total_question is None:
                examination.total_question = len(examination.questions_ids)
        if body.correct_questions is not None:
            examination.correct_questions = body.correct_questions
        if body.failed_questions is not None:
            examination.failed_questions = body.failed_questions
        if body.exam_year is not None:
            examination.exam_year = body.exam_year
        if body.exam_type is not None:
            examination.exam_type = (
                body.exam_type.value
                if hasattr(body.exam_type, "value")
                else str(body.exam_type)
            )

        score_for_best = body.score if body.score is not None else body.total_score
        if score_for_best is not None:
            await self._update_user_best_score(examination.user_id, float(score_for_best))

        await self.db.commit()
        await self.db.refresh(examination)
        logger.info(f"Examination updated with id={id}")
        ret_data = ExaminationReturn.model_validate(examination)
        ret_data.questions = await self._resolve_examination_questions(examination)
        return ReturnType[ExaminationReturn](
            success=True,
            message="Examination updated successfully",
            data=ret_data,
        )

    async def get_user_examinations(
        self,
        page: int = 1,
        limit: int = 20,
        user_id: uuid.UUID | str | None = None,
        subject: str | None = None,
        subject_type: str | None = None,
        exam_type: str | None = None,
        year: str | int | None = None,
        exam_year: str | int | None = None,
        type: str | None = None,
    ) -> ReturnType[list[ExaminationReturn]]:
        if not self.db:
            raise BadRequestException("Database session not initialized")
        if page < 1:
            raise BadRequestException("Page must be greater than 0")
        if limit < 1:
            raise BadRequestException("Limit must be greater than 0")

        filters = [Examination.isDeleted == False]

        if user_id:
            if isinstance(user_id, str):
                try:
                    user_id = uuid.UUID(user_id)
                except ValueError:
                    raise BadRequestException("Invalid user_id format")
            filters.append(Examination.user_id == user_id)

        target_subject = subject or subject_type
        if target_subject:
            filters.append(Examination.subjects.any(target_subject))

        target_exam_type = (
            exam_type.value
            if hasattr(exam_type, "value")
            else (str(exam_type) if exam_type else None)
        )
        if target_exam_type:
            filters.append(Examination.exam_type == target_exam_type)

        target_year = year if year is not None else exam_year
        if target_year is not None:
            filters.append(Examination.exam_year == str(target_year))

        target_type = (
            type.value
            if hasattr(type, "value")
            else (str(type) if type else None)
        )
        if target_type:
            filters.append(Examination.type == target_type)

        count_stmt = select(func.count()).select_from(Examination).where(*filters)
        total_result = await self.db.execute(count_stmt)
        total = total_result.scalar_one()

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(*filters)
            .order_by(Examination.created_at.desc())
            .offset((page - 1) * limit)
            .limit(limit)
        )
        result = await self.db.execute(stmt)
        examinations = list(result.scalars().all())
        data = [ExaminationReturn.model_validate(exam) for exam in examinations]

        return ReturnType[list[ExaminationReturn]](
            success=True,
            message="User examinations fetched successfully",
            data=data,
            pagination=Pagination(
                total=total,
                page=page,
                per_page=limit,
            ),
        )

    async def _resolve_examination_questions(
        self, examination: Examination
    ) -> list[QuestionItem]:
        """Loads all active Question items attached to an examination in their saved order."""
        raw_ids = list(examination.questions_ids or [])
        if not raw_ids or not self.db:
            return []

        unique_ids = list(dict.fromkeys(raw_ids))
        q_stmt = select(Question).where(
            Question.id.in_(unique_ids),
            Question.isDeleted == False,
        )
        questions = list((await self.db.execute(q_stmt)).scalars().all())

        found_ids = {q.id for q in questions}
        missing_ids = [qid for qid in unique_ids if qid not in found_ids]
        if missing_ids:
            ext_stmt = select(Question).where(
                Question.external_id.in_(missing_ids),
                Question.isDeleted == False,
            )
            questions.extend((await self.db.execute(ext_stmt)).scalars().all())

        by_id: dict[int, QuestionItem] = {}
        for q in questions:
            item = QuestionsService._to_question_item(q)
            by_id[q.id] = item
            if q.external_id is not None and q.external_id not in by_id:
                by_id[q.external_id] = item

        ordered: list[QuestionItem] = []
        seen: set[int] = set()
        for qid in raw_ids:
            item = by_id.get(qid)
            if item is not None:
                canonical_id = int(item.id)
                if canonical_id not in seen:
                    seen.add(canonical_id)
                    ordered.append(item)
        return ordered

    async def get_examination_questions(
        self, id: uuid.UUID
    ) -> ReturnType[list[QuestionItem]]:
        """Returns the full list of questions associated with an examination."""
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = select(Examination).where(Examination.id == id, Examination.isDeleted == False)
        examination = (await self.db.execute(stmt)).scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={id}")
            raise NotFoundException(f"Examination with id {id} not found")

        questions = await self._resolve_examination_questions(examination)
        return ReturnType[list[QuestionItem]](
            success=True,
            message="Examination questions fetched successfully",
            data=questions,
        )

    async def add_questions_to_examination(
        self, id: uuid.UUID, body: AddExamQuestionsRequest
    ) -> ReturnType[ExaminationReturn]:
        """
        Admin operation to attach existing question IDs and/or create new questions
        directly against a specific examination.
        """
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == id, Examination.isDeleted == False)
        )
        examination = (await self.db.execute(stmt)).scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={id}")
            raise NotFoundException(f"Examination with id {id} not found")

        provided_ids = list(body.question_ids or [])
        provided_new_questions = list(body.questions or [])
        if not provided_ids and not provided_new_questions:
            raise BadRequestException(
                "At least one of 'question_ids' or 'questions' must be provided"
            )

        resolved_new_ids: list[int] = []

        # 1. Validate & resolve existing question IDs
        if provided_ids:
            unique_req_ids = list(dict.fromkeys(provided_ids))
            q_stmt = select(Question).where(
                Question.id.in_(unique_req_ids),
                Question.isDeleted == False,
            )
            found_questions = list((await self.db.execute(q_stmt)).scalars().all())
            id_map: dict[int, int] = {q.id: q.id for q in found_questions}

            unresolved = [qid for qid in unique_req_ids if qid not in id_map]
            if unresolved:
                ext_stmt = select(Question).where(
                    Question.external_id.in_(unresolved),
                    Question.isDeleted == False,
                )
                ext_questions = list((await self.db.execute(ext_stmt)).scalars().all())
                for q in ext_questions:
                    if q.external_id is not None and q.external_id not in id_map:
                        id_map[q.external_id] = q.id

            missing = [qid for qid in unique_req_ids if qid not in id_map]
            if missing:
                raise BadRequestException(
                    f"Question(s) not found or deleted: {', '.join(str(m) for m in missing)}"
                )

            for qid in provided_ids:
                canonical_qid = id_map[qid]
                if canonical_qid not in resolved_new_ids:
                    resolved_new_ids.append(canonical_qid)

        # 2. Create any inline custom questions and attach their IDs
        if provided_new_questions:
            default_subject = (examination.subjects[0] if examination.subjects else None)
            default_examtype = (
                examination.exam_type.lower() if examination.exam_type else None
            )
            default_examyear = examination.exam_year

            created_objs: list[Question] = []
            for q_body in provided_new_questions:
                option_data = (
                    q_body.option.model_dump()
                    if hasattr(q_body.option, "model_dump")
                    else q_body.option
                )
                q_obj = Question(
                    subject=q_body.subject or default_subject,
                    question=q_body.question,
                    option=option_data,
                    section=q_body.section,
                    image=q_body.image,
                    answer=q_body.answer,
                    solution=q_body.solution,
                    examtype=q_body.examtype or default_examtype,
                    examyear=q_body.examyear or default_examyear,
                    has_passage=q_body.has_passage,
                    category=q_body.category or q_body.subject or default_subject,
                    topic=q_body.topic,
                )
                created_objs.append(q_obj)

            self.db.add_all(created_objs)
            await self.db.flush()
            for q_obj in created_objs:
                if q_obj.id not in resolved_new_ids:
                    resolved_new_ids.append(q_obj.id)

        # 3. Merge or replace examination.questions_ids
        if body.replace:
            final_ids = list(dict.fromkeys(resolved_new_ids))
        else:
            existing_ids = list(examination.questions_ids or [])
            final_ids = list(existing_ids)
            existing_set = set(existing_ids)
            for qid in resolved_new_ids:
                if qid not in existing_set:
                    final_ids.append(qid)
                    existing_set.add(qid)

        examination.questions_ids = final_ids
        examination.total_question = len(final_ids)
        examination.updated_at = datetime.now(timezone.utc)
        flag_modified(examination, "questions_ids")

        await self.db.commit()
        await self.db.refresh(examination)

        hydrated_questions = await self._resolve_examination_questions(examination)
        ret_data = ExaminationReturn.model_validate(examination)
        ret_data.questions = hydrated_questions

        logger.info(
            f"Added {len(resolved_new_ids)} question(s) to examination_id={examination.id} "
            f"(total now: {len(final_ids)}, replace={body.replace})"
        )
        return ReturnType[ExaminationReturn](
            success=True,
            message=f"Successfully saved {len(resolved_new_ids)} question(s) to examination",
            data=ret_data,
        )

    async def remove_question_from_examination(
        self, id: uuid.UUID, question_id: int
    ) -> ReturnType[ExaminationReturn]:
        """Admin operation to remove a specific question from an examination."""
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == id, Examination.isDeleted == False)
        )
        examination = (await self.db.execute(stmt)).scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={id}")
            raise NotFoundException(f"Examination with id {id} not found")

        existing_ids = list(examination.questions_ids or [])
        if question_id not in existing_ids:
            raise NotFoundException(
                f"Question {question_id} is not attached to examination {id}"
            )

        updated_ids = [qid for qid in existing_ids if qid != question_id]
        examination.questions_ids = updated_ids
        examination.total_question = len(updated_ids)
        examination.updated_at = datetime.now(timezone.utc)
        flag_modified(examination, "questions_ids")

        await self.db.commit()
        await self.db.refresh(examination)

        ret_data = ExaminationReturn.model_validate(examination)
        ret_data.questions = await self._resolve_examination_questions(examination)

        logger.info(f"Removed question_id={question_id} from examination_id={examination.id}")
        return ReturnType[ExaminationReturn](
            success=True,
            message="Question removed from examination successfully",
            data=ret_data,
        )

    async def get_examination_by_id(
        self, id: uuid.UUID
    ) -> ReturnType[ExaminationReturn]:
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == id, Examination.isDeleted == False)
        )
        result = await self.db.execute(stmt)
        examination = result.scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={id}")
            raise NotFoundException(f"Examination with id {id} not found")

        ret_data = ExaminationReturn.model_validate(examination)
        ret_data.questions = await self._resolve_examination_questions(examination)

        return ReturnType[ExaminationReturn](
            success=True,
            message="Examination fetched successfully",
            data=ret_data,
        )

    async def delete_examination(
        self, id: uuid.UUID
    ) -> ReturnType[ExaminationReturn]:
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == id, Examination.isDeleted == False)
        )
        result = await self.db.execute(stmt)
        examination = result.scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={id}")
            raise NotFoundException(f"Examination with id {id} not found")

        now = datetime.now(timezone.utc)
        examination.isDeleted = True
        examination.deleted_at = now
        examination.updated_at = now
        for answer in examination.answers:
            if not answer.isDeleted:
                answer.isDeleted = True
                answer.deleted_at = now

        await self.db.commit()
        await self.db.refresh(examination)
        logger.info(f"Examination deleted with id={id}")
        return ReturnType[ExaminationReturn](
            success=True,
            message="Examination deleted successfully",
            data=ExaminationReturn.model_validate(examination),
        )

    async def create_answer(
        self, body: CreateAnswer
    ) -> ReturnType[AnswerReturn]:
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == body.examination_id, Examination.isDeleted == False)
        )
        result = await self.db.execute(stmt)
        examination = result.scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={body.examination_id}")
            raise BadRequestException(f"Examination with id {body.examination_id} not found")

        # Resolve user_id: use provided user_id or fallback to examination.user_id
        user_id = body.user_id or examination.user_id

        # Resolve correct_answer: use provided or look up from Question model
        correct_answer = body.correct_answer
        if not correct_answer:
            q_stmt = select(Question).where(
                or_(Question.id == body.question_id, Question.external_id == body.question_id),
                Question.isDeleted == False,
            )
            q_res = await self.db.execute(q_stmt)
            q_obj = q_res.scalars().first()
            if q_obj and q_obj.answer:
                correct_answer = q_obj.answer

        is_correct = (
            body.picked_answer is not None
            and correct_answer is not None
            and body.picked_answer.strip().lower() == correct_answer.strip().lower()
        )
        question_id_str = str(body.question_id)

        # Check if answer for this question already exists for this examination (upsert)
        existing_answer_stmt = select(Answer).where(
            Answer.examination_id == body.examination_id,
            Answer.question_id == body.question_id,
            Answer.isDeleted == False,
        )
        existing_res = await self.db.execute(existing_answer_stmt)
        existing_answer = existing_res.scalars().first()

        current_correct = _parse_str_list(examination.correct_questions)
        current_failed = _parse_str_list(examination.failed_questions)

        if existing_answer:
            prev_was_correct = (
                existing_answer.picked_answer is not None
                and existing_answer.correct_answer is not None
                and existing_answer.picked_answer.strip().lower() == existing_answer.correct_answer.strip().lower()
            )
            existing_answer.picked_answer = body.picked_answer
            existing_answer.correct_answer = correct_answer
            if user_id:
                existing_answer.user_id = user_id
            answer = existing_answer

            if is_correct:
                if not prev_was_correct:
                    examination.total_questions_failed = max(0, (examination.total_questions_failed or 0) - 1)
                current_failed = [x for x in current_failed if str(x) != question_id_str]
                if question_id_str not in current_correct:
                    current_correct.append(question_id_str)
            else:
                if prev_was_correct:
                    examination.total_questions_failed = (examination.total_questions_failed or 0) + 1
                current_correct = [x for x in current_correct if str(x) != question_id_str]
                if question_id_str not in current_failed:
                    current_failed.append(question_id_str)
        else:
            answer = Answer(
                examination_id=body.examination_id,
                user_id=user_id,
                question_id=body.question_id,
                picked_answer=body.picked_answer,
                correct_answer=correct_answer,
            )
            self.db.add(answer)

            examination.total_questions_answered = (examination.total_questions_answered or 0) + 1
            if is_correct:
                if question_id_str not in current_correct:
                    current_correct.append(question_id_str)
            else:
                examination.total_questions_failed = (examination.total_questions_failed or 0) + 1
                if question_id_str not in current_failed:
                    current_failed.append(question_id_str)

        examination.correct_questions = list(current_correct)
        examination.failed_questions = list(current_failed)
        flag_modified(examination, "correct_questions")
        flag_modified(examination, "failed_questions")

        await self.db.commit()
        await self.db.refresh(answer)
        await self.db.refresh(examination)

        logger.info(f"Answer recorded with id={answer.id} for examination_id={examination.id}")
        return ReturnType[AnswerReturn](
            success=True,
            message="Answer created and examination updated successfully",
            data=AnswerReturn.model_validate(answer),
        )

    async def get_examination_answers(
        self, examination_id: uuid.UUID
    ) -> ReturnType[list[AnswerReturn]]:
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Answer)
            .where(Answer.examination_id == examination_id, Answer.isDeleted == False)
            .order_by(Answer.created_at.asc())
        )
        result = await self.db.execute(stmt)
        answers = list(result.scalars().all())
        data = [AnswerReturn.model_validate(a) for a in answers]

        return ReturnType[list[AnswerReturn]](
            success=True,
            message="Answers fetched successfully",
            data=data,
        )

    @staticmethod
    def _is_jamb_exam_type(exam_type: str | None) -> bool:
        if not exam_type:
            return False
        return str(exam_type).strip().lower() in ("jamb", "utme")

    @staticmethod
    def _is_english_subject(subject: str | None) -> bool:
        if not subject:
            return False
        english_variants = set(get_subject_variants("english"))
        s = subject.strip().lower()
        return (
            s in english_variants
            or s.replace(" ", "-") in english_variants
            or s.replace("-", " ") in english_variants
            or any(v in english_variants for v in get_subject_variants(s))
        )

    async def _update_user_best_score(self, user_id: uuid.UUID, score: float) -> None:
        user_stmt = select(User).where(User.id == user_id, User.isDeleted == False)
        user = (await self.db.execute(user_stmt)).scalars().first()
        if user is not None:
            rounded = round(score)
            if rounded > (user.best_score or 0):
                user.best_score = rounded

    async def _compute_jamb_score(
        self, examination: Examination
    ) -> tuple[float, int, list[SubjectScoreBreakdown]]:
        """
        Calculates JAMB score using the official formula:
        - Use of English (60 questions): (correct_answers / 60) * 100  (approx correct * 1.67, capped at 100)
        - Three other subjects (40 questions each): (correct_answers / 40) * 100  (correct * 2.5, capped at 100)
        """
        active_answers = [a for a in (examination.answers or []) if not a.isDeleted]

        correct_question_ids: list[int] = []
        if active_answers:
            for ans in active_answers:
                if (
                    ans.picked_answer is not None
                    and ans.correct_answer is not None
                    and ans.picked_answer.strip().lower() == ans.correct_answer.strip().lower()
                ):
                    correct_question_ids.append(ans.question_id)
        else:
            for qid_str in _parse_str_list(examination.correct_questions):
                try:
                    correct_question_ids.append(int(qid_str))
                except (ValueError, TypeError):
                    continue

        # Build canonical subject buckets starting from examination.subjects
        exam_subjects: list[str] = list(examination.subjects or [])
        subject_variant_map: list[tuple[str, set[str]]] = [
            (subj, set(get_subject_variants(subj))) for subj in exam_subjects
        ]
        correct_counts_by_subject: dict[str, int] = {subj: 0 for subj in exam_subjects}

        if correct_question_ids:
            unique_qids = list(dict.fromkeys(correct_question_ids))
            q_stmt = select(Question).where(
                or_(Question.id.in_(unique_qids), Question.external_id.in_(unique_qids)),
                Question.isDeleted == False,
            )
            q_rows = list((await self.db.execute(q_stmt)).scalars().all())
            q_by_id: dict[int, Question] = {}
            for q in q_rows:
                q_by_id[q.id] = q
                if q.external_id is not None and q.external_id not in q_by_id:
                    q_by_id[q.external_id] = q

            for qid in unique_qids:
                q_obj = q_by_id.get(qid)
                raw_subj = (
                    (q_obj.subject or q_obj.category or "").strip()
                    if q_obj
                    else ""
                )
                matched_bucket: str | None = None
                if raw_subj:
                    raw_variants = set(get_subject_variants(raw_subj))
                    for bucket_name, bucket_variants in subject_variant_map:
                        if raw_subj.lower() in bucket_variants or bool(raw_variants & bucket_variants):
                            matched_bucket = bucket_name
                            break
                    if matched_bucket is None:
                        matched_bucket = raw_subj
                        if matched_bucket not in correct_counts_by_subject:
                            correct_counts_by_subject[matched_bucket] = 0
                elif exam_subjects:
                    matched_bucket = exam_subjects[0]

                if matched_bucket is not None:
                    correct_counts_by_subject[matched_bucket] = (
                        correct_counts_by_subject.get(matched_bucket, 0) + 1
                    )

        breakdown: list[SubjectScoreBreakdown] = []
        total_score = 0.0
        total_correct = 0

        for subj_name, correct_count in correct_counts_by_subject.items():
            is_english = self._is_english_subject(subj_name)
            if is_english:
                total_q_formula = 60
                multiplier = 1.67
                subj_score = min(100.0, round((correct_count / 60) * 100, 2))
            else:
                total_q_formula = 40
                multiplier = 2.5
                subj_score = min(100.0, round((correct_count / 40) * 100, 2))

            total_score += subj_score
            total_correct += correct_count
            breakdown.append(
                SubjectScoreBreakdown(
                    subject=subj_name,
                    is_english=is_english,
                    correct_answers=correct_count,
                    total_questions_for_formula=total_q_formula,
                    multiplier=multiplier,
                    score=subj_score,
                )
            )

        total_score = round(total_score, 2)
        return total_score, total_correct, breakdown

    async def calculate_jamb_score(
        self, examination_id: uuid.UUID
    ) -> ReturnType[JambScoreResponse]:
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == examination_id, Examination.isDeleted == False)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        examination = result.scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={examination_id}")
            raise BadRequestException(f"Examination with id {examination_id} not found")

        if not self._is_jamb_exam_type(examination.exam_type):
            raise BadRequestException(
                f"Examination exam_type '{examination.exam_type}' is not a JAMB/UTME examination"
            )

        total_score, total_correct, breakdown = await self._compute_jamb_score(examination)
        examination.score = total_score
        examination.total_score = round(total_score)

        await self._update_user_best_score(examination.user_id, total_score)
        await self.db.commit()
        await self.db.refresh(examination)

        badge_service = BadgeService(self.db)
        newly_awarded = await badge_service.check_and_award_exam_badges(examination.user_id)

        logger.info(f"Calculated JAMB score={total_score} for examination_id={examination.id}")
        return ReturnType[JambScoreResponse](
            success=True,
            message="JAMB score calculated successfully",
            data=JambScoreResponse(
                examination_id=examination.id,
                exam_type=examination.exam_type,
                score=total_score,
                max_score=400.0,
                total_correct_answers=total_correct,
                subject_breakdown=breakdown,
                newly_earned_badges=[BadgeResponse.model_validate(b) for b in newly_awarded],
            ),
        )

    async def end_examination(
        self, examination_id: uuid.UUID
    ) -> ReturnType[EndExaminationResponse]:
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == examination_id, Examination.isDeleted == False)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        examination = result.scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={examination_id}")
            raise BadRequestException(f"Examination with id {examination_id} not found")

        # Sync answer statistics from active Answer rows if present
        active_answers = [a for a in (examination.answers or []) if not a.isDeleted]
        if active_answers:
            correct_list: list[str] = []
            failed_list: list[str] = []
            for ans in active_answers:
                qid_str = str(ans.question_id)
                if (
                    ans.picked_answer is not None
                    and ans.correct_answer is not None
                    and ans.picked_answer.strip().lower() == ans.correct_answer.strip().lower()
                ):
                    if qid_str not in correct_list:
                        correct_list.append(qid_str)
                else:
                    if qid_str not in failed_list:
                        failed_list.append(qid_str)

            examination.total_questions_answered = len(active_answers)
            examination.total_questions_failed = len(failed_list)
            examination.correct_questions = correct_list
            examination.failed_questions = failed_list
            flag_modified(examination, "correct_questions")
            flag_modified(examination, "failed_questions")

        examination.is_completed = True
        if examination.completed_at is None:
            examination.completed_at = datetime.now(timezone.utc)

        is_jamb = self._is_jamb_exam_type(examination.exam_type)
        breakdown: list[SubjectScoreBreakdown] | None = None

        if is_jamb:
            score, _, breakdown = await self._compute_jamb_score(examination)
        else:
            correct_count = len(_parse_str_list(examination.correct_questions))
            total_q = examination.total_question or len(examination.questions_ids or []) or 0
            score = round((correct_count / total_q) * 100, 2) if total_q > 0 else 0.0

        examination.score = score
        examination.total_score = round(score)

        await self._update_user_best_score(examination.user_id, score)
        await self.db.commit()
        await self.db.refresh(examination)

        badge_service = BadgeService(self.db)
        newly_awarded = await badge_service.check_and_award_exam_badges(examination.user_id)

        # Trigger exam completion notification for the user
        try:
            exam_title = _build_exam_title(
                examination.exam_type,
                examination.type,
                [_format_subject_display_name(s) for s in (examination.subjects or [])],
            )
            score_label = f"{score}/400" if is_jamb else f"{score}%"
            await NotificationService(self.db).trigger_notification(
                title=f"{exam_title} Completed",
                body=f"You completed your {exam_title} with a score of {score_label}. View your analytics to review missed topics!",
                user_id=examination.user_id,
                is_for_admin=False,
            )
        except Exception as notif_err:
            logger.error(f"Failed to trigger exam completion notification: {notif_err}")

        logger.info(
            f"Ended examination_id={examination.id}, is_jamb={is_jamb}, score={score}, "
            f"new_badges={len(newly_awarded)}"
        )
        return ReturnType[EndExaminationResponse](
            success=True,
            message="Examination ended successfully",
            data=EndExaminationResponse(
                examination=ExaminationReturn.model_validate(examination),
                score=score,
                is_jamb=is_jamb,
                subject_breakdown=breakdown,
                newly_earned_badges=[BadgeResponse.model_validate(b) for b in newly_awarded],
            ),
        )

    async def get_examination_performance(
        self,
        examination_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
    ) -> ReturnType[ExaminationPerformanceResponse]:
        """Returns a per-subject performance breakdown for a single examination."""
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == examination_id, Examination.isDeleted == False)
        )
        result = await self.db.execute(stmt)
        examination = result.scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={examination_id}")
            raise BadRequestException(f"Examination with id {examination_id} not found")

        if user_id is not None and examination.user_id != user_id:
            raise BadRequestException("Examination does not belong to the specified user")

        active_answers = [a for a in (examination.answers or []) if not a.isDeleted]
        exam_qids = list(examination.questions_ids or [])

        # Collect all question IDs from the exam and answers so we can resolve their subjects in one query
        all_qids: list[int] = list(exam_qids)
        for ans in active_answers:
            if ans.question_id not in all_qids:
                all_qids.append(ans.question_id)

        correct_id_set: set[int] = set()
        failed_id_set: set[int] = set()
        if active_answers:
            for ans in active_answers:
                if (
                    ans.picked_answer is not None
                    and ans.correct_answer is not None
                    and ans.picked_answer.strip().lower() == ans.correct_answer.strip().lower()
                ):
                    correct_id_set.add(ans.question_id)
                else:
                    failed_id_set.add(ans.question_id)
        else:
            for qid_str in _parse_str_list(examination.correct_questions):
                try:
                    qid = int(qid_str)
                    correct_id_set.add(qid)
                    if qid not in all_qids:
                        all_qids.append(qid)
                except (ValueError, TypeError):
                    continue
            for qid_str in _parse_str_list(examination.failed_questions):
                try:
                    qid = int(qid_str)
                    failed_id_set.add(qid)
                    if qid not in all_qids:
                        all_qids.append(qid)
                except (ValueError, TypeError):
                    continue

        q_by_id: dict[int, Question] = {}
        if all_qids:
            unique_qids = list(dict.fromkeys(all_qids))
            q_stmt = select(Question).where(
                or_(Question.id.in_(unique_qids), Question.external_id.in_(unique_qids)),
                Question.isDeleted == False,
            )
            q_rows = list((await self.db.execute(q_stmt)).scalars().all())
            for q in q_rows:
                q_by_id[q.id] = q
                if q.external_id is not None and q.external_id not in q_by_id:
                    q_by_id[q.external_id] = q

        exam_subjects: list[str] = list(examination.subjects or [])
        subject_variant_map: list[tuple[str, set[str]]] = [
            (subj, set(get_subject_variants(subj))) for subj in exam_subjects
        ]

        # Initialize per-subject stats preserving examination.subjects order
        stats: dict[str, dict[str, int]] = {
            subj: {"total": 0, "correct": 0, "failed": 0} for subj in exam_subjects
        }

        def resolve_bucket(qid: int) -> str | None:
            q_obj = q_by_id.get(qid)
            raw_subj = (q_obj.subject or q_obj.category or "").strip() if q_obj else ""
            if raw_subj:
                raw_variants = set(get_subject_variants(raw_subj))
                for bucket_name, bucket_variants in subject_variant_map:
                    if raw_subj.lower() in bucket_variants or bool(raw_variants & bucket_variants):
                        return bucket_name
                if raw_subj not in stats:
                    stats[raw_subj] = {"total": 0, "correct": 0, "failed": 0}
                return raw_subj
            return exam_subjects[0] if exam_subjects else None

        seen_total_qids: set[int] = set()
        for qid in all_qids:
            if qid in seen_total_qids:
                continue
            seen_total_qids.add(qid)
            bucket = resolve_bucket(qid)
            if bucket is not None:
                stats[bucket]["total"] += 1

        for qid in correct_id_set:
            bucket = resolve_bucket(qid)
            if bucket is not None:
                stats[bucket]["correct"] += 1

        for qid in failed_id_set:
            if qid in correct_id_set:
                continue
            bucket = resolve_bucket(qid)
            if bucket is not None:
                stats[bucket]["failed"] += 1

        is_jamb = self._is_jamb_exam_type(examination.exam_type)
        subject_performances: list[ExaminationSubjectPerformance] = []
        total_questions = 0
        total_answered = 0
        total_correct = 0
        total_failed = 0

        for subj_name, counts in stats.items():
            subj_total = counts["total"]
            subj_correct = counts["correct"]
            subj_failed = counts["failed"]
            subj_answered = subj_correct + subj_failed
            if subj_total < subj_answered:
                subj_total = subj_answered
            subj_unanswered = max(0, subj_total - subj_answered)

            accuracy_pct = round((subj_correct / subj_answered) * 100, 2) if subj_answered > 0 else 0.0
            score_pct = round((subj_correct / subj_total) * 100, 2) if subj_total > 0 else 0.0

            jamb_subj_score: float | None = None
            if is_jamb:
                denom = 60 if self._is_english_subject(subj_name) else 40
                jamb_subj_score = min(100.0, round((subj_correct / denom) * 100, 2))

            total_questions += subj_total
            total_answered += subj_answered
            total_correct += subj_correct
            total_failed += subj_failed

            subject_performances.append(
                ExaminationSubjectPerformance(
                    subject=subj_name,
                    total_questions=subj_total,
                    answered=subj_answered,
                    correct=subj_correct,
                    failed=subj_failed,
                    unanswered=subj_unanswered,
                    accuracy_percentage=accuracy_pct,
                    score_percentage=score_pct,
                    jamb_score=jamb_subj_score,
                )
            )

        total_unanswered = max(0, total_questions - total_answered)
        overall_accuracy = round((total_correct / total_answered) * 100, 2) if total_answered > 0 else 0.0
        overall_score_pct = round((total_correct / total_questions) * 100, 2) if total_questions > 0 else 0.0

        type_val = examination.type.value if hasattr(examination.type, "value") else str(examination.type)

        return ReturnType[ExaminationPerformanceResponse](
            success=True,
            message="Examination performance fetched successfully",
            data=ExaminationPerformanceResponse(
                examination_id=examination.id,
                user_id=examination.user_id,
                exam_type=examination.exam_type,
                exam_year=examination.exam_year,
                type=type_val,
                is_completed=examination.is_completed,
                total_questions=total_questions,
                total_answered=total_answered,
                total_correct=total_correct,
                total_failed=total_failed,
                total_unanswered=total_unanswered,
                overall_accuracy_percentage=overall_accuracy,
                overall_score_percentage=overall_score_pct,
                score=examination.score,
                subjects=subject_performances,
            ),
        )

    async def get_examination_analytics(
        self,
        examination_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        subject: str | None = None,
    ) -> ReturnType[ExaminationAnalyticsResponse]:
        """
        Returns detailed per-subject analytics for a particular examination, including:
        - Total score, max score, and overall accuracy summary
        - Personalized AI strategy advice based on pacing, subjects, and missed topics
        - Per-subject breakdown (correct/total, accuracy, time spent, JAMB score, topic gaps)
        - Aggregated topic gaps sorted by severity
        Optionally filters all metrics to a specific subject within the examination.
        """
        if not self.db:
            raise BadRequestException("Database session not initialized")

        stmt = (
            select(Examination)
            .options(selectinload(Examination.answers))
            .where(Examination.id == examination_id, Examination.isDeleted == False)
        )
        result = await self.db.execute(stmt)
        examination = result.scalars().first()
        if not examination:
            logger.error(f"Examination not found with id={examination_id}")
            raise NotFoundException(f"Examination with id {examination_id} not found")

        if user_id is not None and examination.user_id != user_id:
            raise BadRequestException("Examination does not belong to the specified user")

        active_answers = [a for a in (examination.answers or []) if not a.isDeleted]
        exam_qids = list(examination.questions_ids or [])

        raw_qids: list[int] = list(exam_qids)
        for ans in active_answers:
            if ans.question_id not in raw_qids:
                raw_qids.append(ans.question_id)

        legacy_correct_ids: list[int] = []
        legacy_failed_ids: list[int] = []
        if not active_answers:
            for qid_str in _parse_str_list(examination.correct_questions):
                try:
                    qid = int(qid_str)
                    legacy_correct_ids.append(qid)
                    if qid not in raw_qids:
                        raw_qids.append(qid)
                except (ValueError, TypeError):
                    continue
            for qid_str in _parse_str_list(examination.failed_questions):
                try:
                    qid = int(qid_str)
                    legacy_failed_ids.append(qid)
                    if qid not in raw_qids:
                        raw_qids.append(qid)
                except (ValueError, TypeError):
                    continue

        q_by_id: dict[int, Question] = {}
        if raw_qids:
            unique_qids = list(dict.fromkeys(raw_qids))
            q_stmt = select(Question).where(
                or_(Question.id.in_(unique_qids), Question.external_id.in_(unique_qids)),
                Question.isDeleted == False,
            )
            q_rows = list((await self.db.execute(q_stmt)).scalars().all())
            for q in q_rows:
                q_by_id[q.id] = q
                if q.external_id is not None and q.external_id not in q_by_id:
                    q_by_id[q.external_id] = q

        def canonical_qid(qid: int) -> int:
            q_obj = q_by_id.get(qid)
            return q_obj.id if q_obj is not None else qid

        # Build deduplicated list of all canonical question IDs in exam order
        all_canonical_qids: list[int] = []
        seen_cids: set[int] = set()
        for qid in raw_qids:
            cid = canonical_qid(qid)
            if cid not in seen_cids:
                seen_cids.add(cid)
                all_canonical_qids.append(cid)

        # Resolve latest active answer per canonical question ID
        latest_answer_by_cid: dict[int, Answer] = {}
        sorted_active_answers = sorted(
            active_answers,
            key=lambda a: _to_utc(a.updated_at or a.created_at) or datetime.min.replace(tzinfo=timezone.utc),
        )
        for ans in sorted_active_answers:
            cid = canonical_qid(ans.question_id)
            latest_answer_by_cid[cid] = ans

        correct_cid_set: set[int] = set()
        failed_cid_set: set[int] = set()
        if latest_answer_by_cid:
            for cid, ans in latest_answer_by_cid.items():
                q_obj = q_by_id.get(cid) or q_by_id.get(ans.question_id)
                expected = ans.correct_answer if ans.correct_answer is not None else (q_obj.answer if q_obj else None)
                if (
                    ans.picked_answer is not None
                    and expected is not None
                    and ans.picked_answer.strip().lower() == expected.strip().lower()
                ):
                    correct_cid_set.add(cid)
                else:
                    failed_cid_set.add(cid)
        else:
            for qid in legacy_correct_ids:
                correct_cid_set.add(canonical_qid(qid))
            for qid in legacy_failed_ids:
                cid = canonical_qid(qid)
                if cid not in correct_cid_set:
                    failed_cid_set.add(cid)

        # Build subject buckets preserving examination.subjects order
        exam_subjects: list[str] = [s.strip() for s in (examination.subjects or []) if s and s.strip()]
        subject_variant_map: list[tuple[str, set[str]]] = [
            (subj, set(get_subject_variants(subj))) for subj in exam_subjects
        ]
        subject_qids: dict[str, list[int]] = {subj: [] for subj in exam_subjects}

        def resolve_bucket(cid: int) -> str | None:
            q_obj = q_by_id.get(cid)
            raw_subj = (q_obj.subject or q_obj.category or "").strip() if q_obj else ""
            if raw_subj:
                raw_variants = set(get_subject_variants(raw_subj))
                for bucket_name, bucket_variants in subject_variant_map:
                    if raw_subj.lower() in bucket_variants or bool(raw_variants & bucket_variants):
                        return bucket_name
                if raw_subj not in subject_qids:
                    subject_qids[raw_subj] = []
                    subject_variant_map.append((raw_subj, raw_variants))
                return raw_subj
            return exam_subjects[0] if exam_subjects else None

        cid_to_bucket: dict[int, str] = {}
        for cid in all_canonical_qids:
            bucket = resolve_bucket(cid)
            if bucket is not None:
                subject_qids[bucket].append(cid)
                cid_to_bucket[cid] = bucket

        # Compute overall exam duration in seconds
        exam_duration_seconds = _parse_duration_seconds(examination.time) or 0
        exam_start_utc = _to_utc(examination.created_at)
        exam_end_utc = _to_utc(examination.completed_at)
        answer_timestamps: list[tuple[datetime, int]] = []
        for cid, ans in latest_answer_by_cid.items():
            ts = _to_utc(ans.created_at or ans.updated_at)
            if ts is not None:
                answer_timestamps.append((ts, cid))
        answer_timestamps.sort(key=lambda item: item[0])

        if exam_duration_seconds <= 0:
            if exam_start_utc and exam_end_utc and exam_end_utc > exam_start_utc:
                exam_duration_seconds = int(round((exam_end_utc - exam_start_utc).total_seconds()))
            elif answer_timestamps:
                ref_start = exam_start_utc if (exam_start_utc and exam_start_utc <= answer_timestamps[0][0]) else answer_timestamps[0][0]
                span = (answer_timestamps[-1][0] - ref_start).total_seconds()
                if span > 0:
                    exam_duration_seconds = int(round(span))

        # Estimate per-subject time spent using answer timestamp deltas when meaningful,
        # otherwise distribute exam_duration_seconds proportionally across subjects
        subject_time_seconds: dict[str, int] = {subj: 0 for subj in subject_qids}
        used_timestamp_deltas = False
        if len(answer_timestamps) >= 2:
            span_secs = (answer_timestamps[-1][0] - answer_timestamps[0][0]).total_seconds()
            if span_secs >= 5.0:
                raw_deltas: dict[str, float] = {subj: 0.0 for subj in subject_qids}
                prev_ts = (
                    exam_start_utc
                    if (exam_start_utc and exam_start_utc <= answer_timestamps[0][0] and (answer_timestamps[0][0] - exam_start_utc).total_seconds() <= 600.0)
                    else answer_timestamps[0][0]
                )
                for ts, cid in answer_timestamps:
                    delta = max(0.0, min(600.0, (ts - prev_ts).total_seconds()))
                    prev_ts = ts
                    bkt = cid_to_bucket.get(cid)
                    if bkt is not None:
                        raw_deltas[bkt] = raw_deltas.get(bkt, 0.0) + delta

                tracked_sum = sum(raw_deltas.values())
                if tracked_sum > 0:
                    used_timestamp_deltas = True
                    if exam_duration_seconds > 0 and tracked_sum > exam_duration_seconds:
                        scale = exam_duration_seconds / tracked_sum
                        for bkt, secs in raw_deltas.items():
                            subject_time_seconds[bkt] = int(round(secs * scale))
                    else:
                        for bkt, secs in raw_deltas.items():
                            subject_time_seconds[bkt] = int(round(secs))
                        if exam_duration_seconds <= 0:
                            exam_duration_seconds = int(round(tracked_sum))

        if not used_timestamp_deltas and exam_duration_seconds > 0 and subject_qids:
            # Distribute proportionally by answered count, falling back to question count or equal split
            weights: dict[str, int] = {}
            for bkt, cids in subject_qids.items():
                weights[bkt] = sum(1 for cid in cids if cid in correct_cid_set or cid in failed_cid_set)
            total_weight = sum(weights.values())
            if total_weight == 0:
                weights = {bkt: len(cids) for bkt, cids in subject_qids.items()}
                total_weight = sum(weights.values())
            if total_weight == 0:
                weights = {bkt: 1 for bkt in subject_qids}
                total_weight = len(weights)

            for bkt, w in weights.items():
                subject_time_seconds[bkt] = int(round(exam_duration_seconds * (w / total_weight)))

        # Validate optional subject filter
        filtered_bucket_name: str | None = None
        if subject and subject.strip():
            filter_canon = canonicalize_subject(subject)
            filter_variants = set(get_subject_variants(subject))
            for bkt in subject_qids:
                bkt_canon = canonicalize_subject(bkt)
                bkt_variants = set(get_subject_variants(bkt))
                if bkt_canon == filter_canon or bool(filter_variants & bkt_variants):
                    filtered_bucket_name = bkt
                    break
            if filtered_bucket_name is None:
                raise BadRequestException(f"Subject '{subject}' is not part of this examination")

        target_buckets = [filtered_bucket_name] if filtered_bucket_name is not None else list(subject_qids.keys())

        is_jamb = self._is_jamb_exam_type(examination.exam_type)
        subject_analytics_list: list[ExaminationSubjectAnalytics] = []
        all_topic_gaps: list[TopicGapItem] = []

        total_questions = 0
        total_answered = 0
        total_correct = 0
        total_failed = 0
        computed_jamb_total = 0.0

        for subj_name in target_buckets:
            cids = subject_qids.get(subj_name, [])
            display_name = _format_subject_display_name(subj_name)
            canon_name = canonicalize_subject(subj_name)

            subj_correct = 0
            subj_failed = 0
            subj_unanswered = 0

            # Group questions in this subject by topic
            topic_buckets: dict[str, dict] = {}
            for cid in cids:
                q_obj = q_by_id.get(cid)
                topic_name = _extract_question_topic(q_obj, display_name)
                if topic_name not in topic_buckets:
                    topic_buckets[topic_name] = {
                        "total": 0,
                        "correct": 0,
                        "failed": 0,
                        "unanswered": 0,
                        "missed_ids": [],
                    }
                tb = topic_buckets[topic_name]
                tb["total"] += 1

                if cid in correct_cid_set:
                    subj_correct += 1
                    tb["correct"] += 1
                elif cid in failed_cid_set:
                    subj_failed += 1
                    tb["failed"] += 1
                    tb["missed_ids"].append(cid)
                else:
                    subj_unanswered += 1
                    tb["unanswered"] += 1
                    tb["missed_ids"].append(cid)

            subj_answered = subj_correct + subj_failed
            subj_total = len(cids)
            if subj_total < subj_answered:
                subj_total = subj_answered
                subj_unanswered = 0
            subj_missed = subj_failed + subj_unanswered

            subj_accuracy = round((subj_correct / subj_answered) * 100.0, 2) if subj_answered > 0 else 0.0
            subj_score_pct = round((subj_correct / subj_total) * 100.0, 2) if subj_total > 0 else 0.0

            jamb_subj_score: float | None = None
            if is_jamb:
                denom = 60 if self._is_english_subject(subj_name) else 40
                jamb_subj_score = min(100.0, round((subj_correct / denom) * 100.0, 2))
                computed_jamb_total += jamb_subj_score

            # Build topic gaps for this subject
            subj_topic_gaps: list[TopicGapItem] = []
            for topic_name, tb in topic_buckets.items():
                t_total = tb["total"]
                t_correct = tb["correct"]
                t_failed = tb["failed"]
                t_unanswered = tb["unanswered"]
                t_missed = t_failed + t_unanswered
                if t_missed <= 0:
                    continue
                t_acc = round((t_correct / t_total) * 100.0, 2) if t_total > 0 else 0.0
                q_word = "question" if t_total == 1 else "questions"
                gap_item = TopicGapItem(
                    subject=subj_name,
                    display_subject=display_name,
                    canonical_subject=canon_name,
                    topic=topic_name,
                    total_questions=t_total,
                    correct=t_correct,
                    failed=t_failed,
                    unanswered=t_unanswered,
                    missed=t_missed,
                    accuracy_percentage=t_acc,
                    summary=f"Missed {t_missed} out of {t_total} {q_word}.",
                    insight=_build_topic_gap_insight(canon_name, t_failed, t_unanswered, t_acc),
                    missed_question_ids=tb["missed_ids"],
                )
                subj_topic_gaps.append(gap_item)

            subj_topic_gaps.sort(key=lambda g: (-g.missed, g.accuracy_percentage, -g.total_questions, g.topic))
            all_topic_gaps.extend(subj_topic_gaps)

            subj_secs = subject_time_seconds.get(subj_name, 0)
            total_questions += subj_total
            total_answered += subj_answered
            total_correct += subj_correct
            total_failed += subj_failed

            subject_analytics_list.append(
                ExaminationSubjectAnalytics(
                    subject=subj_name,
                    display_name=display_name,
                    canonical_subject=canon_name,
                    total_questions=subj_total,
                    answered=subj_answered,
                    correct=subj_correct,
                    failed=subj_failed,
                    unanswered=subj_unanswered,
                    missed=subj_missed,
                    accuracy_percentage=subj_accuracy,
                    score_percentage=subj_score_pct,
                    jamb_score=jamb_subj_score,
                    time_spent=_format_duration_mmss(subj_secs),
                    time_spent_seconds=subj_secs,
                    topic_gaps=subj_topic_gaps,
                )
            )

        all_topic_gaps.sort(
            key=lambda g: (-g.missed, g.accuracy_percentage, -g.total_questions, g.display_subject, g.topic)
        )

        total_unanswered = max(0, total_questions - total_answered)
        overall_accuracy = round((total_correct / total_answered) * 100.0, 2) if total_answered > 0 else 0.0
        overall_score_pct = round((total_correct / total_questions) * 100.0, 2) if total_questions > 0 else 0.0

        # Compute display score and max_score
        if filtered_bucket_name is not None:
            scoped_subject = subject_analytics_list[0]
            if is_jamb and scoped_subject.jamb_score is not None:
                score_val = scoped_subject.jamb_score
                max_score_val = 100.0
            else:
                score_val = scoped_subject.score_percentage
                max_score_val = 100.0
            display_time_seconds = scoped_subject.time_spent_seconds
        else:
            if is_jamb:
                max_score_val = 400.0
                if examination.score is not None and (examination.is_completed or examination.score > 0):
                    score_val = round(float(examination.score), 2)
                else:
                    score_val = round(computed_jamb_total, 2)
            else:
                max_score_val = 100.0
                if examination.score is not None and (examination.is_completed or examination.score > 0):
                    score_val = round(float(examination.score), 2)
                else:
                    score_val = overall_score_pct
            display_time_seconds = exam_duration_seconds

        # Build timed answers restricted to the target buckets for pacing advice
        target_bucket_set = set(target_buckets)
        timed_answers_for_advice: list[tuple[datetime, str, bool]] = []
        for ts, cid in answer_timestamps:
            bkt = cid_to_bucket.get(cid)
            if bkt in target_bucket_set:
                timed_answers_for_advice.append(
                    (ts, _format_subject_display_name(bkt), cid in correct_cid_set)
                )

        ai_strategy_advice = _generate_strategy_advice(
            subjects=subject_analytics_list,
            topic_gaps=all_topic_gaps,
            timed_answers=timed_answers_for_advice,
            total_questions=total_questions,
            total_answered=total_answered,
            total_correct=total_correct,
            total_unanswered=total_unanswered,
        )

        type_val = examination.type.value if hasattr(examination.type, "value") else str(examination.type)
        filtered_display = (
            _format_subject_display_name(filtered_bucket_name) if filtered_bucket_name is not None else None
        )
        title = _build_exam_title(
            exam_type=examination.exam_type,
            mode=type_val,
            subject_display_names=[s.display_name for s in subject_analytics_list],
            filtered_subject_display=filtered_display,
        )
        q_word = "question" if total_questions == 1 else "questions"
        score_summary = f"You got {total_correct} out of {total_questions} {q_word} correct."

        return ReturnType[ExaminationAnalyticsResponse](
            success=True,
            message="Examination analytics fetched successfully",
            data=ExaminationAnalyticsResponse(
                examination_id=examination.id,
                user_id=examination.user_id,
                title=title,
                exam_type=examination.exam_type,
                exam_year=examination.exam_year,
                type=type_val,
                is_completed=examination.is_completed,
                completed_at=examination.completed_at,
                created_at=examination.created_at,
                score=score_val,
                max_score=max_score_val,
                total_questions=total_questions,
                total_answered=total_answered,
                total_correct=total_correct,
                total_failed=total_failed,
                total_unanswered=total_unanswered,
                overall_accuracy_percentage=overall_accuracy,
                overall_score_percentage=overall_score_pct,
                score_summary=score_summary,
                time_spent=_format_duration_mmss(display_time_seconds),
                time_spent_seconds=display_time_seconds,
                ai_strategy_advice=ai_strategy_advice,
                subjects=subject_analytics_list,
                topic_gaps=all_topic_gaps,
            ),
        )


def get_examination_service(
    db: AsyncSession = Depends(get_db),
) -> ExaminationService:
    return ExaminationService(db=db)

