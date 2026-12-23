from fastapi import APIRouter, Depends, Query, Path, Body, UploadFile, File
from common.classes.return_type import ReturnType
from common.exceptions.api_exception import APIException
from common.exceptions.bad_request_exception import BadRequestException
from common.logger import logger
from modules.questions.service import get_questions_service, QuestionsService
from modules.user.controller import require_admin_access
from modules.questions.schema import (
    ExamType,
    QuestionSingleResponse,
    QuestionMultipleResponse,
    QuestionItem,
    QuestionsByIdsRequest,
    CreateCustomQuestion,
    UpdateCustomQuestion,
    CustomQuestionReturn,
    CsvQuestionUploadResponse,
    SubjectTopicsResponse,
)

router = APIRouter(
    prefix="/questions",
    tags=["Questions"],
)

admin_questions_router = APIRouter(
    prefix="/admin/questions",
    tags=["Admin Questions"],
    responses={403: {"description": "Forbidden"}},
)


@router.post("/upload-csv", response_model=ReturnType[CsvQuestionUploadResponse], status_code=201)
@admin_questions_router.post("/upload-csv", response_model=ReturnType[CsvQuestionUploadResponse], status_code=201)
async def upload_questions_csv(
    file: UploadFile = File(..., description="CSV file containing questions matching the Question DB structure"),
    _admin: dict = Depends(require_admin_access),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[CsvQuestionUploadResponse]:
    """
    Admin-only endpoint to bulk-upload questions from a CSV file.
    Validates each row against the Question DB structure before inserting.
    """
    try:
        return await service.upload_questions_csv(file)
    except APIException:
        raise
    except Exception as e:
        logger.error("Failed to upload questions CSV: " + str(e))
        raise BadRequestException(str(e))


@router.get("/topics", response_model=ReturnType[SubjectTopicsResponse], status_code=200)
async def get_subject_topics(
    subject: str = Query(..., description="Subject name (e.g. english, mathematics, physics)"),
    type: ExamType | str | None = Query(None, description="Optional exam type filter (utme, waec, neco, post-utme)"),
    search: str | None = Query(None, description="Optional topic search filter"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[SubjectTopicsResponse]:
    """Retrieve available topics under a selected subject for topic-based practice."""
    try:
        return await service.get_topics_by_subject(subject=subject, type=type, search=search)
    except APIException:
        raise
    except Exception as e:
        logger.error("Failed to get topics for subject: " + str(e))
        raise BadRequestException(str(e))


@router.get("/practice", response_model=ReturnType[QuestionMultipleResponse], status_code=200)
async def get_practice_questions(
    subject: str = Query(..., description="Subject name (e.g. english, mathematics, physics)"),
    topic: str | None = Query(None, description="Topic under the selected subject"),
    limit: int = Query(10, ge=1, le=100, description="Number of questions to return (max 100)"),
    page: int = Query(1, ge=1, description="Page number"),
    type: ExamType | str | None = Query(None, description="Exam type (e.g. utme, waec, neco, post-utme)"),
    year: str | None = Query(None, description="Exam year (e.g. 2020)"),
    random: bool | None = Query(None, description="Whether to randomize question order"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[QuestionMultipleResponse]:
    """Retrieve practice questions filtered by subject and optional topic."""
    try:
        return await service.get_multiple_questions(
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
        logger.error("Failed to get practice questions: " + str(e))
        raise BadRequestException(str(e))


@router.get("/random", response_model=ReturnType[QuestionSingleResponse], status_code=200)
async def get_random_question(
    subject: str = Query("english", description="Subject name (e.g. english, mathematics, physics)"),
    topic: str | None = Query(None, description="Topic under the selected subject"),
    type: ExamType | str | None = Query(None, description="Exam type (e.g. utme, waec, neco, post-utme)"),
    year: str | None = Query(None, description="Exam year (e.g. 2020)"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[QuestionSingleResponse]:
    try:
        return await service.get_random_question(subject=subject, type=type, year=year, topic=topic)
    except Exception as e:
        logger.error("Failed to get random question: " + str(e))
        raise BadRequestException(str(e))


# CUSTOM QUESTION ENDPOINTS (Registered before /{id} to prevent path collision)

@router.post("/custom", response_model=ReturnType[CustomQuestionReturn], status_code=201)
async def create_custom_question(
    question: CreateCustomQuestion,
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[CustomQuestionReturn]:
    try:
        return await service.create_custom_question(question)
    except Exception as e:
        logger.error("Failed to create custom question: " + str(e))
        raise BadRequestException(str(e))


@router.get("/custom", response_model=ReturnType[list[CustomQuestionReturn]], status_code=200)
async def get_custom_questions(
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page"),
    subject: str | None = Query(None, description="Filter by subject"),
    category: str | None = Query(None, description="Filter by category"),
    examtype: ExamType | str | None = Query(None, description="Filter by exam type (waec, utme, neco, post-utme)"),
    topic: str | None = Query(None, description="Filter by topic"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[list[CustomQuestionReturn]]:
    try:
        return await service.get_custom_questions(
            page=page, limit=limit, subject=subject, category=category, examtype=examtype, topic=topic
        )
    except Exception as e:
        logger.error("Failed to get custom questions: " + str(e))
        raise BadRequestException(str(e))


@router.get("/custom/{id}", response_model=ReturnType[CustomQuestionReturn], status_code=200)
async def get_custom_question_by_id(
    id: int = Path(..., description="Custom question ID"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[CustomQuestionReturn]:
    try:
        return await service.get_custom_question_by_id(id)
    except Exception as e:
        logger.error("Failed to get custom question by ID: " + str(e))
        raise BadRequestException(str(e))


@router.put("/custom/{id}", response_model=ReturnType[CustomQuestionReturn], status_code=200)
async def update_custom_question(
    question: UpdateCustomQuestion,
    id: int = Path(..., description="Custom question ID"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[CustomQuestionReturn]:
    try:
        return await service.update_custom_question(id, question)
    except Exception as e:
        logger.error("Failed to update custom question: " + str(e))
        raise BadRequestException(str(e))


@router.delete("/custom/{id}", response_model=ReturnType[CustomQuestionReturn], status_code=200)
async def delete_custom_question(
    id: int = Path(..., description="Custom question ID"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[CustomQuestionReturn]:
    try:
        return await service.delete_custom_question(id)
    except Exception as e:
        logger.error("Failed to delete custom question: " + str(e))
        raise BadRequestException(str(e))


@router.post("/batch", response_model=ReturnType[list[QuestionItem]], status_code=200)
async def get_questions_by_ids(
    payload: QuestionsByIdsRequest | list[int] = Body(
        ...,
        description="Array of question IDs (can be [1,2,3] or {'ids': [1,2,3]} or {'question_ids': [1,2,3]})",
    ),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[list[QuestionItem]]:
    try:
        return await service.get_questions_by_ids(payload)
    except Exception as e:
        logger.error("Failed to get questions by IDs: " + str(e))
        raise BadRequestException(str(e))


@router.get("/batch", response_model=ReturnType[list[QuestionItem]], status_code=200)
async def get_questions_by_ids_get(
    ids: list[str] = Query(default=[], description="List of question IDs (comma-separated or repeated)"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[list[QuestionItem]]:
    try:
        return await service.get_questions_by_ids(ids)
    except Exception as e:
        logger.error("Failed to get questions by IDs: " + str(e))
        raise BadRequestException(str(e))


@router.get("", response_model=ReturnType[QuestionMultipleResponse], status_code=200)
async def get_questions(
    subject: str = Query("english", description="Subject name (e.g. english, mathematics, physics)"),
    topic: str | None = Query(None, description="Topic under the selected subject"),
    limit: int = Query(10, ge=1, le=100, description="Number of questions to return (max 100)"),
    page: int = Query(1, ge=1, description="Page number"),
    type: ExamType | str | None = Query(None, description="Exam type (e.g. utme, waec, neco, post-utme)"),
    year: str | None = Query(None, description="Exam year (e.g. 2020)"),
    random: bool | None = Query(None, description="Whether to randomize question order"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[QuestionMultipleResponse]:
    try:
        return await service.get_multiple_questions(
            subject=subject, limit=limit, page=page, type=type, year=year, random=random, topic=topic
        )
    except Exception as e:
        logger.error("Failed to get questions: " + str(e))
        raise BadRequestException(str(e))


@router.get("/{id}", response_model=ReturnType[QuestionSingleResponse], status_code=200)
async def get_question_by_id(
    id: int = Path(..., description="Question ID"),
    subject: str | None = Query(None, description="Subject name (optional, e.g. english, mathematics, physics)"),
    service: QuestionsService = Depends(get_questions_service),
) -> ReturnType[QuestionSingleResponse]:
    try:
        return await service.get_question_by_id(id=id, subject=subject)
    except Exception as e:
        logger.error("Failed to get question by ID: " + str(e))
        raise BadRequestException(str(e))
