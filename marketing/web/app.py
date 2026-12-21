"""The web app: accounts, the client intake, agent runs with live progress, reports.

    python -m marketing.web          # http://127.0.0.1:8000  (see __main__.py)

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

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from marketing.core import intake, profile, registry
from marketing.core.limits import MAX_USD_PER_REQUEST
from marketing.core.store import Store
from marketing.core.workspace import read_brand
from marketing.goals.runner import GoalRunner
from marketing.web import auth, goal_forms
from marketing.web import jobs as agent_jobs
from marketing.web.db import DB_PATH, Database
from marketing.web.goal_jobs import SEGMENT_MINUTES, GoalJobs
from marketing.web.goal_routes import BUSY, add_goal_routes
from marketing.web.jobs import JobManager, RunRefused, client_for, list_outputs, output_path

SESSION_COOKIE = "mk_session"
SESSION_DAYS = 14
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

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
TEMPLATES.env.filters["ltr"] = goal_forms.ltr
TEMPLATES.env.globals["is_web_url"] = goal_forms.is_web_url
AGENT_LABELS = {"research": "Market research", "content": "Content"}


def create_app(*, db_path: Path = DB_PATH, clients_dir: Path | None = None,
               manager_options: dict | None = None, goal_options: dict | None = None,
               goal_segment_minutes: float = SEGMENT_MINUTES) -> FastAPI:
    """The app. `manager_options` go to the agent runs' JobManager; `goal_options`
    to the GoalRunner (registry, model_factory, tool_wrapper, services,
    extra_tools: how a test hands it a scripted model and fake providers)."""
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
    async def same_origin_posts(request: Request, call_next):
        """Refuse a POST sent from another site, including the login and sign-up
        forms (login CSRF: logging a victim into the attacker's account). Browsers
        send Origin on every POST. Behind a proxy, pass the Host header through
        (nginx: proxy_set_header Host $host)."""
        origin = request.headers.get("origin")
        if (request.method == "POST" and origin
                and urlsplit(origin).netloc != request.headers.get("host", "")):
            return HTMLResponse("Cross-site request refused.", status_code=403)
        return await call_next(request)

    # ---- helpers -----------------------------------------------------------

    def current(request: Request):
        token = request.cookies.get(SESSION_COOKIE)
        return db.session(auth.token_hash(token)) if token else None

    def client_ip(request: Request) -> str:
        # Behind a proxy, run uvicorn with --proxy-headers so this is the real client.
        return request.client.host if request.client else "?"

    def require_user(request: Request):
        session = current(request)
        if session is None:
            raise HTTPException(303, headers={"Location": "/login"})
        return session

    def check_csrf(session, token: str) -> None:
        if not auth.same_token(session["csrf"], token):
            raise HTTPException(403, "The form expired. Go back, reload the page and try again.")

    def page(request: Request, name: str, session=None, status_code: int = 200, **ctx):
        return TEMPLATES.TemplateResponse(request, name, {
            "user": session, "csrf": session["csrf"] if session else "", **ctx},
            status_code=status_code)

    def log_in(user_id: int, to: str = "/app") -> RedirectResponse:
        token, csrf = auth.new_token(), auth.new_token()
        db.add_session(auth.token_hash(token), user_id, csrf, SESSION_DAYS * 86400)
        response = RedirectResponse(to, status_code=303)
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

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return RedirectResponse("/app" if current(request) else "/login", status_code=303)

    @app.get("/signup", response_class=HTMLResponse)
    def signup_form(request: Request):
        return page(request, "signup.html", needs_code=bool(SIGNUP_CODE))

    @app.post("/signup", response_class=HTMLResponse)
    def signup(request: Request, email: str = Form(""), password: str = Form(""),
               code: str = Form("")):
        ip = client_ip(request)
        problem = auth.signup_problem(email, password)
        if not problem and SIGNUP_CODE and not auth.same_token(code.strip(), SIGNUP_CODE):
            problem = "That invite code is not valid."
        if not problem and ip_signups.blocked(ip):
            return page(request, "signup.html", needs_code=bool(SIGNUP_CODE), status_code=429,
                        error="Too many new accounts from this network today. Try tomorrow.")
        if not problem:
            try:
                user_id = db.add_user(auth.normal_email(email), auth.hash_password(password))
                ip_signups.hit(ip)
            except sqlite3.IntegrityError:
                problem = "An account with that email already exists. Log in instead."
        if problem:
            return page(request, "signup.html", needs_code=bool(SIGNUP_CODE), error=problem,
                        email=email, status_code=400)
        return log_in(user_id, "/intake")

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        return page(request, "login.html")

    @app.post("/login", response_class=HTMLResponse)
    def login(request: Request, email: str = Form(""), password: str = Form("")):
        key, ip = auth.normal_email(email), client_ip(request)
        if (len(key) > auth.MAX_EMAIL or len(password) > 200 or ip_logins.blocked(ip)
                or ip_failures.blocked(ip) or email_failures.blocked(key)):
            return page(request, "login.html", email=email[:auth.MAX_EMAIL], status_code=429,
                        error="Too many attempts. Try again in 15 minutes.")
        ip_logins.hit(ip)
        user = db.user_by_email(key)
        if not auth.check_login(password, user["pw_hash"] if user else None):
            email_failures.hit(key)
            ip_failures.hit(ip)
            return page(request, "login.html", email=email, status_code=400,
                        error="Wrong email or password.")
        email_failures.clear(key)
        return log_in(user["id"])

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form("")):
        session = require_user(request)
        check_csrf(session, csrf)
        db.delete_session(session["token"])  # the row's token is already the hash
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE)
        return response

    # ---- dashboard and intake ------------------------------------------------

    @app.get("/app", response_class=HTMLResponse)
    def dashboard(request: Request):
        session = require_user(request)
        ws = request.app.state.jobs.workspace(session["user_id"])
        return page(request, "dashboard.html", session, has_brand=bool(read_brand(ws.root).strip()),
                    runs=db.runs_for(session["user_id"]), runs_left=runs_left(session["user_id"]),
                    agents=AGENT_LABELS, files=list_outputs(ws))

    @app.get("/intake", response_class=HTMLResponse)
    def intake_form(request: Request):
        session = require_user(request)
        ws = request.app.state.jobs.workspace(session["user_id"])
        # Pre-filled from this account's own stored answers (its workspace name is the key).
        stored = store.get_profile(ws.client)
        missing = (profile.missing_fields(profile.BusinessProfile.model_validate(stored.profile))
                   if stored else [])
        return page(request, "intake.html", session, questions=intake.QUESTIONS,
                    sections=intake.SECTIONS, given=stored.answers if stored else None,
                    missing=missing)

    @app.post("/intake")
    async def intake_save(request: Request):
        session = require_user(request)
        form = await request.form()
        check_csrf(session, str(form.get("csrf", "")))
        given = {q.key: str(form.get(q.key, ""))[:2000] for q in intake.QUESTIONS}
        # The same rules as the terminal intake: unasked questions are dropped.
        answers = intake.ask_all(lambda q: given.get(q.key, "") or ("-" if q.required else ""))
        missing = [q.text for q in intake.QUESTIONS if q.required and q.applies(answers)
                   and not given.get(q.key, "").strip()]
        if missing:
            return page(request, "intake.html", session, questions=intake.QUESTIONS,
                        sections=intake.SECTIONS, given=given, status_code=400,
                        error="Please answer the required questions: " + " / ".join(missing))
        ws = request.app.state.jobs.workspace(session["user_id"])
        # Answers and profile into the store, brand.md regenerated from the same answers.
        profile.save_profile(store, ws, answers, title=session["email"])
        return RedirectResponse("/app", status_code=303)

    # ---- runs ----------------------------------------------------------------

    @app.post("/runs")
    async def start_run(request: Request, agent: str = Form(""), message: str = Form(""),
                  csrf: str = Form("")):
        session = require_user(request)
        check_csrf(session, csrf)
        message = message.strip()[:MAX_MESSAGE]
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
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    def run_or_404(session, run_id: int):
        run = db.run(run_id, session["user_id"])
        if run is None:
            raise HTTPException(404, "No such run.")
        return run

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: int):
        session = require_user(request)
        return page(request, "run.html", session, run=run_or_404(session, run_id),
                    agents=AGENT_LABELS)

    @app.get("/runs/{run_id}/status")
    def run_status(request: Request, run_id: int):
        session = require_user(request)
        run = run_or_404(session, run_id)
        job = request.app.state.jobs.get(run_id, session["user_id"])
        ws = request.app.state.jobs.workspace(session["user_id"])
        return JSONResponse({
            "status": job.status if job else run["status"],
            "log": list(job.log) if job else [],
            "question": job.question if job else None,
            "reply": run["reply"], "error": run["error"],
            "cost": round(job.tracker.total_cost(), 4) if job else run["cost"],
            "files": list_outputs(ws),
        })

    @app.post("/runs/{run_id}/answer")
    async def run_answer(request: Request, run_id: int, answer: str = Form(""), csrf: str = Form("")):
        session = require_user(request)
        check_csrf(session, csrf)
        run_or_404(session, run_id)
        if not request.app.state.jobs.answer(run_id, session["user_id"],
                                             answer.strip()[:MAX_MESSAGE] or "done"):
            raise HTTPException(409, "This run is not waiting for an answer.")
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.post("/runs/{run_id}/retry")
    async def run_retry(request: Request, run_id: int, csrf: str = Form("")):
        session = require_user(request)
        check_csrf(session, csrf)
        run_or_404(session, run_id)
        if request.app.state.goal_jobs.busy(client_for(session["user_id"])):
            raise HTTPException(429, BUSY)
        try:
            ok = request.app.state.jobs.retry(run_id, session["user_id"])
        except RunRefused as exc:
            raise HTTPException(429, str(exc)) from None
        if not ok:
            raise HTTPException(409, "Only a failed run from this server session can be retried.")
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.post("/runs/{run_id}/stop")
    async def run_stop(request: Request, run_id: int, csrf: str = Form("")):
        session = require_user(request)
        check_csrf(session, csrf)
        run_or_404(session, run_id)
        request.app.state.jobs.stop(run_id, session["user_id"])
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    # ---- reports -------------------------------------------------------------

    def user_file(request: Request, session, path: str) -> Path:
        ws = request.app.state.jobs.workspace(session["user_id"])
        found = output_path(ws, path)
        if found is None:
            raise HTTPException(404, "No such file.")
        return found

    @app.get("/files/view", response_class=HTMLResponse)
    def file_view(request: Request, path: str):
        session = require_user(request)
        found = user_file(request, session, path)
        text = found.read_text(encoding="utf-8", errors="replace")
        return page(request, "file.html", session, path=path, text=text)

    @app.get("/files/download")
    def file_download(request: Request, path: str):
        session = require_user(request)
        found = user_file(request, session, path)
        return FileResponse(found, filename=found.name, media_type="application/octet-stream")

    add_goal_routes(app, runner=goal_runner, require_user=require_user, check_csrf=check_csrf,
                    page=page, runs_left=runs_left, over_daily_cap=over_daily_cap)
    return app
