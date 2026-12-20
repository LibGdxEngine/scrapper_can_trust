# Blockers

Things that could not be done as planned, what was done instead, and what the owner needs to do.

## Open

### B1. treg publishes no example responses (found in M0, 2026-12-20)

The catalog entries for `treg.google.serp.maps`, `treg.web.search`, `treg.web.extract` and `treg.google.serp.organic` give parameter names, prices and the envelope (`output.places` / `output.results` / `output.pages`), but `example_response` is `null` for all four. The field names inside one place, result or page are not documented.

- What was done: the treg fixtures in `tests/fixtures/providers/` are constructed from the schema and marked `"_unverified": true`. The adapter reads each item through a list of candidate field names (for example `title` or `name`; `website` or `url` or `link`) and keeps the raw item, so an unexpected shape loses fields but does not crash.
- What the owner needs to do: set `TREG_TOKEN` and run one real call per endpoint (the commands are in MORNING_REPORT.md), then compare the item fields with `marketing/providers/treg.py`.
- Until then `LEADS_SOURCE=tavily` works on the key that already exists.

### B2. No `OPENROUTER_API_KEY` and no `TREG_TOKEN` in `.env` (found in planning)

`.env` holds `ANTHROPIC_API_KEY`, `TAVILY_API_KEY` and `BROWSERBASE_API_KEY` only. The OpenRouter chat, image and video adapters and the treg adapter are therefore tested against mock transports and recorded-shape fixtures only; none had a live confirmation call.

### B3. Two channel limits could not be verified on an official page (found in M4)

- Facebook post, 63206 characters: Meta's own page and feed reference state no limit; the number comes from a 2011 news report.
- LinkedIn message, 8000 characters: no LinkedIn help page states it; the number comes from a third-party page.
- What was done: both are in `marketing/goals/channels.py` with `verified=False`. They are upper bounds far above what the goals write (a first-contact message is a few hundred characters), so a wrong value cannot make a goal send an over-long text in practice.
- What the owner can do: nothing is needed now; correct the numbers in `channels.py` if a platform publishes one.

## Closed

(none yet)
