"""Offline tests of how the agent is put together (no model or browser calls)."""

import asyncio

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

import market_researcher as mr


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.fixture
def captured(monkeypatch):
    """Capture the arguments build_agent passes to create_deep_agent."""
    seen = {}

    def fake_create_deep_agent(**kwargs):
        seen.update(kwargs)
        return "agent"

    monkeypatch.setattr(mr, "create_deep_agent", fake_create_deep_agent)
    return seen


def tool_names(spec):
    return {t.name for t in spec["tools"]}


def middleware_types(spec):
    return [type(m).__name__ for m in spec["middleware"]]


def test_researchers_get_the_right_tools(captured, tmp_path):
    mr.build_agent(model=FakeModel(messages=iter([])), output_dir=tmp_path)
    subs = {s["name"]: s for s in captured["subagents"]}
    assert set(subs) == {"audience-researcher", "competitor-researcher", "keyword-researcher"}
    common = {"tavily_search", "tavily_extract", "ask_human", "read_spreadsheet"}
    for name, spec in subs.items():
        assert common <= tool_names(spec), name
    assert "google_suggest" in tool_names(subs["keyword-researcher"])
    assert "google_suggest" not in tool_names(subs["audience-researcher"])
    assert {t.name for t in captured["tools"]} == {"ask_human", "check_links"}


def test_without_browser_there_is_no_browser_middleware(captured, tmp_path):
    mr.build_agent(model=FakeModel(messages=iter([])), output_dir=tmp_path, stagehand=None)
    assert captured["middleware"] == []
    for spec in captured["subagents"]:
        kinds = middleware_types(spec)
        assert "StagehandMiddleware" not in kinds
        assert "ModelCallLimitMiddleware" in kinds  # the last-resort limit stays


def test_keyword_researcher_has_suggest_limit(captured, tmp_path):
    mr.build_agent(model=FakeModel(messages=iter([])), output_dir=tmp_path)
    kw = next(s for s in captured["subagents"] if s["name"] == "keyword-researcher")
    limits = [m for m in kw["middleware"] if isinstance(m, ToolCallLimitMiddleware)]
    assert any(m.tool_name == "google_suggest" for m in limits)


def test_tool_wrapper_is_applied_to_paid_tools(captured, tmp_path):
    wrapped = []

    def wrapper(t):
        wrapped.append(t.name)
        return t

    mr.build_agent(model=FakeModel(messages=iter([])), output_dir=tmp_path, tool_wrapper=wrapper)
    assert set(wrapped) == {"tavily_search", "tavily_extract", "google_suggest"}


def test_build_agent_compiles_for_real(tmp_path):
    agent = mr.build_agent(model=FakeModel(messages=iter([])), output_dir=tmp_path)
    assert type(agent).__name__ == "CompiledStateGraph"


def test_prompts_have_no_topic_specific_language():
    text = mr.MAIN_PROMPT + mr.AUDIENCE_PROMPT + mr.COMPETITOR_PROMPT + mr.KEYWORD_PROMPT
    for word in ("WhatsApp", "Egypt", "غير مؤكد", "in Arabic"):
        assert word not in text
    assert mr.TODAY in mr.COMPETITOR_PROMPT  # today's date reaches the researchers


def test_archive_moves_old_reports(tmp_path, monkeypatch):
    research = tmp_path / "research"
    research.mkdir()
    (research / "old.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(mr, "RESEARCH_DIR", research)
    monkeypatch.setattr(mr, "ARCHIVE_DIR", tmp_path / "archive")
    mr.archive_old_research()
    assert not research.exists()
    assert len(list((tmp_path / "archive").glob("*/old.md"))) == 1


def test_thread_limit_survives_crash_and_retry():
    """The limits use thread_limit because run_limit would reset on retry."""
    state = {"runs": 0, "crashed": False}

    @tool
    def run(code: str) -> str:
        """Browser script."""
        state["runs"] += 1
        return "ok"

    @tool
    def write_file(text: str) -> str:
        """Save."""
        return "saved"

    class Flaky(FakeModel):
        async def _agenerate(self, *a, **k):
            if state["runs"] == 2 and not state["crashed"]:
                state["crashed"] = True
                raise ConnectionError("Connection error.")
            return await super()._agenerate(*a, **k)

    def call(name, i):
        args = {"code": str(i)} if name == "run" else {"text": "r"}
        return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"t{i}"}])

    msgs = iter([call("run", 1), call("run", 2), call("run", 3), call("run", 4),
                 call("write_file", 5), AIMessage(content="done")])
    agent = create_agent(Flaky(messages=msgs), [run, write_file], checkpointer=InMemorySaver(),
                         middleware=[ToolCallLimitMiddleware(tool_name="run", thread_limit=3,
                                                             exit_behavior="continue"),
                                     ModelCallLimitMiddleware(thread_limit=20, exit_behavior="end")])
    cfg = {"configurable": {"thread_id": "t"}}

    async def go():
        with pytest.raises(ConnectionError):
            await agent.ainvoke({"messages": [{"role": "user", "content": "go"}]}, cfg)
        return await agent.ainvoke(None, cfg)  # what "retry" in chat() does

    result = asyncio.run(go())
    assert state["runs"] == 3  # limit held across the retry
    assert any(m.type == "tool" and m.name == "write_file" for m in result["messages"])
