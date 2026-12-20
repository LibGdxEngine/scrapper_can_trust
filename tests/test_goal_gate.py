"""The approval gate and the outbox: the deliver phase of a goal run, on the toy goals.

Everything here is offline. `toy_notes` (map over toy leads, a `send` Deliver
point on the channels email and whatsapp, switched on by the input `deliver`,
parent status `approved_dry_run`) and `toy_posts` (agentic, `publish`) are in
goal_toys.py. The first part calls the sender directly, the way no agent can;
the second part drives the runner.
"""

import ast
import asyncio
import inspect
import json
import os
import socket
import sqlite3
import time
from pathlib import Path

import pytest
from langchain_core.tools import StructuredTool

import marketing
from goal_toys import (
    ARABIC_ANSWERS,
    CLIENT,
    Models,
    Script,
    ToyTools,
    World,
    agent_tools,
    call,
    cards_spec,
    leads_spec,
    notes_script,
    notes_spec,
    posts_spec,
    say,
)
from marketing.core.profile import profile_for_client
from marketing.core.store import Store, UnfinishedRunExists
from marketing.core.workspace import RunLocked, Workspace
from marketing.goals import gate, outbox
from marketing.goals.criteria import ExactPerParent, NoPlaceholder
from marketing.goals.items import StartRefused
from marketing.goals.registry import default_registry
from marketing.goals.runner import GoalRunner, RunStateError
from marketing.goals.spec import ItemSpec, spec_hash
from marketing.tools import Toolbox

NOTES = "toy_notes"


@pytest.fixture(autouse=True)
def goal_env(monkeypatch):
    monkeypatch.setenv("GOAL_MODEL", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MODEL_FAST", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MAX_TOKENS", "1000")
    for name in ("GOAL_MODEL_WRITER", "MARKETING_GOAL_MAX_BUDGET_USD", "MARKETING_MODEL_PRICES"):
        monkeypatch.delenv(name, raising=False)


def go(coro):
    return asyncio.run(coro)


def sql(world, query, *args):
    db = sqlite3.connect(world.store.path)
    try:
        return db.execute(query, args).fetchall()
    finally:
        db.close()


def model_called(messages):
    raise AssertionError("a model was called")


def no_model():
    """Models for a runner that must not call one: a call fails the run, and so the test."""
    return Models(default=Script(then=model_called))


def make_world(tmp_path, *specs, **options):
    return World(tmp_path, *(specs or (leads_spec(), notes_spec(), posts_spec())), **options)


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


def notes_run(world, *, whatsapp=(), deliver=True, goal=NOTES, **script):
    """Run the notes goal once on the seeded leads; returns (runner, run, models)."""
    models = Models(default=Script(then=notes_script(*whatsapp, **script)))
    runner = world.runner(models)
    run = go(runner.execute(runner.start(CLIENT, goal, {"deliver": deliver}).id))
    return runner, run, models


def parked(tmp_path, *companies, whatsapp=(), **script):
    """A notes run waiting for its delivery answers: (world, runner, run, approvals by channel)."""
    world = make_world(tmp_path)
    seed_leads(world, *companies)
    runner, run, _ = notes_run(world, whatsapp=whatsapp, **script)
    assert run.status == "waiting_approval"
    return world, runner, run, {a.point: a for a in runner.pending_approvals(run.id)}


def outbox_rows(world):
    """(item key, channel, dedupe key, payload, dry_run, approval id), oldest first, read with plain SQL."""
    return [(key, channel, dedupe, json.loads(payload), dry_run, approval_id) for
            key, channel, dedupe, payload, dry_run, approval_id in sql(
                world, "SELECT i.item_key, o.channel, o.dedupe_key, o.payload_json, o.dry_run, o.approval_id "
                       "FROM outbox o JOIN goal_items i ON i.id = o.item_id ORDER BY o.id")]


def delivered_keys(world):
    return [row[0] for row in outbox_rows(world)]


def lead(world, key):
    return world.store.get_item_by_key(kind="toy_lead", item_key=key, client=CLIENT)


def lead_status(world, key):
    return lead(world, key).status


def note(world, run, lead_key):
    return world.store.get_item_by_key(kind="toy_note", item_key=f"{lead_key}/note", run_id=run.id)


def edit_note(world, run, lead_key, **changes):
    item = note(world, run, lead_key)
    saved, created = world.store.save_item(CLIENT, run.id, NOTES, "toy_note", "run", item.item_key,
                                           {**item.data, **changes})
    assert not created and saved.id == item.id
    return saved


def delivery_steps(runner, run_id, name=None):
    return [step for step in runner.steps(run_id)
            if step.kind == "delivery" and (name is None or step.name == name)]


def settled(runner, run_id):
    """The summaries of the delivery rows written after the answers."""
    return [step.summary for step in delivery_steps(runner, run_id) if step.name != "asked"]


# ---- the sender: nothing without an approval of exactly this ------------------------------------


def test_sender_writes_nothing_without_an_approval(tmp_path):
    world, _runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    spec = world.registry.get(NOTES)

    missing = outbox.deliver(world.store, 9999, spec)
    assert missing.refused and missing.delivered == [] and missing.file is None

    # An approved approval of another kind that lists the very same items and hashes.
    for kind in ("budget", "point", "publish"):
        forged = world.store.create_approval(run.id, kind, "email", asked["email"].payload)
        assert world.store.decide(forged.id, True, "approve", None)
        result = outbox.deliver(world.store, forged.id, spec, client_root=world.root)
        assert "not a send approval" in result.refused and result.delivered == [] and result.file is None

    # A goal with no Deliver point has no sender at all.
    assert outbox.deliver(world.store, asked["email"].id, world.registry.get("toy_leads")).refused
    assert outbox_rows(world) == []
    assert not (world.root / "goals" / NOTES / str(run.id) / "outbox").exists()


def test_sender_writes_nothing_for_a_pending_approval(tmp_path):
    world, _runner, _run, asked = parked(tmp_path, "Alpha", "Beta")
    result = outbox.deliver(world.store, asked["email"].id, world.registry.get(NOTES), client_root=world.root)
    assert result.refused == "the approval has not been answered" and result.file is None
    assert [(o.key, o.status, o.detail) for o in result.outcomes] == [
        ("alpha/note", outbox.NOT_DELIVERED, result.refused),
        ("beta/note", outbox.NOT_DELIVERED, result.refused)]
    assert outbox_rows(world) == []


def test_sender_writes_nothing_for_a_refused_approval(tmp_path):
    world, runner, _run, asked = parked(tmp_path, "Alpha", "Beta")
    assert runner.answer(asked["email"].id, "not now", client=CLIENT).status == "refused"
    result = outbox.deliver(world.store, asked["email"].id, world.registry.get(NOTES), client_root=world.root)
    assert result.refused == "the batch was refused" and result.delivered == [] and result.file is None
    assert outbox_rows(world) == []


def test_sender_skips_an_item_whose_hash_differs_from_the_approved_one(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma")
    runner.answer(asked["email"].id, "approve", client=CLIENT)
    edit_note(world, run, "beta", text="Hello Beta, and one more thing")  # after the owner saw it
    edit_note(world, run, "gamma", memo="call them on Monday")           # not part of what is delivered

    result = outbox.deliver(world.store, asked["email"].id, world.registry.get(NOTES))
    assert [(o.key, o.status) for o in result.outcomes] == [
        ("alpha/note", outbox.DELIVERED), ("beta/note", outbox.CHANGED), ("gamma/note", outbox.DELIVERED)]
    assert delivered_keys(world) == ["alpha/note", "gamma/note"]
    # A changed channel or addressee is a changed item too.
    stored = asked["email"].payload["items"][0]
    assert stored["hash"] == outbox.item_hash(stored["channel"], stored["dedupe_key"], stored["payload"])
    assert stored["hash"] != outbox.item_hash("whatsapp", stored["dedupe_key"], stored["payload"])
    assert stored["hash"] != outbox.item_hash(stored["channel"], "email:other:first", stored["payload"])
    assert stored["hash"] != outbox.item_hash(stored["channel"], stored["dedupe_key"],
                                              {**stored["payload"], "to": "omega"})


def test_sender_delivers_nothing_for_a_deleted_record_or_a_deleted_lead(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma")
    runner.answer(asked["email"].id, "approve", client=CLIENT)
    world.store.tombstone_item(note(world, run, "alpha").id)
    world.store.tombstone_item(lead(world, "beta").id)

    result = outbox.deliver(world.store, asked["email"].id, world.registry.get(NOTES))
    assert [(o.key, o.status) for o in result.outcomes] == [
        ("alpha/note", outbox.GONE), ("beta/note", outbox.GONE), ("gamma/note", outbox.DELIVERED)]
    assert delivered_keys(world) == ["gamma/note"]


def test_sender_makes_no_connection_attempt(tmp_path, monkeypatch):
    world, runner, _run, asked = parked(tmp_path, "Alpha", "Beta", whatsapp=("Beta",))
    for approval in asked.values():
        runner.answer(approval.id, "approve", client=CLIENT)

    attempts = []

    def recorder(name):
        def record(*args, **kwargs):
            attempts.append(name)
            raise AssertionError(f"the sender used the network: {name}")
        return record

    # Stricter than the suite's guard, which allows loopback: here any socket at all is a failure.
    spec = world.registry.get(NOTES)
    with monkeypatch.context() as patch:
        for name in ("connect", "connect_ex", "bind", "sendto", "__init__"):
            patch.setattr(socket.socket, name, recorder(f"socket.{name}"))
        for name in ("getaddrinfo", "create_connection", "gethostbyname"):
            patch.setattr(socket, name, recorder(name))
        results = [outbox.deliver(world.store, approval.id, spec, client_root=world.root)
                   for approval in asked.values()]
    assert attempts == []
    assert [result.delivered for result in results] == [["alpha/note"], ["beta/note"]]
    assert all(result.file is not None and result.file.is_file() for result in results)
    assert len(outbox_rows(world)) == 2


def test_outbox_has_no_live_path(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    runner.answer(asked["email"].id, "approve", client=CLIENT)
    go(runner.resume(run.id))
    assert [row[4] for row in outbox_rows(world)] == [1, 1]

    # The table refuses any other value, also for an update of an existing row.
    db = sqlite3.connect(world.store.path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE outbox SET dry_run = 0")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO outbox (approval_id, item_id, client, run_id, channel, dedupe_key, "
                       "payload_json, dry_run, created_at) SELECT approval_id, item_id, client, run_id, "
                       "channel, 'another-key', payload_json, 0, created_at FROM outbox LIMIT 1")
    finally:
        db.close()
    # The store's writer has no parameter for it, and the sender module reads no setting and
    # imports nothing that could reach a network.
    assert "dry_run" not in inspect.signature(Store.add_outbox).parameters
    tree = ast.parse(Path(outbox.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported == {"__future__", "hashlib", "json", "collections.abc", "dataclasses", "pathlib",
                        "typing", "marketing.core.store", "marketing.goals", "marketing.goals.items",
                        "marketing.goals.ledger", "marketing.goals.spec"}
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)} | {
        node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not names & {"getenv", "environ", "os", "httpx", "socket", "requests", "smtplib", "urlopen"}


# ---- approve: one dry-run row per approved item ------------------------------------------------


def test_delivery_asks_one_approval_per_channel_all_at_once(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma", whatsapp=("Beta",))
    assert run.reason == "" and run.finished_at is None and run.output is not None
    assert [(a.seq, a.kind, a.point, a.status) for a in runner.approvals(run.id)] == [
        (1, "send", "email", "pending"), (2, "send", "whatsapp", "pending")]

    payload = asked["email"].payload
    assert set(payload) == {"question", "summary", "kind", "channel", "dry_run", "estimated_cost_usd",
                            "redelivery", "run_reason", "items"}
    assert (payload["kind"], payload["channel"], payload["dry_run"], payload["estimated_cost_usd"],
            payload["redelivery"], payload["run_reason"]) == ("send", "email", True, 0.0, False, "")
    assert payload["summary"] == "2 toy_note item(s) on email" and "dry run" in payload["question"]
    alpha = note(world, run, "alpha")
    assert payload["items"][0] == {
        "key": "alpha/note", "item_id": alpha.id, "channel": "email",
        "dedupe_key": "email:alpha:first-contact", "payload": {"to": "alpha", "text": "Hello Alpha"},
        "text": "to: alpha\ntext: Hello Alpha",
        "hash": outbox.item_hash("email", "email:alpha:first-contact",
                                 {"to": "alpha", "text": "Hello Alpha"})}
    assert [item["key"] for item in payload["items"]] == ["alpha/note", "gamma/note"]
    assert [item["key"] for item in asked["whatsapp"].payload["items"]] == ["beta/note"]

    asked_rows = delivery_steps(runner, run.id, "asked")
    assert [(s.counted, s.cost_usd, s.args["approval_id"]) for s in asked_rows] == [
        (False, 0.0, asked["email"].id), (False, 0.0, asked["whatsapp"].id)]
    assert outbox_rows(world) == [] and lead_status(world, "alpha") == "new"

    # The run continues only when every approval is decided; nothing is delivered before that.
    assert go(runner.resume(run.id)).status == "waiting_approval"
    runner.answer(asked["whatsapp"].id, "approve", client=CLIENT)
    assert go(runner.resume(run.id)).status == "waiting_approval" and outbox_rows(world) == []
    runner.answer(asked["email"].id, "approve", client=CLIENT)
    done = go(runner.resume(run.id))
    assert (done.status, done.reason) == ("done", "") and done.finished_at is not None
    assert len(outbox_rows(world)) == 3


def test_approve_gives_exactly_one_dry_run_row_per_approved_item(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma", whatsapp=("Beta",))
    for approval in asked.values():
        assert runner.answer(approval.id, "approve", client=CLIENT).decision is None
    assert go(runner.resume(run.id)).status == "done"

    assert outbox_rows(world) == [
        ("alpha/note", "email", "email:alpha:first-contact", {"to": "alpha", "text": "Hello Alpha"}, 1,
         asked["email"].id),
        ("gamma/note", "email", "email:gamma:first-contact", {"to": "gamma", "text": "Hello Gamma"}, 1,
         asked["email"].id),
        ("beta/note", "whatsapp", "whatsapp:beta:first-contact", {"to": "beta", "text": "Hello Beta"}, 1,
         asked["whatsapp"].id)]
    assert [(row.item_id, row.dry_run, row.run_id, row.client) for row in runner.outbox(run.id)] == [
        (note(world, run, key).id, True, run.id, CLIENT) for key in ("alpha", "gamma", "beta")]
    assert settled(runner, run.id) == ["email: delivered 2 of 2 (dry run: written to the outbox)",
                                       "whatsapp: delivered 1 of 1 (dry run: written to the outbox)"]


def test_approving_a_subset_writes_only_the_subset(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma")
    decided = runner.answer(asked["email"].id, "approve", client=CLIENT, items=["gamma/note", "alpha/note"])
    assert (decided.status, decided.decision) == ("approved", {"items": ["gamma/note", "alpha/note"]})
    done = go(runner.resume(run.id))

    assert done.status == "done"
    assert delivered_keys(world) == ["alpha/note", "gamma/note"]
    assert settled(runner, run.id) == ["email: delivered 2 of 3 (dry run: written to the outbox)",
                                       "email: skipped: the owner did not approve it: beta/note"]
    assert [s.summary for s in runner.steps(run.id) if s.kind == "approval"] == ["approved 2 of 3 item(s)"]


def test_calling_the_sender_again_adds_no_row(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    runner.answer(asked["email"].id, "approve", client=CLIENT)
    spec = world.registry.get(NOTES)
    first = outbox.deliver(world.store, asked["email"].id, spec, client_root=world.root)
    rows = outbox_rows(world)
    assert first.delivered == ["alpha/note", "beta/note"] and len(rows) == 2
    exported = first.file.read_bytes()

    for _ in range(2):
        again = outbox.deliver(world.store, asked["email"].id, spec, client_root=world.root)
        assert again.delivered == [] and again.keys(outbox.ALREADY_DELIVERED) == ["alpha/note", "beta/note"]
        assert again.file == first.file and again.file.read_bytes() == exported
    assert outbox_rows(world) == rows
    assert go(runner.resume(run.id)).status == "done" and outbox_rows(world) == rows


def test_delivering_again_in_a_later_continuation_adds_no_row(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma")
    runner.answer(asked["email"].id, "approve", client=CLIENT, items=["alpha/note"])
    assert go(runner.resume(run.id)).status == "done"
    first = sql(world, "SELECT id, item_id, approval_id, created_at FROM outbox")

    # A later round delivers the rest; the first approval is not delivered a second time.
    again = runner.redeliver(run.id, client=CLIENT)
    (second,) = runner.pending_approvals(again.id)
    runner.answer(second.id, "approve", client=CLIENT)
    assert go(world.runner(no_model()).resume(run.id)).status == "done"
    assert sql(world, "SELECT id, item_id, approval_id, created_at FROM outbox")[:1] == first
    assert delivered_keys(world) == ["alpha/note", "beta/note", "gamma/note"]
    assert [s.args["approval_id"] for s in delivery_steps(runner, run.id, "delivered")] == [
        asked["email"].id, second.id]
    assert sql(world, "SELECT COUNT(*), COUNT(DISTINCT item_id), COUNT(DISTINCT dedupe_key) FROM outbox") == [
        (3, 3, 3)]


def test_crash_after_the_outbox_rows_were_written_delivers_nothing_twice(tmp_path, monkeypatch):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    runner.answer(asked["email"].id, "approve", client=CLIENT)
    real, crashes = Store.set_item_status, []

    def crashing(self, item_id, status):
        if not crashes:
            crashes.append(1)
            raise sqlite3.OperationalError("disk I/O error")  # the process "dies" after the sender ran
        return real(self, item_id, status)

    monkeypatch.setattr(Store, "set_item_status", crashing)
    with pytest.raises(sqlite3.OperationalError):
        go(runner.resume(run.id))
    assert runner.run(run.id).status == "failed" and len(outbox_rows(world)) == 2
    assert lead_status(world, "alpha") == "new" and delivery_steps(runner, run.id, "delivered") == []

    done = go(world.runner(no_model()).resume(run.id))
    assert done.status == "done" and len(outbox_rows(world)) == 2
    assert (lead_status(world, "alpha"), lead_status(world, "beta")) == ("approved_dry_run",) * 2
    assert settled(runner, run.id) == ["email: delivered 2 of 2 (dry run: written to the outbox)"]


# ---- the answer ------------------------------------------------------------------------------


def test_unknown_item_keys_are_refused_and_nothing_is_recorded(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    steps_before = len(runner.steps(run.id))
    with pytest.raises(gate.ApprovalError, match="has no item 'gamma/note'") as error:
        runner.answer(asked["email"].id, "approve", client=CLIENT, items=["alpha/note", "gamma/note"])
    assert "alpha/note, beta/note" in str(error.value)  # the keys that can be named
    with pytest.raises(gate.ApprovalError, match="at least one item"):
        runner.answer(asked["email"].id, "approve", client=CLIENT, items=[])
    assert runner.pending_approvals(run.id) == [asked["email"]]
    assert len(runner.steps(run.id)) == steps_before and outbox_rows(world) == []

    # The first answer stands, whatever is sent afterwards.
    first = runner.answer(asked["email"].id, "approve", client=CLIENT, items=["beta/note"])
    assert runner.answer(asked["email"].id, "no", client=CLIENT) == first
    assert runner.answer(asked["email"].id, "approve", client=CLIENT) == first
    assert runner.answer(asked["email"].id, "approve", client=CLIENT, items=["alpha/note"]) == first
    go(runner.resume(run.id))
    assert delivered_keys(world) == ["beta/note"]


def test_any_reply_but_approve_refuses_the_batch(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", whatsapp=("Beta",))
    # Item keys sent with a refusal approve nothing.
    refused = runner.answer(asked["email"].id, "Approve", client=CLIENT, items=["alpha/note"])
    assert (refused.status, refused.decision, refused.reply) == ("refused", None, "Approve")
    assert runner.answer(asked["whatsapp"].id, "yes", client=CLIENT).status == "refused"
    done = go(runner.resume(run.id))
    assert (done.status, done.reason) == ("done", "")  # a refusal is not a failed criterion
    assert outbox_rows(world) == []
    assert (lead_status(world, "alpha"), lead_status(world, "beta")) == ("new", "new")
    assert settled(runner, run.id) == [
        "email: delivered 0 of 1 (dry run: written to the outbox)",
        "email: skipped: the batch was refused: alpha/note",
        "whatsapp: delivered 0 of 1 (dry run: written to the outbox)",
        "whatsapp: skipped: the batch was refused: beta/note"]
    assert runner.dry_run_files(run.id) == []


def test_another_client_cannot_answer_or_redeliver(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    with pytest.raises(gate.ApprovalError) as theirs:
        runner.answer(asked["email"].id, "approve", client="rival")
    with pytest.raises(gate.ApprovalError) as missing:
        runner.answer(9999, "approve", client="rival")
    # The same words for "not yours" and "does not exist": ids cannot be probed.
    assert str(theirs.value).replace(str(asked["email"].id), "N") == str(missing.value).replace("9999", "N")
    assert runner.pending_approvals(run.id) == [asked["email"]]

    runner.answer(asked["email"].id, "no", client=CLIENT)
    assert go(runner.resume(run.id)).status == "done"
    for read in (runner.redeliver, runner.outbox, runner.dry_run_files):
        with pytest.raises(LookupError):
            read(run.id, client="rival")
    assert len(runner.approvals(run.id)) == 1 and runner.run(run.id).status == "done"
    assert outbox_rows(world) == []


# ---- a decided approval closes delivery; redelivery opens it again -----------------------------


def test_decided_approval_closes_delivery_for_its_items(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma", "Delta", whatsapp=("Beta",))
    runner.answer(asked["email"].id, "approve", client=CLIENT, items=["alpha/note"])  # gamma, delta left out
    runner.answer(asked["whatsapp"].id, "no", client=CLIENT)                           # beta refused

    done = go(runner.resume(run.id))
    # Three items are not delivered, and the run does not ask about them again by itself.
    assert (done.status, done.reason) == ("done", "") and runner.pending_approvals(run.id) == []
    assert len(runner.approvals(run.id)) == 2 and delivered_keys(world) == ["alpha/note"]
    with pytest.raises(RunStateError):
        go(runner.resume(run.id))
    assert len(runner.approvals(run.id)) == 2

    # The same rule where the batches are formed: the run itself takes no
    # item of a decided approval; only a redelivery the owner asks for does.
    spec = world.registry.get(NOTES)
    by_itself, _ = outbox.open_entries(world.store, spec, done, world.root)
    on_request, _ = outbox.open_entries(world.store, spec, done, world.root, again=True)
    assert by_itself == []
    assert sorted(entry.key for entry in on_request) == ["beta/note", "delta/note", "gamma/note"]


def test_refused_batch_is_asked_again_only_on_redeliver_as_a_new_approval_row(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma", whatsapp=("Beta",))
    runner.answer(asked["email"].id, "no", client=CLIENT)
    runner.answer(asked["whatsapp"].id, "approve", client=CLIENT)
    assert go(runner.resume(run.id)).status == "done" and delivered_keys(world) == ["beta/note"]

    again = world.runner(no_model()).redeliver(run.id, client=CLIENT)
    assert (again.status, again.reason, again.finished_at) == ("waiting_approval", "", None)
    approvals = runner.approvals(run.id)
    assert [(a.id, a.status) for a in approvals[:2]] == [(asked["email"].id, "refused"),
                                                         (asked["whatsapp"].id, "approved")]
    (new,) = approvals[2:]
    assert (new.seq, new.kind, new.point, new.status) == (3, "send", "email", "pending")
    assert new.id not in {a.id for a in asked.values()} and new.payload["redelivery"] is True
    assert [item["key"] for item in new.payload["items"]] == ["alpha/note", "gamma/note"]

    runner.answer(new.id, "approve", client=CLIENT, items=["gamma/note"])
    done = go(runner.resume(run.id))
    assert (done.status, done.reason) == ("done", "")
    assert delivered_keys(world) == ["beta/note", "gamma/note"]
    assert [(a.id, a.status) for a in runner.approvals(run.id)] == [
        (asked["email"].id, "refused"), (asked["whatsapp"].id, "approved"), (new.id, "approved")]


def test_redeliver_with_nothing_left_is_a_message_not_a_row(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    runner.answer(asked["email"].id, "approve", client=CLIENT)
    done = go(runner.resume(run.id))
    before = (len(runner.approvals(run.id)), len(runner.steps(run.id)), outbox_rows(world))

    with pytest.raises(gate.DeliveryRefused, match="nothing to redeliver"):
        runner.redeliver(run.id, client=CLIENT)
    assert (len(runner.approvals(run.id)), len(runner.steps(run.id)), outbox_rows(world)) == before
    assert runner.run(run.id) == done


def test_redeliver_on_a_parked_run_settles_the_answers_and_asks_what_is_left(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", whatsapp=("Beta",))
    runner.answer(asked["whatsapp"].id, "approve", client=CLIENT)
    with pytest.raises(gate.DeliveryRefused, match="waiting for an answer already"):
        runner.redeliver(run.id, client=CLIENT)
    assert len(runner.approvals(run.id)) == 2 and outbox_rows(world) == []

    runner.answer(asked["email"].id, "no", client=CLIENT)
    again = runner.redeliver(run.id, client=CLIENT)  # not resumed in between
    assert again.status == "waiting_approval" and delivered_keys(world) == ["beta/note"]
    assert lead_status(world, "beta") == "approved_dry_run"
    (new,) = runner.pending_approvals(run.id)
    assert [item["key"] for item in new.payload["items"]] == ["alpha/note"]
    runner.answer(new.id, "approve", client=CLIENT)
    assert go(runner.resume(run.id)).status == "done"
    assert delivered_keys(world) == ["beta/note", "alpha/note"]
    assert len(delivery_steps(runner, run.id, "delivered")) == 3  # each approval settled exactly once


def test_redelivery_round_occupies_the_goal_and_ends_as_the_criteria_say(tmp_path):
    world = make_world(tmp_path)
    seed_leads(world, "Alpha", "Beta")
    runner, run, _ = notes_run(world, deliver=False)
    # The condition was off: the run never asked.
    assert run.status == "done" and runner.approvals(run.id) == [] and outbox_rows(world) == []

    parked_again = runner.redeliver(run.id, client=CLIENT)  # the owner's explicit request replaces it
    assert parked_again.status == "waiting_approval" and parked_again.finished_at is None
    (asked,) = runner.pending_approvals(run.id)
    assert asked.payload["run_reason"] == "" and len(asked.payload["items"]) == 2
    with pytest.raises(UnfinishedRunExists):
        runner.start(CLIENT, NOTES, {"deliver": True})  # the goal's one unfinished run is this one
    runner.answer(asked.id, "no", client=CLIENT)
    done = go(runner.resume(run.id))
    assert (done.status, done.reason) == ("done", "") and done.finished_at is not None

    # A record removed during a round: the criteria decide again, and now they fail.
    runner.redeliver(run.id, client=CLIENT)
    (asked,) = runner.pending_approvals(run.id)
    world.store.tombstone_item(note(world, run, "beta").id)
    runner.answer(asked.id, "approve", client=CLIENT)
    ended = go(runner.resume(run.id))
    assert (ended.status, ended.reason) == ("not_done", "criteria")
    assert delivered_keys(world) == ["alpha/note"]
    assert ended.report["unmet"] and ended.report["records"] == 1


def test_redeliver_is_refused_with_a_reason_and_writes_nothing(tmp_path):
    world = make_world(tmp_path)
    leads = seed_leads(world, "Alpha")
    runner, run, _ = notes_run(world, deliver=False)

    def refused(run_id, match, by=runner):
        before = sql(world, "SELECT COUNT(*) FROM approvals")
        with pytest.raises(gate.DeliveryRefused, match=match):
            by.redeliver(run_id, client=CLIENT)
        assert sql(world, "SELECT COUNT(*) FROM approvals") == before

    refused(leads.id, "nothing to send or publish")            # a goal without a Deliver point
    other = World(tmp_path / "other", leads_spec(), notes_spec(lead_prompt="Another prompt."))
    refused(run.id, "definition .* changed", by=world.runner(no_model(), registry=other.registry))

    queued = runner.start(CLIENT, NOTES, {"deliver": True})
    refused(queued.id, "is queued; only a finished run")        # it has not finished its work
    refused(run.id, "cannot be opened again")                   # another run of the goal is unfinished
    assert runner.run(run.id).status == "done"
    runner.stop(queued.id, client=CLIENT)
    refused(queued.id, "is stopped; only a finished run")
    with pytest.raises(LookupError):
        runner.redeliver(9999, client=CLIENT)

    held = Workspace(CLIENT, world.clients_dir)
    with held.run_lock(f"goal-{NOTES}"), pytest.raises(RunLocked):
        runner.redeliver(run.id, client=CLIENT)                 # a segment of the goal is running
    assert runner.redeliver(run.id, client=CLIENT).status == "waiting_approval"


def test_redeliver_closes_a_question_the_run_ended_without(tmp_path):
    world = make_world(tmp_path)
    seed_leads(world, "Alpha")
    runner, run, _ = notes_run(world, deliver=False)
    # What a run with two before_run points leaves when one is refused: the run is over, and the
    # other question is still pending, where it can never be answered.
    stale = world.store.create_approval(run.id, "point", "images", {"question": "Generate 8 images?"})
    with pytest.raises(gate.ApprovalError, match="nothing left to approve"):
        runner.answer(stale.id, "approve", client=CLIENT)

    runner.redeliver(run.id, client=CLIENT)
    closed = world.store.get_approval(stale.id)
    assert (closed.status, closed.reply) == ("refused", "closed: the run ended before it was answered")
    (asked,) = runner.pending_approvals(run.id)  # only the delivery question holds the run now
    runner.answer(asked.id, "approve", client=CLIENT)
    assert go(runner.resume(run.id)).status == "done" and delivered_keys(world) == ["alpha/note"]


# ---- what is delivered, and to whom ------------------------------------------------------------


def test_parent_status_is_applied_only_to_delivered_items_parents(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma", "Delta", "Echo",
                                       whatsapp=("Echo",))
    runner.answer(asked["email"].id, "approve", client=CLIENT,
                  items=["alpha/note", "beta/note", "delta/note"])
    runner.answer(asked["whatsapp"].id, "no", client=CLIENT)
    edit_note(world, run, "beta", text="Hello Beta!!")  # approved, then changed
    world.store.set_item_status(lead(world, "delta").id, "contacted")  # the owner's, set while the run waited

    assert go(runner.resume(run.id)).status == "done"
    assert delivered_keys(world) == ["alpha/note", "delta/note"]
    assert {key: lead_status(world, key) for key in ("alpha", "beta", "gamma", "delta", "echo")} == {
        "alpha": "approved_dry_run",  # delivered
        "beta": "new",                # approved, but changed since: not delivered
        "gamma": "new",               # left out of the approved subset
        "delta": "contacted",         # delivered, but the owner's status is the owner's
        "echo": "new",                # its batch was refused
    }


def test_item_edited_between_the_question_and_the_answer_is_offered_again_by_redeliver(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    edit_note(world, run, "beta", text="Hello Beta, with a new offer")
    runner.answer(asked["email"].id, "approve", client=CLIENT)  # the owner saw the old text

    done = go(runner.resume(run.id))
    assert done.status == "done" and delivered_keys(world) == ["alpha/note"]
    assert lead_status(world, "beta") == "new"
    assert [s.summary for s in delivery_steps(runner, run.id, "skipped")] == [
        "email: skipped: changed since it was approved: beta/note"]

    runner.redeliver(run.id, client=CLIENT)
    (new,) = runner.pending_approvals(run.id)
    (item,) = new.payload["items"]
    old = asked["email"].payload["items"][1]
    assert (item["key"], item["payload"]["text"]) == ("beta/note", "Hello Beta, with a new offer")
    assert item["hash"] != old["hash"] and old["payload"]["text"] == "Hello Beta"
    runner.answer(new.id, "approve", client=CLIENT)
    assert go(runner.resume(run.id)).status == "done"
    assert outbox_rows(world)[1][:4] == ("beta/note", "email", "email:beta:first-contact",
                                         {"to": "beta", "text": "Hello Beta, with a new offer"})
    assert lead_status(world, "beta") == "approved_dry_run"


def test_two_runs_cannot_deliver_the_same_dedupe_key(tmp_path):
    # A second goal that writes the same message to the same lead (same dedupe key), so both
    # runs can wait for their answers at the same time.
    base = notes_spec().item
    twin = notes_spec(key="toy_twin", title="Toy twin", item=ItemSpec(
        kind="toy_twin_note", model=base.model, key=base.key, scope="run",
        complete_fields=("channel", "text"), parent_field="lead"))
    world = make_world(tmp_path, leads_spec(), notes_spec(), twin)
    seed_leads(world, "Alpha", "Beta")
    runner, first, _ = notes_run(world)

    def twin_run():
        models = Models(default=Script(then=notes_script(tool="save_toy_twin_note")))
        return go(world.runner(models).execute(runner.start(CLIENT, "toy_twin", {"deliver": True}).id))

    second = twin_run()
    assert first.status == second.status == "waiting_approval"
    for run in (first, second):
        (asked,) = runner.pending_approvals(run.id)
        runner.answer(asked.id, "approve", client=CLIENT)

    assert go(runner.resume(first.id)).status == "done"
    rows = outbox_rows(world)
    assert [row[2] for row in rows] == ["email:alpha:first-contact", "email:beta:first-contact"]
    assert go(runner.resume(second.id)).status == "done"
    assert outbox_rows(world) == rows and runner.outbox(second.id) == []
    assert settled(runner, second.id) == [
        "email: delivered 0 of 2 (dry run: written to the outbox)",
        f"email: skipped: already delivered by run {first.id}: alpha/note, beta/note"]

    # Asking is closed as well: a run whose messages are all in the outbox does not park, and
    # an earlier run that did not deliver has nothing to redeliver.
    world.store.set_item_status(lead(world, "alpha").id, "new")
    third = twin_run()
    assert third.status == "done" and runner.approvals(third.id) == []
    assert [s.summary for s in delivery_steps(runner, third.id)] == ["skipped: already delivered: alpha/note"]
    with pytest.raises(gate.DeliveryRefused, match=r"nothing to redeliver \(2 already delivered\)"):
        runner.redeliver(second.id, client=CLIENT)
    assert outbox_rows(world) == rows


def test_record_that_is_not_complete_or_fails_a_criterion_is_not_offered(tmp_path):
    spec = notes_spec(done=(ExactPerParent(n=1), NoPlaceholder(fields=("text",))))
    world = make_world(tmp_path, leads_spec(), spec)
    seed_leads(world, "Alpha", "Beta", "Gamma")
    texts = {"Alpha": "Hello Alpha", "Beta": "Hello [first name]", "Gamma": "Hello Gamma"}
    runner, run, _ = notes_run(world, text=texts.__getitem__, skip=("Gamma",))

    # The run did not meet its criteria; what is complete and passes is still put to the owner.
    assert run.status == "waiting_approval"
    (asked,) = runner.pending_approvals(run.id)
    assert [item["key"] for item in asked.payload["items"]] == ["alpha/note"]
    assert asked.payload["run_reason"] == "criteria"
    assert sorted(s.summary for s in delivery_steps(runner, run.id, "skipped")) == [
        "skipped: fails NoPlaceholder: beta/note", "skipped: not complete: gamma/note"]

    # Delivery never changes done / not_done: approving everything offered leaves it not done.
    runner.answer(asked.id, "approve", client=CLIENT)
    ended = go(runner.resume(run.id))
    assert (ended.status, ended.reason) == ("not_done", "criteria")
    assert delivered_keys(world) == ["alpha/note"]
    with pytest.raises(gate.DeliveryRefused, match="nothing to redeliver"):
        runner.redeliver(run.id, client=CLIENT)


def test_publish_goal_without_a_parent_delivers_behind_a_publish_approval(tmp_path):
    world = make_world(tmp_path)
    script = Script(
        call("save_toy_post", title="Spring offer", channel="site", body="Fresh beans this week."),
        call("save_toy_post", title="Open day", channel="social", body="Visit us on Friday."),
        say("done"))
    runner = world.runner(Models(default=script))
    run = go(runner.execute(runner.start(CLIENT, "toy_posts", {"count": 2}).id))

    assert run.status == "waiting_approval"  # no condition: a goal with a Deliver point always asks
    site, social = runner.pending_approvals(run.id)
    assert [(a.kind, a.point, a.payload["question"].split()[0]) for a in (site, social)] == [
        ("publish", "site", "Publish"), ("publish", "social", "Publish")]
    runner.answer(site.id, "approve", client=CLIENT)
    runner.answer(social.id, "later", client=CLIENT)
    assert go(runner.resume(run.id)).status == "done"
    assert outbox_rows(world) == [("spring-offer", "site", "site:spring-offer",
                                   {"title": "Spring offer", "body": "Fresh beans this week."}, 1, site.id)]


# ---- delivery is a phase of the run: lock, spec hash, stop, no model, a new process ------------------


def test_parked_delivery_is_answered_after_a_new_runner_object_and_the_run_completes(tmp_path):
    world, _first, run, asked = parked(tmp_path, "Alpha", "Beta", whatsapp=("Beta",))

    # A restart: another Store object on the same file, a runner that has never seen the run.
    later = GoalRunner(Store(world.store.path), registry=world.registry, clients_dir=world.clients_dir,
                       model_factory=no_model(), tool_wrapper=world.search, extra_tools=world.tools.defs())
    assert later.run(run.id).status == "waiting_approval"
    assert [a.id for a in later.pending_approvals(run.id)] == [a.id for a in asked.values()]
    later.answer(asked["email"].id, "approve", client=CLIENT)
    later.answer(asked["whatsapp"].id, "approve", client=CLIENT)
    done = go(later.resume(run.id))

    assert (done.status, done.reason) == ("done", "")
    assert delivered_keys(world) == ["alpha/note", "beta/note"]
    assert (lead_status(world, "alpha"), lead_status(world, "beta")) == ("approved_dry_run",) * 2
    assert done.output["criteria"] and [path.name for path in later.dry_run_files(run.id)] == [
        f"approval-{asked['email'].id}.json", f"approval-{asked['whatsapp'].id}.json"]


def test_delivery_makes_no_model_call_and_costs_nothing(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    steps, cost = run.steps, run.cost_usd
    model_rows = len([s for s in runner.steps(run.id) if s.kind == "model"])
    runner.answer(asked["email"].id, "approve", client=CLIENT)

    done = go(world.runner(no_model()).resume(run.id))
    assert done.status == "done" and (done.steps, done.cost_usd) == (steps, cost) and steps == 4
    assert len([s for s in runner.steps(run.id) if s.kind == "model"]) == model_rows
    rows = delivery_steps(runner, run.id)
    assert [s.name for s in rows] == ["asked", "delivered"]
    assert all(not s.counted and s.cost_usd == 0.0 and s.agent == gate.RUNNER for s in rows)
    assert sql(world, "SELECT r.cost_usd = (SELECT SUM(cost_usd) FROM goal_steps WHERE run_id = r.id), "
                      "r.steps = (SELECT COUNT(*) FROM goal_steps WHERE run_id = r.id AND counted = 1) "
                      "FROM goal_runs r WHERE r.id = ?", run.id) == [(1, 1)]


def test_stop_while_waiting_for_a_delivery_answer_delivers_nothing(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", whatsapp=("Beta",))
    runner.answer(asked["email"].id, "approve", client=CLIENT)  # approved, then the owner stops the run
    stopped = runner.stop(run.id, client=CLIENT)
    assert (stopped.status, stopped.reason) == ("stopped", "stopped")

    with pytest.raises(gate.ApprovalError, match="is stopped"):
        runner.answer(asked["whatsapp"].id, "approve", client=CLIENT)
    with pytest.raises(RunStateError):
        go(runner.resume(run.id))
    with pytest.raises(gate.DeliveryRefused, match="is stopped; only a finished run"):
        runner.redeliver(run.id, client=CLIENT)
    # The sender itself refuses the approved batch of a stopped run.
    result = outbox.deliver(world.store, asked["email"].id, world.registry.get(NOTES), client_root=world.root)
    assert result.refused == "the run is stopped" and result.delivered == [] and result.file is None
    assert outbox_rows(world) == [] and lead_status(world, "alpha") == "new"
    assert runner.dry_run_files(run.id) == []


def test_delivery_checks_the_spec_hash_and_runs_under_the_run_lock(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta")
    runner.answer(asked["email"].id, "approve", client=CLIENT)

    held = Workspace(CLIENT, world.clients_dir)
    with held.run_lock(f"goal-{NOTES}"), pytest.raises(RunLocked):
        go(runner.resume(run.id))
    assert outbox_rows(world) == [] and runner.run(run.id).status == "waiting_approval"

    # The goal's definition changed while the run waited: what was approved was made under other rules.
    changed = World(tmp_path / "other", leads_spec(), notes_spec(lead_prompt="Another prompt.")).registry
    assert outbox.deliver(world.store, asked["email"].id, changed.get(NOTES)).refused.startswith(
        "the goal's definition changed")
    stale = go(world.runner(no_model(), registry=changed).resume(run.id))
    assert (stale.status, stale.reason) == ("stale", "spec_changed")
    assert outbox_rows(world) == [] and lead_status(world, "alpha") == "new"


def test_delivery_batches_are_parked_in_one_transaction(tmp_path, monkeypatch):
    world = make_world(tmp_path)
    seed_leads(world, "Alpha", "Beta")
    real, crashes = Store.park, []

    def crashing(self, *args, **kwargs):
        if not crashes:
            crashes.append(1)
            raise sqlite3.OperationalError("disk I/O error")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Store, "park", crashing)
    models = Models(default=Script(then=notes_script("Beta")))
    runner = world.runner(models)
    run = runner.start(CLIENT, NOTES, {"deliver": True})
    with pytest.raises(sqlite3.OperationalError):
        go(runner.execute(run.id))
    assert runner.run(run.id).status == "failed" and runner.approvals(run.id) == []

    # Continued: the saved notes are settled, so no model call is needed; both channels are asked once.
    calls = models.calls()
    again = go(runner.resume(run.id))
    assert again.status == "waiting_approval" and models.calls() == calls
    assert [(a.point, a.status) for a in runner.approvals(run.id)] == [
        ("email", "pending"), ("whatsapp", "pending")]


def test_delivery_condition_reads_the_inputs(tmp_path):
    world = make_world(tmp_path)
    seed_leads(world, "Alpha")
    runner, run, _ = notes_run(world, deliver=False)
    assert run.status == "done" and runner.approvals(run.id) == [] and delivery_steps(runner, run.id) == []
    assert lead_status(world, "alpha") == "new" and runner.outbox(run.id) == []
    with pytest.raises(StartRefused):
        runner.start(CLIENT, NOTES, {"deliver": "perhaps"})


# ---- what is stored and exported --------------------------------------------------------------

ARABIC_NOTE = ("مَرْحَبًا بِكُمْ، نُقَدِّمُ قَهْوَةً مُخْتَصَّةً "
               "طَازَجَةً لِمَقْهَاكُمْ")


def test_arabic_payload_reaches_the_outbox_row_and_the_export_file_unchanged(tmp_path):
    world = make_world(tmp_path, answers=ARABIC_ANSWERS)
    seed_leads(world, "مقهى النيل", "Alpha")
    runner, run, _ = notes_run(world, text=lambda company: f"{ARABIC_NOTE} ({company})")
    (asked,) = runner.pending_approvals(run.id)
    expected = f"{ARABIC_NOTE} (مقهى النيل)"
    assert asked.payload["items"][0]["payload"] == {"to": "مقهى النيل", "text": expected}
    assert expected in asked.payload["items"][0]["text"]
    runner.answer(asked.id, "approve", client=CLIENT)
    assert go(runner.resume(run.id)).status == "done"

    # The row as SQLite holds it: the text itself, not \\u escapes.
    ((stored, dedupe),) = sql(world, "SELECT payload_json, dedupe_key FROM outbox WHERE dedupe_key LIKE ?",
                              "%النيل%")
    assert expected in stored and "\\u" not in stored and dedupe == "email:مقهى النيل:first-contact"
    assert runner.outbox(run.id)[0].payload == {"to": "مقهى النيل", "text": expected}

    (path,) = runner.dry_run_files(run.id)
    relative = path.relative_to(world.root).as_posix()
    assert relative == f"goals/{NOTES}/{run.id}/outbox/approval-{asked.id}.json" and relative.isascii()
    raw = path.read_bytes()
    assert expected.encode("utf-8") in raw and b"\\u" not in raw
    document = json.loads(raw.decode("utf-8"))
    assert document["dry_run"] is True and "nothing was sent" in document["note"].lower()
    assert (document["goal"], document["run_id"], document["approval_id"], document["kind"],
            document["channel"]) == (NOTES, run.id, asked.id, "send", "email")
    assert document["delivered"] == [
        {"key": "مقهى النيل/note", "channel": "email",
         "dedupe_key": "email:مقهى النيل:first-contact",
         "payload": {"to": "مقهى النيل", "text": expected}},
        {"key": "alpha/note", "channel": "email", "dedupe_key": "email:alpha:first-contact",
         "payload": {"to": "alpha", "text": f"{ARABIC_NOTE} (Alpha)"}}]
    assert document["not_delivered"] == []
    # The run's own export files are where they were, with the same names.
    assert set(runner.export_paths(run.id)) == {"folder", "json", "markdown", "csv"}


def test_export_file_lists_what_was_left_out_and_why(tmp_path):
    world, runner, run, asked = parked(tmp_path, "Alpha", "Beta", "Gamma")
    edit_note(world, run, "beta", text="changed")
    runner.answer(asked["email"].id, "approve", client=CLIENT, items=["alpha/note", "beta/note"])
    go(runner.resume(run.id))
    (path,) = runner.dry_run_files(run.id)
    document = json.loads(path.read_text(encoding="utf-8"))
    assert [entry["key"] for entry in document["delivered"]] == ["alpha/note"]
    assert document["not_delivered"] == [
        {"key": "beta/note", "reason": "changed since it was approved"},
        {"key": "gamma/note", "reason": "the owner did not approve it"}]


def test_no_provider_key_reaches_an_outbox_row_or_an_export_file(tmp_path):
    sentinels = [os.environ["OPENROUTER_API_KEY"], os.environ["TREG_TOKEN"]]
    assert all("sentinel" in value for value in sentinels)
    world = make_world(tmp_path)
    seed_leads(world, "Alpha", "Beta")
    # A model talked into writing a key, and a record changed behind the save tool's back.
    runner, run, _ = notes_run(world, deliver=False, text=lambda company: f"Hello {company} {sentinels[0]}")
    edit_note(world, run, "beta", text=f"token {sentinels[1]} and key {sentinels[0]}")

    runner.redeliver(run.id, client=CLIENT)
    (asked,) = runner.pending_approvals(run.id)
    assert asked.payload["items"][1]["payload"]["text"] == "token [redacted] and key [redacted]"
    runner.answer(asked.id, "approve", client=CLIENT)
    assert go(runner.resume(run.id)).status == "done" and len(outbox_rows(world)) == 2

    stored = json.dumps(sql(world, "SELECT * FROM outbox") + sql(world, "SELECT * FROM approvals")
                        + sql(world, "SELECT * FROM goal_steps"), ensure_ascii=False)
    files = list((world.root / "goals" / NOTES / str(run.id) / "outbox").iterdir())
    assert files == runner.dry_run_files(run.id) and "[redacted]" in files[0].read_text(encoding="utf-8")
    for value in sentinels:
        assert value not in stored
        assert all(value not in path.read_text(encoding="utf-8") for path in files)


# ---- senders are not tools --------------------------------------------------------------------

SENDER_WORDS = ("send", "deliver", "publish", "outbox", "dispatch", "post_to", "email_to", "whatsapp")
PACKAGE = Path(marketing.__file__).parent


def imports_outbox(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import) and any("outbox" in alias.name for alias in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and (
                "outbox" in (node.module or "") or any(alias.name == "outbox" for alias in node.names)):
            return True
    return False


def named_like_a_sender(name):
    return any(word in name.lower() for word in SENDER_WORDS)


def is_sender(tool):
    """A tool named like a sender, or whose function comes from the outbox module."""
    functions = [getattr(tool, "func", None), getattr(tool, "coroutine", None)]
    modules = {inspect.unwrap(fn).__module__ for fn in functions if fn is not None}
    return named_like_a_sender(tool.name) or outbox.__name__ in modules


def test_no_sender_is_a_tool_or_in_any_agent_tool_list(tmp_path):
    # (a) The tools. Nothing under marketing/tools imports the outbox, in the whole package only
    # the gate and the runner do, and no tool has an effect that means "contacts someone".
    assert [path.name for path in sorted((PACKAGE / "tools").rglob("*.py")) if imports_outbox(path)] == []
    assert sorted(path.relative_to(PACKAGE).as_posix() for path in PACKAGE.rglob("*.py")
                  if imports_outbox(path)) == ["goals/gate.py", "goals/runner.py"]
    assert set(Toolbox.EFFECTS.values()) <= {"read", "local", "spend"}
    assert [name for name in Toolbox.EFFECTS if named_like_a_sender(name)] == []
    assert inspect.isfunction(outbox.deliver) and not hasattr(outbox.deliver, "invoke")
    assert not any(isinstance(value, StructuredTool) for value in vars(outbox).values())

    # (b) Every goal there is: the registered ones, whatever is added later, and the toy goals.
    toys = World(tmp_path / "toys", leads_spec(), cards_spec(), notes_spec(), posts_spec())
    real = World(tmp_path / "real", leads_spec())
    checked = []
    worlds = ((toys, toys.registry, toys.tools.defs()), (real, default_registry(), None))
    for world, registry, extra in worlds:
        runner = GoalRunner(world.store, registry=registry, clients_dir=world.clients_dir,
                            model_factory=Models(default=Script(say("nothing"))), extra_tools=extra)
        profile = profile_for_client(world.store, Workspace(CLIENT, world.clients_dir)).profile
        for spec in registry.all():
            run = world.store.create_run(CLIENT, spec.key, spec_hash(spec), {}, max_steps=spec.max_steps,
                                         budget_usd=spec.budget_usd)
            live = runner._build(run, spec, world.root, profile, runner._prices(spec))
            world.store.update_run(run.id, status="stopped")
            # The spec's own names, each tool the Toolbox builds for them, and the save tool.
            assert [name for name in (*spec.all_tools(), *live.tool_names) if named_like_a_sender(name)] == []
            # What each agent of the compiled graph is really handed.
            agents = agent_tools(live.agent)
            assert set(agents) >= {"lead", "general-purpose"}
            for agent, tools in agents.items():
                assert tools, (spec.key, agent)
                assert [(spec.key, agent, tool.name) for tool in tools if is_sender(tool)] == []
            checked.append(spec.key)
    assert {"toy_leads", "toy_cards", "toy_notes", "toy_posts"} <= set(checked)
    assert set(checked) >= {spec.key for spec in default_registry().all()}


def test_the_sender_check_recognises_a_sender():
    """The check above is only worth something if it would see one."""
    def lookup(query: str) -> str:
        return query

    assert not is_sender(StructuredTool.from_function(lookup, name="tavily_search", description="x"))
    assert is_sender(StructuredTool.from_function(lookup, name="send_email", description="x"))
    assert is_sender(StructuredTool.from_function(lookup, name="publish_post", description="x"))
    assert is_sender(StructuredTool.from_function(outbox.dry_run_path, name="helper", description="x"))
    assert not any(named_like_a_sender(name) for name in ToyTools().defs())
