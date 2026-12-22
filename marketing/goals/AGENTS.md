# goals

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
The goals platform: a goal is a frozen `GoalSpec` (in `definitions/`), and one generic runner executes it, parks it for owner approval, checks its done criteria in code and writes the output. Nothing here is goal-specific; goal-specific rules live in `definitions/`. `CLAUDE.md` describes the behaviour in depth (sections "Goals: spec, registry, criteria", "Goal runner", "Approval gate and outbox", "Terminal surface"); this file is a map and a list of rules that bite when you edit.

## Key Files
| File | Description |
|------|-------------|
| `runner.py` | `GoalRunner`: `start`, `execute`, `resume`, `answer`, `stop`, `redeliver` and the read helpers. The only entry point for surfaces. |
| `spec.py` | `GoalSpec`, `ItemSpec`, `Select`, `Subagent`, `BeforeRun`, `Deliver`; construction-time validation; `spec_hash`. |
| `registry.py` | `GoalRegistry` (cross-spec and Toolbox checks, `FORBIDDEN_GOAL_TOOLS`), `discover`, `default_registry`, `ready_goals`, `all_goals`. |
| `criteria.py` | `Criterion` subclasses (done checks), `CheckContext`, `inputs(...)` / `profile(...)` references. |
| `items.py` | `make_save_tool` (generates `save_<kind>`), selection of upstream records (`resolve_selection`, `StoreLookup`), `missing_fields`, `StartRefused`. |
| `agents.py` | `build_goal_agent`: the only place goal agents are built (lead, subagents, no-tool `general-purpose`). |
| `guard.py` | `GoalGuard` middleware (admission, step count, tool cost) and `fence_result` for outside text. |
| `ledger.py` | `RunLedger` (atomic budget and step admission), `StepWriter`, `GoalTracker` (second door for calls outside the guard). |
| `gate.py` | Approval rows and parking (`ask_points`, `ask_budget`, `ask_delivery`, `apply_answer`, `settle_delivery`, `delivery_outcomes`). |
| `outbox.py` | Dry-run sender (`deliver`, `preview`, `item_hash`, `parent_block`). Not a tool. |
| `export.py` | `build_output` and `write_exports`: `output.json`, `output.md`, `output.csv` under `clients/<client>/goals/<goal>/<run id>/`. |
| `channels.py` | Character limits, contact validation (`validate_contact`), `fitting_channel`, `lead_key`, URL checks (`public_url_problem`, `person_page`). |
| `cli.py` | Terminal surface for `run.py goals`, `goal`, `leads`; calls `GoalRunner` and prints. |
| `leadbook.py` | Owner's view of leads (`list_leads`, `set_lead_status`, `delete_lead`); shared by `cli.py` and `web/goal_routes.py`. |
| `definitions/` | One file per goal; has its own `AGENTS.md`. |

## Subdirectories
| Directory | Purpose |
|-----------|---------|
| `definitions/` | Goal specs, discovered by file (see `definitions/AGENTS.md`). |

## For AI Agents
### Working In This Directory
- Surfaces (`cli.py`, `marketing/web/goal_routes.py`, `goal_jobs.py`) call `GoalRunner` and `leadbook` only. Do not put goal logic in either surface.
- Senders are not tools. Nothing outside `gate.py` and `runner.py` may import `outbox`, no Toolbox tool may reach `add_outbox`, `decide`, `park`, `stop_run` or `create_approval`, and no goal may hold a sender. Enforced by two tests in `tests/test_goal_gate.py`: `test_no_sender_is_a_tool_or_in_any_agent_tool_list` (which files under `marketing/` import `outbox`, and that no tool of any registered goal is a sender) and `test_no_tool_or_goal_definition_names_the_outbox_writer_or_an_approval_decision` (the names, in `marketing/tools/` and `definitions/`).
- `agents.py` `build_goal_agent` is the only place goal agents are built. Every node of the compiled graph needs the guard, an explicit tool list and no file writes; `test_every_agent_in_the_compiled_graph_has_the_guard_and_no_file_writes` in `tests/test_goal_runner.py` walks the graph.
- Break the property on purpose: after changing `outbox.py`, the delivery part of `gate.py`, or `agents.py`, remove the check you rely on and confirm a test in `tests/test_goal_gate.py` (outbox, gate) or `tests/test_goal_runner.py` (agents) fails. If none fails, add a test.
- A pause is a row in `approvals` plus status `waiting_approval`, written together by `Store.park`. Never use a LangGraph interrupt. Goals may not list `ask_human` (`registry.FORBIDDEN_GOAL_TOOLS`); use an approval point.
- Every callable in a spec must be a module-level function. `spec_hash` names functions by qualified name plus source text, and the runner compares it on resume; a lambda or closure has no stable hash. Changing a function body makes unfinished runs `stale`.
- Checks that need only one spec go in `GoalSpec.__post_init__` so a broken definition fails at import. Checks across specs or the Toolbox go in `registry.py`.
- Contact, URL and limit rules live in `channels.py`; change them there, not in a goal.
- A new criterion needs a `description`, `_check`, and tests with passing, failing and `not_checked` records; `tests/test_criteria.py` fails if one is never exercised.
- Tool results from outside reach the model fenced by `guard.fence_result`; keep `OWN_FENCES` in step when a tool fences its own output.

### Testing Requirements
Run only the files for the module you changed. The full suite takes about 16 minutes.
```
.venv\Scripts\python.exe -m pytest tests/test_goal_runner.py tests/test_goal_gate.py -q
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m mypy
```
| Module | Tests |
|--------|-------|
| `runner.py`, `agents.py` | `tests/test_goal_runner.py`, `tests/test_goal_review.py` |
| `gate.py`, `outbox.py` | `tests/test_goal_gate.py`, `tests/test_goal_foundation.py` |
| `guard.py`, `ledger.py`, `export.py` | `tests/test_goal_guard.py`, `tests/test_goal_review.py`; `fence_result` in `tests/test_goal_foundation.py`; export output also through `tests/test_goal_seams.py` (`order_by`) and the per-goal tests |
| `spec.py`, `registry.py` | `tests/test_goal_spec.py`, `tests/test_goal_seams.py` |
| `items.py` | `tests/test_goal_guard.py`, `tests/test_goal_foundation.py`, `tests/test_goal_runner.py` |
| `criteria.py` | `tests/test_criteria.py` |
| `channels.py` | `tests/test_channels.py` |
| `cli.py`, `leadbook.py` | `tests/test_goal_cli.py` |
| web goal pages | `tests/test_web_goals.py` |

`[tool.mypy] files` in `pyproject.toml` lists the whole `marketing/goals` directory, so a new module here is already type-checked.

### Common Patterns
- Offline tests use the toy goals in `tests/goal_toys.py` with a scripted fake model and `GoalRegistry()` built per test.
- A goal-level outcome is never an exception from `execute`; it is a run status (`done`, `not_done`, `waiting_approval`, `failed`, `stopped`, `stale`).
- Cost: every model and paid tool call goes through `RunLedger`; a call with no price fails the run closed.

## Dependencies
### Internal
`marketing/core/store.py` (all persistence), `marketing/core/profile.py`, `marketing/core/text.py`, `marketing/core/workspace.py`, `marketing/core/tracker.py`, `marketing/core/limits.py`, `marketing/core/prompt_parts.py`, `marketing/tools/` (Toolbox, `metering.py`), `marketing/providers/` (models, prices, `image.py` from `ledger.py`).

### External
`deepagents`, `langchain` / `langgraph` (agents, middleware, callbacks), `pydantic`.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
