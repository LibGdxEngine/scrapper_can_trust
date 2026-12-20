"""Background goal segments for the web app: one executing segment per task.

A goal run is not a Job (jobs.py). Its state lives in the database
(`goal_runs`, `approvals`), so the web app keeps nothing about it in memory
except the task of a segment that is executing right now:

- `start(run_id)` runs ONE segment (`GoalRunner.execute`) in an asyncio task
  and forgets the task when the segment ends. A segment ends when the run is
  done, not done, failed, stopped, stale, or parked (`waiting_approval`). A
  parked run therefore holds no task, no slot and no timeout: it waits for
  the owner as a row, for as long as it takes, across restarts.
- The owner's answer to an approval only records the answer (`GoalRunner.answer`).
  The next segment starts only when the owner presses Resume, the same rule
  as the terminal: continuing can spend money (an approved budget stop pays
  for more model calls), so it is never a side effect of answering.
- A segment waits for one of the server's parallel-run slots, the same
  semaphore the agent runs use, so goal work and agent work together never
  exceed MARKETING_WEB_MAX_PARALLEL_RUNS.
- Its own timeout (MARKETING_WEB_GOAL_SEGMENT_MINUTES, default 30) counts
  from the moment it holds a slot: waiting for a slot is not work. A segment
  that takes longer is cancelled; the runner leaves the run `interrupted`
  (its records and spend are kept) and the error says why, so the owner
  can resume it.
- On server start the app turns goal runs left `queued` or `running` into
  `interrupted` (`Store.mark_running_as_interrupted`) and starts nothing:
  a run is resumed only by its owner.

Goal runs never get a browser: `GoalRunner` builds goal agents without one,
and nothing here opens one.
"""

from __future__ import annotations

import asyncio
import logging
import os

from marketing.core import settings as _settings  # noqa: F401  (loads .env before os.getenv below)
from marketing.core.workspace import RunLocked
from marketing.goals.runner import GoalRunner, RunStateError

# Wall time of one executing goal segment, counted from when it holds a slot.
SEGMENT_MINUTES = float(os.getenv("MARKETING_WEB_GOAL_SEGMENT_MINUTES", "30"))
log = logging.getLogger("marketing.web")


class GoalRefused(Exception):
    """A goal segment cannot start now; the message is safe to show the owner."""


class GoalJobs:
    """The executing goal segments of this server process. One per app."""

    def __init__(self, runner: GoalRunner, slots: asyncio.Semaphore, *,
                 segment_minutes: float = SEGMENT_MINUTES) -> None:
        self.runner = runner
        self.slots = slots
        self.segment_s = segment_minutes * 60
        self.tasks: dict[int, asyncio.Task[None]] = {}
        self.clients: dict[int, str] = {}
        # Why the last segment of a run could not run at all (another segment
        # holds the goal's lock, the run cannot be continued). Shown once on
        # the run page; the run row itself is unchanged in those cases.
        self.notes: dict[int, str] = {}

    def executing(self, run_id: int) -> bool:
        task = self.tasks.get(run_id)
        return task is not None and not task.done()

    def busy(self, client: str) -> bool:
        """This client has a goal segment executing (its one active run)."""
        return any(self.clients.get(run_id) == client and self.executing(run_id) for run_id in self.tasks)

    def count(self) -> int:
        return sum(self.executing(run_id) for run_id in self.tasks)

    def reserved_usd(self) -> float:
        """What the executing segments may still spend: each run's budget minus its recorded cost.

        Their recorded cost is already in the database (Store.add_step keeps
        goal_runs.cost_usd current), so the daily cap adds only what is left.
        """
        total = 0.0
        for run_id in list(self.tasks):
            if self.executing(run_id):
                run = self.runner.store.get_run(run_id)
                if run is not None:
                    total += max(0.0, run.budget_usd - run.cost_usd)
        return total

    def start(self, run_id: int, client: str) -> None:
        """Start one segment of the run in the background; GoalRefused if one is executing already."""
        if self.executing(run_id):
            raise GoalRefused(f"Run {run_id} is already working.")
        self.notes.pop(run_id, None)
        self.clients[run_id] = client
        self.tasks[run_id] = asyncio.create_task(self._segment(run_id))

    def cancel_all(self) -> None:
        """Server shutdown: the runner leaves each cancelled run `interrupted`."""
        for task in self.tasks.values():
            if not task.done():
                task.cancel()

    async def _segment(self, run_id: int) -> None:
        try:
            async with self.slots:
                async with asyncio.timeout(self.segment_s):
                    await self.runner.execute(run_id)
        except TimeoutError:
            # The runner turned the cancelled segment into `interrupted`.
            self.runner.store.update_run_if(run_id, ("interrupted",), error=(
                f"This step of the run took longer than {self.segment_s / 60:g} minutes and was "
                "interrupted. What it saved is kept; press Resume to continue."))
        except RunLocked:
            self.notes[run_id] = ("This goal is already running for your account (in another tab or "
                                  "in the terminal). Wait for it to end, then press Resume.")
        except RunStateError as exc:
            self.notes[run_id] = str(exc)
        except LookupError:
            pass  # the run is gone; nothing to show
        except Exception:
            # The runner already ended the run `failed` with an error the page shows.
            log.exception("goal run %s failed", run_id)
        finally:
            self.tasks.pop(run_id, None)
            self.clients.pop(run_id, None)
