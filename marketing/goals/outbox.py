"""The outbox: what a goal run sends or publishes, after the owner approved it. Dry run only.

A sender here is a plain function. It is never a tool: no agent holds it, the
Toolbox has no effect for sending, and nothing in `marketing/tools/` imports
this module (tests/test_goal_gate.py checks all three for every registered
goal). The rule "nothing goes out without the owner's approval" would be
worth nothing if a model could call the sender, because a model can be
talked into anything by the text it reads; so the only caller is the goal
runner's deliver phase, after an answer.

`deliver(store, approval_id, spec)` trusts nothing it is told. It reads the
approval row again and writes an outbox row only for an item that

- belongs to an approval of the goal's deliver kind that the owner answered
  with `approve` (all of it, or the subset of keys in the decision), and
- still hashes, as it is stored now, to the hash that was put into the
  approval when the question was asked (`item_hash`).

The owner approves what they were shown. An item edited after the question is
another message: it is skipped, and must be asked again (redelivery). The
record an item was made for (a lead) is read again too: one the owner deleted
or closed while the question waited gets nothing (`parent_block`), and a
payload that takes the parent (`payload(record, parent)`) puts the lead's
address into what is shown and hashed.

Dry run only. `outbox.dry_run` is `NOT NULL DEFAULT 1 CHECK (dry_run = 1)`
and `Store.add_outbox` cannot write another value; this module has no
network code, no send mode and no setting that could add one. A row is the
record that the owner approved this text for this channel, and the export
file next to the run's output shows exactly what would have gone out. Live
sending, when it is built, is a new table and a new module that reads
approved rows from here; it is not a flag on this one.

Never twice. `UNIQUE(item_id)` and `UNIQUE(client, dedupe_key)` hold it in
the database: calling the sender again, delivering again in a later
continuation, or a second run that wrote the same message for the same lead
adds no row.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from marketing.core.store import Approval, Item, Run, Store
from marketing.goals import export
from marketing.goals.items import missing_fields, record_of, run_items
from marketing.goals.ledger import scrub
from marketing.goals.spec import Deliver, GoalSpec, spec_hash, takes_parent

DELIVERY_KINDS = ("send", "publish")
# The sender works for a run that is executing its deliver phase, or parked
# in it. A stopped, stale, failed or finished run delivers nothing.
DELIVERABLE_RUN_STATUSES = ("running", "waiting_approval")
OUTBOX_FOLDER = "outbox"
# A parent record with this status gets nothing, for every goal, also one
# whose Select forgot to exclude it: the owner said this lead must not be
# contacted. (The lead statuses the owner sets are in the plan, "Lead data";
# a goal over another kind of record never has this status.)
CLOSED_PARENT_STATUSES = ("do_not_contact",)

# What happened to one item of an approval.
DELIVERED = "delivered"                  # an outbox row was written by this call
ALREADY_DELIVERED = "already_delivered"  # it has an outbox row from an earlier call
NOT_APPROVED = "not_approved"            # the owner left it out, or refused the batch
CHANGED = "changed"                      # the stored record no longer hashes to what was approved
GONE = "gone"                            # the record, or the record it was made for, was deleted
BLOCKED = "blocked"                      # the record it was made for no longer takes a delivery (its status)
DUPLICATE = "duplicate"                  # the client's outbox already has this dedupe key
NOT_DELIVERED = "not_delivered"          # the approval as a whole delivers nothing (see Delivery.refused)

DRY_RUN_NOTE = ("Dry run: nothing was sent or published. These are the items the owner approved, exactly "
                "as they would have gone out.")


class NotDeliverable(ValueError):
    """A record that cannot be put into a delivery batch; the message says why."""


@dataclass(frozen=True)
class Entry:
    """One item of a delivery batch: what the owner is shown, and what the sender checks."""
    key: str
    item_id: int
    channel: str
    dedupe_key: str
    payload: dict[str, Any]
    hash: str

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "item_id": self.item_id, "channel": self.channel,
                "dedupe_key": self.dedupe_key, "payload": self.payload, "hash": self.hash,
                "text": payload_text(self.payload)}


@dataclass(frozen=True)
class Outcome:
    """What the sender did with one item of an approval, and why."""
    key: str
    status: str
    detail: str = ""


@dataclass(frozen=True)
class Delivery:
    """The result of one sender call.

    refused: why the approval as a whole delivered nothing ("" when it was
    an approved delivery approval of this goal). outcomes: one per item of
    the approval. file: the dry-run export written for it, if any.
    """
    approval_id: int
    refused: str = ""
    outcomes: tuple[Outcome, ...] = ()
    file: Path | None = None

    def keys(self, *statuses: str) -> list[str]:
        return [outcome.key for outcome in self.outcomes if outcome.status in statuses]

    @property
    def delivered(self) -> list[str]:
        """Keys this call wrote an outbox row for."""
        return self.keys(DELIVERED)


# ---- the hash ---------------------------------------------------------------------------


def canonical(value: Any) -> str:
    """One text for one value: sorted keys, no spaces, text as written (Arabic is not escaped)."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def item_hash(channel: str, dedupe_key: str, payload: Mapping[str, Any]) -> str:
    """The identity of one delivery: its channel, its dedupe key and its payload.

    The one function used when a batch is formed and when the sender checks
    it. The owner approves what they were shown: if the text, the channel
    or the addressee of an item changes after the question was asked, its
    hash changes, the sender skips it, and it has to be asked again. The
    hash is over the payload the spec's `Deliver.payload` builds, not over
    the whole record, so a field that is not delivered (an internal note)
    can change without voiding an approval.
    """
    text = canonical({"channel": channel, "dedupe_key": dedupe_key, "payload": payload})
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def payload_text(payload: Mapping[str, Any]) -> str:
    """A payload as plain text, one field after the other, for an approval card or a terminal."""
    parts = []
    for name, value in payload.items():
        shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        parts.append(f"{name}: {shown}")
    return "\n".join(parts)


def _scrubbed(value: Any) -> Any:
    """Plain JSON data with every secret value removed from its strings."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [_scrubbed(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _scrubbed(v) for k, v in value.items()}
    return value


def _built(fn: Any, record: Any, parent: Mapping[str, Any] | None) -> Any:
    """Call a payload or dedupe-key function in the form it was written in (spec.takes_parent)."""
    return fn(record, parent) if takes_parent(fn) else fn(record)


def entry_for(point: Deliver, item: Item, parent: Mapping[str, Any] | None = None) -> Entry:
    """The delivery of one stored record as it is now, or NotDeliverable.

    parent: the data of the record the item was made for, as stored now
    (None for a goal without a parent). A two-argument `Deliver.payload` /
    `dedupe_key` gets it, so the address taken from a lead is part of what
    the owner is shown and of the hash.

    The payload is reduced to plain JSON data first, so what is hashed is
    exactly what is stored and shown, and secret values are removed from it
    like from everything else this package stores. Its fields keep the
    order the payload function gave them (an address before a subject
    before a body): `text` is built from it in that order, and the store
    keeps the order of an approval's and an outbox row's payload
    (`store._dump_shown`), so a surface that reads `payload` back sees the
    same order. The hash does not depend on the order (canonical JSON).
    """
    channel = str(item.data.get(point.channel_field) or "").strip()
    if not channel:
        raise NotDeliverable("no channel")
    record = record_of(item)
    try:
        payload = _scrubbed(json.loads(json.dumps(dict(_built(point.payload, record, parent)),
                                                  ensure_ascii=False, default=str)))
        dedupe_key = scrub(str(_built(point.dedupe_key, record, parent) or "").strip())
    except Exception as exc:
        raise NotDeliverable(f"its payload could not be built ({type(exc).__name__})") from exc
    if not payload:
        raise NotDeliverable("nothing to deliver")
    if not dedupe_key:
        raise NotDeliverable("no dedupe key")
    return Entry(key=item.item_key, item_id=item.id, channel=channel, dedupe_key=dedupe_key,
                 payload=payload, hash=item_hash(channel, dedupe_key, payload))


def parent_of(store: Store, spec: GoalSpec, run: Run, item: Item) -> Item | None:
    """The upstream record `item` was made for, as it is stored now (a tombstone included), or None.

    None for a goal whose items have no parent, and for a parent that is not
    found. Looked up in the client's records, then in the run this one
    selected from, which covers both scopes an upstream kind can have.
    """
    if spec.item.parent_field is None or spec.select is None or not item.parent_key:
        return None
    kind = spec.select.kind
    found = store.get_item_by_key(kind=kind, item_key=item.parent_key, client=run.client)
    if found is None and run.upstream_run_id is not None:
        found = store.get_item_by_key(kind=kind, item_key=item.parent_key, run_id=run.upstream_run_id)
    return found


def parent_block(spec: GoalSpec, parent: Item | None) -> tuple[str, str]:
    """Why nothing may go out for an item because of the record it was made for: (outcome, reason).

    ("", "") when nothing stands in the way.

    parent: `parent_of` the item (None: not found).

    Checked when a batch is formed and again by the sender, because the
    owner acts on a lead while a question waits: a lead deleted, marked
    `do_not_contact`, or moved to a status the goal's own selection does
    not take (a first message to a lead that has `replied` meanwhile) gets
    nothing, whatever was approved before.

    The rule is the goal's `Select`, not a second list on `Deliver`: who a
    goal may write to is stated once, and a goal that narrows its selection
    narrows its delivery with it. Two additions: CLOSED_PARENT_STATUSES
    block for every goal, and the status this goal's own delivery sets
    (`Deliver.parent_status`) never blocks, or the second channel of a lead
    would be refused because the first one was delivered.
    """
    if spec.item.parent_field is None or spec.select is None:
        return "", ""
    if parent is None:
        return GONE, "the record it was made for is gone"
    if parent.deleted:
        return GONE, "the record it was made for was deleted"
    status, select, point = parent.status, spec.select, spec.deliver
    if status in CLOSED_PARENT_STATUSES:
        return BLOCKED, f"the record it was made for is marked {status}"
    selectable = status not in select.exclude_status and (not select.include_status
                                                          or status in select.include_status)
    if not selectable and (point is None or status != point.parent_status):
        return BLOCKED, f"the record it was made for is now {status}"
    return "", ""


# ---- what can be asked ------------------------------------------------------------------


def stored_entries(approval: Approval) -> list[dict[str, Any]]:
    """The items listed in a delivery approval's payload."""
    items = approval.payload.get("items") if isinstance(approval.payload, dict) else None
    return [entry for entry in items or [] if isinstance(entry, dict) and "key" in entry]


def open_entries(store: Store, spec: GoalSpec, run: Run, client_root: Path, *, again: bool = False,
                 failing: Mapping[str, str] | None = None,
                 pending_closed: bool = False) -> tuple[list[Entry], dict[str, list[str]]]:
    """The run's records that can be put to the owner now, and the ones left out (reason -> keys).

    Taken: complete records of this run with no outbox row, that are not
    waiting in a pending approval. A record listed in a DECIDED approval of
    this run is closed: it is not asked again by the run itself, whatever
    the answer was (an owner who refused a batch is not asked about it at
    every continuation). `again` (a redelivery the owner requested) takes
    those too. A record whose dedupe key already has an outbox row of this
    client, from any run, was delivered: it is reported and never asked.

    failing: record key -> the done criterion it fails. Such a record is
    left out: a message with a banned word or a placeholder in it is not
    offered for sending, however complete its fields are.
    pending_closed: count an unanswered approval as decided (what
    `redeliver` does to a question a finished run ended without, before it
    asks; for a preview that must not write).
    """
    point = spec.deliver
    if point is None:
        return [], {}
    rows = store.list_outbox(client=run.client)
    delivered_items = {row.item_id for row in rows}
    delivered_keys = {row.dedupe_key for row in rows}
    pending: set[str] = set()
    decided: set[str] = set()
    for approval in store.list_approvals(run.id):
        if approval.kind in DELIVERY_KINDS:
            keys = {str(entry["key"]) for entry in stored_entries(approval)}
            waiting = approval.status == "pending" and not pending_closed
            (pending if waiting else decided).update(keys)
    entries: list[Entry] = []
    skipped: dict[str, list[str]] = {}
    taken: set[str] = set()
    for item in run_items(store, spec, run):
        if item.id in delivered_items or item.item_key in pending:
            continue
        if not again and item.item_key in decided:
            continue
        if missing_fields(spec.item, item.data, client_root, run.inputs):
            skipped.setdefault("not complete", []).append(item.item_key)
            continue
        if failing and item.item_key in failing:
            skipped.setdefault(f"fails {failing[item.item_key]}", []).append(item.item_key)
            continue
        parent = parent_of(store, spec, run, item)
        _, blocked = parent_block(spec, parent)
        if blocked:
            skipped.setdefault(blocked, []).append(item.item_key)
            continue
        try:
            entry = entry_for(point, item, parent.data if parent is not None else None)
        except NotDeliverable as exc:
            skipped.setdefault(str(exc), []).append(item.item_key)
            continue
        if entry.dedupe_key in delivered_keys:
            skipped.setdefault("already delivered", []).append(item.item_key)
        elif entry.dedupe_key in taken:
            skipped.setdefault("same dedupe key as another record of this run", []).append(item.item_key)
        else:
            taken.add(entry.dedupe_key)
            entries.append(entry)
    return entries, skipped


def batches(entries: Sequence[Entry]) -> dict[str, list[Entry]]:
    """The entries by channel, channels in the order they first appear: one approval per channel."""
    out: dict[str, list[Entry]] = {}
    for entry in entries:
        out.setdefault(entry.channel, []).append(entry)
    return out


def batch_payload(spec: GoalSpec, point: Deliver, channel: str, entries: Sequence[Entry], *,
                  run_reason: str, again: bool) -> dict[str, Any]:
    """The payload of one delivery approval: what a surface shows, and what the sender checks.

    run_reason: the reason the run ends `not_done` with after this round
    if its criteria are not met (kept here because the run row's own
    reason is cleared while it waits).
    """
    verb = "Send" if point.kind == "send" else "Publish"
    summary = f"{len(entries)} {spec.item.kind} item(s) on {channel}"
    return {
        "question": (f"{verb} {summary}? This is a dry run: nothing leaves this computer; the approved "
                     "items are written to the outbox."),
        "summary": summary,
        "kind": point.kind,
        "channel": channel,
        "dry_run": True,
        "estimated_cost_usd": 0.0,
        "redelivery": again,
        "run_reason": run_reason,
        "items": [entry.as_dict() for entry in entries],
    }


# ---- the sender -------------------------------------------------------------------------


def dry_run_path(client_root: Path, goal: str, run_id: int, approval_id: int) -> Path:
    """Where the dry-run export of one approval is written: ids only, so the path is ASCII."""
    return export.run_dir(client_root, goal, run_id) / OUTBOX_FOLDER / f"approval-{approval_id}.json"


def deliver(store: Store, approval_id: int, spec: GoalSpec, *, client_root: Path | None = None) -> Delivery:
    """The sender. Writes outbox rows for the approved, unchanged items of one approval; contacts nothing.

    Safe to call at any time and any number of times: with no approval, a
    pending or refused one, an approval of another kind or goal, or a run
    that is stopped, nothing is written and `refused` says why; an item
    that was not approved, was changed, is gone, belongs to a record that
    no longer takes a delivery, or was delivered before is skipped with its
    reason. client_root: the client folder; with it the dry-run export of
    the approval is (re)written from the outbox rows.
    """
    result = _settle(store, approval_id, spec, write=True)
    approval = store.get_approval(approval_id)
    run = store.get_run(approval.run_id) if approval is not None else None
    if client_root is None or result.refused or approval is None or run is None:
        return result
    return Delivery(approval_id, outcomes=result.outcomes,
                    file=write_dry_run(store, client_root, spec, run, approval, result))


def preview(store: Store, approval_id: int, spec: GoalSpec) -> Delivery:
    """What `deliver` would do with this approval now. Writes nothing.

    The same checks in the same order; an item `deliver` would write a row
    for is reported `delivered`. For a surface that has to say what is left
    to ask before the run was resumed.
    """
    return _settle(store, approval_id, spec, write=False)


def _settle(store: Store, approval_id: int, spec: GoalSpec, *, write: bool) -> Delivery:
    """The sender's checks, and with `write` its outbox rows. One body, so a preview cannot drift."""
    point = spec.deliver
    approval = store.get_approval(approval_id)
    if point is None or approval is None:
        return Delivery(approval_id, refused="there is no such delivery approval")
    listed = stored_entries(approval)

    def nothing(reason: str) -> Delivery:
        return Delivery(approval_id, refused=reason,
                        outcomes=tuple(Outcome(str(e["key"]), NOT_DELIVERED, reason) for e in listed))

    if approval.kind not in DELIVERY_KINDS or approval.kind != point.kind:
        return Delivery(approval_id, refused=f"it is not a {point.kind} approval")
    run = store.get_run(approval.run_id)
    if run is None or run.goal != spec.key:
        return nothing("it belongs to a run of another goal")
    if spec_hash(spec) != run.spec_hash:
        return nothing("the goal's definition changed since the run started")
    if approval.status == "pending":
        return nothing("the approval has not been answered")
    if approval.status != "approved":
        return nothing("the batch was refused")
    if run.status not in DELIVERABLE_RUN_STATUSES:
        return nothing(f"the run is {run.status}")

    # No decision: the whole batch. A decision: exactly the keys it names;
    # one that cannot be read approves nothing.
    approved: set[str] | None = None
    if approval.decision is not None:
        named = approval.decision.get("items") if isinstance(approval.decision, dict) else None
        approved = {str(key) for key in named} if isinstance(named, list) else set()
    rows = store.list_outbox(client=run.client)
    by_item = {row.item_id: row for row in rows}
    by_key = {row.dedupe_key: row for row in rows}
    outcomes: list[Outcome] = []
    for stored in listed:
        key = str(stored["key"])
        if approved is not None and key not in approved:
            outcomes.append(Outcome(key, NOT_APPROVED, "the owner did not approve it"))
            continue
        item_id = stored.get("item_id")
        item = store.get_item(item_id) if isinstance(item_id, int) else None
        if (item is None or item.deleted or item.run_id != run.id or item.client != run.client
                or item.kind != spec.item.kind or item.item_key != key):
            outcomes.append(Outcome(key, GONE, "the record is gone"))
            continue
        if item.id in by_item:
            outcomes.append(Outcome(key, ALREADY_DELIVERED, f"by approval {by_item[item.id].approval_id}"))
            continue
        parent = parent_of(store, spec, run, item)
        closed, why = parent_block(spec, parent)
        if closed:
            outcomes.append(Outcome(key, closed, why))
            continue
        try:
            current = entry_for(point, item, parent.data if parent is not None else None)
        except NotDeliverable as exc:
            outcomes.append(Outcome(key, CHANGED, f"changed since it was approved ({exc})"))
            continue
        if current.hash != stored.get("hash"):
            outcomes.append(Outcome(key, CHANGED, "changed since it was approved"))
            continue
        if current.dedupe_key in by_key:
            outcomes.append(Outcome(key, DUPLICATE,
                                    f"already delivered by run {by_key[current.dedupe_key].run_id}"))
            continue
        # The row holds the record as it is now; the hash above says that is
        # what the owner was shown. The database refuses a second row for
        # the item or the dedupe key, also when two senders run at once.
        wrote = not write or store.add_outbox(approval.id, item.id, run.client, run.id, current.channel,
                                              current.dedupe_key, current.payload)
        outcomes.append(Outcome(key, DELIVERED) if wrote
                        else Outcome(key, ALREADY_DELIVERED, "by another sender at the same moment"))
    return Delivery(approval_id, outcomes=tuple(outcomes))


def write_dry_run(store: Store, client_root: Path, spec: GoalSpec, run: Run, approval: Approval,
                  result: Delivery) -> Path:
    """The dry-run export of one approval: what is in the outbox for it, and what was left out.

    Written from the outbox rows, not from the sender's memory, so writing
    it again gives the same file. Text is written as stored (UTF-8, not
    escaped); the name is the approval id.
    """
    keys = {entry.get("item_id"): str(entry["key"]) for entry in stored_entries(approval)}
    rows = store.list_outbox(approval_id=approval.id)
    in_this_file = {keys.get(row.item_id) for row in rows}
    document = {
        "dry_run": True,
        "note": DRY_RUN_NOTE,
        "goal": spec.key,
        "run_id": run.id,
        "approval_id": approval.id,
        "kind": approval.kind,
        "channel": approval.point,
        "delivered": [{"key": keys.get(row.item_id, ""), "channel": row.channel,
                       "dedupe_key": row.dedupe_key, "payload": row.payload} for row in rows],
        # Everything of the approval that has no row from it, an item another
        # approval delivered included.
        "not_delivered": [{"key": outcome.key, "reason": outcome.detail or outcome.status}
                          for outcome in result.outcomes if outcome.key not in in_this_file],
    }
    path = dry_run_path(client_root, spec.key, run.id, approval.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    part.replace(path)
    return path
