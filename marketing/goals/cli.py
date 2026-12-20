"""The terminal surface of the goals platform: `run.py goals`, `run.py goal`, `run.py leads`.

    run.py goals --list
    run.py goal find_leads --client acme --input industry="coffee shops" --input count=5
    run.py goal --client acme --runs
    run.py goal --client acme --approve 12 [--items k1,k2]      # or --reject 12
    run.py goal --client acme --resume 7                        # --stop 7, --redeliver 7
    run.py leads --client acme [--set-status KEY contacted] [--delete KEY]

This module holds no goal logic. It reads what the user typed, calls
`GoalRunner` and the lead book (`goals/leadbook.py`), and prints what they
return. The runner, the output stream and the error stream are parameters,
so a test drives it with a scripted model and no subprocess.

Two choices worth knowing:

- `--approve` and `--reject` only record the answer, exactly like
  `GoalRunner.answer`; they never continue the run. Continuing can spend
  money (a budget approval pays for more model calls), so it is its own
  command, `--resume`, and the text printed after an answer names it.
- Every refusal the runner raises ends as one sentence and a non-zero exit
  code (1; 2 for a command line that cannot be read). A run that ends
  `failed` or `stale` also exits 1; `done`, `not_done`, `waiting_approval`
  and `stopped` exit 0, because the run did what the owner asked of it.
  An id of another client's run, approval or lead is "not found", the same
  sentence as an id that does not exist.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time
import types
from collections.abc import Sequence
from typing import Annotated, Any, NoReturn, TextIO, Union, get_args, get_origin

from pydantic.fields import FieldInfo

from marketing.core.store import Approval, Run, Store, UnfinishedRunExists
from marketing.core.workspace import RunLocked
from marketing.goals import leadbook
from marketing.goals.gate import OPEN_STATUSES, ApprovalError, DeliveryRefused
from marketing.goals.items import StartRefused
from marketing.goals.runner import GoalRunner, RunStateError
from marketing.goals.spec import GoalSpec

COMMANDS = ("goals", "goal", "leads")
PROG = "python run.py"
EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
RUNS_SHOWN = 20          # `--runs` lists this many, newest first
STEPS_SHOWN = 40         # non-model steps printed after a segment
LINE_CHARS = 110         # a step summary is cut to this on one line

# Every error the runner and the lead book raise for the owner. LookupError is
# "no such run, approval or lead" (also for another client's id); ValueError
# covers StartRefused, ApprovalError, DeliveryRefused, an invalid client name
# and a status the owner may not set.
REFUSALS = (StartRefused, UnfinishedRunExists, RunStateError, RunLocked, ApprovalError, DeliveryRefused,
            LookupError, ValueError)

REASONS = {
    "criteria": "the done criteria were not all met",
    "step_limit": "the run reached its step limit",
    "budget": "the run reached its budget and the extra budget was not approved",
    "budget_cap": "the run reached the highest budget allowed",
    "point_refused": "a question before the run was refused",
    "outage": "the web tools failed several times in a row",
    "spec_changed": "the goal's definition changed after the run started",
    "stopped": "stopped by the owner",
}


class CliError(Exception):
    """A command line that cannot be carried out; the message is for the person typing."""


class _Parser(argparse.ArgumentParser):
    """argparse that raises instead of printing usage and exiting, so `main` returns an exit code."""

    def error(self, message: str) -> NoReturn:
        raise CliError(message)


# ---- output -------------------------------------------------------------------------------


def safe_stdout(stream: TextIO) -> TextIO:
    """Make `stream` unable to fail on Arabic (or any) text.

    A Windows console writes Unicode itself, but stdout redirected to a file
    or a pipe uses the ANSI code page (cp1252), and `print` of Arabic text
    then raises UnicodeEncodeError in the middle of a report. A redirected
    stream is switched to UTF-8; a console keeps its encoding and replaces
    what it cannot show.
    """
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        isatty = getattr(stream, "isatty", lambda: False)
        if isatty():
            reconfigure(errors="replace")
        else:
            reconfigure(encoding="utf-8", errors="replace")
    return stream


def _p(out: TextIO, text: str = "") -> None:
    print(text, file=out)


def _arg(value: str) -> str:
    """A value as it must be typed in a command, quoted when it holds anything but plain characters."""
    return value if re.fullmatch(r"[\w./:@+=,-]+", value) else '"' + value.replace('"', '\\"') + '"'


def _line(text: str, limit: int = LINE_CHARS) -> str:
    one = " ".join(str(text).split())
    return one if len(one) <= limit else one[: limit - 1] + "…"


def _money(value: float) -> str:
    return f"${value:.4f}"


def _when(stamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))


def _command(client: str, *flags: str) -> str:
    return f"{PROG} goal --client {_arg(client)} {' '.join(flags)}"


# ---- inputs -------------------------------------------------------------------------------


def _unwrap(annotation: Any) -> Any:
    """`Annotated[X, ...]` and `X | None` as X."""
    while True:
        origin = get_origin(annotation)
        if origin is Annotated:
            annotation = get_args(annotation)[0]
            continue
        if origin in (Union, types.UnionType):
            rest = [a for a in get_args(annotation) if a is not type(None)]
            if len(rest) == 1:
                annotation = rest[0]
                continue
        return annotation


def _is_list(annotation: Any) -> bool:
    kind = _unwrap(annotation)
    return (get_origin(kind) or kind) in (list, tuple, set, frozenset)


def _type_words(annotation: Any) -> str:
    kind = _unwrap(annotation)
    if _is_list(kind):
        return "list, separate the values with commas"
    if kind is bool:
        return "yes or no"
    if kind is int:
        return "whole number"
    if kind is float:
        return "number"
    if kind is str:
        return "text"
    choices = get_args(kind)
    if choices and all(isinstance(c, str) for c in choices):
        return "one of " + ", ".join(choices)
    return getattr(kind, "__name__", str(kind))


def _default_words(field: FieldInfo) -> str:
    if field.is_required():
        return "required"
    try:
        value = field.get_default(call_default_factory=True)
    except Exception:  # a factory that needs the other fields has no fixed default to show
        return "optional"
    if value in ("", None) or value == []:
        return "optional"
    if isinstance(value, bool):
        return "default " + ("yes" if value else "no")
    if isinstance(value, list | tuple):
        return "default " + ",".join(str(v) for v in value)
    return f"default {value}"


def parse_inputs(spec: GoalSpec, pairs: Sequence[str]) -> dict[str, Any]:
    """`--input name=value` pairs as the dict the goal's input model validates.

    Values stay strings except for list fields (split on commas): pydantic's
    own validation turns "10" into 10 and "yes" into True, and its message
    names a value it refuses, so no type rule is repeated here.
    """
    fields = spec.inputs.model_fields
    values: dict[str, Any] = {}
    for pair in pairs:
        name, equals, raw = pair.partition("=")
        name = name.strip()
        if not equals or not name:
            raise CliError(f"--input needs the form name=value, not {pair!r}.")
        if name not in fields:
            raise CliError(f"{spec.title} has no input {name!r}. Its inputs are: {', '.join(fields)}.")
        if name in values:
            raise CliError(f"--input {name} is given twice.")
        values[name] = ([part.strip() for part in raw.split(",") if part.strip()]
                        if _is_list(fields[name].annotation) else raw)
    return values


# ---- goals --list -------------------------------------------------------------------------


def goals_list(runner: GoalRunner, out: TextIO) -> int:
    ready = runner.registry.ready()
    _p(out, "Goals you can run:")
    for spec in ready:
        _p(out, f"  {spec.key}: {spec.title}")
        _p(out, f"      {_line(spec.description, 200)}")
        for name, field in spec.inputs.model_fields.items():
            what = field.description or field.title or ""
            _p(out, f"      --input {name}=...   ({_type_words(field.annotation)}; {_default_words(field)})"
                    + (f"  {_line(what, 90)}" if what else ""))
    soon = [spec for spec in runner.registry.all() if spec.status == "spec_only"]
    if soon:
        _p(out)
        _p(out, "Coming soon (not implemented yet, they cannot be started):")
        for spec in soon:
            _p(out, f"  {spec.key}: {spec.title} - {_line(spec.description, 160)}")
    return EXIT_OK


# ---- printing a run -----------------------------------------------------------------------


def _last_seq(runner: GoalRunner, run_id: int, client: str) -> int:
    steps = runner.steps(run_id, client=client)
    return steps[-1].seq if steps else 0


def _print_steps(runner: GoalRunner, run_id: int, client: str, after: int, out: TextIO) -> None:
    """What the segment did, from the stored step rows: model calls counted, everything else listed."""
    steps = [s for s in runner.steps(run_id, client=client) if s.seq > after]
    calls = sum(1 for s in steps if s.kind == "model")
    shown = [s for s in steps if s.kind != "model"]
    _p(out, f"Steps: {calls} model call(s), {len(shown)} other step(s).")
    if len(shown) > STEPS_SHOWN:
        _p(out, f"  ({len(shown) - STEPS_SHOWN} earlier steps not shown)")
    for step in shown[-STEPS_SHOWN:]:
        _p(out, f"  {step.kind}: {step.name}" + (f" - {_line(step.summary)}" if step.summary else ""))


def print_approval(approval: Approval, client: str, out: TextIO) -> None:
    """One pending approval as readable text, with the commands that answer it."""
    payload = approval.payload
    where = f"{approval.kind}, {approval.point}" if approval.point and approval.point != approval.kind \
        else approval.kind
    _p(out, f"Approval {approval.id} ({where}) is waiting for your answer:")
    _p(out, f"  {payload.get('question', '')}")
    if payload.get("summary"):
        _p(out, f"  Summary: {payload['summary']}")
    items = payload.get("items") or []
    if items:
        _p(out, "  Items:")
    for item in items:
        lines = str(item.get("text", "")).splitlines() or [""]
        _p(out, f"    [{item.get('key', '')}]")
        for text in lines:
            _p(out, f"        {text}")
    _p(out, f"  Approve all:   {_command(client, '--approve', str(approval.id))}")
    if len(items) > 1:
        example = ",".join(_arg(str(item["key"])) for item in items[:2] if "key" in item)
        _p(out, f"  Approve some:  {_command(client, '--approve', str(approval.id), '--items', example)}")
    _p(out, f"  Refuse:        {_command(client, '--reject', str(approval.id))}")


def print_outcome(runner: GoalRunner, run: Run, out: TextIO) -> None:
    """Status and reason, cost, the export files, the unmet criteria, and every pending approval."""
    client = run.client
    status = run.status + (f" ({run.reason}: {REASONS.get(run.reason, run.reason)})" if run.reason else "")
    _p(out, f"Run {run.id} of {run.goal}: {status}")
    if run.error:
        _p(out, f"  Error: {_line(run.error, 300)}")
    _p(out, f"  Cost: {_money(run.cost_usd)} of a {_money(run.budget_usd)} budget; "
            f"{run.steps} of {run.max_steps} steps.")
    report = runner.report(run.id, client=client) or {}
    if run.status == "not_done" and report.get("unmet"):
        _p(out, "  Not met:")
        for text in report["unmet"]:
            _p(out, f"    - {_line(str(text), 200)}")
    paths = runner.export_paths(run.id, client=client)
    written = [name for name in ("json", "markdown", "csv") if paths[name].is_file()]
    if written:
        _p(out, f"  Files: {paths['folder']}")
        _p(out, "    " + ", ".join(paths[name].name for name in written))
    for path in runner.dry_run_files(run.id, client=client):
        _p(out, f"  Dry-run delivery (nothing was sent): {path}")
    pending = runner.pending_approvals(run.id, client=client)
    for approval in pending:
        _p(out)
        print_approval(approval, client, out)
    if pending:
        _p(out)
        _p(out, f"The run waits for {'this answer' if len(pending) == 1 else 'these answers'}. "
                f"After you answer, continue it with: {_command(client, '--resume', str(run.id))}")
    elif run.status in ("failed", "interrupted", "queued", "running"):
        _p(out, f"  Continue it with: {_command(client, '--resume', str(run.id))}")
    if run.status in ("done", "not_done") and _delivers(runner, run):
        again = _command(client, "--redeliver", str(run.id))
        _p(out, f"  To be asked again about what was not delivered: {again}")


def _delivers(runner: GoalRunner, run: Run) -> bool:
    try:
        return runner.registry.get(run.goal).deliver is not None
    except KeyError:
        return False


def _exit_for(run: Run) -> int:
    return EXIT_REFUSED if run.status in ("failed", "stale") else EXIT_OK


# ---- the goal commands --------------------------------------------------------------------


def _execute(runner: GoalRunner, run_id: int, client: str, out: TextIO, *, resume: bool) -> int:
    """Run one segment, then print what the store says about it."""
    after = _last_seq(runner, run_id, client)
    _p(out, ("Continuing" if resume else "Running") + f" run {run_id}. This can take a few minutes.")
    try:
        run = asyncio.run(runner.execute(run_id))
    except KeyboardInterrupt:
        _p(out, f"Interrupted. The run keeps what it saved; continue it with: "
                f"{_command(client, '--resume', str(run_id))}")
        return EXIT_REFUSED
    _print_steps(runner, run_id, client, after, out)
    _p(out)
    print_outcome(runner, run, out)
    return _exit_for(run)


def start_goal(runner: GoalRunner, client: str, key: str, pairs: Sequence[str], out: TextIO) -> int:
    try:
        spec = runner.registry.get(key)
    except KeyError:
        raise StartRefused(f"There is no goal {key!r}. See the goals with: {PROG} goals --list") from None
    if spec.status != "ready":
        # The runner's own message; no input of a goal that cannot run is worth parsing.
        runner.start(client, key, {})
    run = runner.start(client, key, parse_inputs(spec, pairs))
    _p(out, f"Started run {run.id} of {spec.title} for {client}.")
    return _execute(runner, run.id, client, out, resume=False)


def resume_goal(runner: GoalRunner, client: str, run_id: int, out: TextIO) -> int:
    runner.run(run_id, client=client)   # another client's run is "not found" before anything happens
    return _execute(runner, run_id, client, out, resume=True)


def stop_goal(runner: GoalRunner, client: str, run_id: int, out: TextIO) -> int:
    before = runner.run(run_id, client=client)
    if before.status not in OPEN_STATUSES:
        _p(out, f"Run {run_id} is already {before.status}; there is nothing to stop.")
        return EXIT_OK
    runner.stop(run_id, client=client)
    _p(out, f"Run {run_id} is stopped. The records it saved are kept.")
    return EXIT_OK


def answer_goal(runner: GoalRunner, client: str, approval_id: int, *, approve: bool,
                items: Sequence[str] | None, out: TextIO) -> int:
    reply = "approve" if approve else "reject"
    decided = runner.answer(approval_id, reply, client=client, items=items)
    run = runner.run(decided.run_id, client=client)
    wanted = "approved" if approve else "refused"
    if decided.status != wanted:
        _p(out, f"Approval {approval_id} was already answered ({decided.status}); the first answer stands.")
    elif approve:
        detail = ""
        if isinstance(decided.decision, dict) and decided.decision.get("items"):
            detail = f" for {len(decided.decision['items'])} item(s): {', '.join(decided.decision['items'])}"
        _p(out, f"Approved approval {approval_id}{detail}.")
    else:
        _p(out, f"Refused approval {approval_id}.")
    left = runner.pending_approvals(run.id, client=client)
    if run.status not in OPEN_STATUSES:
        _p(out, f"Run {run.id} has ended: {run.status}"
                + (f" ({REASONS.get(run.reason, run.reason)})" if run.reason else "")
                + ". The records it saved are kept.")
    elif left:
        _p(out, f"Run {run.id} still waits for approval {', '.join(str(a.id) for a in left)}. "
                "Answer it, then continue the run.")
    else:
        _p(out, f"Nothing has been run yet. Continue run {run.id} with: "
                f"{_command(client, '--resume', str(run.id))}")
    return EXIT_OK


def redeliver_goal(runner: GoalRunner, client: str, run_id: int, out: TextIO) -> int:
    run = runner.redeliver(run_id, client=client)
    _p(out, f"Run {run.id} asks again about what was not delivered.")
    print_outcome(runner, run, out)
    return EXIT_OK


def list_runs(runner: GoalRunner, client: str, out: TextIO) -> int:
    runs = runner.store.list_runs(client=client, limit=RUNS_SHOWN)
    if not runs:
        _p(out, f"{client} has no goal runs yet. Start one with: {PROG} goals --list")
        return EXIT_OK
    _p(out, f"Goal runs of {client}, newest first:")
    for run in runs:
        status = run.status + (f" ({run.reason})" if run.reason else "")
        _p(out, f"  run {run.id}  {run.goal}  {status}  {_money(run.cost_usd)}  {_when(run.created_at)}")
        pending = runner.pending_approvals(run.id, client=client)
        for approval in pending:
            _p(out)
            print_approval(approval, client, out)
            _p(out)
        if run.status in OPEN_STATUSES and not pending:
            _p(out, f"      continue it with: {_command(client, '--resume', str(run.id))}")
    return EXIT_OK


# ---- leads --------------------------------------------------------------------------------


def leads_command(store: Store, client: str, *, set_status: Sequence[str] | None, delete: str | None,
                  only: Sequence[str] | None, out: TextIO) -> int:
    if set_status is not None and delete is not None:
        raise CliError("Use --set-status or --delete, not both.")
    if set_status is not None:
        key, status = set_status
        lead = leadbook.set_lead_status(store, client, key, status)
        _p(out, f"Lead {lead.key} ({lead.company}) is now {lead.status}.")
        return EXIT_OK
    if delete is not None:
        lead = leadbook.get_lead(store, client, delete)
        leadbook.delete_lead(store, client, delete)
        _p(out, f"Deleted lead {lead.key} ({lead.company}). No later run will collect it again.")
        return EXIT_OK
    rows = leadbook.list_leads(store, client, statuses=only)
    if not rows:
        _p(out, f"{client} has no leads" + (f" with status {', '.join(only)}" if only else "") + ".")
        return EXIT_OK
    _p(out, f"{len(rows)} lead(s) for {client}:")
    for lead in rows:
        _p(out, f"  [{lead.key}] {lead.company} - {lead.status}")
        if lead.region:
            _p(out, f"      region: {lead.region}")
        _p(out, "      contacts: " + ("; ".join(lead.contacts) if lead.contacts else "none"))
        _p(out, f"      source: {lead.source_url or 'none'}")
    _p(out, f"Set a status ({', '.join(leadbook.OWNER_STATUSES)}): "
            f"{PROG} leads --client {_arg(client)} --set-status KEY STATUS")
    return EXIT_OK


# ---- the command line ---------------------------------------------------------------------


def _goals_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=f"{PROG} goals", description="List the goals.")
    parser.add_argument("--list", action="store_true", help="list the goals and their inputs")
    return parser


def _goal_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=f"{PROG} goal", description="Start, continue, stop or answer a goal run.")
    parser.add_argument("key", nargs="?", help="the goal to start (see `goals --list`)")
    parser.add_argument("--client", help="client folder name, e.g. acme")
    parser.add_argument("--input", action="append", default=[], metavar="NAME=VALUE",
                        help="an input of the goal; a list is comma-separated (channels=instagram,x)")
    parser.add_argument("--resume", type=int, metavar="RUN_ID", help="continue a run")
    parser.add_argument("--stop", type=int, metavar="RUN_ID", help="stop a run")
    parser.add_argument("--approve", type=int, metavar="APPROVAL_ID", help="approve a question")
    parser.add_argument("--items", metavar="K1,K2", help="with --approve: approve only these items")
    parser.add_argument("--reject", type=int, metavar="APPROVAL_ID", help="refuse a question")
    parser.add_argument("--redeliver", type=int, metavar="RUN_ID",
                        help="ask again about what a finished run did not deliver")
    parser.add_argument("--runs", action="store_true", help="list the client's runs and open questions")
    return parser


def _leads_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=f"{PROG} leads", description="List and manage a client's leads.")
    parser.add_argument("--client", help="client folder name, e.g. acme")
    parser.add_argument("--status", metavar="STATUS", help="list only leads with this status")
    parser.add_argument("--set-status", nargs=2, metavar=("KEY", "STATUS"),
                        help=f"set a lead's status ({', '.join(leadbook.OWNER_STATUSES)})")
    parser.add_argument("--delete", metavar="KEY", help="delete a lead; it is never collected again")
    return parser


def _run_goal_command(args: argparse.Namespace, runner: GoalRunner, out: TextIO) -> int:
    modes = [name for name in ("resume", "stop", "approve", "reject", "redeliver")
             if getattr(args, name) is not None]
    if args.runs:
        modes.append("runs")
    if args.key:
        modes.append("start")
    if len(modes) != 1:
        raise CliError("Give one thing to do: a goal to start, or one of --resume, --stop, --approve, "
                       "--reject, --redeliver, --runs.")
    if not args.client:
        raise CliError("--client is required.")
    if args.input and not args.key:
        raise CliError("--input goes with a goal to start.")
    if args.items is not None and args.approve is None:
        raise CliError("--items goes with --approve.")
    mode, client = modes[0], args.client
    if mode == "start":
        return start_goal(runner, client, args.key, args.input, out)
    if mode == "resume":
        return resume_goal(runner, client, args.resume, out)
    if mode == "stop":
        return stop_goal(runner, client, args.stop, out)
    if mode == "approve":
        items = ([part.strip() for part in args.items.split(",") if part.strip()]
                 if args.items is not None else None)
        return answer_goal(runner, client, args.approve, approve=True, items=items, out=out)
    if mode == "reject":
        return answer_goal(runner, client, args.reject, approve=False, items=None, out=out)
    if mode == "redeliver":
        return redeliver_goal(runner, client, args.redeliver, out)
    return list_runs(runner, client, out)


def main(argv: Sequence[str], *, runner: GoalRunner | None = None, out: TextIO | None = None,
         err: TextIO | None = None) -> int:
    """Run one terminal command (`argv` starts with goals, goal or leads); return the exit code.

    runner: the GoalRunner to use; default one on the project's store. `out`
    and `err` default to stdout and stderr; a test gives one stream for both.
    """
    stdout = out if out is not None else safe_stdout(sys.stdout)
    stderr = err if err is not None else (out if out is not None else safe_stdout(sys.stderr))
    try:
        command, rest = argv[0], list(argv[1:])
        if command not in COMMANDS:
            raise CliError(f"Unknown command {command!r}. Use one of: {', '.join(COMMANDS)}.")
        if command == "leads":
            args = _leads_parser().parse_args(rest)
            if not args.client:
                raise CliError("--client is required.")
            store = runner.store if runner is not None else Store()
            only = [args.status] if args.status else None
            return leads_command(store, args.client, set_status=args.set_status, delete=args.delete,
                                 only=only, out=stdout)
        runner = runner if runner is not None else GoalRunner(Store())
        if command == "goals":
            if not _goals_parser().parse_args(rest).list:
                raise CliError("Use --list to see the goals.")
            return goals_list(runner, stdout)
        return _run_goal_command(_goal_parser().parse_args(rest), runner, stdout)
    except CliError as exc:
        _p(stderr, f"Error: {exc}")
        return EXIT_USAGE
    except REFUSALS as exc:
        _p(stderr, f"Error: {_message(exc)}")
        return EXIT_REFUSED


def _message(exc: BaseException) -> str:
    """One sentence for the owner from a refusal."""
    if isinstance(exc, UnfinishedRunExists):
        again = f" (run {exc.existing_id})" if exc.existing_id is not None else ""
        hint = (f" Continue it with --resume {exc.existing_id} or stop it with --stop {exc.existing_id}."
                if exc.existing_id is not None else "")
        return f"{exc.client} already has an unfinished {exc.goal} run{again}.{hint}"
    if isinstance(exc, RunLocked):
        return "This goal is already running for this client in another terminal; wait for it to end."
    return " ".join(str(exc.args[0] if exc.args else exc).split())
