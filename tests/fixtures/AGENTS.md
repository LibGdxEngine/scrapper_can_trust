# fixtures

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
Input data for offline tests and live cases: a client folder template and canned provider responses. This one file documents every subfolder.

## Hard constraint: no AGENTS.md or README below this folder
Do NOT create any file that is not a fixture inside `coffee-germany/` or `coffee-germany/research/`. `run_cases.py` and `test_checks_content.py` copy `coffee-germany/` whole into a client workspace with `shutil.copytree`, and `checks.py` counts every `*.md` in `research/` except `request.md` as a report, so an added Markdown file changes test and case results and is read by the agents as client material.

`leads/` and `providers/` have no such test: their files are loaded by name, and only `providers/treg_*.json` is globbed (see below). They get no `AGENTS.md` either, because this file documents them; keep them to fixtures.

## Subdirectories
| Directory | Purpose | Read by |
|-----------|---------|---------|
| `coffee-germany/` | client folder template: `brand.md` and `research/` (`request.md`, `audience.md`, `competitors.md`, `keywords.md`, `brief.md`) | `run_cases.py` (cases with `fixture: coffee-germany` in `content.yaml`, `ads.yaml`), `test_checks_content.py`, `checks_content.py` and `checks_ads.py` (path constant) |
| `leads/` | Goal 1 lead-source responses | `test_goal_find_leads.py` |
| `providers/` | provider responses on `httpx.MockTransport` | `test_providers_treg.py`, `test_providers_media.py`, `test_tracker_costs.py`, `test_goal_seams.py` |

## Key Files
### leads/
| File | Description |
|------|-------------|
| `tavily_search_cairo.json` | Tavily search shape for `LEADS_SOURCE=tavily`; one result has no title and must be dropped |
| `treg_maps_cairo.json` | treg Maps response for `LEADS_SOURCE=treg`; field names vary on purpose to exercise the candidate lists; one place has no name; one name tries to close the fence |

### providers/
| File | Description |
|------|-------------|
| `treg_maps.json`, `treg_search.json`, `treg_extract.json`, `treg_empty.json` | treg endpoint responses (envelope plus items) |
| `openrouter_chat.json` | chat completion with usage and cost (`test_tracker_costs.py`) |
| `openrouter_image.json`, `openrouter_image_no_cost.json` | image responses with and without `usage.cost` |
| `openrouter_video_submit.json`, `_in_progress.json`, `_completed.json`, `_failed.json` | video job lifecycle |

## For AI Agents
### Working In This Directory
- Every `providers/treg_*.json` must contain `"_unverified": true` and a `"_note"` that includes the text `not recorded`. `test_providers_treg.py::test_fixtures_are_marked_unverified` globs `treg_*.json` in `providers/` and asserts both. Reason: treg publishes no example response (`BLOCKERS.md` B1), so these files are built from its catalog schema and envelope, and the item field names are guesses the adapter's candidate lists must cover. Replace them with recorded responses once a real `TREG_TOKEN` exists, and drop the marker then. `leads/treg_maps_cairo.json` carries the same marker but that test does not glob it.
- The `providers/openrouter_*.json` files are constructed too, not recorded from a live call (`BLOCKERS.md` B2). They carry only a `"_note"` saying so, no `"_unverified"` key, and no test enforces one.
- Hosts are `.example` or `.test`, which `channels.public_url_problem` lets through. Never put a real business, person or contact in a fixture.
- Load JSON as UTF-8 (`read_text(encoding="utf-8")`); some fixtures hold Arabic or accents.

### Testing Requirements
```powershell
.venv\Scripts\python.exe -m pytest tests/test_providers_treg.py tests/test_providers_media.py tests/test_tracker_costs.py tests/test_goal_seams.py tests/test_goal_find_leads.py -q
```

### Common Patterns
- Tests feed a fixture to `httpx.Response(200, json=...)` inside a `MockTransport` handler; variants are built as `{**fixture("x.json"), "status": ...}`.

## Dependencies
### Internal
`BLOCKERS.md` (B1), `marketing/providers/`, `marketing/tools/leads.py`, `marketing/goals/channels.py`.
### External
`httpx`.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
