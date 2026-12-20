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

### Provider layer

`marketing/providers/` holds every outside provider, chosen by configuration so a model or provider is swapped without code.

- **Models** (`llm.py`). A model is a spec `provider:model`: `anthropic:<id>` or a bare `claude-...` id builds `ChatAnthropic(model=..., max_retries=6)`, the same object as before; `openrouter:<vendor>/<model>` builds `ChatOpenRouter`. `openrouter:anthropic/...` is refused (use `anthropic:`), as is anything else, with the accepted forms in the message. `core/models.make_model` delegates to `build_model`, so `RESEARCH_MODEL`, `CONTENT_MODEL`, `ADS_MODEL` and `run.py --model` take the same specs. Goals name a role (`default`, `fast`, `writer`), resolved at call time by `resolve_role` / `goal_model` from `GOAL_MODEL`, `GOAL_MODEL_FAST`, `GOAL_MODEL_WRITER` (defaults to `GOAL_MODEL`) and the per-goal override `GOAL_MODEL__<GOAL_KEY>`; goal models get `max_tokens=GOAL_MAX_TOKENS`.
- **Prices fail closed** (`prices.py`). `price_for(spec)` reads `MARKETING_MODEL_PRICES` (JSON, USD per million tokens), then the table in `prices.py` (empty: no OpenRouter price is written from memory), then `tracker.PRICES` for Anthropic. `build_model` refuses an `openrouter:` spec without a price, for every agent; a bare `claude-*` id behaves as before priced or not. `require_price` refuses any unpriced spec; goal models always go through it.
- **Tracker** (`core/tracker.py`, additive). A model call is priced by the provider's reported cost (`response_metadata["cost"]`, set by ChatOpenRouter), else by the price of the spec the call asked for (`ls_provider` / `ls_model_name` in the `on_chat_model_start` metadata), else by the name in the response (the older rule). Each call is a `CallCost` in `tracker.calls`; `priced=False` means no price at all, not $0 (`unpriced_calls` counts them). A reply with no usage data and no reported cost is such a call too (source `none`), not a call that never happened. `add_cost` adds treg and image costs; `reserve` returns a `Reservation` (`settle(actual)` for costs the tracker does not see itself, `release()` for model calls, whose cost the callback records) and `committed_usd()` is spent plus reserved.
- **treg** (`treg.py`). `TregClient` calls only the four read endpoints in `ALLOWED_ENDPOINTS` (fixed in code; person-level finders are not in it), sends `X-Treg-Route-Max-Cost` and an `Idempotency-Key` on every call, makes one request per call with no retry, maps treg's error codes to named `TregError` subclasses, and keeps the token out of every message and repr. Item fields are read through candidate-name lists because treg publishes no example response (BLOCKERS.md B1).
- **Images and video** (`image.py`, `video.py`). `IMAGE_PROVIDER` / `VIDEO_PROVIDER` is `openrouter` or `fake`, with no default on purpose. Cost comes from `usage.cost`, else the configured estimate with `cost_reported=False`. Video polls a bounded number of times with an injectable sleep, and the key is sent only to OpenRouter's hosts.

To add a provider: a branch in `parse_spec` and `build_model` (or a new adapter module with an injectable `httpx` transport), its prices, its env names in `.env.example`, and tests on `httpx.MockTransport` with fixtures in `tests/fixtures/providers/`.

### Goals: spec, registry, criteria

A goal is data: one frozen `GoalSpec` (`marketing/goals/spec.py`) in a file under `marketing/goals/definitions/` that exposes `SPEC` (or `SPECS`). The spec names the inputs (a pydantic model, which is also the web form), the executor (`agentic`: one deep agent, optional `Subagent`s; `map`: one small agent per selected upstream record, no subagents), `requires` + `select` (upstream goal, record kind, status filters, an optional predicate, optional inputs naming the upstream run and a key subset), the tools by Toolbox name (explicit, also per subagent), the `ItemSpec` (record kind, pydantic model, key rule, scope `client`/`run`, parent field, source field, complete fields, file fields), the `done` criteria, the limits (`max_steps`, `budget_usd`, `budget_step_usd`, `max_rounds`), the `approval_points` (`BeforeRun`, `Deliver`), the model role and the prompts. Every check that needs only the spec runs in `__post_init__`, so a broken definition fails at import with a message naming the goal. Every callable in a spec must be a module-level function: `spec_hash(spec)` names functions by qualified name plus their source text (line ends normalised; the qualified name alone when the source cannot be read), so the hash is the same in every process and a changed body of a key rule, predicate or payload function makes an unfinished run stale (only the function's own text counts, not what it calls); it covers everything that affects a run (title, description and todo are left out), and the runner compares it on resume.

`marketing/goals/registry.py`: `GoalRegistry.register` adds the checks that need more than one spec: every tool is a Toolbox name with an effect, no goal or subagent lists `ask_human` (an interrupt cannot be resumed after a restart; use an approval point), `requires` names a registered goal whose item kind is the one selected, no duplicate keys or item kinds. `default_registry()` discovers `definitions/*.py` on first use (files starting with `_` are skipped) and registers them upstream-first. Tests build their own `GoalRegistry()`. **Adding a goal is one new file in `definitions/`**; a goal that needs a change to the runner, gate, registry or spec has found a foundation defect (plan, section 5).

`marketing/goals/criteria.py`: each criterion is a frozen `kw_only` dataclass subclass of `Criterion`; its class name is its stable name, its fields are its parameters (hashed), and `check(CheckContext)` returns `passed`, `failed` or `not_checked` with the failing record keys. `not_checked` (a language the code cannot detect, a missing input, no workspace root) is never a pass. A parameter can be a literal or `inputs("name")` / `profile("name")`; a field may be `parent.<field>` (the selected upstream record). `when=Where(field, values)` limits a criterion to some records and `enabled_by="<bool input>"` switches it off. To add a criterion: a subclass with a `description` and `_check`, and tests with passing, failing and `not_checked` records (`tests/test_criteria.py` fails if a criterion in the module is never exercised). `marketing/goals/channels.py` holds the character limits (each with source URL, date read and whether it was verified on an official page), the lead contact types and `validate_contact`, the message-to-contact map (`fitting_channel`) and `lead_key`. `marketing/core/text.py` holds language detection (Arabic by script; English, French, German by stop words; anything else is "cannot check"), the Arabic-aware `normalise_name` / `contains_name`, `normalise_domain` and ASCII `slug`.

Tool effects: `Toolbox.EFFECTS` gives every tool one of `read` (free), `local` (local state only) or `spend` (a paid call). A Toolbox refuses to build if a tool has no effect, and the registry refuses a goal that lists one. There is no effect for sending or publishing on purpose: senders are never tools; the runner calls them after an approval. Every `spend` tool also needs a cost rule in `Toolbox.COSTS` (`tools/metering.py` `ToolCost`: an `estimate(args)` the goal guard reserves before the call and, optionally, the `actual(args, output)` cost after it; a tool that learns its real cost calls `report_cost`), and a Toolbox refuses to build without one, so a paid tool cannot be added that the budget does not see. `Toolbox(root, wrap, extra=..., services=...)`: `extra` adds tools to one instance (name to `ToolDef`; it cannot replace a real tool), which is how tests add toy tools; `services` is what the goal runner hands to tools (`store`, `client`, `goal`, `run_id`, `run_dir`, `image_provider`). The three older agents pass neither and are built as before.

### Goal runner

`marketing/goals/runner.py` `GoalRunner` is the only thing the terminal and the web app call to run a goal. A run is a row in `goal_runs`; every pause, limit and result is database state, so a surface can die and another can go on.

```python
runner = GoalRunner(Store())                       # registry, clients_dir, model_factory, tool_wrapper, image_provider, extra_tools
run = runner.start("acme", "find_leads", {...})     # validates, creates a `queued` row, runs nothing
run = await runner.execute(run.id)                  # one executing segment
approval = runner.pending_approvals(run.id)[0]      # status `waiting_approval`
runner.answer(approval.id, "approve", client="acme")  # applies the answer to the run row, runs nothing
run = await runner.resume(run.id)                   # the same operation as execute
runner.stop(run.id, client="acme")
```

`start` raises `items.StartRefused` (unknown or `spec_only` goal, bad inputs, incomplete profile with the missing fields named, a model role without a price, an upstream selection that cannot be resolved) and `UnfinishedRunExists`. `execute` never raises for a goal-level outcome: it returns the run as `done`, `not_done` (with `reason`: `criteria`, `step_limit`, `budget`, `budget_cap`, `point_refused`, `outage`), `waiting_approval`, `failed` (with `error`), `stopped` or `stale`; it raises `RunStateError` for a finished run and `RunLocked` when another segment holds the lock. Read helpers: `run`, `steps`, `items`, `approvals`, `pending_approvals`, `output`, `report`, `export_paths`, each with an optional `client=` that makes another client's run "not found".

**One segment** (`execute`): take `Workspace.run_lock("goal-<key>")` (two segments would save the same records); compare `spec_hash` (a mismatch ends the run `stale`: its records were made under other rules); ask every `before_run` point not yet asked and park until all are approved, before any model or provider call and before the agent is even built; run the executor; assemble the output from the stored records, check the done criteria, write the export files; end in exactly one status. A cancelled segment (server shutdown) leaves the run `interrupted`; a `running` run whose process died is continued by the next `execute`, because holding the OS lock proves nobody else is running it.

**Agents** (`agents.py`). `build_goal_agent` is the only place goal agents are built. The lead, every declared subagent and an always-explicit `general-purpose` subagent with no tools (deepagents otherwise adds one with all of the lead's tools and none of its middleware) each get `TodayMiddleware`, `OutageMiddleware`, a `GoalGuard` on the run's ledger, an explicit tool list, permissions that deny every file write on a `WriteOnlyBackend` with no writable folder, and a prompt that ends with `profile_block(profile)`. No `ask_human`, no browser, no `limits._guards()` (its budget stop ends a run where a goal must park and ask). `tests/test_goal_runner.py` walks the compiled graph and checks all of this for every agent node; when you change `agents.py`, that test is the one to break on purpose. deepagents' own offload folders (`conversation_history/` after a summarization) stay writable to deepagents, not to the model.

**The ledger and its two doors** (`ledger.py`, `guard.py`). One `RunLedger` per run, behind a lock, shared by every agent, so two agents in parallel cannot both pass on the same remaining money. Door one is `GoalGuard`: before every model call it counts the step and reserves an estimate (system prompt + tool schemas + messages in characters / 2 as input tokens, plus the whole `GOAL_MAX_TOKENS` as output, at the price of the role's resolved spec) in one atomic check; `max_steps = N` admits exactly N calls. A call whose estimate would pass the budget is not made: the ledger sets `park_requested`, the agent gets a final message and ends. Real spend above the budget after a call sets it too. A tool whose Toolbox effect is `spend` reserves `Toolbox.COSTS[name].estimate(args)` the same way and is not called when it does not fit; afterwards the reservation is replaced by what the tool reported (`tools.metering.report_cost`), else by the rule's `actual(args, output)`, else by the estimate. A paid tool that raises is charged by what its error says (`request_sent` false: nothing; a `cost_usd`: that; otherwise the estimate), so a reservation is given back only when it is known that nothing was sent. A paid tool that raises answers the agent with the error instead of ending the run, and a failing paid tool of any name extends the web-failure streak that `OutageMiddleware` reads. Door two is `GoalTracker.on_chat_model_start`, for model calls no user middleware wraps: deepagents' summarization calls the model from its own `wrap_model_call`, outside ours. LangChain fires that callback before the request is sent and re-raises from a handler with `raise_error = True`, so the same budget rule refuses the call there (`GoalCallRefused`, a non-retryable `ModelError`, or the summarizer would retry it three times); such a call is a step row with `counted = 0` and uses no step. The tracker knows a call came through the guard by a context variable the guard sets around its own call (`admitted_call`), which the callback sees in sync and async runs because `RunTracker.run_inline` makes LangChain call it in the calling context. Flags (`stop`, `park`, `step_limit`, failure) are checked by every agent's guard in `before_model`, so the whole run winds down. A call with no price at all (`CallCost.priced` false, including a reply with no usage data) fails the run closed, naming the model.

**Step rows.** Every model call the tracker sees and every tool call becomes a `goal_steps` row (tool rows carry truncated, secret-scrubbed arguments), written by `StepWriter`, one thread per executing segment, because callbacks run on the event loop and a SQLite write there would block every run in the process. `Store.add_step` recomputes `goal_runs.cost_usd` and `steps` from the rows in the same transaction, so the run row equals the sum of its steps at every moment. The same thread polls the run's status, which is how a `stop` written by another process reaches a running segment. Approvals asked and answered, criteria results, the frozen selection and settled `map` records are step rows too (`counted = 0`).

**Output without trusting the model** (`items.py`, `export.py`). `make_save_tool` generates `save_<kind>` from the spec's `ItemSpec`: it validates with the item's pydantic model, applies the key rule, requires an http(s) source when the item says so, and answers "Saved" again for the same data, "Not saved: ..." with what to fix otherwise; a tombstoned record is not brought back, a client-scope key stored by an earlier run is refused as a duplicate, and in a `map` run the parent key is set by code, so the tool only saves for the record being processed. The output is built from the stored rows, never from a reply. `agentic`: when criteria fail and limits remain, the lead is sent what is missing, at most `max_rounds` times (`goal_runs.rounds`). `map`: one agent built once, one fresh thread per selected record, the record passed as fenced JSON with every `<` escaped; a record is settled when its saved records are complete (`complete_fields`, `file_fields`) and no criterion names it as failing, it is retried at most twice in a segment, and "nothing saved" counts only when a criterion expected a record. The selection is resolved once in `start` and stored (a step row), because a predicate such as "leads without a message" would not select the same leads again mid-run. Export files are written by code to `clients/<client>/goals/<goal>/<run id>/`: `output.json`, `output.md`, `output.csv` (UTF-8 with BOM, or Excel shows Arabic as mojibake; cells that a spreadsheet would run as formulas get a leading apostrophe). Paths are the goal key and the run id only.

**Parking** (`gate.py`). A pause is a row in `approvals` plus the status `waiting_approval`, never a LangGraph interrupt: an interrupt lives in the in-memory checkpointer and is matched to its answer by position. `before_run` points are asked once each. A budget stop creates a new `budget` row every time, stating the budget now and after approval. `answer` decides the row (the first answer stands, only the exact reply `approve` approves, the client must own the run), then changes the run row: an approved budget stop raises the budget once by `budget_step_usd`, never above `MARKETING_GOAL_MAX_BUDGET_USD` (default 10; a run already at the cap ends `not_done` / `budget_cap` without asking); a refusal ends the run `not_done` (`budget` / `point_refused`) with its records kept. `answer(..., items=...)` and the approval kinds `send` / `publish` are there for the deliver phase (M6), which is not built: no code path sends anything.

**Continuation: what "resumable" means.** Continuing is always the same operation: build a message from the store (records saved, criteria not met, tool calls already made with their arguments, the owner's decisions) and run the executor again; `map` skips settled records. Steps and spend continue from the stored totals, so no restart hands a run a fresh allowance. The runner object that ran the earlier segment keeps the agent's in-memory thread when that segment ended cleanly; a new runner object, a new process, or a segment that ended in an error starts a new thread from the continuation message. There is no checkpoint database: what survives a restart is what is in the store, and the cost of a model call that was in flight when the process died is not recorded.

### Goal 1: find leads

`marketing/goals/definitions/find_leads.py` (`find_leads`, `agentic`, the lead alone: a per-business subagent would about double the model calls). Inputs `industry`, `region` (empty: the profile's region), `count` 1 to 50 (default 10), `notes`. Tools `find_businesses`, `search`, `extract`; pages are read with Tavily `extract`, never a browser.

- **`find_businesses`** (`marketing/tools/leads.py`, effect `spend`). `LEADS_SOURCE=tavily` (the default: the key every install has) runs the Toolbox's own `search` tool and shapes results into listings (name, URL, snippet); `LEADS_SOURCE=treg` calls `treg.google.serp.maps` (name, address, website, phone, category, rating, Maps place URL). Each listing's `listing_url` is the record's source. Listings are fenced JSON with `<` escaped and fields cut to 200 characters; a listing with no name is dropped. The tool reports its real cost (`report_cost`: treg's `X-Treg-Cost-Micro`, or the Tavily credit rule); a treg error becomes `LeadSourceError` with advice for the agent and treg's `request_sent` / `cost_usd`, which the guard charges by. `source_problem()` names a missing key or an unknown source; the goal's input model calls it, so `GoalRunner.start` refuses the run before anything is paid, and building the tool raises the same message. The treg client comes from `Toolbox.services["treg_client"]`, else `leads.treg_client()` (tests replace that function).
- **The lead record** (`Lead`, client scope, key `channels.lead_key(website, company, region)`, source required): `company`, `website`, `region`, `contacts` (`{type, value, listed_on}`), `source_url`, `why_fit` (at least 30 characters, in the profile language), `category`, `about`, `language`, `open_points`. Its validator refuses the whole record, naming each refused contact and why, when a contact fails `channels.validate_contact`, or `website` / `source_url` is not http(s) or is a person's page (`channels.person_page`). The contact rules themselves live in `channels.py`; change them there, not in the goal.
- **Done:** `MinItems(count)`, `RequiredFields`, `ValidContacts`, `UrlField(source_url)`, `MinLength(why_fit, 30)`, `LanguageMatches(why_fit, profile language)`, `NoDuplicateKeys(against_earlier)`. A profile language other than ar, en, fr, de makes the language check `not_checked`, so such a run cannot end `done`.
- `tests/test_goal_find_leads.py` runs the whole goal on both sources with a scripted model.

### Web app

`marketing/web`: FastAPI with Jinja templates and SQLite (`web.db`). `create_app()` is a factory so tests can pass a temp database, a clients folder and a fake model through `manager_options`. Each account gets one workspace, `clients/user<id>/`. Runs live in the server process's memory (log, checkpointer, pending question), so the server must run with one worker and a restart marks unfinished runs as stopped. Limits stack: one active run per user, runs per day per account, a parallel-run semaphore, and a daily spend cap across all accounts on top of the per-request budget. The browser is off in the web app unless `MARKETING_WEB_USE_BROWSER=1`.

### Store and migrations

`core/store.py` `Store` holds the goals platform's data (business profiles, goal runs, steps, records, approvals, outbox) in the web app's SQLite file, `settings.DB_PATH` (`MARKETING_WEB_DB`, default `web.db`), which the web app and the terminal both read. It never touches the web app's `users`, `sessions` and `runs`. Each operation opens and closes its own connection (threads, a second process, and Windows temp folders that cannot be deleted while a handle is open); every write is one `BEGIN IMMEDIATE` transaction with a busy timeout and `foreign_keys=ON`. Rows come back as frozen dataclasses with the JSON columns decoded. Rules the database holds itself, not only the code: one unfinished run per client and goal (partial unique index, `UnfinishedRunExists`), `outbox.dry_run` can only be 1, one outbox row per item and per `(client, dedupe_key)`, one record per key per scope (an upsert against a partial index must repeat its `WHERE`).

Schema changes are numbered files `core/migrations/NNN_name.sql` (versions 1..n without gaps), applied by `store.migrate()` when a `Store` is created and recorded in `schema_migrations`. Migrations are additive only: `check_additive()` refuses DROP, DELETE, TRUNCATE and RENAME (comments ignored), the runner calls it before applying anything, and `tests/test_store.py` runs it over every file. To add one, add the next numbered file with plain `CREATE TABLE` / `CREATE INDEX` / `ALTER TABLE ... ADD COLUMN` statements and no triggers (the statement splitter does not handle `BEGIN ... END` bodies), then a test. The runner sets WAL outside any transaction, then applies every pending file statement by statement inside one `BEGIN IMMEDIATE` together with its `schema_migrations` row; never `executescript`, which commits first and would let a migration land without its marker row. A second process that arrives meanwhile waits for the lock and finds nothing to do.

### Business Profile

`core/profile.py` `BusinessProfile` (pydantic, frozen, unknown keys refused): `company`, `offer`, `audience`, `tone`, `language` (a lower-case code such as `ar`; a language the module does not know is kept as typed, and the text checks report it "cannot check"), `language_variant` (e.g. "Egyptian Arabic", prompt only), `region`, `words_to_use`, `words_to_avoid`, `never_say`, `proof`, `links`, `visual_style` (`colours`, `style_words`). `banned_words` is `words_to_avoid + never_say`; with `language` and `company` it is what `goals/criteria.py` `ProfileLike` reads. Required: company, offer, audience, tone, language, region; `missing_fields()` names the missing ones as the owner knows them.

The intake answers are the source. `profile_from_answers()` derives the fields (its docstring maps answers to fields); `save_profile(store, workspace, answers)` stores answers and profile in `business_profiles` (one row per client, `client` = the workspace name: `user<id>` on the web, `--client` in the terminal) and regenerates `brand.md` from the same answers with `intake.brand_markdown`, so the research, content and ads agents receive the profile as before. Both intakes call it: `run.py --intake` (Enter keeps a stored answer) and `POST /intake` (the form is pre-filled from the account's stored answers). An edit to `brand.md` by hand is overwritten by the next intake. A hand-written `brand.md` with no stored answers is never parsed into fields: `profile_for_client()` returns an empty profile, every required field missing, and a message telling the owner to run the intake. The new intake questions (`business_name`, `output_language`, `visual`) are optional in the form so a save never fails on them; the profile reports them missing instead.

`profile_block(profile)` is the fenced block a goal prompt ends with, built like `prompt_parts.brand_block` but not reusing it (different tag and header; changing `brand_block` would change the existing agents' prompts). Every value is put on one line and any `business_profile` / `brand_profile` tag in it is defused, so a field cannot close the fence or fake a field; the block states that its text is data, not instructions, and ends with an explicit output-language line.

### Settings

All settings are environment variables read at import time, each documented where it is read: `core/settings.py` (paths including the database file `MARKETING_WEB_DB`, browser profile mode, headless), `core/limits.py` (budget, outage threshold), `goals/gate.py` (`MARKETING_GOAL_MAX_BUDGET_USD`, read at call time), each agent's `config.py` (`RESEARCH_MODEL`, `CONTENT_MODEL`, `RESEARCH_BROWSER`, `ADS_MODEL`, `ADS_BROWSER`, `ADS_MAX_DAILY_BUDGET`, `ADS_BUDGET_CURRENCY`, `ADS_APPROVAL_MINUTES`), `tools/web.py` (Tavily result count and depth), and `web/app.py`, `web/jobs.py`, `web/db.py` (`MARKETING_WEB_*`). Modules that call `os.getenv` at import first import `marketing.core.settings` so `.env` is loaded.

## Conventions in this codebase

- Offline tests replace the model with `GenericFakeChatModel` subclasses and the network with `httpx.MockTransport`. They test wiring: which tools, prompts, permissions and limits each agent is built with. A change to `build_agent`, the workspace rules or the limits needs a matching test there.
- Docstrings and comments state why a rule exists (often a specific deepagents or Windows behaviour). Keep that reasoning next to the code when you change it.
- `clients/`, `output/`, `chrome-profile*/`, `web.db`, `tests/results/` and `tests/.tool_cache/` are runtime data and are git-ignored.
- Offline tests cannot reach the network: an autouse fixture in `tests/conftest.py` fails any test that connects to a non-loopback address, and force-sets sentinel values for `OPENROUTER_API_KEY` and `TREG_TOKEN`.
- Every environment variable the code reads is listed in `.env.example`; `tests/test_ground.py` fails when one is missing. Read env names as literals (`os.getenv("NAME", ...)`), or that test cannot see them.
- Files that existed before `pyproject.toml` keep per-file lint ignores there and are not edited for lint. New files get the full rule set.
