"""What a paid tool costs: the estimate reserved before a call, and the real cost after it.

A tool whose Toolbox effect is `spend` is metered in a goal run. The goal
guard (goals/guard.py) reserves `ToolCost.estimate(args)` before the call and
refuses the call when the run's budget cannot carry it, so the provider is
never contacted. After the call the reservation is replaced by the real
cost, which is, in this order:

1. what the tool reported with `report_cost(usd)` while it ran (a treg call's
   `X-Treg-Cost-Micro`, an image's `usage.cost`; several reports add up, and
   `report_cost(0.0)` says "nothing was sent, nothing was charged");
2. `ToolCost.actual(args, output)` for a call that returned, when the tool
   cannot report by itself (the Tavily tools belong to langchain_tavily);
3. the estimate. A paid tool that says nothing, or that raised after it may
   have sent its request, is charged what was reserved: a reservation is
   released only when it is known that nothing was sent.

`report_cost` reaches the guard through a context variable. That works for a
tool run in a worker thread or a child task as well: the variable's value is
one list object, and a copied context (asyncio.to_thread, create_task) still
points at the same list. Outside a metered call nobody listens and the
report is dropped, so the three older agents may call tools that report.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from marketing.core import tracker as _tracker

if TYPE_CHECKING:
    from marketing.tools import Toolbox

_reported: ContextVar[list[float] | None] = ContextVar("marketing_tool_cost_reports", default=None)


@dataclass(frozen=True)
class ToolCost:
    """The cost rule of one spend tool.

    estimate(args) -> USD set aside before the call; make it an upper bound.
    actual(args, output) -> USD of a call that returned `output`, for tools
        that do not call report_cost. None: the estimate is charged.
    """
    estimate: Callable[[Mapping[str, Any]], float]
    actual: Callable[[Mapping[str, Any], Any], float] | None = None


@dataclass(frozen=True)
class ToolDef:
    """A tool added to ONE Toolbox instance (`Toolbox(root, extra={name: ToolDef(...)})`).

    build(toolbox) -> the tool; it may read `toolbox.root` and
    `toolbox.services`. effect: "read", "local" or "spend", as in
    Toolbox.EFFECTS. cost: required for a spend tool. Tests register their
    toy tools this way, so no test tool lives in production code.
    """
    build: Callable[[Toolbox], Any]
    effect: str
    cost: ToolCost | None = None


def report_cost(usd: float) -> None:
    """Called by a paid tool while it runs: this call cost `usd` so far (may be called more than once)."""
    usd = float(usd)
    if not math.isfinite(usd) or usd < 0:
        raise ValueError(f"a cost must be a finite number >= 0, not {usd!r}")
    reports = _reported.get()
    if reports is not None:
        reports.append(usd)


@contextmanager
def collecting() -> Iterator[list[float]]:
    """Collect the report_cost calls made inside the block (the guard wraps a tool call in it)."""
    reports: list[float] = []
    token = _reported.set(reports)
    try:
        yield reports
    finally:
        _reported.reset(token)


def is_error_output(content: Any) -> bool:
    """True for the `{"error": ...}` a provider tool returns instead of raising (langchain_tavily does)."""
    return bool(_tracker._is_error_output(content))


# ---- Tavily -----------------------------------------------------------------
# The credit rules and the price per credit are the tracker's (core/tracker.py:
# tavily_credits, TAVILY_USD_PER_CREDIT), read at call time, so the estimate,
# the real cost and the older agents' cost summary cannot drift apart.

def _tavily_search_estimate(args: Mapping[str, Any]) -> float:
    # 2 credits is the most one search costs (advanced depth); the tool's own
    # default depth is not visible in the arguments, so the reservation
    # assumes it.
    return 2 * _tracker.TAVILY_USD_PER_CREDIT


def _tavily_search_actual(args: Mapping[str, Any], output: Any) -> float:
    if is_error_output(output):
        return 0.0  # Tavily bills successful calls only
    return _tracker.tavily_credits("tavily_search", dict(args)) * _tracker.TAVILY_USD_PER_CREDIT


def _tavily_extract_estimate(args: Mapping[str, Any]) -> float:
    return (_tracker.tavily_credits("tavily_extract", {**args, "extract_depth": "advanced"})
            * _tracker.TAVILY_USD_PER_CREDIT)


def _tavily_extract_actual(args: Mapping[str, Any], output: Any) -> float:
    if is_error_output(output):
        return 0.0
    return _tracker.tavily_credits("tavily_extract", dict(args)) * _tracker.TAVILY_USD_PER_CREDIT


TAVILY_SEARCH = ToolCost(estimate=_tavily_search_estimate, actual=_tavily_search_actual)
TAVILY_EXTRACT = ToolCost(estimate=_tavily_extract_estimate, actual=_tavily_extract_actual)
