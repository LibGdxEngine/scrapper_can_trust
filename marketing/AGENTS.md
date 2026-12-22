# marketing

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
The application package: a shared core, one toolbox, a provider layer, one folder per chat agent, the goals platform and the web app. It is not installed; `run.py` and `python -m marketing.web` import it from the repo root.

## Key Files
| File | Description |
|------|-------------|
| `__init__.py` | Package docstring only. |
| `brand_template.md` | The headings of a client's `brand.md`. `core/intake.py` writes the same headings from the intake answers; a change to a heading here has to be made there too. |

## Subdirectories
| Directory | Purpose |
|-----------|---------|
| `core/` | What every agent and goal shares: workspace, runner, limits, cost tracker, intake, business profile, store and migrations (see `core/AGENTS.md`) |
| `agents/` | The three chat agents, one package each: `market_research`, `content`, `ads` (see `agents/AGENTS.md`) |
| `goals/` | The goals platform: spec, registry, criteria, runner, ledger, approval gate, outbox, terminal commands, and one definition file per goal (see `goals/AGENTS.md`) |
| `tools/` | The `Toolbox` and every tool an agent or goal can be given (see `tools/AGENTS.md`) |
| `providers/` | Outside providers chosen by configuration: models, prices, treg, images, video (see `providers/AGENTS.md`) |
| `web/` | FastAPI JSON API and background jobs; serves the built `frontend/` (see `web/AGENTS.md`) |

## For AI Agents

### Working In This Directory
Which way imports go:
- `core` never imports an agent package. `core/registry.py` maps a name to a package and imports it by name.
- `agents/*` import `core` and `tools`. `goals` imports `core`, `tools` and `providers`.
- `core` imports `providers` in `models.py` (`llm`) and, lazily, in `tracker.py` (`prices`).
- `tools` does import from `goals`: `channels.py` and `criteria.py` for the contact, URL and image checks, and lazily the definitions `find_leads` (`leads.py`) and `first_contact` (`messages.py`). The two are not layers.
- `tools` and `goals/definitions` never import `goals/outbox.py` or `goals/gate.py`: a tool reads and saves records, nothing behind the approval gate. A test scans both folders for it.
- `web` and `goals/cli.py` hold no goal logic. They call `goals/runner.py` `GoalRunner` and `goals/leadbook.py` and show what the store says.

Where a change belongs:
- A new chat agent: a package under `agents/` plus the registrations listed in CLAUDE.md, "Agent contract".
- A new goal: one file in `goals/definitions/`. If it seems to need a change in the runner, gate, registry or spec, stop: that is a foundation defect to raise, not to patch around.
- A new tool: `tools/`, registered in the `Toolbox` with an effect, and a cost rule when it spends.
- A new model or provider: `providers/`, with its prices.
- A schema change: a new numbered file in `core/migrations/`, additive only.

### Testing Requirements
Each subdirectory's `AGENTS.md` names its test files. Changes that cross folders (the run loop, the workspace rules, the limits) need the wiring tests of every agent they reach: `tests/test_wiring.py`, `tests/test_content_wiring.py`, `tests/test_ads_wiring.py`, `tests/test_goal_runner.py`.

### Common Patterns
- Settings are environment variables read at import time, each documented where it is read. A module that calls `os.getenv` at import first imports `marketing.core.settings`, so `.env` is loaded.
- Every `build_agent` takes the whole signature `(*, root, model=None, stagehand=None, tool_wrapper=None, checkpointer=None)`, including arguments that agent ignores.
- deepagents adds a `general-purpose` subagent holding all of the lead's tools and none of its limits unless one is passed explicitly. Where the lead holds a tool that must stay behind a gate, one is passed: `agents/ads/agent.py` (the launch tool) and `goals/agents.py` (every goal agent). Do the same for any new lead with such a tool.

## Dependencies

### Internal
- `run.py` at the repo root is the terminal entry point; `tests/` builds the same agents with fake models.

### External
- `deepagents`, `langgraph`, `langchain-*` for agents; `fastapi` for `web/`; `httpx` for `providers/`; SQLite through the standard library.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
