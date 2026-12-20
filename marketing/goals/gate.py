"""The approval gate of a goal run: every pause is a row in `approvals`, never a state in memory.

A run asks the owner in three cases:

- a `before_run` point of the spec (e.g. "this run generates 8 images, about
  $0.32"), asked before any model or provider call;
- a budget stop: the run reached its budget and asks whether to add
  `budget_step_usd`;
- delivery: the run has finished its work and asks, one approval per
  channel, whether its items may be sent or published (`ask_delivery`;
  the senders are in goals/outbox.py and write dry-run rows only).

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

Delivery. A delivery approval lists its items (key, channel, dedupe key,
payload, hash, text). The owner approves all of them, a named subset, or
none. The answer changes nothing but the approval row; on the next
continuation `settle_delivery` calls the sender for every decided approval,
and the sender writes an outbox row only for an approved item whose stored
record still hashes to what was shown. A decided approval closes delivery for
its items: the run never asks about them again by itself (an owner who said
no is not asked at every continuation). Asking again is the owner's request
(`GoalRunner.redeliver`) and is a new approval row, so the record shows every
question and every answer.
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from marketing.core import settings as _settings  # noqa: F401  (loads .env before os.getenv below)
from marketing.core.store import UNFINISHED_STATUSES, Approval, Run, Store
from marketing.goals import outbox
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


# The status a record has until someone sets one (the store's default).
INITIAL_ITEM_STATUS = "new"


class ApprovalError(ValueError):
    """An answer that cannot be applied; the message is for the person answering."""


class DeliveryRefused(ValueError):
    """A redelivery that cannot be asked; the message is for the owner."""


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
    items: for a delivery approval answered with "approve", the item keys
        approved (None: the whole batch); stored as the decision, which is
        what the sender reads. A key that is not in the batch, or an empty
        list, is refused and nothing is recorded: a typo must not turn
        into "approved, but nothing was sent".
    An approval that is already decided is returned as it is: the first
    answer stands.

    A delivery answer changes only the approval row. Approved or refused,
    the run ends as its criteria say (`settle_delivery`, then the runner).
    """
    approval = store.get_approval(approval_id)
    run = store.get_run(approval.run_id) if approval is not None else None
    if approval is None or run is None or run.client != client:
        raise ApprovalError(f"There is no approval {approval_id} for this client.")
    if approval.status != "pending":
        return approval
    if run.status not in OPEN_STATUSES:
        raise ApprovalError(f"Run {run.id} is {run.status}; there is nothing left to approve.")
    approved = reply == APPROVE
    delivery = approval.kind in outbox.DELIVERY_KINDS
    decision: Any = None if items is None else {"items": list(items)}
    outcome = "approved" if approved else f"refused (reply: {reply!r})"
    if delivery:
        listed = [str(entry["key"]) for entry in outbox.stored_entries(approval)]
        decision = None
        if approved and items is not None:
            chosen = list(dict.fromkeys(str(key) for key in items))
            unknown = [key for key in chosen if key not in listed]
            if unknown:
                raise ApprovalError(f"Approval {approval.id} has no item {', '.join(map(repr, unknown))}. "
                                    f"Its items are: {', '.join(listed)}.")
            if not chosen:
                raise ApprovalError("Name at least one item to approve, or refuse the batch.")
            decision = {"items": chosen}
            outcome = f"approved {len(chosen)} of {len(listed)} item(s)"
        elif approved:
            outcome = f"approved all {len(listed)} item(s)"
    if not store.decide(approval.id, approved, short(reply, 500), decision):
        decided = store.get_approval(approval.id)  # another answer arrived first
        assert decided is not None
        return decided
    _record_step(store, run.id, approval.point or approval.kind, outcome)
    if not delivery and approved:
        if approval.kind == "budget":
            # Exactly the figure the owner was shown, and never above the cap
            # as it is now.
            new_budget = min(float(approval.payload["new_budget_usd"]), max_budget_usd())
            store.update_run_if(run.id, OPEN_STATUSES, budget_usd=max(new_budget, run.budget_usd))
    elif not delivery:
        reason = REASON_BUDGET if approval.kind == "budget" else REASON_POINT_REFUSED
        # The records saved so far stay; only the run ends.
        store.update_run_if(run.id, OPEN_STATUSES, status="not_done", reason=reason,
                            finished_at=time.time())
    decided = store.get_approval(approval.id)
    assert decided is not None
    return decided


# ---- delivery -------------------------------------------------------------------------


def _delivery_step(store: Store, run_id: int, name: str, summary: str, **args: Any) -> None:
    """Delivery makes no model or paid call: its rows are never counted steps and cost nothing."""
    store.add_step(run_id, RUNNER, "delivery", name, short(summary), args=args or None, counted=False)


def _keys(keys: Sequence[str]) -> str:
    return ", ".join(keys[:20]) + (f" and {len(keys) - 20} more" if len(keys) > 20 else "")


def delivery_started(store: Store, run_id: int) -> bool:
    """The run has asked for a delivery: its work is over, and the executor does not run for it again.

    Read from the approvals, which are written in the same transaction as
    the run's `waiting_approval` status, so there is no moment in which a
    run is parked for delivery and this is False.
    """
    return any(approval.kind in outbox.DELIVERY_KINDS for approval in store.list_approvals(run_id))


def ask_delivery(store: Store, spec: GoalSpec, run: Run, client_root: Path, *, statuses: Sequence[str],
                 run_reason: str = "", again: bool = False,
                 failing: Mapping[str, str] | None = None) -> tuple[list[Approval], dict[str, list[str]]]:
    """Ask the owner about everything the run can deliver now: one approval per channel, all at once.

    Parks the run (Store.park, from one of `statuses`) and returns the new
    approvals and the records left out (reason -> keys). No approvals: there
    was nothing to ask, or the run was no longer in one of `statuses`
    (stopped meanwhile); the run row is untouched.

    run_reason: the reason the run ends `not_done` with after this round if
        its criteria are still not met. again: a redelivery (see
        outbox.open_entries). failing: record key -> the criterion it fails.
    May raise UnfinishedRunExists when a finished run is parked again.
    """
    point = spec.deliver
    if point is None:
        return [], {}
    entries, skipped = outbox.open_entries(store, spec, run, client_root, again=again, failing=failing)
    batches = outbox.batches(entries)
    asked: list[Approval] = []
    if batches:
        new = [(point.kind, channel,
                outbox.batch_payload(spec, point, channel, batch, run_reason=run_reason, again=again))
               for channel, batch in batches.items()]
        asked = store.park(run.id, statuses, new) or []
        if not asked:
            return [], skipped
        for approval in asked:
            _delivery_step(store, run.id, "asked", f"asked: {approval.payload['question']}",
                           approval_id=approval.id, keys=[e["key"] for e in approval.payload["items"]])
    if asked or not again:  # a redelivery with nothing to ask is a message to the owner, not a row
        for reason, keys in skipped.items():
            _delivery_step(store, run.id, "skipped", f"skipped: {reason}: {_keys(keys)}", keys=keys[:50])
    return asked, skipped


def settle_delivery(store: Store, spec: GoalSpec, run: Run, client_root: Path) -> str:
    """Call the sender for every answered delivery approval of the run that was not settled yet.

    For each: the sender (outbox.deliver), then `Deliver.parent_status` on
    the parent record of every item that now has an outbox row from this
    approval, then one step row "delivered n of m" and one "skipped" row
    per reason. The "delivered" row is the marker that the approval is
    settled; a crash before it only means the idempotent sender is called
    once more. Returns the reason the run ends `not_done` with if its
    criteria are not met (what the latest delivery approval recorded).

    A parent's status is set only for a delivered item, and only while the
    parent still has its initial status: a status the owner set (a lead
    marked `contacted`, `replied`, `do_not_contact`) is the owner's, and a
    tombstone stays a tombstone.
    """
    point = spec.deliver
    if point is None:
        return ""
    settled = {step.args.get("approval_id") for step in store.list_steps(run.id)
               if step.kind == "delivery" and step.name == "delivered" and isinstance(step.args, dict)}
    reason = ""
    for approval in store.list_approvals(run.id):
        if approval.kind not in outbox.DELIVERY_KINDS:
            continue
        reason = str(approval.payload.get("run_reason") or "")
        if approval.status == "pending" or approval.id in settled:
            continue
        result = outbox.deliver(store, approval.id, spec, client_root=client_root)
        rows = store.list_outbox(approval_id=approval.id)
        if point.parent_status:
            for row in rows:
                item = store.get_item(row.item_id)
                parent = outbox.parent_of(store, spec, run, item) if item is not None else None
                if parent is not None and parent.status == INITIAL_ITEM_STATUS:
                    store.set_item_status(parent.id, point.parent_status)
        left_out: dict[str, list[str]] = {}
        for outcome in result.outcomes:
            if outcome.status not in (outbox.DELIVERED, outbox.ALREADY_DELIVERED):
                left_out.setdefault(outcome.detail or outcome.status, []).append(outcome.key)
        total = len(outbox.stored_entries(approval))
        _delivery_step(store, run.id, "delivered",
                       f"{approval.point}: delivered {len(rows)} of {total} (dry run: written to the outbox)",
                       approval_id=approval.id, delivered=len(rows), of=total)
        for why, keys in left_out.items():
            _delivery_step(store, run.id, "skipped", f"{approval.point}: skipped: {why}: {_keys(keys)}",
                           approval_id=approval.id, keys=keys[:50])
    return reason
