"""Model prices, failing closed: a model with no known price is not run where money is counted.

One lookup, `price_for(spec)`, reads three sources, first match wins:

1. `MARKETING_MODEL_PRICES`, a JSON object in the environment, so a model can
   be swapped and priced with no code change:
   `{"openrouter:openai/gpt-x": {"input": 1.25, "output": 10.0}}` (USD per
   million tokens; `cache_read` is optional). It is read at every lookup.
2. `PRICES` below, for models priced in code that are not Anthropic models.
   It is empty on purpose: OpenRouter prices change and were not known when
   this was written, and a price written from memory would make a wrong
   budget look right.
3. `marketing.core.tracker.PRICES`, the Anthropic table the three older agents
   already use (not copied here, so there is one place to update it).

`require_price(spec)` raises for any spec without a price; the goal runner
calls it for every model at the start of a run.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv below)
from marketing.core.tracker import PRICES as ANTHROPIC_PRICES
from marketing.core.tracker import _price_for as anthropic_price_for
from marketing.providers.llm import ModelSpec, parse_spec

PRICE_ENV = "MARKETING_MODEL_PRICES"
PRICE_ENV_EXAMPLE = '{"openrouter:openai/gpt-x": {"input": 1.25, "output": 10.0}}'


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens. `cache_read` None means: charge cached input at the input price."""

    input: float
    output: float
    cache_read: float | None = None


class PriceError(ValueError):
    """A model has no price, or MARKETING_MODEL_PRICES is not valid."""


# Canonical spec ("openrouter:vendor/model") -> price. See the module docstring
# for why it is empty; add an entry only from the provider's current price page.
PRICES: dict[str, ModelPrice] = {}


def _number(value: object, where: str) -> float:
    # bool is an int subclass; "true" is not a price.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PriceError(f"{PRICE_ENV}: {where} must be a number, not {value!r}. "
                         f"Expected shape: {PRICE_ENV_EXAMPLE}")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise PriceError(f"{PRICE_ENV}: {where} must be a finite number >= 0, not {value!r}.")
    return number


def env_prices() -> dict[str, ModelPrice]:
    """The prices in MARKETING_MODEL_PRICES, keyed by canonical spec. Raises PriceError if malformed."""
    text = (os.getenv("MARKETING_MODEL_PRICES") or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PriceError(f"{PRICE_ENV} is not valid JSON ({exc.msg} at character {exc.pos}). "
                         f"Expected shape: {PRICE_ENV_EXAMPLE}") from None
    if not isinstance(data, dict):
        raise PriceError(f"{PRICE_ENV} must be a JSON object of spec -> price. "
                         f"Expected shape: {PRICE_ENV_EXAMPLE}")
    prices: dict[str, ModelPrice] = {}
    for key, entry in data.items():
        try:
            spec = parse_spec(key)
        except ValueError as exc:
            raise PriceError(f"{PRICE_ENV}: {key!r} is not a model spec: {exc}") from None
        if not isinstance(entry, dict):
            raise PriceError(f"{PRICE_ENV}: the price of {key!r} must be an object such as "
                             f'{{"input": 1.25, "output": 10.0}}, not {entry!r}.')
        unknown = set(entry) - {"input", "output", "cache_read"}
        if unknown:
            raise PriceError(f"{PRICE_ENV}: the price of {key!r} has unknown fields "
                             f"{sorted(unknown)}; allowed: input, output, cache_read.")
        if "input" not in entry or "output" not in entry:
            raise PriceError(f"{PRICE_ENV}: the price of {key!r} needs both 'input' and 'output' "
                             "(USD per million tokens).")
        cache_read = entry.get("cache_read")
        prices[spec.spec] = ModelPrice(
            input=_number(entry["input"], f"{key}.input"),
            output=_number(entry["output"], f"{key}.output"),
            cache_read=None if cache_read is None else _number(cache_read, f"{key}.cache_read"),
        )
    return prices


def price_for(spec: ModelSpec | str) -> ModelPrice | None:
    """The price of `spec`, or None when no source knows it."""
    parsed = parse_spec(spec) if isinstance(spec, str) else spec
    from_env = env_prices().get(parsed.spec)
    if from_env is not None:
        return from_env
    if parsed.spec in PRICES:
        return PRICES[parsed.spec]
    if parsed.provider == "anthropic":
        # The tracker's own matching, so a dated id ("claude-sonnet-5-5-2026...")
        # is priced the same here as in the older agents' cost summary.
        found = ANTHROPIC_PRICES.get(parsed.model) or anthropic_price_for(parsed.model)
        if found is not None:
            p_in, p_out, p_read = found
            return ModelPrice(input=p_in, output=p_out, cache_read=p_read)
    return None


def missing_price_message(spec: ModelSpec) -> str:
    return (f"No price is known for model {spec.spec!r}, so its cost could not be counted "
            f"against the budget. Add it to {PRICE_ENV} in .env, for example "
            f'{PRICE_ENV}={{"{spec.spec}": {{"input": 1.25, "output": 10.0}}}} '
            "(USD per million input and output tokens, from the provider's price page).")


def require_price(spec: ModelSpec | str) -> ModelPrice:
    """The price of `spec`; raises PriceError for ANY spec without one (goal runs fail closed)."""
    parsed = parse_spec(spec) if isinstance(spec, str) else spec
    price = price_for(parsed)
    if price is None:
        raise PriceError(missing_price_message(parsed))
    return price
