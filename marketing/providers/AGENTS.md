# providers

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
Adapters for every outside provider the goals platform pays for: chat models (Anthropic, OpenRouter), model prices, treg.to (business listings, search, page text), image generation and video generation. A provider is chosen by configuration, and nothing outside this package names a vendor SDK. CLAUDE.md describes the behaviour in its "Provider layer" section; this file says where each rule lives and what to run when you change it.

## Key Files
| File | Description |
|------|-------------|
| `__init__.py` | Package docstring only. |
| `llm.py` | `parse_spec` / `build_model` for `provider:model` specs (`PROVIDERS = ("anthropic", "openrouter")`), `ModelSpecError`, `ACCEPTED_FORMS`. Goal roles: `ROLES`, `resolve_role`, `goal_model`, `goal_env_name`, `goal_max_tokens`, with the `DEFAULT_GOAL_MODEL*` constants. |
| `prices.py` | `price_for`, `require_price`, `env_prices`, `missing_price_message`, `PriceError`. `PRICES` (the code table) is empty on purpose. `MARKETING_MODEL_PRICES` is read at every lookup. |
| `treg.py` | `TregClient` (`call`, `find_places`, `search`, `extract`), `ALLOWED_ENDPOINTS`, `ESTIMATED_COST_USD`, the `Treg*` error classes, and `places_from` / `search_results_from` / `pages_from` which read items through the candidate-name lists `PLACE_FIELDS`, `RESULT_FIELDS`, `PAGE_FIELDS`. |
| `image.py` | `ImageProvider` protocol, `OpenRouterImages`, `FakeImages` (draws a real PNG), `image_provider(transport=)`, `MediaConfigError`, `MediaProviderError`, `NOT_SENT_ERRORS`, `image_estimated_usd`. |
| `video.py` | `VideoProvider` protocol, `OpenRouterVideos`, `FakeVideos`, `video_provider(transport=, ...)`, `VideoJobFailed`, `VideoNotReady`. Only the spec-only `promo_video` definition imports it (`video_estimated_usd`); no ready goal generates video. |

## For AI Agents
### Working In This Directory
- **Specs.** `llm.py` accepts `anthropic:<id>`, a bare `claude-...` id, and `openrouter:<vendor>/<model>`. It refuses `openrouter:anthropic/...` and any other form, and the error carries `ACCEPTED_FORMS`. Keep that message in step when you add a branch.
- **Prices fail closed.** `build_model` refuses an `openrouter:` spec with no price. Do not add an OpenRouter price to `prices.PRICES` from memory; the table is empty so that a wrong price cannot make a budget look right. Anthropic prices stay in `marketing/core/tracker.py` `PRICES`; `prices.py` reads them from there and does not copy them.
- **Roles resolve at call time** from the environment (`GOAL_MODEL`, `GOAL_MODEL_FAST`, `GOAL_MODEL_WRITER`, `GOAL_MODEL__<GOAL_KEY>`). Do not cache a resolved model at import.
- **treg.** `ALLOWED_ENDPOINTS` is a fixed frozenset; a call to any other id raises `TregEndpointNotAllowed` before a request is built. `call` makes one request, never retries, sends `X-Treg-Route-Max-Cost` and an `Idempotency-Key`, and keeps the token out of `__repr__` and every message (`_scrub`). A timeout raises `TregTimeout` carrying the key, because the request may have been charged. Do not add a person-level finder or a retry loop. Response field names are guesses (BLOCKERS.md B1), so keep the readers defensive.
- **Images and video.** `IMAGE_PROVIDER` and `VIDEO_PROVIDER` have no default: unset raises `MediaConfigError`. A placeholder image must be a choice. Cost comes from `usage.cost`, else the configured estimate (`cost_reported=False`). The video adapter sends the OpenRouter key only to OpenRouter's hosts, never to a URL taken from a response.
- **Transport seam.** `TregClient`, `image_provider` and `video_provider` take an injectable `httpx` transport. Build tests on that, not on patching `httpx`.
- A model, image or treg cost that a tool reports reaches the budget through `marketing/tools/metering.py` (`report_cost`); a new paid provider call needs a rule there too, see `../tools/AGENTS.md`.

### Testing Requirements
```
.venv\Scripts\python.exe -m pytest tests/test_providers_llm.py tests/test_providers_treg.py tests/test_providers_media.py tests/test_tracker_costs.py tests/test_goal_seams.py -q
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m mypy
```
- `marketing/providers` is listed whole under `[tool.mypy] files` in `pyproject.toml`, so a new module here is already checked and needs full annotations.
- Offline tests may not reach the network: an autouse fixture in `tests/conftest.py` fails any connection to a non-loopback address and sets sentinel values for `OPENROUTER_API_KEY` and `TREG_TOKEN`. Use `httpx.MockTransport` with files from `tests/fixtures/providers/` (`openrouter_chat.json`, `openrouter_image.json`, `openrouter_image_no_cost.json`, `openrouter_video_*.json`, `treg_*.json`).
- `tests/test_goal_seams.py` passes a `TregClient` on a mock transport through `GoalRunner(services=...)`.
- `tests/test_ground.py` fails when an environment variable read in code is missing from `.env.example`.

### Common Patterns
- **Add a provider:** follow the end of CLAUDE.md "Provider layer". In code: a branch in `llm.parse_spec` and `llm.build_model` (or a new adapter module that takes `transport=`), its prices through `prices.py`, its env names read as literals (`os.getenv("NAME", ...)`) and listed in `.env.example`, and tests on `httpx.MockTransport` with a fixture file.
- Adapters that import `marketing.core.settings` do it first so `.env` is loaded before `os.getenv` (see `treg.py`).
- Errors that cross into a goal run say whether a request was sent (`request_sent`, `cost_usd` on `TregError`; `NOT_SENT_ERRORS` for media), because the guard charges by that.

## Dependencies
### Internal
- `marketing/core/tracker.py` (Anthropic `PRICES`, cost recording), `marketing/core/models.py` (`make_model` delegates to `build_model`), `marketing/core/settings.py`.
- Callers: `marketing/tools/leads.py` (treg), `marketing/tools/media.py` (images), `marketing/goals/` (roles, prices).

### External
- `langchain-anthropic`, `langchain-openrouter`, `httpx`. OpenRouter and treg.to over HTTPS.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
