# scrapper

**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
Marketing agents built on `deepagents` / LangGraph with Claude models, and a goals platform on the same foundation. Three chat agents (`research`, `content`, `ads`) and five ready goals (`find_leads`, `first_contact`, `follow_up`, `content_plan`, `post_copy`) work inside one client's folder, from a terminal (`run.py`) or a multi-user web app (`marketing/web`).

`CLAUDE.md` in this folder is the architecture reference: commands, every design rule and the reason for it. The `AGENTS.md` files are the map: each one says which file in its directory holds what, which rules apply when you edit there, and which tests guard it. When the two disagree, the code decides and both need fixing.

## Key Files
| File | Description |
|------|-------------|
| `CLAUDE.md` | Architecture, commands and conventions. Read the section for the area you are about to change. |
| `run.py` | Terminal entry point. Routes on the first word: `goals`, `goal`, `leads` go to `marketing/goals/cli.py`; an agent name, `--list` and `--intake` keep the parser in this file. |
| `pyproject.toml` | Tool configuration only (ruff, mypy); the project is not packaged. Holds the per-file lint ignores for files that predate it and the list of modules mypy checks. |
| `requirements.txt` | Runtime dependencies plus `pytest` and `PyYAML`, pinned. |
| `requirements-dev.txt` | ruff and mypy. |
| `.env.example` | Every environment variable the code reads. `tests/test_ground.py` fails when one is missing. |
| `.gitignore` | Runtime data that never reaches git: `.env`, `clients/`, `output/`, `chrome-profile*/`, `web.db*`, `tests/results/`, `tests/.tool_cache/`, `.omc/` except `.omc/skills/`. |
| `DECISIONS.md` | Choices made while building the goals platform, each with its reason. Add a new decision section before `## API notes`, which stays last. |
| `BLOCKERS.md` | What could not be done as planned and what the owner has to do (B1: treg publishes no example response). |
| `PROGRESS.md` | Milestone log of the goals platform build (M0 to M15). |
| `MORNING_REPORT.md` | The owner's summary of what was built, what is untested against a real model, and how to run it. |

## Subdirectories
| Directory | Purpose |
|-----------|---------|
| `marketing/` | All application code (see `marketing/AGENTS.md`) |
| `frontend/` | The web app's interface, a Next.js project (see `frontend/AGENTS.md`) |
| `tests/` | Offline pytest suite, the live case runner, fixtures (see `tests/AGENTS.md`) |
| `docs/` | The approved plan the goals platform was built from (see `docs/AGENTS.md`) |
| `.vscode/` | One setting (`python.terminal.useEnvFile`); no `AGENTS.md` |

Runtime folders, git-ignored, with no `AGENTS.md` and nothing to edit by hand: `clients/` (one folder per client: the agents' whole world), `output/`, `chrome-profile/` and `chrome-profiles/` (hold logins), `web.db` with its `-shm` / `-wal` files (accounts and all goals data), `.omc/` (orchestration state).

## For AI Agents

### Working In This Directory
- Windows, PowerShell, virtualenv in `.venv`, Python 3.15. Call tools as `.venv\Scripts\python.exe -m ...`. Only `frontend/` has a build step.
- `web.db` and `clients/` are real data. Tests use temp folders and a temp database; never point a test or a script at the real ones, and never delete them to "start clean".
- Running an agent, a goal or `tests/run_cases.py` calls paid APIs. Do it only when the user asks.
- `.env` holds keys. Do not read it into output, commit it or copy values from it.
- A new environment variable goes into `.env.example` in the same change, and is read by its literal name (`os.getenv("NAME", ...)`).
- A new module or package goes into `[tool.mypy] files` in `pyproject.toml`. Do not add per-file lint ignores for new code, and do not edit the older files listed there just to satisfy lint.
- Nested `AGENTS.md` files reach an agent through the OMC directory-context hook, not through Claude Code itself. `tests/fixtures/coffee-germany/` must stay without one: it is copied whole into client workspaces (see `tests/fixtures/AGENTS.md`).

### Testing Requirements
```powershell
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m mypy
.venv\Scripts\python.exe -m pytest tests/test_wiring.py -q            # one file
.venv\Scripts\python.exe -m pytest tests/test_wiring.py::test_name -q # one test
.venv\Scripts\python.exe -m pytest tests -q                           # everything
```
The whole suite takes about 16 minutes on this machine: run it in the background with a log file, and use the targeted files named in each directory's `AGENTS.md` while iterating. The suite is offline; it checks wiring, not prompts. After a prompt change the live case runs are the check (CLAUDE.md, "Live case runs"), and they cost money.

### Common Patterns
- Rules that protect money or outgoing messages are held in code, not only in prompts, with tests written to fail when the rule is broken. When you change such code, break the property on purpose once and see a test fail; if none does, add one.
- Docstrings and comments say why a rule exists, often a specific deepagents or Windows behaviour. Keep that reasoning next to the code when you change it.
- Agents and goals talk to each other through files in the client folder and rows in the store, never through each other's replies.
- Text that comes from outside (search results, pages, the client's own profile) reaches a model fenced as data.

## Dependencies

### External
- `deepagents`, `langchain`, `langgraph`, `langchain-anthropic`, `langchain-openrouter`: agent framework and models
- `langchain-tavily`, `stagehand`, `langchain-stagehand`: web search, page reading, browser
- `fastapi`, `uvicorn`: the web app; `next`, `react` (in `frontend/package.json`): its interface
- `httpx`, `openpyxl`, `python-dotenv`, `PyYAML`
- `pytest`, `ruff`, `mypy`

Versions are pinned in `requirements.txt`; several rules in the code depend on the exact behaviour of the pinned deepagents and LangGraph versions, so an upgrade is its own task with the full suite.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
