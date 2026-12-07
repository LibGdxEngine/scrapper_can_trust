"""Run an agent: chat loop, human questions, retry, browser launch."""

import asyncio
import contextlib
import uuid
from pathlib import Path

from langgraph.types import Command
from stagehand import Stagehand, local_browser

from marketing.core.models import make_model
from marketing.core.settings import BROWSER_HEADLESS, PROFILE_DIR
from marketing.core.tracker import RunTracker


async def answer_interrupts(interrupts, ask) -> Command:
    """Answer every pending ask_human question and return the resume command.

    Two researchers can run at the same time and each ask a question, so
    several questions may be pending. LangGraph then needs one answer per
    question, keyed by its interrupt id; a single plain answer is rejected.

    Args:
        interrupts: result["__interrupt__"] from the agent.
        ask: async function (question text, number, total) -> answer text.
    """
    answers = {}
    for n, item in enumerate(interrupts, 1):
        answers[item.id] = await ask(str(item.value), n, len(interrupts))
    return Command(resume=answers)


async def _ask_in_terminal(question: str, n: int, total: int) -> str:
    label = f" ({n} of {total})" if total > 1 else ""
    print(f"\nAgent needs you{label}: {question}")
    return await asyncio.to_thread(input, "Reply (or 'done'): ")


async def chat(agent, before_request=None, *, new_thread_each_request=False):
    """Talk to `agent` until the user types exit.

    before_request: optional zero-argument function run at the start of each
        user request (e.g. to archive old reports, forget old keyword lookups).
    new_thread_each_request: True = every request starts a fresh conversation,
        so the agent does not refer back to reports that were archived away.
        False = one thread for the whole session, so follow-ups work.
    """
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    while True:
        message = (await asyncio.to_thread(input, "\nYou (or 'exit'): ")).strip()
        if message.lower() in {"exit", "quit", ""}:
            break
        if before_request:
            before_request()
        if new_thread_each_request:
            config = {"configurable": {"thread_id": str(uuid.uuid4())}}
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
                    pending = await answer_interrupts(result["__interrupt__"], _ask_in_terminal)
                    continue
                print("\n" + result["messages"][-1].text)
                break
        finally:
            print(tracker.summary())  # printed even if the run fails midway


@contextlib.asynccontextmanager
async def open_browser(downloads_dir: Path, profile_dir: Path = PROFILE_DIR):
    """Launch the local Chrome with `profile_dir` and yield a Stagehand for it.

    The default is the shared profile (your own logins), as the test runner
    uses; runner.run passes the client's own profile (Workspace.browser_profile).
    MARKETING_BROWSER_HEADLESS=1 runs it without a window.
    """
    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    browser = await local_browser.launch(
        headless=BROWSER_HEADLESS,
        user_data_dir=profile_dir,
        preserve_user_data_dir=True,
        downloads_path=downloads_dir,
        accept_downloads=True,
    )
    try:
        yield await Stagehand.create(browser=browser)
    finally:
        await browser.close()  # releases the Browserbase session


def archive_for_request(workspace, folder: str | None) -> Path | None:
    """Move `folder` (e.g. "research") to archive/ and recreate it empty; return where.

    Each research request is a new topic: a researcher that finds an old
    report treats it as its own interrupted work and continues it.
    """
    if not folder:
        return None
    moved = workspace.archive(folder)
    if moved:
        # Recreate it empty: parallel writes into a missing folder race on
        # Windows (see workspace.file_access).
        (workspace.root / folder).mkdir()
    return moved


async def run(agent_module, config_module, workspace, *, use_browser: bool,
              model_name: str | None):
    """Run one agent for one client's workspace, in an interactive chat.

    Raises workspace.RunLocked if this agent is already running for this client.
    """
    with workspace.run_lock(config_module.NAME):
        await _run_locked(agent_module, config_module, workspace,
                          use_browser=use_browser, model_name=model_name)


async def _run_locked(agent_module, config_module, workspace, *, use_browser, model_name):
    workspace.ensure()
    if getattr(config_module, "USES_BRAND", False) and not workspace.brand_text().strip():
        print(f"Hint: no brand profile yet. Run: python run.py --intake --client "
              f"{workspace.client}  (or copy marketing/brand_template.md to "
              f"{workspace.root / 'brand.md'} and fill it in). The agent runs without it.")
    folder = config_module.ARCHIVE_EACH_REQUEST
    agent_hook = getattr(agent_module, "on_new_request", None)

    def archive_old_reports():
        if moved := archive_for_request(workspace, folder):
            print(f"Moved old reports to {moved}")

    def before_request():
        # Each request is a new topic: a researcher that finds an old report
        # treats it as its own interrupted work and continues it.
        archive_old_reports()
        if agent_hook:
            agent_hook()

    archive_old_reports()  # before the build: leftovers from an earlier session
    model = make_model(model_name or config_module.MODEL)
    chat_options = {"before_request": before_request,
                    "new_thread_each_request": bool(folder)}
    if not use_browser:
        await chat(agent_module.build_agent(root=workspace.root, model=model), **chat_options)
        return
    async with open_browser(workspace.downloads, workspace.browser_profile) as stagehand:
        await chat(agent_module.build_agent(root=workspace.root, model=model,
                                            stagehand=stagehand), **chat_options)
