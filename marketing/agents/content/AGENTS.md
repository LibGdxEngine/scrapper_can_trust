# content

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
The content agent. A lead plans pieces in `/content/plan.md`, starts one `writer` task per piece (`/content/drafts/<slug>.md`) and one `editor` task per draft. Registry name `content`. It has no browser; fact lookups use Tavily.

## Key Files
| File | Description |
|------|-------------|
| `config.py` | `NAME = "content"`, `MODEL` (`CONTENT_MODEL`), `HAS_BROWSER = False`, `OUTPUT_FOLDER = "content"`, `ARCHIVE_EACH_REQUEST = None`, `USES_BRAND = True`, limits `MAX_WRITER_MODEL_CALLS`, `MAX_EDITOR_MODEL_CALLS`, `MAX_FACT_LOOKUPS`, `MAX_TASKS` |
| `agent.py` | `build_agent`. Reads `brand.md` once at build time (`read_brand`, `brand_block`) and appends it to all three prompts. Ignores `stagehand`. Writable folder `content`; `content/drafts` is created up front |
| `prompts.py` | `LEAD_PROMPT`, `WRITER_PROMPT`, `EDITOR_PROMPT`, shared `CONTENT_MARKERS`, `FACT_RULES`, `DRAFT_SHAPE`, `FORMAT_RULES` |

## For AI Agents
### Working In This Directory
- The brand profile is copied into the prompts when the agent is built, so a changed `brand.md` is seen only by a newly built agent (the web and terminal intake regenerate it; see CLAUDE.md "Business Profile").
- `ARCHIVE_EACH_REQUEST = None` and one thread per session: follow-ups such as "shorten post 2" rely on it. Do not add archiving.
- The writer has `search` and `extract` with per-piece limits (`MAX_FACT_LOOKUPS`); the editor has `tools: []` and only edits an existing draft in place and sets its `Status`.
- `tests/checks_content.py` (`draft_parts`) parses drafts from `/content/drafts/*.md` by their headings. If you change the draft shape in `prompts.py` (`DRAFT_SHAPE`), update the checks and `tests/test_checks_content.py`.
- The goals platform has its own content-like goals (`content_plan`, `post_copy` in `marketing/goals/definitions/`); they do not use this package.

### Testing Requirements
- `.venv\Scripts\python.exe -m pytest tests/test_content_wiring.py -q`
- `.venv\Scripts\python.exe -m pytest tests/test_checks_content.py -q`
- `.venv\Scripts\python.exe -m pytest tests/test_wiring.py tests/test_limits.py -q` (both build the content agent).
- Live cases (cost money): `tests/cases/content.yaml` scored by `tests/checks_content.py`; `.venv\Scripts\python.exe tests/run_cases.py --agent content`.

### Common Patterns
- `file_access(root, config.OUTPUT_FOLDER, subfolders=(...))` is spread into `create_deep_agent`, so lead and subagents share the same write rules.
- Prompts are built as `CONTENT_MARKERS + """..."""` and then `+ brand`.

## Dependencies
### Internal
`marketing/core/limits.py` (`lead_limits`, `task_limits`), `core/models.py`, `core/prompt_parts.py` (`brand_block`), `core/workspace.py` (`file_access`, `read_brand`), `marketing/tools/` (`ask_human`, `check_links`, `search`, `extract`).
### External
`deepagents`, `langgraph` (`InMemorySaver`).

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
