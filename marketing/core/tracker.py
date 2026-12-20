"""Live step logging and per-model cost tracking for LangChain/LangGraph runs.

Pass an instance in the run config: {"callbacks": [tracker]}. Callbacks in the
config propagate to deepagents subagents, so their steps and costs are counted too.
"""

import math
import os
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

# USD per 1M tokens: (input, output, cache_read). Anthropic first-party rates.
# Cache writes: 1.25x input for the 5-minute TTL, 2x input for the 1-hour TTL.
# Check https://platform.claude.com/docs/en/about-claude/pricing if prices change.
PRICES = {
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 0.20),  # cache_read assumed 10% of input
    "claude-haiku-5-5": (0.10, 0.50, 0.01),  # cache_read assumed 10% of input
}

MAX_PREVIEW = 160

# Tavily bills in credits. search: 1 (basic) or 2 (advanced); extract: 1 (basic)
# or 2 (advanced) per 5 URLs. Pay-as-you-go price per credit; check
# https://docs.tavily.com/documentation/api-credits if it changes.
TAVILY_USD_PER_CREDIT = float(os.getenv("TAVILY_USD_PER_CREDIT", "0.008"))
WEB_TOOLS = {"tavily_search", "tavily_extract"}


def tavily_credits(name: str, inputs: dict) -> int:
    """Estimated Tavily credits for one successful call."""
    if name == "tavily_search":
        return 2 if inputs.get("search_depth") == "advanced" else 1
    depth = inputs.get("extract_depth") or os.getenv("TAVILY_EXTRACT_DEPTH", "advanced")
    urls = inputs.get("urls") or []
    batches = max(1, math.ceil(len(urls if isinstance(urls, list) else [urls]) / 5))
    return batches * (2 if depth == "advanced" else 1)


def _is_error_output(content) -> bool:
    """langchain_tavily returns {"error": ...} instead of raising."""
    if isinstance(content, dict):
        return "error" in content
    text = str(content).lstrip()
    return text.startswith(("{'error'", '{"error"'))


def _short(value: Any, limit: int = MAX_PREVIEW) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _price_for(model: str):
    if model in PRICES:
        return PRICES[model]
    # Match dated or prefixed ids like "anthropic.claude-sonnet-5-5".
    for key in sorted(PRICES, key=len, reverse=True):
        if key in model:
            return PRICES[key]
    return None


def _requested_spec(metadata: dict | None) -> str | None:
    """The model spec a call asked for, from its callback metadata, or None.

    What this relies on (langchain-core 1.8.5, BaseChatModel): before each call
    it merges the model's `_get_ls_params()` into the metadata handed to
    `on_chat_model_start`. ChatAnthropic sets ls_provider "anthropic" and
    ChatOpenRouter "openrouter", each with ls_model_name = the model it was
    built with (or a per-call override). That is the model that was asked for,
    which can differ from the name in the response (OpenRouter may answer with
    a routed or dated id).
    """
    metadata = metadata or {}
    provider = metadata.get("ls_provider")
    name = metadata.get("ls_model_name")
    if provider in ("anthropic", "openrouter") and isinstance(name, str) and name:
        return f"{provider}:{name}"
    return None


def _reported_cost(response_metadata: dict) -> float | None:
    """The cost the provider reported for a call (OpenRouter: response_metadata["cost"], USD)."""
    value = response_metadata.get("cost")
    if isinstance(value, bool) or value is None:
        return None
    try:
        cost = float(value)
    except (TypeError, ValueError):
        return None
    return cost if math.isfinite(cost) and cost >= 0 else None


@dataclass(frozen=True)
class CallCost:
    """One model call as priced. `priced` False means no price at all, not $0.

    source: "reported" (the provider's own figure), "requested" (the price of
    the spec the call asked for), "response" (the price of the name in the
    response, the older agents' rule) or "none".
    """

    agent: str
    model: str
    requested: str | None
    cost_usd: float
    priced: bool
    source: str


class Reservation:
    """Money set aside for a call that has not returned yet. See RunTracker.reserve."""

    def __init__(self, tracker: RunTracker, usd: float, kind: str, name: str) -> None:
        self._tracker = tracker
        self.usd = usd
        self.kind = kind
        self.name = name
        self.open = True

    def settle(self, actual_usd: float) -> bool:
        """Replace the reservation by the real cost, which is added to the total.

        For costs the tracker does not see by itself (a paid tool call, an
        image). A model call's cost is recorded by the callback; end its
        reservation with release(), or it is counted twice. Idempotent:
        returns False if the reservation was already settled or released.
        """
        return self._tracker._close_reservation(self, actual_usd)

    def release(self) -> bool:
        """Give the reserved money back without adding a cost. Idempotent."""
        return self._tracker._close_reservation(self, None)


class RunTracker(BaseCallbackHandler):
    """Prints each step as it happens and totals tokens and cost per model."""

    run_inline = True  # keep log lines in order

    def __init__(self, tavily_usd_per_credit: float | None = None) -> None:
        """tavily_usd_per_credit: None = TAVILY_USD_PER_CREDIT; 0 = do not price
        Tavily (tests serve most calls from a disk cache, which costs nothing)."""
        self.tavily_usd_per_credit = (TAVILY_USD_PER_CREDIT if tavily_usd_per_credit is None
                                      else tavily_usd_per_credit)
        self.tavily_credits = 0
        self.tool_calls: Counter[str] = Counter()
        self.tool_failures: Counter[str] = Counter()
        self.web_failure_streak = 0  # web tool failures in a row, across all agents
        self.last_web_error = ""
        self._tool_call: dict[Any, tuple[str, dict]] = {}
        self._lock = threading.Lock()
        self._agent_by_run: dict[Any, str] = {}
        self._tool_start: dict[Any, float] = {}
        self.started = time.time()
        self.step = 0
        self.usage = defaultdict(
            lambda: {"calls": 0, "input": 0, "output": 0, "cache_read": 0,
                     "cache_write_5m": 0, "cache_write_1h": 0, "cost": 0.0}
        )
        self.unpriced: set[str] = set()
        self._requested_by_run: dict[Any, str | None] = {}
        self.calls: list[CallCost] = []  # every priced (or unpriced) model call, in order
        self.unpriced_calls = 0  # calls with no price from any source (a goal run stops on these)
        self.other_costs: dict[tuple[str, str], float] = defaultdict(float)  # (kind, name) -> USD
        self._reserved = 0.0

    # ---- helpers ---------------------------------------------------------

    @staticmethod
    def _agent(metadata: dict | None) -> str:
        metadata = metadata or {}
        name = metadata.get("lc_agent_name")
        if name:
            return name
        ns = metadata.get("langgraph_checkpoint_ns") or ""
        return "subagent" if "tools:" in ns else "main"

    def _log(self, agent: str, text: str) -> None:
        with self._lock:
            self.step += 1
            elapsed = time.time() - self.started
            print(f"[{elapsed:6.1f}s] #{self.step:<3} [{agent}] {text}", flush=True)

    # ---- model calls -----------------------------------------------------

    def on_chat_model_start(self, serialized, messages, *, run_id, metadata=None, **kwargs):
        agent = self._agent(metadata)
        self._agent_by_run[run_id] = agent
        self._requested_by_run[run_id] = _requested_spec(metadata)
        self._log(agent, "thinking...")

    def on_llm_end(self, response: LLMResult, *, run_id, **kwargs):
        agent = self._agent_by_run.pop(run_id, "?")
        requested = self._requested_by_run.pop(run_id, None)
        # ChatOpenRouter's non-streaming path puts the model name here, not on the message.
        output_model = (response.llm_output or {}).get("model_name")
        for gens in response.generations:
            for gen in gens:
                msg = getattr(gen, "message", None)
                if msg is None:
                    continue
                self._record_usage(agent, msg, requested=requested, output_model=output_model)
                text = msg.text if isinstance(msg.text, str) else ""
                if text.strip():
                    self._log(agent, f"says: {_short(text)}")
                for call in getattr(msg, "tool_calls", None) or []:
                    self._log(agent, f"wants tool {call['name']}({_short(call['args'], 120)})")

    def _record_usage(self, agent: str, msg, *, requested: str | None = None,
                      output_model: str | None = None) -> None:
        usage = getattr(msg, "usage_metadata", None)
        reported = _reported_cost(msg.response_metadata or {})
        model = ((msg.response_metadata or {}).get("model_name") or output_model
                 or (requested.split(":", 1)[1] if requested else None) or "unknown")
        if not usage and reported is None:
            # The provider said nothing about tokens or cost, so this call
            # cannot be priced from any source. It is recorded as unpriced,
            # not skipped: a goal run stops on unpriced_calls, and a call that
            # left no trace at all would have passed as free. The token table
            # and the total are not touched (there is nothing to add), so the
            # older agents' sums are what they were.
            with self._lock:
                self.unpriced.add(requested or model)
                self.calls.append(CallCost(agent=agent, model=model, requested=requested, cost_usd=0.0,
                                           priced=False, source="none"))
                self.unpriced_calls += 1
            return
        usage = usage or {}
        details = usage.get("input_token_details") or {}
        cache_read = details.get("cache_read") or 0
        write_1h = details.get("ephemeral_1h_input_tokens") or 0
        write_5m = details.get("ephemeral_5m_input_tokens") or 0
        if not (write_1h or write_5m):
            write_5m = details.get("cache_creation") or 0
        # LangChain's input_tokens already includes cached tokens; split them out.
        uncached = max(usage.get("input_tokens", 0) - cache_read - write_5m - write_1h, 0)
        output = usage.get("output_tokens", 0)

        # Order: the provider's reported cost, else the price of the spec the
        # call asked for, else the price of the name in the response (the
        # only rule the older agents had; kept so their totals do not change).
        price = None
        source = "none"
        requested_price = self._requested_price(requested)
        if reported is not None:
            source = "reported"
        elif requested_price is not None:
            price, source = requested_price, "requested"
        elif (found := _price_for(model)) is not None:
            price, source = found, "response"
        cost = reported if reported is not None else 0.0
        if price:
            p_in, p_out, p_read = price
            cost = (uncached * p_in + output * p_out + cache_read * p_read
                    + write_5m * p_in * 1.25 + write_1h * p_in * 2.0) / 1_000_000
        if source == "none":
            self.unpriced.add(requested or model)

        with self._lock:
            u = self.usage[model]
            u["calls"] += 1
            u["input"] += uncached
            u["output"] += output
            u["cache_read"] += cache_read
            u["cache_write_5m"] += write_5m
            u["cache_write_1h"] += write_1h
            u["cost"] += cost
            self.calls.append(CallCost(agent=agent, model=model, requested=requested, cost_usd=cost,
                                       priced=source != "none", source=source))
            if source == "none":
                self.unpriced_calls += 1

        self._log(agent, f"{model}: in={uncached} cache_read={cache_read} "
                         f"cache_write={write_5m + write_1h} out={output} -> ${cost:.4f}")

    @staticmethod
    def _requested_price(requested: str | None) -> tuple[float, float, float] | None:
        """(input, output, cache_read) USD per 1M tokens of the requested spec, or None."""
        if not requested:
            return None
        # Imported here: providers.prices imports this module for PRICES.
        from marketing.providers.prices import price_for

        try:
            price = price_for(requested)
        except ValueError:  # a spec this project would not build, e.g. openrouter:anthropic/...
            return None
        if price is None:
            return None
        cache_read = price.input if price.cache_read is None else price.cache_read
        return (price.input, price.output, cache_read)

    def on_llm_error(self, error, *, run_id, **kwargs):
        agent = self._agent_by_run.pop(run_id, "?")
        self._requested_by_run.pop(run_id, None)
        self._log(agent, f"MODEL ERROR: {_short(error)}")

    # ---- tool calls ------------------------------------------------------

    def on_tool_start(self, serialized, input_str, *, run_id, metadata=None, inputs=None, **kwargs):
        agent = self._agent(metadata)
        self._agent_by_run[run_id] = agent
        self._tool_start[run_id] = time.time()
        name = (serialized or {}).get("name") or kwargs.get("name") or "tool"
        self._tool_call[run_id] = (name, inputs if isinstance(inputs, dict) else {})
        args = inputs if inputs is not None else input_str
        if name == "task" and isinstance(inputs, dict):
            self._log(agent, f"delegating to {inputs.get('subagent_type')}: "
                             f"{_short(inputs.get('description', ''), 120)}")
        else:
            self._log(agent, f"running {name}({_short(args, 120)})")

    def on_tool_end(self, output, *, run_id, **kwargs):
        agent = self._agent_by_run.pop(run_id, "?")
        took = time.time() - self._tool_start.pop(run_id, time.time())
        content = getattr(output, "content", output)
        name, inputs = self._tool_call.pop(run_id, ("tool", {}))
        if _is_error_output(content):
            self._record_failure(name, content)
        else:
            self._record_success(name, inputs)
        self._log(agent, f"tool done in {took:.1f}s: {_short(content, 120)}")

    def on_tool_error(self, error, *, run_id, **kwargs):
        agent = self._agent_by_run.pop(run_id, "?")
        self._tool_start.pop(run_id, None)
        # GraphInterrupt (ask_human) surfaces here; it is a pause, not a failure.
        name, _ = self._tool_call.pop(run_id, ("tool", {}))
        if type(error).__name__ == "GraphInterrupt":
            self._log(agent, "paused: waiting for human")
        else:
            self._record_failure(name, error)
            self._log(agent, f"TOOL ERROR: {_short(error)}")

    def _record_success(self, name: str, inputs: dict) -> None:
        with self._lock:
            self.tool_calls[name] += 1
            if name in WEB_TOOLS:
                self.web_failure_streak = 0
                self.tavily_credits += tavily_credits(name, inputs)

    def _record_failure(self, name: str, error) -> None:
        with self._lock:
            self.tool_calls[name] += 1
            self.tool_failures[name] += 1
            if name in WEB_TOOLS:
                self.web_failure_streak += 1
                self.last_web_error = _short(error, 200)

    # ---- summary ---------------------------------------------------------

    def model_cost(self) -> float:
        with self._lock:
            return sum(u["cost"] for u in self.usage.values())

    def tavily_cost(self) -> float:
        return self.tavily_credits * self.tavily_usd_per_credit

    def other_cost(self) -> float:
        """Costs added with add_cost (treg calls, images), in USD."""
        with self._lock:
            return sum(self.other_costs.values())

    def total_cost(self) -> float:
        """Estimated spend so far, models plus Tavily plus add_cost, in USD (the budget checks this)."""
        return self.model_cost() + self.tavily_cost() + self.other_cost()

    # ---- costs outside model calls, and reservations -----------------------

    def add_cost(self, usd: float, *, kind: str, name: str) -> None:
        """Add a cost that is not a model call (a treg call, an image) to the total. Thread-safe."""
        usd = float(usd)
        if not math.isfinite(usd) or usd < 0:
            raise ValueError(f"a cost must be a finite number >= 0, not {usd!r}")
        with self._lock:
            self.other_costs[(kind, name)] += usd

    def reserve(self, usd: float, *, kind: str = "model", name: str = "") -> Reservation:
        """Set `usd` aside for a call about to be made. It does not change total_cost().

        A budget rule compares committed_usd() (spent plus reserved) with the
        budget before a call, so two calls in flight at once cannot both pass
        on the same remaining money. The caller ends every reservation with
        settle() or release().
        """
        usd = float(usd)
        if not math.isfinite(usd) or usd < 0:
            raise ValueError(f"a reservation must be a finite number >= 0, not {usd!r}")
        with self._lock:
            self._reserved += usd
        return Reservation(self, usd, kind, name)

    def _close_reservation(self, reservation: Reservation, actual_usd: float | None) -> bool:
        if actual_usd is not None:
            actual_usd = float(actual_usd)
            if not math.isfinite(actual_usd) or actual_usd < 0:
                raise ValueError(f"a cost must be a finite number >= 0, not {actual_usd!r}")
        with self._lock:
            if not reservation.open:
                return False
            reservation.open = False
            self._reserved = max(self._reserved - reservation.usd, 0.0)
            if actual_usd is not None:
                self.other_costs[(reservation.kind, reservation.name)] += actual_usd
        return True

    def reserved_usd(self) -> float:
        """Money set aside by open reservations."""
        with self._lock:
            return self._reserved

    def spent_usd(self) -> float:
        """Same as total_cost()."""
        return self.total_cost()

    def committed_usd(self) -> float:
        """Spent plus reserved: what a budget rule compares with the budget."""
        return self.total_cost() + self.reserved_usd()

    def failure_lines(self) -> list[str]:
        """One line per tool that failed during the request, e.g. for the summary."""
        return [f"{name}: failed {self.tool_failures[name]} of {self.tool_calls[name]} calls"
                for name in sorted(self.tool_failures)]

    def summary(self) -> str:
        lines = ["", "=" * 78, f"Run cost summary  ({time.time() - self.started:.0f}s, {self.step} steps)",
                 "-" * 78,
                 f"{'model':<22}{'calls':>6}{'input':>10}{'c_read':>10}{'c_write':>10}{'output':>10}{'cost $':>10}"]
        total = 0.0
        for model, u in sorted(self.usage.items()):
            total += u["cost"]
            lines.append(
                f"{model:<22}{u['calls']:>6}{u['input']:>10}{u['cache_read']:>10}"
                f"{u['cache_write_5m'] + u['cache_write_1h']:>10}{u['output']:>10}{u['cost']:>10.4f}"
            )
        tavily = self.tavily_cost()
        lines.append(f"{'tavily (' + str(self.tavily_credits) + ' credits)':<68}{tavily:>10.4f}")
        other = self.other_cost()
        if other:
            lines.append(f"{'other (treg, images)':<68}{other:>10.4f}")
        lines.append("-" * 78)
        lines.append(f"{'TOTAL':<68}{total + tavily + other:>10.4f}")
        if self.unpriced:
            lines.append(f"No price for: {', '.join(sorted(self.unpriced))} (counted as $0; add to PRICES)")
        lines.append("Estimates: models from token counts at list prices, Tavily from credits "
                     f"at ${self.tavily_usd_per_credit}/credit. Browser time not included.")
        if failures := self.failure_lines():
            lines.append("TOOL PROBLEMS (results may be thinner): " + "; ".join(failures))
        lines.append("=" * 78)
        return "\n".join(lines)
