# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Marketing agents built on `deepagents` / LangGraph with Claude models. Each agent is a lead agent that delegates to subagents and writes Markdown reports into one client's folder. Three agents exist: `research` (audience, competitor and keyword researchers, then a brief), `content` (a writer per piece, an editor per draft) and `ads` (a campaign planner, one browser operator per ad platform, a verifier; it builds campaigns from the research in the client's own ad accounts). They run from a terminal chat (`run.py`) or from a multi-user web app (`marketing/web`); `ads` is terminal-only.

## Commands

Windows, PowerShell, virtualenv in `.venv` (Python 3.15). There is no build step.

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt   # versions are pinned
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt   # ruff and mypy

# Lint and types (configured in pyproject.toml). mypy checks only the modules
# listed under [tool.mypy] files; add a new module there when you create it.
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m mypy

# Offline tests: no API calls, dummy keys set in tests/conftest.py (~1 minute)
.venv\Scripts\python.exe -m pytest tests -q
.venv\Scripts\python.exe -m pytest tests/test_wiring.py -q
.venv\Scripts\python.exe -m pytest tests/test_wiring.py::test_name -q

# Run an agent interactively (needs .env; spends money)
.venv\Scripts\python.exe run.py --list
.venv\Scripts\python.exe run.py --intake --client acme        # questions -> clients/acme/brand.md
.venv\Scripts\python.exe run.py research --client acme
.venv\Scripts\python.exe run.py content --client acme --model claude-haiku-5-5
.venv\Scripts\python.exe run.py ads --client acme             # opens Chrome; you sign in and approve
.venv\Scripts\python.exe run.py ads --client acme --no-browser   # plan only: clients/acme/ads/plan.md
.venv\Scripts\python.exe run.py research --client acme --no-browser

# Web app, http://127.0.0.1:8000
.venv\Scripts\python.exe -m marketing.web
```

`.env` holds `ANTHROPIC_API_KEY`, `TAVILY_API_KEY` and `BROWSERBASE_API_KEY` (no code reads the last one by name; it is there for Stagehand). The web app sets `Secure` session cookies by default; `MARKETING_WEB_SECURE_COOKIES=0` allows them over plain HTTP for local testing.

### Live case runs (real model calls, cost money)

`tests/run_cases.py` is not a pytest file. It runs an agent on the cases in `tests/cases/<agent>.yaml` and scores the output files with `tests/checks.py` (research), `tests/checks_content.py` (content) or `tests/checks_ads.py` (ads). The ads cases are plan-only: `--browser` is ignored for an agent whose config sets `BROWSER_IN_CASE_RUNS = False`, because its browser works in real ad accounts.

```powershell
.venv\Scripts\python.exe tests/run_cases.py --list [--agent content]
.venv\Scripts\python.exe tests/run_cases.py --cases coffee-germany-exploring,vague-request
.venv\Scripts\python.exe tests/run_cases.py --agent content
.venv\Scripts\python.exe tests/run_cases.py --model claude-sonnet-5-5 --browser   # gold run
```

The default is cheap mode: Haiku, no browser, 3 Tavily results with basic extraction, and Tavily answers cached on disk in `tests/.tool_cache/` (`--refresh-cache` ignores it). Output goes to `tests/results/<timestamp>/<case>/` with a `summary.md`. Run these after a prompt change; the pytest suite does not exercise prompts against a model.

## Architecture

### Agent contract

`marketing/core/registry.py` maps a name to a package and imports it by name, so `core` never imports an agent directly. An agent package has three modules:

- `config.py`: constants the runners read: `NAME`, `DESCRIPTION`, `MODEL`, `HAS_BROWSER`, `USE_BROWSER`, `OUTPUT_FOLDER`, `ARCHIVE_EACH_REQUEST`, `USES_BRAND`, and the hard limits.
- `agent.py`: `build_agent(*, root, model=None, stagehand=None, tool_wrapper=None, checkpointer=None)` returning a `create_deep_agent(...)` graph. Every agent accepts the whole signature, even arguments it ignores.
- `prompts.py`: the lead and subagent prompts. Text shared by all agents (date rules, the `[UNVERIFIED]`-style markers, browser wall rules, the fenced brand block) is in `core/prompt_parts.py`.

To add an agent: create the package, add it to `registry.AGENTS`, add `tests/cases/<name>.yaml` and a checks module registered in `CHECKS` in `tests/run_cases.py`, and add a label to `AGENT_LABELS` in `marketing/web/app.py` (the web app refuses agents without one). `ads` has no label on purpose: the user must see the browser window to sign in, and a server-side browser with a shared profile would put every web account into the owner's ad accounts.

### The ads agent and its launch gate

`marketing/agents/ads`. The lead has no browser. `campaign-planner` turns `/ads/request.md` and the research into `/ads/plan.md`; the human approves the plan; then, one platform at a time (there is one browser), a `<key>-ads-operator` builds the campaign unpublished and logs to `/ads/build/<key>.md`, `campaign-verifier` reads it back from the platform into `/ads/checks/<key>.md`, and only then may the lead ask for the launch. `platforms.py` is the platform table: one entry becomes one operator subagent, with its URL, allowed domains and notes. Without a `stagehand` the agent is built with the planner only.

A published campaign spends real money, so the rule "nothing goes live without approval" is held in code as well as in the prompts (`launch.py`), in three parts that share one in-memory `LaunchLedger`:

- `request_launch_approval` (the lead's tool) refuses above `ADS_MAX_DAILY_BUDGET` (in `ADS_BUDGET_CURRENCY`), and refuses unless the verifier's settings check is newer than the build log, its last `Verdict:` line says `MATCHES PLAN`, and it has a `## Money and dates` section. Then it interrupts, showing the lead's numbers next to what the verifier read. Only the reply "approve" opens the gate, for that platform's operator's next task.
- `PublishGuard` (middleware on every operator and on the verifier). While the gate is closed for that agent's platform, a browser `run` call must be a script that only opens and reads pages, or fills followed by at most one click / key press / selection on an element id from a snapshot taken since the last click or script by any agent (the ledger's `page_version`, bumped before and after every step that can change the page, so two clicks sent in one model turn cannot share a snapshot). Anything else is refused with an error to the agent (wizards keep a button's id while its label changes from "Next" to "Publish", so an older label proves nothing). A step whose fresh label looks like publishing or switching on, any switch, and Enter in a form field interrupt and ask the human; any reply but "allow" blocks the step. The decision is cached per tool call id, because the code runs again on resume. The guard also repeats each `snapshot` until two in a row agree (`SETTLE_SECONDS`, `SETTLE_TRIES`): a click returns before a single-page form has drawn its next step. The verifier's guard has no platform, so it never opens.
- `BrowserTurns` (middleware on the lead) serialises browser tasks (one page) and withdraws a platform's approval when its operator's task returns or fails (a task that only pauses for the human keeps it).

Three more things the gate rests on. Each role can write only its own files (`writes_only` in `agent.py`: the verifier alone writes `/ads/checks/`), otherwise any agent could satisfy "the verifier checked this". A `general-purpose` subagent is passed explicitly, because deepagents otherwise adds one holding all of the lead's tools, the launch tool included, and none of its limits. And a running campaign is never edited in place (prompts): on most platforms a saved change takes effect at once with no publish click, so a change means pause, fix, check, approval, launch.

Approvals live in memory only, so a restart closes every gate; `<client>/ads-approvals.jsonl` is the record, at the folder root where no agent can write. The guard judges by labels, so a control with an unusual name can get past it: the ad account's own spending limit is the last line of defence. `tests/test_ads_wiring.py` holds the gate's tests; when you change `launch.py`, break the property on purpose and check that a test fails. `tools/upload.py` `attach_file` exists because the `run` tool's `setInputFiles()` takes no file paths; it uploads through Stagehand's Python client, only from `/assets/` and only to a page on the platform's domains.

### Three drivers of the same loop

`core/runner.py` (terminal chat), `web/jobs.py` (background asyncio task per run) and `tests/run_cases.py` (scripted cases) each call `build_agent` and drive the same loop: `ainvoke`, answer any `__interrupt__` through `runner.answer_interrupts`, and on an exception resume from the last checkpoint by invoking with `None`. A change to run behaviour usually has to be made in all three. They also share `runner.open_browser` and `runner.archive_for_request`.

`ask_human` is a LangGraph `interrupt`. Subagents run in parallel, so several questions can be pending at once and the resume value must be a dict keyed by interrupt id; `answer_interrupts` builds it.

### Workspace: the client folder is the agent's "/"

`core/workspace.py`. `Workspace(client)` is `clients/<client>/`; the name is restricted to `[a-z0-9][a-z0-9_-]*` so it can never be a path. Agents get it through `file_access(root, *folders)`, which returns the `backend` and `permissions` arguments for `create_deep_agent`: read anything in the folder, write only inside the named top-level folders. Two layers enforce this, because the deepagents permission globs do not match dot-names: the permission rules, and `WriteOnlyBackend`, which also refuses dot-names and carries a Windows long-path workaround. `file_access` creates the folders up front, since parallel writes into a folder that does not exist yet race on Windows.

Files inside a client folder are the interface between agents:

- `brand.md`: the client intake (`core/intake.py`, asked in the terminal or the web form; headings match `marketing/brand_template.md`). The content agent copies it into all three of its prompts at build time; the research lead reads it as a file.
- `research/`: `request.md`, `audience.md`, `competitors.md`, `keywords.md`, `brief.md`. Moved to `archive/<timestamp>/` at the start of every research request, which also starts a fresh thread, because a researcher treats an existing report as its own interrupted work.
- `content/`: `request.md`, `plan.md`, `drafts/<slug>.md`. Never archived; the content agent keeps one thread per session so follow-ups work.
- `assets/`: the client's images and videos for ads. Agents read and upload them, never write them.
- `ads/`: `request.md`, `plan.md`, `build/<platform>.md`, `checks/<platform>.md` (settings check, read by the launch gate), `checks/<platform>-status.md`, `reports/`, `summary.md`. Never archived: campaigns run for weeks and follow-ups (launch, pause, report) need the plan and the logs.
- `ads-approvals.jsonl`: every launch question and answer, written by code, not by an agent.
- `.run-<agent>.lock`: an OS file lock, one run of an agent per client.

Chrome profiles hold logins, so they live outside the client folders (`chrome-profiles/<client>/`, or the shared `chrome-profile/`).

### Cost and limits

`core/tracker.py` `RunTracker` is a LangChain callback passed in the run config. Callbacks propagate to subagents, so one tracker totals the model and Tavily cost of a whole request and counts web failures in a row. The model price table `PRICES` is in that file; a model missing from it is counted as $0 (the summary names it), so it never reaches the budget. Add new model ids there.

`core/limits.py` builds every middleware list. Each one starts with `_guards()`: `TodayMiddleware` (appends today's date to the system prompt at call time), `BudgetMiddleware` (stops at `MARKETING_MAX_USD_PER_REQUEST`, default 5) and `OutageMiddleware` (stops after repeated Tavily failures). Both stops read the tracker from the run config, so a run without a tracker has no budget. Call and tool limits use `thread_limit` for subagent tasks (per task, survives a retry) and `run_limit` for the lead's `task` tool (per request); the docstrings in that file explain why, and swapping them breaks one of the two agents.

### Tools

`marketing/tools/__init__.py` `Toolbox` hands tools out by name and builds each once. The paid or network tools (`search`, `extract`, `suggest`) pass through the optional `tool_wrapper`, which is how the case runner puts `tests/tool_cache.py` in front of Tavily. The browser is not a Toolbox tool: it comes from `StagehandMiddleware`, added only when a `stagehand` instance is passed; without it the research agent reads pages with `tavily_extract`.

### Web app

`marketing/web`: FastAPI with Jinja templates and SQLite (`web.db`). `create_app()` is a factory so tests can pass a temp database, a clients folder and a fake model through `manager_options`. Each account gets one workspace, `clients/user<id>/`. Runs live in the server process's memory (log, checkpointer, pending question), so the server must run with one worker and a restart marks unfinished runs as stopped. Limits stack: one active run per user, runs per day per account, a parallel-run semaphore, and a daily spend cap across all accounts on top of the per-request budget. The browser is off in the web app unless `MARKETING_WEB_USE_BROWSER=1`.

### Settings

All settings are environment variables read at import time, each documented where it is read: `core/settings.py` (paths, browser profile mode, headless), `core/limits.py` (budget, outage threshold), each agent's `config.py` (`RESEARCH_MODEL`, `CONTENT_MODEL`, `RESEARCH_BROWSER`, `ADS_MODEL`, `ADS_BROWSER`, `ADS_MAX_DAILY_BUDGET`, `ADS_BUDGET_CURRENCY`, `ADS_APPROVAL_MINUTES`), `tools/web.py` (Tavily result count and depth), and `web/app.py`, `web/jobs.py`, `web/db.py` (`MARKETING_WEB_*`). Modules that call `os.getenv` at import first import `marketing.core.settings` so `.env` is loaded.

## Conventions in this codebase

- Offline tests replace the model with `GenericFakeChatModel` subclasses and the network with `httpx.MockTransport`. They test wiring: which tools, prompts, permissions and limits each agent is built with. A change to `build_agent`, the workspace rules or the limits needs a matching test there.
- Docstrings and comments state why a rule exists (often a specific deepagents or Windows behaviour). Keep that reasoning next to the code when you change it.
- `clients/`, `output/`, `chrome-profile*/`, `web.db`, `tests/results/` and `tests/.tool_cache/` are runtime data and are git-ignored.
- Offline tests cannot reach the network: an autouse fixture in `tests/conftest.py` fails any test that connects to a non-loopback address, and force-sets sentinel values for `OPENROUTER_API_KEY` and `TREG_TOKEN`.
- Every environment variable the code reads is listed in `.env.example`; `tests/test_ground.py` fails when one is missing. Read env names as literals (`os.getenv("NAME", ...)`), or that test cannot see them.
- Files that existed before `pyproject.toml` keep per-file lint ignores there and are not edited for lint. New files get the full rule set.
