"""The goal start form, generated from a goal's input model.

A goal's inputs are a pydantic model (GoalSpec.inputs); it is also the web
form. The form is read from `model_json_schema(mode="validation")`, which
lists exactly the fields a caller gives: computed fields (content_plan's
`posts_needed`) are serialization-only and are not in it, so they never
become form fields. Validation is not repeated here: the posted values go
to `GoalRunner.start`, which validates them with the model and words every
refusal as a sentence for the owner.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from marketing.core.text import language_code

MAX_VALUE = 5000         # characters kept of one posted value; the model has its own, smaller limits
MAX_LIST = 200           # entries kept of one posted list
TEXTAREA_FROM = 300      # a text field allowing more characters than this is a textarea
RTL_LANGUAGES = frozenset({"ar", "fa", "he", "ur", "ps", "sd", "ug", "yi", "ckb", "dv"})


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


def _resolve(schema: Mapping[str, Any], prop: Mapping[str, Any]) -> dict[str, Any]:
    """The property with `$ref` followed and `X | None` unwrapped."""
    options = prop.get("anyOf")
    if isinstance(options, list):
        rest = [option for option in options if option.get("type") != "null"]
        if len(rest) == 1:
            prop = {**prop, **rest[0]}
    ref = prop.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        prop = {**schema.get("$defs", {}).get(ref.rsplit("/", 1)[1], {}), **prop}
    return dict(prop)


def _choices(prop: Mapping[str, Any]) -> tuple[str, ...]:
    values = prop.get("enum")
    return tuple(str(value) for value in values) if isinstance(values, list) else ()


def form_fields(model: type[BaseModel]) -> list[FormField]:
    """The form of a goal's input model, one field per property, in the model's order."""
    schema = model.model_json_schema(mode="validation")
    required = set(schema.get("required", []))
    fields = []
    for name, raw in schema.get("properties", {}).items():
        prop = _resolve(schema, raw)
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
            choices = _choices(_resolve(schema, prop.get("items", {})))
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


def read_inputs(fields: list[FormField], given: Mapping[str, Any]) -> dict[str, Any]:
    """The posted values as inputs for GoalRunner.start.

    `given` is JSON from the browser: only the form's own fields are read,
    cut to size, and text stays text for the model to validate ("10" -> 10).
    An empty optional field is left out, so the model's default applies; an
    empty required field is left out too, and the model says it is required.
    A checkbox that is missing is False. A `list` value may be a list or one
    text with an entry per line or comma.
    """
    inputs: dict[str, Any] = {}
    for field in fields:
        value = given.get(field.name)
        if field.kind == "checkbox":
            inputs[field.name] = value is True or str(value).lower() in ("on", "true", "1", "yes")
        elif field.kind in ("multi", "list"):
            if isinstance(value, list):
                values = [str(v).strip()[:MAX_VALUE] for v in value if str(v).strip()][:MAX_LIST]
            else:
                values = _split(str(value or "")[:MAX_VALUE * 4])
            if values or field.required:
                inputs[field.name] = values
        else:
            text = "" if value is None else str(value).strip()[:MAX_VALUE]
            if text:
                inputs[field.name] = text
    return inputs


def direction(language: str) -> str:
    """"rtl" for a right-to-left language code (or name), else "ltr"."""
    return "rtl" if language_code(language or "") in RTL_LANGUAGES else "ltr"
