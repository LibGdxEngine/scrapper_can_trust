"""A goal run's records: saving them, selecting upstream ones, and what the criteria see.

"Output without trusting the model" (plan, section 3): an agent's reply is
never the result of a run. A record exists only when the generated
`save_<kind>` tool validated and stored it, the run's output is assembled by
code from the stored rows, and the done criteria run on those rows.

This module holds the parts of that which do not run agents:

- `make_save_tool`: the `save_<kind>` tool built from a spec's ItemSpec;
- `resolve_selection` and `StoreLookup`: which upstream records a run works on;
- `run_items`, `check_context`, `evaluate`: the run's own records and the
  CheckContext the criteria are checked against;
- `missing_fields`: the rule for a complete record.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ValidationError

from marketing.core.store import DELETED, Item, Run, Store
from marketing.goals.criteria import CheckContext, CriterionResult, Record, is_http_url
from marketing.goals.ledger import scrub
from marketing.goals.spec import GoalSpec, ItemSpec

# Runs whose records do not count for "this record already has a child"
# (SelectionLookup.children): nothing of theirs was delivered or kept as a result.
DISCARDED_RUN_STATUSES = ("stale", "stopped", "failed")
# Upstream runs a selection may read: finished ones. A not_done run has a
# partial output the owner can still choose by naming the run.
SELECTABLE_RUN_STATUSES = ("done", "not_done")


class StartRefused(ValueError):
    """A run cannot be started (or continued) as asked; the message is for the owner."""


def record_of(item: Item) -> Record:
    """A stored row as the criteria and the spec's functions see it."""
    return Record(key=item.item_key, kind=item.kind, data=item.data, parent_key=item.parent_key,
                  source_url=item.source_url, status=item.status, id=item.id)


# ---- completeness --------------------------------------------------------------------


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    return False


def file_in_root(root: Path, value: Any) -> Path | None:
    """The existing file a record field names, only if it is inside the client folder."""
    if not isinstance(value, str) or not value.strip():
        return None
    base = root.resolve()
    path = (base / value.strip().lstrip("/\\")).resolve()
    if base != path and base not in path.parents:
        return None
    return path if path.is_file() else None


def files_required(item: ItemSpec, inputs: Any = None) -> bool:
    """Whether the item's file fields count for completeness in a run with these inputs.

    Always, unless the item names a boolean input (`file_fields_enabled_by`)
    and that input is false. inputs: the run's inputs as stored (a mapping)
    or validated (a model). Without them, or without the named input, the
    files are required: not knowing is never a reason to call a record
    complete.
    """
    if not item.file_fields_enabled_by:
        return True
    if isinstance(inputs, Mapping):
        return inputs.get(item.file_fields_enabled_by) is not False
    return getattr(inputs, item.file_fields_enabled_by, None) is not False


def missing_fields(item: ItemSpec, data: Mapping[str, Any], root: Path, inputs: Any = None) -> list[str]:
    """Why a record is not complete: empty `complete_fields`, and `file_fields` without their file.

    Complete is a rule of the item, not of the model's opinion: a post with
    images on is complete only when its image file exists (plan, M13).
    inputs: the run's inputs, which decide whether the files count
    (`files_required`). The one rule for the save tool's reply, the map
    executor's "settled" and what delivery offers, so the three agree.
    """
    missing = [name for name in item.complete_fields if _is_empty(data.get(name))]
    if files_required(item, inputs):
        for name in item.file_fields:
            if file_in_root(root, data.get(name)) is None:
                missing.append(f"{name} (the file does not exist)")
    return missing


# ---- the save tool -------------------------------------------------------------------


@dataclass
class SaveContext:
    """What the save tool of one run needs to know at call time.

    parent_key: in a `map` run, the key of the selected record being
    processed. The runner sets it before it invokes the agent for a record
    and clears it afterwards; the tool refuses to save for any other record,
    so a model cannot attach a message to a lead it was not given.
    """
    parent_key: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def set_parent(self, key: str | None) -> None:
        with self._lock:
            self.parent_key = key

    def parent(self) -> str | None:
        with self._lock:
            return self.parent_key


def _scrubbed(value: Any) -> Any:
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [_scrubbed(v) for v in value]
    if isinstance(value, dict):
        return {k: _scrubbed(v) for k, v in value.items()}
    return value


def _save_schema(spec: GoalSpec) -> dict[str, Any]:
    """The tool's argument schema: the item model's fields, without the parent field in a map run."""
    schema = dict(spec.item.model.model_json_schema())
    schema.pop("title", None)
    properties = dict(schema.get("properties") or {})
    required = list(schema.get("required") or [])
    if spec.executor == "map" and spec.item.parent_field is not None:
        properties.pop(spec.item.parent_field, None)
        required = [name for name in required if name != spec.item.parent_field]
    schema["properties"] = properties
    schema["required"] = required
    schema["type"] = "object"
    return schema


def make_save_tool(spec: GoalSpec, store: Store, run: Run, context: SaveContext, root: Path) -> BaseTool:
    """The `save_<kind>` tool of one run.

    It validates one record with the item's pydantic model, builds its key
    with the item's key rule, requires the source URL when the item says so,
    and stores it. Every refusal is a short sentence the agent can act on.

    The argument schema is passed as JSON schema, not as the pydantic class:
    LangChain validates a pydantic schema before the tool runs and reports a
    failure in its own long format; with a JSON schema the arguments arrive
    untouched (langchain_core/tools/base.py, _parse_input) and the one
    validation is the one below.
    """
    item = spec.item
    name = f"save_{item.kind}"
    is_map = spec.executor == "map"

    def save(**fields: Any) -> str:
        data_in = dict(fields)
        parent_key: str | None = None
        if is_map:
            assert item.parent_field is not None  # a map spec without it is refused at import
            parent_key = context.parent()
            if parent_key is None:
                return "Not saved: no record is being processed right now."
            given = data_in.get(item.parent_field)
            if given not in (None, "", parent_key):
                return (f"Not saved: this task is about the record {parent_key!r} only; "
                        f"{name} cannot save for {given!r}.")
            data_in[item.parent_field] = parent_key
        try:
            validated = item.model.model_validate(data_in)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or 'record'}: {error['msg']}"
                for error in exc.errors(include_url=False, include_input=False)[:6])
            return f"Not saved. Fix and call {name} again: {scrub(problems)}"
        data = _scrubbed(validated.model_dump(mode="json"))
        try:
            key = item.key(data)
        except Exception as exc:  # a key rule that cannot read this record
            return ("Not saved: the record's key could not be built "
                    f"({type(exc).__name__}: {scrub(str(exc))}).")
        if not isinstance(key, str) or not key.strip():
            return "Not saved: the record has no key; fill the fields that identify it."
        if not is_map and item.parent_field is not None:
            parent = data.get(item.parent_field)
            parent_key = parent if isinstance(parent, str) and parent else None
        source = data.get(item.source_field) if item.source_field else None
        if item.source_required and not is_http_url(source):
            return (f"Not saved: {item.source_field} must be the http(s) address of the page this "
                    "record was found on.")
        source_url = source.strip() if isinstance(source, str) and is_http_url(source) else None

        tombstone = (f"Not saved: the owner deleted the record {key!r}. It must not be collected again; "
                     "choose a different one.")
        if item.scope == "client":
            existing = store.get_item_by_key(kind=item.kind, item_key=key, client=run.client)
            if existing is not None and existing.deleted:
                return tombstone
            if existing is not None and existing.run_id != run.id:
                # A record of an earlier run stays that run's: its data, its
                # collection time and its owner-set status are not this run's
                # to change, and it does not count towards this run's result.
                return (f"Not saved: {key!r} is already stored from an earlier run, so it does not count "
                        "here. Choose a different one.")
        stored, created = store.save_item(run.client, run.id, spec.key, item.kind, item.scope, key, data,
                                          source_url=source_url, parent_key=parent_key)
        if stored.deleted:
            return tombstone
        missing = missing_fields(item, stored.data, root, run.inputs)
        reply = (f"Saved {item.kind} {key!r}." if created
                 else f"Saved {item.kind} {key!r} (it was already stored).")
        if missing:
            reply += f" It is not complete yet, still missing: {', '.join(missing)}."
        return reply

    fields_text = ", ".join(_save_schema(spec)["properties"])
    return StructuredTool.from_function(
        func=save,
        name=name,
        description=(f"Save one {item.kind} record. This is the only way a record becomes part of the "
                     f"result. One call per record; fields: {fields_text}. Answers 'Saved ...' or "
                     "'Not saved ...' with what to fix."),
        args_schema=_save_schema(spec),
    )


# ---- the run's records ---------------------------------------------------------------


def run_items(store: Store, spec: GoalSpec, run: Run) -> list[Item]:
    """The records this run produced, oldest first, tombstones left out.

    A client-scope row keeps the id of the run that first stored it
    (Store.save_item), so `run_id` selects this run's records in both scopes.
    """
    return [item for item in store.list_items(run_id=run.id, kind=spec.item.kind) if not item.deleted]


def earlier_keys(store: Store, spec: GoalSpec, run: Run) -> frozenset[str]:
    """Keys of the item kind the client already had before this run (client scope only)."""
    if spec.item.scope != "client":
        return frozenset()
    return frozenset(item.item_key for item in store.list_items(client=run.client, kind=spec.item.kind)
                     if item.run_id != run.id)


def check_context(store: Store, spec: GoalSpec, run: Run, *, inputs: BaseModel, profile: Any,
                  selected: Sequence[Record], root: Path) -> CheckContext:
    """Everything the criteria may read, from the store."""
    kinds = {kind for criterion in spec.done for kind in criterion.kinds_needed()}
    # Related records count by the rule a selection uses (StoreLookup): a
    # message of a stale, stopped or failed run was never the client's first
    # message, unless it reached the outbox.
    lookup = StoreLookup(store, run.client, exclude_run=run.id)
    related = {kind: [record_of(item) for item in store.list_items(client=run.client, kind=kind)
                      if not item.deleted and item.run_id != run.id and lookup.counts(item)]
               for kind in sorted(kinds)}
    # Which of them the owner approved for delivery: the fact a tool reads as
    # `in_outbox` (marketing/tools/messages.py), from the same call, so a
    # criterion and a tool cannot disagree about it. Read only when there is
    # a related record to say it of.
    related_ids = {record.id for records in related.values() for record in records if record.id is not None}
    delivered = lookup.delivered() & related_ids if related_ids else frozenset()
    return CheckContext(
        records=[record_of(item) for item in run_items(store, spec, run)],
        selected=list(selected), inputs=inputs, profile=profile, root=root, related=related,
        earlier_keys=earlier_keys(store, spec, run), delivered=delivered)


def evaluate(spec: GoalSpec, ctx: CheckContext) -> list[CriterionResult]:
    """Every done criterion's result, in the spec's order."""
    return [criterion.check(ctx) for criterion in spec.done]


def unmet(results: Sequence[CriterionResult]) -> list[CriterionResult]:
    """The criteria that did not pass; `not_checked` is one of them (it is never a pass)."""
    return [result for result in results if not result.passed]


# ---- selection -----------------------------------------------------------------------


class StoreLookup:
    """SelectionLookup on the store: the children of a record that count.

    A child counts when it belongs to a run that is not stale, stopped or
    failed, or when it reached the outbox (plan, M10: "a lead has a message
    for a channel when a message item exists for it in any run that is not
    stale, stopped or failed, or an outbox row exists").
    """

    def __init__(self, store: Store, client: str, *, exclude_run: int | None = None) -> None:
        self._store = store
        self._client = client
        self._exclude_run = exclude_run
        self._run_status: dict[int, str] = {}
        self._delivered: frozenset[int] | None = None

    def delivered(self) -> frozenset[int]:
        """Ids of the client's records that have an outbox row, from any run (read once).

        The one place "this record reached the outbox" is read for a rule:
        `counts` below, the criteria's `CheckContext.delivered`
        (`check_context`) and the `in_outbox` mark of `read_first_messages`
        all come from here.
        """
        if self._delivered is None:
            self._delivered = frozenset(row.item_id for row in self._store.list_outbox(client=self._client))
        return self._delivered

    def counts(self, item: Item) -> bool:
        if item.run_id not in self._run_status:
            run = self._store.get_run(item.run_id)
            self._run_status[item.run_id] = run.status if run else "stale"
        if self._run_status[item.run_id] not in DISCARDED_RUN_STATUSES:
            return True
        return item.id in self.delivered()

    def children(self, kind: str, parent_key: str) -> Sequence[Record]:
        items = self._store.list_items(client=self._client, kind=kind, parent_key=parent_key)
        return [record_of(item) for item in items
                if not item.deleted and item.run_id != self._exclude_run and self.counts(item)]


@dataclass(frozen=True)
class Selection:
    """The upstream records a run works on, fixed when the run starts."""
    keys: tuple[str, ...] = ()
    upstream_run_id: int | None = None


def _upstream_run(store: Store, spec: GoalSpec, client: str, run_id: Any) -> Run:
    select = spec.select
    assert select is not None
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        raise StartRefused(f"{select.run_input} must be the number of a {select.goal} run.")
    run = store.get_run(run_id)
    # One message for "does not exist" and "is another client's": which runs
    # exist for other clients is not this client's to learn.
    if run is None or run.client != client or run.goal != select.goal:
        raise StartRefused(f"There is no {select.goal} run {run_id} for this client.")
    if run.status not in SELECTABLE_RUN_STATUSES:
        raise StartRefused(f"The {select.goal} run {run_id} is {run.status}; only a finished run "
                           "can be used.")
    return run


def resolve_selection(store: Store, spec: GoalSpec, upstream: GoalSpec | None, client: str,
                      inputs: BaseModel, *, exclude_run: int | None = None) -> tuple[Selection, list[Item]]:
    """Which upstream records a new run takes: (the frozen selection, the rows).

    Client-scope records (leads): all of the client's, or those first stored
    by the run named in `select.run_input`. Run-scope records (a plan's
    items): those of the named run, or of the client's latest finished
    (`done`) run of the upstream goal. Then the status filters (deleted is
    never taken), the `keys_input` subset and the predicate.
    """
    select = spec.select
    if select is None:
        return Selection(), []
    if upstream is None:
        raise StartRefused(f"The goal {select.goal!r} that {spec.key!r} builds on is not registered.")
    named = getattr(inputs, select.run_input, None) if select.run_input else None
    upstream_run_id: int | None = None
    if upstream.item.scope == "run":
        if named is None:
            runs = store.list_runs(client=client, goal=select.goal, statuses=("done",), limit=1)
            if not runs:
                raise StartRefused(f"There is no finished {upstream.title!r} run to work from yet. "
                                   "Run that goal first.")
            upstream_run_id = runs[0].id
        else:
            upstream_run_id = _upstream_run(store, spec, client, named).id
        items = store.list_items(run_id=upstream_run_id, kind=select.kind)
    else:
        items = store.list_items(client=client, kind=select.kind)
        if named is not None:
            upstream_run_id = _upstream_run(store, spec, client, named).id
            items = [item for item in items if item.run_id == upstream_run_id]
    items = [item for item in items
             if item.status != DELETED and item.status not in select.exclude_status
             and (not select.include_status or item.status in select.include_status)]
    wanted = getattr(inputs, select.keys_input, None) if select.keys_input else None
    if wanted:
        wanted = [str(key) for key in wanted]
        known = {item.item_key for item in items}
        unknown = [key for key in wanted if key not in known]
        if unknown:
            raise StartRefused(f"These {select.kind} records cannot be selected (unknown, deleted or "
                               f"filtered out): {', '.join(unknown[:10])}")
        items = [item for item in items if item.item_key in set(wanted)]
    if select.predicate is not None:
        lookup = StoreLookup(store, client, exclude_run=exclude_run)
        items = [item for item in items if select.predicate(record_of(item), inputs, lookup)]
    return Selection(tuple(item.item_key for item in items), upstream_run_id), items


def selected_items(store: Store, upstream: GoalSpec | None, client: str, selection: Selection) -> list[Item]:
    """The rows of a frozen selection as they are now, in the selection's order.

    A record deleted since the run started is left out: a tombstone has no
    data to work on, and the owner's delete must hold for a running run too.
    """
    if not selection.keys or upstream is None:
        return []
    kind = upstream.item.kind
    if upstream.item.scope == "run":
        if selection.upstream_run_id is None:
            return []
        rows = store.list_items(run_id=selection.upstream_run_id, kind=kind)
    else:
        rows = store.list_items(client=client, kind=kind)
    by_key = {item.item_key: item for item in rows if not item.deleted}
    return [by_key[key] for key in selection.keys if key in by_key]


# ---- data for prompts ----------------------------------------------------------------


def fenced(tag: str, value: Any) -> str:
    """`value` as JSON inside <tag>...</tag>, with every "<" escaped.

    A record's text comes from the web or from another model. Escaping "<"
    (a valid JSON escape) means no value can close the fence or open another
    tag; the prompt around the fence says its content is data.
    """
    encoded = json.dumps(value, ensure_ascii=False, indent=2, default=str).replace("<", "\\u003c")
    return f"<{tag}>\n{encoded}\n</{tag}>"
