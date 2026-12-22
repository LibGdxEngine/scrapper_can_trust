# definitions

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
One file per goal. Each file exposes `SPEC` (one `GoalSpec`) or `SPECS` (a sequence); `registry.discover()` imports every module in this package whose name does not start with `_`, skipping sub-packages, in sorted name order, and registers the specs upstream-first, so a file may require a goal defined in a file that sorts later. A module with neither `SPEC` nor `SPECS`, or exposing a non-`GoalSpec`, raises `SpecError` at import. The framework is described in `CLAUDE.md` ("Goals: spec, registry, criteria", "Goal 1" to "Goal 5", "Spec-only goals").

## Key Files
| File | Goal key | Executor | Status | Requires |
|------|----------|----------|--------|----------|
| `find_leads.py` | `find_leads` | agentic | ready | none |
| `first_contact.py` | `first_contact` | map | ready | `find_leads` |
| `follow_up.py` | `follow_up` | map | ready | `find_leads` |
| `content_plan.py` | `content_plan` | agentic | ready | none |
| `post_copy.py` | `post_copy` | map | ready | `content_plan` |
| `market_research_report.py` | `market_research_report` | agentic | spec_only | none |
| `competitor_watch.py` | `competitor_watch` | agentic | spec_only | none |
| `ad_campaign.py` | `ad_campaign` | agentic | spec_only | none (its `todo` says it should consume `market_research_report`) |
| `seo_article_series.py` | `seo_article_series` | agentic | spec_only | none |
| `landing_page_copy.py` | `landing_page_copy` | agentic | spec_only | none |
| `email_newsletter.py` | `email_newsletter` | agentic | spec_only | none |
| `review_replies.py` | `review_replies` | agentic | spec_only | none |
| `promo_video.py` | `promo_video` | map | spec_only | `content_plan` |
| `monthly_performance_report.py` | `monthly_performance_report` | agentic | spec_only | none |
| `_spec_only.py` | none | none | helpers | Shared helpers (`short_hash`, `readable_key`, `text_of`, `wants_delivery`) for the spec-only files; skipped by discovery. |
| `__init__.py` | none | none | none | Package docstring only. |

Ready means the file sets no `status` (the default is `ready`); spec-only files set `status="spec_only"`.

## For AI Agents
### Working In This Directory
- Adding a goal is one new file here. If the goal needs a change to `runner.py`, `gate.py`, `registry.py` or `spec.py`, you have found a foundation defect: fix or report that, do not special-case the goal.
- Every callable in a spec (key rules, predicates, payload functions, `preflight`) is a module-level function. Its source text is hashed by `spec_hash`; editing a body makes unfinished runs of that goal `stale`.
- Never name the outbox writer or an approval decision in a definition: `add_outbox`, `decide`, `park`, `stop_run`, `create_approval`, `outbox.deliver` / `outbox.preview`, or an import of `outbox` or `gate`. `test_no_tool_or_goal_definition_names_the_outbox_writer_or_an_approval_decision` in `tests/test_goal_gate.py` scans `marketing/tools/**/*.py` and `marketing/goals/definitions/*.py` for them. Delivery is declared with `Deliver`; the runner calls the sender.
- No `ask_human` in `tools` or in a subagent's tools (the registry refuses it). Ask through `BeforeRun` or `Deliver`.
- Tools are Toolbox names, listed explicitly, each with an effect; a `spend` tool also needs a cost rule in `Toolbox.COSTS`.
- A spec-only goal may select only from a ready goal.

### Make a spec-only goal ready
Follow `CLAUDE.md` section "Spec-only goals" ("To make one ready"):
1. Write and test the prompts (`lead_prompt`, `record_prompt` for `map`, subagent prompts) against a model.
2. Add the tools named in `todo` to the Toolbox with an effect (and a cost rule for `spend`) and list them in `tools`.
3. Add the criteria the `todo` says are missing, with passing, failing and `not_checked` tests.
4. Set `status="ready"` and clear `todo`.
5. Add an end-to-end test with a fake model, like `tests/test_goal_content_plan.py`; for a goal that spends or sends, test that nothing is called before the approval.

### Testing Requirements
```
.venv\Scripts\python.exe -m pytest tests/test_goal_spec_only.py -q
.venv\Scripts\python.exe -m pytest tests/test_goal_find_leads.py -q
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m mypy
```
| Goal | Test file |
|------|-----------|
| `find_leads` | `tests/test_goal_find_leads.py` (also `tests/test_page_reader.py` for `read_page`) |
| `first_contact` | `tests/test_goal_first_contact.py` |
| `follow_up` | `tests/test_goal_follow_up.py` |
| `content_plan` | `tests/test_goal_content_plan.py` |
| `post_copy` | `tests/test_goal_post_copy.py` |
| all spec-only goals | `tests/test_goal_spec_only.py`, parametrised over `KEYS`, so a new spec-only file is covered without a new test; its `PROPOSED` set also needs the new key |
| live-case YAML for the ready goals | `tests/test_goal_cases.py` (checks `tests/cases/goals.yaml`) |
| gate scan of every file here | `tests/test_goal_gate.py` |

### Common Patterns
- Prompts are plain module constants; a record's key rule is a module-level `key=` function on `ItemSpec`.
- Later goals reuse earlier goals' code (`follow_up.py` and `first_contact.py` both define `LEAD_GOAL = "find_leads"`; `follow_up` uses `first_contact.delivery_address`). Keep shared helpers module-level.
- Spec-only files import helpers from `_spec_only.py`; a helper there must also be a plain module-level function.

## Dependencies
### Internal
`../spec.py`, `../criteria.py`, `../channels.py`, `marketing/tools/` (`leads.py`, `media.py`, `messages.py`; every other tool, `read_page` included, only by its Toolbox name), `marketing/providers/video.py` (`promo_video.py`), `marketing/core/profile.py`, `marketing/core/text.py`. Inside this folder `follow_up.py` imports `first_contact.py`, and the spec-only files import `_spec_only.py`.

### External
`pydantic`.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
