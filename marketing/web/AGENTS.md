# web

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
The multi-user FastAPI app: accounts, the client intake, agent runs with live progress, and the goals and leads, as a JSON API under `/api`. It also serves the built interface (`frontend/out`) at `/`. It is a thin surface. Agents are built by `marketing/core`, goals run in `marketing/goals/runner.py` (`GoalRunner`), and this package only handles HTTP, sessions and limits. `CLAUDE.md` section "Web app" has the route tables, limits, RTL and CSRF rules; this file says where each lives.

## Key Files
| File | Description |
|------|-------------|
| `app.py` | `create_app()` factory, the `AGENT_LABELS` dict, account, overview, profile, agent-run and file routes, the static mount of `FRONTEND_DIR`, the same-origin middleware, `require_user` (session and CSRF), the daily-cap check `over_daily_cap`, and the lifespan (marks unfinished runs stopped / interrupted). |
| `goal_routes.py` | `add_goal_routes(app, ...)`: `/api/goals...`, `/api/goal-runs/...` and `/api/leads...`. Gets `require_user`, `runs_left` and `over_daily_cap` from `app.py`. Constants `MAX_UNFINISHED`, `BUSY`. |
| `goal_jobs.py` | `GoalJobs`: one asyncio task per executing goal segment, shares the agent runs' semaphore, `SEGMENT_MINUTES` timeout. Holds nothing for a parked run. |
| `goal_forms.py` | The start form's fields from a goal's input model (`form_fields`, `initial_values`), what was posted (`read_inputs`), and `direction` (language and direction of the output). |
| `jobs.py` | `JobManager` and `Job` for agent runs (in-memory log, checkpointer, pending question), `client_for(user_id)` (`user<id>`), `list_outputs`, `output_path`, `MAX_PARALLEL_RUNS`, `MAX_ACTIVE_RUNS`. |
| `db.py` | `Database` over the SQLite file `settings.DB_PATH`: `users`, `sessions`, `runs`, plus the counting queries `runs_since` and `spend_since`. |
| `auth.py` | scrypt password hashing, token hashing, `same_token`, the login/sign-up `Limiter`. |
| `__main__.py` | `python -m marketing.web`: uvicorn with `workers=1`; `--dev-origin` for the frontend's development server. |

## For AI Agents
### Working In This Directory
- `create_app(*, db_path, clients_dir, manager_options, goal_options, goal_segment_minutes, frontend_dir, dev_origin)` is a factory; never build module-level app state. Test seams: `manager_options` goes to `JobManager` (fake agent / model), `goal_options` to `GoalRunner` (`registry`, `model_factory`, `tool_wrapper`, `services`, `extra_tools`), `goal_segment_minutes` overrides `SEGMENT_MINUTES`. `Database` and `Store` share one file, so a temp `db_path` holds both.
- The web holds no goal logic. Call `GoalRunner` and `marketing/goals/leadbook.py`, always with `client=` the account's name from `jobs.client_for`. Another account's run, approval, lead or file must be a 404 identical to a missing one (`run_of` in `goal_routes.py`, `run_or_404` in `app.py`).
- Runs live in this process's memory (`JobManager.jobs`, logs, checkpointers). Run one worker; `__main__.py` pins `workers=1`. Do not add state that needs several workers.
- `jobs.py` is one of three drivers of the same agent loop, with `marketing/core/runner.py` and `tests/run_cases.py`. A change to run behaviour usually has to be made in all three; `answer_interrupts`, `archive_for_request` and `open_browser` are imported from `core.runner`.
- `AGENT_LABELS` in `app.py` is the allow-list for `POST /api/runs`; a new agent needs a label. `ads` has none on purpose (a server-side browser with a shared profile would put every account into the owner's ad accounts).
- `require_user(request)` is the whole check of a signed-in route: 401 without a session, and for a changing method 403 unless `X-CSRF-Token` holds the session's token. A new route for a signed-in user only has to call it. `/api/login` and `/api/signup` have no session yet and are covered by the same-origin middleware alone, which refuses a changing request whose `Origin` names another host and lets one with no `Origin` through.
- An approval answer (`POST /api/goal-runs/{id}/approvals/{approval_id}`) only records the answer. Resume (`/resume`) starts the next segment, because continuing can spend money. Do not start a segment from the answer route.
- Limits stack in `app.py` and `goal_routes.py`: runs per day, `over_daily_cap`, one active run per account (`BUSY`), `MAX_ACTIVE_RUNS` counting agent runs and goal segments together. Keep both start paths consistent.
- Cookies are `Secure` by default. `MARKETING_WEB_SECURE_COOKIES=0` allows plain HTTP for local testing only.
- Every `MARKETING_WEB_*` name is read as a literal (`os.getenv("MARKETING_WEB_...")`) and must be in `.env.example`; `tests/test_ground.py` fails otherwise. `MARKETING_WEB_DB` is read in `marketing/core/settings.py`.
- `db.py` owns `users`, `sessions`, `runs`; `marketing/core/store.py` owns the goals tables in the same file. `db.py` only reads `goal_runs` / `goal_steps` (guarded by `_has_goal_runs`) to count runs and spend; it never writes them, and the `Store` never touches the web tables.
- No HTML is built here. A refusal is an `HTTPException` or `refuse(...)` whose `detail` is one sentence for the owner; the interface shows it as it is.
- The types of the answers are written down in `frontend/src/lib/types.ts`. Change both together.

### Testing Requirements
- Accounts, intake, agent runs, CSRF, cookies: `.venv\Scripts\python.exe -m pytest tests/test_web.py -q`
- Goal pages, approvals, limits, isolation, RTL: `.venv\Scripts\python.exe -m pytest tests/test_web_goals.py -q` (imports its helpers from `tests/test_web.py`)
- Also touching this package: `tests/test_profile.py` (intake routes), `tests/test_store.py` (`Database` with the store), `tests/test_ads_wiring.py` (`AGENT_LABELS` has no `ads`).
- Lint and types: `.venv\Scripts\python.exe -m ruff check .` and `.venv\Scripts\python.exe -m mypy`. Add a new module to `[tool.mypy] files` in `pyproject.toml`.
- Do not run the full suite for a web change (about 16 minutes). Do not start the server to test; tests use `create_app` with a temp database.

### Common Patterns
- Route handler: `session = require_user(request)`, call the runner or manager, return a dict.
- Goal routes start with `account(request)`, which returns `(session, client, workspace)`; refusals from the runner become a `detail`, never a 500.
- Output language and direction come from the profile: `output_dir(workspace)` gives `(lang, dir)`, sent as `lang` and `dir` for the output containers.

## Dependencies
### Internal
- `marketing.core` (`registry`, `intake`, `profile`, `store`, `workspace`, `limits`, `runner`, `tracker`, `settings`), `marketing.goals` (`runner.GoalRunner`, `leadbook`, `gate`).

### External
- FastAPI, Starlette (`StaticFiles`), uvicorn, SQLite (standard library).

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
