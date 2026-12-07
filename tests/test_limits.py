"""Offline tests: the per-request budget, the lead's task limit, and the test cache."""

import asyncio
import json

import pytest

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool, tool
from langgraph.checkpoint.memory import InMemorySaver

from marketing.agents.content import agent as ca
from marketing.agents.market_research import agent as ra
from marketing.agents.market_research.prompts import AUDIENCE_PROMPT
from marketing.core.limits import BudgetMiddleware
from marketing.core.tracker import RunTracker
from tool_cache import ToolCache


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def priced(msg: AIMessage, input_tokens=1_000_000) -> AIMessage:
    """`msg` with usage that RunTracker prices at $2 (1M Sonnet input tokens)."""
    msg.usage_metadata = {"input_tokens": input_tokens, "output_tokens": 0,
                          "total_tokens": input_tokens}
    msg.response_metadata = {"model_name": "claude-sonnet-5-5"}
    return msg


def call(name, i, args=None):
    return priced(AIMessage(content="", tool_calls=[
        {"name": name, "args": args or {"q": str(i)}, "id": f"t{i}"}]))


@tool
def lookup(q: str) -> str:
    """Look something up."""
    return "ok"


def run(agent, tracker):
    cfg = {"configurable": {"thread_id": "t"}, "callbacks": [tracker]}
    return asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "go"}]}, cfg))


def test_budget_stops_agent_before_next_model_call():
    model = FakeModel(messages=iter([call("lookup", i) for i in range(1, 10)]))
    agent = create_agent(model, [lookup], checkpointer=InMemorySaver(),
                         middleware=[BudgetMiddleware(max_usd=5)])
    tracker = RunTracker()
    result = run(agent, tracker)
    # $2 per call: after 3 calls ($6) the 4th is never made.
    assert tracker.usage["claude-sonnet-5-5"]["calls"] == 3
    assert result["messages"][-1].text.startswith("Stopped: this request reached its budget")


def test_no_tracker_means_no_budget():
    msgs = iter([call("lookup", 1), call("lookup", 2), priced(AIMessage(content="done"))])
    agent = create_agent(FakeModel(messages=msgs), [lookup], checkpointer=InMemorySaver(),
                         middleware=[BudgetMiddleware(max_usd=0)])
    result = asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "go"}]},
                                       {"configurable": {"thread_id": "t"}}))
    assert result["messages"][-1].text == "done"


def test_budget_is_shared_by_lead_and_subagents(tmp_path):
    """The real research agent: a researcher's spend stops the researcher and the lead."""
    lead_turns = iter([
        call("task", 1, {"description": "research the audience",
                         "subagent_type": "audience-researcher"}),
        priced(AIMessage(content="lead should never get here")),
    ])
    sub_turns = iter([call("tavily_search", i, {"query": str(i)}) for i in range(2, 20)])
    seen = {"sub_calls": 0}

    class Router(FakeModel):
        """One fake model for every agent: the researcher's prompt tells them apart."""
        async def _agenerate(self, messages, *a, **k):
            from langchain_core.outputs import ChatGeneration, ChatResult
            is_sub = AUDIENCE_PROMPT[:200] in str(messages[0].content)
            if is_sub:
                seen["sub_calls"] += 1
            return ChatResult(generations=[ChatGeneration(
                message=next(sub_turns if is_sub else lead_turns))])

    def fake_search(query: str) -> str:
        return "result"

    agent = ra.build_agent(root=tmp_path, model=Router(messages=iter([])),
                           tool_wrapper=lambda t: StructuredTool.from_function(
                               fake_search, name=t.name, description=t.description))
    tracker = RunTracker()
    result = run(agent, tracker)
    total_calls = tracker.usage["claude-sonnet-5-5"]["calls"]
    # Default cap $5 at $2 per call: 3 model calls in all, then everything stops.
    assert total_calls == 3 and seen["sub_calls"] == 2
    assert result["messages"][-1].text.startswith("Stopped: this request reached its budget")


def middleware_names(spec):
    return [type(m).__name__ for m in spec["middleware"]]


def test_leads_and_all_subagents_carry_the_budget(monkeypatch, tmp_path):
    for module in (ra, ca):
        seen = {}
        monkeypatch.setattr(module, "create_deep_agent", lambda **kw: seen.update(kw))
        module.build_agent(root=tmp_path / module.__name__, model=FakeModel(messages=iter([])))
        assert "BudgetMiddleware" in middleware_names(seen)
        task_limits = [m for m in seen["middleware"]
                       if type(m).__name__ == "ToolCallLimitMiddleware" and m.tool_name == "task"]
        assert len(task_limits) == 1 and task_limits[0].run_limit == module.config.MAX_TASKS
        for sub in seen["subagents"]:
            assert "BudgetMiddleware" in middleware_names(sub), sub["name"]


def test_cache_does_not_store_tool_errors(tmp_path):
    """langchain_tavily returns {"error": ...} (e.g. out of credits) instead of raising."""
    answers = iter([{"error": "Error 432: out of credits"}, {"results": ["real"]}])

    def search(query: str) -> dict:
        return next(answers)

    cache = ToolCache(tmp_path)
    cached = cache.wrap(StructuredTool.from_function(search, name="tavily_search",
                                                     description="search"))
    first = asyncio.run(cached.ainvoke({"query": "coffee"}))
    assert "error" in first and not list(tmp_path.iterdir())  # the error was not saved
    second = asyncio.run(cached.ainvoke({"query": "coffee"}))  # credits topped up
    assert second == {"results": ["real"]}
    (saved,) = tmp_path.iterdir()
    assert json.loads(saved.read_text(encoding="utf-8")) == {"results": ["real"]}
    assert asyncio.run(cached.ainvoke({"query": "coffee"})) == {"results": ["real"]}
    assert cache.hits == 1 and cache.misses == 2


def test_today_is_read_at_each_model_call(monkeypatch):
    """A long-running process must not tell the agents the date it started on."""
    from marketing.core import prompt_parts
    from marketing.core.prompt_parts import TodayMiddleware

    seen = []

    class Recording(FakeModel):
        async def _agenerate(self, messages, *a, **k):
            seen.append(messages[0].text)
            return await super()._agenerate(messages, *a, **k)

    day = {"d": "2026-11-29"}
    monkeypatch.setattr(prompt_parts, "today", lambda: day["d"])
    msgs = iter([AIMessage(content="one"), AIMessage(content="two")])
    agent = create_agent(Recording(messages=msgs), [], system_prompt="Rules.",
                         middleware=[TodayMiddleware()], checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "t"}}
    asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "a"}]}, cfg))
    day["d"] = "2027-01-03"  # the server kept running past new year
    asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "b"}]}, cfg))
    assert seen == ["Rules.\n\nToday's date is 2026-11-29.", "Rules.\n\nToday's date is 2027-01-03."]


def test_every_agent_gets_todays_date(monkeypatch, tmp_path):
    for module in (ra, ca):
        seen = {}
        monkeypatch.setattr(module, "create_deep_agent", lambda **kw: seen.update(kw))
        module.build_agent(root=tmp_path / module.__name__, model=FakeModel(messages=iter([])))
        for spec in [seen, *seen["subagents"]]:
            assert "TodayMiddleware" in middleware_names(spec), spec.get("name", "lead")


# --- Tavily spend and outages ------------------------------------------------

def tool_round(tracker, name, inputs, output, run_id):
    tracker.on_tool_start({"name": name}, str(inputs), run_id=run_id, inputs=inputs)
    tracker.on_tool_end(output, run_id=run_id)


def test_tavily_credits_count_in_the_budget():
    tracker = RunTracker(tavily_usd_per_credit=0.01)
    tool_round(tracker, "tavily_search", {"query": "a"}, {"results": []}, "1")         # 1
    tool_round(tracker, "tavily_search", {"query": "a", "search_depth": "advanced"},
               {"results": []}, "2")                                                # 2
    tool_round(tracker, "tavily_extract", {"urls": [f"https://e.com/{i}" for i in range(7)],
                                           "extract_depth": "basic"}, "{...}", "3")  # 2 batches x 1
    tool_round(tracker, "tavily_extract", {"urls": ["https://e.com"], "extract_depth": "advanced"},
               "{...}", "4")                                                        # 2
    tool_round(tracker, "tavily_search", {"query": "b"},
               "{'error': 'Error 432: out of credits'}", "5")                        # failed: 0
    assert tracker.tavily_credits == 7
    assert tracker.total_cost() == pytest.approx(0.07)
    summary = tracker.summary()
    assert "tavily (7 credits)" in summary
    assert "TOOL PROBLEMS" in summary and "tavily_search: failed 1 of 3 calls" in summary


def test_web_failure_streak_resets_on_success():
    tracker = RunTracker()
    for i in range(3):
        tool_round(tracker, "tavily_search", {"query": "x"}, {"error": "down"}, f"e{i}")
    assert tracker.web_failure_streak == 3
    tool_round(tracker, "tavily_extract", {"urls": ["https://a.com"]}, "{...}", "ok")
    assert tracker.web_failure_streak == 0
    tool_round(tracker, "read_file", {}, "{'error': 'x'}", "f")  # not a web tool
    assert tracker.web_failure_streak == 0


def test_outage_stops_research_with_a_clear_message(tmp_path):
    """Out of Tavily credits: the researcher and lead stop instead of guessing."""
    lead_turns = iter([
        call("task", 1, {"description": "research the audience",
                         "subagent_type": "audience-researcher"}),
        AIMessage(content="lead should never get here"),
    ])
    sub_turns = iter([call("tavily_search", i, {"query": str(i)}) for i in range(2, 20)])
    seen = {"searches": 0}

    class Router(FakeModel):
        async def _agenerate(self, messages, *a, **k):
            from langchain_core.outputs import ChatGeneration, ChatResult
            msg = next(sub_turns if AUDIENCE_PROMPT[:200] in str(messages[0].content)
                       else lead_turns)
            msg.usage_metadata = None  # free model calls: only the outage can stop this
            return ChatResult(generations=[ChatGeneration(message=msg)])

    def no_credits(query: str) -> dict:
        seen["searches"] += 1
        return {"error": "Error 432: This request exceeds your plan's set usage limit."}

    agent = ra.build_agent(root=tmp_path, model=Router(messages=iter([])),
                           tool_wrapper=lambda t: StructuredTool.from_function(
                               no_credits, name=t.name, description=t.description))
    tracker = RunTracker()
    result = run(agent, tracker)
    assert seen["searches"] == 5  # MAX_WEB_FAILURES_IN_A_ROW, then no more calls
    text = result["messages"][-1].text
    assert text.startswith("Stopped: web search failed 5 times in a row")
    assert "TAVILY_API_KEY" in text and "432" in text
    assert tracker.tavily_credits == 0  # failed calls are not charged
