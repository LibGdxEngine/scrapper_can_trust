"""A run's output, assembled by code from the stored records, and its export files.

Agents write no files. After each executing segment the runner builds the
output from the rows in `goal_items` and writes three files into
`clients/<client>/goals/<goal>/<run id>/`:

- `output.json`: the output as stored in `goal_runs.output_json`;
- `output.md`: the same for reading, with the result of every done criterion;
- `output.csv`: one row per record, UTF-8 with a byte order mark.

File and folder names are the goal key and the run id only (ASCII by
construction), so a path never depends on what a record says. The text
inside the files is written as stored: Arabic stays Arabic.

Why the BOM: Excel on Windows reads a CSV without one in the machine's
legacy code page and shows Arabic as mojibake; with it, as UTF-8.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from marketing.core.store import Item, Run
from marketing.goals.criteria import CriterionResult
from marketing.goals.spec import GoalSpec

OUTPUT_JSON = "output.json"
OUTPUT_MD = "output.md"
OUTPUT_CSV = "output.csv"
GOALS_FOLDER = "goals"

FIXED_COLUMNS = ("key", "parent_key", "status", "source_url")
# A number or a phone number: digits with the usual separators. A cell that
# starts with + or - and is not one of these is treated as a formula.
_NUMBER_LIKE = re.compile(r"[+\-]?[\d\s().,/\-]+")


def run_dir(client_root: Path, goal: str, run_id: int) -> Path:
    """The export folder of one run. Its parts are ASCII: a goal key and a number."""
    return Path(client_root) / GOALS_FOLDER / goal / str(int(run_id))


def export_paths(client_root: Path, goal: str, run_id: int) -> dict[str, Path]:
    """Where a run's export files are (whether or not they exist yet)."""
    folder = run_dir(client_root, goal, run_id)
    return {"folder": folder, "json": folder / OUTPUT_JSON, "markdown": folder / OUTPUT_MD,
            "csv": folder / OUTPUT_CSV}


def build_output(spec: GoalSpec, run: Run, items: Sequence[Item], results: Sequence[CriterionResult], *,
                 selected_keys: Sequence[str]) -> dict[str, Any]:
    """The run's output: its records as stored, and the criteria results. No model text.

    The records are listed by the item's `order_by` fields (see `ordered`);
    the Markdown and CSV files are written from this, so all three agree.
    """
    items = ordered(spec, items)
    return {
        "goal": spec.key,
        "run_id": run.id,
        "kind": spec.item.kind,
        "inputs": run.inputs,
        "selected": list(selected_keys),
        "records": [{"key": item.item_key, "parent_key": item.parent_key, "status": item.status,
                     "source_url": item.source_url, "data": item.data} for item in items],
        "criteria": [criterion_dict(result) for result in results],
    }


def _sort_value(value: Any) -> tuple[int, Any]:
    """One field's value as something every other value can be compared with.

    A record without the value sorts after those that have it. Numbers
    compare as numbers and text as text (an ISO date sorts by date); the
    two never meet in one comparison, nor does anything else, which is
    compared by its JSON text.
    """
    if value is None or value == "" or value == [] or value == {}:
        return (3, "")
    if isinstance(value, (int, float)):  # bool included: false before true
        return (0, float(value))
    if isinstance(value, str):
        return (1, value)
    return (2, json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


def ordered(spec: GoalSpec, items: Sequence[Item]) -> list[Item]:
    """`items` by the spec's `ItemSpec.order_by` fields; without one, as given (the save order).

    The sort is stable, so records equal in every field keep their save
    order. Save order alone is not an order a reader can use: an agent that
    saves several records in one reply has them written in parallel, and a
    content calendar came out with its dates mixed.
    """
    fields = spec.item.order_by
    if not fields:
        return list(items)
    return sorted(items, key=lambda item: tuple(_sort_value(item.data.get(name)) for name in fields))


def criterion_dict(result: CriterionResult) -> dict[str, Any]:
    # `name` is the stable key (the class); `display` is what a reader is
    # shown, which tells two labelled criteria of one class apart.
    return {"name": result.name, "display": result.display, "status": result.status, "detail": result.detail,
            "failing_keys": list(result.failing_keys)}


def columns(spec: GoalSpec) -> list[str]:
    """The CSV header: the fixed columns, then the item model's fields in their order."""
    return [*FIXED_COLUMNS, *(name for name in spec.item.model.model_fields if name not in FIXED_COLUMNS)]


def _cell(value: Any) -> str:
    """One CSV cell. Lists of plain values are joined; anything nested is JSON."""
    if value is None:
        text = ""
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (list, tuple)) and all(isinstance(v, (str, int, float)) for v in value):
        text = "; ".join(str(v) for v in value)
    elif isinstance(value, (Mapping, list, tuple)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    # Record text comes from the web and from a model, and the owner opens
    # this file in a spreadsheet, which runs a cell starting with = + - @ as
    # a formula. A leading apostrophe makes it text. Phone numbers ("+20 ...")
    # and plain numbers are left as they are.
    if text[:1] in ("=", "@", "\t", "\r") or (text[:1] in ("+", "-") and not _NUMBER_LIKE.fullmatch(text)):
        text = "'" + text
    return text


def _md_value(value: Any) -> str:
    if value is None or value == "" or value == []:
        return ""
    if isinstance(value, (list, tuple)) and all(isinstance(v, (str, int, float)) for v in value):
        return "; ".join(str(v) for v in value)
    if isinstance(value, (Mapping, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def markdown(spec: GoalSpec, output: Mapping[str, Any]) -> str:
    """The output as a Markdown document."""
    records = output["records"]
    criteria = output["criteria"]
    met = sum(1 for c in criteria if c["status"] == "passed")
    lines = [f"# {spec.title}", "", f"Run {output['run_id']}: {len(records)} {spec.item.kind} record(s), "
             f"{met} of {len(criteria)} done criteria met.", "", "## Done criteria", ""]
    for criterion in criteria:
        detail = f": {criterion['detail']}" if criterion["detail"] else ""
        shown = criterion.get("display") or criterion["name"]
        lines.append(f"- {shown}: {criterion['status'].replace('_', ' ')}{detail}")
    skipped = output.get("skipped") or []
    if skipped:
        # Selected records the goal's `select.skip` left without an agent:
        # the owner sees which, and why, next to what was made.
        lines += ["", "## Not worked on", "", *(f"- {entry['key']}: {entry['reason']}" for entry in skipped)]
    lines += ["", "## Records", ""]
    if not records:
        lines.append("No records were saved.")
    for record in records:
        lines += [f"### {record['key']}", ""]
        for name in ("parent_key", "status", "source_url"):
            if record.get(name):
                lines.append(f"- {name}: {record[name]}")
        for name, value in record["data"].items():
            text = _md_value(value)
            if not text:
                continue
            if "\n" in text:
                lines += [f"- {name}:", "", *(f"  {line}" for line in text.splitlines()), ""]
            else:
                lines.append(f"- {name}: {text}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_exports(client_root: Path, spec: GoalSpec, output: Mapping[str, Any]) -> dict[str, Path]:
    """Write the three export files of a run; return their paths.

    Each file is written beside its final name and then moved over it, so a
    reader (the web app's download) never sees half a file.
    """
    paths = export_paths(client_root, spec.key, int(output["run_id"]))
    paths["folder"].mkdir(parents=True, exist_ok=True)

    def replace(path: Path, write: Any) -> None:
        partial = path.with_name(path.name + ".part")
        write(partial)
        partial.replace(path)

    def write_csv(path: Path) -> None:
        header = columns(spec)
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            for record in output["records"]:
                row = {**record["data"], **{name: record.get(name) for name in FIXED_COLUMNS}}
                writer.writerow([_cell(row.get(name)) for name in header])

    replace(paths["json"], lambda p: p.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"))
    replace(paths["markdown"], lambda p: p.write_text(markdown(spec, output), encoding="utf-8"))
    replace(paths["csv"], write_csv)
    return paths
