# core

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
Shared infrastructure under every agent and every goal: the agent registry, the terminal run loop, the client workspace and its write rules, middleware limits, cost tracking, the SQLite goal store with its migrations, the business profile and intake, and small text helpers. `core` must not depend on a specific agent package. The architecture is described in the root `CLAUDE.md` (sections "Agent contract", "Three drivers of the same loop", "Workspace", "Cost and limits", "Store and migrations", "Business Profile", "Settings"); this file only says where things are and what to watch when editing.

## Key Files
| File | Description |
|------|-------------|
| `registry.py` | `AGENTS` maps a name to a package string; `load(name)` imports `<package>.agent` and `.config` by name. Never import an agent package from `core`. |
| `runner.py` | Terminal driver: `answer_interrupts`, `chat`, `open_browser`, `archive_for_request`, `run`. One of three drivers of the same loop (see Working In This Directory). |
| `workspace.py` | `Workspace(client)` (`clients/<client>/`, name checked by `CLIENT_NAME_RE`, Windows device names refused), `run_lock`, `archive`, `file_access`, `write_only_to`, `WriteOnlyBackend`, `read_brand`. |
| `limits.py` | Middleware lists: `_guards()` (`TodayMiddleware`, `BudgetMiddleware`, `OutageMiddleware`), `lead_limits`, `worker_middleware`, `task_limits`, `browser_middleware`. Reads `MARKETING_MAX_USD_PER_REQUEST` and `MARKETING_MAX_WEB_FAILURES`. |
| `tracker.py` | `RunTracker` LangChain callback: model and Tavily cost, `CallCost`, `Reservation`, `reserve`, `add_cost`, `committed_usd`. Holds the `PRICES` table. |
| `store.py` | `Store` (profiles, runs, steps, items, approvals, outbox) plus the migration machinery: `migrate`, `migration_files`, `check_additive`, `split_statements`. |
| `migrations/` | Numbered SQL files applied by `store.migrate` (see `migrations/AGENTS.md`). |
| `profile.py` | `BusinessProfile`, `profile_from_answers`, `save_profile`, `profile_for_client`, `profile_block` (the fenced block at the end of a goal prompt). |
| `intake.py` | The client intake questions (`Question`, `When`), `ask_all`, `brand_markdown`, `ask_in_terminal`. Headings must match `marketing/brand_template.md`. |
| `prompt_parts.py` | Shared prompt text and `TodayMiddleware`. `TODAY_LINE` is used by research, content and ads; `DATE_RULES`, `MARKERS` and `BROWSER_WALL_RULES` by research only; `brand_block` by content only. |
| `models.py` | `make_model(name)`, a thin wrapper over `marketing/providers/llm.py` `build_model`. |
| `settings.py` | `.env` loading, `BASE_DIR`, `CLIENTS_DIR`, `DB_PATH`, browser profile settings. Creates no folders on import. |
| `text.py` | Standard-library text rules: language detection, `normalise_name`, `contains_name`, `normalise_domain`, `slug`. |

## Subdirectories
| Directory | Purpose |
|-----------|---------|
| `migrations/` | Additive SQL schema files for the goal store (see `migrations/AGENTS.md`). |

## For AI Agents
### Working In This Directory
- `runner.py` is the terminal driver of the loop (`ainvoke`, answer `__interrupt__` through `answer_interrupts`, resume with `None` after an exception). `marketing/web/jobs.py` and `tests/run_cases.py` run the same loop. A change to run behaviour usually has to be made in all three.
- `workspace.py` enforces writes in two layers: the permission rules from `write_only_to` and `WriteOnlyBackend`, which also refuses dot-names and works around Windows long paths. Change both together. `file_access` creates the folders up front on purpose.
- In `limits.py`, `task_limits` and `worker_middleware` use `thread_limit` (per subagent task, survives a retry); `lead_limits` uses `run_limit` for the `task` tool (per request). Swapping them breaks one of the two agents; the docstrings say why.
- `tracker.py`: a call is priced by the provider's reported cost, else by `marketing/providers/prices.py` `price_for` for the requested spec (which reads `MARKETING_MODEL_PRICES`), else by `PRICES` for the name in the response. A model with no price from any of these is counted as $0, marked `priced=False` and never reaches the budget of the three chat agents; goal runs fail closed on it. Add every new Anthropic model id to `PRICES`.
- `store.py` opens one short connection per operation (`_read` / `_write`) and every write is `BEGIN IMMEDIATE`. Do not share a connection or add a long-lived handle: Windows needs handles closed to delete temp folders, and two processes use the file. A new `Store` method follows `_read` / `_write`.
- `settings.py` must be imported before any `os.getenv` at import time (`from marketing.core import settings  # noqa: F401`, as `limits.py` does), so `.env` is loaded.
- Every env var the code reads is read as a literal (`os.getenv("NAME", ...)`) and listed in `.env.example`; `tests/test_ground.py` fails otherwise.
- `profile.py`: a hand-written `brand.md` is never parsed into profile fields. `save_profile` regenerates `brand.md` from the stored answers.
- mypy checks only modules under `[tool.mypy] files` in `pyproject.toml`. In this directory that is `store.py`, `text.py` and `profile.py`. Add a new module there. Files that predate `pyproject.toml` keep per-file ruff ignores and are not edited for lint.
- Keep the reasoning comments (why a Windows or deepagents rule exists) next to the code when changing it.

### Testing Requirements
Run only the files that touch your change (the full suite takes about 16 minutes):
```
.venv\Scripts\python.exe -m pytest tests/test_store.py -q
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m mypy
```
| Module | Test files |
|--------|------------|
| `store.py`, migrations | `tests/test_store.py` |
| `limits.py` | `tests/test_limits.py`, `tests/test_goal_runner.py`, `tests/test_ads_wiring.py` |
| `tracker.py` | `tests/test_tracker_costs.py`, `tests/test_limits.py`, `tests/test_goal_guard.py`, `tests/test_providers_llm.py` |
| `workspace.py` | `tests/test_wiring.py`, `tests/test_content_wiring.py`, `tests/test_ads_wiring.py`, `tests/test_goal_foundation.py` |
| `registry.py`, `runner.py` | `tests/test_wiring.py`, `tests/test_content_wiring.py`, `tests/test_ads_wiring.py`; `tests/test_goal_foundation.py` (registry) |
| `profile.py` | `tests/test_profile.py` |
| `intake.py` | `tests/test_intake.py`, `tests/test_profile.py` |
| `text.py` | `tests/test_text.py`, `tests/test_criteria.py` |
| `prompt_parts.py` | `tests/test_wiring.py`, `tests/test_limits.py` |
| `settings.py`, env names | `tests/test_ground.py`, `tests/test_wiring.py` |
A change to `build_agent`, the workspace rules or the limits needs a matching test in the wiring files. A change to run behaviour needs a check of all three drivers.

### Common Patterns
- Offline tests replace the model with `GenericFakeChatModel` subclasses and the network with `httpx.MockTransport`; `tests/conftest.py` blocks non-loopback connections.
- Tests point the store at a temp file (`Store(db_path)`); `Store()` with no argument reads `settings.DB_PATH` at call time.
- Client names are the workspace name: `user<id>` on the web, `--client` in the terminal.

## Dependencies
### Internal
`marketing/providers/llm.py` (via `models.py`) and, imported lazily, `marketing/providers/prices.py` (in `tracker.py`); `marketing/goals` and `marketing/web` import `store`, `profile`, `workspace` and `tracker`; agent packages import `limits`, `workspace`, `prompt_parts`.

### External
`deepagents`, `langchain` middleware, `langgraph`, `langchain_stagehand`, `stagehand`, `pydantic`, `python-dotenv`, `sqlite3` (standard library).

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
