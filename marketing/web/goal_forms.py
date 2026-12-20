"""The goal start form, generated from a goal's input model, and what the goal pages render.

A goal's inputs are a pydantic model (GoalSpec.inputs); it is also the web
form. The form is read from `model_json_schema(mode="validation")`, which
lists exactly the fields a caller gives: computed fields (content_plan's
`posts_needed`) are serialization-only and are not in it, so they never
become form fields. Validation is not repeated here: the posted values go
to `GoalRunner.start`, which validates them with the model and words every
refusal as a sentence for the owner.

Display helpers: `ltr` wraps the URLs, e-mail addresses and numbers inside
a text in `<bdi dir="ltr">`, so in a right-to-left container (an Arabic
profile) an address or a phone number keeps its own order instead of being
reordered by the surrounding text. It escapes everything else, and it is
the only place goal pages build markup from data.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from markupsafe import Markup, escape
from pydantic import BaseModel

from marketing.core.text import language_code

MAX_VALUE = 5000         # characters kept of one posted value; the model has its own, smaller limits
MAX_LIST = 200           # entries kept of one posted list
TEXTAREA_FROM = 300      # a text field allowing more characters than this is a textarea
RTL_LANGUAGES = frozenset({"ar", "fa", "he", "ur", "ps", "sd", "ug", "yi", "ckb", "dv"})

# A URL, an e-mail address, or a number (a phone number with its spaces,
# brackets and dashes counts as one): what must keep left-to-right order.
_LTR_TOKEN = re.compile(
    r"https?://[^\s<>\"']+"
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|\+?\d(?:[\d ().,/-]*\d)?",
)


@dataclass(frozen=True)
class FormField:
    """One input of a goal, as the start form shows it.

    kind: text, textarea, date, integer, number, checkbox, select (one
    choice), multi (several choices) or list (free values, one per line).
    """
    name: str
    title: str
    description: str
    kind: str
    required: bool
    default: Any = None
    minimum: float | None = None
    maximum: float | None = None
    max_length: int | None = None
    choices: tuple[str, ...] = ()


def _resolve(schema: Mapping[str, Any], prop: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """The property with `$ref` followed and `X | None` unwrapped; and whether None is allowed."""
    nullable = False
    options = prop.get("anyOf")
    if isinstance(options, list):
        rest = [option for option in options if option.get("type") != "null"]
        nullable = len(rest) < len(options)
        if len(rest) == 1:
            prop = {**prop, **rest[0]}
    ref = prop.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        prop = {**schema.get("$defs", {}).get(ref.rsplit("/", 1)[1], {}), **prop}
    return dict(prop), nullable


def _choices(prop: Mapping[str, Any]) -> tuple[str, ...]:
    values = prop.get("enum")
    return tuple(str(value) for value in values) if isinstance(values, list) else ()


def form_fields(model: type[BaseModel]) -> list[FormField]:
    """The form of a goal's input model, one field per property, in the model's order."""
    schema = model.model_json_schema(mode="validation")
    required = set(schema.get("required", []))
    fields = []
    for name, raw in schema.get("properties", {}).items():
        prop, _nullable = _resolve(schema, raw)
        kind, choices = "text", _choices(prop)
        kind_of = prop.get("type")
        minimum = prop.get("minimum", prop.get("exclusiveMinimum"))
        maximum = prop.get("maximum", prop.get("exclusiveMaximum"))
        if choices:
            kind = "select"
        elif kind_of == "boolean":
            kind = "checkbox"
        elif kind_of in ("integer", "number"):
            kind = str(kind_of)
        elif kind_of == "array":
            items, _ = _resolve(schema, prop.get("items", {}))
            choices = _choices(items)
            kind = "multi" if choices else "list"
            minimum, maximum = prop.get("minItems"), prop.get("maxItems")
        elif prop.get("format") == "date":
            kind = "date"
        elif int(prop.get("maxLength", 0) or 0) > TEXTAREA_FROM:
            kind = "textarea"
        fields.append(FormField(
            name=name, title=str(prop.get("title") or name.replace("_", " ").capitalize()),
            description=str(prop.get("description") or ""), kind=kind, required=name in required,
            default=prop.get("default"), minimum=minimum, maximum=maximum,
            max_length=prop.get("maxLength"), choices=choices))
    return fields


def initial_values(fields: list[FormField]) -> dict[str, Any]:
    """What the empty form shows: each field's default (None and [] as empty)."""
    values: dict[str, Any] = {}
    for field in fields:
        default = field.default
        if field.kind in ("multi", "list"):
            values[field.name] = [str(v) for v in default] if isinstance(default, list) else []
        elif field.kind == "checkbox":
            values[field.name] = bool(default)
        else:
            values[field.name] = "" if default is None else str(default)
    return values


def _split(raw: str) -> list[str]:
    return [part.strip() for part in re.split(r"[\n,]", raw) if part.strip()][:MAX_LIST]


def parse_form(fields: list[FormField], form: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The posted form as (inputs for GoalRunner.start, values to show again in the form).

    Values stay strings for the model to validate ("10" -> 10). An empty
    optional field is left out, so the model's default applies; an empty
    required field is left out too, and the model says it is required. A
    checkbox that is not ticked is False (browsers send nothing for it).
    `form` is a Starlette FormData (`get`, `getlist`).
    """
    inputs: dict[str, Any] = {}
    shown: dict[str, Any] = {}
    for field in fields:
        if field.kind == "checkbox":
            ticked = str(form.get(field.name, "")) in ("on", "true", "1", "yes")
            inputs[field.name] = shown[field.name] = ticked
            continue
        if field.kind in ("multi", "list"):
            if field.kind == "multi":
                values = [str(v)[:MAX_VALUE] for v in form.getlist(field.name)][:MAX_LIST]
            else:
                values = _split(str(form.get(field.name, ""))[:MAX_VALUE * 4])
            shown[field.name] = values
            if values or field.required:
                inputs[field.name] = values
            continue
        raw = str(form.get(field.name, "")).strip()[:MAX_VALUE]
        shown[field.name] = raw
        if raw:
            inputs[field.name] = raw
    return inputs, shown


# ---- display ----------------------------------------------------------------------------------


def direction(language: str) -> str:
    """"rtl" for a right-to-left language code (or name), else "ltr"."""
    return "rtl" if language_code(language or "") in RTL_LANGUAGES else "ltr"


def ltr(value: Any) -> Markup:
    """The text, escaped, with every URL, e-mail address and number inside `<bdi dir="ltr">`."""
    text = value if isinstance(value, str) else cell(value)
    out: list[str] = []
    last = 0
    for match in _LTR_TOKEN.finditer(text):
        out.append(str(escape(text[last:match.start()])))
        out.append(f'<bdi dir="ltr">{escape(match.group(0))}</bdi>')
        last = match.end()
    out.append(str(escape(text[last:])))
    return Markup("".join(out))


def cell(value: Any) -> str:
    """One value of a record as plain text: lists joined with "; ", objects as "key: value"."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return "; ".join(cell(entry) for entry in value)
    if isinstance(value, dict):
        return ", ".join(f"{key}: {cell(entry)}" for key, entry in value.items())
    return str(value)


def is_web_url(value: Any) -> bool:
    """Only http(s) addresses become links: a scraped `javascript:` URL must stay text."""
    return isinstance(value, str) and re.match(r"https?://", value, re.IGNORECASE) is not None


def args_text(args: Any) -> str:
    """A step's arguments (already scrubbed and truncated by the runner) as one JSON line."""
    if args is None:
        return ""
    return json.dumps(args, ensure_ascii=False, default=str)
