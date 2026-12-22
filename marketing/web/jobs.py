"""Background agent runs for the web app.

A run is one user request to one agent. It runs as an asyncio task in the
server process: progress lines go to an in-memory log the page polls, and an
ask_human question waits for the answer the user posts. Status and the final
reply are also stored in the database. Run the server with ONE worker process:
runs live in that process's memory.
"""

import asyncio
import contextlib
import logging
import os
import time
from collections import deque
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from marketing.core import registry
from marketing.core.models import make_model
from marketing.core.runner import answer_interrupts, archive_for_request, open_browser
from marketing.core.tracker import RunTracker
from marketing.core.workspace import RunLocked, Workspace

# Agents working at the same moment, whole server. A run waiting for the user's
# answer does not hold one.
MAX_PARALLEL_RUNS = int(os.getenv("MARKETING_WEB_MAX_PARALLEL_RUNS", "3"))
MAX_ACTIVE_RUNS = int(os.getenv("MARKETING_WEB_MAX_ACTIVE_RUNS", "12"))  # queued+running+waiting
MAX_RETRIES = 2  # per run
# Wall time of one attempt, queue time included.
MAX_RUN_MINUTES = float(os.getenv("MARKETING_WEB_MAX_RUN_MINUTES", "45"))
ANSWER_TIMEOUT_MINUTES = float(os.getenv("MARKETING_WEB_ANSWER_TIMEOUT_MINUTES", "30"))
# The browser needs a Chrome on the server; off by default (research then reads
# pages with tavily_extract). 1 = use it, headless if MARKETING_BROWSER_HEADLESS=1.
WEB_USE_BROWSER = os.getenv("MARKETING_WEB_USE_BROWSER", "0") == "1"
OUTPUT_FOLDERS = ("research", "content")  # what users may read and download
LOG_LINES = 400
ACTIVE = ("queued", "running", "waiting")
log = logging.getLogger("marketing.web")


class RunRefused(Exception):
    """A run cannot start now; the message is safe to show the user."""


def client_for(user_id: int) -> str:
    """The client folder name of a user: one workspace per account."""
    return f"user{int(user_id)}"


class WebTracker(RunTracker):
    """RunTracker that writes its step lines to the run's log instead of the terminal."""

    def __init__(self, log: deque):
        super().__init__()
        self.log = log

    def _log(self, agent: str, text: str) -> None:
        with self._lock:
            self.step += 1
            self.log.append(f"[{time.time() - self.started:6.1f}s] [{agent}] {text}")


class Job:
    def __init__(self, run_id: int, user_id: int, agent_name: str, message: str):
        self.run_id, self.user_id = run_id, user_id
        self.agent_name, self.message = agent_name, message
        self.status = "queued"
        self.log: deque[str] = deque(maxlen=LOG_LINES)
        self.tracker = WebTracker(self.log)
        self.checkpointer = InMemorySaver()  # kept, so "retry" continues where it failed
        self.started = False  # True once the request was archived and sent
        self.retries = 0
        self.question: str | None = None
        self._answer: asyncio.Future | None = None
        self.task: asyncio.Task | None = None

    async def ask(self, question: str, n: int, total: int) -> str:
        """answer_interrupts' ask: wait for the user to answer on the run page."""
        self.question = question if total == 1 else f"({n} of {total}) {question}"
        self._answer = asyncio.get_running_loop().create_future()
        self.status = "waiting"
        try:
            return await asyncio.wait_for(self._answer, ANSWER_TIMEOUT_MINUTES * 60)
        finally:
            self.question, self._answer = None, None
            self.status = "running"

    def give_answer(self, text: str) -> bool:
        if self._answer is None or self._answer.done():
            return False
        self._answer.set_result(text)
        return True


class JobManager:
    """Starts, tracks and resumes runs. One per server process."""

    def __init__(self, db, clients_dir: Path | None = None, *, load=registry.load,
                 model_factory=make_model, use_browser: bool = WEB_USE_BROWSER,
                 max_parallel: int = MAX_PARALLEL_RUNS):
        self.db, self.clients_dir = db, clients_dir
        self.load, self.model_factory, self.use_browser = load, model_factory, use_browser
        self.jobs: dict[int, Job] = {}
        self._slots = asyncio.Semaphore(max_parallel)

    def workspace(self, user_id: int) -> Workspace:
        return Workspace(client_for(user_id), clients_dir=self.clients_dir)

    def active_count(self) -> int:
        return sum(job.status in ACTIVE for job in self.jobs.values())

    def active_cost(self) -> float:
        """Spend so far of runs not finished yet (not in the database until they end)."""
        return sum(job.tracker.total_cost() for job in self.jobs.values()
                   if job.status in ACTIVE)

    def start(self, user_id: int, agent_name: str, message: str) -> int:
        """Start a run; RunRefused if this user already has one going or the server is full."""
        self.load(agent_name)  # KeyError for an unknown agent, before anything is stored
        if any(j.user_id == user_id and j.status in ACTIVE for j in self.jobs.values()):
            raise RunRefused("You already have a run in progress. Wait for it to finish, "
                             "or stop it, before you start another.")
        if self.active_count() >= MAX_ACTIVE_RUNS:
            raise RunRefused("The service is busy right now. Please try again in a few minutes.")
        run_id = self.db.add_run(user_id, agent_name, message)
        job = self.jobs[run_id] = Job(run_id, user_id, agent_name, message)
        job.task = asyncio.create_task(self._execute(job))
        return run_id

    def get(self, run_id: int, user_id: int) -> Job | None:
        job = self.jobs.get(run_id)
        return job if job and job.user_id == user_id else None

    def answer(self, run_id: int, user_id: int, text: str) -> bool:
        job = self.get(run_id, user_id)
        return bool(job) and job.give_answer(text)

    def retry(self, run_id: int, user_id: int) -> bool:
        """Continue a failed run from its last checkpoint (e.g. after a network error)."""
        job = self.get(run_id, user_id)
        if not job or job.status != "failed":
            return False
        if job.retries >= MAX_RETRIES:
            raise RunRefused(f"This run was already retried {MAX_RETRIES} times. "
                             "Start a new run instead.")
        if any(j.user_id == user_id and j.status in ACTIVE for j in self.jobs.values()):
            raise RunRefused("You already have a run in progress.")
        job.retries += 1
        job.status = "queued"
        self.db.update_run(run_id, status="queued", error="", finished_at=None)
        job.task = asyncio.create_task(self._execute(job))
        return True

    def stop(self, run_id: int, user_id: int) -> bool:
        job = self.get(run_id, user_id)
        if not job or not job.task or job.task.done():
            return False
        job.task.cancel()
        return True

    async def _execute(self, job: Job) -> None:
        agent_module, config = self.load(job.agent_name)
        ws = self.workspace(job.user_id)
        try:
            async with asyncio.timeout(MAX_RUN_MINUTES * 60):  # queue time included
                with ws.run_lock(config.NAME):
                    reply = await self._run_agent(job, agent_module, config, ws)
        except asyncio.CancelledError:
            self._finish(job, "stopped", error="Stopped by the user.")
            return  # not re-raised: the task ends cleanly
        except TimeoutError:
            self._finish(job, "failed", error=(
                f"The run took longer than {MAX_RUN_MINUTES:g} minutes, or a question "
                f"waited more than {ANSWER_TIMEOUT_MINUTES:g} minutes for an answer."))
        except RunLocked as exc:
            self._finish(job, "failed", error=str(exc))
        except Exception as exc:  # e.g. a network error after the SDK's own retries
            # Details stay in the server log: they can name internal hosts and paths.
            log.exception("run %s failed", job.run_id)
            self._finish(job, "failed", error=(
                f"The run failed ({type(exc).__name__}). This is often a temporary network "
                "or service problem: try Retry. If it fails again, start a new run."))
        else:
            self._finish(job, "done", reply=reply)

    async def _run_agent(self, job: Job, agent_module, config, ws: Workspace) -> str:
        ws.ensure()
        if job.started:
            pending = None  # a retry: continue from the last checkpoint of this thread
        else:
            if moved := archive_for_request(ws, config.ARCHIVE_EACH_REQUEST):
                job.log.append(f"Moved old reports to {moved.relative_to(ws.root)}")
            pending = {"messages": [{"role": "user", "content": job.message}]}
            job.started = True
        cfg = {"configurable": {"thread_id": f"run-{job.run_id}"}, "callbacks": [job.tracker]}
        model = self.model_factory(config.MODEL)
        async with contextlib.AsyncExitStack() as stack:
            stagehand = None
            if self.use_browser and getattr(config, "USE_BROWSER", False):
                stagehand = await stack.enter_async_context(
                    open_browser(ws.downloads, ws.browser_profile))
            agent = agent_module.build_agent(root=ws.root, model=model, stagehand=stagehand,
                                             checkpointer=job.checkpointer)
            while True:
                # A slot only while the agent works: waiting for an answer holds none.
                job.status = "queued"
                async with self._slots:
                    job.status = "running"
                    self.db.update_run(job.run_id, status="running")
                    result = await agent.ainvoke(pending, cfg)
                if "__interrupt__" in result:
                    pending = await answer_interrupts(result["__interrupt__"], job.ask)
                    continue
                return result["messages"][-1].text

    def _finish(self, job: Job, status: str, *, reply: str = "", error: str = "") -> None:
        job.log.append(f"Run {status}." + (f" {error}" if error else ""))
        try:
            self.db.update_run(job.run_id, status=status, reply=reply, error=error,
                               cost=round(job.tracker.total_cost(), 4), finished_at=time.time())
        finally:
            # Last: the page stops asking once it reads a final status, so the reply must be stored by
            # then. Also when storing it failed: a job left active would block the account's next run.
            job.status = status


# --- the files a user may read --------------------------------------------------

def list_outputs(ws: Workspace) -> list[str]:
    """Report and draft files of this workspace, as paths relative to its root."""
    files = []
    for folder in OUTPUT_FOLDERS:
        base = ws.root / folder
        if base.is_dir():
            files += [p.relative_to(ws.root).as_posix() for p in sorted(base.rglob("*"))
                      if p.is_file() and not any(part.startswith(".")
                                                 for part in p.relative_to(ws.root).parts)]
    return files


def output_path(ws: Workspace, rel: str) -> Path | None:
    """The file for `rel` if it is one of list_outputs(ws), else None (no other paths)."""
    return ws.root / rel if rel in set(list_outputs(ws)) else None
