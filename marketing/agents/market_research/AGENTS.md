# market_research

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
The research agent. A lead runs three researchers (audience, competitor, keyword) and writes a brief. Its registry name is `research` (`marketing/core/registry.py`), not `market_research`. Output goes to `clients/<client>/research/`.

## Key Files
| File | Description |
|------|-------------|
| `config.py` | `NAME = "research"`, `MODEL` (`RESEARCH_MODEL`), `USE_BROWSER` (`RESEARCH_BROWSER=0` turns it off), `OUTPUT_FOLDER = "research"`, `ARCHIVE_EACH_REQUEST = "research"`, limits `MAX_BROWSER_SCRIPTS`, `MAX_MODEL_CALLS`, `MAX_SUGGEST_CALLS`, `MAX_TASKS` |
| `agent.py` | `build_agent`. Subagents `audience-researcher`, `competitor-researcher`, `keyword-researcher`; the last also gets `suggest` and a `google_suggest` call limit. Writes to `research` and `downloads` |
| `prompts.py` | `MAIN_PROMPT`, `AUDIENCE_PROMPT`, `COMPETITOR_PROMPT`, `KEYWORD_PROMPT`, `REPORT_RULES` (built from `DATE_RULES` and `MARKERS` in `core/prompt_parts.py`) |

## For AI Agents
### Working In This Directory
- Report files are `audience.md`, `competitors.md`, `keywords.md`, `brief.md` plus `request.md`. The ads planner reads `brief.md`, `audience.md`, `competitors.md` and `keywords.md` by name (`ads/prompts.py`), and `tests/checks.py` checks them; renaming one breaks both.
- `ARCHIVE_EACH_REQUEST = "research"`: the terminal and web runners move the folder to `archive/<timestamp>/` at every request (`tests/run_cases.py` builds a fresh folder per case instead) and start a fresh thread, because a researcher treats an existing report as its own interrupted work. Do not change this without reading `runner.archive_for_request`.
- The browser comes from the `stagehand` argument through `browser_middleware` and `worker_middleware`. With `stagehand=None` the researchers read pages with `tavily_extract`.
- The lead has `ask_human` and `check_links`; researchers have `search`, `extract`, `ask_human`, `read_spreadsheet`. It reads `/brand.md` as a file (`USES_BRAND = False`), unlike content, which embeds it.
- Hard limits are per task and survive a retry; the prompts ask for less. Keep prompt numbers below the `config.py` limits.

### Testing Requirements
- `.venv\Scripts\python.exe -m pytest tests/test_wiring.py -q` (research wiring, imports `agent` and `prompts`).
- `.venv\Scripts\python.exe -m pytest tests/test_limits.py -q`.
- Live cases (cost money): cases in `tests/cases/research.yaml`, scored by `tests/checks.py`; run `.venv\Scripts\python.exe tests/run_cases.py --agent research` after a prompt change.
- The goal `marketing/goals/definitions/market_research_report.py` is spec-only and mentions this package; it does not call it.

### Common Patterns
- Shared prompt blocks are concatenated by name, not copied: `MAIN_PROMPT` and `REPORT_RULES` start with `DATE_RULES + MARKERS`, `MAIN_PROMPT` ends with `+ BROWSER_WALL_RULES`, and each researcher prompt ends with `+ REPORT_RULES`.
- `researcher_middleware(extra=())` in `agent.py` is the one place worker limits are applied to all three researchers.

## Dependencies
### Internal
`marketing/core/limits.py`, `core/models.py`, `core/workspace.py`, `core/prompt_parts.py`, `marketing/tools/` (`Toolbox`).
### External
`deepagents`, `langchain` (`ToolCallLimitMiddleware`), `langgraph` (`InMemorySaver`).

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
