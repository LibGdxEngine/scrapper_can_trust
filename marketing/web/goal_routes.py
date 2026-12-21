"""The goal pages of the web app: goal cards, the start form, the run page, the leads page.

The web holds no goal logic. Everything is read and changed through
`GoalRunner` (runs, steps, approvals, output, files, stop, redeliver) and
the lead book (`goals/leadbook.py`), always with `client=` the account's own
client name (`user<id>`). The runner and the lead book answer another
client's run, approval or lead exactly like a missing one, and so does every
route here: 404 "No such run." / "No such lead.", whatever the id.

Rules this module adds on top of the runner's:
- every route needs the session; every POST carries the session's CSRF token
  (the same check as the existing forms), and the app's same-origin
  middleware refuses a POST from another site;
- a goal run counts toward the account's daily run limit and the service's
  daily spend cap like an agent run; while a segment is executing it is the
  account's one active run, while parked or interrupted it is not; an
  account holds at most MAX_UNFINISHED open goal runs (every run it can still
  continue, `gate.OPEN_STATUSES`: a failed run counts, since it can be resumed);
- answering an approval records the answer and nothing else; Resume starts
  the next segment (see goal_jobs.py);
- downloads are served only from the run's export folder, by the fixed
  names the runner returns (`export_paths`, `dry_run_files`); no part of a
  path ever comes from the request.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from marketing.core.profile import profile_for_client
from marketing.core.store import Run, UnfinishedRunExists
from marketing.core.workspace import RunLocked, Workspace
from marketing.goals import leadbook
from marketing.goals.gate import OPEN_STATUSES, ApprovalError, DeliveryRefused, max_budget_usd
from marketing.goals.items import StartRefused
from marketing.goals.runner import GoalRunner
from marketing.goals.spec import GoalSpec
from marketing.web import jobs as agent_jobs
from marketing.web.goal_forms import args_text, cell, direction, form_fields, initial_values, parse_form
from marketing.web.goal_jobs import GoalJobs, GoalRefused
from marketing.web.jobs import ACTIVE, client_for

MAX_UNFINISHED = 5       # open goal runs one account may hold (parked, interrupted and failed included)
RUNS_LISTED = 30
DOWNLOADS = {"output.csv": "csv", "output.json": "json", "output.md": "markdown"}
MEDIA_TYPES = {"output.csv": "text/csv; charset=utf-8", "output.json": "application/json",
               "output.md": "text/markdown; charset=utf-8"}

STATUS_WORDS = {
    "queued": "Waiting to start",
    "running": "Working",
    "waiting_approval": "Waiting for your answer",
    "interrupted": "Interrupted: press Resume to continue",
    "done": "Done",
    "not_done": "Finished, but not complete",
    "failed": "Failed",
    "stopped": "Stopped",
    "stale": "Outdated: the goal changed after this run started",
}
REASON_WORDS = {
    "criteria": "the done checks were not all met",
    "step_limit": "the run reached its step limit",
    "budget": "the run reached its budget and the extra budget was not approved",
    "budget_cap": "the run reached the highest budget allowed",
    "point_refused": "a question before the run was refused",
    "outage": "the web tools failed several times in a row",
    "spec_changed": "the goal's definition changed after the run started",
    "stopped": "stopped by you",
}
BUSY = ("You already have a run in progress. Wait for it to finish, or stop it, "
        "before you start another.")


def add_goal_routes(app: FastAPI, *, runner: GoalRunner, require_user: Callable[[Request], Any],
                    check_csrf: Callable[[Any, str], None], page: Callable[..., Response],
                    runs_left: Callable[[int], int], over_daily_cap: Callable[[float], bool]) -> None:
    """Add the goal and lead routes to the app.

    The goal job manager is `app.state.goal_jobs` (created in the app's
    lifespan, because it needs the running event loop's semaphore).
    `over_daily_cap(extra)` says whether the service's daily spend cap would
    be passed if `extra` more dollars were committed now.
    """
    store = runner.store

    def goal_jobs(request: Request) -> GoalJobs:
        jobs: GoalJobs = request.app.state.goal_jobs
        return jobs

    def account(request: Request) -> tuple[Any, str, Workspace]:
        session = require_user(request)
        workspace: Workspace = request.app.state.jobs.workspace(session["user_id"])
        return session, client_for(session["user_id"]), workspace

    def spec_of(key: str) -> GoalSpec | None:
        try:
            return runner.registry.get(key)
        except KeyError:
            return None

    def run_of(run_id: int, client: str) -> Run:
        try:
            return runner.run(run_id, client=client)
        except LookupError:
            raise HTTPException(404, "No such run.") from None

    def output_dir(workspace: Workspace) -> tuple[str, str]:
        """(lang, dir) of the account's output: the profile's language."""
        language = profile_for_client(store, workspace).profile.language or "en"
        return language, direction(language)

    def busy(request: Request, user_id: int, client: str) -> bool:
        """The account's one active run: an agent run going, or a goal segment executing."""
        agents = request.app.state.jobs
        return (any(job.user_id == user_id and job.status in ACTIVE for job in agents.jobs.values())
                or goal_jobs(request).busy(client))

    def segment_refusal(request: Request, user_id: int, client: str, extra_usd: float) -> tuple[int, str]:
        """(status code, message) when a segment cannot start now, else (0, "")."""
        if busy(request, user_id, client):
            return 429, BUSY
        # Read from the module at call time, like JobManager.start does.
        if request.app.state.jobs.active_count() + goal_jobs(request).count() >= agent_jobs.MAX_ACTIVE_RUNS:
            return 429, "The service is busy right now. Please try again in a few minutes."
        if over_daily_cap(extra_usd):
            return 503, "The service has reached its daily capacity. Please try again later."
        return 0, ""

    # ---- goal cards ---------------------------------------------------------------------------

    @app.get("/goals")
    def goals_page(request: Request) -> Response:
        session, client, _ = account(request)
        registry = runner.registry
        titles = {spec.key: spec.title for spec in registry.all()}
        runs = store.list_runs(client=client, limit=RUNS_LISTED)
        return page(request, "goals.html", session, ready=registry.ready(),
                    soon=[spec for spec in registry.all() if spec.status == "spec_only"],
                    runs=runs, titles=titles, words=STATUS_WORDS, runs_left=runs_left(session["user_id"]))

    # ---- start ---------------------------------------------------------------------------------

    def form_page(request: Request, session: Any, spec: GoalSpec, values: dict[str, Any] | None = None, *,
                  status_code: int = 200, error: str = "", intake_link: bool = False,
                  existing: int | None = None) -> Response:
        fields = form_fields(spec.inputs) if spec.status == "ready" else []
        return page(request, "goal_form.html", session, status_code=status_code, spec=spec, fields=fields,
                    values=values if values is not None else initial_values(fields), error=error,
                    intake_link=intake_link, existing=existing,
                    runs_left=runs_left(session["user_id"]))

    @app.get("/goals/{key}")
    def goal_form(request: Request, key: str) -> Response:
        session, _, _ = account(request)
        spec = spec_of(key)
        if spec is None:
            raise HTTPException(404, "No such goal.")
        return form_page(request, session, spec)

    @app.post("/goals/{key}")
    async def goal_start(request: Request, key: str) -> Response:
        session, client, workspace = account(request)
        form = await request.form()
        check_csrf(session, str(form.get("csrf", "")))
        spec = spec_of(key)
        if spec is None:
            raise HTTPException(404, "No such goal.")
        if spec.status != "ready":
            try:
                runner.start(client, key, {})  # the runner's own refusal, before anything else is read
            except StartRefused as exc:
                return form_page(request, session, spec, status_code=400, error=str(exc))
            raise HTTPException(500, "A goal that is not ready was started.")  # start never allows it
        fields = form_fields(spec.inputs)
        inputs, shown = parse_form(fields, form)

        def refuse(code: int, message: str, **extra: Any) -> Response:
            return form_page(request, session, spec, shown, status_code=code, error=message, **extra)

        user_id = session["user_id"]
        if runs_left(user_id) <= 0:
            return refuse(429, "You have used today's runs (goal runs and agent runs count together). "
                               "Please try again later.")
        # Every run the owner can still continue counts, a failed one too:
        # otherwise failed runs pile up while new ones keep being opened.
        open_runs = store.list_runs(client=client, statuses=OPEN_STATUSES)
        if len(open_runs) >= MAX_UNFINISHED:
            return refuse(429, f"You have {len(open_runs)} goal runs that are not finished (waiting, "
                               f"interrupted or failed); at most {MAX_UNFINISHED} are allowed. Finish or "
                               "stop one of them first: they are listed on the Goals page (/goals).")
        code, message = segment_refusal(request, user_id, client, min(spec.budget_usd, max_budget_usd()))
        if code:
            return refuse(code, message)
        try:
            run = runner.start(client, key, inputs)
        except StartRefused as exc:
            missing = bool(profile_for_client(store, workspace).missing)
            return refuse(400, str(exc), intake_link=missing)
        except UnfinishedRunExists as exc:
            return refuse(409, f"You already have an unfinished {spec.title} run. Continue it or stop it "
                               "before you start another.", existing=exc.existing_id)
        goal_jobs(request).start(run.id, client)
        return RedirectResponse(f"/goals/runs/{run.id}", status_code=303)

    # ---- the run page -------------------------------------------------------------------------

    def run_page(request: Request, session: Any, client: str, workspace: Workspace, run_id: int, *,
                 error: str = "", status_code: int = 200) -> Response:
        run = run_of(run_id, client)
        spec = spec_of(run.goal)
        jobs = goal_jobs(request)
        executing = jobs.executing(run_id)
        pending = runner.pending_approvals(run_id, client=client)
        output = runner.output(run_id, client=client) or {}
        records = output.get("records") or []
        if spec is not None:
            columns = list(spec.item.model.model_fields)
        else:
            columns = sorted({name for record in records for name in (record.get("data") or {})})
        paths = runner.export_paths(run_id, client=client)
        downloads = [name for name, which in DOWNLOADS.items() if paths[which].is_file()]
        redelivery = None
        if spec is not None and spec.deliver is not None and not executing:
            try:
                redelivery = runner.redeliverable(run_id, client=client)
            except Exception:  # a preview must never break the page; the button is then not shown
                redelivery = None
        lang, text_dir = output_dir(workspace)
        return page(
            request, "goal_run.html", session, status_code=status_code, error=error, run=run,
            title=spec.title if spec is not None else run.goal, executing=executing,
            note=jobs.notes.get(run_id, ""),
            status_words=STATUS_WORDS.get(run.status, run.status),
            reason_words=REASON_WORDS.get(run.reason, run.reason) if run.reason else "",
            steps=runner.steps(run_id, client=client),
            approvals=[a for a in runner.approvals(run_id, client=client) if a.status != "pending"],
            pending=pending, records=records, columns=columns, report=run.report or {},
            downloads=downloads, dry_runs=[path.name for path in runner.dry_run_files(run_id, client=client)],
            outcomes=runner.delivery_outcomes(run_id, client=client),
            can_resume=not executing and (run.status in ("queued", "interrupted", "failed")
                                          or (run.status == "waiting_approval" and not pending)),
            can_stop=run.status in OPEN_STATUSES,
            can_redeliver=redelivery is not None and redelivery.possible,
            lang=lang, dir=text_dir, args_text=args_text, cell=cell)

    @app.get("/goals/runs/{run_id}")
    def goal_run(request: Request, run_id: int) -> Response:
        session, client, workspace = account(request)
        return run_page(request, session, client, workspace, run_id)

    @app.get("/goals/runs/{run_id}/status")
    def goal_run_status(request: Request, run_id: int) -> Response:
        _, client, _ = account(request)
        run = run_of(run_id, client)
        return JSONResponse({
            "status": run.status, "reason": run.reason, "error": run.error,
            "executing": goal_jobs(request).executing(run_id),
            "cost_usd": run.cost_usd, "steps": run.steps,
            "pending_approvals": [a.id for a in runner.pending_approvals(run_id, client=client)],
        })

    async def checked(request: Request, run_id: int) -> tuple[Any, str, Workspace, Any, Run]:
        """Session, client, workspace, form and run of a POST on a run: CSRF checked, the account's run."""
        session, client, workspace = account(request)
        form = await request.form()
        check_csrf(session, str(form.get("csrf", "")))
        return session, client, workspace, form, run_of(run_id, client)

    def back(run_id: int) -> Response:
        return RedirectResponse(f"/goals/runs/{run_id}", status_code=303)

    @app.post("/goals/runs/{run_id}/approvals/{approval_id}")
    async def goal_answer(request: Request, run_id: int, approval_id: int) -> Response:
        session, client, workspace, form, _ = await checked(request, run_id)
        if approval_id not in {a.id for a in runner.approvals(run_id, client=client)}:
            raise HTTPException(404, "No such approval.")
        action = str(form.get("action", ""))
        items: list[str] | None = None
        if action == "approve_selected":
            items = [str(key) for key in form.getlist("items")]
        reply = "approve" if action in ("approve", "approve_selected") else "reject"
        try:
            # Records the answer only; the owner continues the run with Resume.
            runner.answer(approval_id, reply, client=client, items=items)
        except ApprovalError as exc:
            return run_page(request, session, client, workspace, run_id, error=str(exc), status_code=400)
        return back(run_id)

    @app.post("/goals/runs/{run_id}/resume")
    async def goal_resume(request: Request, run_id: int) -> Response:
        session, client, workspace, _, run = await checked(request, run_id)
        jobs = goal_jobs(request)
        pending = runner.pending_approvals(run_id, client=client)
        if jobs.executing(run_id):
            return back(run_id)
        if run.status not in ("queued", "interrupted", "failed", "waiting_approval") or pending:
            message = (f"Answer the open question{'s' if len(pending) > 1 else ''} first." if pending
                       else f"This run is {STATUS_WORDS.get(run.status, run.status).lower()}; "
                            "it cannot be continued.")
            return run_page(request, session, client, workspace, run_id, error=message, status_code=409)
        code, message = segment_refusal(request, session["user_id"], client,
                                        max(0.0, run.budget_usd - run.cost_usd))
        if code:
            return run_page(request, session, client, workspace, run_id, error=message, status_code=code)
        try:
            jobs.start(run_id, client)
        except GoalRefused as exc:
            return run_page(request, session, client, workspace, run_id, error=str(exc), status_code=409)
        return back(run_id)

    @app.post("/goals/runs/{run_id}/stop")
    async def goal_stop(request: Request, run_id: int) -> Response:
        _, client, _, _, _ = await checked(request, run_id)
        # Written to the run row; an executing segment sees it before its next model call.
        runner.stop(run_id, client=client)
        return back(run_id)

    @app.post("/goals/runs/{run_id}/redeliver")
    async def goal_redeliver(request: Request, run_id: int) -> Response:
        session, client, workspace, _, _ = await checked(request, run_id)
        if goal_jobs(request).executing(run_id):
            return back(run_id)
        try:
            runner.redeliver(run_id, client=client)
        except (DeliveryRefused, RunLocked) as exc:
            message = str(exc) if isinstance(exc, DeliveryRefused) else (
                "This goal is running for your account right now; try again when it has finished.")
            return run_page(request, session, client, workspace, run_id, error=message, status_code=409)
        return back(run_id)

    # ---- files --------------------------------------------------------------------------------

    @app.get("/goals/runs/{run_id}/files/{name}")
    def goal_file(request: Request, run_id: int, name: str) -> Response:
        _, client, _ = account(request)
        run_of(run_id, client)
        which = DOWNLOADS.get(name)
        if which is None:
            raise HTTPException(404, "No such file.")
        path = runner.export_paths(run_id, client=client)[which]
        if not path.is_file():
            raise HTTPException(404, "No such file.")
        return FileResponse(path, filename=name, media_type=MEDIA_TYPES[name])

    @app.get("/goals/runs/{run_id}/outbox/{name}")
    def goal_outbox_file(request: Request, run_id: int, name: str) -> Response:
        _, client, _ = account(request)
        run_of(run_id, client)
        files = {path.name: path for path in runner.dry_run_files(run_id, client=client)}
        if name not in files:
            raise HTTPException(404, "No such file.")
        return FileResponse(files[name], filename=name, media_type="application/json")

    # ---- leads --------------------------------------------------------------------------------

    @app.get("/leads")
    def leads_page(request: Request) -> Response:
        session, client, workspace = account(request)
        lang, text_dir = output_dir(workspace)
        return page(request, "leads.html", session, leads=leadbook.list_leads(store, client),
                    statuses=leadbook.OWNER_STATUSES, lang=lang, dir=text_dir)

    @app.post("/leads/status")
    async def lead_status(request: Request) -> Response:
        session, client, _ = account(request)
        form = await request.form()
        check_csrf(session, str(form.get("csrf", "")))
        try:
            leadbook.set_lead_status(store, client, str(form.get("key", "")), str(form.get("status", "")))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except LookupError:
            raise HTTPException(404, "No such lead.") from None
        return RedirectResponse("/leads", status_code=303)

    @app.get("/leads/delete")
    def lead_delete_confirm(request: Request, key: str = "") -> Response:
        session, client, workspace = account(request)
        try:
            lead = leadbook.get_lead(store, client, key)
        except LookupError:
            raise HTTPException(404, "No such lead.") from None
        lang, text_dir = output_dir(workspace)
        return page(request, "lead_delete.html", session, lead=lead, lang=lang, dir=text_dir)

    @app.post("/leads/delete")
    async def lead_delete(request: Request) -> Response:
        session, client, _ = account(request)
        form = await request.form()
        check_csrf(session, str(form.get("csrf", "")))
        try:
            leadbook.delete_lead(store, client, str(form.get("key", "")))
        except LookupError:
            raise HTTPException(404, "No such lead.") from None
        return RedirectResponse("/leads", status_code=303)
