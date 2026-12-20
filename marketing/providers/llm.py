"""Chat models by spec: `provider:model`, so a model or provider is swapped in configuration.

Accepted forms:
- `anthropic:<id>` or a bare `claude-...` id: `ChatAnthropic` (langchain-anthropic),
  built exactly as `make_model` always built it (`max_retries=6`).
- `openrouter:<vendor>/<model>`: `ChatOpenRouter` (langchain-openrouter), for
  every model that is not an Anthropic model. It must have a price
  (`providers/prices.py`), or it is refused at build time: its spend could not
  be counted against a budget otherwise.

`openrouter:anthropic/...` is refused: Anthropic models go to Anthropic
directly, where the price table, prompt caching and the cost math are known.

Goals name a role, never a model. A role resolves from the environment at call
time (not at import), so changing `GOAL_MODEL` and starting a new run switches
the model, and the provider, with no code change. To add a provider: a branch
in `parse_spec` and in `build_model`, its prices in `prices.py`, and a test.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_openrouter import ChatOpenRouter

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv below)

PROVIDERS = ("anthropic", "openrouter")
ROLES = ("default", "fast", "writer")
DEFAULT_GOAL_MODEL = "anthropic:claude-sonnet-5-5"
DEFAULT_GOAL_MODEL_FAST = "anthropic:claude-haiku-5-5"
DEFAULT_GOAL_MAX_TOKENS = 4096

ACCEPTED_FORMS = ("'anthropic:<model id>' (e.g. anthropic:claude-sonnet-5-5), "
                  "a bare 'claude-...' id (e.g. claude-sonnet-5-5), "
                  "or 'openrouter:<vendor>/<model>' (e.g. openrouter:openai/gpt-x)")


class ModelSpecError(ValueError):
    """A model spec that is not one of the accepted forms."""


@dataclass(frozen=True)
class ModelSpec:
    """A parsed model spec. `spec` is the canonical text, e.g. "anthropic:claude-sonnet-5-5"."""

    provider: str
    model: str
    spec: str


def parse_spec(text: str) -> ModelSpec:
    """Parse `provider:model` or a bare `claude-*` id; raise ModelSpecError for anything else."""
    raw = (text or "").strip()
    if not raw:
        raise ModelSpecError(f"Empty model spec. Use {ACCEPTED_FORMS}.")
    if ":" not in raw:
        if raw.startswith("claude-"):
            return ModelSpec("anthropic", raw, f"anthropic:{raw}")
        raise ModelSpecError(f"Model spec {raw!r} names no provider. Use {ACCEPTED_FORMS}.")
    provider, model = (part.strip() for part in raw.split(":", 1))
    provider = provider.lower()
    if provider not in PROVIDERS:
        raise ModelSpecError(f"Unknown provider {provider!r} in model spec {raw!r}. Use {ACCEPTED_FORMS}.")
    if not model:
        raise ModelSpecError(f"Model spec {raw!r} has no model after the provider. Use {ACCEPTED_FORMS}.")
    if provider == "openrouter":
        vendor, _, name = model.partition("/")
        if not vendor or not name:
            raise ModelSpecError(f"OpenRouter model {model!r} must be '<vendor>/<model>'. "
                                 f"Use {ACCEPTED_FORMS}.")
        if vendor.lower() == "anthropic":
            raise ModelSpecError(f"{raw!r}: Anthropic models are used directly, not through OpenRouter. "
                                 f"Use 'anthropic:{name}' instead.")
    return ModelSpec(provider, model, f"{provider}:{model}")


def build_model(spec: ModelSpec | str, *, max_tokens: int | None = None) -> BaseChatModel:
    """The chat model for `spec`. An `openrouter:` spec without a price is refused (PriceError)."""
    parsed = parse_spec(spec) if isinstance(spec, str) else spec
    if parsed.provider == "anthropic":
        # The SDK retries connection errors, 429s and 5xx with backoff (default 2).
        # max_tokens is only passed when asked for, so the older agents get the
        # identical object they always got (ChatAnthropic picks its own default).
        if max_tokens is None:
            return ChatAnthropic(model=parsed.model, max_retries=6)  # type: ignore[call-arg]
        return ChatAnthropic(model=parsed.model, max_retries=6, max_tokens=max_tokens)  # type: ignore[call-arg]
    # Imported here: prices.py imports this module for parse_spec.
    from marketing.providers.prices import require_price

    require_price(parsed)
    # max_retries in langchain-openrouter 0.3.0 is not an attempt count: each
    # unit adds 150 s to the SDK's backoff window (chat_models.py,
    # `max_elapsed_time=self.max_retries * 150_000`). 2 (its default) allows
    # about 5 minutes of retrying, as long as ChatAnthropic's 6 attempts.
    return ChatOpenRouter(model=parsed.model, max_retries=2, max_tokens=max_tokens)


def _env_spec(value: str | None, default: str) -> str:
    return (value or "").strip() or default


def goal_env_name(goal_key: str) -> str:
    """The per-goal override variable: GOAL_MODEL__<KEY>, the key upper-cased, other characters as '_'."""
    return "GOAL_MODEL__" + re.sub(r"[^A-Z0-9]", "_", goal_key.strip().upper())


def resolve_role(role: str, goal_key: str | None = None) -> ModelSpec:
    """The model spec for a goal role, read from the environment now.

    GOAL_MODEL__<GOAL_KEY> (when set) is the model of that goal whatever role
    it asks for; otherwise GOAL_MODEL (default), GOAL_MODEL_FAST (fast) or
    GOAL_MODEL_WRITER (writer, defaulting to GOAL_MODEL's value).
    """
    if role not in ROLES:
        raise ValueError(f"Unknown model role {role!r}; roles are {', '.join(ROLES)}.")
    if goal_key:
        override = (os.environ.get(goal_env_name(goal_key)) or "").strip()
        if override:
            return parse_spec(override)
    default = _env_spec(os.getenv("GOAL_MODEL"), DEFAULT_GOAL_MODEL)
    if role == "fast":
        return parse_spec(_env_spec(os.getenv("GOAL_MODEL_FAST"), DEFAULT_GOAL_MODEL_FAST))
    if role == "writer":
        return parse_spec(_env_spec(os.getenv("GOAL_MODEL_WRITER"), default))
    return parse_spec(default)


def goal_max_tokens() -> int:
    """GOAL_MAX_TOKENS (default 4096): the output cap of every goal model, also its cost estimate."""
    text = (os.getenv("GOAL_MAX_TOKENS") or "").strip()
    if not text:
        return DEFAULT_GOAL_MAX_TOKENS
    try:
        value = int(text)
    except ValueError:
        raise ValueError(f"GOAL_MAX_TOKENS must be a whole number, not {text!r}.") from None
    if value <= 0:
        raise ValueError(f"GOAL_MAX_TOKENS must be above 0, not {value}.")
    return value


def goal_model(role: str, goal_key: str | None = None) -> BaseChatModel:
    """The chat model of a goal role, built with GOAL_MAX_TOKENS.

    Every goal model needs a price, Anthropic ones included (require_price):
    a goal run counts every call against its budget, so an unpriced model
    must stop it before it starts, not after it has spent.
    """
    from marketing.providers.prices import require_price

    spec = resolve_role(role, goal_key)
    require_price(spec)
    return build_model(spec, max_tokens=goal_max_tokens())
