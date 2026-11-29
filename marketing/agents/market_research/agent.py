"""The research agent: a lead agent with audience, competitor and keyword researchers."""

from pathlib import Path

from deepagents import create_deep_agent
from langchain.agents.middleware import ToolCallLimitMiddleware
from langgraph.checkpoint.memory import InMemorySaver

from marketing.agents.market_research import config
from marketing.agents.market_research.prompts import (
    AUDIENCE_PROMPT,
    COMPETITOR_PROMPT,
    KEYWORD_PROMPT,
    MAIN_PROMPT,
)
from marketing.core.limits import browser_middleware, worker_middleware
from marketing.core.models import make_model
from marketing.core.workspace import file_access
from marketing.tools import Toolbox
from marketing.tools.keywords import reset_suggest_cache

# Run by the runner at the start of each user request: a new request may
# legitimately repeat old lookups.
on_new_request = reset_suggest_cache


def build_agent(*, root, model=None, stagehand=None, tool_wrapper=None, checkpointer=None):
    """Build the research agent.

    Args:
        root: the folder the agent sees as "/" (reports, downloads).
        model: a chat model; defaults to make_model(config.MODEL).
        stagehand: a Stagehand instance for the browser, or None for no browser
            (tests: the agent falls back to tavily_extract).
        tool_wrapper: optional function applied to the paid / network tools
            (Tavily search and extract, google_suggest), e.g. a disk cache.
        checkpointer: defaults to a fresh InMemorySaver.
    """
    model = model or make_model(config.MODEL)
    root = Path(root)
    tb = Toolbox(root, wrap=tool_wrapper)
    research_tools = tb.get("search", "extract", "ask_human", "read_spreadsheet")

    def researcher_middleware(extra=()):
        return worker_middleware(stagehand, max_model_calls=config.MAX_MODEL_CALLS,
                                 max_browser_scripts=config.MAX_BROWSER_SCRIPTS, extra=extra)

    return create_deep_agent(
        tools=tb.get("ask_human", "check_links"),
        system_prompt=MAIN_PROMPT,
        model=model,
        middleware=browser_middleware(stagehand),
        checkpointer=checkpointer or InMemorySaver(),
        # Files on disk under root ("/research/x.md" -> <root>/research/x.md).
        # Read anything in the client folder, write only to our own folders;
        # the lead and every subagent share these rules.
        **file_access(root, config.OUTPUT_FOLDER, "downloads"),
        subagents=[
            {
                "name": "audience-researcher",
                "description": "Researches the market and target audience for a product.",
                "system_prompt": AUDIENCE_PROMPT,
                "tools": research_tools,
                "middleware": researcher_middleware(),
            },
            {
                "name": "competitor-researcher",
                "description": "Researches competitors: prices, offers, messaging, and ads.",
                "system_prompt": COMPETITOR_PROMPT,
                "tools": research_tools,
                "middleware": researcher_middleware(),
            },
            {
                "name": "keyword-researcher",
                "description": "Researches search keywords and the intent behind them.",
                "system_prompt": KEYWORD_PROMPT,
                "tools": research_tools + tb.get("suggest"),
                "middleware": researcher_middleware(extra=[
                    ToolCallLimitMiddleware(tool_name="google_suggest",
                                            thread_limit=config.MAX_SUGGEST_CALLS,
                                            exit_behavior="continue"),
                ]),
            },
        ],
    )
