"""The approval gate of a goal run: every pause is a row in `approvals`, never a state in memory.

A run asks the owner in two cases in this module (the deliver phase and its
senders come with M6 and extend it):

- a `before_run` point of the spec (e.g. "this run generates 8 images, about
  $0.32"), asked before any model or provider call;
- a budget stop: the run reached its budget and asks whether to add
  `budget_step_usd`.

Why the database and not a LangGraph interrupt: an interrupt lives in the
in-memory checkpointer, so a restart loses the question and the answer, and
the answer is matched to the question by position. Here a question is a row
with an id, the run's status is `waiting_approval`, and the answer names the
row. A restart changes nothing: the row is still pending.

`apply_answer` is the only place an answer takes effect, and it runs nothing:
it decides the row (the first answer stands, Store.decide), then changes the
run row. The caller continues the run with `GoalRunner.resume`. Only the
exact reply `approve` approves; any other reply, a typo included, refuses,
because a refusal costs a restart and a wrong approval costs money.
"""

from __future__ import annotations

import os
import time
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from marketing.core import settings as _settings  # noqa: F401  (loads .env before os.getenv below)
from marketing.core.store import UNFINISHED_STATUSES, Approval, Run, Store
from marketing.goals.criteria import Record
from marketing.goals.ledger import short
from marketing.goals.spec import GoalSpec

APPROVE = "approve"
RUNNER = "runner"  # the `agent` of step rows written by runner code

# Reasons a run ends `not_done` for, besides "criteria".
REASON_BUDGET = "budget"
REASON_BUDGET_CAP = "budget_cap"
REASON_POINT_REFUSED = "point_refused"

# Runs the owner can still act on: the unfinished ones, and a `failed` run,
# which stays open until it is continued or stopped. `failed` is not in the
# store's unfinished set on purpose (a failed run must not block a new run of
# its goal), so everything that asks "is this run still open" uses this.
OPEN_STATUSES = (*UNFINISHED_STATUSES, "failed")


class ApprovalError(ValueError):
    """An answer that cannot be applied; the message is for the person answering."""


def max_budget_usd() -> float:
    """The most one goal run may ever be allowed to spend, approvals included (USD).

    MARKETING_GOAL_MAX_BUDGET_USD, default 10. Read at call time so a changed
    setting holds for a parked run too. A run at the cap ends instead of
    asking: without a cap, a run that keeps asking and an owner who keeps
    approving have no upper bound.
    """
    raw = os.getenv("MARKETING_GOAL_MAX_BUDGET_USD", "10")
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"MARKETING_GOAL_MAX_BUDGET_USD must be a number, not {raw!r}") from None
    if not value > 0:
        raise ValueError(f"MARKETING_GOAL_MAX_BUDGET_USD must be above 0, not {raw!r}")
    return value


def _record_step(store: Store, run_id: int, name: str, summary: str) -> None:
    store.add_step(run_id, RUNNER, "approval", name, short(summary), counted=False)


# ---- before_run points ----------------------------------------------------------------


def points_due(spec: GoalSpec, inputs: BaseModel) -> list[str]:
    """Names of the spec's before_run points that apply to these inputs."""
    return [point.name for point in spec.before_run if point.condition is None or point.condition(inputs)]


def ask_points(store: Store, spec: GoalSpec, run: Run, inputs: BaseModel, selected: Sequence[Record],
               profile: Any) -> bool:
    """Ask every before_run point that has not been asked. True when all of them are approved.

    Called before the executor is built, so a point is asked (and can be
    refused) before any model or provider call. Idempotent: a point that
    already has a row is not asked again, whatever the row's status.
    """
    due = points_due(spec, inputs)
    asked = {approval.point: approval for approval in store.list_approvals(run.id)
             if approval.kind == "point"}
    new = [("point", point.name,
            {"question": point.question, **dict(point.payload(inputs, selected, profile))})
           for point in spec.before_run if point.name in due and point.name not in asked]
    if new:
        # Questions and the waiting status in one transaction (Store.park).
        # None: the run was stopped meanwhile, and nothing was asked.
        for approval in store.park(run.id, ("running",), new) or []:
            asked[approval.point] = approval
            _record_step(store, run.id, approval.point, f"asked: {approval.payload['question']}")
    return all(name in asked and asked[name].status == "approved" for name in due)


# ---- budget ---------------------------------------------------------------------------


def ask_budget(store: Store, spec: GoalSpec, run: Run) -> Approval | None:
    """Park a run that reached its budget: one new `budget` approval, or None at the cap.

    Every budget stop is its own row, so the record shows each time the
    owner was asked and what they answered. The payload states the budget
    now and the budget after an approval; `apply_answer` sets exactly that.
    The row and the run's `waiting_approval` status are written together
    (Store.park). None is also returned when the run was stopped meanwhile.
    """
    cap = max_budget_usd()
    if run.budget_usd >= cap:
        return None
    new_budget = min(cap, run.budget_usd + spec.budget_step_usd)
    question = (f"This run reached its budget of ${run.budget_usd:.2f}. "
                f"Continue with a budget of ${new_budget:.2f}?")
    payload = {
        "question": question,
        "current_budget_usd": run.budget_usd,
        "new_budget_usd": new_budget,
        "spent_usd": run.cost_usd,
        "max_budget_usd": cap,
        "steps": run.steps,
        "max_steps": run.max_steps,
    }
    parked = store.park(run.id, ("running",), [("budget", "budget", payload)])
    if not parked:
        return None
    _record_step(store, run.id, "budget", question)
    return parked[0]


# ---- answers --------------------------------------------------------------------------


def apply_answer(store: Store, approval_id: int, reply: str, *, client: str,
                 items: Sequence[str] | None = None) -> Approval:
    """Decide one approval and apply its effect on the run row. Runs nothing.

    client: must own the approval's run. A missing approval and another
        client's approval give the same error, so ids cannot be probed.
    items: for delivery approvals (M6), the subset of item keys approved;
        stored as the decision.
    An approval that is already decided is returned as it is: the first
    answer stands.
    """
    approval = store.get_approval(approval_id)
    run = store.get_run(approval.run_id) if approval is not None else None
    if approval is None or run is None or run.client != client:
        raise ApprovalError(f"There is no approval {approval_id} for this client.")
    if approval.status != "pending":
        return approval
    if approval.kind not in ("budget", "point"):
        raise ApprovalError(f"A {approval.kind!r} approval cannot be answered yet: delivery is not built.")
    if run.status not in OPEN_STATUSES:
        raise ApprovalError(f"Run {run.id} is {run.status}; there is nothing left to approve.")
    approved = reply == APPROVE
    decision: Any = None if items is None else {"items": list(items)}
    if not store.decide(approval.id, approved, short(reply, 500), decision):
        decided = store.get_approval(approval.id)  # another answer arrived first
        assert decided is not None
        return decided
    _record_step(store, run.id, approval.point or approval.kind,
                 "approved" if approved else f"refused (reply: {reply!r})")
    if approved:
        if approval.kind == "budget":
            # Exactly the figure the owner was shown, and never above the cap
            # as it is now.
            new_budget = min(float(approval.payload["new_budget_usd"]), max_budget_usd())
            store.update_run_if(run.id, OPEN_STATUSES, budget_usd=max(new_budget, run.budget_usd))
    else:
        reason = REASON_BUDGET if approval.kind == "budget" else REASON_POINT_REFUSED
        # The records saved so far stay; only the run ends.
        store.update_run_if(run.id, OPEN_STATUSES, status="not_done", reason=reason,
                            finished_at=time.time())
    decided = store.get_approval(approval.id)
    assert decided is not None
    return decided
