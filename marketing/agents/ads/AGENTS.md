# ads

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
The ads agent (registry name `ads`). A lead with no browser; `campaign-planner` writes `/ads/plan.md`; after the human approves it, one `<key>-ads-operator` per platform builds the campaign unpublished and `campaign-verifier` reads it back. Money is spent only after `launch.py`'s gate opens. Terminal only. Without a `stagehand` the agent is built with the planner alone (plan-only).

## Key Files
| File | Description |
|------|-------------|
| `config.py` | `NAME`, `MODEL` (`ADS_MODEL`), `USE_BROWSER` (`ADS_BROWSER=0`), `BROWSER_IN_CASE_RUNS = False`, `OUTPUT_FOLDER = "ads"`, `ASSETS_FOLDER = "assets"`, `MAX_DAILY_BUDGET` (`ADS_MAX_DAILY_BUDGET`, 0 = no cap), `BUDGET_CURRENCY`, `APPROVAL_MINUTES`, per-task call and script limits |
| `agent.py` | `build_agent`, and `writes_only(*paths)`, the per-role write permissions. Builds the one `LaunchLedger`, the explicit `general-purpose` subagent, planner, operators and verifier |
| `launch.py` | The launch gate: `LaunchLedger`, `make_request_launch_approval`, `PublishGuard`, `BrowserTurns`, `RECORD_FILE` (`ads-approvals.jsonl`), the `PUBLISH_WORDS` and `ACTING_CALLS` patterns |
| `platforms.py` | `Platform` dataclass and `PLATFORMS`, the platform table: meta, tiktok, google, snapchat, linkedin, x. One entry becomes one operator named `<key>-ads-operator` |
| `prompts.py` | `PLANNER_PROMPT`, `VERIFIER_PROMPT`, `LEAD_PROMPT`, `HELPER_PROMPT`, `OPERATOR_RULES`, `operator_prompt(platform)`, `lead_prompt(with_browser=)` |

## For AI Agents
### Working In This Directory
- Add a platform by adding one `Platform(...)` entry in `platforms.py` (`key`, `label`, `url`, `domains`, `structure`, `notes`). `domains` also limits where `attach_file` may upload (`marketing/tools/upload.py`).
- `launch.py` holds the rule "nothing goes live without approval" in code, in three parts sharing one `LaunchLedger`: the lead's `request_launch_approval` tool, `PublishGuard` on every operator and the verifier, `BrowserTurns` on the lead. CLAUDE.md "The ads agent and its launch gate" explains each. Facts to keep in mind when editing:
  - The verifier's guard has `platform=None`, so it can never open the gate.
  - Roles write only their own files (`writes_only`). Only the verifier writes `/ads/checks/`; do not widen this, the gate trusts it.
  - `general-purpose` is passed explicitly with `tools: []`; otherwise deepagents gives it the launch tool.
  - The guard judges by labels; the ad account's spending limit is the last defence.
  - Approvals live in memory only; `<client>/ads-approvals.jsonl` is written by code at the folder root where no agent can write.
- When you change `launch.py`, break the property on purpose (for example let a step through without a fresh snapshot, or skip the verdict check) and confirm a test in `tests/test_ads_wiring.py` fails. Restore it after.
- `prompts.py` and `launch.py` must agree (labels, mode names, the `Verdict:` line, the `## Money and dates` section). No single test links the two: `test_prompts_agree_with_the_gate` pins the prompt wording the gate relies on as literal strings, and the gate's own parsing is tested separately. Change one side and you update both, and both tests.
- `ads` has no entry in `AGENT_LABELS` in `marketing/web/app.py` on purpose: the user must see the browser to sign in, and a server-side browser with a shared profile would put every web account in the owner's ad accounts. `tests/test_web_goals.py` asserts the labels stay `research` and `content` only. Do not add one.
- `BROWSER_IN_CASE_RUNS = False` keeps `tests/run_cases.py` from giving the agent a browser; ads cases are plan-only.
- Never archived (`ARCHIVE_EACH_REQUEST = None`); follow-ups (launch, pause, report) need the plan and logs. A running campaign is never edited in place: pause, fix, check, approval, launch.
- `prompts.py` takes only `TODAY_LINE` from `marketing/core/prompt_parts.py`; its markers are `ADS_MARKERS`, defined in the file.

### Testing Requirements
- `.venv\Scripts\python.exe -m pytest tests/test_ads_wiring.py -q` (wiring, guard, ledger, approval record, prompts versus gate; many tests are parametrized).
- Also `.venv\Scripts\python.exe -m pytest tests/test_web_goals.py -q` if you touch labels, and `tests/test_limits.py` for limit changes.
- Live plan-only cases (cost money): `tests/cases/ads.yaml` scored by `tests/checks_ads.py`; `.venv\Scripts\python.exe tests/run_cases.py --agent ads`.
- `.venv\Scripts\python.exe -m ruff check .` and `.venv\Scripts\python.exe -m mypy`.

### Common Patterns
- Operator subagents are generated in a loop over `PLATFORMS.values()` in `agent.py`; the lead's `BrowserTurns` gets the same operator-to-key map.
- Files: `/ads/request.md`, `plan.md`, `build/<key>.md`, `checks/<key>.md`, `checks/<key>-status.md`, `reports/<key>-*.md`, `summary.md`.

## Dependencies
### Internal
`marketing/core/limits.py` (`lead_limits`, `task_limits`, `worker_middleware`), `core/workspace.py` (`file_access`), `core/models.py`, `marketing/tools/` (`Toolbox`, `upload.make_attach_file`). `marketing/goals/definitions/ad_campaign.py` mentions this agent (spec-only goal).
### External
`deepagents`, `langchain` (`AgentMiddleware`), `langgraph` (`interrupt`, `InMemorySaver`), Stagehand (the browser).

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
