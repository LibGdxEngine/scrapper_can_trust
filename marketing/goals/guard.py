"""The goal guard: the middleware every goal agent carries, in front of the run ledger.

One instance per agent (lead, each declared subagent, `general-purpose`), all
on the same RunLedger. It does three things:

- `before_model`: if the run is winding down (stopped, parked for budget, at
  its step limit, or failed), the agent ends here, before deepagents'
  summarization (an outer `wrap_model_call`) can spend on a summary first.
- `wrap_model_call`: the atomic admission. It estimates the call from the
  request that is really sent (system prompt, tool schemas, messages: this
  middleware sits inside summarization, so it sees the compacted messages),
  asks the ledger for a step and a reservation, and only then calls the
  model. A refused call is not made; the agent gets a final message instead
  and ends, because a reply without tool calls ends an agent's loop.
- `wrap_tool_call`: a tool with a cost rule (a Toolbox `spend` tool) reserves
  its estimate first and is not called when the budget cannot carry it.
  Afterwards the reservation is replaced by the real cost. Every tool call,
  paid or not, becomes a step row with its arguments.

The guard is what "the model never decides what a run costs" rests on: an
agent without it could call a model or a paid tool unseen. `build_goal_agent`
(goals/agents.py) is the only place goal agents are built, and a test walks
the compiled graph to check every agent has one on the run's ledger.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.types import Command

from marketing.core.tracker import Reservation
from marketing.goals.ledger import (
    HALT_MESSAGES,
    Admission,
    GoalCallRefused,
    RunLedger,
    admitted_call,
    content_chars,
    estimate_model_usd,
    messages_chars,
    short,
    step_args,
)
from marketing.providers.prices import ModelPrice
from marketing.tools.metering import ToolCost, collecting, is_error_output


def _result_text(result: Any) -> str:
    """What a tool call returned, as text for a step row."""
    if isinstance(result, ToolMessage):
        return str(result.content)
    if isinstance(result, Command):
        update = result.update if isinstance(result.update, Mapping) else {}
        messages = update.get("messages") or []
        if messages:
            return str(getattr(messages[-1], "content", messages[-1]))
        return "returned a state update"
    return str(result)


class GoalGuard(AgentMiddleware):
    """Admits or refuses one agent's model calls and paid tool calls against the run ledger.

    agent: the agent's name, for the step rows. price / max_tokens: of the
    model this agent runs on, for the estimate. tool_costs: cost rule by tool
    name (the name the model calls, e.g. "tavily_search") for the paid tools.
    """

    def __init__(self, ledger: RunLedger, *, agent: str, price: ModelPrice, max_tokens: int,
                 tool_costs: Mapping[str, ToolCost] | None = None) -> None:
        super().__init__()
        self.ledger = ledger
        self.agent = agent
        self.price = price
        self.max_tokens = max_tokens
        self.tool_costs = dict(tool_costs or {})
        self._schema_chars: dict[str, int] = {}

    # ---- before the model node -------------------------------------------------

    @hook_config(can_jump_to=["end"])
    def before_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        reason = self.ledger.halted()
        if reason is None:
            return None
        return {"jump_to": "end", "messages": [AIMessage(content=HALT_MESSAGES[reason])]}

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return self.before_model(state, runtime)

    # ---- the model call ----------------------------------------------------------

    def estimate(self, request: Any) -> float:
        """The reservation for this request: system prompt, tool schemas and messages, see ledger."""
        chars = messages_chars(request.messages)
        if request.system_message is not None:
            chars += content_chars(request.system_message.content)
        for tool in request.tools or []:
            chars += self._tool_chars(tool)
        return estimate_model_usd(chars, self.price, self.max_tokens)

    def _tool_chars(self, tool: Any) -> int:
        if isinstance(tool, Mapping):
            return len(json.dumps(tool, ensure_ascii=False, default=str))
        name = str(getattr(tool, "name", ""))
        if name not in self._schema_chars:
            try:
                schema: Any = convert_to_openai_tool(tool)
            except Exception:  # a tool this converter cannot describe: count its description
                schema = {"name": name, "description": str(getattr(tool, "description", ""))}
            self._schema_chars[name] = len(json.dumps(schema, ensure_ascii=False, default=str))
        return self._schema_chars[name]

    def _admit_model(self, request: Any) -> Reservation | AIMessage:
        try:
            return self.ledger.admit_model(self.estimate(request), name=self.agent)
        except GoalCallRefused as refused:
            return AIMessage(content=str(refused))

    def _close_model(self, admitted: Reservation, admission: Admission, error: BaseException | None) -> None:
        """After the admitted call, however it ended.

        With a reply, the tracker's callback recorded the real cost before
        the call returned: the estimate is given back. With an error the
        tracker saw, it charged the estimate or gave it back
        (GoalTracker.unanswered). What is left is a call no callback
        reported: cancelled in flight (the request was sent: charged), or
        never started (nothing was sent). Either way the step this call
        used gets its row, so the stored step count stays the number of
        admitted calls.
        """
        tracker = self.ledger.tracker
        if not admission.closed and tracker is not None:
            tracker.unanswered(admitted, agent=self.agent, model=admission.model, error=error,
                               counted=True, sent=admission.used)
        admitted.release()  # does nothing when the reservation was settled above
        self.ledger.check_spend()

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        admitted = self._admit_model(request)
        if isinstance(admitted, AIMessage):
            return admitted
        error: BaseException | None = None
        with admitted_call(admitted) as admission:
            try:
                return handler(request)
            except BaseException as exc:
                error = exc
                raise
            finally:
                self._close_model(admitted, admission, error)

    async def awrap_model_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        admitted = self._admit_model(request)
        if isinstance(admitted, AIMessage):
            return admitted
        error: BaseException | None = None
        with admitted_call(admitted) as admission:
            try:
                return await handler(request)
            except BaseException as exc:  # a cancelled task too
                error = exc
                raise
            finally:
                self._close_model(admitted, admission, error)

    # ---- tool calls ----------------------------------------------------------------

    def _row(self, name: str, summary: str, args: Any, cost_usd: float = 0.0) -> None:
        tracker = self.ledger.tracker
        if tracker is not None:
            tracker.writer.put(self.agent, "tool", name, short(summary), args=step_args(args),
                               cost_usd=cost_usd)

    def _admit_tool(self, request: Any) -> tuple[ToolCost | None, Reservation | None, ToolMessage | None]:
        """(cost rule, reservation, refusal). A tool without a cost rule has none of the three."""
        call = request.tool_call
        cost = self.tool_costs.get(call["name"])
        if cost is None:
            return None, None, None
        args = call.get("args") or {}
        try:
            reservation = self.ledger.admit_tool(float(cost.estimate(args)), name=call["name"])
        except GoalCallRefused as refused:
            self._row(call["name"], f"not called: {refused.reason}", args)
            return cost, None, ToolMessage(
                content=f"Not called: {refused} Do not try again in this run.",
                tool_call_id=call["id"], name=call["name"], status="error")
        return cost, reservation, None

    def _settle(self, request: Any, cost: ToolCost, reservation: Reservation, reported: list[float], *,
                result: Any = None, error: BaseException | None = None) -> None:
        """Replace a paid tool's reservation by its real cost and record the call."""
        call = request.tool_call
        args = call.get("args") or {}
        output = _result_text(result) if error is None else f"{type(error).__name__}: {error}"
        failed = (error is not None or getattr(result, "status", "") == "error"
                  or is_error_output(getattr(result, "content", result)))
        known = getattr(error, "cost_usd", None)
        if reported:
            actual = sum(reported)
        elif error is None and cost.actual is not None:
            actual = float(cost.actual(args, getattr(result, "content", result)))
        elif getattr(error, "request_sent", None) is False:
            # The provider's error says the paid request never left
            # (providers/image.py MediaProviderError): nothing was charged.
            # The only case in which a reservation is given back.
            actual = 0.0
        elif isinstance(known, (int, float)) and not isinstance(known, bool) and known >= 0:
            actual = float(known)  # the provider named the cost of the failed call
        else:
            # Nothing reported: a call that raised may have been sent and
            # charged, and a tool with no rule for its real cost says
            # nothing. Charge what was reserved (tools/metering.py).
            actual = reservation.usd
        reservation.settle(actual)
        self._row(call["name"], ("failed: " if failed else "") + output, args, actual)
        tracker = self.ledger.tracker
        if tracker is not None:
            tracker.spend_tool_done(call["name"], failed=failed, error=output)
        self.ledger.check_spend()

    def _failed(self, request: Any, error: BaseException) -> ToolMessage:
        """A paid tool that raised: the error goes back to the agent as the tool's answer.

        LangGraph's ToolNode re-raises a tool's exception, which would end the
        whole run as `failed` on one provider hiccup. As an answer, the agent
        can go on with what it has, and a provider that keeps failing is
        stopped by OutageMiddleware through the failure streak. A refusal by
        the ledger (the tool called a model that was not admitted) and
        anything that is not an Exception (a cancelled task) still go up.
        """
        if isinstance(error, GoalCallRefused) or not isinstance(error, Exception):
            raise error
        call = request.tool_call
        return ToolMessage(content=short(f"{call['name']} failed: {type(error).__name__}: {error}", 500),
                           tool_call_id=call["id"], name=call["name"], status="error")

    def _free_row(self, request: Any, *, result: Any = None, error: BaseException | None = None) -> None:
        call = request.tool_call
        text = _result_text(result) if error is None else f"error: {type(error).__name__}: {error}"
        self._row(call["name"], text, call.get("args") or {})

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        cost, reservation, refusal = self._admit_tool(request)
        if refusal is not None:
            return refusal
        if cost is None or reservation is None:
            try:
                result = handler(request)
            except BaseException as exc:
                self._free_row(request, error=exc)
                raise
            self._free_row(request, result=result)
            return result
        with collecting() as reported:
            try:
                result = handler(request)
            except BaseException as exc:
                self._settle(request, cost, reservation, reported, error=exc)
                return self._failed(request, exc)
        self._settle(request, cost, reservation, reported, result=result)
        return result

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        cost, reservation, refusal = self._admit_tool(request)
        if refusal is not None:
            return refusal
        if cost is None or reservation is None:
            try:
                result = await handler(request)
            except BaseException as exc:
                self._free_row(request, error=exc)
                raise
            self._free_row(request, result=result)
            return result
        with collecting() as reported:
            try:
                result = await handler(request)
            except BaseException as exc:  # a cancelled call may have been sent too
                self._settle(request, cost, reservation, reported, error=exc)
                return self._failed(request, exc)
        self._settle(request, cost, reservation, reported, result=result)
        return result
