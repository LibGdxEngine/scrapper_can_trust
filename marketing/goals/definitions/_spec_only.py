"""Helpers shared by the spec-only goal definitions (M14).

The file name starts with "_" so discovery skips it. Every function here is a
plain module-level function, as the spec hash requires of any callable a spec
holds.
"""

import hashlib
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from marketing.core.text import normalise_name, slug


def short_hash(text: str) -> str:
    """Six hex digits of the sha1 of the normalised text.

    Arabic text has no ASCII slug (core/text.slug falls back), so this is what
    keeps two Arabic titles on one record key apart.
    """
    return hashlib.sha1(normalise_name(text).encode("utf-8")).hexdigest()[:6]


def readable_key(label: str, text: str, fallback: str) -> str:
    """`<label>-<ascii slug of text>-<6 hex>`: readable, safe in a path, unique per text."""
    return f"{label}-{slug(text, fallback, max_length=40)}-{short_hash(text)}"


def text_of(data: Mapping[str, Any], name: str) -> str:
    return str(data.get(name) or "")


def wants_delivery(run_inputs: BaseModel) -> bool:
    """True when the owner asked for the send or publish phase (the `deliver` input)."""
    return bool(getattr(run_inputs, "deliver", False))
