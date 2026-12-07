"""The ads agent: a lead, a campaign planner, one operator per ad platform, a verifier."""

from pathlib import Path

from deepagents import FilesystemPermission, create_deep_agent
from langgraph.checkpoint.memory import InMemorySaver

from marketing.agents.ads import config
from marketing.agents.ads.launch import (
    BrowserTurns,
    LaunchLedger,
    PublishGuard,
    make_request_launch_approval,
)
from marketing.agents.ads.platforms import PLATFORMS
from marketing.agents.ads.prompts import (
    HELPER_PROMPT,
    PLANNER_PROMPT,
    VERIFIER_PROMPT,
    lead_prompt,
    operator_prompt,
)
from marketing.core.limits import lead_limits, task_limits, worker_middleware
from marketing.core.models import make_model
from marketing.core.workspace import file_access
from marketing.tools import Toolbox
from marketing.tools.upload import make_attach_file


def writes_only(*paths: str) -> list[FilesystemPermission]:
    """deepagents permissions: read anything, write only these paths (globs allowed).

    Each role writes its own files only. That is what makes the launch gate's
    question "has the verifier checked this?" mean something: nobody but the
    verifier can create or touch /ads/checks/. The backend from file_access
    still refuses everything outside /ads/, dot-names included.
    """
    rules = [FilesystemPermission(operations=["write"], paths=list(paths))] if paths else []
    return [*rules, FilesystemPermission(operations=["write"], paths=["/**"], mode="deny")]


def build_agent(*, root, model=None, stagehand=None, tool_wrapper=None, checkpointer=None):
    """Build the ads agent.

    Args:
        root: the client folder the agent sees as "/" (research, content,
            assets, ads).
        model: a chat model; defaults to make_model(config.MODEL).
        stagehand: a Stagehand instance for the browser the user signs in to.
            None = plan only: the lead and the planner write /ads/plan.md,
            and there are no operators, no verifier and no launch tool.
        tool_wrapper: optional function applied to the paid / network tools
            (Tavily search and extract), e.g. a disk cache.
        checkpointer: defaults to a fresh InMemorySaver.
    """
    model = model or make_model(config.MODEL)
    root = Path(root)
    tb = Toolbox(root, wrap=tool_wrapper)
    out = config.OUTPUT_FOLDER
    # The client drops images and videos here; the agents read and upload
    # them but cannot write to it (file_access below names only /ads/).
    (root / config.ASSETS_FOLDER).mkdir(parents=True, exist_ok=True)

    lead_tools = tb.get("ask_human")
    lead_middleware = lead_limits(max_tasks=config.MAX_TASKS)
    subagents = [
        {
            # deepagents adds a "general-purpose" subagent with ALL of the
            # lead's tools (here: the launch approval) and none of its limits,
            # unless one with that name is given. This one only reads files.
            "name": "general-purpose",
            "description": ("Searches and reads the client's files for you when that takes "
                            "many steps. It has no browser, writes nothing, and cannot ask "
                            "the human anything."),
            "system_prompt": HELPER_PROMPT,
            "tools": [],
            "permissions": writes_only(),
            "middleware": task_limits(max_model_calls=config.MAX_PLANNER_MODEL_CALLS),
        },
        {
            "name": "campaign-planner",
            "description": ("Writes or changes /ads/plan.md from /ads/request.md and the "
                            "research files. It has no browser. For changes, give it exactly "
                            "what to change."),
            "system_prompt": PLANNER_PROMPT,
            "tools": tb.get("search", "extract"),
            "permissions": writes_only(f"/{out}/plan.md"),
            "middleware": task_limits(
                max_model_calls=config.MAX_PLANNER_MODEL_CALLS,
                tool_limits={"tavily_search": config.MAX_PLANNER_LOOKUPS,
                             "tavily_extract": config.MAX_PLANNER_LOOKUPS}),
        },
    ]

    if stagehand:
        # One ledger for the whole agent: the lead's tool opens the gate for a
        # platform, that platform's operator's guard reads it, and the lead's
        # BrowserTurns closes it when the operator's task returns.
        ledger = LaunchLedger(root, valid_minutes=config.APPROVAL_MINUTES)
        lead_tools = lead_tools + [make_request_launch_approval(
            root, ledger, output_folder=out, max_daily_budget=config.MAX_DAILY_BUDGET,
            budget_currency=config.BUDGET_CURRENCY)]
        for platform in PLATFORMS.values():
            subagents.append({
                "name": platform.operator,
                "description": (f"Works in {platform.label} in the browser, on ONE campaign "
                                f"from /ads/plan.md. Give it a MODE (BUILD, FIX, LAUNCH, "
                                f"PAUSE or REPORT) and the campaign's name. Writes "
                                f"/{out}/build/{platform.key}.md. One browser task at a time."),
                "system_prompt": operator_prompt(platform),
                "tools": tb.get("ask_human") + [make_attach_file(
                    root, stagehand, folder=config.ASSETS_FOLDER,
                    allowed_domains=platform.domains)],
                "permissions": writes_only(f"/{out}/build/{platform.key}.md",
                                           f"/{out}/reports/{platform.key}-*.md"),
                "middleware": worker_middleware(
                    stagehand, max_model_calls=config.MAX_OPERATOR_MODEL_CALLS,
                    max_browser_scripts=config.MAX_OPERATOR_BROWSER_SCRIPTS,
                    extra=[PublishGuard(ledger, platform=platform.key, who=platform.operator)]),
            })
        subagents.append({
            "name": "campaign-verifier",
            "description": ("Reads ONE campaign on its platform in the browser and compares "
                            "it with the plan; changes nothing. Give it the platform key, the "
                            "campaign's name, and CHECK SETTINGS or CHECK STATUS. Writes "
                            f"/{out}/checks/<platform key>.md (settings) or "
                            f"<platform key>-status.md. One browser task at a time."),
            "system_prompt": VERIFIER_PROMPT,
            "tools": tb.get("ask_human"),
            "permissions": writes_only(f"/{out}/checks/*.md"),
            "middleware": worker_middleware(
                stagehand, max_model_calls=config.MAX_VERIFIER_MODEL_CALLS,
                max_browser_scripts=config.MAX_VERIFIER_BROWSER_SCRIPTS,
                # platform=None: no approval ever lets the verifier publish.
                extra=[PublishGuard(ledger, platform=None, who="campaign-verifier")]),
        })
        lead_middleware = lead_middleware + [BrowserTurns(
            ledger, operators={p.operator: p.key for p in PLATFORMS.values()},
            browser_agents=[*(p.operator for p in PLATFORMS.values()), "campaign-verifier"])]

    # Files on disk under root ("/ads/plan.md" -> <root>/ads/plan.md). The
    # backend lets nobody write outside /ads/; the permissions narrow each
    # role to its own files (the lead's are the top-level ones).
    access = file_access(root, out, subfolders=(f"{out}/build", f"{out}/checks", f"{out}/reports"))
    return create_deep_agent(
        tools=lead_tools,
        system_prompt=lead_prompt(with_browser=bool(stagehand)),
        model=model,
        # The lead has no browser: every platform action goes through an
        # operator, whose guard holds the launch gate.
        middleware=lead_middleware,
        checkpointer=checkpointer or InMemorySaver(),
        backend=access["backend"],
        permissions=writes_only(f"/{out}/request.md", f"/{out}/summary.md"),
        subagents=subagents,
    )
