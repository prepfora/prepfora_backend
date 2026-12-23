from fastapi import APIRouter, Depends, Path, Query
from common.classes.return_type import ReturnType
from common.exceptions.api_exception import APIException
from common.exceptions.bad_request_exception import BadRequestException
from common.logger import logger
from modules.questions.schema import (
    ExamType,
    QuestionMultipleResponse,
    SubjectTopicsResponse,
)
from modules.questions.service import QuestionsService, get_questions_service
from modules.subjects.service import get_subjects_service, SubjectsService
from modules.subjects.schema import (
    SubjectsListResponse,
    SubjectSchema,
)

router = APIRouter(
    prefix="/subjects",
    tags=["Subjects"],
)


@router.get("", response_model=ReturnType[SubjectsListResponse], status_code=200)
async def get_subjects(
    category: str | None = Query(None, description="Filter by category (sciences, arts, commercial, general)"),
    search: str | None = Query(None, description="Search subject name, display name, code, or alias"),
    exam_type: str | None = Query(None, alias="examType", description="Filter by exam type (waec, jamb, neco, post_utme)"),
    service: SubjectsService = Depends(get_subjects_service),
) -> ReturnType[SubjectsListResponse]:
    try:
        return await service.get_subjects(
            category=category, search=search, exam_type=exam_type
        )
    except Exception as e:
        logger.error("Failed to get subjects: " + str(e))
        raise BadRequestException(str(e))


@router.get("/{subject}/topics", response_model=ReturnType[SubjectTopicsResponse], status_code=200)
async def get_topics_for_subject(
    subject: str = Path(..., description="Subject name (e.g. english, mathematics, physics)"),
    type: ExamType | str | None = Query(None, description="Optional exam type filter"),
    search: str | None = Query(None, description="Optional topic search filter"),
    questions_service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[SubjectTopicsResponse]:
    """Retrieve available topics under a selected subject."""
    try:
        return await questions_service.get_topics_by_subject(
            subject=subject, type=type, search=search
        )
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to get topics for subject '{subject}': " + str(e))
        raise BadRequestException(str(e))


@router.get("/{subject}/topics/{topic}/questions", response_model=ReturnType[QuestionMultipleResponse], status_code=200)
async def get_practice_questions_by_subject_and_topic(
    subject: str = Path(..., description="Subject name (e.g. english, mathematics, physics)"),
    topic: str = Path(..., description="Topic name under the selected subject"),
    limit: int = Query(10, ge=1, le=100, description="Number of questions to return (max 100)"),
    page: int = Query(1, ge=1, description="Page number"),
    type: ExamType | str | None = Query(None, description="Exam type (utme, waec, neco, post-utme)"),
    year: str | None = Query(None, description="Exam year (e.g. 2020)"),
    random: bool | None = Query(None, description="Whether to randomize question order"),
    questions_service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[QuestionMultipleResponse]:
    """Retrieve practice questions for a specific subject and topic."""
    try:
        return await questions_service.get_multiple_questions(
            subject=subject,
            topic=topic,
            limit=limit,
            page=page,
            type=type,
            year=year,
            random=random,
        )
    except APIException:
        raise
    except Exception as e:
        logger.error(f"Failed to get questions for subject '{subject}', topic '{topic}': " + str(e))
        raise BadRequestException(str(e))


@router.get("/{name}", response_model=ReturnType[SubjectSchema], status_code=200)
async def get_subject_by_name(
    name: str,
    service: SubjectsService = Depends(get_subjects_service),
) -> ReturnType[SubjectSchema]:
    try:
        return await service.get_subject_by_name(name)
    except Exception as e:
        logger.error(f"Failed to get subject '{name}': " + str(e))
        raise BadRequestException(str(e))
