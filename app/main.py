from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .chaoxing import ChaoxingError
from .config import STATIC_DIR
from .database import db, get_settings, init_db, log, set_settings
from .schemas import AccountIn, AnswerIn, CoursePatch, SettingsIn, SignIn
from .service import AutomationService

service = AutomationService()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield
    service.stop()


app = FastAPI(title="Auto Chaoxing", version="0.1.0", lifespan=lifespan)


@app.exception_handler(ChaoxingError)
async def chaoxing_error_handler(request, exc):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/api/health")
def health():
    return {"status": "ok", "version": "0.1.0"}


@app.get("/api/status")
def status():
    return service.status()


@app.get("/api/account")
def account():
    return service.account()


@app.post("/api/account")
def save_account(payload: AccountIn):
    return service.save_account(payload.username, payload.password)


@app.delete("/api/account")
def remove_account():
    service.remove_account()
    return {"removed": True}


@app.get("/api/settings")
def settings():
    return service.settings


@app.put("/api/settings")
def update_settings(payload: SettingsIn):
    values = {key: str(value).lower() if isinstance(value, bool) else str(value) for key, value in payload.model_dump().items()}
    set_settings(values)
    if service.running:
        service.stop()
        service.start()
    return service.settings


@app.post("/api/courses/sync")
def sync_courses():
    return service.sync_courses()


@app.get("/api/courses")
def courses():
    with db() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM courses ORDER BY name")]


@app.patch("/api/courses/{course_id}")
def patch_course(course_id: int, payload: CoursePatch):
    service.patch_course(course_id, payload.enabled)
    return {"ok": True}


@app.post("/api/scan")
def scan():
    return service.scan_once()


@app.get("/api/activities")
def activities():
    with db() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM activities ORDER BY id DESC LIMIT 200")]


@app.post("/api/activities/{active_id}/sign")
def sign(active_id: str, payload: SignIn):
    return {"message": service.manual_sign(
        active_id,
        sign_code=payload.sign_code,
        enc=payload.enc,
        use_location=payload.use_location,
        latitude=payload.latitude,
        longitude=payload.longitude,
        address=payload.address,
    )}


@app.post("/api/activities/{active_id}/check-sign-status")
def check_sign_status(active_id: str):
    return service.check_manual_sign_status(active_id)


@app.post("/api/activities/{active_id}/open-mobile-window")
def open_mobile_window(active_id: str):
    return service.open_manual_window(active_id)


@app.get("/api/homework")
def homework():
    with db() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM homework ORDER BY id DESC LIMIT 200")]


@app.post("/api/homework/{homework_id}/detail")
def homework_detail(homework_id: int):
    return service.sync_homework_detail(homework_id)


@app.post("/api/homework/{homework_id}/detail/load-all")
def homework_detail_load_all(homework_id: int):
    return service.sync_homework_detail(homework_id, load_all=True)


@app.post("/api/homework/{homework_id}/answers")
def answers(homework_id: int, payload: AnswerIn):
    return service.save_answers(homework_id, payload.answers)


@app.post("/api/homework/{homework_id}/submit")
def submit_homework_answers(homework_id: int, payload: AnswerIn):
    return service.submit_homework_answers(homework_id, payload.answers)


@app.post("/api/homework/{homework_id}/generate")
def generate_answers(homework_id: int):
    return service.generate_answers(homework_id)


@app.get("/api/homework/{homework_id}/answers")
def answer_history(homework_id: int):
    with db() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT id, payload, created_at FROM answers WHERE homework_id=? ORDER BY id DESC", (homework_id,)
        )]


@app.get("/api/quizzes")
def quizzes():
    with db() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM quizzes ORDER BY id DESC LIMIT 200")]


@app.post("/api/quizzes/{quiz_id}/detail")
def quiz_detail(quiz_id: int):
    return service.sync_quiz_detail(quiz_id)


@app.post("/api/quizzes/{quiz_id}/answers")
def quiz_answers(quiz_id: int, payload: AnswerIn):
    return service.save_quiz_answers(quiz_id, payload.answers)


@app.post("/api/quizzes/{quiz_id}/generate")
def generate_quiz_answers(quiz_id: int):
    return service.generate_quiz_answers(quiz_id)


@app.post("/api/quizzes/{quiz_id}/submit")
def submit_quiz_answers(quiz_id: int, payload: AnswerIn):
    return service.submit_quiz_answers(quiz_id, payload.answers)


@app.get("/api/quizzes/{quiz_id}/answers")
def quiz_answer_history(quiz_id: int):
    with db() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT id, payload, created_at FROM quiz_answers WHERE quiz_id=? ORDER BY id DESC",
            (quiz_id,),
        )]


@app.get("/api/logs")
def logs():
    with db() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM logs ORDER BY id DESC LIMIT 150")]


@app.post("/api/monitor/start")
def start_monitor():
    service.start()
    return service.status()


@app.post("/api/monitor/stop")
def stop_monitor():
    service.stop()
    return service.status()


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")
