# tools

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
Every tool an agent can call, handed out by name through `Toolbox` in `__init__.py`. The three older agents and the goal runner both use it. CLAUDE.md sections "Tools", "Goal 1: find leads" (`find_businesses`, `read_page`), "Goal 3" (`read_first_messages`) and "Goal 5" (`generate_post_image`) describe behaviour; this file says where things are and which rules bite when you edit here.

## Key Files
| File | Description |
|------|-------------|
| `__init__.py` | `Toolbox`: `EFFECTS`, `COSTS`, `WRAPPED = {"search", "extract", "suggest"}`, `get`, `names`, `effect`, `effect_of`, `cost_of`. Exports `Toolbox`, `ToolCost`, `ToolDef`, `report_cost`. |
| `metering.py` | `ToolCost` (`estimate`, optional `actual`), `ToolDef` (for `extra=` tools), `report_cost`, `collecting`, `is_error_output`, and the Tavily rules `TAVILY_SEARCH`, `TAVILY_EXTRACT`. |
| `web.py` | `make_search(max_results=None)`, `make_extract()` (Tavily; `TAVILY_MAX_RESULTS`, `TAVILY_EXTRACT_DEPTH`). |
| `leads.py` | `make_find_businesses`, `FIND_BUSINESSES_COST`, `KnownLeads`, `LeadSourceError`, `source_problem`, `treg_client`. Sources `tavily` (default) and `treg`. |
| `page.py` | `make_read_page`, `chrome_loader`, `private_address`, `blocked_reason`, `browser_error`. A reader, not a browser agent. Never raises. |
| `media.py` | `make_post_image`, `POST_IMAGE_COST`, `text_problems`, `style_prefix`, `provider_identity`, `approval_mismatch`, `overcharge`. |
| `messages.py` | `make_read_first_messages`, `follow_up_channel`. Reads the goals store; returns no address. |
| `upload.py` | `make_attach_file`, `page_allowed`, `MAX_UPLOAD_BYTES`. Used by the ads operators, not a Toolbox tool. |
| `files.py`, `keywords.py`, `links.py`, `human.py` | `read_spreadsheet`, `suggest` (`google_suggest`), `check_links`, `ask_human`. |

## For AI Agents
### Working In This Directory
- **Registration.** `Toolbox._builders` maps a name to a builder; each tool is built once on first `get`. Only `WRAPPED` tools pass through the optional `tool_wrapper` (`wrap`), which is how `tests/tool_cache.py` caches Tavily. `find_businesses` builds its own search through `web.make_search(20)` and the toolbox's wrapper.
- **Effects.** Every builder needs an entry in `Toolbox.EFFECTS`: `read` (free), `local` (local state), `spend` (paid). The constructor raises without one. There is deliberately no effect for sending or publishing: senders are called by the runner after approval and are never tools.
- **Cost rules.** Every `spend` tool needs an entry in `Toolbox.COSTS` (a `ToolCost` from `metering.py`), or the constructor raises. `estimate(args)` must be an upper bound. A tool that learns its real cost calls `report_cost(usd)`; `report_cost(0.0)` says nothing was sent. A tool that raises must say whether a request was sent, or it is charged the estimate.
- **`extra` and `services`.** `Toolbox(root, wrap, extra={name: ToolDef}, services={...})`. `extra` cannot replace a real tool and is how tests add toys. `services` (`store`, `client`, `goal`, `run_id`, `run_dir`, `image_provider`, `treg_client`, `page_loader`) is the test seam; read it inside the builder, not at import.
- **The browser is not a Toolbox tool.** It comes from `StagehandMiddleware`, added only when a `stagehand` is passed. `read_page` is a headless read of one public page. It must never click or sign in, and it answers failures as text starting `Not read: ` (or `Busy`) instead of raising, because a raising read tool ends a goal run.
- **No gate references.** `test_no_tool_or_goal_definition_names_the_outbox_writer_or_an_approval_decision` in `tests/test_goal_gate.py` parses every `*.py` under this directory (and `goals/definitions/`). It fails on the names `add_outbox`, `decide`, `park`, `stop_run`, `create_approval` as attributes, identifiers or exact string constants, on `outbox.deliver` / `outbox.preview`, and on any import of `outbox` or `gate`. Do not use those names for variables either. Tools read and save records; nothing behind the gate.
- **`upload.py`.** `attach_file` takes files only from `/assets/` (no dot-names, resolved path must stay inside), refuses over 50 MB, and uploads only to a page on the platform's allowed domains (`page_allowed`).
- **Fenced output.** Results from strangers (`find_businesses`, `read_first_messages`) fence their text with `<` escaped; `goals/guard.py` `OWN_FENCES` names the two tools that keep their own tags. A new tool that returns outside text needs the same care.

### Testing Requirements
```
.venv\Scripts\python.exe -m pytest tests/test_tools.py tests/test_page_reader.py tests/test_goal_find_leads.py tests/test_goal_guard.py tests/test_goal_spec.py tests/test_goal_gate.py -q
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m mypy
```
- `test_tools.py` covers `files`, `keywords`, `links`. `test_goal_post_copy.py` covers `media.py`, `test_goal_follow_up.py` covers `messages.py`, `test_ads_wiring.py` covers `upload.py`.
- Effects and cost rules: `test_goal_spec.py` (`test_every_toolbox_tool_has_an_effect_and_none_sends`) and `test_goal_guard.py` (`test_toolbox_refuses_a_spend_tool_without_a_cost_rule`, `test_every_spend_tool_has_a_cost_rule_and_tavily_follows_the_credit_price`).
- Offline tests cannot reach the network; use `httpx.MockTransport` or a fake `page_loader`.

### Common Patterns
**Add a tool:**
1. Write `make_<name>(toolbox)` in a new module (or `make_<name>(root)` for a file tool). Read `toolbox.services` inside it.
2. Add the builder to `Toolbox._builders` and an entry to `Toolbox.EFFECTS`.
3. If the effect is `spend`, define a `ToolCost` and add it to `Toolbox.COSTS`; call `report_cost` for real costs.
4. Add the name to the `tools` of the goal spec that uses it (the registry checks it exists).
5. Add tests, with the network replaced; break the property on purpose once to see a test fail.
6. List every new environment variable in `.env.example`, read as a literal `os.getenv("NAME", ...)` (`tests/test_ground.py` fails otherwise).
7. Add the module to `[tool.mypy] files` in `pyproject.toml`; the older modules there are unchecked, new ones need full annotations.

## Dependencies
### Internal
- `marketing/core/tracker.py` (via `metering.py`), `marketing/providers/` (treg, image), `marketing/goals/channels.py` (`public_url_problem`, `person_page`), `marketing/goals/criteria.py` (`is_http_url` in `page.py`, `image_check` in `media.py`), `marketing/core/profile.py` and `marketing/core/store.py` (`media.py`), `marketing/core/text.py`, the goals `Store` through `services`.
- Consumed by `marketing/goals/agents.py`, `marketing/goals/registry.py`, and each agent's `agent.py`.

### External
- `langchain-tavily`, `langchain-core`, `httpx`, Stagehand's Python client (for `read_page` and `attach_file`), a local Chrome.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
