"""The goal and lead routes of the web API: goal list, start form, run detail, approvals, leads.

The web holds no goal logic. Everything is read and changed through
`GoalRunner` (runs, steps, approvals, output, files, stop, redeliver) and
the lead book (`goals/leadbook.py`), always with `client=` the account's own
client name (`user<id>`). The runner and the lead book answer another
client's run, approval or lead exactly like a missing one, and so does every
route here: 404 "No such run." / "No such lead.", whatever the id.

Rules this module adds on top of the runner's:
- every route needs the session, and every POST the session's CSRF token
  (both in `require_user`, app.py), and the app's same-origin middleware
  refuses a POST from another site;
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

The answers carry values as stored, never markup. The frontend decides how
they are shown (frontend/src/lib/text.ts).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Path, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field, model_validator

from marketing.core.profile import profile_for_client
from marketing.core.store import Approval, Run, UnfinishedRunExists
from marketing.core.workspace import RunLocked, Workspace
from marketing.goals import leadbook
from marketing.goals.gate import OPEN_STATUSES, ApprovalError, DeliveryRefused, max_budget_usd
from marketing.goals.items import StartRefused
from marketing.goals.runner import GoalRunner
from marketing.goals.spec import GoalSpec
from marketing.web import jobs as agent_jobs
from marketing.web.goal_forms import direction, form_fields, initial_values, read_inputs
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


RowId = Annotated[int, Path(ge=0, lt=2**63)]  # SQLite takes no larger number, and raises on one


class Body(BaseModel):
    """What a request sends. JSON can carry half of a surrogate pair (`"\\ud800"`),
    which neither the database nor a hash accepts: refused here, as unreadable."""

    @model_validator(mode="after")
    def _is_text(self) -> Body:
        json.dumps(self.model_dump(), ensure_ascii=False).encode()
        return self


class NewGoalRun(Body):
    inputs: dict[str, Any] = Field(default_factory=dict)


class ApprovalAnswer(Body):
    action: str = ""
    items: list[str] = Field(default_factory=list)


class LeadChange(Body):
    key: str = ""
    status: str = ""


def approval_json(approval: Approval) -> dict[str, Any]:
    """An approval as the owner reads it: the question, the items with their text, and every other detail."""
    payload = approval.payload
    items = [{"key": item.get("key", ""), "channel": item.get("channel", ""),
              "payload": item.get("payload") or {}, "text": item.get("text", "")}
             for item in payload.get("items") or []]
    details = {name: value for name, value in payload.items() if name not in ("question", "summary", "items")}
    return {"id": approval.id, "kind": approval.kind, "point": approval.point, "status": approval.status,
            "question": payload.get("question", ""), "summary": payload.get("summary", ""),
            "items": items, "details": details, "decision": approval.decision}


def add_goal_routes(app: FastAPI, *, runner: GoalRunner, require_user: Callable[[Request], Any],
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

    # ---- the list of goals ------------------------------------------------------------------

    @app.get("/api/goals")
    def goals_list(request: Request) -> dict[str, Any]:
        session, client, _ = account(request)
        registry = runner.registry
        titles = {spec.key: spec.title for spec in registry.all()}
        return {
            "ready": [{"key": spec.key, "title": spec.title, "description": spec.description,
                       "requires": spec.requires} for spec in registry.ready()],
            "soon": [{"key": spec.key, "title": spec.title, "description": spec.description}
                     for spec in registry.all() if spec.status == "spec_only"],
            "runs": [{"id": run.id, "goal": run.goal, "title": titles.get(run.goal, run.goal),
                      "status": run.status, "status_words": STATUS_WORDS.get(run.status, run.status),
                      "cost_usd": run.cost_usd, "created_at": run.created_at}
                     for run in store.list_runs(client=client, limit=RUNS_LISTED)],
            "runs_left": runs_left(session["user_id"]),
        }

    # ---- start ---------------------------------------------------------------------------------

    @app.get("/api/goals/{key}")
    def goal_form(request: Request, key: str) -> dict[str, Any]:
        session, _, _ = account(request)
        spec = spec_of(key)
        if spec is None:
            raise HTTPException(404, "No such goal.")
        fields = form_fields(spec.inputs) if spec.status == "ready" else []
        return {"key": spec.key, "title": spec.title, "description": spec.description,
                "ready": spec.status == "ready", "fields": [asdict(field) for field in fields],
                "values": initial_values(fields), "runs_left": runs_left(session["user_id"])}

    @app.post("/api/goals/{key}")
    async def goal_start(request: Request, key: str, body: NewGoalRun) -> Response:
        session, client, workspace = account(request)
        spec = spec_of(key)
        if spec is None:
            raise HTTPException(404, "No such goal.")

        def refuse(code: int, message: str, **extra: Any) -> Response:
            return JSONResponse({"detail": message, **extra}, status_code=code)

        if spec.status != "ready":
            try:
                runner.start(client, key, {})  # the runner's own refusal, before anything else is read
            except StartRefused as exc:
                return refuse(400, str(exc))
            raise HTTPException(500, "A goal that is not ready was started.")  # start never allows it
        inputs = read_inputs(form_fields(spec.inputs), body.inputs)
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
                               "stop one of them first: they are listed on the Goals page.")
        code, message = segment_refusal(request, user_id, client, min(spec.budget_usd, max_budget_usd()))
        if code:
            return refuse(code, message)
        try:
            run = runner.start(client, key, inputs)
        except StartRefused as exc:
            profile = profile_for_client(store, workspace)
            text = str(exc)
            if profile.message and text == profile.message:  # it names a terminal command
                text = f"Your business answers are incomplete. Still needed: {', '.join(profile.missing)}."
            return refuse(400, text, needs_profile=bool(profile.missing))
        except OverflowError:  # a run number no database row can have
            return refuse(400, "A number in the form is too large.")
        except UnfinishedRunExists as exc:
            return refuse(409, f"You already have an unfinished {spec.title} run. Continue it or stop it "
                               "before you start another.", existing=exc.existing_id)
        goal_jobs(request).start(run.id, client)
        return JSONResponse({"id": run.id})

    # ---- one run -------------------------------------------------------------------------------

    @app.get("/api/goal-runs/{run_id}")
    def goal_run(request: Request, run_id: RowId) -> dict[str, Any]:
        _, client, workspace = account(request)
        jobs = goal_jobs(request)
        executing = jobs.executing(run_id)  # before the row: "not executing" then comes with the final status
        run = run_of(run_id, client)
        spec = spec_of(run.goal)
        approvals = runner.approvals(run_id, client=client)
        pending = runner.pending_approvals(run_id, client=client)
        output = runner.output(run_id, client=client) or {}
        records = output.get("records") or []
        if spec is not None:
            columns = list(spec.item.model.model_fields)
        else:
            columns = sorted({name for record in records for name in (record.get("data") or {})})
        paths = runner.export_paths(run_id, client=client)
        redelivery = None
        if spec is not None and spec.deliver is not None and not executing:
            try:
                redelivery = runner.redeliverable(run_id, client=client)
            except Exception:  # a preview must never break the page; the button is then not shown
                redelivery = None
        lang, text_dir = output_dir(workspace)
        return {
            "id": run.id, "goal": run.goal, "title": spec.title if spec is not None else run.goal,
            "status": run.status, "status_words": STATUS_WORDS.get(run.status, run.status),
            "reason": run.reason,
            "reason_words": REASON_WORDS.get(run.reason, run.reason) if run.reason else "",
            "error": run.error, "note": jobs.notes.get(run_id, ""), "executing": executing,
            "created_at": run.created_at, "cost_usd": run.cost_usd, "budget_usd": run.budget_usd,
            "steps": run.steps, "max_steps": run.max_steps,
            "pending": [approval_json(a) for a in pending],
            "answered": [approval_json(a) for a in approvals if a.status != "pending"],
            "columns": columns,
            "records": [{"key": r.get("key", ""), "status": r.get("status", ""), "data": r.get("data") or {}}
                        for r in records],
            "unmet": (run.report or {}).get("unmet") or [],
            "downloads": [name for name, which in DOWNLOADS.items() if paths[which].is_file()],
            "dry_runs": [path.name for path in runner.dry_run_files(run_id, client=client)],
            "delivery": [{"key": o.key, "channel": o.channel, "status": o.status, "reason": o.reason}
                         for o in runner.delivery_outcomes(run_id, client=client)],
            "log": [{"seq": s.seq, "agent": s.agent, "kind": s.kind, "name": s.name, "summary": s.summary,
                     "args": s.args, "cost_usd": s.cost_usd} for s in runner.steps(run_id, client=client)],
            "can_resume": not executing and (run.status in ("queued", "interrupted", "failed")
                                             or (run.status == "waiting_approval" and not pending)),
            "can_stop": run.status in OPEN_STATUSES,
            "can_redeliver": redelivery is not None and redelivery.possible,
            "lang": lang, "dir": text_dir,
        }

    @app.post("/api/goal-runs/{run_id}/approvals/{approval_id}")
    def goal_answer(request: Request, run_id: RowId, approval_id: RowId,
                    body: ApprovalAnswer) -> dict[str, Any]:
        _, client, _ = account(request)
        run_of(run_id, client)
        if approval_id not in {a.id for a in runner.approvals(run_id, client=client)}:
            raise HTTPException(404, "No such approval.")
        # Named exactly: anything that is not one of the three must not count as a refusal.
        if body.action not in ("approve", "approve_selected", "reject"):
            raise HTTPException(400, "Approve or reject this question.")
        items = body.items if body.action == "approve_selected" else None
        reply = "reject" if body.action == "reject" else "approve"
        try:
            # Records the answer only; the owner continues the run with Resume.
            runner.answer(approval_id, reply, client=client, items=items)
        except ApprovalError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"ok": True}

    @app.post("/api/goal-runs/{run_id}/resume")
    async def goal_resume(request: Request, run_id: RowId) -> dict[str, Any]:
        session, client, _ = account(request)
        run = run_of(run_id, client)
        jobs = goal_jobs(request)
        pending = runner.pending_approvals(run_id, client=client)
        if jobs.executing(run_id):
            return {"ok": True}
        if run.status not in ("queued", "interrupted", "failed", "waiting_approval") or pending:
            raise HTTPException(409, f"Answer the open question{'s' if len(pending) > 1 else ''} first."
                                if pending else
                                f"This run is {STATUS_WORDS.get(run.status, run.status).lower()}; "
                                "it cannot be continued.")
        code, message = segment_refusal(request, session["user_id"], client,
                                        max(0.0, run.budget_usd - run.cost_usd))
        if code:
            raise HTTPException(code, message)
        try:
            jobs.start(run_id, client)
        except GoalRefused as exc:
            raise HTTPException(409, str(exc)) from None
        return {"ok": True}

    @app.post("/api/goal-runs/{run_id}/stop")
    def goal_stop(request: Request, run_id: RowId) -> dict[str, Any]:
        _, client, _ = account(request)
        run_of(run_id, client)
        # Written to the run row; an executing segment sees it before its next model call.
        runner.stop(run_id, client=client)
        return {"ok": True}

    @app.post("/api/goal-runs/{run_id}/redeliver")
    def goal_redeliver(request: Request, run_id: RowId) -> dict[str, Any]:
        _, client, _ = account(request)
        run_of(run_id, client)
        if goal_jobs(request).executing(run_id):
            return {"ok": True}
        try:
            runner.redeliver(run_id, client=client)
        except DeliveryRefused as exc:
            raise HTTPException(409, str(exc)) from None
        except RunLocked:
            raise HTTPException(409, "This goal is running for your account right now; "
                                     "try again when it has finished.") from None
        return {"ok": True}

    # ---- files --------------------------------------------------------------------------------

    @app.get("/api/goal-runs/{run_id}/files/{name}")
    def goal_file(request: Request, run_id: RowId, name: str) -> Response:
        _, client, _ = account(request)
        run_of(run_id, client)
        which = DOWNLOADS.get(name)
        if which is None:
            raise HTTPException(404, "No such file.")
        path = runner.export_paths(run_id, client=client)[which]
        if not path.is_file():
            raise HTTPException(404, "No such file.")
        return FileResponse(path, filename=name, media_type=MEDIA_TYPES[name])

    @app.get("/api/goal-runs/{run_id}/outbox/{name}")
    def goal_outbox_file(request: Request, run_id: RowId, name: str) -> Response:
        _, client, _ = account(request)
        run_of(run_id, client)
        files = {path.name: path for path in runner.dry_run_files(run_id, client=client)}
        if name not in files:
            raise HTTPException(404, "No such file.")
        return FileResponse(files[name], filename=name, media_type="application/json")

    # ---- leads --------------------------------------------------------------------------------

    @app.get("/api/leads")
    def leads_list(request: Request) -> dict[str, Any]:
        _, client, workspace = account(request)
        lang, text_dir = output_dir(workspace)
        return {"leads": [asdict(lead) for lead in leadbook.list_leads(store, client)],
                "statuses": list(leadbook.OWNER_STATUSES), "lang": lang, "dir": text_dir}

    @app.post("/api/leads/status")
    def lead_status(request: Request, body: LeadChange) -> dict[str, Any]:
        _, client, _ = account(request)
        try:
            leadbook.set_lead_status(store, client, body.key, body.status)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except LookupError:
            raise HTTPException(404, "No such lead.") from None
        return {"ok": True}

    @app.post("/api/leads/delete")
    def lead_delete(request: Request, body: LeadChange) -> dict[str, Any]:
        _, client, _ = account(request)
        try:
            leadbook.delete_lead(store, client, body.key)
        except LookupError:
            raise HTTPException(404, "No such lead.") from None
        return {"ok": True}
