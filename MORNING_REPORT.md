# Morning report

Branch `feat/goals-platform`, from `main` at 5572266. Nothing was pushed, merged or deployed; `main` is untouched. The plan is `docs/goals-platform-plan.md`; every choice made on the way is in `DECISIONS.md`, the open blockers are in `BLOCKERS.md`, and the milestone log is `PROGRESS.md`.

**Read this first.** The five goals run end to end in tests with a scripted model and mocked providers. No goal has been run against a real model, so the prompts and the quality of what the agents write are untested. Run each goal once on a small input and read the output before relying on it (commands under "How to run it").

## What was built

**Shared foundation**

| Part | Where | What it does |
|---|---|---|
| Business Profile | `marketing/core/profile.py`, the intake | One profile per client, built from the intake answers, stored in the database and added to every goal prompt as fenced data. `brand.md` is still generated for the three older agents. |
| Goal registry | `marketing/goals/spec.py`, `registry.py`, `criteria.py`, `definitions/` | A goal is one file: inputs, tools, record schema, "done" criteria, step limit, budget, approval points. Adding a goal does not touch the runner. |
| Goal runner | `marketing/goals/runner.py`, `ledger.py`, `guard.py`, `agents.py`, `items.py`, `export.py` | Runs a goal, stores the run and every step with its cost, stops at the step and budget limits, and continues from the stored records after a pause or a restart. |
| Approval gate | `marketing/goals/gate.py`, `outbox.py` | A pause is a database row, not something in memory. Spending past the budget, making images, and sending or publishing all wait for the owner. Senders are not agent tools: only the runner calls them, after an approval, and only for the exact text that was shown. |
| Provider layer | `marketing/providers/` | A model is `provider:model`. Anthropic models use `langchain-anthropic`; everything else goes through `langchain-openrouter`. Models, the image provider and the lead source are swapped in `.env`, with no code change. A model with no known price is refused. |
| Storage | `marketing/core/store.py`, `core/migrations/` | Additive, numbered migrations in the web app's SQLite file. The existing tables are not touched. |

**Goals that work (each with an end-to-end test in English and Arabic)**

1. **Find leads** (`find_leads`): N businesses by industry and region, each with contact channels, a source URL and why it fits. Public business contacts only; personal mailboxes and person pages are refused when a record is saved; duplicates are refused across runs.
2. **First-contact messages** (`first_contact`): one message per lead and channel (e-mail, WhatsApp, LinkedIn), from Goal 1's leads.
3. **Follow-up sequence** (`follow_up`): a spaced sequence for leads that were contacted and did not reply, checked against the first message so it does not repeat it.
4. **Monthly content plan** (`content_plan`): a dated calendar of posts per channel.
5. **Post copy and images** (`post_copy`): caption, hashtags, alt text and, when switched on, an image per post, from Goal 4's plan.

**Surfaces**

- Terminal: `run.py goals`, `run.py goal ...`, `run.py leads ...`.
- Web app: goal cards, a start form generated from each goal's inputs, a run page with approvals, the output table, downloads (CSV, JSON, Markdown) and a lead book. Arabic output is rendered right to left.

**Goals registered as specifications only** (a validated definition and a work ticket; they cannot be started): market research report, competitor watch, ad campaign, SEO article series, landing page copy, email newsletter, review replies, promo video, monthly performance report. The web app lists them as "coming soon".

## What was not built

- **Live sending.** By instruction, nothing sends a real message, e-mail or post. An approved message becomes a row in the outbox table and a file showing exactly what would have gone out. A live sender is a separate module to write later; it is deliberately not a switch on this one.
- **No live confirmation of any adapter.** Zero live calls were made (up to four were allowed). `.env` has no `OPENROUTER_API_KEY` and no `TREG_TOKEN`, so the OpenRouter chat, image and video adapters and the treg adapter were tested against mock transports only. treg publishes no example responses, so its response fields are read through lists of likely names (BLOCKERS.md, B1).
- **No run against a real model.** `tests/cases/goals.yaml` holds cases for a person to run and judge; it was written and never run.
- **Video.** The video adapter exists and is tested on a mock; no ready goal uses it (the promo video goal is specification only).
- **The nine specification-only goals.**

## Decisions worth knowing (all of them are in DECISIONS.md)

- **The agent's reply is never the output.** Records are saved through a generated tool that validates each one, and "done" is decided by code checking the stored records against the goal's criteria.
- **Approvals are run states in the database**, so a restart loses nothing and an approval is matched to its question by id.
- **The owner approves the exact text and address.** Each item in an approval carries a hash; if the message or the lead's contact changes after the question, that item is not delivered and must be asked again.
- **A lead marked `do_not_contact` gets nothing**, even if its message was already approved.
- **Money is reserved before each call.** A model or paid tool call that would pass the budget is not made; the run pauses and asks. One goal run is capped at `MARKETING_GOAL_MAX_BUDGET_USD` (default $10), approvals included; the cases where the count is not exact are in "What you must know", point 3.
- **Images are off by default.** When on, the owner is asked before anything is spent and shown the provider, model, price and the most the images can cost; the tool refuses if the provider, model or price later differs from what was approved.
- **Web text is treated as data.** Search results and pages reach a goal's agent inside a fence it cannot close.
- **`find_leads` uses Tavily search by default** (`LEADS_SOURCE=tavily`), because that key exists. `LEADS_SOURCE=treg` uses Google Maps listings through treg and needs `TREG_TOKEN`.

## Blockers (BLOCKERS.md)

- **B1.** treg publishes no example responses; the adapter's field names are unconfirmed.
- **B2.** No `OPENROUTER_API_KEY` or `TREG_TOKEN`, so those adapters have no live confirmation.
- **B3.** Two character limits (Facebook post, LinkedIn message) could not be confirmed on an official page; both are far above what the goals write.

## How to run it

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt

# 1. The Business Profile (once per client)
.venv\Scripts\python.exe run.py --intake --client acme

# 2. See the goals and their inputs
.venv\Scripts\python.exe run.py goals --list

# 3. Leads, then messages, then follow-ups (each spends money: start small)
.venv\Scripts\python.exe run.py goal find_leads --client acme --input industry="coffee shops" --input region="Cairo" --input count=3
.venv\Scripts\python.exe run.py leads --client acme
.venv\Scripts\python.exe run.py goal first_contact --client acme --input channels=email --input ask="reply to get our price list" --input deliver=yes
.venv\Scripts\python.exe run.py goal --client acme --runs            # run ids and pending questions
.venv\Scripts\python.exe run.py goal --client acme --approve 12       # or --reject 12; then:
.venv\Scripts\python.exe run.py goal --client acme --resume 7
.venv\Scripts\python.exe run.py goal follow_up --client acme --input steps=3 --input spacing_days=3

# 4. Content plan, then post copy
.venv\Scripts\python.exe run.py goal content_plan --client acme --input month=2027-02 --input channels=instagram,facebook --input posts_per_week=3
.venv\Scripts\python.exe run.py goal post_copy --client acme

# The web app, http://127.0.0.1:8000 (MARKETING_WEB_SECURE_COOKIES=0 for plain HTTP on your own machine)
.venv\Scripts\python.exe -m marketing.web
```

Output files are written to `clients/<client>/goals/<goal>/<run id>/` (`output.csv`, `output.json`, `output.md`, and `outbox/` for what an approval would have sent). Approving never continues a run by itself: `--resume` (or the Resume button) is a separate step, because continuing can spend money.

To confirm the treg adapter once a token is set (one paid call, at most $0.05):

```powershell
.venv\Scripts\python.exe -c "import marketing.core.settings; from marketing.providers import treg; c = treg.TregClient(); r = c.call(treg.MAPS, {'q': 'coffee shops in Cairo'}); print(r.cost_usd, treg.places_from(r)[:2])"
```

Compare the printed fields with the candidate names in `marketing/providers/treg.py`.

## Keys and settings

| Name | Needed for | In `.env` now |
|---|---|---|
| `ANTHROPIC_API_KEY` | every goal (default models are Anthropic) | yes |
| `TAVILY_API_KEY` | `find_leads` (search and page reading), `content_plan` (occasion dates) | yes |
| `OPENROUTER_API_KEY` | only for a non-Anthropic model (`GOAL_MODEL=openrouter:vendor/model`, with its price in `MARKETING_MODEL_PRICES`) or real images (`IMAGE_PROVIDER=openrouter`, `IMAGE_MODEL=...`) | no |
| `TREG_TOKEN` | only with `LEADS_SOURCE=treg` | no |

Models are chosen by role: `GOAL_MODEL` (default `anthropic:claude-sonnet-5-5`), `GOAL_MODEL_FAST`, `GOAL_MODEL_WRITER`, or one goal with `GOAL_MODEL__<GOAL_KEY>`. Every setting is listed with a comment in `.env.example`.

## Estimated cost per run

These are estimates, not measurements. The number of model calls per lead or post is an assumption for a real model (it reads more pages and retries more than the scripted model in the tests), the tokens per call are assumed too, and the price is the default model's ($2 per million input tokens, $10 per million output; Tavily at $0.008 a credit). The arithmetic for each goal is in the comment above its limits in `marketing/goals/definitions/<goal>.py`. The third column shows what the scripted end-to-end test made, for comparison; it is a floor, not a forecast. A real run can differ by a wide margin. Each run stops and asks at its budget.

| Goal | Example run | Calls made by the scripted test | Estimate | Budget before it asks |
|---|---|---|---|---|
| Find leads | 10 leads | 6 calls and 5 tool calls for 3 leads; about 3.2 calls per lead | about $1.70, Tavily included | $3.00 |
| First-contact messages | 10 leads, 2 channels | 6 calls for 3 leads (4 messages) | $0.77 (English) to $1.05 (Arabic) | $1.50 |
| Follow-up sequence | 10 leads, 3 steps | 11 calls for 3 leads (9 messages) | $0.84 to $1.16 | $1.50 |
| Monthly content plan | 15 posts on 2 channels | 13 to 14 calls | $0.50 (English) to $0.70 (Arabic) | $1.50 |
| Post copy | 15 posts, no images | 24 calls for 12 posts | below the next row: 2 calls per post instead of 3 | $2.50 |
| Post copy with images | 15 posts, 8 images | 36 calls for 12 posts, 8 image requests | $0.65 to $0.90 plus images: 8 x `IMAGE_ESTIMATED_USD` (default $0.10) = $0.80 expected, $1.60 at most at that price | $2.50 |

Arabic costs more because Arabic text takes more tokens.

## What you must know before relying on it

1. **Output quality is untested.** No prompt was run against a real model. The tests prove the wiring: which tools, limits, criteria and approvals each run has. Whether a "why it fits" is specific, whether the Arabic reads as the dialect in the profile, and whether a message is one you would send, only a real run shows. Adapters with no live confirmation: OpenRouter chat, images and video, and treg.
2. **"Resumable" means continuing from stored records.** After a pause or a restart the agent is told what is already saved and what is still missing, and goes on; it does not resume mid-thought. A goal cannot stop to ask a free question in the middle of a run: it can only pause at its defined approval points and at the budget.
3. **Where the spending limit is not exact.** If the process dies while a paid call is in flight, that call's cost is not recorded. A call that fails or is cancelled after it may have been sent is charged its estimate, which can be more than the provider billed. Calls made by the framework to shorten a long conversation are costed and budget-checked but not counted as steps. Token counts before a call are estimated, not measured. If an image provider charges more than its stated price, one image can cost more than the owner was shown before the run stops making images.
4. **Before sending is made live, check:** the consent and anti-spam rules of each country you write to (cold e-mail and WhatsApp messages to businesses are regulated differently in the EU, the UK, the Gulf and Egypt); WhatsApp's business messaging terms (first contact generally needs an approved template and opt-in) and LinkedIn's terms on automated messages; and how long lead records are kept and how a business can ask to be removed (`run.py leads --delete KEY` removes one and stops it being collected again).

5. **Where the data lives.** Leads, runs, approvals and the outbox are in the SQLite file `MARKETING_WEB_DB` (default `web.db`), shared by the terminal and the web app. Deleting that file loses them; back it up like any database. It uses SQLite's WAL mode, which needs a local disk: do not put it on a network share. The web app must run with one worker.
6. **One unfinished run per client and goal.** A second start of the same goal is refused until the first is finished or stopped (`run.py goal --client acme --stop 7`).
7. **Changing a goal's definition ends its unfinished runs as `stale`.** Their records were made under other rules; the saved records stay, and a new run starts clean.
8. **The lead rules are strict on purpose, and that lowers the yield** where small businesses use free-mail addresses (common in Egypt and the Gulf). A Gmail-style address is kept only when the mailbox is clearly the business; for a business with an Arabic name that means the mailbox must match its website's domain name, otherwise the agent has to store a phone, WhatsApp, page or form instead. The tests use a scripted model, so there is no measured refusal rate to report; a real `find_leads` run shows it as fewer leads than asked for (the run then ends `not_done` and its report names the count that was not met). If too many good leads are refused, the rule to loosen is the free-mail check in `marketing/goals/channels.py` (`_check_email` and `_is_business_mailbox`).

## Limits the reviews found that code does not close

- A model could invent a contact or a source URL that passes every format rule; code does not check that a value really appeared in a search result. This is the first thing to build before live sending.
- A personal social profile cannot be told from a business one by its URL.
- The check that keeps text out of generated images lowers the risk and does not remove it.
- An occasion in the content plan marked `[UNVERIFIED]` is accepted; read those before publishing.
- The follow-up goal refuses a list of phrases that claim things that did not happen ("as discussed"); a paraphrase passes. The owner's approval of each message is the real check.

## Verification

Run on commit `99100a3`, the last commit that changes code (later commits only change this report and the logs). Windows, Python 3.15, offline: the test suite blocks every non-local network connection.

```
> .venv\Scripts\python.exe -m pytest tests -q
1711 passed, 17 warnings in 725.76s (0:12:05)

> .venv\Scripts\python.exe -m ruff check .
All checks passed!

> .venv\Scripts\python.exe -m mypy
Success: no issues found in 47 source files
```

The baseline on `main` before this work was 334 passed. The 17 warnings are deprecation warnings raised inside a dependency.

- Each of the five goals has an end-to-end test with a scripted model and mocked providers that asserts the output schema and the "done" criteria, in English and Arabic: `tests/test_goal_find_leads.py`, `test_goal_first_contact.py`, `test_goal_follow_up.py`, `test_goal_content_plan.py`, `test_goal_post_copy.py`.
- Every milestone was checked by an independent reviewer that did not build it. One was rejected (post copy and images: an approval for images could be spent on a different provider than the one shown), fixed, and approved by the same reviewer. The other reviews approved with items to fix; what was fixed and what was left is in DECISIONS.md, "Reviews of M7 to M14 and the fixes".
- Not verified by anything: output quality against a real model, and every adapter against its real service.
- Live calls made: 0. Real messages, e-mails or posts sent: 0. Live image or video calls: 0.
