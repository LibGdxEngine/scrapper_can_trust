"""Done criteria: the checks code runs on a goal's stored records.

The model never decides that a goal is done (plan, principle 3). After a run,
the runner builds a CheckContext from the store and calls `check` on each of
the spec's criteria. A goal is done only when every criterion returns
`passed`; `not_checked` (the rule could not be evaluated, e.g. a language this
code cannot detect) counts as not passed.

Each criterion is a small frozen dataclass: its class name is its stable name,
its fields are its parameters (they go into the spec hash), and a parameter
may be a literal or a reference to an input or profile value:

    MinItems(n=inputs("count"))
    LanguageMatches(fields=("body",), language=profile("language"))

Field names may point at the record's parent (the selected upstream record
with the record's parent_key): "parent.company".

To add a criterion: subclass Criterion as a frozen kw_only dataclass,
implement `_check`, give it a test with passing, failing and (if it can occur)
not_checked records. Every callable parameter must be a module-level function
(the spec hash names it by its qualified name).
"""

import difflib
import itertools
import math
import re
import struct
import zlib
from abc import ABC, abstractmethod
from calendar import monthrange
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import date
from pathlib import Path
from typing import Any, ClassVar, Final, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from marketing.core.text import (
    arabic_share,
    contains_name,
    language_code,
    matches_language,
    normalise_name,
    stopword_language,
)
from marketing.goals import channels

CheckStatus = Literal["passed", "failed", "not_checked"]
PASSED: Final = "passed"
FAILED: Final = "failed"
NOT_CHECKED: Final = "not_checked"

UNVERIFIED = "[UNVERIFIED]"


# --- what a criterion sees --------------------------------------------------------------


@dataclass(frozen=True)
class Record:
    """One stored record as the criteria see it (a row of goal_items, decoded)."""
    key: str
    kind: str
    data: Mapping[str, Any]
    parent_key: str | None = None
    source_url: str | None = None
    status: str = "new"
    id: int | None = None  # the store's row id, when the record is stored


@runtime_checkable
class ProfileLike(Protocol):
    """The part of the business profile the criteria read (the full profile arrives in M3).

    A plain dict with these keys works too; profile("name") reads any other
    key or attribute by name.
    """
    @property
    def language(self) -> str: ...
    @property
    def company(self) -> str: ...
    @property
    def banned_words(self) -> Sequence[str]: ...


@dataclass(frozen=True)
class CheckContext:
    """Everything a criterion may read. Built by the runner from the store.

    records: the run's own records (the goal's item kind).
    selected: the upstream records the run was given (map goals; a record's
        parent is the selected record whose key is its parent_key).
    related: other records by kind, for criteria that compare against them
        (each criterion names the kinds it needs in `kinds_needed`).
    delivered: the ids of the related records that have an outbox row (the
        owner approved them for delivery), or None when the outbox was not
        read. None is not "nothing was delivered": a criterion that needs
        the fact is `not_checked` without it, so a context built without
        the store can never pass such a rule by default.
    earlier_keys: keys of the same kind stored before this run (client scope).
    root: the client folder, for file checks.
    """
    records: Sequence[Record]
    selected: Sequence[Record] = ()
    inputs: Any = None
    profile: Any = None
    root: Path | None = None
    related: Mapping[str, Sequence[Record]] = field(default_factory=dict)
    earlier_keys: frozenset[str] = frozenset()
    delivered: frozenset[int] | None = None

    def parent(self, record: Record) -> Record | None:
        if record.parent_key is None:
            return None
        for candidate in self.selected:
            if candidate.key == record.parent_key:
                return candidate
        return None


@dataclass(frozen=True)
class CriterionResult:
    name: str
    status: CheckStatus
    detail: str = ""
    failing_keys: tuple[str, ...] = ()
    # Name to show in a report: "LanguageMatches[subject]" for a labelled
    # criterion, else the name. A goal may use one class twice, and a report
    # that shows two equal names cannot say which one failed.
    display: str = ""

    def __post_init__(self) -> None:
        if not self.display:
            object.__setattr__(self, "display", self.name)

    @property
    def passed(self) -> bool:
        return self.status == PASSED


# --- parameters ---------------------------------------------------------------------


@dataclass(frozen=True)
class Ref:
    """A parameter read at check time from the inputs or the profile."""
    source: Literal["inputs", "profile"]
    name: str


def inputs(name: str) -> Ref:
    """A parameter taken from the run's validated inputs, e.g. inputs("count")."""
    return Ref("inputs", name)


def profile(name: str) -> Ref:
    """A parameter taken from the business profile, e.g. profile("language")."""
    return Ref("profile", name)


class Unresolved(Exception):
    """A parameter or a value a criterion needs is missing: the result is not_checked."""


_MISSING = object()


def _lookup(container: Any, name: str) -> Any:
    if container is None:
        return _MISSING
    if isinstance(container, Mapping):
        return container.get(name, _MISSING)
    return getattr(container, name, _MISSING)


def resolve(value: Any, ctx: CheckContext) -> Any:
    """A literal parameter as is; a Ref read from ctx. Raises Unresolved if it is missing."""
    if not isinstance(value, Ref):
        return value
    container = ctx.inputs if value.source == "inputs" else ctx.profile
    found = _lookup(container, value.name)
    if found is _MISSING or found is None:
        raise Unresolved(f"{value.source}.{value.name} is not set")
    return found


def get_value(ctx: CheckContext, record: Record, path: str) -> Any:
    """A field of the record, or of its parent with "parent.<field>"; a dotted path
    goes into nested dicts. None when missing."""
    target: Any = record.data
    if path.startswith("parent."):
        parent = ctx.parent(record)
        if parent is None:
            return None
        target, path = parent.data, path.removeprefix("parent.")
    if path == "parent_key":
        return record.parent_key
    for part in path.split("."):
        if not isinstance(target, Mapping):
            return None
        target = target.get(part)
    return target


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "\n".join(_text(v) for v in value)
    return str(value)


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    return False


def is_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


@dataclass(frozen=True)
class Where:
    """Apply a criterion only to records whose `field` is one of `values`
    (e.g. the subject limit only to e-mails)."""
    field: str
    values: tuple[Any, ...]


# --- the base class -----------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class Criterion(ABC):
    """One done check.

    when: only records matching it are checked.
    enabled_by: name of a boolean input; when it is false the criterion does
        not apply and passes (e.g. image checks when images are off).
    label: tells two instances of one class apart in a report. It does not
        change what is checked, so it is not a parameter: it is left out of
        `params()` and the spec hash, and renaming a label never makes a
        stored run stale.
    """
    description: ClassVar[str] = ""
    when: Where | None = None
    enabled_by: str | None = None
    label: str = ""

    @property
    def name(self) -> str:
        return type(self).__name__

    @property
    def display(self) -> str:
        """`name`, or "name[label]" when a label is set."""
        return f"{self.name}[{self.label}]" if self.label else self.name

    def params(self) -> dict[str, Any]:
        """The parameters, by field name (used by the spec hash); not the label."""
        return {f.name: getattr(self, f.name) for f in fields(self) if f.name != "label"}

    def kinds_needed(self) -> tuple[str, ...]:
        """Record kinds this criterion reads from ctx.related."""
        return ()

    def check(self, ctx: CheckContext) -> CriterionResult:
        if self.enabled_by is not None:
            flag = _lookup(ctx.inputs, self.enabled_by)
            if flag is _MISSING:
                return self._result(NOT_CHECKED, f"input {self.enabled_by!r} is not set")
            if not flag:
                return self._result(PASSED, f"not applicable: {self.enabled_by} is off")
        try:
            return self._check(ctx)
        except Unresolved as exc:
            return self._result(NOT_CHECKED, str(exc))

    def records(self, ctx: CheckContext) -> list[Record]:
        """The run's records this criterion applies to."""
        if self.when is None:
            return list(ctx.records)
        return [r for r in ctx.records if get_value(ctx, r, self.when.field) in self.when.values]

    @abstractmethod
    def _check(self, ctx: CheckContext) -> CriterionResult: ...

    def _result(self, status: CheckStatus, detail: str = "",
                failing: Iterable[str] = ()) -> CriterionResult:
        return CriterionResult(self.name, status, detail, tuple(dict.fromkeys(failing)), self.display)

    def _per_record(self, verdicts: Sequence[tuple[Record, bool | None, str]]) -> CriterionResult:
        """Combine per-record verdicts: any False fails; else any None is not_checked; else passed."""
        failed = [(r, why) for r, ok, why in verdicts if ok is False]
        unknown = [(r, why) for r, ok, why in verdicts if ok is None]
        if failed:
            detail = "; ".join(f"{r.key}: {why}" for r, why in failed[:10])
            return self._result(FAILED, detail, (r.key for r, _ in failed))
        if unknown:
            detail = "; ".join(f"{r.key}: {why}" for r, why in unknown[:10])
            return self._result(NOT_CHECKED, detail, (r.key for r, _ in unknown))
        return self._result(PASSED, f"{len(verdicts)} record(s) checked")


def _group_key(ctx: CheckContext, record: Record, group_by: str | None) -> Any:
    if group_by is None:
        return None
    if group_by == "parent_key":
        return record.parent_key
    return _hashable(get_value(ctx, record, group_by))


def _hashable(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_hashable(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _hashable(v)) for k, v in value.items()))
    return value


def _groups(ctx: CheckContext, records: Sequence[Record], group_by: str | None,
            order_field: str | None = None) -> dict[Any, list[Record]]:
    out: dict[Any, list[Record]] = defaultdict(list)
    for record in records:
        out[_group_key(ctx, record, group_by)].append(record)
    if order_field is not None:
        for key, members in out.items():
            out[key] = sorted(members, key=lambda r: _number(get_value(ctx, r, order_field)))
    return out


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.inf


# --- counts ----------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class MinItems(Criterion):
    description: ClassVar[str] = "At least n records."
    n: int | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        n = int(resolve(self.n, ctx))
        count = len(self.records(ctx))
        status: CheckStatus = PASSED if count >= n else FAILED
        return self._result(status, f"{count} record(s), at least {n} required")


@dataclass(frozen=True, kw_only=True)
class ExactPerParent(Criterion):
    """Exactly n records per selected upstream record (per channel if channels are given).

    channels: the requested channels (e.g. inputs("channels")); each record's
        channel is read from channel_field.
    fits: fits(parent, channel) -> bool, whether a channel is possible for a
        parent; a pair that does not fit is not expected. A parent with no
        fitting channel is excluded and reported with `exclusion_reason`.
    A record whose parent is not selected, or whose channel is not expected for
    its parent, fails the check. Failing keys are the extra records' keys and
    the keys of parents that miss records.
    """
    description: ClassVar[str] = "Exactly n records per selected upstream record (and channel)."
    n: int | Ref = 1
    channel_field: str | None = None
    channels: tuple[str, ...] | Ref | None = None
    fits: Callable[[Record, str], bool] | None = None
    exclusion_reason: str = "no_channel"

    def _check(self, ctx: CheckContext) -> CriterionResult:
        n = int(resolve(self.n, ctx))
        wanted_channels: list[str | None] = [None]
        if self.channels is not None:
            if self.channel_field is None:
                raise Unresolved("channels are given but channel_field is not")
            wanted_channels = list(resolve(self.channels, ctx))
        expected: set[tuple[str, str | None]] = set()
        excluded: list[str] = []
        for parent in ctx.selected:
            pairs = [(parent.key, ch) for ch in wanted_channels
                     if ch is None or self.fits is None or self.fits(parent, ch)]
            if pairs:
                expected.update(pairs)
            else:
                excluded.append(parent.key)
        counts: Counter[tuple[str | None, str | None]] = Counter()
        extra: list[str] = []
        for record in self.records(ctx):
            channel = (None if self.channel_field is None
                       else _text(get_value(ctx, record, self.channel_field)))
            pair = (record.parent_key, channel)
            counts[pair] += 1
            if record.parent_key is None or (record.parent_key, channel) not in expected:
                extra.append(record.key)
        wrong = sorted((p for p in expected if counts[p] != n), key=lambda p: (p[0], p[1] or ""))
        detail = []
        if wrong:
            shown = ", ".join(f"{k}{'/' + c if c else ''} has {counts[(k, c)]}" for k, c in wrong[:10])
            detail.append(f"not exactly {n}: {shown}")
        if extra:
            detail.append(f"not expected: {', '.join(extra[:10])}")
        if excluded:
            detail.append(f"{self.exclusion_reason}: {', '.join(excluded)}")
        status: CheckStatus = FAILED if wrong or extra else PASSED
        return self._result(status, "; ".join(detail) or f"{len(expected)} expected group(s) complete",
                            [*extra, *(k for k, _ in wrong)])

    def excluded_parents(self, ctx: CheckContext) -> list[str]:
        """Keys of selected parents with no fitting channel (the `no_channel` list)."""
        if self.channels is None or self.fits is None:
            return []
        channels_ = list(resolve(self.channels, ctx))
        fits = self.fits
        return [p.key for p in ctx.selected if not any(fits(p, ch) for ch in channels_)]


@dataclass(frozen=True, kw_only=True)
class ExactPerReference(Criterion):
    """Exactly n records per selected upstream record that has a reference record, all on one of its channels.

    The reference records are `ctx.related[reference_kind]` with the parent's
    key as their parent_key: for a follow-up sequence, the first messages to
    a lead, which are records of another goal's runs. Per selected parent
    that has at least one: exactly n records, all with the same
    `channel_field`, and a reference record on that channel (a follow-up
    follows up a message that was written, on the channel it was written
    on). A selected parent with no reference record expects nothing and is
    listed with `exclusion_reason`, like ExactPerParent's `no_channel`. A
    record whose parent is not selected, or has no reference, fails.
    Failing keys are the records' keys and the keys of parents that miss
    records, so a map run tries such a parent again.

    prefer_delivered: when any reference record of a parent is delivered
        (`ctx.delivered`: it has an outbox row), only the delivered ones are
        that parent's references. The owner approved the e-mail and refused
        the WhatsApp message: the refused one was never "sent", so nothing
        follows it up, and a sequence on WhatsApp fails. A parent with no
        delivered reference keeps all of them (a lead the owner wrote to by
        hand). With it on, a context that did not read the outbox
        (`ctx.delivered` is None) is `not_checked`.
    """
    description: ClassVar[str] = ("Exactly n records per selected record that has a reference record, "
                                  "on its channel.")
    n: int | Ref
    reference_kind: str
    channel_field: str = "channel"
    exclusion_reason: str = "no_reference"
    prefer_delivered: bool = False

    def kinds_needed(self) -> tuple[str, ...]:
        return (self.reference_kind,)

    def _check(self, ctx: CheckContext) -> CriterionResult:
        n = int(resolve(self.n, ctx))
        if self.reference_kind not in ctx.related:
            raise Unresolved(f"related records of kind {self.reference_kind!r} were not loaded")
        if self.prefer_delivered and ctx.delivered is None:
            raise Unresolved(f"which {self.reference_kind} records are in the outbox was not loaded")
        delivered_ids = ctx.delivered if self.prefer_delivered and ctx.delivered is not None else frozenset()
        every: dict[str, set[str]] = defaultdict(set)
        delivered: dict[str, set[str]] = defaultdict(set)
        for ref in ctx.related[self.reference_kind]:
            if ref.parent_key is not None:
                channel = _text(ref.data.get(self.channel_field))
                every[ref.parent_key].add(channel)
                if ref.id is not None and ref.id in delivered_ids:
                    delivered[ref.parent_key].add(channel)
        # A parent with a delivered reference is followed up only where one was delivered.
        referenced = {key: delivered.get(key) or found for key, found in every.items()}
        selected = [parent.key for parent in ctx.selected]
        excluded = [key for key in selected if not referenced.get(key)]
        expected = set(selected) - set(excluded)
        by_parent: dict[str, list[Record]] = defaultdict(list)
        failing: list[str] = []
        problems: list[str] = []
        for record in self.records(ctx):
            if record.parent_key is None or record.parent_key not in expected:
                failing.append(record.key)
                problems.append(f"not expected: {record.key}")
            else:
                by_parent[record.parent_key].append(record)
        for key in sorted(expected):
            members = by_parent.get(key, [])
            used = {_text(get_value(ctx, m, self.channel_field)) for m in members}
            if len(members) != n:
                problems.append(f"{key} has {len(members)}, exactly {n} required")
            elif len(used) != 1:
                problems.append(f"{key} uses {len(used)} channels ({', '.join(sorted(used))}), one required")
            elif not used <= referenced[key] and used <= every[key]:
                problems.append(f"{key} is on {', '.join(sorted(used))}, whose {self.reference_kind} is not "
                                f"in the outbox (in the outbox: {', '.join(sorted(referenced[key]))})")
            elif not used <= referenced[key]:
                problems.append(f"{key} is on {', '.join(sorted(used))}, which has no {self.reference_kind}")
            else:
                continue
            failing += [key, *(m.key for m in members)]
        detail = problems[:10]
        if excluded:
            detail.append(f"{self.exclusion_reason}: {', '.join(excluded)}")
        status: CheckStatus = FAILED if problems else PASSED
        summary = "; ".join(detail) or f"{len(expected)} expected group(s) complete"
        return self._result(status, summary, failing)


def expected_post_count(posts_per_week: int, month: str | date) -> int:
    """posts per week x ceil(days in month / 7)."""
    year, mon = _year_month(month)
    return int(posts_per_week) * math.ceil(monthrange(year, mon)[1] / 7)


def _year_month(month: Any) -> tuple[int, int]:
    if isinstance(month, date):
        return month.year, month.month
    match = re.fullmatch(r"\s*(\d{4})-(\d{1,2})(?:-\d{1,2})?\s*", str(month))
    if not match or not 1 <= int(match.group(2)) <= 12:
        raise Unresolved(f"{month!r} is not a month (YYYY-MM)")
    return int(match.group(1)), int(match.group(2))


@dataclass(frozen=True, kw_only=True)
class MinItemsForMonth(Criterion):
    description: ClassVar[str] = "At least posts per week x ceil(days in month / 7) records."
    posts_per_week: int | Ref
    month: str | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        expected = expected_post_count(int(resolve(self.posts_per_week, ctx)), resolve(self.month, ctx))
        count = len(self.records(ctx))
        status: CheckStatus = PASSED if count >= expected else FAILED
        return self._result(status, f"{count} record(s), at least {expected} required")


# --- fields --------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class RequiredFields(Criterion):
    description: ClassVar[str] = "Each record has every listed field non-empty."
    fields: tuple[str, ...]

    def _check(self, ctx: CheckContext) -> CriterionResult:
        verdicts = []
        for r in self.records(ctx):
            missing = [f for f in self.fields if _is_empty(get_value(ctx, r, f))]
            verdicts.append((r, not missing, f"empty: {', '.join(missing)}"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class MinLength(Criterion):
    description: ClassVar[str] = "A text field has at least n characters (after trimming)."
    field: str
    n: int | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        n = int(resolve(self.n, ctx))
        verdicts = []
        for r in self.records(ctx):
            length = len(_text(get_value(ctx, r, self.field)).strip())
            verdicts.append((r, length >= n, f"{self.field} has {length} characters, at least {n} required"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class ParentStatus(Criterion):
    """A field holds the stored status of the record's parent (the selected upstream record).

    For an owner who must be told something about the parent in each record,
    e.g. a follow-up written for a lead whose first message was approved only
    in a dry run (`approved_dry_run`). The model copies the status from the
    record it was given; code checks the copy against the store, so the
    statement the owner reads is the store's. A record with no selected
    parent fails.
    """
    description: ClassVar[str] = "A field holds the parent record's status."
    field: str

    def _check(self, ctx: CheckContext) -> CriterionResult:
        verdicts = []
        for r in self.records(ctx):
            parent = ctx.parent(r)
            value = _text(get_value(ctx, r, self.field))
            if parent is None:
                verdicts.append((r, False, "has no selected parent"))
                continue
            verdicts.append((r, value == parent.status,
                             f"{self.field} is {value!r}, the parent's status is {parent.status!r}"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class UrlField(Criterion):
    description: ClassVar[str] = "A field is an http(s) URL (if optional, only when set)."
    field: str
    required: bool = True

    def _check(self, ctx: CheckContext) -> CriterionResult:
        verdicts = []
        for r in self.records(ctx):
            value = get_value(ctx, r, self.field)
            ok = (not self.required and _is_empty(value)) or is_http_url(value)
            verdicts.append((r, ok, f"{self.field} is not an http(s) URL: {value!r}"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class SourceOrUnverified(Criterion):
    """The record's source is an http(s) URL, or the field carries [UNVERIFIED].

    field: the data field holding the source; None means the record's
        source_url column. only_if: the check applies only to records where
        this field is non-empty (e.g. an occasion).
    """
    description: ClassVar[str] = "Has a source URL or the [UNVERIFIED] marker."
    field: str | None = None
    only_if: str | None = None

    def _check(self, ctx: CheckContext) -> CriterionResult:
        verdicts = []
        for r in self.records(ctx):
            if self.only_if is not None and _is_empty(get_value(ctx, r, self.only_if)):
                continue
            value = r.source_url if self.field is None else get_value(ctx, r, self.field)
            ok = is_http_url(value) or UNVERIFIED in _text(value)
            verdicts.append((r, ok, f"no source URL and no {UNVERIFIED} marker"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class AllowedValues(Criterion):
    """Every value of a field is in `values`. A dotted path into a list of dicts
    ("contacts.type") checks each element."""
    description: ClassVar[str] = "A field takes only allowed values."
    field: str
    values: tuple[Any, ...] | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        allowed = set(resolve(self.values, ctx))
        verdicts = []
        prefix = "parent." if self.field.startswith("parent.") else ""
        head, _, rest = self.field.removeprefix(prefix).partition(".")
        for r in self.records(ctx):
            found = _flat_values(get_value(ctx, r, prefix + head), rest)
            bad = [v for v in found if v not in allowed]
            ok = bool(found) and not bad
            verdicts.append((r, ok, f"{self.field} has {bad or 'no value'}, "
                                    f"allowed: {sorted(map(str, allowed))}"))
        return self._per_record(verdicts)


def _flat_values(value: Any, rest: str) -> list[Any]:
    """Values at `rest` inside value, walking into lists ("contacts" + "type")."""
    if isinstance(value, (list, tuple)):
        return [v for item in value for v in _flat_values(item, rest)]
    if not rest:
        return [] if value is None else [value]
    if not isinstance(value, Mapping):
        return []
    head, _, tail = rest.partition(".")
    return _flat_values(value.get(head), tail)


@dataclass(frozen=True, kw_only=True)
class ValidContacts(Criterion):
    """A lead has at least `min_valid` contacts that pass channels.validate_contact,
    and no contact that fails it (a stored personal mailbox is a failure)."""
    description: ClassVar[str] = "Contacts are of an allowed type, valid, with their listing URL."
    field: str = channels.LEAD_CONTACTS_FIELD
    company_field: str = channels.LEAD_COMPANY_FIELD
    website_field: str = channels.LEAD_WEBSITE_FIELD
    min_valid: int = 1

    def _check(self, ctx: CheckContext) -> CriterionResult:
        verdicts = []
        for r in self.records(ctx):
            contacts = get_value(ctx, r, self.field) or []
            company = _text(get_value(ctx, r, self.company_field))
            website = _text(get_value(ctx, r, self.website_field))
            reasons = []
            valid = 0
            for c in contacts if isinstance(contacts, list) else []:
                if not isinstance(c, Mapping):
                    reasons.append("a contact is not an object")
                    continue
                verdict = channels.validate_contact(_text(c.get("type")), _text(c.get("value")),
                                                    _text(c.get("listed_on")), company, website)
                if verdict:
                    valid += 1
                else:
                    reasons.append(verdict.reason)
            if valid < self.min_valid:
                reasons.append(f"{valid} valid contact(s), at least {self.min_valid} required")
            verdicts.append((r, not reasons, "; ".join(reasons)))
        return self._per_record(verdicts)


# --- text ------------------------------------------------------------------------------


def _field_language(text: str, language: str) -> bool | None:
    """Is one field alone clearly in another language? False only then.

    `matches_language(text, "ar")` is False for every text that is not Arabic,
    including a Latin brand name ("Acme Coffee") that says nothing about the
    language. For an Arabic target a Latin field therefore counts as wrong only
    when its stop words name a language (English, French, ...); a name or a
    short phrase with no such evidence is None. A field mostly in Arabic script
    is a real mismatch for any other target and stays False.
    """
    verdict = matches_language(text, language)
    if verdict is not False or language_code(language) != "ar":
        return verdict
    if arabic_share(text) > 1 / 3:
        return False  # Arabic script, but not Arabic (Persian, Urdu)
    return False if stopword_language(text) is not None else None


@dataclass(frozen=True, kw_only=True)
class LanguageMatches(Criterion):
    """The listed fields are written in `language`. A language the text module
    cannot check gives not_checked.

    Per record: a field that alone is clearly in another language fails the
    record and is named (an English hook beside an Arabic topic would pass a
    check of the joined text, which only needs a third of its letters to be
    Arabic). Otherwise the fields are judged together: True passes, and None
    (no evidence in any field) is not_checked, never a pass. A field that is
    undecidable alone (a two-word call to action, a Latin brand name, an empty
    optional field) never fails a record and never blocks one whose joined
    text is decided. A short field in another language with a stop word of its
    own ("Shop now", "Buy it today") is clearly foreign and fails; one with no
    such word cannot be told and is let through when the other fields decide.
    """
    description: ClassVar[str] = "Written in the profile's language."
    fields: tuple[str, ...]
    language: str | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        language = str(resolve(self.language, ctx))
        code = language_code(language)
        verdicts: list[tuple[Record, bool | None, str]] = []
        for r in self.records(ctx):
            texts = {f: _text(get_value(ctx, r, f)) for f in self.fields}
            wrong = [f for f, t in texts.items() if t.strip() and _field_language(t, language) is False]
            if wrong:
                verdicts.append((r, False, f"{', '.join(wrong)} not written in {code!r}"))
                continue
            joined = matches_language("\n".join(texts.values()), language)
            verdicts.append((r, joined, f"not written in {code!r}"))
        if verdicts and all(ok is None for _, ok, _ in verdicts):
            return self._result(NOT_CHECKED, f"language {language!r} cannot be checked on this text",
                                (r.key for r, _, _ in verdicts))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class ContainsName(Criterion):
    """A text field contains a name after normalisation (case, Arabic letter
    forms, diacritics, tatweel). The name comes from a field, `name_field`
    (e.g. "parent.company"), or a parameter, `name_value` (e.g.
    profile("company")); exactly one of the two is given."""
    description: ClassVar[str] = "Mentions the name."
    field: str
    name_field: str | None = None
    name_value: str | Ref | None = None

    def __post_init__(self) -> None:
        if (self.name_field is None) == (self.name_value is None):
            raise ValueError("ContainsName needs exactly one of name_field and name_value")

    def _check(self, ctx: CheckContext) -> CriterionResult:
        fixed = None if self.name_value is None else str(resolve(self.name_value, ctx))
        verdicts: list[tuple[Record, bool | None, str]] = []
        for r in self.records(ctx):
            name = fixed if fixed is not None else _text(get_value(ctx, r, self.name_field or ""))
            if not name.strip():
                verdicts.append((r, None, "no name to look for"))
                continue
            verdicts.append((r, contains_name(_text(get_value(ctx, r, self.field)), name),
                             f"{self.field} does not mention {name!r}"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class NoBannedWords(Criterion):
    description: ClassVar[str] = "Uses none of the banned words."
    fields: tuple[str, ...]
    words: tuple[str, ...] | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        words = [w for w in resolve(self.words, ctx) if str(w).strip()]
        verdicts = []
        for r in self.records(ctx):
            text = "\n".join(_text(get_value(ctx, r, f)) for f in self.fields)
            hits = [w for w in words if contains_name(text, str(w))]
            verdicts.append((r, not hits, f"uses banned word(s): {', '.join(map(str, hits))}"))
        return self._per_record(verdicts)


PLACEHOLDER = re.compile(r"\[[^\]\n]*\]|\{[^}\n]*\}|<[^>\n]*>")


@dataclass(frozen=True, kw_only=True)
class NoPlaceholder(Criterion):
    """No [...], {...} or <...> marker in the listed body fields.

    A missing fact belongs in the open-points field as [NEEDS INPUT: ...]; that
    field may never be one of the checked ones.
    """
    description: ClassVar[str] = "No placeholder marker in the body."
    fields: tuple[str, ...]
    open_points_field: str = "open_points"

    def __post_init__(self) -> None:
        if self.open_points_field in self.fields:
            raise ValueError(f"NoPlaceholder: {self.open_points_field!r} holds [NEEDS INPUT] markers "
                             "and cannot be a checked field")

    def _check(self, ctx: CheckContext) -> CriterionResult:
        verdicts = []
        for r in self.records(ctx):
            hits = [m for f in self.fields for m in PLACEHOLDER.findall(_text(get_value(ctx, r, f)))]
            verdicts.append((r, not hits, f"placeholder(s): {', '.join(hits[:5])}"))
        return self._per_record(verdicts)


# Phrases that make a line an opt-out line, per language (data: extend freely).
# Each is an instruction to opt out or a promise not to write again ("reply
# STOP", "to unsubscribe", "لإلغاء الاشتراك"), never two common words ("no
# longer wish", "لا ترغب"), which a sales sentence uses as well ("إذا كنت لا
# ترغب في خسارة عملائك"). Matched after normalise_name, so Arabic spelling
# variants match too, and only on the line where an opt-out belongs (OptOutLine).
OPT_OUT_PHRASES: dict[str, tuple[str, ...]] = {
    "en": ("to unsubscribe", "reply unsubscribe", "reply stop", "to opt out", "we will not contact you again",
           "we won't contact you again", "i will not contact you again", "i won't contact you again",
           "remove you from our list", "take you off our list"),
    "ar": ("لإلغاء الاشتراك", "رد بكلمة توقف", "أرسل كلمة توقف", "أرسل توقف", "لن نتواصل معك مرة أخرى",
           "لن نتواصل معكم مرة أخرى", "لن نراسلك مرة أخرى", "لإيقاف الرسائل", "لإيقاف هذه الرسائل"),
    "fr": ("pour vous désabonner", "pour se désabonner", "pour vous désinscrire", "pour ne plus recevoir",
           "répondez stop", "ne vous contacterai plus", "ne vous contacterons plus",
           "ne vous recontacterons plus"),
    "de": ("zum abmelden", "um sich abzumelden", "antworten sie mit stop", "antworten sie stop",
           "nicht erneut kontaktieren", "keine weiteren nachrichten erhalten möchten",
           "nicht mehr erhalten möchten"),
    "es": ("para darte de baja", "para darse de baja", "para cancelar la suscripción", "responde stop",
           "responda stop", "no volveré a escribirte", "no volveremos a escribirte"),
    "it": ("per annullare l'iscrizione", "per disiscriverti", "per disiscriversi", "rispondi stop",
           "rispondi con stop", "non ti scriverò più", "non ti scriveremo più"),
    "pt": ("para cancelar a inscrição", "para se descadastrar", "para descadastrar", "responda stop",
           "não escreverei mais", "não voltaremos a escrever"),
    "nl": ("om je af te melden", "om u af te melden", "antwoord stop", "antwoord met stop",
           "ik schrijf je niet meer", "we schrijven je niet meer"),
    # No "tr": an opt-out phrase is not written here unless it is certain to be natural and correct.
}


def _lines(text: str) -> list[str]:
    """The non-empty lines of a text, normalised (normalise_name), in order."""
    return [line for line in (normalise_name(part) for part in text.splitlines()) if line]


def _has_phrase(line: str, phrases: Sequence[str]) -> bool:
    return any(normalise_name(phrase) in line for phrase in phrases)


@dataclass(frozen=True, kw_only=True)
class OptOutLine(Criterion):
    """The LAST non-empty line of the field is an opt-out line in `language` (OPT_OUT_PHRASES).

    Only the last line is read, because that is where an opt-out belongs and
    what the goals' prompts ask for: a phrase that happens to occur earlier
    in a sales sentence is not an opt-out. A language without phrases gives
    not_checked.
    """
    description: ClassVar[str] = "Ends with an opt-out line."
    field: str
    language: str | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        lang = language_code(str(resolve(self.language, ctx)))
        phrases = OPT_OUT_PHRASES.get(lang)
        if not phrases:
            return self._result(NOT_CHECKED, f"no opt-out phrases known for language {lang!r}",
                                (r.key for r in self.records(ctx)))
        verdicts = []
        for r in self.records(ctx):
            lines = _lines(_text(get_value(ctx, r, self.field)))
            verdicts.append((r, bool(lines) and _has_phrase(lines[-1], phrases),
                             f"the last line of {self.field} is not an opt-out line"))
        return self._per_record(verdicts)


# Phrases that say a message is the last one, per language (data: extend
# freely). Each says it of THIS message ("this is my last message"), so a
# reference to an earlier one ("in my last message") is not a closing line.
# Matched after normalise_name, like the opt-out phrases. None of them is an
# opt-out phrase: the opt-out line every e-mail ends with must not pass as a
# closing line.
CLOSING_PHRASES: dict[str, tuple[str, ...]] = {
    "en": ("this is my last message", "this is our last message", "this is the last message",
           "this is my final message", "this is our final message", "this is my last email",
           "this is our last email", "this is my final email", "this is the last time i write",
           "this is the last time we write", "i won't write again", "i will not write again",
           "we won't write again", "we will not write again", "i won't follow up again",
           "i will not follow up again", "we won't follow up again", "we will not follow up again"),
    "ar": ("هذه آخر رسالة", "هذه رسالتي الأخيرة", "هذه رسالتنا الأخيرة", "هذه الرسالة الأخيرة",
           "هذه آخر مرة نكتب", "هذه آخر مرة أكتب", "لن نكتب لكم مرة أخرى", "لن أكتب لكم مرة أخرى",
           "لن نراسلكم مرة أخرى", "لن نتابع مرة أخرى", "لن أتابع مرة أخرى"),
    "fr": ("ceci est mon dernier message", "c'est mon dernier message", "ceci est notre dernier message",
           "c'est notre dernier message", "c'est la dernière fois que je vous écris",
           "c'est la dernière fois que nous vous écrivons", "je ne vous écrirai plus",
           "nous ne vous écrirons plus"),
    "de": ("dies ist meine letzte nachricht", "das ist meine letzte nachricht",
           "dies ist unsere letzte nachricht", "das ist unsere letzte nachricht",
           "dies ist meine letzte e-mail", "das ist meine letzte e-mail",
           "ich werde ihnen nicht mehr schreiben",
           "wir werden ihnen nicht mehr schreiben"),
    # No other language: a phrase is not written here unless it is certain to be natural and correct.
}


@dataclass(frozen=True, kw_only=True)
class ClosingLine(Criterion):
    """The closing line of the field says, in `language`, that this is the last message (CLOSING_PHRASES).

    For the closing step of a follow-up sequence (`when=Where("is_closing",
    (True,))`): the business should know it will not be written to again.
    The closing line is the last non-empty line, or the line before it when
    the last line is an opt-out line (OPT_OUT_PHRASES; every e-mail ends with
    one): a phrase earlier in the text ("In my last message ...") is not a
    closing line. A language without phrases gives not_checked.
    """
    description: ClassVar[str] = "Its closing line says it is the last message."
    field: str
    language: str | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        lang = language_code(str(resolve(self.language, ctx)))
        phrases = CLOSING_PHRASES.get(lang)
        if not phrases:
            return self._result(NOT_CHECKED, f"no closing phrases known for language {lang!r}",
                                (r.key for r in self.records(ctx)))
        opt_out = OPT_OUT_PHRASES.get(lang, ())
        verdicts = []
        for r in self.records(ctx):
            lines = _lines(_text(get_value(ctx, r, self.field)))
            if len(lines) > 1 and _has_phrase(lines[-1], opt_out):
                lines = lines[:-1]
            verdicts.append((r, bool(lines) and _has_phrase(lines[-1], phrases),
                             f"the closing line of {self.field} does not say it is the last message"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class WithinCharLimit(Criterion):
    """A text field is within the channels.py limit for the record's channel.

    part: "post", "message" or "subject". A channel with no known limit gives
    not_checked for that record.
    """
    description: ClassVar[str] = "Within the channel's character limit."
    field: str
    part: str
    channel_field: str = "channel"

    def _check(self, ctx: CheckContext) -> CriterionResult:
        verdicts: list[tuple[Record, bool | None, str]] = []
        for r in self.records(ctx):
            channel = _text(get_value(ctx, r, self.channel_field))
            limit = channels.char_limit(channel, self.part)
            length = len(_text(get_value(ctx, r, self.field)))
            if limit is None:
                verdicts.append((r, None, f"no {self.part} limit known for channel {channel!r}"))
                continue
            verdicts.append((r, length <= limit.chars,
                             f"{self.field} has {length} characters, {channel} allows {limit.chars}"))
        return self._per_record(verdicts)


def similarity(a: str, b: str) -> float:
    """difflib ratio of two texts after normalise_name (0 = different, 1 = same)."""
    return difflib.SequenceMatcher(None, normalise_name(a), normalise_name(b), autojunk=False).ratio()


@dataclass(frozen=True, kw_only=True)
class SimilarityBelow(Criterion):
    """Within each group, every two records' `field` are less similar than
    `threshold`; and with reference_kind, each record is less similar than the
    threshold to every related record of that kind with the same parent_key
    (e.g. each follow-up against the first message to that lead)."""
    description: ClassVar[str] = "Texts in a group are not near-copies of each other or of the reference."
    field: str
    threshold: float
    group_by: str | None = "parent_key"
    reference_kind: str | None = None
    reference_field: str | None = None

    def kinds_needed(self) -> tuple[str, ...]:
        return () if self.reference_kind is None else (self.reference_kind,)

    def _check(self, ctx: CheckContext) -> CriterionResult:
        failing: list[str] = []
        detail: list[str] = []
        no_reference: list[str] = []
        records = self.records(ctx)
        for members in _groups(ctx, records, self.group_by).values():
            for i, a in enumerate(members):
                for b in members[i + 1:]:
                    score = similarity(_text(get_value(ctx, a, self.field)),
                                       _text(get_value(ctx, b, self.field)))
                    if score >= self.threshold:
                        failing += [a.key, b.key]
                        detail.append(f"{a.key} ~ {b.key}: {score:.2f}")
        if self.reference_kind is not None:
            if self.reference_kind not in ctx.related:
                raise Unresolved(f"related records of kind {self.reference_kind!r} were not loaded")
            ref_field = self.reference_field or self.field
            refs = ctx.related[self.reference_kind]
            for r in records:
                compared = False
                for ref in refs:
                    if ref.parent_key != r.parent_key:
                        continue
                    compared = True
                    score = similarity(_text(get_value(ctx, r, self.field)), _text(ref.data.get(ref_field)))
                    if score >= self.threshold:
                        failing.append(r.key)
                        detail.append(f"{r.key} ~ {ref.key}: {score:.2f}")
                if not compared:
                    # Nothing to compare against is not a pass: a follow-up whose
                    # first message is missing could repeat it word for word.
                    no_reference.append(r.key)
        if failing:
            return self._result(FAILED, f"similarity at or above {self.threshold}: " + "; ".join(detail[:10]),
                                failing)
        if no_reference:
            return self._result(NOT_CHECKED, f"no {self.reference_kind} record with the same parent to "
                                f"compare against: {', '.join(no_reference[:10])}", no_reference)
        return self._result(PASSED, f"{len(records)} record(s) below {self.threshold}")


@dataclass(frozen=True, kw_only=True)
class ExactlyOneFlagged(Criterion):
    description: ClassVar[str] = "Exactly one record per group has the flag, and it is the last by order."
    flag_field: str
    order_field: str
    group_by: str | None = "parent_key"

    def _check(self, ctx: CheckContext) -> CriterionResult:
        failing: list[str] = []
        detail: list[str] = []
        for group, members in _groups(ctx, self.records(ctx), self.group_by, self.order_field).items():
            flagged = [m for m in members if get_value(ctx, m, self.flag_field) is True]
            if len(flagged) != 1 or flagged[0] is not members[-1]:
                failing += [m.key for m in members]
                detail.append(f"group {group}: {len(flagged)} flagged"
                              + ("" if len(flagged) != 1 else ", not the last"))
        if failing:
            return self._result(FAILED, "; ".join(detail[:10]), failing)
        return self._result(PASSED)


# --- structure ------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class DatesInMonth(Criterion):
    description: ClassVar[str] = "Every date (YYYY-MM-DD) is inside the month."
    field: str
    month: str | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        year, mon = _year_month(resolve(self.month, ctx))
        verdicts = []
        for r in self.records(ctx):
            raw = get_value(ctx, r, self.field)
            try:
                day = raw if isinstance(raw, date) else date.fromisoformat(_text(raw).strip())
                ok = (day.year, day.month) == (year, mon)
            except ValueError:
                ok = False
            verdicts.append((r, ok, f"{self.field} {raw!r} is not a date in {year:04d}-{mon:02d}"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class StrictlyIncreasing(Criterion):
    description: ClassVar[str] = "A numeric field strictly increases within each group, in order."
    field: str
    order_field: str
    group_by: str | None = "parent_key"

    def _check(self, ctx: CheckContext) -> CriterionResult:
        failing: list[str] = []
        for members in _groups(ctx, self.records(ctx), self.group_by, self.order_field).values():
            values = [_number(get_value(ctx, m, self.field)) for m in members]
            if any(math.isinf(v) for v in values) or any(b <= a for a, b in itertools.pairwise(values)):
                failing += [m.key for m in members]
        if failing:
            return self._result(FAILED, f"{self.field} does not strictly increase", failing)
        return self._result(PASSED)


@dataclass(frozen=True, kw_only=True)
class EveryValueUsed(Criterion):
    description: ClassVar[str] = "Every chosen value appears in at least one record."
    field: str
    values: tuple[Any, ...] | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        used = {_hashable(get_value(ctx, r, self.field)) for r in self.records(ctx)}
        unused = [v for v in resolve(self.values, ctx) if v not in used]
        if unused:
            return self._result(FAILED, f"never used: {', '.join(map(str, unused))}")
        return self._result(PASSED)


@dataclass(frozen=True, kw_only=True)
class CategoryShare(Criterion):
    description: ClassVar[str] = "No category above a share of the records, and enough distinct categories."
    field: str
    max_share: float
    min_distinct: int = 1

    def _check(self, ctx: CheckContext) -> CriterionResult:
        records = self.records(ctx)
        if not records:
            return self._result(FAILED, "no records")
        counts = Counter(normalise_name(_text(get_value(ctx, r, self.field))) for r in records)
        problems = []
        if len(counts) < self.min_distinct:
            problems.append(f"{len(counts)} distinct value(s), at least {self.min_distinct} required")
        over = [k for k, c in counts.items() if c / len(records) > self.max_share]
        if over:
            problems.append(f"above {self.max_share:.0%}: {', '.join(over)}")
        failing = [r.key for r in records if normalise_name(_text(get_value(ctx, r, self.field))) in over]
        return self._result(FAILED if problems else PASSED, "; ".join(problems), failing)


@dataclass(frozen=True, kw_only=True)
class NoRepeatInGroup(Criterion):
    description: ClassVar[str] = "No value repeats within a group (after normalisation)."
    field: str
    group_by: str | None = None

    def _check(self, ctx: CheckContext) -> CriterionResult:
        failing: list[str] = []
        for members in _groups(ctx, self.records(ctx), self.group_by).values():
            seen: dict[str, str] = {}
            for m in members:
                value = normalise_name(_text(get_value(ctx, m, self.field)))
                if value in seen:
                    failing += [seen[value], m.key]
                else:
                    seen[value] = m.key
        if failing:
            repeated = ", ".join(dict.fromkeys(failing))
            return self._result(FAILED, f"repeated {self.field}: {repeated}", failing)
        return self._result(PASSED)


@dataclass(frozen=True, kw_only=True)
class NoDuplicateKeys(Criterion):
    description: ClassVar[str] = "No two records share a key, and none repeats an earlier key."
    against_earlier: bool = True

    def _check(self, ctx: CheckContext) -> CriterionResult:
        counts = Counter(r.key for r in self.records(ctx))
        failing = [k for k, c in counts.items() if c > 1]
        if self.against_earlier:
            failing += [k for k in counts if k in ctx.earlier_keys]
        if failing:
            return self._result(FAILED, f"duplicate key(s): {', '.join(dict.fromkeys(failing))}", failing)
        return self._result(PASSED)


# --- files ------------------------------------------------------------------------------


def _file_path(ctx: CheckContext, value: Any) -> Path | None:
    """The file named by a record field, only if it is inside the client folder."""
    if ctx.root is None:
        raise Unresolved("no workspace root to check files in")
    text = _text(value).strip()
    if not text:
        return None
    root = ctx.root.resolve()
    path = (root / text.lstrip("/\\")).resolve()
    if root != path and root not in path.parents:
        return None
    return path


def image_format(head: bytes) -> str | None:
    """'png', 'jpeg' or 'webp' from a file's first bytes, else None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


# JPEG start-of-frame markers carry the size; C4 (huffman table), C8 (reserved)
# and CC (arithmetic coding conditioning) share the range but are not frames.
_JPEG_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) read from a PNG IHDR, a JPEG SOF marker or a WebP VP8/VP8L/VP8X header."""
    kind = image_format(data)
    if kind == "png":
        if len(data) >= 24 and data[12:16] == b"IHDR":
            width, height = struct.unpack(">II", data[16:24])
            return int(width), int(height)
        return None
    if kind == "jpeg":
        i = 2
        while i + 4 <= len(data):
            if data[i] != 0xFF:
                return None
            marker = data[i + 1]
            if marker == 0xFF:  # fill byte
                i += 1
                continue
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # no length field
                i += 2
                continue
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in _JPEG_SOF:
                if i + 9 > len(data):
                    return None
                height, width = struct.unpack(">HH", data[i + 5:i + 9])
                return int(width), int(height)
            i += 2 + length
        return None
    if kind == "webp":
        chunk = data[12:16]
        if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
            width, height = struct.unpack("<HH", data[26:30])
            return int(width & 0x3FFF), int(height & 0x3FFF)
        if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if chunk == b"VP8X" and len(data) >= 30:
            width = int.from_bytes(data[24:27], "little") + 1
            height = int.from_bytes(data[27:30], "little") + 1
            return width, height
        return None
    return None


MAX_IMAGE_BYTES = 64 * 1024 * 1024  # a larger file is not checked as an image


def _png_check(data: bytes) -> tuple[int, int] | None:
    """Every chunk inside the file with a correct CRC, IHDR first (13 bytes), an IDAT, IEND last."""
    i, first, seen_idat = 8, True, False
    size: tuple[int, int] | None = None
    while i + 12 <= len(data):
        length = struct.unpack(">I", data[i:i + 4])[0]
        kind = data[i + 4:i + 8]
        end = i + 12 + length
        if end > len(data):
            return None
        body = data[i + 8:i + 8 + length]
        if struct.unpack(">I", data[end - 4:end])[0] != zlib.crc32(kind + body) & 0xFFFFFFFF:
            return None
        if first:
            if kind != b"IHDR" or length != 13:
                return None
            width, height = struct.unpack(">II", body[:8])
            size = (int(width), int(height))
            first = False
        elif kind == b"IDAT":
            seen_idat = True
        elif kind == b"IEND":
            return size if seen_idat and end == len(data) and length == 0 else None
        i = end
    return None


def _jpeg_check(data: bytes) -> tuple[int, int] | None:
    """SOI, segments walked by their lengths up to the first SOS, a SOF among them, EOI at the end."""
    if not data.endswith(b"\xff\xd9"):
        return None
    i, size = 2, None
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # no length field
            i += 2
            continue
        if marker == 0xD9:  # EOI before any scan
            return None
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        if length < 2 or i + 2 + length > len(data) - 2:
            return None
        if marker in _JPEG_SOF:
            if length < 8:
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            size = (int(width), int(height))
        if marker == 0xDA:  # start of scan: the frame must have come before it
            return size
        i += 2 + length
    return None


def _webp_check(data: bytes) -> tuple[int, int] | None:
    """RIFF size equal to the file size, then a VP8 / VP8L / VP8X chunk inside the file."""
    if len(data) < 20 or struct.unpack("<I", data[4:8])[0] + 8 != len(data):
        return None
    chunk_size = struct.unpack("<I", data[16:20])[0]
    if 20 + chunk_size > len(data) or data[12:16] not in (b"VP8 ", b"VP8L", b"VP8X"):
        return None
    return image_size(data)


def image_check(data: bytes) -> tuple[str, int, int] | None:
    """(kind, width, height) of a complete PNG, JPEG or WebP file, else None.

    The structure is checked, not only the first bytes, so a header that
    claims a size over garbage is refused: PNG chunks, lengths and CRCs with
    IHDR first, an IDAT and IEND last; JPEG segments walked by their lengths
    to a frame header and a scan, and EOI at the end; WebP's RIFF size equal
    to the file's. The pixels are not decoded (no image library): a file
    that passes can still draw badly, but it is the kind of file it says.
    Used by the image tool (tools/media.py) and by ImageHeader / MinShortSide.
    """
    kind = image_format(data)
    check = {"png": _png_check, "jpeg": _jpeg_check, "webp": _webp_check}.get(kind or "")
    size = check(data) if check is not None else None
    if kind is None or size is None or size[0] <= 0 or size[1] <= 0:
        return None
    return kind, size[0], size[1]


def _read_image(path: Path) -> bytes:
    if path.stat().st_size > MAX_IMAGE_BYTES:
        return b""
    return path.read_bytes()


@dataclass(frozen=True, kw_only=True)
class FileExists(Criterion):
    description: ClassVar[str] = "The file named by a field exists inside the client folder."
    field: str

    def _check(self, ctx: CheckContext) -> CriterionResult:
        verdicts = []
        for r in self.records(ctx):
            path = _file_path(ctx, get_value(ctx, r, self.field))
            verdicts.append((r, path is not None and path.is_file(),
                             f"{self.field} {get_value(ctx, r, self.field)!r} is not a file "
                             "in the client folder"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class ImageHeader(Criterion):
    description: ClassVar[str] = ("The file is a complete PNG, JPEG or WebP image (its structure is "
                                  "checked, not only its header).")
    field: str
    formats: tuple[str, ...] = ("png", "jpeg", "webp")

    def _check(self, ctx: CheckContext) -> CriterionResult:
        verdicts = []
        for r in self.records(ctx):
            path = _file_path(ctx, get_value(ctx, r, self.field))
            info = image_check(_read_image(path)) if path is not None and path.is_file() else None
            kind = info[0] if info is not None else None
            wanted = "/".join(self.formats)
            verdicts.append((r, kind in self.formats, f"{self.field} is not a {wanted} image"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class MinShortSide(Criterion):
    description: ClassVar[str] = "The image's shorter side has at least n pixels."
    field: str
    pixels: int | Ref

    def _check(self, ctx: CheckContext) -> CriterionResult:
        pixels = int(resolve(self.pixels, ctx))
        verdicts = []
        for r in self.records(ctx):
            path = _file_path(ctx, get_value(ctx, r, self.field))
            info = image_check(_read_image(path)) if path is not None and path.is_file() else None
            size = (info[1], info[2]) if info is not None else None
            ok = size is not None and min(size) >= pixels
            verdicts.append((r, ok, f"{self.field} size {size} has a short side under {pixels} px"))
        return self._per_record(verdicts)


@dataclass(frozen=True, kw_only=True)
class StartsWithPrefix(Criterion):
    """A field starts with the prefix `prefix(profile)` builds (e.g. the image
    request starts with the brand style prefix built from the profile)."""
    description: ClassVar[str] = "A field starts with a prefix built from the profile."
    field: str
    prefix: Callable[[Any], str]

    def _check(self, ctx: CheckContext) -> CriterionResult:
        if ctx.profile is None:
            raise Unresolved("no profile to build the prefix from")
        expected = self.prefix(ctx.profile)
        if not expected:
            raise Unresolved("the prefix built from the profile is empty")
        verdicts = []
        for r in self.records(ctx):
            ok = _text(get_value(ctx, r, self.field)).startswith(expected)
            verdicts.append((r, ok, f"{self.field} does not start with the profile prefix"))
        return self._per_record(verdicts)


def evaluate(criteria: Sequence[Criterion], ctx: CheckContext) -> list[CriterionResult]:
    """Run every criterion; the goal is done only if all results are `passed`."""
    return [c.check(ctx) for c in criteria]
