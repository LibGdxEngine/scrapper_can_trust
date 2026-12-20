"""GoalSpec: the declarative definition of one goal.

A goal is data (plan, principle 4): one frozen GoalSpec in a file under
`marketing/goals/definitions/`. The runner, the gate and the surfaces read it
and never contain goal-specific code. Everything is checked when the spec is
constructed, so a broken definition fails at import with a message that names
the goal and the field; the registry adds the checks that need other goals
and the Toolbox.

Every callable in a spec (key rules, predicates, payload builders, criterion
parameters) must be a plain module-level function: the spec hash names it by
its qualified name, which a lambda or a nested function does not have in a
stable, unique form, and adds its source text so a changed body counts too.
"""

import hashlib
import inspect
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from enum import Enum
from pathlib import PurePath
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from marketing.goals.criteria import CheckContext, Criterion, Record, Ref

__all__ = [
    "BeforeRun", "CheckContext", "Deliver", "GoalSpec", "ItemSpec", "Record", "Select",
    "SelectionLookup", "SpecError", "Subagent", "spec_hash",
]

EXECUTORS = ("agentic", "map")
STATUSES = ("ready", "spec_only")
SCOPES = ("client", "run")
DELIVER_KINDS = ("send", "publish")
_KEY = re.compile(r"[a-z][a-z0-9_]*")
DELETED = "deleted"  # the tombstone status of a deleted record


class SpecError(ValueError):
    """A goal definition is invalid. The message names the goal and the problem."""


def _module_function(fn: Any, where: str) -> None:
    """Refuse a callable the spec hash cannot name stably."""
    if not callable(fn):
        raise SpecError(f"{where} must be a function, got {fn!r}")
    qualname = getattr(fn, "__qualname__", "")
    if not qualname or "<lambda>" in qualname or "<locals>" in qualname:
        raise SpecError(f"{where} must be a module-level function (no lambda or nested function), "
                        f"got {qualname or fn!r}")


# --- parts of a spec ----------------------------------------------------------------


@dataclass(frozen=True)
class Subagent:
    """A declared subagent of an agentic goal.

    tools: Toolbox names, always explicit (an empty tuple means no tools).
    can_save: the runner also gives it the generated save_<item> tool.
    """
    name: str
    description: str
    prompt: str
    tools: tuple[str, ...] = ()
    model_role: str = "default"
    can_save: bool = False


class SelectionLookup(Protocol):
    """What a selection predicate may ask the store (implemented by the runner)."""

    def children(self, kind: str, parent_key: str) -> Sequence[Record]:
        """Records of `kind` with this parent_key that count: from runs that are not
        stale, stopped or failed, or delivered to the outbox."""
        ...


@dataclass(frozen=True)
class Select:
    """Which upstream records a run works on.

    goal / kind: the upstream goal and its item kind (must match `requires`).
    include_status: record statuses to take (empty: any); exclude_status: never
        take these. "deleted" is always excluded: a deleted lead is a tombstone
        kept only so it is never collected again (plan, "Lead data"). A Select
        whose include_status names "deleted" is refused, and "deleted" is added
        to exclude_status when a definition leaves it out, so every reader of
        exclude_status (the runner's selection, the spec hash) sees it.
    predicate: predicate(record, inputs, lookup) -> bool, for relations such as
        "leads without a message on a requested channel".
    run_input: name of an input holding the upstream run id to select from
        (None, or an empty input: the latest finished upstream run for
        run-scoped kinds, every record for client-scoped kinds).
    keys_input: name of an input holding a subset of record keys to take.
    """
    goal: str
    kind: str
    include_status: tuple[str, ...] = ()
    exclude_status: tuple[str, ...] = ("deleted",)
    predicate: Callable[[Record, BaseModel, SelectionLookup], bool] | None = None
    run_input: str | None = None
    keys_input: str | None = None

    def __post_init__(self) -> None:
        if DELETED in self.include_status:
            raise SpecError(f"Select of {self.goal!r}: include_status names {DELETED!r}; deleted records "
                            "are tombstones and are never selected")
        if DELETED not in self.exclude_status:
            # frozen dataclass: the only way to normalise a field after __init__
            object.__setattr__(self, "exclude_status", (*self.exclude_status, DELETED))


@dataclass(frozen=True)
class ItemSpec:
    """The record a goal produces.

    key: key(data) -> str, the record's key rule (a lead key, parent + channel, ...).
    parent_field: the data field holding the parent's key (map goals), or None.
    source_field: the data field copied to the record's source_url, or None.
    source_required: a record without an http(s) source URL is refused.
    complete_fields: fields that must be non-empty for the record to be complete.
    file_fields: fields holding paths (relative to the client folder) of files
        that must exist for the record to be complete.
    order_by: fields the run's output lists the records by (output.json,
        output.md, output.csv), e.g. ("date", "channel") for a calendar.
        Empty: the order they were saved in, which is not an order anyone
        chose: saves made in one model reply run in parallel.
    """
    kind: str
    model: type[BaseModel]
    key: Callable[[Mapping[str, Any]], str]
    scope: Literal["client", "run"]
    complete_fields: tuple[str, ...]
    parent_field: str | None = None
    source_field: str | None = None
    source_required: bool = False
    file_fields: tuple[str, ...] = ()
    order_by: tuple[str, ...] = ()


@dataclass(frozen=True)
class BeforeRun:
    """An approval asked once before the executor starts (before any model or provider call).

    condition: condition(inputs) -> bool; None means always asked.
    payload: payload(inputs, selection, profile) -> dict shown to the owner
        (e.g. a count, the model and an estimated cost).
    """
    name: str
    question: str
    payload: Callable[[BaseModel, Sequence[Record], Any], Mapping[str, Any]]
    condition: Callable[[BaseModel], bool] | None = None


@dataclass(frozen=True)
class Deliver:
    """The run ends with a send or publish phase behind an approval per channel.

    condition: condition(inputs) -> bool; None means always.
    channel_field: the item field naming the channel (one approval per channel).
    payload: payload(record) -> dict, exactly what the sender would write.
    dedupe_key: dedupe_key(record) -> str, unique per client in the outbox.
    parent_status: the status the parent record gets when its item is
        approved (e.g. "approved_dry_run"), or None.
    """
    kind: Literal["send", "publish"]
    channel_field: str
    payload: Callable[[Record], Mapping[str, Any]]
    dedupe_key: Callable[[Record], str]
    condition: Callable[[BaseModel], bool] | None = None
    parent_status: str | None = None


ApprovalPoint = BeforeRun | Deliver


# --- the spec -------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class GoalSpec:
    """One goal. See docs/goals-platform-plan.md, section 3, "Goal spec".

    lead_prompt: the system prompt of the agentic lead, or of the per-record
        agent of a map goal. record_prompt: map only, the instruction sent with
        each record (the runner appends the record as fenced data). The runner
        appends the profile block to every prompt; a spec cannot omit it.
    budget_usd: the starting budget; budget_step_usd: what one approved budget
        stop adds.
    preflight: a module-level function taking nothing and returning "" when
        the configuration the goal needs is there, or the problem as one
        sentence for the owner (e.g. "LEADS_SOURCE is treg but TREG_TOKEN is
        not set."). The runner calls it when a run is started (the start is
        refused, no run row) and again before each executing segment (the
        run ends `failed` with the sentence), because configuration can
        change in between. It is the place for such a check: in a validator
        of the inputs model a missing setting would look like a bad form
        field. It reads the environment at call time and is hashed like
        every other function of a spec.
    """
    key: str
    title: str
    description: str
    inputs: type[BaseModel]
    executor: Literal["agentic", "map"]
    item: ItemSpec
    done: tuple[Criterion, ...]
    max_steps: int
    budget_usd: float
    budget_step_usd: float
    max_rounds: int = 2
    tools: tuple[str, ...] = ()
    subagents: tuple[Subagent, ...] = ()
    requires: str | None = None
    select: Select | None = None
    approval_points: tuple[ApprovalPoint, ...] = ()
    model_role: str = "default"
    lead_prompt: str = ""
    record_prompt: str = ""
    status: Literal["ready", "spec_only"] = "ready"
    todo: str = ""
    preflight: Callable[[], str] | None = None

    def __post_init__(self) -> None:
        validate_spec(self)

    @property
    def before_run(self) -> tuple[BeforeRun, ...]:
        return tuple(p for p in self.approval_points if isinstance(p, BeforeRun))

    @property
    def deliver(self) -> Deliver | None:
        points = [p for p in self.approval_points if isinstance(p, Deliver)]
        return points[0] if points else None

    def all_tools(self) -> tuple[str, ...]:
        """Every Toolbox name the spec uses, the lead's and its subagents'."""
        names = list(self.tools)
        for sub in self.subagents:
            names += sub.tools
        return tuple(dict.fromkeys(names))


def validate_spec(spec: GoalSpec) -> None:
    """Checks that need only the spec itself. Raises SpecError."""
    def fail(message: str) -> None:
        raise SpecError(f"Goal {spec.key!r}: {message}")

    if not isinstance(spec.key, str) or not _KEY.fullmatch(spec.key):
        raise SpecError(f"Goal key {spec.key!r} must be lower-case ASCII matching [a-z][a-z0-9_]*")
    if spec.status not in STATUSES:
        fail(f"unknown status {spec.status!r}; use one of {', '.join(STATUSES)}")
    if spec.executor not in EXECUTORS:
        fail(f"unknown executor {spec.executor!r}; use one of {', '.join(EXECUTORS)}")
    if not spec.title.strip():
        fail("title is empty")
    if not (isinstance(spec.inputs, type) and issubclass(spec.inputs, BaseModel)):
        fail("inputs must be a pydantic model class")

    item = spec.item
    if not _KEY.fullmatch(item.kind):
        fail(f"item kind {item.kind!r} must match [a-z][a-z0-9_]*")
    if item.scope not in SCOPES:
        fail(f"unknown item scope {item.scope!r}; use one of {', '.join(SCOPES)}")
    if not (isinstance(item.model, type) and issubclass(item.model, BaseModel)):
        fail("item.model must be a pydantic model class")
    _module_function(item.key, f"Goal {spec.key!r}: item.key")
    item_fields = set(item.model.model_fields)
    named = [*item.complete_fields, *item.file_fields, *item.order_by,
             *(f for f in (item.parent_field, item.source_field) if f is not None)]
    unknown = [f for f in named if f not in item_fields]
    if unknown:
        fail(f"item fields {unknown} are not fields of {item.model.__name__}")
    if not item.complete_fields:
        fail("item.complete_fields is empty: a record must have a rule for being complete")
    if item.source_required and item.source_field is None:
        fail("item.source_required needs item.source_field")

    if spec.preflight is not None:
        _module_function(spec.preflight, f"Goal {spec.key!r}: preflight")

    if not spec.done:
        fail("no done criterion: a goal must say, in code, when it is done")
    shown: dict[str, Any] = {}
    for criterion in spec.done:
        if not isinstance(criterion, Criterion):
            fail(f"done contains {criterion!r}, which is not a Criterion")
        for name, value in criterion.params().items():
            if callable(value) and not isinstance(value, type):
                _module_function(value, f"Goal {spec.key!r}: {criterion.name}.{name}")
        # A report, the "what is missing" text and the step rows name a
        # criterion by `display`. Two that check different things under one
        # name ("LanguageMatches: failed" for the subject or for the body?)
        # leave the owner and the agent guessing, so the author names them.
        params = _canonical(criterion)["params"]
        if shown.setdefault(criterion.display, params) != params:
            fail(f"done has two {criterion.display} criteria with different parameters, and a report could "
                 f"not tell them apart: give each a label, e.g. {criterion.name}(..., label=\"subject\")")

    for name, value in (("max_steps", spec.max_steps), ("max_rounds", spec.max_rounds)):
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            fail(f"{name} must be a positive integer, got {value!r}")
    for name, value in (("budget_usd", spec.budget_usd), ("budget_step_usd", spec.budget_step_usd)):
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not value > 0:
            fail(f"{name} must be a positive amount, got {value!r}")

    if spec.select is not None:
        if spec.requires is None:
            fail(f"select names goal {spec.select.goal!r} but requires is not set")
        if spec.select.goal != spec.requires:
            fail(f"select names goal {spec.select.goal!r} but requires is {spec.requires!r}")
        if spec.select.predicate is not None:
            _module_function(spec.select.predicate, f"Goal {spec.key!r}: select.predicate")
        input_fields = set(spec.inputs.model_fields)
        for input_name in (spec.select.run_input, spec.select.keys_input):
            if input_name is not None and input_name not in input_fields:
                fail(f"select refers to input {input_name!r}, which {spec.inputs.__name__} does not have")
    elif spec.requires is not None:
        fail(f"requires {spec.requires!r} but select is not set: say which upstream records the run takes")
    if spec.requires == spec.key:
        fail("a goal cannot require itself")

    if spec.executor == "map":
        if spec.select is None:
            fail("a map executor needs select: it loops over selected upstream records")
        if spec.subagents:
            fail("a map executor declares no subagents (one small agent per record)")
        if item.parent_field is None:
            fail("a map executor needs item.parent_field: each record belongs to a selected record")
    elif spec.record_prompt:
        fail("record_prompt is for map goals; an agentic goal has only lead_prompt")

    for tool in spec.tools:
        if not isinstance(tool, str) or not tool:
            fail(f"tool names must be non-empty strings, got {tool!r}")
    seen_subagents: set[str] = set()
    for sub in spec.subagents:
        if sub.name in seen_subagents or sub.name == "general-purpose":
            fail(f"subagent name {sub.name!r} is repeated or reserved")
        seen_subagents.add(sub.name)
        if not sub.description.strip():
            fail(f"subagent {sub.name!r} has no description")

    if spec.status == "ready":
        if not spec.lead_prompt.strip():
            fail("a ready goal needs lead_prompt")
        if spec.executor == "map" and not spec.record_prompt.strip():
            fail("a ready map goal needs record_prompt")
        for sub in spec.subagents:
            if not sub.prompt.strip():
                fail(f"subagent {sub.name!r} has no prompt")
    elif not spec.todo.strip():
        fail("a spec_only goal needs todo: what is missing before it can run")

    names = set()
    delivers = 0
    for point in spec.approval_points:
        if isinstance(point, BeforeRun):
            if not _KEY.fullmatch(point.name) or point.name in names:
                fail(f"before_run point name {point.name!r} is invalid or repeated")
            names.add(point.name)
            if not point.question.strip():
                fail(f"before_run point {point.name!r} has no question")
            _module_function(point.payload, f"Goal {spec.key!r}: point {point.name}.payload")
            if point.condition is not None:
                _module_function(point.condition, f"Goal {spec.key!r}: point {point.name}.condition")
        elif isinstance(point, Deliver):
            delivers += 1
            if point.kind not in DELIVER_KINDS:
                fail(f"deliver kind {point.kind!r} is unknown; use one of {', '.join(DELIVER_KINDS)}")
            for name in ("payload", "dedupe_key"):
                fn = getattr(point, name)
                if fn is None:
                    fail(f"deliver has no {name}: the item has no way to produce it")
                _module_function(fn, f"Goal {spec.key!r}: deliver.{name}")
            if point.condition is not None:
                _module_function(point.condition, f"Goal {spec.key!r}: deliver.condition")
            if point.channel_field not in item_fields:
                fail(f"deliver.channel_field {point.channel_field!r} is not a field of {item.model.__name__}")
            if point.parent_status is not None and item.parent_field is None:
                fail("deliver.parent_status needs item.parent_field (which record to update)")
        else:
            fail(f"approval point {point!r} is neither BeforeRun nor Deliver")
    if delivers > 1:
        fail("at most one deliver point")


# --- hashing -------------------------------------------------------------------------

# Fields shown to people only; changing them does not make a run stale.
_NOT_HASHED = frozenset({"title", "description", "todo"})


def _function_source(fn: Any) -> str | None:
    """The source text of `fn` with "\\n" line ends, or None when it cannot be read.

    The qualified name alone would not notice a changed key rule or predicate,
    so an unfinished run would resume under the new rule with records keyed by
    the old one. Line ends are normalised so a checkout with CRLF and one with
    LF hash the same. Only the function's own text counts, not the functions
    it calls. None (a builtin, a partial, a function compiled from a string)
    falls back to the qualified name, which is hashed next to it anyway.
    """
    try:
        source = inspect.getsource(fn)
    except (OSError, TypeError):
        return None
    return source.replace("\r\n", "\n").replace("\r", "\n")


def _canonical(value: Any) -> Any:
    """A JSON-able form of a spec part that is the same in every process."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, Enum):
        return _canonical(value.value)
    if isinstance(value, type) and issubclass(value, BaseModel):
        return {"__model__": f"{value.__module__}.{value.__qualname__}",
                "schema": value.model_json_schema()}
    if isinstance(value, Criterion):
        return {"__criterion__": value.name,
                "params": {k: _canonical(v) for k, v in sorted(value.params().items())}}
    if isinstance(value, Ref):
        return {"__ref__": f"{value.source}.{value.name}"}
    if is_dataclass(value) and not isinstance(value, type):
        out = {f.name: _canonical(getattr(value, f.name)) for f in fields(value)
               if not (isinstance(value, GoalSpec) and f.name in _NOT_HASHED)}
        # A goal without a preflight, an item without an order, hash as they
        # did before those fields existed, so adding them made no stored
        # run stale.
        if isinstance(value, GoalSpec) and value.preflight is None:
            del out["preflight"]
        if isinstance(value, ItemSpec) and not value.order_by:
            del out["order_by"]
        return {"__type__": type(value).__qualname__, **out}
    if isinstance(value, Mapping):
        return {str(k): _canonical(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_canonical(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
    if isinstance(value, PurePath):
        return value.as_posix()
    if callable(value):
        return {"__function__": f"{getattr(value, '__module__', '')}.{getattr(value, '__qualname__', '')}",
                "source": _function_source(value)}
    raise TypeError(f"spec_hash cannot hash {type(value).__name__}: {value!r}")


def spec_hash(spec: GoalSpec) -> str:
    """A sha256 of everything in the spec that affects a run: limits, tools,
    prompts, item schema, criteria and their parameters, approval points.
    Functions count by qualified name and by their source text (see
    _function_source), so a changed body of a key rule, predicate or payload
    function makes an unfinished run stale. Title, description and todo are
    left out. Stable across processes and PYTHONHASHSEED values."""
    data = json.dumps(_canonical(spec), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()
