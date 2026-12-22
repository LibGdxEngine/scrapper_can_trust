"""The web app: a JSON API under /api, and the built Next.js frontend served at /.

    python -m marketing.web          # http://127.0.0.1:8000  (see __main__.py)

The interface is the Next.js project in frontend/, exported to static files
(`npm run build` there writes frontend/out). This process serves those files
and the API from one origin on purpose: the session cookie stays same-site,
the login limits see the browser's own IP address, and there is one server to
run. No page is rendered here and no route answers with markup.

Every answer of the API is JSON or a file. A refusal is `{"detail": "<a
sentence for the user>"}` with the matching status code: 401 without a
session, 403 for a missing CSRF token or another site's request, 404 for what
does not exist or belongs to another account (the two are not told apart).

Settings (environment variables):
    MARKETING_WEB_SIGNUP_CODE     if set, sign-up needs this invite code (recommended:
                                  open sign-up has no email check)
    MARKETING_WEB_RUNS_PER_DAY    runs one account may start in 24 hours (default 5)
    MARKETING_WEB_DAILY_USD       spend cap for ALL accounts together per 24 hours (default 50)
    MARKETING_WEB_SECURE_COOKIES  0 = allow cookies over plain HTTP (local testing only)
plus the run limits in jobs.py and the budget in core/limits.py. Goal runs (goal_routes.py,
goal_jobs.py) count toward the daily run limit and the daily spend cap.
"""

import os
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from marketing.core import intake, profile, registry, settings
from marketing.core.limits import MAX_USD_PER_REQUEST
from marketing.core.store import Store
from marketing.core.workspace import read_brand
from marketing.goals.runner import GoalRunner
from marketing.web import auth
from marketing.web import jobs as agent_jobs
from marketing.web.db import DB_PATH, Database
from marketing.web.goal_jobs import SEGMENT_MINUTES, GoalJobs
from marketing.web.goal_routes import BUSY, Body, RowId, add_goal_routes
from marketing.web.jobs import ACTIVE, JobManager, RunRefused, client_for, list_outputs, output_path

SESSION_COOKIE = "mk_session"
SESSION_DAYS = 14
CSRF_HEADER = "x-csrf-token"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
SIGNUP_CODE = os.getenv("MARKETING_WEB_SIGNUP_CODE", "")
RUNS_PER_DAY = int(os.getenv("MARKETING_WEB_RUNS_PER_DAY", "5"))
DAILY_USD = float(os.getenv("MARKETING_WEB_DAILY_USD", "50"))
SECURE_COOKIES = os.getenv("MARKETING_WEB_SECURE_COOKIES", "1") == "1"
MAX_MESSAGE = 4000
WINDOW_S = 15 * 60
FAILURES_PER_EMAIL = 5     # failed logins per address per window, then refused
FAILURES_PER_IP = 20       # failed logins per client IP per window
LOGINS_PER_IP = 60         # login attempts per IP per window, checked BEFORE hashing
SIGNUPS_PER_IP_PER_DAY = 3

FRONTEND_DIR = settings.BASE_DIR / "frontend" / "out"  # written by `npm run build` in frontend/
NOT_BUILT = ("The web interface is not built yet. In the frontend folder run:\n\n"
             "    npm install\n    npm run build\n\nthen start this server again.\n")
AGENT_LABELS = {"research": "Market research", "content": "Content"}


class Credentials(Body):
    email: str = ""
    password: str = ""
    code: str = ""


class ProfileAnswers(Body):
    answers: dict[str, str] = Field(default_factory=dict)


class NewRun(Body):
    agent: str = ""
    message: str = ""


class Answer(Body):
    answer: str = ""


class Frontend(StaticFiles):
    """The built pages. A page names its scripts by their hash, so an old page kept
    by a browser would ask for files that a new build has removed: pages are
    checked every time, and only the hashed files are kept."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        hashed = scope["path"].startswith("/_next/static/") and response.status_code < 400
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if hashed else "no-cache"
        return response


def create_app(*, db_path: Path = DB_PATH, clients_dir: Path | None = None,
               manager_options: dict | None = None, goal_options: dict | None = None,
               goal_segment_minutes: float = SEGMENT_MINUTES, frontend_dir: Path = FRONTEND_DIR,
               dev_origin: str = "") -> FastAPI:
    """The app. `manager_options` go to the agent runs' JobManager; `goal_options`
    to the GoalRunner (registry, model_factory, tool_wrapper, services,
    extra_tools: how a test hands it a scripted model and fake providers).
    `dev_origin` is the address of the frontend's development server, whose
    proxied requests carry its own Origin; empty (always, in production) allows
    this server's origin only."""
    db = Database(db_path)
    # The goal store lives in the same file (core/store.py), so a test's temp
    # database holds both and the terminal sees the web accounts' profiles.
    store = Store(db_path)
    goal_runner = GoalRunner(store, clients_dir=clients_dir, **(goal_options or {}))
    email_failures = auth.Limiter(FAILURES_PER_EMAIL, WINDOW_S)
    ip_failures = auth.Limiter(FAILURES_PER_IP, WINDOW_S)
    ip_logins = auth.Limiter(LOGINS_PER_IP, WINDOW_S)
    ip_signups = auth.Limiter(SIGNUPS_PER_IP_PER_DAY, 86400)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.mark_unfinished_as_stopped()
        # Goal runs left queued or running belonged to the process that is
        # gone. They become `interrupted` and are never resumed here: only
        # their owner's Resume continues one (it can spend money).
        store.mark_running_as_interrupted()
        app.state.jobs = JobManager(db, clients_dir, **(manager_options or {}))
        # One semaphore for agent runs and goal segments: MAX_PARALLEL_RUNS
        # bounds both together.
        app.state.goal_jobs = GoalJobs(goal_runner, app.state.jobs._slots,
                                       segment_minutes=goal_segment_minutes)
        yield
        for job in app.state.jobs.jobs.values():
            if job.task and not job.task.done():
                job.task.cancel()
        app.state.goal_jobs.cancel_all()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        """Refuse a state-changing request sent from another site, login and
        sign-up included (login CSRF: logging a victim into the attacker's
        account). Browsers send Origin on every one. Behind a proxy, pass the
        Host header through (nginx: proxy_set_header Host $host)."""
        origin = request.headers.get("origin")
        if (request.method not in SAFE_METHODS and origin and origin != dev_origin
                and urlsplit(origin).netloc != request.headers.get("host", "")):
            response = JSONResponse({"detail": "Cross-site request refused."}, status_code=403)
        else:
            response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"  # an approval must not be clickable inside a frame
        if request.url.path.startswith("/api/"):
            # Account data: never kept by the browser or a proxy after a logout.
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def unreadable(request: Request, exc: RequestValidationError):
        # FastAPI's own answer repeats the input it could not read, a password included.
        return JSONResponse({"detail": "The request could not be read."}, status_code=422)

    # ---- helpers -----------------------------------------------------------

    def current(request: Request):
        token = request.cookies.get(SESSION_COOKIE)
        return db.session(auth.token_hash(token)) if token else None

    def client_ip(request: Request) -> str:
        # Behind a proxy, run uvicorn with --proxy-headers so this is the real client.
        return request.client.host if request.client else "?"

    def require_user(request: Request):
        """The session of the request. The CSRF check is part of it, so a route
        that changes something cannot forget it."""
        session = current(request)
        if session is None:
            raise HTTPException(401, "Log in to continue.")
        if (request.method not in SAFE_METHODS
                and not auth.same_token(session["csrf"], request.headers.get(CSRF_HEADER))):
            raise HTTPException(403, "This page is out of date. Reload it and try again.")
        return session

    def log_in(user_id: int) -> JSONResponse:
        token, csrf = auth.new_token(), auth.new_token()
        db.add_session(auth.token_hash(token), user_id, csrf, SESSION_DAYS * 86400)
        response = JSONResponse({"ok": True})
        response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                            samesite="lax", secure=SECURE_COOKIES)
        return response

    def runs_left(user_id: int) -> int:
        # runs_since counts the account's goal runs too (db.py).
        return max(0, RUNS_PER_DAY - db.runs_since(user_id, time.time() - 86400))

    def over_daily_cap(extra_usd: float) -> bool:
        """Worst case: every active agent run spends its full per-request budget,
        every executing goal segment its remaining budget, and `extra_usd` more."""
        jobs = app.state.jobs
        committed = (db.spend_since(time.time() - 86400) + jobs.active_cost()
                     + jobs.active_count() * MAX_USD_PER_REQUEST + app.state.goal_jobs.reserved_usd())
        return committed + extra_usd > DAILY_USD

    # ---- accounts ----------------------------------------------------------

    @app.get("/api/session")
    def session_info(request: Request):
        """Who is logged in (user is null when nobody is), and the CSRF token to send back."""
        session = current(request)
        return {"user": {"email": session["email"]} if session else None,
                "csrf": session["csrf"] if session else "",
                "runs_left": runs_left(session["user_id"]) if session else 0,
                "runs_per_day": RUNS_PER_DAY,
                "needs_code": bool(SIGNUP_CODE)}

    @app.post("/api/signup")
    def signup(request: Request, body: Credentials):
        ip = client_ip(request)
        problem = auth.signup_problem(body.email, body.password)
        if not problem and SIGNUP_CODE and not auth.same_token(body.code.strip(), SIGNUP_CODE):
            problem = "That invite code is not valid."
        if not problem and ip_signups.blocked(ip):
            raise HTTPException(429, "Too many new accounts from this network today. Try tomorrow.")
        if not problem:
            try:
                user_id = db.add_user(auth.normal_email(body.email), auth.hash_password(body.password))
                ip_signups.hit(ip)
            except sqlite3.IntegrityError:
                problem = "An account with that email already exists. Log in instead."
        if problem:
            raise HTTPException(400, problem)
        return log_in(user_id)

    @app.post("/api/login")
    def login(request: Request, body: Credentials):
        key, ip = auth.normal_email(body.email), client_ip(request)
        if (len(key) > auth.MAX_EMAIL or len(body.password) > 200 or ip_logins.blocked(ip)
                or ip_failures.blocked(ip) or email_failures.blocked(key)):
            raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
        ip_logins.hit(ip)
        user = db.user_by_email(key)
        if not auth.check_login(body.password, user["pw_hash"] if user else None):
            email_failures.hit(key)
            ip_failures.hit(ip)
            raise HTTPException(400, "Wrong email or password.")
        email_failures.clear(key)
        return log_in(user["id"])

    @app.post("/api/logout")
    def logout(request: Request):
        session = require_user(request)
        db.delete_session(session["token"])  # the row's token is already the hash
        response = JSONResponse({"ok": True})
        response.delete_cookie(SESSION_COOKIE)
        return response

    # ---- overview and business profile -----------------------------------------

    def run_summary(run) -> dict:
        """An agent run in a list. The live status comes from memory: a run that
        waits for an answer is only `running` in the database."""
        job = app.state.jobs.get(run["id"], run["user_id"])
        return {"id": run["id"], "agent": run["agent"],
                "title": AGENT_LABELS.get(run["agent"], run["agent"]), "message": run["message"],
                "status": job.status if job else run["status"], "created_at": run["created_at"],
                "cost": round(job.tracker.total_cost(), 4) if job else run["cost"]}

    @app.get("/api/overview")
    def overview(request: Request):
        session = require_user(request)
        ws = request.app.state.jobs.workspace(session["user_id"])
        return {"has_profile": bool(read_brand(ws.root).strip()),
                "agents": [{"key": key, "title": title} for key, title in AGENT_LABELS.items()],
                "runs": [run_summary(run) for run in db.runs_for(session["user_id"])],
                "files": list_outputs(ws)}

    @app.get("/api/profile")
    def profile_form(request: Request):
        session = require_user(request)
        ws = request.app.state.jobs.workspace(session["user_id"])
        # Pre-filled from this account's own stored answers (its workspace name is the key).
        stored = store.get_profile(ws.client)
        missing = (profile.missing_fields(profile.BusinessProfile.model_validate(stored.profile))
                   if stored else [])
        return {"questions": [{"key": q.key, "section": q.section, "text": q.text, "example": q.example,
                               "required": q.required,
                               "when": {"key": q.when.key, "words": q.when.words} if q.when else None}
                              for q in intake.QUESTIONS],
                "answers": stored.answers if stored else {}, "missing": missing}

    @app.post("/api/profile")
    def profile_save(request: Request, body: ProfileAnswers):
        session = require_user(request)
        given = {q.key: body.answers.get(q.key, "")[:2000] for q in intake.QUESTIONS}
        # The same rules as the terminal intake: unasked questions are dropped.
        answers = intake.ask_all(lambda q: given.get(q.key, "") or ("-" if q.required else ""))
        missing = [q.text for q in intake.QUESTIONS if q.required and q.applies(answers)
                   and not given.get(q.key, "").strip()]
        if missing:
            raise HTTPException(400, "Please answer the required questions: " + " / ".join(missing))
        ws = request.app.state.jobs.workspace(session["user_id"])
        # Answers and profile into the store, brand.md regenerated from the same answers.
        profile.save_profile(store, ws, answers, title=session["email"])
        return {"ok": True}

    # ---- runs ----------------------------------------------------------------

    @app.post("/api/runs")
    async def start_run(request: Request, body: NewRun):
        session = require_user(request)
        agent, message = body.agent, body.message.strip()[:MAX_MESSAGE]
        if agent not in AGENT_LABELS or agent not in registry.AGENTS or not message:
            raise HTTPException(400, "Choose an agent and describe what you need.")
        if runs_left(session["user_id"]) <= 0:
            raise HTTPException(429, f"You can start {RUNS_PER_DAY} runs per 24 hours. "
                                     "Please try again later.")
        jobs = request.app.state.jobs
        # Worst case: every active run, and this one, spends its full per-request budget.
        if over_daily_cap(MAX_USD_PER_REQUEST):
            raise HTTPException(503, "The service has reached its daily capacity. "
                                     "Please try again later.")
        if request.app.state.goal_jobs.busy(client_for(session["user_id"])):
            raise HTTPException(429, BUSY)  # an executing goal segment is the account's active run
        # JobManager.start counts agent runs only; executing goal segments are active work too.
        if jobs.active_count() + request.app.state.goal_jobs.count() >= agent_jobs.MAX_ACTIVE_RUNS:
            raise HTTPException(429, "The service is busy right now. Please try again in a few minutes.")
        try:
            run_id = jobs.start(session["user_id"], agent, message)
        except RunRefused as exc:
            raise HTTPException(429, str(exc)) from None
        return {"id": run_id}

    def run_or_404(session, run_id: int):
        run = db.run(run_id, session["user_id"])
        if run is None:
            raise HTTPException(404, "No such run.")
        return run

    @app.get("/api/runs/{run_id}")
    def run_detail(request: Request, run_id: RowId):
        session = require_user(request)
        job = request.app.state.jobs.get(run_id, session["user_id"])
        live = job.status if job else ""  # before the row: a final status then comes with its reply
        run = run_or_404(session, run_id)
        ws = request.app.state.jobs.workspace(session["user_id"])
        return {**run_summary(run), "status": live or run["status"],
                "log": list(job.log) if job else [],
                "question": job.question if job else None,
                "reply": run["reply"], "error": run["error"], "files": list_outputs(ws),
                "can_stop": live in ACTIVE,
                "can_retry": (job is not None and live == "failed"
                              and job.retries < agent_jobs.MAX_RETRIES)}

    @app.post("/api/runs/{run_id}/answer")
    async def run_answer(request: Request, run_id: RowId, body: Answer):
        session = require_user(request)
        run_or_404(session, run_id)
        if not request.app.state.jobs.answer(run_id, session["user_id"],
                                             body.answer.strip()[:MAX_MESSAGE] or "done"):
            raise HTTPException(409, "This run is not waiting for an answer.")
        return {"ok": True}

    @app.post("/api/runs/{run_id}/retry")
    async def run_retry(request: Request, run_id: RowId):
        session = require_user(request)
        run_or_404(session, run_id)
        if request.app.state.goal_jobs.busy(client_for(session["user_id"])):
            raise HTTPException(429, BUSY)
        try:
            ok = request.app.state.jobs.retry(run_id, session["user_id"])
        except RunRefused as exc:
            raise HTTPException(429, str(exc)) from None
        if not ok:
            raise HTTPException(409, "Only a failed run from this server session can be retried.")
        return {"ok": True}

    @app.post("/api/runs/{run_id}/stop")
    async def run_stop(request: Request, run_id: RowId):
        session = require_user(request)
        run_or_404(session, run_id)
        request.app.state.jobs.stop(run_id, session["user_id"])
        return {"ok": True}

    # ---- reports -------------------------------------------------------------

    def user_file(request: Request, session, path: str) -> Path:
        ws = request.app.state.jobs.workspace(session["user_id"])
        found = output_path(ws, path)
        if found is None:
            raise HTTPException(404, "No such file.")
        return found

    @app.get("/api/files")
    def file_text(request: Request, path: str):
        session = require_user(request)
        found = user_file(request, session, path)
        return {"path": path, "text": found.read_text(encoding="utf-8", errors="replace")}

    @app.get("/api/files/download")
    def file_download(request: Request, path: str):
        session = require_user(request)
        found = user_file(request, session, path)
        return FileResponse(found, filename=found.name, media_type="application/octet-stream")

    add_goal_routes(app, runner=goal_runner, require_user=require_user,
                    runs_left=runs_left, over_daily_cap=over_daily_cap)

    # ---- the frontend: after every API route, because it takes all other paths ----

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def no_such_route(path: str):
        raise HTTPException(404, "No such address.")

    @app.get("/app")
    @app.get("/intake")
    def moved(request: Request):
        """Bookmarks of the pages before this frontend."""
        return RedirectResponse("/profile/" if request.url.path == "/intake" else "/", status_code=308)

    if (frontend_dir / "index.html").is_file():
        app.mount("/", Frontend(directory=frontend_dir, html=True), name="frontend")
    else:
        @app.get("/{path:path}")
        def not_built(path: str):
            return PlainTextResponse(NOT_BUILT, status_code=503)
    return app
