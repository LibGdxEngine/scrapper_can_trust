# agents

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
Holds the three marketing agents built on `deepagents`. Each is a lead agent that delegates to subagents and writes Markdown into one client's folder. `__init__.py` only carries a docstring. The package name is not always the registry name; see the table below.

## Subdirectories
| Directory | Purpose |
|-----------|---------|
| `market_research/` | Registry name `research`. Audience, competitor and keyword researchers, then a brief (see `market_research/AGENTS.md`) |
| `content/` | Registry name `content`. A writer per piece, an editor per draft (see `content/AGENTS.md`) |
| `ads/` | Registry name `ads`. Campaign planner, one browser operator per ad platform, a verifier, and the launch gate (see `ads/AGENTS.md`) |

## For AI Agents
### Working In This Directory
- The name to type in `run.py <name>`, `--agent` and the web labels comes from `marketing/core/registry.py` (`AGENTS`): `research` maps to `marketing.agents.market_research`, the other two match their package names. The registry imports `<package>.agent` and `<package>.config` by name, so `core` never imports an agent directly.
- Every agent package has three modules:
  - `config.py`: constants the runners read (`NAME`, `DESCRIPTION`, `MODEL`, `HAS_BROWSER`, `USE_BROWSER`, `OUTPUT_FOLDER`, `ARCHIVE_EACH_REQUEST`, `USES_BRAND`, hard limits, `MAX_TASKS`). Env overrides are read with a literal `os.getenv("NAME", ...)`; add each new variable to `.env.example` or `tests/test_ground.py` fails.
  - `agent.py`: `build_agent(*, root, model=None, stagehand=None, tool_wrapper=None, checkpointer=None)` returning a `create_deep_agent(...)` graph. Keep the whole signature even when an argument is ignored (content ignores `stagehand`).
  - `prompts.py`: the lead and subagent prompts.
- `marketing/core/prompt_parts.py` holds the prompt text agents share, but not every agent uses every part: `TODAY_LINE` is used by research, content and ads; `DATE_RULES`, `MARKERS` and `BROWSER_WALL_RULES` by research only; `brand_block` by content only. Content and ads keep their own marker blocks (`CONTENT_MARKERS`, `ADS_MARKERS`), so editing `MARKERS` does not change them.
- Limits come from `marketing/core/limits.py` (`lead_limits`, `task_limits`, `worker_middleware`, `browser_middleware`); files come from `marketing/core/workspace.py` `file_access`. See CLAUDE.md "Cost and limits" and "Workspace".
- A change to run behaviour usually must also be made in `core/runner.py`, `web/jobs.py` and `tests/run_cases.py` (CLAUDE.md "Three drivers of the same loop").
- Adding an agent: new package, entry in `registry.AGENTS`, `tests/cases/<name>.yaml`, a checks module registered in `CHECKS` in `tests/run_cases.py`, a label in `AGENT_LABELS` in `marketing/web/app.py`.

### Testing Requirements
- Wiring tests (tools, prompts, permissions, limits per agent): `tests/test_wiring.py` (research and content), `tests/test_content_wiring.py`, `tests/test_ads_wiring.py`, `tests/test_limits.py`.
- A change to `build_agent`, the workspace rules or the limits needs a matching wiring test.
- Prompts are not exercised by pytest. After a prompt change run `tests/run_cases.py` (CLAUDE.md "Live case runs"; spends money).
- Lint and types: `.venv\Scripts\python.exe -m ruff check .` and `.venv\Scripts\python.exe -m mypy`.

### Common Patterns
- Each subagent dict names `tools` explicitly. An empty list means "built-in file tools only".
- Output folder, archive rule and brand use are constants in `config.py`, not in `agent.py`.

## Dependencies
### Internal
`marketing/core/` (registry, limits, models, workspace, prompt_parts), `marketing/tools/` (`Toolbox`).
### External
`deepagents`, `langgraph`, `langchain` middleware.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
