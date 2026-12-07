"""Middleware builders: the browser, hard call limits, the per-request budget, today's date.

Every builder adds the same guards (_guards), so every agent (lead and
subagents) gets today's date and stops on the request's budget or a web outage.
"""

import os

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
    hook_config,
)
from langchain_core.messages import AIMessage
from langchain_stagehand import StagehandMiddleware
from langgraph.config import get_config

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv below)
from marketing.core.prompt_parts import TodayMiddleware
from marketing.core.tracker import RunTracker

# Spend allowed for ONE user request (lead + every subagent; models + Tavily), in USD.
MAX_USD_PER_REQUEST = float(os.getenv("MARKETING_MAX_USD_PER_REQUEST", "5"))
# Web search failures in a row (no success between) that stop the request:
# usually no Tavily credits left, a bad key, or Tavily is down.
MAX_WEB_FAILURES_IN_A_ROW = int(os.getenv("MARKETING_MAX_WEB_FAILURES", "5"))


def _tracker_in_config() -> RunTracker | None:
    """The RunTracker in the current run's callbacks, or None (e.g. no tracker passed)."""
    try:
        callbacks = get_config().get("callbacks")
    except RuntimeError:  # not inside a run
        return None
    handlers = getattr(callbacks, "handlers", callbacks) or []
    return next((h for h in handlers if isinstance(h, RunTracker)), None)


class BudgetMiddleware(AgentMiddleware):
    """Stops an agent before its next model call once the request's spend reaches the cap.

    The spend is read from the RunTracker the runner puts in the run config, so
    the lead and every subagent check the same total. A subagent that stops
    returns to the lead, whose next model call stops too; files written so far
    are kept. Without a tracker in the config there is no budget.
    """

    def __init__(self, max_usd: float | None = None):
        super().__init__()
        self.max_usd = MAX_USD_PER_REQUEST if max_usd is None else max_usd

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime):
        tracker = _tracker_in_config()
        if tracker is None or tracker.total_cost() < self.max_usd:
            return None
        return {"jump_to": "end", "messages": [AIMessage(content=(
            f"Stopped: this request reached its budget of ${self.max_usd:.2f} "
            f"(spent ${tracker.total_cost():.2f}). Files saved so far are kept. "
            "Raise MARKETING_MAX_USD_PER_REQUEST to allow more."))]}

    async def abefore_model(self, state, runtime):
        return self.before_model(state, runtime)


class OutageMiddleware(AgentMiddleware):
    """Stops an agent before its next model call once web search keeps failing.

    Without it, researchers keep going on empty results and the brief comes out
    thin or guessed. The failure streak is read from the request's RunTracker
    (shared by the lead and every subagent), so one outage stops them all.
    """

    def __init__(self, max_failures: int | None = None):
        super().__init__()
        self.max_failures = MAX_WEB_FAILURES_IN_A_ROW if max_failures is None else max_failures

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime):
        tracker = _tracker_in_config()
        if tracker is None or tracker.web_failure_streak < self.max_failures:
            return None
        return {"jump_to": "end", "messages": [AIMessage(content=(
            f"Stopped: web search failed {tracker.web_failure_streak} times in a row "
            f"(last error: {tracker.last_web_error}). Usually the Tavily key has no credits "
            "left or is wrong, or Tavily is down. Check TAVILY_API_KEY and your Tavily "
            "credits, then ask again. Files saved so far are kept, but research is incomplete."
            ))]}

    async def abefore_model(self, state, runtime):
        return self.before_model(state, runtime)


def _guards() -> list:
    """Every agent's request-wide stops: today's date, the budget, a web outage."""
    return [TodayMiddleware(), BudgetMiddleware(), OutageMiddleware()]


def lead_limits(*, max_tasks: int) -> list:
    """Limits for a lead agent: the budget, and at most `max_tasks` subagent tasks per run.

    run_limit, not thread_limit: the content agent keeps one thread for the
    whole session, so a thread_limit would add up across requests. The budget
    is the hard stop; the task limit catches a lead that loops.
    """
    return [
        *_guards(),
        ToolCallLimitMiddleware(tool_name="task", run_limit=max_tasks, exit_behavior="continue"),
    ]


def browser_middleware(stagehand) -> list:
    return [StagehandMiddleware(stagehand=stagehand)] if stagehand else []


def worker_middleware(stagehand, *, max_model_calls: int, max_browser_scripts: int,
                      extra=()) -> list:
    """Browser plus hard limits, so one researcher cannot run away with time and money."""
    limits = [
        *_guards(),
        # Last-resort stop. Reports are saved as they go, so little is lost.
        ModelCallLimitMiddleware(thread_limit=max_model_calls, exit_behavior="end"),
        *extra,
    ]
    if stagehand:
        # "run" is Stagehand's browser-script tool. After the limit the
        # model gets an error for that tool but can still write its report.
        limits.insert(0, ToolCallLimitMiddleware(
            tool_name="run", thread_limit=max_browser_scripts, exit_behavior="continue"))
    return browser_middleware(stagehand) + limits


def task_limits(*, max_model_calls: int, tool_limits: dict[str, int] | None = None) -> list:
    """Hard limits for ONE subagent task, without a browser.

    thread_limit, not run_limit: a subagent counts in its own state, and
    deepagents starts every `task` call from fresh state (the counters are
    private keys, dropped on the way in and out), so a thread_limit is per task.
    It is also kept in the subagent's checkpoint, so it survives a crash and a
    retry of the same task; a run_limit would restart from zero on retry.
    """
    return [
        *_guards(),
        ModelCallLimitMiddleware(thread_limit=max_model_calls, exit_behavior="end"),
        *(ToolCallLimitMiddleware(tool_name=name, thread_limit=limit, exit_behavior="continue")
          for name, limit in (tool_limits or {}).items()),
    ]
