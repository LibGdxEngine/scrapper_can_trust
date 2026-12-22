# cases

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
Live test cases. Three files (`research.yaml`, `content.yaml`, `ads.yaml`) are read by `tests/run_cases.py` and run against a real model. `goals.yaml` is different: `run_cases.py` never reads it. Running any case spends money.

## Key Files
| File | Description |
|------|-------------|
| `research.yaml` | cases for the research agent; scored by `checks.py` |
| `content.yaml` | cases for the content agent; scored by `checks_content.py` |
| `ads.yaml` | cases for the ads agent, plan only; scored by `checks_ads.py` |
| `goals.yaml` | manual cases for the five ready goals, with top-level `profiles` (YAML anchors `en`, `ar`) and `cases`. Never run by `run_cases.py`; a person types the intake answers and runs `run.py goal ...` (steps are in the file header). Only `tests/test_goal_cases.py` reads it, offline |

## For AI Agents
### Working In This Directory
- `run_cases.py` loads `<agent>.yaml` with `yaml.safe_load(...)["cases"]`. The scorer for each agent is `CHECKS` in `run_cases.py`: `research` is `checks.run_checks`, `content` is `checks_content.run_checks`, `ads` is `checks_ads.run_checks`. A new agent needs a yaml file and a `CHECKS` entry.
- Schema of the agent files, from each file's header:
  - `name` (unique), `question` (what the user types), `intake_answers` (reply to the first clarifying question).
  - `fixture` (optional): `tests/fixtures/<name>/` is copied whole into the case folder before the run (`shutil.copytree`). Used by cases in `content.yaml` and `ads.yaml` (`coffee-germany`).
  - `expect`: research takes `goal`, `language`, `ask_first`, `skip`, `may_skip`, `min_unverified`, `suggest_languages`; content takes `pieces`, `language`, `ask_first`, `min_open_points`; ads takes `platforms`, `not_platforms`, `budget`, `ask_first`, `min_open_points`. Read the header of the file you edit.
- `goals.yaml` case keys: `name`, `goal`, `profile`, `inputs`, `after`, `also_first`, `needs`, `expect`, `budget_usd`. `after` names the earlier case whose goal this goal requires; `budget_usd` must equal the goal spec's.
- A `goals.yaml` month is a literal; `content_plan` refuses a month that has ended, so move it forward before a manual run. The offline test moves it for itself.
- Do not put a real business or person in any case; names are made up.

### Testing Requirements
- Offline checks of these files: `test_goal_cases.py` (goals.yaml), `test_checks_content.py::test_content_cases_are_complete` and `::test_run_cases_lists_both_agents_cases`.
```powershell
.venv\Scripts\python.exe tests/run_cases.py --list [--agent content]
.venv\Scripts\python.exe -m pytest tests/test_goal_cases.py -q
```
- Live runs (ask the user first; they spend money):
```powershell
.venv\Scripts\python.exe tests/run_cases.py --cases coffee-germany-exploring,vague-request
.venv\Scripts\python.exe tests/run_cases.py --agent content
.venv\Scripts\python.exe tests/run_cases.py --model claude-sonnet-5-5 --browser   # gold run
```
- Cheap mode is the default: Haiku (`claude-haiku-5-5`), no browser, 3 Tavily results with basic extraction, Tavily answers cached in `tests/.tool_cache/` (`--refresh-cache` ignores it; `--full-tavily` uses the full settings). Gold run: a stronger `--model` plus `--browser`.
- `--browser` is ignored for an agent without a browser, and for any agent whose `config.py` sets `BROWSER_IN_CASE_RUNS = False`. The ads agent sets it, because its browser works in real ad accounts.
- Output goes to `tests/results/<timestamp>/<case>/` with a `summary.md` (git-ignored).

### Common Patterns
- Run cases after a prompt change; pytest does not exercise prompts.
- Cases cover branches (goal modes, languages, skipping, missing information), not topics.

## Dependencies
### Internal
`tests/run_cases.py`, `tests/checks*.py`, `tests/fixtures/coffee-germany/`, `marketing/core/intake.py` (question keys used by `goals.yaml` profiles).
### External
`pyyaml`; real model and Tavily keys in `.env` for live runs.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
