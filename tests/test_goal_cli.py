"""The terminal surface (M7): `run.py goals`, `run.py goal`, `run.py leads`, offline.

`marketing/goals/cli.py` is driven in process with a scripted model
(tests/goal_toys.py), the way a user's command line would reach it: each test
builds the argument list a person would type and reads what was printed and
the exit code. The toy goals stand in for real ones (`toy_leads` asks a
confirmation before the run when `confirm=yes`; `toy_notes` delivers behind an
approval); the lead book is tested on records shaped like find_leads' own.
"""

import io
import json
import sqlite3
import sys
import time

import pytest

import run as run_module
from goal_toys import (
    ANSWERS,
    ARABIC_ANSWERS,
    CLIENT,
    Models,
    Script,
    World,
    lead_calls,
    leads_spec,
    notes_script,
    notes_spec,
)
from marketing.core.profile import save_profile
from marketing.core.store import Store
from marketing.core.workspace import Workspace
from marketing.goals import cli, leadbook
from marketing.goals.definitions import content_plan
from marketing.goals.runner import GoalRunner
from marketing.goals.spec import spec_hash

OTHER = "other"


@pytest.fixture(autouse=True)
def goal_env(monkeypatch):
    monkeypatch.setenv("GOAL_MODEL", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MODEL_FAST", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MAX_TOKENS", "1000")
    for name in ("GOAL_MODEL_WRITER", "MARKETING_GOAL_MAX_BUDGET_USD", "MARKETING_MODEL_PRICES"):
        monkeypatch.delenv(name, raising=False)


def no_model(messages):
    raise AssertionError("a model was called")


def drive(runner, *argv):
    """Run one command; (exit code, everything printed to stdout and stderr)."""
    out = io.StringIO()
    code = cli.main(list(argv), runner=runner, out=out)
    return code, out.getvalue()


def world_with(tmp_path, *specs, answers=None):
    world = World(tmp_path, *(specs or (leads_spec(), notes_spec())), answers=answers)
    save_profile(world.store, Workspace(OTHER, world.clients_dir), ANSWERS)
    return world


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


def outbox_keys(world):
    db = sqlite3.connect(world.store.path)
    try:
        return [row[0] for row in db.execute(
            "SELECT i.item_key FROM outbox o JOIN goal_items i ON i.id = o.item_id ORDER BY o.id")]
    finally:
        db.close()


def parked_notes(tmp_path, *companies, whatsapp=()):
    """A notes run waiting for its delivery answers, started through the command line."""
    world = world_with(tmp_path)
    seed_leads(world, *companies)
    runner = world.runner(Models(default=Script(then=notes_script(*whatsapp))))
    code, text = drive(runner, "goal", "toy_notes", "--client", CLIENT, "--input", "deliver=yes")
    assert code == 0, text
    run = world.store.list_runs(client=CLIENT)[0]
    assert run.status == "waiting_approval"
    return world, runner, run, text


# ---- goals --list ---------------------------------------------------------------------------


def test_goals_list_shows_ready_goals_with_inputs_and_the_spec_only_ones_as_coming_soon(tmp_path):
    runner = GoalRunner(Store(tmp_path / "goals.db"))
    code, text = drive(runner, "goals", "--list")

    assert code == 0
    ready, soon = text.split("Coming soon")
    assert "find_leads: " in ready and "--input industry=...   (text; required)" in ready
    assert "--input count=...   (whole number; default 10)" in ready
    assert "ad_campaign" not in ready and "ad_campaign: " in soon
    assert "find_leads" not in soon
    # Every ready goal of the registry is listed, every spec-only one is coming soon.
    for spec in runner.registry.ready():
        assert f"  {spec.key}: " in ready
    for spec in runner.registry.all():
        if spec.status == "spec_only":
            assert f"  {spec.key}: " in soon


def test_goals_without_list_is_a_usage_error(tmp_path):
    code, text = drive(GoalRunner(Store(tmp_path / "goals.db")), "goals")
    assert code == 2 and text.startswith("Error: ") and "--list" in text


# ---- inputs --------------------------------------------------------------------------------


def test_list_and_boolean_inputs_are_parsed_by_the_input_models_field_types():
    values = cli.parse_inputs(content_plan.SPEC, ["channels=instagram, x,", "month=2099-02",
                                                       "posts_per_week=4"])
    assert values == {"channels": ["instagram", "x"], "month": "2099-02", "posts_per_week": "4"}
    # Validation (a string "4" is the number 4, "yes" is True) is the model's own.
    parsed = content_plan.SPEC.inputs.model_validate(values)
    assert parsed.posts_per_week == 4 and parsed.channels == ["instagram", "x"]
    assert leads_spec().inputs.model_validate({"confirm": "yes"}).confirm is True


@pytest.mark.parametrize("pairs, message", [
    (["nope=1"], "Toy leads has no input 'nope'. Its inputs are: count, confirm."),
    (["count"], "--input needs the form name=value, not 'count'."),
    (["count=1", "count=2"], "--input count is given twice."),
])
def test_bad_input_words_are_one_sentence_and_exit_non_zero(tmp_path, pairs, message):
    world = world_with(tmp_path)
    args = [part for pair in pairs for part in ("--input", pair)]
    code, text = drive(world.runner(Models(default=Script(then=no_model))),
                       "goal", "toy_leads", "--client", CLIENT, *args)
    assert code != 0
    assert text.strip() == f"Error: {message}" and "Traceback" not in text
    assert world.store.list_runs(client=CLIENT) == []


def test_a_value_of_the_wrong_type_is_the_input_models_own_message(tmp_path):
    world = world_with(tmp_path)
    code, text = drive(world.runner(Models(default=Script(then=no_model))),
                       "goal", "toy_leads", "--client", CLIENT, "--input", "count=many")
    assert code != 0 and len(text.strip().splitlines()) == 1
    assert text.startswith("Error: The inputs for Toy leads are not valid: ") and "count" in text
    assert world.store.list_runs(client=CLIENT) == []


def test_a_spec_only_goal_is_refused_with_its_message(tmp_path):
    runner = GoalRunner(Store(tmp_path / "goals.db"))
    spec = runner.registry.get("ad_campaign")
    code, text = drive(runner, "goal", "ad_campaign", "--client", CLIENT)
    assert code != 0 and text.startswith(f"Error: {spec.title} is not implemented yet.")
    assert runner.store.list_runs(client=CLIENT) == []


def test_unknown_goal_and_unfinished_run_are_sentences(tmp_path):
    world = world_with(tmp_path)
    runner = world.runner(Models(default=Script(then=no_model)))
    code, text = drive(runner, "goal", "no_such_goal", "--client", CLIENT)
    assert code == 1 and text.startswith("Error: There is no goal 'no_such_goal'.")

    code, _ = drive(runner, "goal", "toy_leads", "--client", CLIENT, "--input", "confirm=yes")
    assert code == 0
    run = world.store.list_runs(client=CLIENT)[0]
    code, text = drive(runner, "goal", "toy_leads", "--client", CLIENT)
    assert code == 1 and "Traceback" not in text
    assert (f"already has an unfinished toy_leads run (run {run.id}). "
            f"Continue it with --resume {run.id}") in text


# ---- start, park, answer, resume ----------------------------------------------------------


def test_start_runs_one_segment_and_prints_steps_cost_and_files(tmp_path):
    world = world_with(tmp_path)
    models = Models(default=Script(*lead_calls("Alpha", "Beta")))
    code, text = drive(world.runner(models), "goal", "toy_leads", "--client", CLIENT, "--input", "count=2")

    run = world.store.list_runs(client=CLIENT)[0]
    assert code == 0 and run.status == "done"
    assert f"Started run {run.id} of Toy leads for {CLIENT}." in text
    assert f"Run {run.id} of toy_leads: done" in text
    assert "tool: save_toy_lead" in text and "model call(s)" in text
    assert f"Cost: ${run.cost_usd:.4f} of a $1.0000 budget; {run.steps} of 30 steps." in text
    folder = world.root / "goals" / "toy_leads" / str(run.id)
    assert f"Files: {folder}" in text and "output.json, output.md, output.csv" in text
    assert (folder / "output.json").is_file()


def test_a_run_that_asks_parks_and_prints_the_question_and_the_commands(tmp_path):
    world = world_with(tmp_path)
    runner = world.runner(Models(default=Script(then=no_model)))
    code, text = drive(runner, "goal", "toy_leads", "--client", CLIENT, "--input", "confirm=yes",
                       "--input", "count=2")

    run = world.store.list_runs(client=CLIENT)[0]
    approval = world.store.pending_approvals(run.id)[0]
    assert code == 0 and f"Run {run.id} of toy_leads: waiting_approval" in text
    assert f"Approval {approval.id} (point, confirm) is waiting for your answer:" in text
    assert "Start collecting leads?" in text
    assert f"python run.py goal --client {CLIENT} --approve {approval.id}" in text
    assert f"python run.py goal --client {CLIENT} --reject {approval.id}" in text
    assert f"python run.py goal --client {CLIENT} --resume {run.id}" in text


def test_approve_records_the_answer_and_says_how_to_continue_then_resume_finishes(tmp_path):
    world = world_with(tmp_path)
    runner = world.runner(Models(default=Script(*lead_calls("Alpha", "Beta"))))
    drive(runner, "goal", "toy_leads", "--client", CLIENT, "--input", "confirm=yes", "--input", "count=2")
    run = world.store.list_runs(client=CLIENT)[0]
    approval = world.store.pending_approvals(run.id)[0]

    code, text = drive(runner, "goal", "--client", CLIENT, "--approve", str(approval.id))
    assert code == 0 and f"Approved approval {approval.id}." in text
    assert f"Nothing has been run yet. Continue run {run.id} with: " in text
    assert f"--resume {run.id}" in text
    # Approving does not continue the run: it can spend money, so it is its own command.
    assert world.store.get_run(run.id).status == "waiting_approval"

    code, text = drive(runner, "goal", "--client", CLIENT, "--resume", str(run.id))
    assert code == 0 and f"Run {run.id} of toy_leads: done" in text
    assert world.store.get_run(run.id).status == "done"


def test_answering_twice_says_the_first_answer_stands(tmp_path):
    world = world_with(tmp_path)
    runner = world.runner(Models(default=Script(then=no_model)))
    drive(runner, "goal", "toy_leads", "--client", CLIENT, "--input", "confirm=yes")
    approval = world.store.pending_approvals(world.store.list_runs(client=CLIENT)[0].id)[0]
    drive(runner, "goal", "--client", CLIENT, "--approve", str(approval.id))
    code, text = drive(runner, "goal", "--client", CLIENT, "--reject", str(approval.id))
    assert code == 0 and "was already answered (approved); the first answer stands." in text
    assert world.store.get_approval(approval.id).status == "approved"


def test_reject_ends_the_run_and_says_so(tmp_path):
    world = world_with(tmp_path)
    runner = world.runner(Models(default=Script(then=no_model)))
    drive(runner, "goal", "toy_leads", "--client", CLIENT, "--input", "confirm=yes")
    run = world.store.list_runs(client=CLIENT)[0]
    approval = world.store.pending_approvals(run.id)[0]

    code, text = drive(runner, "goal", "--client", CLIENT, "--reject", str(approval.id))
    assert code == 0 and f"Refused approval {approval.id}." in text
    assert f"Run {run.id} has ended: not_done (a question before the run was refused)." in text
    assert world.store.get_run(run.id).status == "not_done"


def test_partial_approval_delivers_only_the_named_items(tmp_path):
    world, runner, run, text = parked_notes(tmp_path, "Alpha", "Beta", "Gamma")
    approval = world.store.pending_approvals(run.id)[0]
    # The parked run shows every item with its key and its text.
    assert f"Approval {approval.id} (send, email) is waiting for your answer:" in text
    for company in ("alpha", "beta", "gamma"):
        assert f"[{company}/note]" in text
    assert "text: Hello Alpha" in text and "dry run" in text
    assert (f"python run.py goal --client {CLIENT} --approve {approval.id} --items alpha/note,beta/note"
            in text)

    code, text = drive(runner, "goal", "--client", CLIENT, "--approve", str(approval.id),
                       "--items", "alpha/note,gamma/note")
    assert code == 0 and f"Approved approval {approval.id} for 2 item(s): alpha/note, gamma/note." in text
    assert outbox_keys(world) == []    # the answer alone delivers nothing

    code, text = drive(runner, "goal", "--client", CLIENT, "--resume", str(run.id))
    assert code == 0 and f"Run {run.id} of toy_notes: done" in text
    assert outbox_keys(world) == ["alpha/note", "gamma/note"]
    assert "Dry-run delivery (nothing was sent):" in text and "delivery: delivered" in text


def test_an_item_key_that_is_not_in_the_batch_is_refused_and_nothing_is_recorded(tmp_path):
    world, runner, run, _ = parked_notes(tmp_path, "Alpha", "Beta")
    approval = world.store.pending_approvals(run.id)[0]
    code, text = drive(runner, "goal", "--client", CLIENT, "--approve", str(approval.id),
                       "--items", "nobody/note")
    assert code == 1 and text.startswith(f"Error: Approval {approval.id} has no item 'nobody/note'.")
    assert world.store.get_approval(approval.id).status == "pending"


def test_items_without_approve_is_a_usage_error(tmp_path):
    world, runner, run, _ = parked_notes(tmp_path, "Alpha")
    approval = world.store.pending_approvals(run.id)[0]
    code, text = drive(runner, "goal", "--client", CLIENT, "--reject", str(approval.id),
                       "--items", "alpha/note")
    assert code == 2 and "--items goes with --approve" in text
    assert world.store.get_approval(approval.id).status == "pending"


def test_a_run_with_two_questions_says_which_one_is_left(tmp_path):
    world, runner, run, _ = parked_notes(tmp_path, "Alpha", "Beta", whatsapp=("Beta",))
    first, second = world.store.pending_approvals(run.id)
    code, text = drive(runner, "goal", "--client", CLIENT, "--approve", str(first.id))
    assert code == 0 and f"still waits for approval {second.id}" in text and "--resume" not in text
    code, text = drive(runner, "goal", "--client", CLIENT, "--resume", str(run.id))
    assert code == 0 and "waiting_approval" in text and f"Approval {second.id} (send, whatsapp)" in text


def test_stop_ends_the_run_and_a_second_stop_is_a_no_op(tmp_path):
    world = world_with(tmp_path)
    runner = world.runner(Models(default=Script(then=no_model)))
    drive(runner, "goal", "toy_leads", "--client", CLIENT, "--input", "confirm=yes")
    run = world.store.list_runs(client=CLIENT)[0]

    code, text = drive(runner, "goal", "--client", CLIENT, "--stop", str(run.id))
    assert code == 0 and f"Run {run.id} is stopped. The records it saved are kept." in text
    assert world.store.get_run(run.id).status == "stopped"
    code, text = drive(runner, "goal", "--client", CLIENT, "--stop", str(run.id))
    assert code == 0 and f"Run {run.id} is already stopped; there is nothing to stop." in text

    code, text = drive(runner, "goal", "--client", CLIENT, "--resume", str(run.id))
    assert code == 1 and "Traceback" not in text and f"Goal run {run.id} is stopped" in text


def test_resume_of_a_run_that_still_waits_prints_its_question_again(tmp_path):
    world = world_with(tmp_path)
    runner = world.runner(Models(default=Script(then=no_model)))
    drive(runner, "goal", "toy_leads", "--client", CLIENT, "--input", "confirm=yes")
    run = world.store.list_runs(client=CLIENT)[0]
    code, text = drive(runner, "goal", "--client", CLIENT, "--resume", str(run.id))
    assert code == 0 and "Start collecting leads?" in text


def test_redeliver_asks_again_as_new_approval_rows(tmp_path):
    world, runner, run, _ = parked_notes(tmp_path, "Alpha", "Beta")
    first = world.store.pending_approvals(run.id)[0]
    drive(runner, "goal", "--client", CLIENT, "--reject", str(first.id))
    code, text = drive(runner, "goal", "--client", CLIENT, "--resume", str(run.id))
    assert code == 0 and "toy_notes: done" in text and outbox_keys(world) == []
    assert f"--redeliver {run.id}" in text

    code, text = drive(runner, "goal", "--client", CLIENT, "--redeliver", str(run.id))
    again = world.store.pending_approvals(run.id)
    assert code == 0 and len(again) == 1 and again[0].id != first.id
    assert f"Run {run.id} asks again about what was not delivered." in text
    assert f"Approval {again[0].id} (send, email)" in text and "[alpha/note]" in text

    # With nothing left to ask, the runner's own sentence is printed and the exit code is not zero.
    code, text = drive(runner, "goal", "--client", CLIENT, "--redeliver", str(run.id))
    assert code == 1 and text.startswith("Error: ") and "Traceback" not in text


def test_runs_lists_the_clients_runs_and_pending_questions_from_a_new_runner(tmp_path):
    world, _, run, _ = parked_notes(tmp_path, "Alpha", "Beta")
    approval = world.store.pending_approvals(run.id)[0]
    fresh = world.runner(Models(default=Script(then=no_model)))   # a restart: a new runner object

    code, text = drive(fresh, "goal", "--client", CLIENT, "--runs")
    assert code == 0 and text.startswith(f"Goal runs of {CLIENT}, newest first:")
    assert f"run {run.id}  toy_notes  waiting_approval" in text
    assert f"Approval {approval.id} (send, email)" in text and "[beta/note]" in text
    assert f"--approve {approval.id}" in text

    code, text = drive(fresh, "goal", "--client", OTHER, "--runs")
    assert code == 0 and "has no goal runs yet" in text and "toy_notes" not in text


# ---- another client's ids are "not found" ---------------------------------------------------


def test_another_clients_run_and_approval_ids_are_not_found_for_every_command(tmp_path):
    world, runner, run, _ = parked_notes(tmp_path, "Alpha", "Beta")
    approval = world.store.pending_approvals(run.id)[0]
    before = (world.store.get_run(run.id).status, world.store.get_approval(approval.id).status)

    commands = [
        ("--resume", run.id, 9999), ("--stop", run.id, 9999), ("--redeliver", run.id, 9999),
        ("--approve", approval.id, 9999), ("--reject", approval.id, 9999),
    ]
    for flag, real_id, missing_id in commands:
        code, other = drive(runner, "goal", "--client", OTHER, flag, str(real_id))
        _, nothing = drive(runner, "goal", "--client", OTHER, flag, str(missing_id))
        assert code == 1 and "Traceback" not in other
        # The same sentence as for an id that does not exist: no hint that it exists.
        assert other.replace(str(real_id), "N") == nothing.replace(str(missing_id), "N"), flag
        assert "toy_notes" not in other and "waiting" not in other

    after = (world.store.get_run(run.id).status, world.store.get_approval(approval.id).status)
    assert after == before == ("waiting_approval", "pending")


def test_approval_commands_require_a_client(tmp_path):
    world, runner, run, _ = parked_notes(tmp_path, "Alpha")
    approval = world.store.pending_approvals(run.id)[0]
    for flag in ("--approve", "--reject"):
        code, text = drive(runner, "goal", flag, str(approval.id))
        assert code == 2 and text.strip() == "Error: --client is required."
    assert world.store.get_approval(approval.id).status == "pending"


def test_exactly_one_thing_to_do_is_required(tmp_path):
    world = world_with(tmp_path)
    runner = world.runner(Models(default=Script(then=no_model)))
    for argv in (["goal", "--client", CLIENT], ["goal", "toy_leads", "--client", CLIENT, "--runs"],
                 ["goal", "--client", CLIENT, "--resume", "1", "--stop", "1"]):
        code, text = drive(runner, *argv)
        assert code == 2 and text.startswith("Error: Give one thing to do")


# ---- leads -----------------------------------------------------------------------------------


def lead_data(company, **changes):
    return {"company": company, "website": "https://cafenil.example", "region": "Cairo",
            "contacts": [{"type": "email_generic", "value": "info@cafenil.example",
                          "listed_on": "https://cafenil.example/contact"}],
            "source_url": "https://maps.example/place/1", "why_fit": "x" * 40, **changes}


def seed_find_leads(store, client, *leads):
    """finished find_leads run holding these (key, data) leads, as the goal stores them."""
    run = store.create_run(client, "find_leads", "hash", {"industry": "cafes"}, max_steps=10, budget_usd=1.0)
    for key, data in leads:
        store.save_item(client, run.id, "find_leads", leadbook.LEAD_KIND, "client", key, data,
                        source_url=data["source_url"])
    store.update_run(run.id, status="done", finished_at=time.time())
    return run


def test_leads_lists_company_status_contacts_and_source(tmp_path):
    store = Store(tmp_path / "goals.db")
    seed_find_leads(store, CLIENT, ("cafenil.example", lead_data("Café Nil")),
                    ("nilebeans", lead_data("Nile Beans", contacts=[
                        {"type": "phone_business", "value": "+20 100 000 0000", "listed_on": "https://x.example"}])))
    code, text = drive(GoalRunner(store), "leads", "--client", CLIENT)
    assert code == 0 and text.startswith(f"2 lead(s) for {CLIENT}:")
    assert "[cafenil.example] Café Nil - new" in text and "[nilebeans] Nile Beans - new" in text
    assert "contacts: email_generic: info@cafenil.example" in text
    assert "contacts: phone_business: +20 100 000 0000" in text
    assert "source: https://maps.example/place/1" in text
    assert "--set-status KEY STATUS" in text


def test_leads_set_status_for_the_owner_statuses_only(tmp_path):
    store = Store(tmp_path / "goals.db")
    seed_find_leads(store, CLIENT, ("cafenil.example", lead_data("Café Nil")))
    runner = GoalRunner(store)
    assert leadbook.OWNER_STATUSES == ("contacted", "replied", "do_not_contact")

    for status in leadbook.OWNER_STATUSES:
        code, text = drive(runner, "leads", "--client", CLIENT, "--set-status", "cafenil.example", status)
        assert code == 0 and text.strip() == f"Lead cafenil.example (Café Nil) is now {status}."
        assert leadbook.get_lead(store, CLIENT, "cafenil.example").status == status
    code, text = drive(runner, "leads", "--client", CLIENT, "--status", "do_not_contact")
    assert code == 0 and "[cafenil.example] Café Nil - do_not_contact" in text
    code, text = drive(runner, "leads", "--client", CLIENT, "--status", "replied")
    assert code == 0 and "has no leads with status replied." in text

    for refused in ("new", "approved_dry_run", "deleted", "bogus"):
        code, text = drive(runner, "leads", "--client", CLIENT, "--set-status", "cafenil.example", refused)
        assert code == 1 and text.startswith(f"Error: {refused!r} is not a status you can set.")
    assert leadbook.get_lead(store, CLIENT, "cafenil.example").status == "do_not_contact"


def test_a_status_for_a_lead_that_does_not_exist_is_refused(tmp_path):
    store = Store(tmp_path / "goals.db")
    seed_find_leads(store, CLIENT, ("cafenil.example", lead_data("Café Nil")))
    code, text = drive(GoalRunner(store), "leads", "--client", CLIENT, "--set-status", "nobody", "contacted")
    assert code == 1 and text.strip() == "Error: There is no lead 'nobody' for this client."


def test_delete_is_a_tombstone_that_is_not_listed_and_cannot_be_given_a_status(tmp_path):
    store = Store(tmp_path / "goals.db")
    run = seed_find_leads(store, CLIENT, ("cafenil.example", lead_data("Café Nil")),
                          ("nilebeans", lead_data("Nile Beans")))
    runner = GoalRunner(store)

    code, text = drive(runner, "leads", "--client", CLIENT, "--delete", "cafenil.example")
    assert code == 0 and text.strip() == ("Deleted lead cafenil.example (Café Nil). "
                                          "No later run will collect it again.")
    code, text = drive(runner, "leads", "--client", CLIENT)
    assert "Café Nil" not in text and "[nilebeans]" in text and text.startswith(f"1 lead(s) for {CLIENT}:")

    # The row stays as a tombstone, so a later run that finds the same business gets the tombstone back.
    row = store.get_item_by_key(kind=leadbook.LEAD_KIND, item_key="cafenil.example", client=CLIENT)
    assert row.deleted and row.data == {} and row.source_url is None
    again, created = store.save_item(CLIENT, run.id + 1, "find_leads", leadbook.LEAD_KIND, "client",
                                     "cafenil.example", lead_data("Café Nil"))
    assert again.deleted and not created

    for argv in (["--set-status", "cafenil.example", "contacted"], ["--delete", "cafenil.example"]):
        code, text = drive(runner, "leads", "--client", CLIENT, *argv)
        assert code == 1 and text.strip() == "Error: There is no lead 'cafenil.example' for this client."


def test_another_clients_lead_key_is_not_found_for_every_lead_command(tmp_path):
    store = Store(tmp_path / "goals.db")
    seed_find_leads(store, CLIENT, ("cafenil.example", lead_data("Café Nil")))
    runner = GoalRunner(store)
    pairs = ((["--set-status", "cafenil.example", "replied"], ["--set-status", "zzz", "replied"]),
             (["--delete", "cafenil.example"], ["--delete", "zzz"]))
    for argv, missing in pairs:
        code, other = drive(runner, "leads", "--client", OTHER, *argv)
        _, nothing = drive(runner, "leads", "--client", OTHER, *missing)
        assert code == 1 and other.replace("cafenil.example", "K") == nothing.replace("zzz", "K")
    code, text = drive(runner, "leads", "--client", OTHER)
    assert code == 0 and "has no leads" in text and "Café Nil" not in text
    assert leadbook.get_lead(store, CLIENT, "cafenil.example").status == "new"


def test_leads_needs_a_client_and_one_action(tmp_path):
    runner = GoalRunner(Store(tmp_path / "goals.db"))
    code, text = drive(runner, "leads")
    assert code == 2 and text.strip() == "Error: --client is required."
    code, text = drive(runner, "leads", "--client", CLIENT, "--delete", "a", "--set-status", "a", "replied")
    assert code == 2 and "not both" in text


def test_an_invalid_client_name_is_a_sentence(tmp_path):
    world = world_with(tmp_path)
    code, text = drive(world.runner(Models(default=Script(then=no_model))), "goal", "toy_leads",
                       "--client", "Bad Name")
    assert code == 1 and "Invalid client name" in text and "Traceback" not in text


# ---- Arabic --------------------------------------------------------------------------------


def test_arabic_leads_and_approvals_print_and_survive_a_cp1252_pipe(tmp_path, monkeypatch):
    world = world_with(tmp_path, answers=ARABIC_ANSWERS)
    seed_leads(world, "مقهى النيل", "حبوب النيل")
    store = world.store
    seed_find_leads(store, CLIENT, ("maqha-alnil", lead_data("مقهى النيل", region="القاهرة")))
    runner = world.runner(Models(default=Script(then=notes_script(text=lambda c: f"مرحبا {c}"))))

    code, text = drive(runner, "goal", "toy_notes", "--client", CLIENT, "--input", "deliver=yes")
    assert code == 0 and "text: مرحبا مقهى النيل" in text
    code, text = drive(runner, "leads", "--client", CLIENT)
    assert "[maqha-alnil] مقهى النيل - new" in text and "region: القاهرة" in text

    # stdout redirected to a pipe uses cp1252 on Windows: printing Arabic must not raise.
    raw = io.BytesIO()
    pipe = io.TextIOWrapper(raw, encoding="cp1252", errors="strict", write_through=True)
    monkeypatch.setattr(sys, "stdout", pipe)
    assert cli.main(["leads", "--client", CLIENT], runner=runner) == 0
    pipe.flush()
    assert "مقهى النيل" in raw.getvalue().decode("utf-8")


# ---- run.py ---------------------------------------------------------------------------------


def test_run_py_sends_goal_commands_to_the_cli_and_nothing_else(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "main", lambda argv, **_: seen.append(list(argv)) or 0)
    for argv in (["goals", "--list"], ["goal", "find_leads", "--client", "a"], ["leads", "--client", "a"]):
        monkeypatch.setattr(sys, "argv", ["run.py", *argv])
        with pytest.raises(SystemExit) as stop:
            run_module.main()
        assert stop.value.code == 0
    assert seen == [["goals", "--list"], ["goal", "find_leads", "--client", "a"], ["leads", "--client", "a"]]


def test_run_py_agent_commands_are_unchanged(monkeypatch, capsys):
    monkeypatch.setattr(cli, "main", lambda *a, **k: pytest.fail("the goal commands were reached"))
    monkeypatch.setattr(sys, "argv", ["run.py", "--list"])
    run_module.main()
    listed = capsys.readouterr().out
    assert "research:" in listed and "content:" in listed

    calls = []

    async def fake_run(agent_module, config, workspace, *, use_browser, model_name):
        calls.append((config.NAME, workspace.client, use_browser, model_name))

    monkeypatch.setattr(run_module, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["run.py", "research", "--client", "x", "--no-browser"])
    run_module.main()
    assert calls == [("research", "x", False, None)]


def test_the_runs_in_a_database_file_are_json_safe_for_the_run_listing(tmp_path):
    """`--runs` reads payloads as stored: a payload without a question must not break the listing."""
    world = world_with(tmp_path)
    runner = world.runner(Models(default=Script(then=no_model)))
    run = world.store.create_run(CLIENT, "toy_leads", spec_hash(world.registry.get("toy_leads")), {},
                                 max_steps=5, budget_usd=1.0)
    world.store.park(run.id, ("queued",), [("point", "odd", {"note": json.dumps({"a": 1})})])
    code, text = drive(runner, "goal", "--client", CLIENT, "--runs")
    assert code == 0 and f"run {run.id}  toy_leads  waiting_approval" in text
