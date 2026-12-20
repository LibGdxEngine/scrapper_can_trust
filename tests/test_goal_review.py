"""The four findings of the M5 review, each as tests that failed on the reviewed code.

1. a failed run can be stopped;
2. asking and parking are one transaction, and a question an older crash left
   on a run that is not waiting is reused, never asked twice;
3. a model call that failed or was cancelled after its request may have left
   is charged its estimate, like a paid tool;
4. the estimate counts every non-ASCII character as a token.
"""

import asyncio
import sqlite3
import threading
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from goal_toys import (
    ARABIC_ANSWERS,
    CLIENT,
    MILLION,
    Models,
    Script,
    ScriptedModel,
    World,
    call,
    cards_spec,
    lead_calls,
    leads_spec,
    say,
)
from marketing.core.store import Store, UnfinishedRunExists
from marketing.goals.guard import GoalGuard
from marketing.goals.ledger import GoalCallRefused, GoalTracker, RunLedger, StepWriter
from marketing.goals.runner import RunStateError
from marketing.providers.prices import ModelPrice

HAIKU = ModelPrice(input=0.10, output=0.50)   # the toy model's price, USD per million tokens
MAX_TOKENS = 1000
OUTPUT_USD = MAX_TOKENS * 0.50 / MILLION      # the output part of every estimate


@pytest.fixture(autouse=True)
def goal_env(monkeypatch):
    monkeypatch.setenv("GOAL_MODEL", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MODEL_FAST", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MAX_TOKENS", str(MAX_TOKENS))
    for name in ("GOAL_MODEL_WRITER", "MARKETING_GOAL_MAX_BUDGET_USD", "MARKETING_MODEL_PRICES"):
        monkeypatch.delenv(name, raising=False)


def go(coro):
    return asyncio.run(coro)


def cost_and_sum(world, run_id):
    db = sqlite3.connect(world.store.path)
    try:
        return db.execute(
            "SELECT r.cost_usd, (SELECT COALESCE(SUM(cost_usd), 0) FROM goal_steps WHERE run_id = r.id), "
            "r.steps, (SELECT COUNT(*) FROM goal_steps WHERE run_id = r.id AND counted = 1) "
            "FROM goal_runs r WHERE r.id = ?", (run_id,)).fetchone()
    finally:
        db.close()


def model_rows(runner, run_id):
    return [step for step in runner.steps(run_id) if step.kind == "model"]


class Bench:
    """A ledger, its tracker and step writer on a real run row, and one agent's guard."""

    def __init__(self, tmp_path, *, budget_usd=1.0):
        self.store = Store(tmp_path / "goals.db")
        self.run = self.store.create_run(CLIENT, "toy", "hash", {}, max_steps=10, budget_usd=budget_usd)
        self.ledger = RunLedger(self.run.id)
        self.writer = StepWriter(self.store, self.run.id, on_stop=self.ledger.request_stop,
                                 on_error=self.ledger.fail, poll_seconds=0.05)
        self.tracker = GoalTracker(self.ledger, self.writer)
        self.ledger.begin(self.tracker, steps=0, spent_usd=0.0, max_steps=10, budget_usd=budget_usd)
        self.guard = GoalGuard(self.ledger, agent="lead", price=HAIKU, max_tokens=MAX_TOKENS)

    def rows(self):
        self.writer.flush()
        return self.store.list_steps(self.run.id)


@pytest.fixture
def bench(tmp_path):
    made = []

    def make(**options):
        made.append(Bench(tmp_path, **options))
        return made[-1]

    yield make
    for one in made:
        one.writer.close()


def request_of(text, system=""):
    return SimpleNamespace(messages=[HumanMessage(content=text)], tools=[],
                           system_message=SystemMessage(content=system) if system else None)


# ---- 1. a failed run can be stopped ----------------------------------------------------


def test_failed_run_can_be_stopped_also_when_another_run_of_the_goal_has_started(tmp_path):
    world = World(tmp_path)
    runner = world.runner(Models(default=Script(RuntimeError("provider exploded"))))
    failed = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))
    assert failed.status == "failed"
    # `failed` is not in the one-unfinished-run index, so a second run of the goal may start.
    other = runner.start(CLIENT, "toy_leads", {"count": 1})
    with pytest.raises(RunStateError, match="cannot be continued"):
        go(runner.resume(failed.id))  # the client's unfinished run of this goal is the other one now
    assert runner.run(failed.id).status == "failed"

    stopped = runner.stop(failed.id, client=CLIENT)
    assert (stopped.status, stopped.reason) == ("stopped", "stopped") and stopped.finished_at is not None
    assert [step.kind for step in runner.steps(failed.id)][-1] == "stop"
    with pytest.raises(RunStateError):
        go(runner.resume(failed.id))
    assert runner.run(other.id).status == "queued"  # the other run is untouched
    with pytest.raises(LookupError):
        runner.stop(failed.id, client="someone-else")


def test_failed_run_with_no_other_run_can_still_be_continued_or_stopped(tmp_path):
    world = World(tmp_path)
    runner = world.runner(Models(default=Script(RuntimeError("once"), *lead_calls("Alpha"), say("done"))))
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))
    assert run.status == "failed"
    assert go(runner.resume(run.id)).status == "done"

    again = world.runner(Models(default=Script(RuntimeError("twice"))))
    second = go(again.execute(again.start(CLIENT, "toy_leads", {"count": 5}).id))
    assert second.status == "failed"
    assert again.stop(second.id, client=CLIENT).status == "stopped"
    assert again.stop(second.id, client=CLIENT).status == "stopped"  # a second stop changes nothing
    assert [step.kind for step in again.steps(second.id)].count("stop") == 1


# ---- 2. ask and park are one transaction; an old leftover is reused ----------------------------


def test_park_writes_the_questions_and_the_status_together_or_not_at_all(tmp_path):
    store = Store(tmp_path / "goals.db")
    run = store.create_run(CLIENT, "toy", "hash", {}, max_steps=5, budget_usd=1.0)
    store.update_run(run.id, status="running")

    assert store.park(run.id, ("queued",), [("budget", "budget", {"n": 1})]) is None  # not in that status
    assert store.list_approvals(run.id) == [] and store.get_run(run.id).status == "running"

    asked = store.park(run.id, ("running",), [("send", "email", {"n": 1}), ("send", "whatsapp", {"n": 2})])
    assert [(a.seq, a.kind, a.point, a.status, a.payload) for a in asked] == [
        (1, "send", "email", "pending", {"n": 1}), (2, "send", "whatsapp", "pending", {"n": 2})]
    parked = store.get_run(run.id)
    assert (parked.status, parked.reason, parked.finished_at) == ("waiting_approval", "", None)
    assert store.list_approvals(run.id) == asked

    with pytest.raises(ValueError):
        store.park(run.id, ("waiting_approval",), [])
    with pytest.raises(ValueError):
        store.park(run.id, ("waiting_approval",), [("gift", "x", {})])

    # The status change fails (another unfinished run of the goal exists): the question that was
    # inserted just before it, in the same transaction, is gone too.
    store.update_run(run.id, status="done", reason="")
    store.create_run(CLIENT, "toy", "hash", {}, max_steps=5, budget_usd=1.0)
    with pytest.raises(UnfinishedRunExists):
        store.park(run.id, ("done",), [("send", "email", {"n": 3})])
    assert len(store.list_approvals(run.id)) == 2 and store.get_run(run.id).status == "done"


TWO_CALLS = 0.2004  # a budget that admits two $0.10 calls and refuses the third


def endless_leads():
    counter = iter(range(10_000))

    def step(messages):
        n = next(counter)
        return call("save_toy_lead", MILLION, company=f"Company {n}", source_url=f"https://example.com/{n}")

    return Script(then=step)


def test_crash_while_parking_leaves_no_question_and_the_continuation_asks_once(tmp_path, monkeypatch):
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS, budget_step_usd=0.2), cards_spec())
    models = Models(default=endless_leads())
    runner = world.runner(models)
    real_park, crashes = Store.park, []

    def crashing_park(self, *args, **kwargs):
        if not crashes:
            crashes.append(1)
            raise sqlite3.OperationalError("disk I/O error")  # the process "dies" inside the park
        return real_park(self, *args, **kwargs)

    monkeypatch.setattr(Store, "park", crashing_park)
    run = runner.start(CLIENT, "toy_leads", {"count": 50})
    with pytest.raises(sqlite3.OperationalError):
        go(runner.execute(run.id))
    run = runner.run(run.id)
    assert run.status == "failed" and runner.approvals(run.id) == []

    # Continued: nothing more is spent (the budget is used up), and the owner is asked exactly once.
    run = go(world.runner(models).resume(run.id))
    assert run.status == "waiting_approval" and models.calls() == 2
    assert [(a.kind, a.status) for a in runner.approvals(run.id)] == [("budget", "pending")]


@pytest.mark.parametrize("left_as", ["failed", "interrupted", "running"])
def test_pending_question_of_a_run_that_is_not_waiting_is_reused_not_asked_again(tmp_path, left_as):
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS, budget_step_usd=0.2), cards_spec())
    models = Models(default=endless_leads())
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 50}).id))
    (asked,) = runner.pending_approvals(run.id)
    # What the reviewed code could leave behind: the question written, the run never parked.
    world.store.update_run(run.id, status=left_as, error="crashed" if left_as == "failed" else "")

    later = world.runner(models)
    run = go(later.execute(run.id))
    assert run.status == "waiting_approval" and models.calls() == 2  # no model call, no second question
    assert later.pending_approvals(run.id) == [asked]

    later.answer(asked.id, "approve", client=CLIENT)
    assert later.run(run.id).budget_usd == pytest.approx(TWO_CALLS + 0.2)
    run = go(later.resume(run.id))
    assert models.calls() == 4
    assert [(a.seq, a.status) for a in later.approvals(run.id)] == [(1, "approved"), (2, "pending")]


def test_question_left_on_a_failed_run_can_be_answered_where_it_is(tmp_path):
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS, budget_step_usd=0.2), cards_spec())
    models = Models(default=endless_leads())
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 50}).id))
    (asked,) = runner.pending_approvals(run.id)
    world.store.update_run(run.id, status="failed", error="crashed")

    assert runner.answer(asked.id, "approve", client=CLIENT).status == "approved"
    assert runner.run(run.id).budget_usd == pytest.approx(TWO_CALLS + 0.2)  # the answer was not lost
    run = go(runner.resume(run.id))
    assert models.calls() == 4 and len(runner.approvals(run.id)) == 2


# ---- 3. a model call that ended without a reply -----------------------------------------------


def test_model_call_that_fails_after_it_was_sent_is_charged_its_estimate(tmp_path):
    world = World(tmp_path)
    models = Models(default=Script(*lead_calls("Alpha"), RuntimeError("read timed out")))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))

    assert run.status == "failed" and "read timed out" in run.error
    answered, lost = model_rows(runner, run.id)
    assert (answered.counted, answered.cost_usd) == (True, pytest.approx(0.0001))
    # The request may have reached the provider and been billed: the estimate, never $0.
    assert lost.counted and lost.cost_usd > OUTPUT_USD
    assert "charged the estimate" in lost.summary and "read timed out" in lost.summary
    assert run.cost_usd == pytest.approx(0.0001 + lost.cost_usd)
    cost, total, steps, counted = cost_and_sum(world, run.id)
    assert cost == total and steps == counted == 2


def test_model_call_that_never_left_is_not_charged(tmp_path):
    world = World(tmp_path)
    models = Models(default=Script(httpx.ConnectError("no route to host")))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))
    assert run.status == "failed"
    (row,) = model_rows(runner, run.id)
    assert (row.counted, row.cost_usd) == (True, 0.0) and "charged" not in row.summary
    assert cost_and_sum(world, run.id) == (0.0, 0.0, 1, 1)


def test_model_call_cancelled_in_flight_is_charged_its_estimate_and_keeps_its_step(tmp_path):
    world = World(tmp_path)
    reached, release = threading.Event(), threading.Event()

    def slow(messages):
        reached.set()
        release.wait(10)
        return say("too late")

    models = Models(default=Script(*lead_calls("Alpha"), slow, *lead_calls("Beta"), say("done")))
    runner = world.runner(models)
    run = runner.start(CLIENT, "toy_leads", {"count": 2})

    async def cancel_mid_call():
        task = asyncio.ensure_future(runner.execute(run.id))
        while not reached.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return "cancelled"
        finally:
            release.set()

    assert go(cancel_mid_call()) == "cancelled"
    run = runner.run(run.id)
    assert run.status == "interrupted"
    answered, lost = model_rows(runner, run.id)
    assert lost.counted and lost.cost_usd > OUTPUT_USD and "charged the estimate" in lost.summary
    assert run.cost_usd == pytest.approx(answered.cost_usd + lost.cost_usd)
    # The stored step count is the number of admitted calls, so a restart cannot win a step back.
    cost, total, steps, counted = cost_and_sum(world, run.id)
    assert cost == total and steps == counted == 2

    done = go(runner.resume(run.id))
    assert done.status == "done" and done.steps == 2 + 2


def test_sync_model_call_follows_the_same_rule(bench):
    b = bench()
    request = request_of("hello")
    estimate = b.guard.estimate(request)

    def calling(script):
        model = ScriptedModel(script=script, input_tokens=MILLION)
        return lambda req: model.invoke(req.messages, config={"callbacks": [b.tracker]})

    # A reply: the real cost, the reservation given back, nothing counted twice.
    b.guard.wrap_model_call(request, calling(Script(say("hi"))))
    assert b.tracker.total_cost() == pytest.approx(0.10) and b.tracker.reserved_usd() == 0.0
    # An error after the request may have left: the estimate.
    with pytest.raises(RuntimeError):
        b.guard.wrap_model_call(request, calling(Script(RuntimeError("502 bad gateway"))))
    assert b.tracker.total_cost() == pytest.approx(0.10 + estimate) and b.tracker.reserved_usd() == 0.0
    # A connect error (also when the SDK wraps it), and a call that was never started: nothing.
    wrapped = RuntimeError("Connection error.")
    wrapped.__cause__ = httpx.ConnectTimeout("timed out")
    for error in (httpx.ConnectError("refused"), wrapped):
        with pytest.raises(type(error)):
            b.guard.wrap_model_call(request, calling(Script(error)))

    def never_started(req):
        raise ValueError("a bug before the request")

    with pytest.raises(ValueError):
        b.guard.wrap_model_call(request, never_started)
    assert b.tracker.total_cost() == pytest.approx(0.10 + estimate) and b.tracker.reserved_usd() == 0.0

    rows = b.rows()
    assert [(row.counted, row.cost_usd) for row in rows] == [
        (True, 0.1), (True, estimate), (True, 0.0), (True, 0.0), (True, 0.0)]
    assert "charged the estimate" in rows[1].summary and "502 bad gateway" in rows[1].summary
    run = b.store.get_run(b.run.id)
    assert run.steps == b.ledger.steps == 5 and run.cost_usd == pytest.approx(0.10 + estimate)


def test_async_model_call_cancelled_before_any_callback_is_charged_once(bench):
    b = bench()
    request = request_of("hello")
    estimate = b.guard.estimate(request)
    started = threading.Event()

    def blocking(messages):
        started.set()
        threading.Event().wait(0.5)
        return say("too late")

    model = ScriptedModel(script=Script(blocking))

    async def handler(req):
        return await model.ainvoke(req.messages, config={"callbacks": [b.tracker]})

    async def scenario():
        task = asyncio.ensure_future(b.guard.awrap_model_call(request, handler))
        while not started.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.7)  # the abandoned provider thread ends; nothing more may be recorded

    asyncio.run(scenario())
    (row,) = b.rows()
    assert (row.counted, row.cost_usd) == (True, estimate) and "charged the estimate" in row.summary
    assert b.tracker.total_cost() == pytest.approx(estimate) and b.tracker.reserved_usd() == 0.0


def test_call_outside_the_guard_that_fails_in_flight_is_charged_its_estimate(bench):
    b = bench()
    model = ScriptedModel(script=Script(RuntimeError("stream closed"), httpx.ConnectError("refused")))
    with pytest.raises(RuntimeError):
        model.invoke("summarize this", config={"callbacks": [b.tracker]})
    with pytest.raises(httpx.ConnectError):
        model.invoke("summarize this", config={"callbacks": [b.tracker]})
    sent, not_sent = b.rows()
    assert not sent.counted and sent.cost_usd > OUTPUT_USD and "charged the estimate" in sent.summary
    assert (not_sent.counted, not_sent.cost_usd) == (False, 0.0)
    assert b.tracker.total_cost() == pytest.approx(sent.cost_usd) and b.tracker.reserved_usd() == 0.0
    assert b.ledger.steps == 0


def test_call_outside_the_guard_cancelled_in_flight_is_settled_at_the_end_of_the_segment(tmp_path):
    """A cancelled task ends such a call with no callback at all; the segment's end charges it."""
    world = World(tmp_path, leads_spec(tools=("search", "toy_inner_async")), cards_spec())
    reached, release = threading.Event(), threading.Event()

    def slow(messages):
        reached.set()
        release.wait(10)
        return say("too late")

    world.tools.inner_model = ScriptedModel(script=Script(slow))
    runner = world.runner(Models(default=Script(call("toy_inner_async", text="a long page"), say("done"))))
    run = runner.start(CLIENT, "toy_leads", {"count": 1})

    async def cancel_mid_call():
        task = asyncio.ensure_future(runner.execute(run.id))
        while not reached.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return "cancelled"
        finally:
            release.set()

    assert go(cancel_mid_call()) == "cancelled"
    run = runner.run(run.id)
    assert run.status == "interrupted"
    lead_call, inner = model_rows(runner, run.id)
    assert lead_call.counted and not inner.counted
    assert inner.cost_usd > OUTPUT_USD and "charged the estimate" in inner.summary
    cost, total, steps, counted = cost_and_sum(world, run.id)
    assert cost == total == pytest.approx(lead_call.cost_usd + inner.cost_usd) and steps == counted == 1


def test_settling_open_calls_twice_charges_once(bench):
    b = bench()
    started = threading.Event()

    def blocking(messages):
        started.set()
        threading.Event().wait(0.3)
        return say("too late")

    model = ScriptedModel(script=Script(blocking))

    async def scenario():
        task = asyncio.ensure_future(model.ainvoke("summarize this", config={"callbacks": [b.tracker]}))
        while not started.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert b.tracker.reserved_usd() > OUTPUT_USD and b.rows() == []  # nothing has reported the call
    b.tracker.settle_open_calls()
    b.tracker.settle_open_calls()
    (row,) = b.rows()
    assert not row.counted and row.cost_usd > OUTPUT_USD and "charged the estimate" in row.summary
    assert b.tracker.reserved_usd() == 0.0 and b.tracker.total_cost() == pytest.approx(row.cost_usd)


# ---- 4. the estimate and Arabic ---------------------------------------------------------------

# Fully vowelled Arabic: every letter carries a diacritic, each its own code point and, in
# the tokenizers measured for such text, often its own token.
VOWELLED = "بِسْمِ اللَّهِ الرَّحْمَٰنِ الرَّحِيمِ نَبِيعُ قَهْوَةً مُخْتَصَّةً طَازَجَةً "


def test_estimate_reserves_at_least_one_token_for_every_arabic_character(bench):
    b = bench()
    text = VOWELLED * 400
    non_space = sum(1 for ch in text if ch != " ")
    assert non_space > 20_000

    estimate = b.guard.estimate(request_of(text, system=VOWELLED * 50))
    system_chars = sum(1 for ch in VOWELLED * 50 if ch != " ")
    one_token_per_character = (non_space + system_chars) * HAIKU.input / MILLION
    assert estimate >= one_token_per_character + OUTPUT_USD

    # Latin text is estimated as before: two characters per token.
    latin = "fresh specialty coffee " * 1000
    two_per_token = len(latin) / 2 * HAIKU.input / MILLION + OUTPUT_USD
    assert b.guard.estimate(request_of(latin)) == pytest.approx(two_per_token)
    # Mixed text is the sum of its parts.
    mixed = b.guard.estimate(request_of(latin + text))
    assert mixed == pytest.approx(b.guard.estimate(request_of(latin)) + b.guard.estimate(request_of(text))
                                  - OUTPUT_USD)


def test_call_outside_the_guard_is_estimated_by_the_same_rule(bench):
    text = VOWELLED * 400
    non_space = sum(1 for ch in text if ch != " ")
    needed = non_space * HAIKU.input / MILLION + OUTPUT_USD
    # A budget that two characters per token would pass, and one token per character does not.
    b = bench(budget_usd=needed * 0.8)
    script = Script(say("summary"))
    with pytest.raises(GoalCallRefused):
        ScriptedModel(script=script).invoke(text, config={"callbacks": [b.tracker]})
    assert script.calls == [] and b.ledger.park_requested


def test_arabic_toy_run_still_fits_its_budget(tmp_path):
    world = World(tmp_path, answers=ARABIC_ANSWERS)
    lead = Script(call("save_toy_lead", company="مقهى النيل", source_url="https://example.com/nile",
                       note=VOWELLED * 20), say("تم"))
    runner = world.runner(Models(default=lead))
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))
    assert run.status == "done" and run.cost_usd < 0.01
