from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from common.exceptions.api_exception import APIException
from common.logger import logger
from contextlib import asynccontextmanager
from common.database import Base, engine, AsyncSessionLocal
from dotenv import load_dotenv
from fastapi.middleware.cors import CORSMiddleware
load_dotenv()

## ROUTES IMPORT
from modules.faq.faq_controller import router as faq_controller
from modules.waitlist.controller import router as waitlist_controller
from modules.contact_message.controller import router as contact_message_controller
from modules.universities.controller import router as universities_controller
from modules.questions.controller import router as questions_controller, admin_questions_router
from modules.subjects.controller import router as subjects_controller
from modules.user_auth.controller import router as auth_controller
from modules.admin_auth.controller import router as admin_auth_controller, admin_router
from modules.examination.controller import router as examination_controller, admin_examination_router
from modules.upload.controller import router as upload_controller
from modules.notifications.controller import router as notification_controller
from modules.analytics.controller import router as analytics_controller
from modules.affiliate.controller import router as affiliate_controller
from modules.user.controller import router as user_controller, admin_users_router as admin_user_controller
from modules.badges.controller import router as badges_controller
from scripts.seed_badges import seed_badges_in_session
from scripts.seed_payment_plans import seed_pro_payment_plans_in_session
from modules.leaderboard.controller import router as leaderboard_controller
from modules.payment_plan.controller import router as payment_plan_controller, admin_payment_plans_router
from modules.payment.controller import router as payment_controller, admin_payments_router
from modules.streaks.controller import router as streaks_controller, admin_streaks_router
import models  # Import all models to ensure SQLAlchemy mappers are registered


### Database initialization
@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as session:
        results = await seed_badges_in_session(session)
        created = sum(1 for r in results if r["status"] == "created")
        updated = sum(1 for r in results if r["status"].startswith("updated"))
        if created or updated:
            logger.info(
                f"Startup badge seeder completed: {created} created, {updated} updated, "
                f"{len(results) - created - updated} unchanged."
            )
        else:
            logger.info(
                f"Startup badge seeder: all {len(results)} default badges already exist."
            )
        seeded_plans = await seed_pro_payment_plans_in_session(session)
        logger.info(
            f"Startup payment plan seeder: {len(seeded_plans)} default Pro plan(s) ready."
        )
    yield
    await engine.dispose()

app = FastAPI(
    title="Prefora Backend API",
    description="API documentation for Prefora Backend services.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

### API Exception Handler
@app.exception_handler(APIException)
async def api_exception_handler(request: Request, exc: APIException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "message": exc.message,
            "data": exc.data,
            "pagination": exc.pagination,
        },
    )

### Validation Exception Handler
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    # Extract the clean error message (removes Pydantic's "Value error, " prefix if present)
    msg = errors[0].get("msg", "Validation error").replace("Value error, ", "") if errors else "Validation error"

    return JSONResponse(
        status_code=400,
        content={
            "success": False,
            "message": msg,
            "data": None,
            "pagination": None,
        },
    )


### HEALTH REGISTRATION
@app.get("/health")
async def health():
    return {
        "status": "ok"
    }

### ROUTE REGISTRATION
app.include_router(faq_controller)
app.include_router(waitlist_controller)
app.include_router(contact_message_controller)
app.include_router(universities_controller)
app.include_router(questions_controller)
app.include_router(admin_questions_router)
app.include_router(subjects_controller)
app.include_router(auth_controller)
app.include_router(admin_auth_controller)
app.include_router(admin_router)
app.include_router(examination_controller)
app.include_router(admin_examination_router)
app.include_router(upload_controller)
app.include_router(notification_controller)
app.include_router(analytics_controller)
app.include_router(affiliate_controller)
app.include_router(user_controller)
app.include_router(admin_user_controller)
app.include_router(badges_controller)
app.include_router(leaderboard_controller)
app.include_router(payment_plan_controller)
app.include_router(admin_payment_plans_router)
app.include_router(payment_controller)
app.include_router(admin_payments_router)
app.include_router(streaks_controller)
app.include_router(admin_streaks_router)
