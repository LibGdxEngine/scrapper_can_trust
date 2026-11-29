"""Run an agent: chat loop, human questions, retry, browser launch."""

import asyncio
import contextlib
import uuid
from pathlib import Path

from langgraph.types import Command
from stagehand import Stagehand, local_browser

from marketing.core.models import make_model
from marketing.core.settings import PROFILE_DIR
from marketing.core.tracker import RunTracker


async def chat(agent, before_request=None):
    """Talk to `agent` until the user types exit.

    before_request: optional zero-argument function run at the start of each
        user request (e.g. to forget the previous request's keyword lookups).
    """
    config = {
        "configurable": {"thread_id": str(uuid.uuid4())}
    }  # one thread for the whole session
    while True:
        message = (await asyncio.to_thread(input, "\nYou (or 'exit'): ")).strip()
        if message.lower() in {"exit", "quit", ""}:
            break
        if before_request:
            before_request()  # e.g. a new request may legitimately repeat old lookups
        tracker = RunTracker()  # fresh step log + cost totals for each request
        run_config = {**config, "callbacks": [tracker]}
        pending = {"messages": [{"role": "user", "content": message}]}
        try:
            while True:
                try:
                    result = await agent.ainvoke(pending, run_config)
                except Exception as exc:  # e.g. network error after the SDK's own retries
                    print(f"\nRun failed: {type(exc).__name__}: {exc}")
                    choice = await asyncio.to_thread(
                        input, "Retry from the last checkpoint? (retry / stop): "
                    )
                    if choice.strip().lower() != "retry":
                        break
                    # None = continue from the last saved checkpoint of this thread.
                    # Researchers then continue their partly saved report files.
                    pending = None
                    continue
                if "__interrupt__" in result:
                    print(f"\nAgent needs you: {result['__interrupt__'][0].value}")
                    answer = await asyncio.to_thread(input, "Reply (or 'done'): ")
                    pending = Command(resume=answer)
                    continue
                print("\n" + result["messages"][-1].text)
                break
        finally:
            print(tracker.summary())  # printed even if the run fails midway


@contextlib.asynccontextmanager
async def open_browser(downloads_dir: Path):
    """Launch the local Chrome (shared profile) and yield a Stagehand for it."""
    browser = await local_browser.launch(
        headless=False,
        user_data_dir=PROFILE_DIR,
        preserve_user_data_dir=True,
        downloads_path=downloads_dir,
        accept_downloads=True,
    )
    try:
        yield await Stagehand.create(browser=browser)
    finally:
        await browser.close()  # releases the Browserbase session


async def run(agent_module, config_module, workspace, *, use_browser: bool,
              model_name: str | None):
    """Run one agent for one client's workspace, in an interactive chat."""
    workspace.ensure()
    if getattr(config_module, "USES_BRAND", False) and not workspace.brand_text().strip():
        print(f"Hint: no brand profile yet. Copy marketing/brand_template.md to "
              f"{workspace.root / 'brand.md'} and fill it in (the agent runs without it).")
    if config_module.ARCHIVE_ON_START:
        moved = workspace.archive(config_module.ARCHIVE_ON_START)
        if moved:
            print(f"Moved old reports to {moved}")
    model = make_model(model_name or config_module.MODEL)
    before_request = getattr(agent_module, "on_new_request", None)
    if not use_browser:
        await chat(agent_module.build_agent(root=workspace.root, model=model),
                   before_request=before_request)
        return
    async with open_browser(workspace.downloads) as stagehand:
        await chat(agent_module.build_agent(root=workspace.root, model=model,
                                            stagehand=stagehand),
                   before_request=before_request)
