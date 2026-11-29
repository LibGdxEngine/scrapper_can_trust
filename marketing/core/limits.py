"""Middleware builders: the browser, plus hard call limits for worker subagents."""

from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware
from langchain_stagehand import StagehandMiddleware


def browser_middleware(stagehand) -> list:
    return [StagehandMiddleware(stagehand=stagehand)] if stagehand else []


def worker_middleware(stagehand, *, max_model_calls: int, max_browser_scripts: int,
                      extra=()) -> list:
    """Browser plus hard limits, so one researcher cannot run away with time and money."""
    limits = [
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
        ModelCallLimitMiddleware(thread_limit=max_model_calls, exit_behavior="end"),
        *(ToolCallLimitMiddleware(tool_name=name, thread_limit=limit, exit_behavior="continue")
          for name, limit in (tool_limits or {}).items()),
    ]
