import asyncio
import os
import shutil
import uuid
from datetime import date, datetime

from dotenv import load_dotenv

load_dotenv()

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langchain_anthropic import ChatAnthropic
from langchain_core.tools import tool
from langchain_stagehand import StagehandMiddleware
from stagehand import Stagehand, local_browser
from langchain_tavily import TavilyExtract, TavilySearch
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, interrupt
from pathlib import Path

from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware
from research_tools import (
    google_suggest,
    make_check_links,
    make_read_spreadsheet,
    reset_suggest_cache,
)
from run_tracker import RunTracker

BASE_DIR = Path(__file__).resolve().parent
PROFILE_DIR = BASE_DIR / "chrome-profile"
OUTPUT_DIR = Path(os.getenv("RESEARCH_OUTPUT_DIR", BASE_DIR / "output"))
OUTPUT_DIR.mkdir(exist_ok=True)
# Browser downloads go inside OUTPUT_DIR so the agent's file tools can reach them
# (the agent sees this folder as /downloads/).
DOWNLOAD_DIR = OUTPUT_DIR / "downloads"
DOWNLOAD_DIR.mkdir(exist_ok=True)
RESEARCH_DIR = OUTPUT_DIR / "research"
ARCHIVE_DIR = OUTPUT_DIR / "archive"

# Settings (environment variables override the defaults).
DEFAULT_MODEL = os.getenv("RESEARCH_MODEL", "claude-sonnet-5-5")
USE_BROWSER = os.getenv("RESEARCH_BROWSER", "1") != "0"

# Hard limits per researcher task; they survive a crash + retry (the prompts ask for less).
MAX_BROWSER_SCRIPTS = 20
MAX_MODEL_CALLS = 60
MAX_SUGGEST_CALLS = 15  # keyword researcher's google_suggest calls


def archive_old_research() -> None:
    """Move reports from an earlier session to output/archive/<timestamp>/.

    Researchers read existing reports in /research/ to avoid repeating work,
    so leftovers from another topic would mislead them.
    """
    if RESEARCH_DIR.exists() and any(RESEARCH_DIR.iterdir()):
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        ARCHIVE_DIR.mkdir(exist_ok=True)
        shutil.move(str(RESEARCH_DIR), str(ARCHIVE_DIR / stamp))
        print(f"Moved old reports to {ARCHIVE_DIR / stamp}")

SYSTEM_PROMPT = """You control a real browser on behalf of a user.
If you see a CAPTCHA, an "I'm not a robot" check, a login wall, or any page
that blocks automated access:
- Do NOT try to solve or bypass it, and do NOT switch to another site.
- Call the ask_human tool, say which site and what you see, and wait.
- After the human replies, take a new snapshot and continue the task.
"""

TODAY = date.today().isoformat()  # set when the script starts

DATE_RULES = f"""
Today's date is {TODAY}.
- For every price, fee, statistic, or rule, write the date it applies from or
  the date its source was published, e.g. "(as of 2026-10)". If you cannot find
  a date, write [DATE UNKNOWN].
- Flag sources older than 12 months as possibly outdated.
- A source that claims a date after today is suspect: re-check the URL and the
  title before you use it.
"""

# Tags stay in English in every report language, so they are easy to search for.
MARKERS = """
Markers (always in English, whatever the report language):
- [UNVERIFIED]: you could not confirm it from a reliable source.
- [DATE UNKNOWN]: you could not find when it was published or applies from.
- [SELF-CLAIM]: a company says it about itself.
- [ESTIMATE]: a rough figure from a tool or model (e.g. a free keyword tool's
  search volume), not a measured fact.
"""

REPORT_RULES = DATE_RULES + MARKERS + """
Rules for every report:
- Start by reading /research/request.md. It holds the goal, product, market,
  report language, and the decision this research supports. Stay inside that
  scope.
- Read any report that already exists in /research/ before you start. Do not
  research again what another report already covers; link to it instead,
  e.g. "see /research/competitors.md".
- If YOUR report file already exists, an earlier attempt was interrupted:
  continue from it instead of starting over.
- Save early and often. Create your report file with write_file as soon as
  you have the first findings, then update it after each section. A crash
  must never lose more than one section of work.
- Research only what your role owns (listed above). If you find something
  that belongs to another role, add one line about it under "Notes for other
  researchers" at the end of your report and move on.
- Use the tavily_search tool to find pages. Use the browser only to open
  specific URLs, never to open a search engine.
- If a page comes back empty or nearly empty (common on JavaScript-heavy
  pages), read it with tavily_extract instead.
- Browser budget: about 15 browser actions in total. The browser is slow;
  use it only for pages search and tavily_extract cannot read, such as
  official directories, registries, or downloads. Write one browser script
  that checks several items, instead of one script per item, and do not retry
  the same page more than twice. When a tool says its limit is reached, stop
  researching and finish your report with what you have.
- Prefer primary sources over sellers' blogs and listicles: official
  statistics offices, regulators and government sites, company filings,
  industry associations, the company's own pricing pages, and official
  platform documentation. Say which kind each source is.
- When the official source is a downloadable file (a price list, rate card,
  report, CSV, PDF), download it in the browser and find it with ls on
  /downloads/. Read spreadsheets (.xlsx, .csv) with read_spreadsheet, using
  `contains` to pick rows (e.g. a country or product). Read PDFs and images
  with read_file.
- If you see a CAPTCHA, robot check, or login wall, do not try to bypass it.
  Call ask_human: name the site and what you see, and ask the human to solve
  it or log in in the open browser window, then reply "done". After the reply,
  reload the page and continue. If the reply is "skip", mark what you could
  not check as [UNVERIFIED].
- Write the report in the report language from /research/request.md, in
  Markdown. Keep company names, product names, and quoted search phrases in
  their original language.
- Every fact needs its source URL next to it. If you could not verify
  something, mark it [UNVERIFIED] instead of guessing. Never invent prices or
  numbers.

Report shape (keep it under about 150 lines):
1. "Key findings": at most 7 bullets, the most useful facts first.
2. The body for your role. Use tables where you compare things.
3. "Unknowns": what you could not verify, and how someone could check it.
4. "Notes for other researchers" (only if needed).

- Make sure the final, complete report is saved to the path you were given.
- Your final message is only: the file path + a 3-line summary.
"""

AUDIENCE_PROMPT = """You research the buyers in a market.
You own: market size and trends, customer segments (businesses or consumers),
their problems and goals, objections before buying, buying criteria, the
exact words they use, where they spend time (online and offline), and laws or
rules that affect buyers.
You do NOT own: the list of competitors or providers, their prices or fees,
or search keywords. Leave those to the other researchers.
For market size, prefer official statistics and industry reports, and say how
each figure was measured (revenue, units, users, or an estimate).
""" + REPORT_RULES

COMPETITOR_PROMPT = """You research the companies selling in a market.
You own: who the main competitors are (5 unless the request needs more or
fewer; say how you chose them), what they sell, all prices and fees (including
fees set by platforms, marketplaces, or regulators that the product depends
on), current offers, main selling message, which channels they are active on,
and their ads.
You do NOT own: customer segments, buyer objections, or search keywords.

For ads, use the public ad transparency libraries that fit the market, such as
the Meta Ad Library, the Google Ads Transparency Center, or the TikTok Ads
Library. Check each competitor once per library you use, at most 3 scrolls;
note what you saw, do not scrape every ad. If no library fits, say so.

Compare competitors in one table with these columns:
Name | Based in | What they sell | Lowest published price (as of) |
Claimed status or certification | Claim checked? (where + URL / no) |
Active channels | Source
If an official directory, registry, or certification list exists for a claim
(for example a platform's partner directory, a licensing register, or a
company registry), check each competitor's claim there.
""" + REPORT_RULES

KEYWORD_PROMPT = """You research how people search in a market.
You own: the main keywords, long-tail questions people ask, the intent behind
each (information, comparison, purchase), how people phrase them (including
local dialect or slang, if the market has it), and who shows up for them.
Group them by intent.
You do NOT own: prices, competitor profiles, or customer segments. Mention a
competitor only to say it ranks for a keyword.
How to work (plan first, then look up once):
1. Before any lookup, write a short list of 4-8 seed terms that cover the
   product's main angles, in each language of the market.
2. Look each seed up once with google_suggest, with all its modifiers in the
   same call (question words, "price", "best", "vs", local words). Set its
   language and country to the market's (from /research/request.md). The
   tool will not repeat a lookup it has already done; reuse earlier results
   instead of asking again.
3. Only add a new seed if results show an angle your list missed. You have
   about 12 google_suggest calls in total.
Mark each keyword as [AC] (seen in Google autocomplete) or [WEB] (from web
pages only).

Search volumes: autocomplete shows what people type, not how many. You may
give a volume only if you read it in a named keyword tool (for example a free
view of Ubersuggest, Ahrefs, Semrush, or Google Keyword Planner) in this
session. Write the tool, the country, and the date next to it, and mark it
[ESTIMATE]; free tools are rough and often outdated. Never give a volume from
memory or from a blog post. Look up volumes for at most 10 key terms, using
at most 5 browser scripts for keyword tools in total, and only for terms
that matter to the decision. Check several terms in one script where the
tool allows it.
""" + REPORT_RULES

MAIN_PROMPT = DATE_RULES + MARKERS + """
You lead market research for any product, service, or industry. For each
request:

1. Understand the request before any research.
   Work out these five things from the user's message:
   - Goal: one of
     BUYING    - choosing a provider, product, or supplier;
     SELLING   - marketing or positioning the user's own product;
     EXPLORING - sizing a market or deciding whether to enter it;
     or something else (say what).
   - Product: what is being bought, sold, or studied, with price and offer if
     the user sells it.
   - Market: country or region (or global), city if it matters, and the
     languages buyers use.
   - Report language: the language the user wants the reports in. If they do
     not say, use the language of their message.
   - Decision: what the user will decide with this research.
   If any of them is missing or unclear, call ask_human ONCE with all your
   questions in one numbered list. Suggest a likely answer for each, so the
   user can just confirm. Do not start research until you have the answers.

2. Save the answers to /research/request.md (short, in English): goal,
   product, market, report language, decision, and anything the user wants
   left out.

3. Choose the researchers the decision needs. Skip one only when its area
   cannot change the decision (e.g. search keywords rarely matter for a
   one-off supplier choice), and say in the brief why you skipped it.
   Delegate with the task tool, one subagent at a time, in this order:
   - audience-researcher   -> /research/audience.md
   - competitor-researcher -> /research/competitors.md
   - keyword-researcher    -> /research/keywords.md
   Tell each one to read /research/request.md first, and give it the file
   path to save to. Do not set a different report language in your
   instructions. Later researchers read the earlier reports, so do not
   repeat earlier findings in your instructions.

4. Read the reports, then run check_links on each one.
   - BROKEN link: do not use the claim it supports in the brief, or mark it
     [UNVERIFIED].
   - Blocked or timeout: keep the claim, but do not rely on it alone for a
     key fact.
   - A year after today: treat the claim as suspect until another source
     confirms it.

5. Write /research/brief.md in the report language, under about 120 lines.
   Keep source URLs and dates. Fit the sections to the goal:
   - BUYING: a direct answer to the user's question, a comparison table of
     the options, how to check each option's claims, the risks, and a
     recommendation for each type of buyer.
   - SELLING: the target audience, the top competitors and how to beat them,
     the best keywords, and 5 content or positioning opportunities
     competitors miss.
   - EXPLORING: market size and growth (with how each figure was measured),
     the main segments, who leads and how crowded it is, barriers to entry
     (rules, costs, channels), and a go / no-go view with the reasons.
   - Anything else: choose sections that answer the user's decision.
   End with what is still unknown, then a one-line link check result per
   report (e.g. "competitors.md: 60 links, 57 ok, 2 blocked, 1 broken").

6. Reply in the report language with a short summary and the file paths.
Do not do the research yourself.
""" + SYSTEM_PROMPT


@tool
def ask_human(question: str) -> str:
    """Pause and ask the human for help. Use this to clarify the request
    before research, and for CAPTCHAs, robot checks, logins, or anything that
    needs a person. Returns the human's reply."""
    return interrupt(question)


async def chat(agent):
    config = {
        "configurable": {"thread_id": str(uuid.uuid4())}
    }  # one thread for the whole session
    while True:
        message = (await asyncio.to_thread(input, "\nYou (or 'exit'): ")).strip()
        if message.lower() in {"exit", "quit", ""}:
            break
        reset_suggest_cache()  # a new request may legitimately repeat old lookups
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


def make_model(name: str | None = None) -> ChatAnthropic:
    """The chat model. RESEARCH_MODEL overrides the default (e.g. a cheaper model for tests)."""
    # The SDK retries connection errors, 429s and 5xx with backoff (default 2).
    return ChatAnthropic(model=name or DEFAULT_MODEL, max_retries=6)


def build_agent(model=None, stagehand=None, output_dir: Path = OUTPUT_DIR,
                tool_wrapper=None, checkpointer=None):
    """Build the research agent.

    Args:
        model: a chat model; defaults to make_model().
        stagehand: a Stagehand instance for the browser, or None for no browser
            (tests: the agent falls back to tavily_extract).
        output_dir: the folder the agent sees as "/" (reports, downloads).
        tool_wrapper: optional function applied to the paid / network tools
            (Tavily search and extract, google_suggest), e.g. a disk cache.
        checkpointer: defaults to a fresh InMemorySaver.
    """
    model = model or make_model()
    wrap = tool_wrapper or (lambda t: t)
    output_dir = Path(output_dir)
    search = wrap(TavilySearch(max_results=5))  # one instance shared by all agents
    # "advanced" renders JavaScript pages; costs more Tavily credits than "basic".
    extract = wrap(TavilyExtract(extract_depth="advanced"))
    suggest = wrap(google_suggest)
    check_links = make_check_links(output_dir)
    research_tools = [search, extract, ask_human, make_read_spreadsheet(output_dir)]

    def browser_middleware():
        return [StagehandMiddleware(stagehand=stagehand)] if stagehand else []

    def researcher_middleware(extra=()):
        """Browser plus hard limits, so one researcher cannot run away with time and money."""
        limits = [
            # Last-resort stop. Reports are saved as they go, so little is lost.
            ModelCallLimitMiddleware(thread_limit=MAX_MODEL_CALLS, exit_behavior="end"),
            *extra,
        ]
        if stagehand:
            # "run" is Stagehand's browser-script tool. After the limit the
            # model gets an error for that tool but can still write its report.
            limits.insert(0, ToolCallLimitMiddleware(
                tool_name="run", thread_limit=MAX_BROWSER_SCRIPTS, exit_behavior="continue"))
        return browser_middleware() + limits

    return create_deep_agent(
        tools=[ask_human, check_links],
        system_prompt=MAIN_PROMPT,
        model=model,
        middleware=browser_middleware(),
        checkpointer=checkpointer or InMemorySaver(),
        # Write files to disk under output_dir instead of in-memory agent state.
        # virtual_mode=True maps "/research/x.md" -> <output_dir>/research/x.md
        # and blocks paths outside output_dir.
        backend=FilesystemBackend(root_dir=output_dir, virtual_mode=True),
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
                "tools": research_tools + [suggest],
                "middleware": researcher_middleware(extra=[
                    ToolCallLimitMiddleware(tool_name="google_suggest",
                                            thread_limit=MAX_SUGGEST_CALLS,
                                            exit_behavior="continue"),
                ]),
            },
        ],
    )


async def main():
    archive_old_research()
    if not USE_BROWSER:
        await chat(build_agent())
        return
    browser = await local_browser.launch(
        headless=False,
        user_data_dir=PROFILE_DIR,
        preserve_user_data_dir=True,
        downloads_path=DOWNLOAD_DIR,
        accept_downloads=True,
    )
    try:
        stagehand = await Stagehand.create(browser=browser)
        await chat(build_agent(stagehand=stagehand))
    finally:
        await browser.close()  # releases the Browserbase session


if __name__ == "__main__":  # importing this module (e.g. from tests) does not start a run
    asyncio.run(main())
