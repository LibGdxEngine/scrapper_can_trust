"""Three things goals needed from the foundation: services for tools, a preflight check, an output order.

- `GoalRunner(services=...)` reaches every run's Toolbox, so a tool gets its
  provider client from the runner (a mock transport here) with no patching.
- `GoalSpec.preflight` reports configuration a goal cannot run without: the
  start is refused, and a run whose configuration broke later ends `failed`.
- `ItemSpec.order_by` is the order the run's output lists its records in.
- A labelled criterion is shown by its `display` name wherever a person or the agent reads it.
"""

import asyncio
import csv
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel, model_validator

from goal_toys import (
    CLIENT,
    Models,
    Script,
    World,
    call,
    calls,
    cards_spec,
    lead_calls,
    leads_spec,
    posts_spec,
    say,
)
from marketing.goals import spec as spec_module
from marketing.goals.criteria import MinItems, MinLength
from marketing.goals.items import StartRefused
from marketing.goals.spec import ItemSpec, SpecError, spec_hash
from marketing.providers.treg import TregClient

FIXTURES = Path(__file__).parent / "fixtures" / "providers"


@pytest.fixture(autouse=True)
def goal_env(monkeypatch):
    monkeypatch.setenv("GOAL_MODEL", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MODEL_FAST", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MAX_TOKENS", "1000")
    for name in ("GOAL_MODEL_WRITER", "MARKETING_GOAL_MAX_BUDGET_USD", "MARKETING_MODEL_PRICES"):
        monkeypatch.delenv(name, raising=False)
    SETTINGS.update(problem="", closed=False, calls=0)


def go(coro):
    return asyncio.run(coro)


def run_count(world):
    db = sqlite3.connect(world.store.path)
    try:
        return db.execute("SELECT COUNT(*) FROM goal_runs").fetchone()[0]
    finally:
        db.close()


# ---- services --------------------------------------------------------------------------------


def test_runner_services_reach_the_tools_of_a_run(tmp_path):
    requests = []

    def treg(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=json.loads((FIXTURES / "treg_maps.json").read_text(encoding="utf-8")))

    world = World(tmp_path, leads_spec(tools=("search", "toy_places")), cards_spec())
    image_provider = object()
    script = Script(call("toy_places", q="cafes in Cairo"), *lead_calls("Alpha"), say("done"))
    # No monkeypatch anywhere: the client on the mock transport is handed to the runner.
    runner = world.runner(Models(default=script), image_provider=image_provider, services={
        "treg_client": TregClient(transport=httpx.MockTransport(treg)),
        "store": "not the store", "client": "rival", "run_id": -1})
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))

    assert run.status == "done" and len(requests) == 1
    (row,) = [step for step in runner.steps(run.id) if step.kind == "tool" and step.name == "toy_places"]
    assert "Café Nil" in row.summary
    # The runner's own entries cannot be replaced, and the older keyword still works.
    seen = world.tools.services_seen
    assert seen["store"] is world.store and (seen["client"], seen["run_id"], seen["goal"]) == (
        CLIENT, run.id, "toy_leads")
    assert seen["image_provider"] is image_provider and isinstance(seen["treg_client"], TregClient)


def test_runner_without_services_builds_the_same_toolbox_as_before(tmp_path):
    world = World(tmp_path, leads_spec(tools=("search", "toy_places")), cards_spec())
    runner = world.runner(Models(default=Script(*lead_calls("Alpha"), say("done"))))
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))
    assert run.status == "done"
    assert set(world.tools.services_seen) == {"store", "client", "goal", "run_id", "run_dir",
                                              "image_provider"}
    assert world.tools.services_seen["image_provider"] is None
    by_services = world.runner(Models(default=Script(say("x"))), services={"image_provider": "fake"})
    assert by_services._services["image_provider"] == "fake"


# ---- preflight -------------------------------------------------------------------------------

SETTINGS = {"problem": "", "closed": False, "calls": 0}


def toy_preflight() -> str:
    SETTINGS["calls"] += 1
    return SETTINGS["problem"]


def other_preflight() -> str:
    return ""


def raising_preflight() -> str:
    raise KeyError("TOY_SETTING")


class GatedInputs(BaseModel):
    count: int = 1
    confirm: bool = False

    @model_validator(mode="after")
    def gate_is_open(self):
        if SETTINGS["closed"]:
            raise ValueError("the toy source is switched off")
        return self


def preflight_world(tmp_path, **changes):
    return World(tmp_path, leads_spec(preflight=toy_preflight, **changes), cards_spec())


def test_start_is_refused_with_the_preflight_message_and_no_run_row(tmp_path):
    world = preflight_world(tmp_path)
    runner = world.runner(Models(default=Script(*lead_calls("Alpha"), say("done"))))
    SETTINGS["problem"] = "TOY_SOURCE is treg but TOY_TOKEN is not set."
    with pytest.raises(StartRefused) as refused:
        runner.start(CLIENT, "toy_leads", {"count": 1})
    assert str(refused.value) == "TOY_SOURCE is treg but TOY_TOKEN is not set."
    assert run_count(world) == 0

    SETTINGS["problem"] = ""
    run = go(runner.execute(runner.start(CLIENT, "toy_leads", {"count": 1}).id))
    assert run.status == "done" and run_count(world) == 1


def test_execute_after_a_configuration_change_returns_a_failed_run_with_the_message(tmp_path):
    world = preflight_world(tmp_path, approval_points=leads_spec().approval_points)
    models = Models(default=Script(*lead_calls("Alpha"), say("done")))
    runner = world.runner(models)
    run = runner.start(CLIENT, "toy_leads", {"count": 1, "confirm": True})
    SETTINGS["problem"] = "TOY_TOKEN is not set."

    failed = go(runner.execute(run.id))  # returns, never raises
    assert (failed.status, failed.error) == ("failed", "TOY_TOKEN is not set.")
    # Before anything is asked, built or spent.
    assert models.calls() == 0 and runner.approvals(run.id) == [] and run.id not in runner._live
    assert [step for step in runner.steps(run.id) if step.kind in ("model", "tool")] == []

    SETTINGS["problem"] = ""  # the owner fixes the setting and continues the same run
    waiting = go(runner.resume(run.id))
    assert waiting.status == "waiting_approval" and waiting.error == ""
    runner.answer(runner.pending_approvals(run.id)[0].id, "approve", client=CLIENT)
    assert go(runner.resume(run.id)).status == "done"


def test_preflight_that_raises_is_a_reported_problem_not_a_crash(tmp_path):
    world = World(tmp_path, leads_spec(preflight=raising_preflight), cards_spec())
    runner = world.runner(Models(default=Script(say("x"))))
    with pytest.raises(StartRefused, match="could not check its configuration: KeyError"):
        runner.start(CLIENT, "toy_leads", {"count": 1})
    assert run_count(world) == 0


def test_stored_inputs_that_no_longer_validate_end_the_run_failed(tmp_path):
    world = World(tmp_path, leads_spec(inputs=GatedInputs), cards_spec())
    models = Models(default=Script(*lead_calls("Alpha"), say("done")))
    runner = world.runner(models)
    run = runner.start(CLIENT, "toy_leads", {"count": 1})
    SETTINGS["closed"] = True

    failed = go(runner.execute(run.id))
    assert failed.status == "failed" and models.calls() == 0
    assert "no longer valid for Toy leads" in failed.error
    assert "the toy source is switched off" in failed.error
    with pytest.raises(StartRefused, match="the toy source is switched off"):
        runner.start(CLIENT, "toy_leads", {"count": 1})

    SETTINGS["closed"] = False
    assert go(runner.resume(run.id)).status == "done"


def test_preflight_must_be_a_module_level_function_and_is_hashed(tmp_path):
    with pytest.raises(SpecError, match="preflight must be a module-level function"):
        leads_spec(preflight=lambda: "")

    def nested() -> str:
        return ""

    with pytest.raises(SpecError, match="preflight"):
        leads_spec(preflight=nested)
    with pytest.raises(SpecError, match="preflight must be a function"):
        leads_spec(preflight="TOY_TOKEN")

    plain, checked = leads_spec(), leads_spec(preflight=toy_preflight)
    other = leads_spec(preflight=other_preflight)
    assert len({spec_hash(plain), spec_hash(checked), spec_hash(other)}) == 3
    assert spec_hash(checked) == spec_hash(leads_spec(preflight=toy_preflight))
    # The function's text is in the hash, so a changed check makes an unfinished run stale ...
    assert "SETTINGS[\"problem\"]" in spec_module._canonical(checked)["preflight"]["source"]
    # ... and a goal without one hashes as it did before the field existed.
    assert "preflight" not in spec_module._canonical(plain)

    world = preflight_world(tmp_path)
    runner = world.runner(Models(default=Script(*lead_calls("Alpha"), say("done"))))
    run = runner.start(CLIENT, "toy_leads", {"count": 1})
    changed = World(tmp_path / "other", leads_spec(preflight=other_preflight), cards_spec()).registry
    stale = go(world.runner(Models(default=Script(say("x"))), registry=changed).execute(run.id))
    assert (stale.status, stale.reason) == ("stale", "spec_changed")


# ---- order_by --------------------------------------------------------------------------------


class Slot(BaseModel):
    topic: str
    date: str = ""
    channel: str = ""


def slot_key(data) -> str:
    return data["topic"].lower()


def slots_spec(*order_by: str):
    return posts_spec(approval_points=(), item=ItemSpec(
        kind="toy_slot", model=Slot, key=slot_key, scope="run", complete_fields=("topic",),
        order_by=order_by))


def slots_script():
    """Five slots saved out of date order, the first two in one reply (their saves run in parallel)."""
    return Script(
        calls(("save_toy_slot", {"topic": "Last", "date": "2026-03-09", "channel": "instagram"}),
              ("save_toy_slot", {"topic": "First", "date": "2026-03-02", "channel": "instagram"})),
        call("save_toy_slot", topic="Third", date="2026-03-05", channel="instagram"),
        call("save_toy_slot", topic="Undated", channel="facebook"),
        call("save_toy_slot", topic="Second", date="2026-03-05", channel="facebook"),
        say("done"))


def exported_topics(runner, run):
    paths = runner.export_paths(run.id)
    stored = json.loads(paths["json"].read_text(encoding="utf-8"))
    with paths["csv"].open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    markdown = paths["markdown"].read_text(encoding="utf-8")
    return {
        "output": [record["data"]["topic"] for record in runner.output(run.id)["records"]],
        "json": [record["data"]["topic"] for record in stored["records"]],
        "csv": [row["topic"] for row in rows],
        "markdown": sorted(("First", "Second", "Third", "Last", "Undated"), key=markdown.index),
    }


def test_output_lists_the_records_by_order_by_whatever_order_they_were_saved_in(tmp_path):
    world = World(tmp_path, slots_spec("date", "channel"))
    runner = world.runner(Models(default=slots_script()))
    run = go(runner.execute(runner.start(CLIENT, "toy_posts", {"count": 5}).id))
    assert run.status == "done"

    saved = [item.data["topic"] for item in runner.items(run.id)]
    assert set(saved[:2]) == {"Last", "First"} and saved[2:] == ["Third", "Undated", "Second"]
    # By date, then by channel on the same day; the record without a date comes last.
    by_date = ["First", "Second", "Third", "Last", "Undated"]
    assert exported_topics(runner, run) == dict.fromkeys(("output", "json", "csv", "markdown"), by_date)


def test_output_without_order_by_keeps_the_save_order(tmp_path):
    world = World(tmp_path, slots_spec())
    runner = world.runner(Models(default=slots_script()))
    run = go(runner.execute(runner.start(CLIENT, "toy_posts", {"count": 5}).id))
    saved = [item.data["topic"] for item in runner.items(run.id)]
    assert run.status == "done" and saved[2:] == ["Third", "Undated", "Second"]
    assert exported_topics(runner, run) == dict.fromkeys(("output", "json", "csv", "markdown"), saved)

    # One field only: records equal in it keep their save order (a stable sort).
    channel_world = World(tmp_path / "by-channel", slots_spec("channel"))
    channel_runner = channel_world.runner(Models(default=slots_script()))
    channel_run = go(channel_runner.execute(channel_runner.start(CLIENT, "toy_posts", {"count": 5}).id))
    listed = exported_topics(channel_runner, channel_run)["csv"]
    assert listed[:2] == ["Undated", "Second"] and listed[4] == "Third"
    assert set(listed[2:4]) == {"First", "Last"}


def test_order_by_is_validated_and_hashed():
    with pytest.raises(SpecError, match=r"item fields \['when'\] are not fields of Slot"):
        slots_spec("date", "when")
    plain, dated, both = slots_spec(), slots_spec("date"), slots_spec("date", "channel")
    hashes = {spec_hash(spec) for spec in (plain, dated, both, slots_spec("channel", "date"))}
    assert len(hashes) == 4
    assert spec_hash(both) == spec_hash(slots_spec("date", "channel"))
    # An item without an order hashes as it did before the field existed.
    assert "order_by" not in spec_module._canonical(plain)["item"]
    assert spec_module._canonical(both)["item"]["order_by"] == ["date", "channel"]


# ---- labelled criteria -----------------------------------------------------------------------


def labelled_spec():
    """Two MinLength checks on different fields; the second cannot pass, so the run stays not done."""
    done = (MinItems(n=1), MinLength(field="topic", n=3, label="topic"),
            MinLength(field="channel", n=40, label="channel"))
    return posts_spec(approval_points=(), done=done, max_rounds=2, item=ItemSpec(
        kind="toy_slot", model=Slot, key=slot_key, scope="run", complete_fields=("topic",)))


def test_labelled_criterion_is_shown_by_its_display_name_and_stored_by_its_name(tmp_path):
    world = World(tmp_path, labelled_spec())
    script = Script(call("save_toy_slot", topic="Launch", channel="instagram"), say("saved"), say("no more"))
    runner = world.runner(Models(default=script))
    run = go(runner.execute(runner.start(CLIENT, "toy_posts", {"count": 1}).id))
    assert run.status == "not_done"

    # The stable key stays the class name; `display` tells the two apart.
    stored = {c["display"]: (c["name"], c["status"]) for c in runner.output(run.id)["criteria"]}
    assert stored == {"MinItems": ("MinItems", "passed"), "MinLength[topic]": ("MinLength", "passed"),
                      "MinLength[channel]": ("MinLength", "failed")}
    # What the owner reads: the report's unmet list and output.md.
    unmet = runner.report(run.id)["unmet"]
    assert len(unmet) == 1 and unmet[0].startswith("MinLength[channel]: ")
    markdown = runner.export_paths(run.id)["markdown"].read_text(encoding="utf-8")
    assert "- MinLength[topic]: passed" in markdown and "- MinLength[channel]: failed" in markdown
    # What the agent reads when it is sent back to work.
    again = [text for text in script.texts() if "Checks that do not pass yet" in text]
    assert again and all("- MinLength[channel]: failed" in text for text in again)
    assert not any("MinLength[topic]" in text or "- MinLength:" in text for text in again)
    # The step rows.
    rows = {row.name for row in runner.steps(run.id) if row.kind == "criterion"}
    assert rows == {"MinItems", "MinLength[topic]", "MinLength[channel]"}


def test_two_criteria_a_report_could_not_tell_apart_are_refused(tmp_path):
    short, longer = MinLength(field="topic", n=3), MinLength(field="topic", n=5, label="text")
    with pytest.raises(SpecError, match=r"two MinLength criteria with different param.*give each a label"):
        posts_spec(done=(short, MinLength(field="channel", n=3)))
    with pytest.raises(SpecError, match=r"two MinLength\[text\] criteria with different parameters"):
        posts_spec(done=(MinLength(field="topic", n=3, label="text"), longer))
    # One labelled and one not, or two labels: told apart, accepted.
    posts_spec(done=(short, longer))
    labelled = labelled_spec()
    # The same check written twice is no ambiguity, and the label is not part of the hash.
    posts_spec(done=(short, MinLength(field="topic", n=3)))
    renamed = posts_spec(approval_points=(), max_rounds=2, item=labelled.item, done=(
        MinItems(n=1), MinLength(field="topic", n=3, label="headline"),
        MinLength(field="channel", n=40, label="b")))
    assert spec_hash(renamed) == spec_hash(labelled)
