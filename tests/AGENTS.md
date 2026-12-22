# tests

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
The offline pytest suite plus the live case runner. The pytest files replace the model with `GenericFakeChatModel` subclasses (or the scripted models in `goal_toys.py`) and the network with `httpx.MockTransport`; they test wiring, limits, gates and rules, not prompts. Prompts are judged only by `run_cases.py`, which calls real models and costs money. Architecture lives in the root `CLAUDE.md`; this file maps tests to what they guard.

## Key Files
### Not pytest files, or shared setup
| File | Description |
|------|-------------|
| `conftest.py` | Defaults `ANTHROPIC_API_KEY` / `TAVILY_API_KEY` to a dummy value with `setdefault`, so a real key already in the shell is kept; forces sentinel `OPENROUTER_API_KEY` and `TREG_TOKEN` (`SENTINEL_KEYS`); autouse `no_network` fixture fails any test that connects to a non-loopback address and also asserts after the test, so code that swallows the error still fails |
| `goal_toys.py` | Toy goals (`toy_leads`, `toy_cards`, `toy_notes`, `toy_posts`), toy tools and scripted fake models with real usage numbers; registered on a private `GoalRegistry`, never in `definitions/` |
| `run_cases.py` | Live case runner, not pytest. Real model calls, costs money. Never run it unless the user asks |
| `checks.py`, `checks_content.py`, `checks_ads.py` | Scorers for research, content and ads case output (PASS/FAIL/WARN/SKIP); no model calls |
| `tool_cache.py` | Disk cache for paid Tavily calls during case runs (`.tool_cache/`) |

### Agents wiring
| File | Guards |
|------|--------|
| `test_wiring.py` | research agent build: tools, prompts, permissions |
| `test_content_wiring.py` | content agent build |
| `test_ads_wiring.py` | ads agent build and the launch gate (`launch.py`, `PublishGuard`, `BrowserTurns`) |
| `test_limits.py` | per-request budget, task limits, tool cache |
| `test_intake.py` | client intake and `brand.md` |
| `test_checks_content.py` | content case checks; `run_cases.py --list` |

### Goals platform
| File | Guards |
|------|--------|
| `test_goal_spec.py` | `GoalSpec` validation, `spec_hash`, `GoalRegistry`, Toolbox effects |
| `test_goal_spec_only.py` | spec-only goals, parametrised over the registry |
| `test_criteria.py` | every done criterion: passing, failing, `not_checked` |
| `test_channels.py` | `goals/channels.py`: limits, contact rules, lead keys |
| `test_goal_guard.py` | run ledger, `GoalGuard`, generated save tool, selection, export |
| `test_goal_runner.py` | `GoalRunner` on the toy goals; walks compiled agent graphs |
| `test_goal_gate.py` | approval gate, outbox, hash rule, dry run only |
| `test_goal_review.py` | regression tests for the four M5 review findings |
| `test_goal_foundation.py` | map inputs fencing, `Select.skip`, completeness rule |
| `test_goal_seams.py` | `services=`, `preflight`, `order_by` |
| `test_goal_cli.py` | `run.py goals|goal|leads` through `marketing/goals/cli.py` |
| `test_goal_find_leads.py` | Goal 1 end to end, both lead sources |
| `test_goal_first_contact.py` | Goal 2 end to end (runs Goal 1 first) |
| `test_goal_follow_up.py` | Goal 3 end to end (Goals 1 and 2 first) |
| `test_goal_content_plan.py` | Goal 4 end to end |
| `test_goal_post_copy.py` | Goal 5 end to end, fake and mocked image providers |
| `test_goal_cases.py` | `cases/goals.yaml` stays valid against the registry (offline) |

### Providers, tools, core
| File | Guards |
|------|--------|
| `test_providers_llm.py` | model specs, roles, fail-closed prices |
| `test_providers_media.py` | image and video providers |
| `test_providers_treg.py` | treg client, allowed endpoints, cost headers |
| `test_tracker_costs.py` | `RunTracker` pricing, `add_cost`, reservations |
| `test_tools.py` | `marketing.tools`, tracker, `checks.py`, `tool_cache.py` |
| `test_page_reader.py` | `read_page` with a fake loader |
| `test_text.py` | language detection, Arabic-aware names, domains, slugs |
| `test_profile.py` | `BusinessProfile` and the intake that saves it |
| `test_store.py` | `Store`: migrations, constraints |
| `test_ground.py` | repo rules: env names, tests stay offline (see below) |

### Web
| File | Guards |
|------|--------|
| `test_web.py` | accounts, CSRF, intake, agent runs, files |
| `test_web_goals.py` | goal pages: start, approvals, leads, limits, isolation, RTL |

## Subdirectories
| Directory | Purpose |
|-----------|---------|
| `cases/` | live case definitions for `run_cases.py` (see `cases/AGENTS.md`) |
| `fixtures/` | recorded or constructed inputs (see `fixtures/AGENTS.md`) |
| `results/`, `.tool_cache/` | git-ignored runtime output of `run_cases.py`; no AGENTS.md |

## For AI Agents
### Working In This Directory
- A new `test_*.py` is picked up automatically; `conftest.py` puts the repo root and `tests/` on `sys.path`, so `import goal_toys` and `from conftest import ...` work.
- Never add a test that needs a key, a network or a real model. The `no_network` fixture is autouse and cannot be switched off per test.
- Do not read provider keys from the environment in a test; they are sentinels and some tests assert the sentinel string leaks nowhere.
- A new env var read by code must go in `.env.example`, as a literal name in `os.getenv("NAME", ...)`, or `test_ground.py` fails.
- A new module checked by mypy must be added under `[tool.mypy] files` in `pyproject.toml`.

### Testing Requirements
```powershell
.venv\Scripts\python.exe -m pytest tests/test_wiring.py -q            # one file
.venv\Scripts\python.exe -m pytest tests/test_wiring.py::test_name -q # one test
.venv\Scripts\python.exe -m pytest tests -q > pytest.log 2>&1         # full suite
```
- The full suite takes about 16 minutes on this machine. Run it in the background with a log file and iterate on targeted files.
- `test_criteria.py` fails if a criterion class in `goals/criteria.py` is never exercised; a new criterion needs passing, failing and `not_checked` tests.
- `test_goal_spec_only.py` is parametrised over the default registry, so a new spec-only goal is covered without a new test.
- `test_ground.py` fails when an env name read by `marketing/` or `run.py` is missing from `.env.example`.
- Gate tests (`test_goal_gate.py`, `test_ads_wiring.py`, `test_goal_runner.py`): when you change `launch.py`, `outbox.py`, the delivery part of `gate.py` or `agents.py`, break the property on purpose and check that a test fails.
- A change to `build_agent`, workspace rules or limits needs a matching test in the wiring files.

### Common Patterns
- Money in the toy tests is exact: 1,000,000 input tokens cost $0.10 on the toy model (`goal_toys.py`).
- Goal tests build a `GoalRunner` with `services={...}` (a `TregClient` on a mock transport), `model_factory`, `tool_wrapper` or `extra_tools` instead of patching modules.
- Provider tests load JSON from `fixtures/providers/` and answer with `httpx.Response`: `test_providers_treg.py` and `test_providers_media.py` through a local `fixture(name)` helper, `test_tracker_costs.py` and `test_goal_seams.py` by reading the file inline.
- Web tests call `create_app()` on a temp database and clients folder, passing `manager_options` / `goal_options`.

## Dependencies
### Internal
`marketing/` (agents, core, goals, providers, tools, web), `run.py`, `.env.example`, `BLOCKERS.md`.
### External
`pytest`, `httpx`, `pyyaml`, `langchain-core` fake models, `ruff` and `mypy` (`requirements-dev.txt`).

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
