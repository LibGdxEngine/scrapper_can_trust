"""The run ledger: one object per executing goal run that admits or refuses every paid call.

A goal run has a step limit and a budget, and neither may depend on the model
behaving (plan, section 3, "Limits"). Everything that costs money asks the
ledger first, under one lock, so two agents running in parallel cannot both
pass on the same remaining money:

- a model call counts one step and reserves an estimate of its cost;
- a paid tool call reserves its estimate (tools/metering.py).

A call the ledger refuses is never made. A refusal also raises a flag that
every agent of the run sees before its next model call, so the whole run
winds down and the runner decides what the flag means: `park_requested`
(ask the owner for more budget), `step_limit`, `stop_requested`, or a fatal
problem such as a model without a price.

There are two doors to the ledger, because deepagents makes model calls that
no user middleware wraps (its summarization calls the model from its own
`wrap_model_call`, outside ours):

1. the goal guard (goals/guard.py), a middleware on every agent, for the
   agent's own model calls and for its tool calls;
2. `GoalTracker.on_chat_model_start`, a callback, for every model call that
   did NOT come through the guard. LangChain fires this callback before the
   request is sent, and a handler with `raise_error = True` stops the call by
   raising (langchain_core/callbacks/manager.py: handle_event and
   _ahandle_event_for_handler re-raise for such a handler; BaseChatModel
   calls on_chat_model_start before _generate / _agenerate).

How the tracker knows a call came through the guard: the guard sets a
context variable to a fresh `Admission` around the model call it admitted.
The callback runs in the same context as the call: in a sync run
`handle_event` calls the handler directly in the calling thread, and in an
async run `_ahandle_event_for_handler` calls a `run_inline` handler directly
in the calling task (RunTracker sets run_inline = True; without it the
handler would run in an executor, which still copies the context). So the
variable is set exactly for the guard's own call and unset for a
summarization call, which deepagents makes before it reaches our guard. An
Admission is used up by the first call that sees it, so a second model call
made inside one admitted call would be checked as an outside call.

The step rows: every model call and every tool call becomes a `goal_steps`
row. Callbacks run on the event loop, so rows are handed to `StepWriter`, one
thread per executing run that writes them in order. The same thread watches
for a stop requested by another process (the run row's status).
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from langchain_core.exceptions import ModelError
from langchain_core.outputs import LLMResult

from marketing.core.store import Store
from marketing.core.tracker import Reservation, RunTracker, _requested_spec, _short
from marketing.providers.image import NOT_SENT_ERRORS
from marketing.providers.llm import goal_max_tokens
from marketing.providers.prices import ModelPrice

# Why no further call is admitted, most serious first.
FAILED = "failed"
STOPPED = "stopped"
BUDGET = "budget"
STEP_LIMIT = "step_limit"

# The kind of a reservation made at the second door (a model call no guard admitted).
OUTSIDE = "model-outside-guard"

HALT_MESSAGES = {
    FAILED: "Stopped: this run hit a problem it cannot continue from. Nothing more can be done in this run.",
    STOPPED: "Stopped: the owner stopped this run. Records saved so far are kept.",
    BUDGET: ("Stopped: this run reached its budget. Records saved so far are kept; the owner is asked "
             "whether to continue."),
    STEP_LIMIT: "Stopped: this run reached its step limit. Records saved so far are kept.",
}

MAX_ARG_TEXT = 300     # characters kept of one string argument in a step row
MAX_ARGS_JSON = 2000   # characters kept of a step row's arguments in all
MAX_SUMMARY = 240



def scrub(text: str) -> str:
    """`text` with the value of every secret environment variable replaced by [redacted].

    Applied to every text this package stores (errors, tool arguments,
    summaries): a provider error can quote the request, and a model can be
    talked into passing a key as an argument. The names are read literally so
    the env-name test sees them.
    """
    for value in (os.getenv("ANTHROPIC_API_KEY"), os.getenv("TAVILY_API_KEY"),
                  os.getenv("OPENROUTER_API_KEY"), os.getenv("TREG_TOKEN"),
                  os.getenv("BROWSERBASE_API_KEY")):
        if value and len(value) >= 6:
            text = text.replace(value, "[redacted]")
    return text


def short(value: Any, limit: int = MAX_SUMMARY) -> str:
    """One line of at most `limit` characters, secrets removed."""
    return scrub(str(_short(value, limit)))


def step_args(args: Any) -> Any:
    """A tool call's arguments as stored in a step row: long strings cut, secrets removed.

    The continuation message lists the calls already made from these rows, so
    the names and the start of each value are kept; a whole page of text is not.
    """
    def cut(value: Any, depth: int = 0) -> Any:
        if isinstance(value, str):
            text = scrub(value)
            return text if len(text) <= MAX_ARG_TEXT else text[:MAX_ARG_TEXT] + "..."
        if isinstance(value, Mapping) and depth < 4:
            return {str(k): cut(v, depth + 1) for k, v in value.items()}
        if isinstance(value, (list, tuple)) and depth < 4:
            return [cut(v, depth + 1) for v in list(value)[:20]]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return cut(str(value), depth)

    cleaned = cut(args)
    encoded = json.dumps(cleaned, ensure_ascii=False, default=str)
    if len(encoded) <= MAX_ARGS_JSON:
        return cleaned
    return {"truncated": encoded[:MAX_ARGS_JSON] + "..."}


# ---- estimates ---------------------------------------------------------------------


def text_weight(text: str) -> int:
    """The size of `text` for the estimate, in half tokens: an ASCII character is 1, any other is 2.

    This is an estimate, not a tokenizer; no tokenizer is called before a
    request. Latin text needs about four characters per token, so two per
    token is about twice the real figure. That rule is not safe for other
    scripts: Arabic words are split into more pieces, and in vowelled Arabic
    every diacritic is a code point of its own and often a token of its own,
    so the count approaches one token per character. Every non-ASCII
    character is therefore counted as a whole token. A script a tokenizer
    falls back to bytes for (some emoji, rare characters) can still exceed
    that; the check of real spend after each call (RunLedger.check_spend) is
    what covers an estimate that was too low.
    """
    return 2 * len(text) - len(text.encode("ascii", "ignore"))


def content_chars(content: Any) -> int:
    """Weighted characters (text_weight) of a message's content: a string, or a list of content blocks."""
    if content is None:
        return 0
    if isinstance(content, str):
        return text_weight(content)
    if isinstance(content, (list, tuple)):
        return sum(content_chars(block) for block in content)
    if isinstance(content, Mapping):
        text = content.get("text")
        if isinstance(text, str):
            return text_weight(text)
    return text_weight(json.dumps(content, ensure_ascii=False, default=str))


def messages_chars(messages: Iterable[Any]) -> int:
    """Weighted characters of a list of messages: their text and the arguments of their tool calls."""
    total = 0
    for message in messages:
        total += content_chars(getattr(message, "content", message))
        for call in getattr(message, "tool_calls", None) or []:
            total += text_weight(str(call.get("name", "")))
            total += text_weight(json.dumps(call.get("args", {}), ensure_ascii=False, default=str))
    return total


def estimate_model_usd(chars: int, price: ModelPrice, max_tokens: int) -> float:
    """What one model call may cost: `chars` / 2 input tokens plus a full `max_tokens` of output.

    `chars` are weighted characters (text_weight): two ASCII characters, or
    one character of any other script, count as one input token.
    Deliberately high (plan, risk 4): about twice what English and JSON
    need, which also covers Anthropic's 1.25x price for writing the prompt
    cache, and at least one token per character for Arabic. The output is
    priced as if the model used its whole allowance.
    """
    return (chars / 2 * price.input + max_tokens * price.output) / 1_000_000


# ---- the ledger --------------------------------------------------------------------


class GoalCallRefused(ModelError):
    """The ledger refused a call, so it was not made.

    A ModelError that is not retryable: deepagents' summarization calls its
    model through `with_retry(retry_if_exception_type=default_retry_on)`,
    which retries every Exception except a ModelError marked like this. A
    plain exception would be asked for three times with a backoff sleep.
    """

    is_retryable = False

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or HALT_MESSAGES.get(reason, reason))
        self.reason = reason


@dataclass
class Admission:
    """Set by the guard around a model call it admitted; used up by that call (see the module docstring).

    reservation: the money the guard set aside for the call (None when the
        block is entered without a guard).
    used: a model call started inside the block, so its request is about to
        be sent. closed: that call's step row is written (the tracker saw
        its reply or its error). A call that is used and not closed was
        cancelled in flight: no callback will ever report it.
    model: the model the call asked for, for its step row.
    """
    reservation: Reservation | None = None
    used: bool = False
    closed: bool = False
    model: str = ""


_ADMITTED: ContextVar[Admission | None] = ContextVar("marketing_goal_admission", default=None)


@contextlib.contextmanager
def admitted_call(reservation: Reservation | None = None) -> Iterator[Admission]:
    """The guard wraps the model call it admitted in this block."""
    admission = Admission(reservation=reservation)
    token = _ADMITTED.set(admission)
    try:
        yield admission
    finally:
        _ADMITTED.reset(token)


def claim_admission() -> Admission | None:
    """The admission of a model call started inside `admitted_call()`, once; None for any other call."""
    admission = _ADMITTED.get()
    if admission is None or admission.used:
        return None
    admission.used = True
    return admission


def take_admission() -> bool:
    """True once for a model call started inside `admitted_call()`; False for any other call."""
    return claim_admission() is not None


def request_not_sent(error: BaseException | None) -> bool:
    """True when `error` proves the paid request never left this process.

    Only two things prove it: the ledger's own refusal (raised before the
    call), and a connection that was never made (providers/image.py
    NOT_SENT_ERRORS; the provider SDKs raise their own error `from` the
    httpx one, so the chain of causes is followed). Everything else, a
    read timeout and a cancelled task included, may have reached the
    provider and been billed.
    """
    current, hops = error, 0
    while current is not None and hops < 10:
        if isinstance(current, (GoalCallRefused, *NOT_SENT_ERRORS)):
            return True
        current, hops = current.__cause__, hops + 1
    return False


class RunLedger:
    """Steps, budget and stop flags of one goal run, shared by every agent of the run.

    The runner calls `begin` at the start of each executing segment with the
    totals stored so far, so the step count and the spend continue across
    approvals, failures and restarts. Within a segment the tracker holds the
    money (spent and reserved); the ledger adds what earlier segments spent.
    """

    def __init__(self, run_id: int) -> None:
        self.run_id = run_id
        self._lock = threading.Lock()
        self.tracker: GoalTracker | None = None  # this segment's tracker; set by begin
        self.steps = 0
        self.max_steps = 0
        self.budget_usd = 0.0
        self._base_usd = 0.0
        self.stop_requested = False
        self.park_requested = False
        self.step_limit = False
        self.failure = ""  # a fatal problem, in words for the owner; "" if none

    def begin(self, tracker: GoalTracker, *, steps: int, spent_usd: float, max_steps: int,
              budget_usd: float) -> None:
        """Start a segment: stored totals in, flags down."""
        with self._lock:
            self.tracker = tracker
            self.steps = steps
            self.max_steps = max_steps
            self.budget_usd = budget_usd
            self._base_usd = spent_usd
            self.stop_requested = self.park_requested = self.step_limit = False
            self.failure = ""

    # ---- money ---------------------------------------------------------------

    def _spent(self) -> float:
        return self._base_usd + (self.tracker.total_cost() if self.tracker else 0.0)

    def _committed(self) -> float:
        return self._base_usd + (self.tracker.committed_usd() if self.tracker else 0.0)

    def spent_usd(self) -> float:
        """Recorded cost of the run: earlier segments plus this one."""
        with self._lock:
            return self._spent()

    def committed_usd(self) -> float:
        """Spent plus reserved: what the budget rule compares with the budget."""
        with self._lock:
            return self._committed()

    # ---- flags ---------------------------------------------------------------

    def _halted(self) -> str | None:
        if self.failure:
            return FAILED
        if self.stop_requested:
            return STOPPED
        if self.park_requested:
            return BUDGET
        if self.step_limit:
            return STEP_LIMIT
        return None

    def halted(self) -> str | None:
        """Why no further call is admitted (FAILED, STOPPED, BUDGET, STEP_LIMIT), or None."""
        with self._lock:
            return self._halted()

    def request_stop(self) -> None:
        with self._lock:
            self.stop_requested = True

    def request_park(self) -> None:
        with self._lock:
            self.park_requested = True

    def fail(self, message: str) -> None:
        """A problem the run cannot continue from (the first one is kept)."""
        with self._lock:
            if not self.failure:
                self.failure = message

    # ---- admission -----------------------------------------------------------

    def admit_model(self, estimate_usd: float, *, name: str = "", counted: bool = True,
                    kind: str = "model") -> Reservation:
        """Admit one model call or raise GoalCallRefused. One atomic check.

        counted=True (the guard's door): the call uses up a step, so a limit
        of N admits exactly N. counted=False (the callback's door, for
        deepagents' own calls): the budget rule applies, no step is used.
        The caller releases the reservation when the call returns; the
        tracker's callback has recorded the real cost by then.
        """
        with self._lock:
            reason = self._halted()
            if reason is not None:
                raise GoalCallRefused(reason)
            if counted and self.steps >= self.max_steps:
                self.step_limit = True
                raise GoalCallRefused(STEP_LIMIT)
            reservation = self._reserve(estimate_usd, kind, name)
            if counted:
                self.steps += 1
            return reservation

    def admit_tool(self, estimate_usd: float, *, name: str) -> Reservation:
        """Admit one paid tool call or raise GoalCallRefused; nothing is called on a refusal."""
        with self._lock:
            reason = self._halted()
            if reason is not None:
                raise GoalCallRefused(reason)
            return self._reserve(estimate_usd, "tool", name)

    def _reserve(self, estimate_usd: float, kind: str, name: str) -> Reservation:
        if self.tracker is None:
            raise RuntimeError("RunLedger.begin was not called")
        if self._committed() + estimate_usd > self.budget_usd:
            self.park_requested = True
            raise GoalCallRefused(BUDGET)
        return self.tracker.reserve(estimate_usd, kind=kind, name=name)

    def check_spend(self) -> None:
        """After a call returned: real spend above the budget parks the run too.

        The estimate is high, not certain. A call that cost more than was
        reserved must not let the run go on as if the money were there.
        """
        with self._lock:
            if self._spent() > self.budget_usd:
                self.park_requested = True


# ---- the step writer ---------------------------------------------------------------


class StepWriter:
    """Writes a run's step rows in order, on its own thread.

    Callbacks and middleware run on the event loop; a SQLite write there
    would block every agent of every run in the process (and can wait on
    another process's write lock). `put` only queues. One writer per
    executing run also means one place assigns the order of the rows.

    Between rows, and every `poll_seconds` while idle, the thread reads the
    run's status: `stopped` means another runner object or process stopped
    the run, and `on_stop` raises the ledger's flag. A row that cannot be
    written calls `on_error`: the run's cost would no longer match its rows,
    so the run must not go on.
    """

    def __init__(self, store: Store, run_id: int, *, on_stop: Callable[[], None],
                 on_error: Callable[[str], None], poll_seconds: float = 0.5) -> None:
        self._store = store
        self._run_id = run_id
        self._on_stop = on_stop
        self._on_error = on_error
        self._poll = poll_seconds
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name=f"goal-steps-{run_id}", daemon=True)
        self._thread.start()

    def put(self, agent: str, kind: str, name: str, summary: str, *, args: Any = None,
            counted: bool = False, cost_usd: float = 0.0) -> None:
        """Queue one step row. Never blocks."""
        if self._closed:
            raise RuntimeError("the step writer is closed")
        self._queue.put({"agent": agent or "?", "kind": kind, "name": name, "summary": summary,
                         "args": args, "counted": counted, "cost_usd": max(float(cost_usd), 0.0)})

    def flush(self) -> None:
        """Wait until every queued row is written. Blocks: call it through asyncio.to_thread."""
        self._queue.join()

    def close(self) -> None:
        """Write what is queued and end the thread. Blocks: call it through asyncio.to_thread."""
        if not self._closed:
            self._closed = True
            self._queue.put(None)
        self._thread.join()

    def _run(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=self._poll)
            except queue.Empty:
                self._check_stop()
                continue
            try:
                if item is None:
                    return
                self._store.add_step(self._run_id, item["agent"], item["kind"], item["name"],
                                     item["summary"], args=item["args"], counted=item["counted"],
                                     cost_usd=item["cost_usd"])
            except Exception as exc:
                self._on_error(f"A step of the run could not be recorded ({type(exc).__name__}: {exc}).")
            finally:
                self._queue.task_done()
            self._check_stop()

    def _check_stop(self) -> None:
        try:
            run = self._store.get_run(self._run_id)
        except Exception:
            return  # a busy database: the next row or the next poll asks again
        if run is not None and run.status == "stopped":
            self._on_stop()


# ---- the tracker -------------------------------------------------------------------


class GoalTracker(RunTracker):
    """The RunTracker of one executing segment of a goal run.

    On top of RunTracker's pricing it is the ledger's second door (see the
    module docstring), writes a step row for every model call it sees, and
    counts a failing paid tool of any name as a web failure, so
    OutageMiddleware stops the run during a treg outage as it does during a
    Tavily one.
    """

    # A refusal raised in on_chat_model_start must reach the caller: that is
    # what stops the model call. It also means a bug in any handler of this
    # class fails the run loudly instead of being logged and lost.
    raise_error = True

    def __init__(self, ledger: RunLedger, writer: StepWriter) -> None:
        super().__init__()
        self.ledger = ledger
        self.writer = writer
        self._goal_lock = threading.Lock()
        self._counted: dict[Any, bool] = {}
        self._outside: dict[Any, Reservation] = {}
        self._admissions: dict[Any, Admission] = {}
        self._local = threading.local()

    def _log(self, agent: str, text: str) -> None:
        # The progress lines quote tool arguments and provider errors.
        super()._log(agent, scrub(text))

    # ---- model calls ---------------------------------------------------------

    def on_chat_model_start(self, serialized: Any, messages: Any, *, run_id: Any,
                            metadata: dict[str, Any] | None = None, **kwargs: Any) -> None:
        admission = claim_admission()
        admitted = admission is not None
        if admission is not None:
            admission.model = _requested_spec(metadata) or ""
        if not admitted:
            # Not the guard's call: deepagents' summarization, or anything
            # else that calls a model inside the run. Same budget rule; no step.
            requested = _requested_spec(metadata)
            price = self._requested_price(requested)
            if price is None:
                self.ledger.fail(unpriced_message(requested or "an unnamed model"))
                raise GoalCallRefused(FAILED)
            params = kwargs.get("invocation_params") or {}
            chars = sum(messages_chars(batch) for batch in messages or [])
            chars += text_weight(json.dumps(params.get("tools") or [], ensure_ascii=False, default=str))
            max_tokens = params.get("max_tokens") or (metadata or {}).get("ls_max_tokens")
            if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens <= 0:
                max_tokens = goal_max_tokens()
            estimate = estimate_model_usd(chars, ModelPrice(price[0], price[1], price[2]), max_tokens)
            reservation = self.ledger.admit_model(estimate, name=requested or "", counted=False,
                                                  kind=OUTSIDE)
            with self._goal_lock:
                self._outside[run_id] = reservation
        with self._goal_lock:
            self._counted[run_id] = admitted
            if admission is not None:
                self._admissions[run_id] = admission
        super().on_chat_model_start(serialized, messages, run_id=run_id, metadata=metadata, **kwargs)

    def _close_call(self, run_id: Any) -> tuple[bool, Reservation | None]:
        """End the bookkeeping of one call: (was it a counted step, the reservation still to close)."""
        with self._goal_lock:
            counted = self._counted.pop(run_id, False)
            reservation = self._outside.pop(run_id, None)
            admission = self._admissions.pop(run_id, None)
        if admission is not None:
            admission.closed = True
            reservation = admission.reservation
        return counted, reservation

    def unanswered(self, reservation: Reservation, *, agent: str, model: str, error: BaseException | None,
                   counted: bool, sent: bool = True) -> None:
        """A model call that ended without a reply: one step row, and the estimate unless nothing was sent.

        The same rule as for a paid tool (goals/guard.py): a call that failed
        or was cancelled after its request may have left may have been
        billed, and the tracker has no usage to price it by, so it is
        charged what was reserved for it. Giving the reservation back would
        record $0 for money that may be gone. Only a call that provably
        never left (`sent` False, or request_not_sent) costs nothing.
        """
        text = f"error: {type(error).__name__}: {error}" if error is not None else "ended without a reply"
        cost = 0.0
        if not sent or request_not_sent(error):
            reservation.release()
        elif reservation.settle(reservation.usd):
            cost = reservation.usd
            text = f"charged the estimate (the request may have been sent): {text}"
        self.writer.put(agent, "model", model.split(":", 1)[-1] or "unknown", short(text), counted=counted,
                        cost_usd=cost)
        self.ledger.check_spend()

    def settle_open_calls(self) -> None:
        """At the end of a segment: calls made outside the guard that no callback ever closed.

        A cancelled task ends such a call without `on_llm_end` or
        `on_llm_error`; its reservation would simply be forgotten with this
        tracker, which is $0 for a request that was sent.
        """
        with self._goal_lock:
            pending = list(self._outside.items())
            self._outside.clear()
        for run_id, reservation in pending:
            self.unanswered(reservation, agent=self._agent_by_run.get(run_id, "?"),
                            model=self._requested_by_run.get(run_id) or "", error=None, counted=False)

    def on_llm_end(self, response: LLMResult, *, run_id: Any, **kwargs: Any) -> None:
        agent = self._agent_by_run.get(run_id, "?")
        counted, reservation = self._close_call(run_id)
        if reservation is not None and reservation.kind == OUTSIDE:
            reservation.release()  # the guard gives its own back after the call
        self._local.counted = counted
        self._local.rows = 0
        try:
            super().on_llm_end(response, run_id=run_id, **kwargs)
        finally:
            rows = self._local.rows
            self._local.counted = False
            self._local.rows = 0
        if rows == 0:
            # A reply with no message at all: nothing was priced, so it is an
            # unpriced call like any other, and its step is still recorded.
            self.writer.put(agent, "model", "unknown", "the model returned no message", counted=counted)
            self.ledger.fail(unpriced_message("a model that returned no message"))
        self.ledger.check_spend()

    def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        agent = self._agent_by_run.get(run_id, "?")
        requested = self._requested_by_run.get(run_id)
        counted, reservation = self._close_call(run_id)
        # A call the guard admitted used up a step whether or not it
        # answered, so it has a row: the stored step count then equals the
        # number of admitted calls after a failure and a restart too.
        if reservation is not None:
            self.unanswered(reservation, agent=agent, model=requested or "", error=error, counted=counted)
        else:  # admitted without a reservation: there is no estimate to charge
            self.writer.put(agent, "model", (requested or "unknown").split(":", 1)[-1],
                            short(f"error: {type(error).__name__}: {error}"), counted=counted)
        super().on_llm_error(error, run_id=run_id, **kwargs)

    def _record_usage(self, agent: str, msg: Any, *, requested: str | None = None,
                      output_model: str | None = None) -> None:
        with self._goal_lock:  # so the new entries of self.calls are this call's
            before = len(self.calls)
            super()._record_usage(agent, msg, requested=requested, output_model=output_model)
            new = self.calls[before:]
        for call in new:
            first = getattr(self._local, "rows", 0) == 0
            counted = bool(getattr(self._local, "counted", False)) and first
            self._local.rows = getattr(self._local, "rows", 0) + 1
            self.writer.put(call.agent, "model", call.model, _model_summary(msg), counted=counted,
                            cost_usd=call.cost_usd)
            if not call.priced:
                # Fail closed: this call's cost is unknown, so the budget can
                # no longer be trusted. The run ends as failed, naming the model.
                self.ledger.fail(unpriced_message(call.requested or call.model))

    # ---- tool calls ----------------------------------------------------------
    # The guard reports every paid tool call (spend_tool_done); RunTracker's
    # own rule knows the two Tavily tool names only and would count their
    # failures a second time, and price their credits a second time.

    def _record_success(self, name: str, inputs: dict[str, Any]) -> None:
        with self._lock:
            self.tool_calls[name] += 1

    def _record_failure(self, name: str, error: Any) -> None:
        with self._lock:
            self.tool_calls[name] += 1
            self.tool_failures[name] += 1

    def spend_tool_done(self, name: str, *, failed: bool, error: str = "") -> None:
        """A paid tool call ended. A failure of any paid tool extends the web failure streak."""
        with self._lock:
            if failed:
                self.web_failure_streak += 1
                self.last_web_error = short(f"{name}: {error}", 200)
            else:
                self.web_failure_streak = 0


def unpriced_message(model: str) -> str:
    return (f"The run was stopped because a call to {model} has no price, so its cost could not be "
            "counted against the budget. Add the model to MARKETING_MODEL_PRICES (see .env.example) "
            "and continue the run.")


def _model_summary(msg: Any) -> str:
    calls: Sequence[Mapping[str, Any]] = getattr(msg, "tool_calls", None) or []
    if calls:
        return short("calls " + ", ".join(str(call.get("name", "?")) for call in calls))
    text = getattr(msg, "text", "")
    return short(text if isinstance(text, str) else "")
