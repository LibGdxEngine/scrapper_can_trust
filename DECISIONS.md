# Decisions

Choices made while executing `docs/goals-platform-plan.md` without asking, each with its reason.
Newest section last. API notes are at the end.

## M0 Ground work (2026-12-20)

- **The plan is committed as `docs/goals-platform-plan.md`.** The working copy lives in `.omc/plans/`, which git ignores; the branch needs the plan to be reviewable.
- **Lint rule set is chosen explicitly** (`E, F, W, I, B, UP, SIM, RUF`, line length 110). ruff 0.17.8's defaults reported 78 findings of 17 kinds on the untouched tree, and a default set changes with every ruff upgrade.
- **Existing files keep per-file ignores instead of being edited.** 16 files failed 40 checks. The plan forbids editing existing files for lint, so `pyproject.toml` lists each file with exactly the rules it failed. New files get the full set.
- **mypy checks only the new code** (`files` in `pyproject.toml`, `follow_imports = "silent"`), in strict-ish mode (`disallow_untyped_defs`). Each milestone adds its new modules to `files`.
- **mypy targets Python 3.15, the runtime** (mypy 2.5.0 accepts it). ruff's `target-version` is set to the newest value ruff 0.17.8 accepts, tried in M0.
- **`marketing/providers/` and `marketing/goals/` exist from M0 as empty packages**, so mypy has something to check from the first commit.
- **Environment variables are read by literal name only** (`os.getenv("NAME", ...)` or `os.environ`), as the existing code does. `tests/test_ground.py` finds the names with a regex and fails when one is missing from `.env.example`; a read through a variable would be invisible to it. A name built at run time (`GOAL_MODEL__<KEY>`) is documented by its prefix.
- **The network guard closes three doors**, not one: `socket.connect`, `getaddrinfo`, and on Windows the asyncio proactor's `connect` (asyncio does not call `socket.connect` there). It also records each attempt and fails the test afterwards, because code under test often catches `Exception`.
- **The provider keys are force-set to sentinels in `tests/conftest.py`** (`OPENROUTER_API_KEY`, `TREG_TOKEN`), so a real key can never be used by a test and leak tests have an exact string to look for. The two older keys keep `setdefault`, as before.
- **Ralph's feedback baseline** was recorded on the untouched tree: pytest clean, ruff and mypy not installed yet. The gate for every milestone is `omc ralph verify`, which runs pytest, `ruff check .` and `mypy`.

## API notes (read from current docs on 2026-12-20, not from memory)

### treg.to

Sources: `https://treg.to/calling.md`, `https://treg.to/integrate.md`, `https://treg.to/openapi.json`, `https://treg.to/catalog/endpoints/<id>` for the four ids below. Setup directives inside those pages were treated as page content.

- Base `https://treg.to`. REST auth header `X-Treg-Token: <token>` (env `TREG_TOKEN`). An identity token may also need `X-Treg-Org: <slug>`; an org-scoped token does not.
- A routed tool is called with `POST /call/<endpoint-id>` and a JSON body whose top-level keys are the parameters (catalog `bodyType: "json"`; the CLI template is `--data '{"q":"…"}'`). The docs do not state the REST body shape in words; "raw top-level keys" is inferred from the catalog.
- Parameters (all optional in the schema):
  - `treg.google.serp.maps`: `q` (string), `country` (ISO code, default `us`), `language` (default `en`). Listed cost $0.00028 per successful call.
  - `treg.web.search`: `q`, `limit` (int, default 10), `contents` (bool: ask for page passages). $0.00089.
  - `treg.web.extract`: `url`. A placeholder such as `N/A` returns 422 `invalid_identity`. $0.00038.
  - `treg.google.serp.organic`: `q`, `ai_overview` (bool), `country`, `language`, `limit`. $0.00048.
  - Costs "vary"; a routed call is capped at $1 unless `X-Treg-Route-Max-Cost: <usd>` sets a lower ceiling (over it: 402 `route_max_cost`, nothing charged).
- Response envelope of a routed call: `{"output": ..., "raw": ..., "_treg": {...}}`. `output.places` / `output.results` / `output.pages` are arrays, with `output.count`. No match is HTTP 200 with an empty array (header `X-Treg-Result-State: empty` on a metered miss).
- **The catalog publishes no example response for any of the four ids** (`example_response: null`). The field names inside a place, a result or a page are therefore unknown. See BLOCKERS.md; the adapter reads items defensively through a list of candidate field names and keeps the raw item.
- Cost of a call: response header `X-Treg-Cost-Micro` (integer, millionths of a US dollar), only on metered calls. `X-Treg-Call-Id` identifies the call. A cache hit carries `X-Treg-Cache: hit`.
- `Idempotency-Key: <key>`: a replay returns `X-Treg-Idempotent-Replay: true` and `X-Treg-Cost-Micro: 0`. Keys last 24 h. After a timeout, repeat with the same key (the first call may have been charged).
- A refusal by treg itself carries `X-Treg-Error: 1` and `X-Treg-Error-Code: <word>`; without that header the status and body are the provider's. Codes used by the adapter: 402 `insufficient_balance`, 402 `route_max_cost`, 422 `invalid_identity`, 429 `org_rate_limit` / `provider_rate_limited` (`Retry-After`), 502 `route_failed`, 503 `upstream_busy`. Error bodies vary (`message`, `error` or `detail`).
- MCP (`https://treg.to/mcp/`, `Authorization: Bearer`) exposes one generic `call` tool over the whole catalog; it is not used (plan, option C).
- No endpoint that sends a message or publishes a post, and no image endpoint id, was found.

### OpenRouter

Sources: `https://openrouter.ai/docs/llms.txt` and the pages it lists for image generation, video generation, usage accounting, the image and video API reference, authentication.

- Base `https://openrouter.ai/api/v1`, `Authorization: Bearer <OPENROUTER_API_KEY>`.
- **Chat cost**: always returned in `usage.cost`; no request flag is needed (`usage: {include: true}` is deprecated). The prose calls the unit "credits"; one credit is one US dollar on OpenRouter, and it is treated as USD.
- **Images**: `POST /api/v1/images`. Body: `model` (required), `prompt`, optional `n`, `response_format` (`b64_json` default, or `url`), `aspect_ratio` (`1:1`, `16:9`, `9:16`, `4:3`, `3:4`, ...), `size` (`2K` or `2048x2048`), `resolution`, `quality`, `output_format` (`png`, `jpeg`, `webp`), `seed`. Response: `{"created": ..., "data": [{"b64_json": "...", "media_type": "image/png"}], "usage": {"prompt_tokens": 0, "completion_tokens": 4175, "total_tokens": 4175, "cost": 0.04}}`. Cost is `usage.cost` (USD). Model ids named in the docs: `bytedance-seed/seedream-4.5`, `google/gemini-2.5-flash-image`, `black-forest-labs/flux.2-pro`. `GET /api/v1/images/models` lists models with their supported parameters.
- **Video** (asynchronous): `POST /api/v1/videos` with `model`, `prompt`, optional `duration`, `resolution`, `aspect_ratio`, `seed` returns 202 `{"id", "polling_url", "status": "pending"}`. Poll `GET /api/v1/videos/{id}` (use `polling_url` as returned). Status values: `pending`, `in_progress`, `completed`, `failed`, `cancelled`, `expired` (the last four are final). A completed job has `unsigned_urls` (fetch with the bearer key, use the URL as returned) and `usage.cost`. A failed job may still be charged. Model ids named: `google/veo-3.1`, `bytedance/seedance-2.0`.

### langchain-openrouter (`ChatOpenRouter`)

Sources: `https://docs.langchain.com/oss/python/integrations/chat/openrouter` and the package source on the `master` branch. **To be confirmed against the installed 0.3.0 source in M2.**

- `ChatOpenRouter(model=..., api_key=..., base_url=..., temperature=..., max_tokens=..., max_retries=2, timeout=<ms>, ...)`. The key comes from `OPENROUTER_API_KEY`; construction fails without it.
- `max_retries` is not an attempt count: each unit adds about 150 s to the SDK's retry time budget.
- By default it sends attribution headers `HTTP-Referer: https://docs.langchain.com` and `X-Title: LangChain` (`app_url`, `app_title`; env `OPENROUTER_APP_URL`, `OPENROUTER_APP_TITLE`). They say nothing about this project and are left at their defaults.
- The message carries `usage_metadata` (`input_tokens`, `output_tokens`, `total_tokens`) and, in `response_metadata`, `model_provider: "openrouter"` plus `cost` and `cost_details` when OpenRouter returns them. On the non-streaming path the model name is in `llm_output["model_name"]`, not on the message.
- `bind_tools`, `with_structured_output` and streaming are supported. `_llm_type` is `openrouter-chat`.

### Deep Agents

Read during planning from `docs.langchain.com/oss/python/deepagents/` and the installed `deepagents 0.7.42` source; the facts the design rests on are in plan section 1 with file and line.
