"""The content agent: a lead that plans, a writer per piece, an editor per draft."""

from pathlib import Path

from deepagents import create_deep_agent
from langgraph.checkpoint.memory import InMemorySaver

from marketing.agents.content import config
from marketing.agents.content.prompts import EDITOR_PROMPT, LEAD_PROMPT, WRITER_PROMPT
from marketing.core.limits import lead_limits, task_limits
from marketing.core.models import make_model
from marketing.core.prompt_parts import brand_block
from marketing.core.workspace import file_access, read_brand
from marketing.tools import Toolbox


def build_agent(*, root, model=None, stagehand=None, tool_wrapper=None, checkpointer=None):
    """Build the content agent.

    Args:
        root: the client folder the agent sees as "/" (brand.md, research, content).
        model: a chat model; defaults to make_model(config.MODEL).
        stagehand: accepted for the runner's common signature and ignored:
            this agent has no browser.
        tool_wrapper: optional function applied to the paid / network tools
            (Tavily search and extract), e.g. a disk cache.
        checkpointer: defaults to a fresh InMemorySaver.
    """
    model = model or make_model(config.MODEL)
    root = Path(root)
    tb = Toolbox(root, wrap=tool_wrapper)
    # Read once at build time: the profile is the same for the whole session.
    brand = brand_block(read_brand(root))

    return create_deep_agent(
        tools=tb.get("ask_human", "check_links"),
        system_prompt=LEAD_PROMPT + brand,
        model=model,
        middleware=lead_limits(max_tasks=config.MAX_TASKS),
        checkpointer=checkpointer or InMemorySaver(),
        # Files on disk under root ("/content/x.md" -> <root>/content/x.md).
        # Read anything in the client folder (brand.md, research), write only
        # to /content/; the lead and every subagent share these rules.
        **file_access(root, config.OUTPUT_FOLDER,
                      subfolders=(f"{config.OUTPUT_FOLDER}/drafts",)),
        subagents=[
            {
                "name": "writer",
                "description": ("Writes ONE content piece from /content/plan.md to "
                                "/content/drafts/<slug>.md. Give it the piece's slug; "
                                "start one task per piece."),
                "system_prompt": WRITER_PROMPT + brand,
                "tools": tb.get("search", "extract"),
                "middleware": task_limits(
                    max_model_calls=config.MAX_WRITER_MODEL_CALLS,
                    tool_limits={"tavily_search": config.MAX_FACT_LOOKUPS,
                                 "tavily_extract": config.MAX_FACT_LOOKUPS}),
            },
            {
                "name": "editor",
                "description": ("Checks and fixes ONE existing draft in place (facts, plan, "
                                "brand, format, language) and sets its Status. Give it the "
                                "draft's path; start one task per draft."),
                "system_prompt": EDITOR_PROMPT + brand,
                # An explicit empty list: only the built-in file tools, none of the lead's.
                "tools": [],
                "middleware": task_limits(max_model_calls=config.MAX_EDITOR_MODEL_CALLS),
            },
        ],
    )
