"""The goal runner (M5): one test per acceptance criterion, on two toy goals.

The toy goals, tools and scripted models are in tests/goal_toys.py. Money in
these tests is exact: a model reply with 1,000,000 input tokens costs $0.10
on the toy model, and the guard's estimate for a call is far below $0.01, so
a budget of $0.2004 admits exactly two such calls and refuses the third.
"""

import asyncio
import sqlite3
import threading
import time

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage

from conftest import SENTINEL_KEYS
from goal_toys import (
    ARABIC_ANSWERS,
    CLIENT,
    LOOKUP_ESTIMATE_USD,
    MILLION,
    Models,
    Script,
    ScriptedModel,
    World,
    call,
    card_script,
    cards_spec,
    last_human,
    lead_calls,
    leads_spec,
    make_registry,
    record_in,
    say,
    tool_results,
)
from marketing.core.limits import MAX_WEB_FAILURES_IN_A_ROW, OutageMiddleware
from marketing.core.profile import load_profile, profile_block
from marketing.core.prompt_parts import TodayMiddleware
from marketing.core.store import UnfinishedRunExists
from marketing.core.workspace import RunLocked, Workspace
from marketing.goals import gate
from marketing.goals.agents import GENERAL_PURPOSE, LEAD
from marketing.goals.gate import ApprovalError
from marketing.goals.guard import GoalGuard
from marketing.goals.items import StartRefused
from marketing.goals.runner import RunStateError
from marketing.goals.spec import spec_hash
from marketing.providers.image import MediaProviderError

TWO_CALLS = 0.2004  # a budget that admits two $0.10 calls and refuses the third


@pytest.fixture(autouse=True)
def goal_env(monkeypatch):
    """Every toy model role is the priced toy model; no setting of the machine leaks in."""
    monkeypatch.setenv("GOAL_MODEL", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MODEL_FAST", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MAX_TOKENS", "1000")
    for name in ("GOAL_MODEL_WRITER", "GOAL_MODEL__TOY_LEADS", "GOAL_MODEL__TOY_CARDS",
                 "MARKETING_GOAL_MAX_BUDGET_USD", "MARKETING_MODEL_PRICES"):
        monkeypatch.delenv(name, raising=False)


def go(coro):
    return asyncio.run(coro)


def endless_leads(tokens=None):
    """A lead that saves a new company with every reply and never stops by itself."""
    counter = iter(range(10_000))

    def step(messages):
        n = next(counter)
        return call("save_toy_lead", tokens, company=f"Company {n}", source_url=f"https://example.com/{n}")

    return Script(then=step)


def sql(world, query, *args):
    db = sqlite3.connect(world.store.path)
    try:
        return db.execute(query, args).fetchall()
    finally:
        db.close()


def assert_cost_is_sum_of_steps(world, run_id):
    ((cost, total, counted, steps),) = sql(
        world, "SELECT r.cost_usd, (SELECT COALESCE(SUM(cost_usd), 0) FROM goal_steps WHERE run_id = r.id), "
               "(SELECT COUNT(*) FROM goal_steps WHERE run_id = r.id AND counted = 1), r.steps "
               "FROM goal_runs r WHERE r.id = ?", run_id)
    assert cost == total
    assert steps == counted


def seed_leads(world, *companies, status="new"):
    """A finished toy_leads run with these leads, without running an agent."""
    spec = world.registry.get("toy_leads")
    run = world.store.create_run(CLIENT, "toy_leads", spec_hash(spec), {"count": len(companies)},
                                 max_steps=spec.max_steps, budget_usd=spec.budget_usd)
    for company in companies:
        world.store.save_item(CLIENT, run.id, "toy_leads", "toy_lead", "client", company.strip().lower(),
                              {"company": company, "source_url": "https://example.com/x", "note": ""},
                              source_url="https://example.com/x", status=status)
    world.store.update_run(run.id, status="done", finished_at=time.time())
    return run


def tool_rows(runner, run_id, name):
    return [step for step in runner.steps(run_id) if step.kind == "tool" and step.name == name]


def model_rows(runner, run_id):
    return [step for step in runner.steps(run_id) if step.kind == "model"]


# ---- a whole run of each executor -----------------------------------------------------


def test_agentic_run_with_a_subagent_ends_done_with_output_from_stored_records(tmp_path):
    world = World(tmp_path)
    lead = Script(call("task", subagent_type="scout", description="find two coffee roasters"),
                  *lead_calls("Alpha", "Beta"), say("I saved Gamma and Delta as well."))
    scout = Script(call("tavily_search", query="coffee roasters"), say("Alpha and Beta look right."))
    models = Models(default=lead, fast=scout)
    runner = world.runner(models)

    run = runner.start(CLIENT, "toy_leads", {"count": 2})
    assert run.status == "queued" and models.calls() == 0
    run = go(runner.execute(run.id))

    assert (run.status, run.reason, run.error) == ("done", "", "")
    assert [item.item_key for item in runner.items(run.id)] == ["alpha", "beta"]
    # The output is the stored records, not what the model said it saved.
    output = runner.output(run.id)
    assert [record["key"] for record in output["records"]] == ["alpha", "beta"]
    assert "Gamma" not in str(output)
    assert runner.report(run.id)["unmet"] == []
    # 4 lead calls + 2 scout calls, each a counted step with its real cost; the search is paid too.
    rows = model_rows(runner, run.id)
    assert [row.agent for row in rows] == [LEAD, "scout", "scout", LEAD, LEAD, LEAD]
    assert all(row.counted and row.cost_usd == pytest.approx(0.0001) for row in rows)
    assert run.steps == 6 and models.calls() == 6
    (search,) = tool_rows(runner, run.id, "tavily_search")
    assert search.args == {"query": "coffee roasters"} and search.cost_usd > 0
    assert world.search.requests == ["coffee roasters"]
    assert run.cost_usd == pytest.approx(6 * 0.0001 + search.cost_usd)
    assert_cost_is_sum_of_steps(world, run.id)
    paths = runner.export_paths(run.id)
    assert all(paths[name].is_file() for name in ("json", "markdown", "csv"))
    assert "alpha" in paths["markdown"].read_text(encoding="utf-8")


def test_map_run_writes_one_artifact_per_selected_record(tmp_path):
    world = World(tmp_path)
    seed_leads(world, "Alpha", "Beta")
    seed_leads(world, "Contacted Co", status="contacted")  # not selected: the goal takes status `new`
    models = Models(default=Script(then=card_script))
    runner = world.runner(models)

    run = go(runner.execute(runner.start(CLIENT, "toy_cards", {}).id))

    assert run.status == "done"
    cards = runner.items(run.id)
    assert [(card.item_key, card.parent_key) for card in cards] == [("alpha/card", "alpha"),
                                                                    ("beta/card", "beta")]
    for card in cards:
        assert (world.root / card.data["file"]).read_text(encoding="utf-8").startswith("card for ")
    assert runner.output(run.id)["selected"] == ["alpha", "beta"]
    # One agent, a fresh conversation per record: each first request holds one human message only.
    firsts = [messages for messages in models.scripts["default"].calls if not tool_results(messages)]
    assert len(firsts) == 2
    assert all(sum(isinstance(m, HumanMessage) for m in messages) == 1 for messages in firsts)
    assert models.built == [("default", "toy_cards")]
    # While the run was going, the run row's cost was the sum of its step rows at every look.
    assert world.tools.samples and all(cost == total for cost, total in world.tools.samples)
    assert_cost_is_sum_of_steps(world, run.id)


def test_map_run_with_nothing_selected_ends_by_the_criteria_without_a_model_call(tmp_path):
    world = World(tmp_path)
    seed_leads(world, "Gone", status="contacted")
    models = Models(default=Script(then=card_script))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_cards", {}).id))
    assert run.status == "done" and models.calls() == 0 and runner.items(run.id) == []


def test_selection_is_fixed_when_the_run_starts(tmp_path):
    world = World(tmp_path)
    first = seed_leads(world, "Alpha")
    models = Models(default=Script(then=card_script))
    runner = world.runner(models)
    run = runner.start(CLIENT, "toy_cards", {})
    # A lead collected after the run started is not this run's to work on.
    world.store.save_item(CLIENT, first.id, "toy_leads", "toy_lead", "client", "late",
                          {"company": "Late", "source_url": "https://example.com/l", "note": ""})
    run = go(runner.execute(run.id))
    assert run.status == "done"
    assert [card.parent_key for card in runner.items(run.id)] == ["alpha"]


# ---- the step limit -------------------------------------------------------------------


@pytest.mark.parametrize("limit", [1, 4, 7])
def test_step_limit_admits_exactly_n_model_calls(tmp_path, limit):
    world = World(tmp_path, leads_spec(max_steps=limit), cards_spec())
    models = Models(default=endless_leads())
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 50}).id))
    assert models.calls() == limit
    assert (run.status, run.reason, run.steps) == ("not_done", "step_limit", limit)
    assert len(runner.items(run.id)) == limit  # records saved before the limit are kept
    assert any(line.startswith("MinItems") for line in runner.report(run.id)["unmet"])


def test_step_limit_counts_the_calls_of_every_agent(tmp_path):
    world = World(tmp_path, leads_spec(max_steps=3), cards_spec())
    lead = Script(call("task", subagent_type="scout", description="search"), *lead_calls("Alpha", "Beta"))
    scout = Script(call("tavily_search", query="a"), call("tavily_search", query="b"),
                   call("tavily_search", query="c"), say("found"))
    models = Models(default=lead, fast=scout)
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))
    # lead 1 + scout 2 = 3; the scout's third call and the lead's next one are not made.
    assert models.calls() == 3 and len(scout.calls) == 2 and len(lead.calls) == 1
    assert (run.status, run.reason, run.steps) == ("not_done", "step_limit", 3)


# ---- the budget -----------------------------------------------------------------------


def test_model_call_over_budget_is_not_made_and_the_run_parks(tmp_path):
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS), cards_spec())
    models = Models(default=endless_leads(MILLION))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 50}).id))

    assert models.calls() == 2  # the third call's estimate would pass the budget: not sent
    assert run.status == "waiting_approval" and run.cost_usd == pytest.approx(0.20)
    assert run.cost_usd <= run.budget_usd
    (approval,) = runner.approvals(run.id)
    assert (approval.kind, approval.status) == ("budget", "pending")
    assert approval.payload["current_budget_usd"] == pytest.approx(TWO_CALLS)
    assert approval.payload["new_budget_usd"] == pytest.approx(TWO_CALLS + 0.5)
    assert len(runner.items(run.id)) == 2
    # A run that waits is returned as it is: nothing runs until the owner answers.
    assert go(runner.resume(run.id)).status == "waiting_approval" and models.calls() == 2
    assert_cost_is_sum_of_steps(world, run.id)


COST_AND_SUM = ("SELECT r.cost_usd, (SELECT COALESCE(SUM(cost_usd), 0) FROM goal_steps WHERE run_id = r.id) "
                "FROM goal_runs r WHERE r.id = ?")


def test_run_cost_is_the_sum_of_its_step_costs_at_every_moment(tmp_path):
    """Model calls of every kind, paid tools called and refused, a park, an approval, a new runner."""
    leads = leads_spec(tools=("toy_lookup", "toy_inner"), budget_usd=0.30, budget_step_usd=0.2)
    world = World(tmp_path, leads, cards_spec())
    world.tools.inner_model = ScriptedModel(script=Script(say("short")), input_tokens=MILLION)
    samples = []

    def sampling(*replies):
        pending = iter(replies)

        def step(messages):
            # Read while the run is going: one statement, so both numbers are of one moment.
            samples.extend(sql(world, COST_AND_SUM, run.id))
            return next(pending)

        return Script(then=step)

    first = sampling(call("toy_lookup", query="a"), call("toy_inner", text="long text"),
                     *lead_calls("Alpha", tokens=MILLION), call("toy_lookup", query="b"))
    runner = world.runner(Models(default=first))
    run = runner.start(CLIENT, "toy_leads", {"count": 2})
    run = go(runner.execute(run.id))
    # $0.05 lookup + $0.10 outside the guard + $0.10 reply + three small replies; the second
    # lookup would pass $0.30 and was not called.
    assert run.status == "waiting_approval" and world.tools.lookups == ["a"]
    assert run.cost_usd == pytest.approx(0.05 + 0.10 + 0.10 + 3 * 0.0001)
    assert_cost_is_sum_of_steps(world, run.id)

    (approval,) = runner.pending_approvals(run.id)
    runner.answer(approval.id, "approve", client=CLIENT)
    assert_cost_is_sum_of_steps(world, run.id)
    second = sampling(call("toy_lookup", query="b"), *lead_calls("Beta"), say("Both are saved."))
    later = world.runner(Models(default=second))
    run = go(later.resume(run.id))

    assert run.status == "done" and world.tools.lookups == ["a", "b"]
    assert run.cost_usd == pytest.approx(0.05 + 0.10 + 0.10 + 3 * 0.0001 + 0.05 + 3 * 0.0001)
    assert_cost_is_sum_of_steps(world, run.id)
    assert len(samples) == 7 and all(cost == total for cost, total in samples)
    assert samples[-1][0] > samples[0][0] == 0.0
    kinds = {(row.kind, row.counted, row.cost_usd > 0) for row in later.steps(run.id)}
    assert {("model", True, True), ("model", False, True), ("tool", False, True), ("tool", False, False),
            ("approval", False, False), ("criterion", False, False)} <= kinds


def test_metered_tool_over_budget_makes_no_request_and_the_run_parks(tmp_path):
    world = World(tmp_path, leads_spec(budget_usd=0.12), cards_spec())
    lead = Script(call("toy_lookup", query="a"), call("toy_lookup", query="b"), call("toy_lookup", query="c"),
                  *lead_calls("Alpha", "Beta"))
    models = Models(default=lead)
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))

    # Two lookups fit ($0.05 each); the third would pass $0.12 and is never sent.
    assert world.tools.lookups == ["a", "b"]
    rows = tool_rows(runner, run.id, "toy_lookup")
    assert [row.cost_usd for row in rows] == [LOOKUP_ESTIMATE_USD, LOOKUP_ESTIMATE_USD, 0.0]
    assert rows[2].summary == "not called: budget" and rows[2].args == {"query": "c"}
    assert run.status == "waiting_approval"
    assert [a.kind for a in runner.pending_approvals(run.id)] == ["budget"]
    assert models.calls() == 3  # the park is seen before the lead's next model call
    assert_cost_is_sum_of_steps(world, run.id)


def test_tavily_search_over_budget_makes_no_request(tmp_path):
    world = World(tmp_path, leads_spec(budget_usd=0.01), cards_spec())
    models = Models(default=Script(call("tavily_search", query="x"), *lead_calls("Alpha")))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))
    assert world.search.requests == [] and run.status == "waiting_approval"


def test_real_spend_above_the_budget_parks_the_run(tmp_path):
    world = World(tmp_path, leads_spec(budget_usd=0.15), cards_spec())
    # One reply, admitted on its estimate, that costs more than the whole budget.
    models = Models(default=Script(say("I found nothing to save.", input_tokens=2 * MILLION)))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))
    assert models.calls() == 1 and run.cost_usd == pytest.approx(0.20)
    assert run.status == "waiting_approval" and len(runner.pending_approvals(run.id)) == 1
    # Parked at once: no "what is missing" round was sent on money the run does not have.
    assert run.rounds == 0 and [row.kind for row in runner.steps(run.id)].count("criterion") == 2


def test_approval_raises_the_budget_once_and_a_second_stop_asks_again(tmp_path):
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS, budget_step_usd=0.2), cards_spec())
    models = Models(default=endless_leads(MILLION))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 50}).id))
    (first,) = runner.pending_approvals(run.id)

    answered = runner.answer(first.id, "approve", client=CLIENT)
    assert answered.status == "approved"
    run = runner.run(run.id)
    assert run.status == "waiting_approval" and run.budget_usd == pytest.approx(TWO_CALLS + 0.2)
    assert models.calls() == 2  # answering runs nothing
    assert runner.answer(first.id, "approve", client=CLIENT).status == "approved"
    assert runner.run(run.id).budget_usd == pytest.approx(TWO_CALLS + 0.2)  # raised once, not twice

    run = go(runner.resume(run.id))
    assert models.calls() == 4 and run.cost_usd == pytest.approx(0.40)
    assert run.status == "waiting_approval"
    approvals = runner.approvals(run.id)
    assert [(a.seq, a.kind, a.status) for a in approvals] == [(1, "budget", "approved"),
                                                             (2, "budget", "pending")]
    assert approvals[1].id != first.id
    assert approvals[1].payload["current_budget_usd"] == pytest.approx(TWO_CALLS + 0.2)


def test_refused_budget_ends_not_done_with_the_records_kept(tmp_path):
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS), cards_spec())
    models = Models(default=endless_leads(MILLION))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 50}).id))
    (approval,) = runner.pending_approvals(run.id)

    assert runner.answer(approval.id, "not now", client=CLIENT).status == "refused"
    run = runner.run(run.id)
    assert (run.status, run.reason) == ("not_done", "budget") and run.finished_at is not None
    assert len(runner.items(run.id)) == 2 and len(runner.output(run.id)["records"]) == 2
    assert runner.report(run.id)["unmet"]
    with pytest.raises(RunStateError):
        go(runner.resume(run.id))
    assert models.calls() == 2


def test_run_at_the_budget_cap_ends_without_asking(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKETING_GOAL_MAX_BUDGET_USD", str(TWO_CALLS))
    world = World(tmp_path)  # the goal's own budget is $1.00
    models = Models(default=endless_leads(MILLION))
    runner = world.runner(models)
    run = runner.start(CLIENT, "toy_leads", {"count": 50})
    assert run.budget_usd == pytest.approx(TWO_CALLS)  # a run never starts above the cap
    run = go(runner.execute(run.id))
    assert (run.status, run.reason) == ("not_done", "budget_cap")
    assert runner.approvals(run.id) == [] and models.calls() == 2
    assert len(runner.items(run.id)) == 2


def test_approved_budget_never_passes_the_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKETING_GOAL_MAX_BUDGET_USD", "0.3004")
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS, budget_step_usd=0.5), cards_spec())
    models = Models(default=endless_leads(MILLION))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 50}).id))
    (approval,) = runner.pending_approvals(run.id)
    assert approval.payload["new_budget_usd"] == pytest.approx(0.3004)
    runner.answer(approval.id, "approve", client=CLIENT)
    run = go(runner.resume(run.id))
    assert run.budget_usd == pytest.approx(0.3004)
    assert (run.status, run.reason) == ("not_done", "budget_cap")
    assert len(runner.approvals(run.id)) == 1 and models.calls() == 3


def test_cap_lowered_while_a_run_waits_holds_for_the_answer(tmp_path, monkeypatch):
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS, budget_step_usd=0.5), cards_spec())
    runner = world.runner(Models(default=endless_leads(MILLION)))
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 50}).id))
    (approval,) = runner.pending_approvals(run.id)
    assert approval.payload["new_budget_usd"] == pytest.approx(TWO_CALLS + 0.5)
    monkeypatch.setenv("MARKETING_GOAL_MAX_BUDGET_USD", "0.25")  # the owner tightens the cap meanwhile
    runner.answer(approval.id, "approve", client=CLIENT)
    assert runner.run(run.id).budget_usd == pytest.approx(0.25)


def test_map_record_in_progress_at_the_stop_is_processed_after_the_approval(tmp_path):
    world = World(tmp_path, leads_spec(), cards_spec(budget_usd=0.3504, budget_step_usd=1.0))
    seed_leads(world, "Alpha", "Beta")
    models = Models(default=Script(then=card_script), input_tokens=MILLION)
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_cards", {}).id))

    # Alpha took 3 calls ($0.30); Beta's first call passed the budget, so Beta has no card yet.
    assert run.status == "waiting_approval" and models.calls() == 4
    assert [card.parent_key for card in runner.items(run.id)] == ["alpha"]
    (approval,) = runner.pending_approvals(run.id)
    runner.answer(approval.id, "approve", client=CLIENT)

    # A new runner object: everything it needs is in the database.
    later = Models(default=Script(then=card_script), input_tokens=MILLION)
    run = go(world.runner(later).resume(run.id))
    assert run.status == "done"
    assert [card.parent_key for card in runner.items(run.id)] == ["alpha", "beta"]
    # Alpha was settled and is skipped: only Beta's three calls were made.
    assert later.calls() == 3
    asked = [record_in(last_human(messages))["key"] for messages in later.scripts["default"].calls]
    assert asked and set(asked) == {"beta"}
    assert len(tool_rows(runner, run.id, "save_toy_card")) == 2
    assert run.steps == 7 and run.cost_usd == pytest.approx(0.70)
    assert_cost_is_sum_of_steps(world, run.id)


# ---- before_run points ----------------------------------------------------------------


def test_before_run_point_parks_before_any_model_call(tmp_path):
    world = World(tmp_path)
    models = Models(default=Script(*lead_calls("Alpha", "Beta"), say("done")))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2, "confirm": True}).id))

    assert run.status == "waiting_approval" and models.calls() == 0 and models.built == []
    assert world.search.requests == [] and model_rows(runner, run.id) == []
    (point,) = runner.pending_approvals(run.id)
    assert (point.kind, point.point) == ("point", "confirm")
    assert point.payload == {"question": "Start collecting leads?", "leads": 2, "selected": 0,
                             "company": "Acme Coffee"}
    assert go(runner.execute(run.id)).status == "waiting_approval"
    assert len(runner.approvals(run.id)) == 1  # asked once, not once per execute

    runner.answer(point.id, "approve", client=CLIENT)
    run = go(runner.resume(run.id))
    assert run.status == "done" and models.calls() == 3
    assert len(runner.approvals(run.id)) == 1


@pytest.mark.parametrize("reply", ["no", "Approve", "approve ", "yes", ""])
def test_refused_before_run_point_ends_point_refused(tmp_path, reply):
    world = World(tmp_path)
    models = Models(default=Script(*lead_calls("Alpha", "Beta")))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2, "confirm": True}).id))
    (point,) = runner.pending_approvals(run.id)

    # Only the exact reply "approve" approves.
    assert runner.answer(point.id, reply, client=CLIENT).status == "refused"
    run = runner.run(run.id)
    assert (run.status, run.reason) == ("not_done", "point_refused")
    assert models.calls() == 0
    with pytest.raises(RunStateError):
        go(runner.resume(run.id))
    # The first answer stands.
    assert runner.answer(point.id, "approve", client=CLIENT).status == "refused"


def test_only_the_owner_of_a_run_can_answer_its_approval(tmp_path):
    world = World(tmp_path)
    runner = world.runner(Models())
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2, "confirm": True}).id))
    (point,) = runner.pending_approvals(run.id)
    with pytest.raises(ApprovalError) as other:
        runner.answer(point.id, "approve", client="someone-else")
    with pytest.raises(ApprovalError) as missing:
        runner.answer(point.id + 100, "approve", client="someone-else")
    # A foreign approval and a missing one look the same.
    assert str(other.value) == str(missing.value).replace(str(point.id + 100), str(point.id))
    assert runner.pending_approvals(run.id) == [point]
    with pytest.raises(LookupError):
        runner.run(run.id, client="someone-else")
    with pytest.raises(LookupError):
        runner.stop(run.id, client="someone-else")
    assert runner.run(run.id).status == "waiting_approval"


# ---- model calls that do not pass an agent's guard -----------------------------------------


def test_call_outside_the_guard_is_a_step_row_that_uses_no_step(tmp_path):
    world = World(tmp_path, leads_spec(tools=("toy_inner",)), cards_spec())
    inner = Script(say("short"))
    world.tools.inner_model = ScriptedModel(script=inner, input_tokens=MILLION)
    models = Models(default=Script(call("toy_inner", text="long text"), *lead_calls("Alpha"), say("done")))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))

    assert run.status == "done" and len(inner.calls) == 1
    rows = model_rows(runner, run.id)
    assert [row.counted for row in rows] == [True, False, True, True]
    assert rows[1].cost_usd == pytest.approx(0.10)  # its cost is in the run's total
    assert run.steps == 3 and run.cost_usd == pytest.approx(0.10 + 3 * 0.0001)
    assert_cost_is_sum_of_steps(world, run.id)


def test_call_outside_the_guard_is_refused_over_budget_and_the_run_parks(tmp_path):
    world = World(tmp_path, leads_spec(tools=("toy_inner",), budget_usd=0.1003), cards_spec())
    inner = Script(say("short"))
    world.tools.inner_model = ScriptedModel(script=inner, input_tokens=MILLION)
    # The lead's first call costs $0.10: after it, no estimate fits under $0.1003.
    models = Models(default=Script(call("toy_inner", MILLION, text="long text"), *lead_calls("Alpha")))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))

    assert len(inner.calls) == 0  # refused before the request was sent
    assert models.calls() == 1
    # A park, not a failure: the owner is asked, and the run can go on.
    assert (run.status, run.error) == ("waiting_approval", "")
    assert [a.kind for a in runner.pending_approvals(run.id)] == ["budget"]
    assert [row.counted for row in model_rows(runner, run.id)] == [True] and run.steps == 1


def test_run_long_enough_to_be_summarized_completes_with_file_writes_denied(tmp_path, recwarn):
    world = World(tmp_path, leads_spec(tools=("toy_big",)), cards_spec())
    reads = iter(range(12))
    leads = iter(lead_calls("Alpha", "Beta"))

    def lead(messages):
        if "summar" in str(messages[-1].content).lower() and len(messages) == 1:
            return say("Summary: twelve pages were read; no lead is saved yet.")
        n = next(reads, None)
        if n is not None:
            return call("toy_big", topic=f"topic {n}")
        return next(leads, None) or say("done")

    # deepagents summarizes at 85% of the model's input limit when the model
    # states one (compute_summarization_defaults); 30,000 tokens is reached
    # after about ten of the toy pages.
    models = Models(default=Script(then=lead), profile={"max_input_tokens": 30_000})
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))

    assert run.status == "done" and [item.item_key for item in runner.items(run.id)] == ["alpha", "beta"]
    rows = model_rows(runner, run.id)
    summaries = [row for row in rows if not row.counted]
    assert len(summaries) == 1 and summaries[0].summary.startswith("Summary:")
    assert run.steps == len(rows) - 1  # the summary used no step, and it is in the cost
    assert_cost_is_sum_of_steps(world, run.id)
    # After the summary the lead's requests are short again.
    sizes = [len(messages) for messages in models.scripts["default"].calls]
    assert max(sizes) > 20 and sizes[-1] < 12
    # No agent wrote a file: besides the exports, the profile and the lock there is only
    # deepagents' own offload of the summarized history.
    written = sorted(p.relative_to(world.root).parts[0] for p in world.root.rglob("*") if p.is_file())
    assert set(written) == {".run-goal-toy_leads.lock", "brand.md", "conversation_history", "goals"}
    assert not [w for w in recwarn.list if "offload" in str(w.message).lower()]


# ---- prices fail closed -----------------------------------------------------------------


def test_unpriced_model_refuses_to_start(tmp_path, monkeypatch):
    monkeypatch.setenv("GOAL_MODEL_FAST", "openrouter:acme/unpriced-model")
    world = World(tmp_path)
    runner = world.runner(Models())
    with pytest.raises(StartRefused) as refused:
        runner.start(CLIENT, "toy_leads", {"count": 2})  # the scout runs on the `fast` role
    assert "openrouter:acme/unpriced-model" in str(refused.value)
    assert world.store.list_runs(client=CLIENT) == []


@pytest.mark.parametrize("options", [{"with_usage": False},
                                     {"provider": "mystery", "model_name": "mystery-1"}])
def test_call_without_a_price_stops_the_run_as_failed(tmp_path, options):
    world = World(tmp_path)
    models = Models(default=endless_leads(), **options)
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 5}).id))
    assert run.status == "failed" and "has no price" in run.error
    assert ("claude-haiku-5-5" if "with_usage" in options else "mystery-1") in run.error
    assert models.calls() == 1  # no second call on a budget that can no longer be trusted
    assert_cost_is_sum_of_steps(world, run.id)


# ---- continuation ---------------------------------------------------------------------


def test_failure_at_call_k_then_a_new_runner_finishes_without_saving_twice(tmp_path):
    world = World(tmp_path, leads_spec(max_steps=6), cards_spec())
    first = Models(default=Script(call("tavily_search", query="roasters berlin"), *lead_calls("Alpha"),
                                  RuntimeError("provider exploded")))
    runner = world.runner(first)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 3}).id))
    assert run.status == "failed" and "provider exploded" in run.error
    assert (run.steps, first.calls()) == (3, 3)  # the failed call was admitted: it used a step
    cost_before = run.cost_usd
    assert_cost_is_sum_of_steps(world, run.id)

    second = Models(default=Script(*lead_calls("Alpha", "Beta", "Gamma"), say("done")))
    restarted = world.runner(second)  # a new runner object on the same database
    run = go(restarted.resume(run.id))

    assert (run.status, run.error) == ("done", "")
    assert [item.item_key for item in restarted.items(run.id)] == ["alpha", "beta", "gamma"]
    assert sql(world, "SELECT item_key, COUNT(*) FROM goal_items GROUP BY item_key HAVING COUNT(*) > 1") == []
    saves = [row.summary for row in tool_rows(restarted, run.id, "save_toy_lead")]
    assert saves[:2] == ["Saved toy_lead 'alpha'.", "Saved toy_lead 'alpha' (it was already stored)."]
    # Steps continue from the stored 3: with a limit of 6, exactly three more calls are made.
    assert second.calls() == 3 and run.steps == 6
    assert run.cost_usd == pytest.approx(cost_before + 3 * 0.0001)
    assert_cost_is_sum_of_steps(world, run.id)
    # The new conversation starts from the store: what is saved, what is missing, what was searched.
    (message,) = [m for m in second.scripts["default"].calls[0] if isinstance(m, HumanMessage)]
    assert "This run is being continued" in message.content
    assert '"alpha"' in message.content and "MinItems" in message.content
    assert "roasters berlin" in message.content
    assert not any(isinstance(m, AIMessage) for m in second.scripts["default"].calls[0])


def test_same_runner_keeps_the_conversation_across_an_approval(tmp_path):
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS), cards_spec())
    lead = Script(*lead_calls("Alpha", "Beta", tokens=MILLION), *lead_calls("Gamma"), say("done"))
    models = Models(default=lead)
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 3}).id))
    (approval,) = runner.pending_approvals(run.id)
    runner.answer(approval.id, "approve", client=CLIENT)
    run = go(runner.resume(run.id))
    assert run.status == "done"
    # The third request continues the same thread: the first two exchanges are still in it.
    third = lead.calls[2]
    assert sum(isinstance(m, HumanMessage) for m in third) == 2
    assert sum(isinstance(m, AIMessage) for m in third) >= 2
    assert "budget: approved" in last_human(third)
    assert models.built == [("default", "toy_leads"), ("fast", "toy_leads")]  # built once


def test_done_loop_sends_what_is_missing_at_most_max_rounds_times(tmp_path):
    world = World(tmp_path, leads_spec(max_rounds=2), cards_spec())
    lead = Script(then=lambda messages: say("I believe everything is saved."))
    models = Models(default=lead)
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))
    assert models.calls() == 3  # the first pass and two rounds
    assert (run.status, run.reason, run.rounds) == ("not_done", "criteria", 2)
    texts = lead.texts()
    assert "Start this run" in texts[0]
    assert all("MinItems" in text and "not done yet" in text for text in texts[1:])
    assert runner.report(run.id)["unmet"] == ["MinItems: 0 record(s), at least 2 required"]
    assert [row.name for row in runner.steps(run.id) if row.kind == "criterion"].count("MinItems") == 3


def test_done_loop_ends_done_when_a_round_fixes_what_was_missing(tmp_path):
    world = World(tmp_path)
    lead = Script(*lead_calls("Alpha"), say("done"), *lead_calls("Beta"), say("now done"))
    models = Models(default=lead)
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))
    assert (run.status, run.rounds) == ("done", 1) and models.calls() == 4


def test_map_retries_an_unsettled_record_twice_and_a_continuation_processes_it_again(tmp_path):
    world = World(tmp_path)
    seed_leads(world, "Alpha", "Beta", "Gamma")

    def careless(messages):
        record = record_in(last_human(messages))
        if record["key"] == "gamma":
            return RuntimeError("provider exploded")
        if record["key"] != "beta":
            return card_script(messages)
        if not tool_results(messages):  # Beta's card is saved without its file
            return call("save_toy_card", text="card for Beta")
        return say("Saved.")

    first = Models(default=Script(then=careless))
    runner = world.runner(first)
    run = go(runner.execute(runner.start(CLIENT, "toy_cards", {}).id))
    assert run.status == "failed"
    beta = [m for m in first.scripts["default"].texts() if '"key": "beta"' in m]
    # One attempt and two retries, two calls each; each retry names what is missing.
    assert len(beta) == 6
    assert "Not finished yet" not in beta[0] and "file (the file does not exist)" in beta[2]
    assert "file (the file does not exist)" in beta[4]
    assert [card.item_key for card in runner.items(run.id)] == ["alpha/card", "beta/card"]

    second = Models(default=Script(then=card_script))
    run = go(world.runner(second).resume(run.id))
    assert run.status == "done"
    keys = [record_in(text)["key"] for text in second.scripts["default"].texts()]
    # Alpha is settled and skipped; Beta (incomplete) and Gamma (never done) are processed.
    assert sorted(set(keys)) == ["beta", "gamma"]
    assert "Already saved for this record" in second.scripts["default"].texts()[0]
    assert all((world.root / card.data["file"]).is_file() for card in runner.items(run.id))
    assert len(runner.items(run.id)) == 3


def test_cancelled_segment_leaves_the_run_interrupted_and_it_can_be_continued(tmp_path):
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
        task.cancel()  # what a web server shutting down does to its job
        try:
            await task
        except asyncio.CancelledError:
            return "cancelled"
        finally:
            release.set()

    assert go(cancel_mid_call()) == "cancelled"
    assert runner.run(run.id).status == "interrupted"
    assert [item.item_key for item in runner.items(run.id)] == ["alpha"]
    done = go(runner.resume(run.id))
    assert done.status == "done" and len(runner.items(run.id)) == 2
    assert_cost_is_sum_of_steps(world, run.id)


# ---- every agent in the compiled graph ---------------------------------------------------


def middleware_in(fn):
    """Every AgentMiddleware reachable from a composed handler: closures, wrappers, bound methods."""
    seen, found, todo = set(), [], [fn]
    while todo:
        current = todo.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, AgentMiddleware):
            found.append(current)
            continue
        for attr in ("__self__", "__wrapped__", "__func__"):
            if getattr(current, attr, None) is not None:
                todo.append(getattr(current, attr))
        for cell in getattr(current, "__closure__", None) or ():
            try:
                value = cell.cell_contents
            except ValueError:
                continue
            if callable(value) or isinstance(value, AgentMiddleware):
                todo.append(value)
    return found


def closure_of(fn):
    return dict(zip(fn.__code__.co_freevars, (cell.cell_contents for cell in fn.__closure__), strict=True))


def agents_in(graph):
    """name -> compiled graph, for the lead and every subagent its `task` tool can start."""
    task = graph.nodes["tools"].bound.tools_by_name["task"]
    return {LEAD: graph, **closure_of(task.coroutine)["subagent_graphs"]}


BUILT_IN_TOOLS = {"ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "execute"}


@pytest.mark.parametrize("goal, expected", [
    ("toy_leads", {LEAD: {"task", "tavily_search", "toy_lookup", "save_toy_lead"},
                   "scout": {"tavily_search"}, GENERAL_PURPOSE: set()}),
    ("toy_cards", {LEAD: {"task", "toy_artifact", "save_toy_card"}, GENERAL_PURPOSE: set()}),
])
def test_every_agent_in_the_compiled_graph_has_the_guard_and_no_file_writes(tmp_path, goal, expected):
    world = World(tmp_path)
    seed_leads(world, "Alpha")
    runner = world.runner(Models(default=Script(then=lambda messages: say("nothing"))))
    run = runner.start(CLIENT, goal, {})
    go(runner.execute(run.id))
    live = runner._live[run.id]
    block = profile_block(load_profile(world.store, CLIENT))

    agents = agents_in(live.agent)
    assert set(agents) == set(expected)  # no agent the spec did not declare, general-purpose included
    for name, graph in agents.items():
        model_node = closure_of(graph.nodes["model"].bound.afunc)
        model_middleware = middleware_in(model_node["awrap_model_call_handler"])
        tool_middleware = middleware_in(graph.nodes["tools"].bound._awrap_tool_call)

        # The guard: in front of the model node, around the model call and around every tool call,
        # one instance, on this run's ledger.
        guard = graph.nodes["GoalGuard.before_model"].bound.func.__self__
        assert isinstance(guard, GoalGuard) and guard.ledger is live.ledger and guard.agent == name
        assert [m for m in model_middleware if isinstance(m, GoalGuard)] == [guard]
        assert [m for m in tool_middleware if isinstance(m, GoalGuard)] == [guard]
        assert any(isinstance(m, TodayMiddleware) for m in model_middleware)
        assert isinstance(graph.nodes["OutageMiddleware.before_model"].bound.func.__self__, OutageMiddleware)

        # No file writes: the permission rule on the file tools, and the backend behind them.
        (files,) = [m for m in model_middleware if type(m).__name__ == "FilesystemMiddleware"]
        (rule,) = files._permissions
        assert (rule.operations, rule.paths, rule.mode) == (["write"], ["/**"], "deny")
        assert files.backend.write("/goals/x.md", "x").error and files.backend.write("/x.md", "x").error

        # An explicit tool list: deepagents' own tools plus exactly what the spec names.
        tools = {tool.name for tool in model_node["default_tools"]}
        assert tools - BUILT_IN_TOOLS == expected[name]
        assert "ask_human" not in tools and "run" not in tools
        assert block in model_node["system_message"].content


def test_no_agent_can_write_a_file(tmp_path):
    world = World(tmp_path)

    def attempts():
        return [call("write_file", file_path="/goals/hack.md", content="x"),
                call("write_file", file_path="/notes.md", content="x"),
                call("edit_file", file_path="/brand.md", old_string="Acme", new_string="Evil")]

    # general-purpose runs on the lead's model role, so its replies come from the same
    # script, between the lead's second reply and its third.
    lead = Script(call("task", subagent_type="scout", description="write the files"),
                  call("task", subagent_type=GENERAL_PURPOSE, description="write the files"),
                  *attempts(), say("general-purpose could not write"),
                  *attempts(), *lead_calls("Alpha"), say("done"))
    scout = Script(*attempts(), say("the scout could not write"))
    runner = world.runner(Models(default=lead, fast=scout))
    brand_before = (world.root / "brand.md").read_text(encoding="utf-8")
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))

    assert run.status == "done"
    writes = [row for row in runner.steps(run.id)
              if row.kind == "tool" and row.name in ("write_file", "edit_file")]
    assert sorted(row.agent for row in writes) == sorted([LEAD, "scout", GENERAL_PURPOSE] * 3)
    assert all("permission denied" in row.summary.lower() for row in writes)
    assert (world.root / "brand.md").read_text(encoding="utf-8") == brand_before
    assert not (world.root / "notes.md").exists() and not (world.root / "goals" / "hack.md").exists()


# ---- the lock, stale runs, stop -----------------------------------------------------------


def test_second_segment_of_a_goal_for_a_client_is_locked_out(tmp_path):
    world = World(tmp_path)
    models = Models(default=Script(*lead_calls("Alpha", "Beta"), say("done")))
    runner = world.runner(models)
    run = runner.start(CLIENT, "toy_leads", {"count": 2})
    with Workspace(CLIENT, world.clients_dir).run_lock("goal-toy_leads"), pytest.raises(RunLocked):
        go(runner.execute(run.id))
    assert runner.run(run.id).status == "queued" and models.calls() == 0
    with pytest.raises(UnfinishedRunExists):
        runner.start(CLIENT, "toy_leads", {"count": 2})
    assert go(runner.execute(run.id)).status == "done"  # the lock is free again


def test_changed_spec_makes_an_unfinished_run_stale(tmp_path):
    world = World(tmp_path)
    runner = world.runner(Models())
    run = runner.start(CLIENT, "toy_leads", {"count": 2})

    changed = make_registry(world.tools, leads_spec(max_steps=31), cards_spec())
    models = Models(default=Script(*lead_calls("Alpha", "Beta")))
    later = world.runner(models, registry=changed)
    run = go(later.execute(run.id))
    assert (run.status, run.reason) == ("stale", "spec_changed") and run.finished_at is not None
    assert models.calls() == 0
    with pytest.raises(RunStateError):
        go(later.execute(run.id))
    # A new run can start: a stale run is finished.
    assert later.start(CLIENT, "toy_leads", {"count": 2}).status == "queued"


def test_parked_run_can_be_stopped(tmp_path):
    world = World(tmp_path, leads_spec(budget_usd=TWO_CALLS), cards_spec())
    models = Models(default=endless_leads(MILLION))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 50}).id))
    (approval,) = runner.pending_approvals(run.id)

    stopped = runner.stop(run.id, client=CLIENT)
    assert (stopped.status, stopped.reason) == ("stopped", "stopped") and stopped.finished_at is not None
    assert len(runner.items(run.id)) == 2  # records kept
    with pytest.raises(ApprovalError):
        runner.answer(approval.id, "approve", client=CLIENT)
    with pytest.raises(RunStateError):
        go(runner.resume(run.id))
    assert runner.stop(run.id, client=CLIENT).status == "stopped"  # stopping twice changes nothing
    assert models.calls() == 2


def test_interrupted_run_can_be_stopped_or_continued(tmp_path):
    world = World(tmp_path)
    models = Models(default=Script(*lead_calls("Alpha", "Beta"), say("done")))
    runner = world.runner(models)
    first = runner.start(CLIENT, "toy_leads", {"count": 2})
    assert world.store.mark_running_as_interrupted() == [first.id]  # what a restarted server does
    assert runner.stop(first.id, client=CLIENT).status == "stopped" and models.calls() == 0

    second = runner.start(CLIENT, "toy_leads", {"count": 2})
    world.store.update_run(second.id, status="running")  # its process died mid-segment
    assert go(runner.resume(second.id)).status == "done"


def test_stop_is_seen_by_a_running_segment_before_its_next_model_call(tmp_path):
    world = World(tmp_path)
    seed_leads(world, "Alpha", "Beta")
    models = Models(default=Script(then=card_script))
    runner = world.runner(models)
    run = runner.start(CLIENT, "toy_cards", {})
    world.tools.on_artifact = lambda: runner.stop(run.id, client=CLIENT)
    run = go(runner.execute(run.id))
    assert (run.status, run.reason) == ("stopped", "stopped")
    assert models.calls() == 1 and runner.items(run.id) == []  # the tool finished; nothing after it ran


def test_stop_from_another_runner_object_is_seen_by_the_running_segment(tmp_path):
    world = World(tmp_path)
    seed_leads(world, "Alpha", "Beta")
    models = Models(default=Script(then=card_script))
    runner = world.runner(models)
    other = world.runner(Models())  # e.g. the web app, while the terminal runs the goal
    run = runner.start(CLIENT, "toy_cards", {})

    def stop_elsewhere():
        other.stop(run.id, client=CLIENT)
        time.sleep(1.5)  # longer than the step writer's poll of the run row

    world.tools.on_artifact = stop_elsewhere
    run = go(runner.execute(run.id))
    assert run.status == "stopped" and models.calls() == 1


# ---- starting ---------------------------------------------------------------------------


def test_incomplete_profile_is_refused_with_the_missing_fields(tmp_path):
    world = World(tmp_path, with_profile=False)
    runner = world.runner(Models())
    with pytest.raises(StartRefused) as refused:
        runner.start(CLIENT, "toy_leads", {"count": 2})
    assert "no business profile" in str(refused.value)

    partial = World(tmp_path / "partial", answers={"business_name": "Acme", "offer": "coffee"})
    with pytest.raises(StartRefused) as refused:
        partial.runner(Models()).start(CLIENT, "toy_leads", {"count": 2})
    assert "missing:" in str(refused.value) and partial.store.list_runs(client=CLIENT) == []


def test_spec_only_goal_is_refused(tmp_path):
    draft = leads_spec(status="spec_only", todo="Needs the directory provider.", lead_prompt="")
    world = World(tmp_path, draft)
    with pytest.raises(StartRefused) as refused:
        world.runner(Models()).start(CLIENT, "toy_leads", {"count": 2})
    assert "not implemented yet" in str(refused.value) and "directory provider" in str(refused.value)


def test_start_validates_inputs_and_knows_its_goals(tmp_path):
    world = World(tmp_path)
    runner = world.runner(Models())
    with pytest.raises(StartRefused) as refused:
        runner.start(CLIENT, "toy_leads", {"count": 0})
    assert "count" in str(refused.value)
    with pytest.raises(StartRefused):
        runner.start(CLIENT, "no_such_goal", {})
    with pytest.raises(ValueError):
        runner.start("../etc", "toy_leads", {"count": 1})
    run = runner.start(CLIENT, "toy_leads", {})
    assert run.inputs == {"count": 2, "confirm": False}
    assert (run.max_steps, run.budget_usd) == (30, 1.0)
    assert run.spec_hash == spec_hash(world.registry.get("toy_leads"))


# ---- Arabic, exports, secrets -----------------------------------------------------------


def test_arabic_run_keeps_the_text_and_exports_a_bom_csv_under_ascii_paths(tmp_path):
    world = World(tmp_path, answers=ARABIC_ANSWERS)
    companies = ["مقهى النيل", "مكتبة الشروق"]
    lead = Script(*(call("save_toy_lead", company=name, source_url="https://example.com/ar",
                         note="قهوة مختصّة في القاهرة") for name in companies), say("تم"))
    runner = world.runner(Models(default=lead))
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))
    assert run.status == "done"
    items = runner.items(run.id)
    assert [item.data["company"] for item in items] == companies
    assert [item.item_key for item in items] == companies  # the key rule's output, not ASCII-folded
    assert all(item.data["note"] == "قهوة مختصّة في القاهرة" for item in items)

    cards = world.runner(Models(default=Script(then=card_script)))
    card_run = go(cards.execute(cards.start(CLIENT, "toy_cards", {}).id))
    assert card_run.status == "done"

    for finished in (run, card_run):
        paths = runner.export_paths(finished.id)
        raw = paths["csv"].read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")
        assert companies[0] in raw.decode("utf-8-sig")
        assert companies[0] in paths["json"].read_text(encoding="utf-8")
        assert companies[1] in paths["markdown"].read_text(encoding="utf-8")
    exported = [p.relative_to(tmp_path).as_posix() for p in (world.root / "goals").rglob("*")]
    assert len(exported) >= 10 and all(path.isascii() for path in exported)
    assert "goals/toy_cards" in " ".join(exported) and any(path.endswith(".txt") for path in exported)


def test_csv_cells_that_would_run_as_formulas_are_made_text(tmp_path):
    world = World(tmp_path)
    lead = Script(call("save_toy_lead", company="=HYPERLINK(\"http://evil\")", source_url="https://example.com/1",
                       note="+20 100 123 4567"),
                  call("save_toy_lead", company="Plain", source_url="https://example.com/2", note="-cmd|x"),
                  say("done"))
    runner = world.runner(Models(default=lead))
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))
    text = runner.export_paths(run.id)["csv"].read_text(encoding="utf-8-sig")
    assert "\"'=HYPERLINK" in text and "'-cmd|x" in text
    assert ",+20 100 123 4567" in text  # a phone number is left as it is
    assert runner.items(run.id)[0].data["company"].startswith("=HYPERLINK")  # only the CSV changes


def test_no_secret_reaches_the_database_an_export_or_the_log(tmp_path, capsys):
    secret, token = SENTINEL_KEYS["OPENROUTER_API_KEY"], SENTINEL_KEYS["TREG_TOKEN"]
    world = World(tmp_path)
    world.tools.lookup_error = RuntimeError(f"401 Unauthorized for token {token}")
    lead = Script(call("toy_lookup", query=f"look up with {secret}"),
                  call("save_toy_lead", company="Alpha", source_url="https://example.com/a",
                       note=f"the key is {secret}"),
                  call("save_toy_lead", company=f"Bad {token}"),
                  RuntimeError(f"Authorization: Bearer {secret} was rejected"))
    runner = world.runner(Models(default=lead))
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))
    assert run.status == "failed" and "[redacted]" in run.error
    assert runner.items(run.id)[0].data["note"] == "the key is [redacted]"

    db = sqlite3.connect(world.store.path)
    try:
        dump = "\n".join(db.iterdump())
    finally:
        db.close()
    files = "\n".join(p.read_text(encoding="utf-8", errors="replace")
                      for p in world.clients_dir.rglob("*") if p.is_file())
    assert "[redacted]" in dump and "the key is" in files
    printed = capsys.readouterr()
    assert "toy_lookup" in printed.out  # the progress log was written, and scrubbed
    for sentinel in (secret, token):
        assert sentinel not in dump and sentinel not in files
        assert sentinel not in printed.out and sentinel not in printed.err


# ---- paid tools ---------------------------------------------------------------------------


def test_failing_paid_tools_stop_the_run_whatever_their_names(tmp_path):
    world = World(tmp_path)
    world.search.fail = True                                      # answers {"error": ...}
    world.tools.lookup_error = RuntimeError("directory is down")  # raises
    lead = Script(*(call("tavily_search", query=f"q{n}") if n % 2 else call("toy_lookup", query=f"q{n}")
                    for n in range(MAX_WEB_FAILURES_IN_A_ROW + 3)))
    models = Models(default=lead)
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 2}).id))
    # A raising paid tool does not fail the run: its error is the tool's answer.
    assert (run.status, run.reason) == ("not_done", "outage")
    assert models.calls() == MAX_WEB_FAILURES_IN_A_ROW
    assert len(world.search.requests) + len(world.tools.lookups) == MAX_WEB_FAILURES_IN_A_ROW
    lookups = tool_rows(runner, run.id, "toy_lookup")
    searches = tool_rows(runner, run.id, "tavily_search")
    # A raising call may have been sent: it is charged its estimate. A Tavily error is not billed.
    assert all(row.cost_usd == LOOKUP_ESTIMATE_USD and row.summary.startswith("failed:") for row in lookups)
    assert all(row.cost_usd == 0 for row in searches)
    assert_cost_is_sum_of_steps(world, run.id)


def test_paid_tool_that_reports_its_cost_is_charged_that_cost(tmp_path):
    world = World(tmp_path)
    world.tools.lookup_reports = 0.0125
    lead = Script(call("toy_lookup", query="a"), *lead_calls("Alpha"), say("done"))
    runner = world.runner(Models(default=lead))
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))
    (row,) = tool_rows(runner, run.id, "toy_lookup")
    assert row.cost_usd == 0.0125 and run.cost_usd == pytest.approx(0.0125 + 3 * 0.0001)


@pytest.mark.parametrize(("error", "charged"), [
    (RuntimeError("directory is down"), LOOKUP_ESTIMATE_USD),                       # may have been sent
    (MediaProviderError("refused", request_sent=True), LOOKUP_ESTIMATE_USD),        # sent, cost unknown
    (MediaProviderError("failed late", request_sent=True, cost_usd=0.02), 0.02),    # sent, cost known
    (MediaProviderError("host not reached", request_sent=False), 0.0),              # never left
])
def test_failed_paid_tool_gives_its_reservation_back_only_when_nothing_was_sent(tmp_path, error, charged):
    world = World(tmp_path)
    world.tools.lookup_error = error
    lead = Script(call("toy_lookup", query="a"), *lead_calls("Alpha"), say("done"))
    runner = world.runner(Models(default=lead))
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))
    (row,) = tool_rows(runner, run.id, "toy_lookup")
    assert row.summary.startswith("failed: ") and row.cost_usd == charged
    assert run.status == "done" and run.cost_usd == pytest.approx(charged + 3 * 0.0001)
    assert_cost_is_sum_of_steps(world, run.id)


def test_budget_cap_setting_must_be_a_positive_number(monkeypatch):
    monkeypatch.setenv("MARKETING_GOAL_MAX_BUDGET_USD", "lots")
    with pytest.raises(ValueError, match="MARKETING_GOAL_MAX_BUDGET_USD"):
        gate.max_budget_usd()
    monkeypatch.setenv("MARKETING_GOAL_MAX_BUDGET_USD", "0")
    with pytest.raises(ValueError, match="above 0"):
        gate.max_budget_usd()
    monkeypatch.delenv("MARKETING_GOAL_MAX_BUDGET_USD")
    assert gate.max_budget_usd() == 10.0
