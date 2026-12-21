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

## M1 Storage (2026-12-20)

- **Timestamps are Unix seconds (REAL)**, as `marketing/web/db.py` already stores them, including `schema_migrations.applied_at`.
- **One short connection per operation**, not one shared connection behind a lock. The terminal and the web server are two processes, so SQLite's locking has to serialise writers anyway; nothing stays open between calls, which Windows needs to delete a temp folder. Every write is `BEGIN IMMEDIATE`.
- **All pending migrations run in one immediate transaction**, and the applied versions are read inside it, so a second process waits and then finds nothing to do. A failure rolls back everything.
- **`CREATE TABLE` without `IF NOT EXISTS`**, so a clashing table name fails loudly instead of being skipped.
- **Run totals are recomputed, not accumulated.** `add_step` sets `goal_runs.cost_usd` to `SUM(goal_steps.cost_usd)` in the same transaction, so "run cost equals the sum of step costs" is exact, not subject to float drift.
- **Outbox inserts use `ON CONFLICT DO NOTHING`, not `INSERT OR IGNORE`.** Both skip a duplicate, but `OR IGNORE` would also silently skip a CHECK violation such as `dry_run = 0`, which must fail loudly.
- **`approvals.decision_json` was added** (not in the plan's column list). It records what exactly was approved, for example the subset of item keys.
- **No CHECK on `goal_items.status`**: the plan lists values for leads only. `deleted` can be set only by `tombstone_item`, and a deleted row's status cannot be changed.
- **A lead keeps the run that first created it** (`run_id`), its `created_at` and its owner-set status when a later run saves it again.
- **Server start changes only `queued` and `running` runs to `interrupted`.** A `waiting_approval` run stays: its state is the approval row.
- **Several approvals of one run can be pending at once**, because delivery asks once per channel.
- **The migration guard is a regex over SQL with comments removed.** A migration therefore cannot contain an `ON DELETE` clause or a string literal with the word DELETE; none needs one, since rows are never removed.
- **Triggers are refused in migrations**: the statement splitter does not handle `;` inside a trigger body.

## M2 Provider layer (2026-12-20)

- **No OpenRouter price is shipped in code.** Current OpenRouter prices were not read from a source and must not be written from memory. An `openrouter:` model is usable once `MARKETING_MODEL_PRICES` prices it (JSON, shown in `.env.example`); until then it is refused.
- **Goal models fail closed on any unpriced model**, Anthropic included (`goal_model` calls `require_price`). Only `make_model` keeps today's behaviour for a bare `claude-*` id on the three older agents.
- **`GOAL_MODEL__<KEY>` replaces the model for every role of that goal.** The key is upper-cased; other characters become `_`.
- **Defaults:** `GOAL_MODEL=anthropic:claude-sonnet-5-5`, `GOAL_MODEL_FAST=anthropic:claude-haiku-5-5`, `GOAL_MODEL_WRITER` = `GOAL_MODEL`, `GOAL_MAX_TOKENS=4096`. Read at call time, so a changed value needs no code change and no re-import.
- **`ChatOpenRouter` keeps `max_retries=2`** (its default: about 300 s of retrying, close to ChatAnthropic's 6 attempts) and its default attribution headers.
- **The tracker learns the requested model from callback metadata** (`ls_provider`, `ls_model_name`, which langchain-core fills from each model's `_get_ls_params`). Cost order: provider-reported, then requested spec, then the name in the response (the older agents' rule, kept so their totals do not change).
- **A model call's reservation ends with `release()`, a tool's with `settle(actual)`.** The callback already records a model call's cost; settling it too would count it twice.
- **The treg endpoint allowlist is fixed in code** (maps, web search, page extract, organic search) and cannot be widened by env. The plan's fallback "endpoint ids in env" was for unknown ids; the ids are documented now, and an env-widened list could reach the person finders.
- **treg: one request per call, no automatic retry.** Every call carries an `Idempotency-Key` and `X-Treg-Route-Max-Cost` (`TREG_MAX_COST_PER_CALL_USD`, default 0.05). A timeout raises with the key so the caller can decide.
- **treg reservation estimates are about ten times the catalog prices** (maps 0.003, web search 0.01, extract 0.005, organic 0.005), because the catalog says costs vary.
- **`IMAGE_PROVIDER` and `VIDEO_PROVIDER` have no default.** A placeholder image must be a choice, so an unset provider is a configuration error naming both options. `IMAGE_ESTIMATED_USD` (0.10) and `VIDEO_ESTIMATED_USD` (2.00) are the reservation, and the cost used when the provider reports none.
- **The OpenRouter key is sent only to `openrouter.ai` hosts.** Video polling and download URLs come from the response; a URL on another host gets no `Authorization` header, and redirects are not followed.
- **The image adapter checks the decoded bytes** (PNG, JPEG or WebP header) and raises on anything else.
- **`tests/test_ground.py` treats `TOKEN` but not `TOKENS` as a secret name**, so `GOAL_MAX_TOKENS=4096` can be shown in `.env.example`.
- **Risk 15 did not happen:** a deep agent compiles with a `ChatOpenRouter` model.

## M3 Business Profile (2026-12-20)

- **The three new intake questions (business name, output language, colours and visual style) are optional in the intake form.** The existing web intake test posts without them and must pass unchanged. A goal run needs them: the profile reports them as missing, and the web page and the terminal say so after saving.
- **Required for a goal run:** company, offer, audience, tone, language, region.
- **Which answers feed which field:** company from `business_name`; offer from `offer`, `price`, `model`, `difference`; audience from `buyers`, `decider`, `cycle`, `problems`, `objections`, `where`; tone from `voice`; region from `country` plus `city`; `words_to_use` / `words_to_avoid` from `use` / `avoid` (split on commas, Arabic commas, semicolons and new lines); `never_say` from `never` (split only on semicolons and new lines, because a claim is a sentence with commas); "none", "لا يوجد" and the like mean an empty list.
- **Language:** `output_language` first; if empty, the first recognised language among the customers' languages. A language name in English or in its own script maps to a code; the typed text is kept as `language_variant` when it says more ("Egyptian Arabic"). An unknown language is kept as typed and marked as not checkable, never guessed.
- **`profile_block` does not reuse `brand_block`.** That helper names `/brand.md` and defuses only its own tag; changing it would change the three existing agents' prompts. The new block has its own tag, defuses opening and closing tags of both names, and puts each value on one line so a field cannot fake another field.
- **`run_intake(workspace, store=None)` without a store writes only `brand.md`.** An existing test calls it that way, and a default store would write to the real database. `main()` always passes the store.
- **A hand-written `brand.md` is not parsed into fields.** With no stored answers the profile is empty and every required field is reported missing, with a message to run the intake.

## M4 Goal registry (2026-12-20)

- **`suggest` has the effect `read`, not `spend`.** It calls Google's public autocomplete with no key and no bill; marking it `spend` would reserve budget for a free call. `search` and `extract` (Tavily) are `spend`; `ask_human` is `local`.
- **There is no effect value for sending or publishing**, so a sender cannot be registered as a tool.
- **Channel limits** (read 2026-12-20; counted in Python code points, which is not exactly how X and TikTok count):
  - Instagram post 2200, LinkedIn post 3000, X post 280, TikTok post 2200, WhatsApp message 4096: each from the platform's own help or developer page.
  - Facebook post 63206 and LinkedIn message 8000: **not verified** on an official page (see BLOCKERS.md B3).
  - Email subject 70 and email body 1500 are house rules, not platform limits.
- **Lead record field names are fixed in `channels.py`:** `company`, `website`, `region`, and `contacts` as a list of `{type, value, listed_on}`.
- **Lead key:** normalised website domain; for a platform host the host plus the page path (`linkedin.com/company/acme`, `facebook.com/<page>`, `profile.php?id=N` keeps the id), with mobile and alias hosts folded; with no URL, `name:<normalised name>|<normalised region>`.
- **Contact rules:** a role word is accepted as the whole local part of an email or as its first token (`booking.cairo@`); Arabic-market transliterations are in the role list; on free-mail domains only the company-name or domain-label rule applies; every contact needs an http(s) `listed_on`; `linkedin.com/in/` is refused.
- **Spec rules:** `requires` and `select` are set together; a `map` goal declares no subagents and needs `item.parent_field`; at most one `Deliver` point; item kinds are unique across goals; lambdas and nested functions are refused anywhere in a spec, because `spec_hash` hashes callables by qualified name.
- **`spec_hash` ignores title, description and todo**, and does not see a change inside a function body. A changed prompt, limit, tool list, item schema or criterion parameter changes it.
- **`matches_language` answers "cannot check" for a Latin text with no stop word** (a bare brand name). In the language criterion one wrong record fails the check; otherwise one undecidable record makes it `not_checked`, which counts as not passed.
- **`NoPlaceholder` also fails a markdown link `[text](url)` in a message body.** Accepted: messages are plain text.

## Review fixes after M1 to M4 (2026-12-20)

Each of M1 to M4 was reviewed by an independent reviewer against its acceptance criteria. M1 and M2 were approved, M3 and M4 were rejected and fixed.

- **The line after the profile fence holds no owner text** (M3, commit 456ce7e). It names a language only from the module's own table; a variant or an unknown language is pointed at on the Language line inside the fence. The owner's language answer could otherwise place text after the closing tag.
- **Lead key, one rule per platform** (M4, commit 749fc39). Two businesses on one platform could share a key (`facebook.com/p/...`, Maps short links, `sites.google.com/view/...`). The key now keeps the identifying part of the URL for each platform; the full table is in the docstrings of `marketing/goals/channels.py`.
  - A URL that names no single business (a post, a search, directions, a group, a bare platform host) is not a key: the rule falls back to name plus region, and with no name it raises an error. There is no shared fallback key.
  - A short link's id is the key, case kept. It can split one business into two keys but can never merge two.
  - A Maps place URL with only a name uses the name; a place id or cid overrides it. Two branches with the same name and no id in the URL share a key.
  - User names are compared lower-cased with punctuation kept, so `acme.cafe` and `acme_cafe` are two accounts.
- **A person's page is refused for every contact type**, as the contact value and as the page it was listed on (LinkedIn `/in/` and `/pub/`, Facebook `profile.php` and `/people/`). Facebook also uses `profile.php?id=` for some newer business pages, so a few genuine business pages are refused as contacts; that is the safe side of "public business data only".
- **Mobile hosts fold into the domain** (`m.acme.com` is `acme.com`) only when a registrable domain remains.
- **A similarity check with nothing to compare against is `not_checked`**, so a follow-up whose first message is missing cannot pass.
- **The registry refuses a goal that lists `ask_human`**: an in-graph question cannot be resumed after a restart; a goal asks through an approval point.
- **Deleted records are never selected**: a `Select` that includes `deleted` is refused, and `deleted` is always in the exclusion list.
- **The spec hash includes each function's source text**, so a changed key rule or predicate marks an unfinished run stale. It does not include the functions or tables a function reads (for example the channel limits).
- **Unknown provider cost is never zero** (M2, commit 23e132b). An error raised after a request left carries the reported cost, or `None` with `request_sent=True`; the caller settles the reservation with the estimate. A treg answer without a cost header is counted at the endpoint's estimate with `cost_reported=False`; a replayed call stays free, as treg documents. A redirect or an empty body on a video poll or download is an error.

## M5 Goal runner (2026-12-20)

- **The selection is fixed when the run starts** and stored as a step row (`kind="selection"`), not a new column. A predicate such as "leads without a message" would otherwise select differently in the middle of a run.
- **An empty selection runs and ends by the criteria**, with no model call.
- **A run left `running` can be continued** once `execute` holds the lock: the process that ran it is gone. A `failed` run can be continued too, unless another unfinished run of the same goal exists.
- **Conversation memory:** a clean pause (a park) keeps the agent's thread in the same runner object. An error, a new runner object or a new process starts a new thread from a continuation message built from the store. There is no checkpoint database.
- **Outcome order:** a ledger failure or an error beats `done`; `done` beats a pending park or the step limit when every criterion passes.
- **Budget:** a run starts with the smaller of the goal's budget and `MARKETING_GOAL_MAX_BUDGET_USD` (default 10). The cap is read at call time. An approval raises the budget by the goal's step, never past the cap; a run already at the cap ends `not_done` / `budget_cap` without asking. A cap that is not a positive number is an error naming the variable.
- **Estimate for a model call:** characters of system prompt, tool schemas and messages divided by 2 as input tokens, plus `max_tokens` as output tokens, at the price of the role's model. It is reserved before the call and given back after it; the tracker records the real cost.
- **A paid tool that raises answers the agent with the error** instead of ending the run. Its cost is, in order: what the provider reported, the tool's own rule, zero only when the error says nothing was sent, otherwise the reserved estimate.
- **Save tool:** a client-scope key stored by an earlier run is refused as a duplicate; a deleted record is not brought back.
- **Map records:** a record is settled when its saved records are complete and no failed criterion names it; it is retried at most twice in a segment and again on a later continuation.
- **Export files** are written after every segment that ran the executor; the CSV starts with a UTF-8 byte-order mark and cells that a spreadsheet would run as formulas are made text.
- **Step rows** are also written for approvals, criteria results, the selection, stops and free tool calls, all with `counted = 0`.
- **`Store.update_run_if`** (compare-and-set on status) was added so a stop is never overwritten by a segment's ending.
- **`Toolbox` gained a cost rule per `spend` tool** (`COSTS`, `cost_of`) and per-instance extra tools (`extra=`), the seam the tests use for toy tools. A `spend` tool without a cost rule refuses to build.
- **Known limits:** the cost of a model call in flight when the process dies is not recorded; a stop written by another process reaches a running segment within half a second; deepagents itself still writes `conversation_history/` in the client folder when it summarizes (the model's own file tools are denied).

## M8 Goal 1, find leads (2026-12-20)

- **`LEADS_SOURCE` defaults to `tavily`**, the key every install already has. `treg` needs `TREG_TOKEN`; an unknown value is an error naming both options.
- **Pages are read with the existing Tavily `extract` tool.** No treg page-read tool was added, so `TAVILY_API_KEY` is needed with either source.
- **A record with an invalid contact is refused, not trimmed.** The save tool answers "Not saved" and names each refused contact and why. A silently trimmed record would differ from what the agent believes it saved.
- **One agent, no subagent.** A per-business contact finder would about double the model calls and hold no rule the save tool does not already hold.
- **The lead key uses the website** (domain, or the platform page), else name plus region. The Maps listing URL is the source of the record, not its key.
- **Cost of `find_businesses`:** reserved at the dearer of the two sources (two Tavily credits); charged at what the source reported (treg's cost header, or the Tavily credit rule).
- **Limits:** `max_steps = 220`, `budget_usd = 3.0`, `budget_step_usd = 2.0`, `max_rounds = 2`. The arithmetic is in a comment in `marketing/goals/definitions/find_leads.py`: about 3.2 model calls per lead; about $1.70 for 10 leads at the default model's price; a run for 50 leads asks for more budget at $3, $5 and $7.
- **Lead record fields:** `company`, `website`, `region`, `contacts` (`type`, `value`, `listed_on`), `source_url`, `why_fit`, `category`, `about`, `language`, `open_points`.
- **Saving the same key again in one run updates the stored record** (the plan's upsert). A second business on the same domain therefore replaces the first one's data; the key rule treats one domain as one business.

Foundation defects found by this goal (the "goals are data" check), each fixed outside the goal's own commit:

- **A guard test pinned the set of paid tools to `search` and `extract`**, so any goal that added a paid tool broke it. Fixed in commit 709603d: the test checks that every paid tool has a cost rule.
- **The runner gave a goal's tools no way to receive a provider client** (only `image_provider`), so the treg client could not be handed in on a mock transport. Fixed in commit 8919c0c with a `services` argument on the runner.
- **A goal had no place for a configuration check before a run starts.** `find_leads` put "treg needs a token" into its inputs model, which made a configuration problem look like a bad form field. Fixed in commits 8919c0c and 8339a0a with a `preflight` function on the goal spec.
- **Language detection was too weak for real text:** the English stop-word list had 9 words, so a natural short sentence could be "cannot decide", and a profile in any language but Arabic, English, French or German could never end `done`. Fixed in commit fb1562f in `marketing/core/text.py` (larger stop-word lists, and five more languages: Spanish, Italian, Dutch, Portuguese, Turkish). The rule that "cannot check" is not a pass stays.

## M12 Goal 4, monthly content plan (2026-12-20)

- **`posts_per_week` is the total across all channels**, which is how the count criterion counts; the form says so. Needed posts = posts per week times `ceil(days in month / 7)`, and never fewer than the number of channels.
- **A month that has ended is refused; the current month and later ones are allowed.** A run paused past the end of its month is refused when continued.
- **The run tells the agent the count and the first and last day** as computed input fields, so the model does not count days itself. They are not form fields and not part of the spec hash.
- **Item key:** date, channel, an ASCII slug of the topic and six characters of a hash of the normalised topic, for example `2027-02-03-x-cold-brew-at-home-511f3e`. The hash keeps keys unique and ASCII for Arabic topics. Saving the same date, channel and topic again updates that post.
- **Post formats per channel** (`channels.POST_FORMATS`) are a house rule, not figures read from a platform page.
- **The agent gets `search` only.** An occasion with a date needs a source the agent actually read; without one it is marked `[UNVERIFIED]` with an open point. Religious and lunar-calendar dates are never stated from memory.
- **Model role `writer`**: hooks and calls to action are copy customers read. Without `GOAL_MODEL_WRITER` it is the default goal model.
- **Limits:** `max_steps = 120`, `budget_usd = 1.5`, `budget_step_usd = 1.5`, `max_rounds = 2`. A month at 3 posts a week on 2 channels is 15 items and about 24 model calls; estimated at about $0.50 (English) to $0.70 (Arabic) at the default model's price. The arithmetic is in a comment in the definition.
- **No new criterion was needed.** Twelve criteria from the library check the stored plan.

Foundation defects found by this goal, fixed outside the goal's own commit:

- **Output order.** The run output and the CSV listed records in save order, and saves made in one model reply run in parallel, so a calendar could come out with dates out of order. Fixed in commits 8919c0c and ab6afb0 with an `order_by` on the item spec.
- **`LanguageMatches` judged its fields as one text**, so one field in the wrong language could hide behind the others. Fixed in commit 5906c0d: a field that is clearly in another language fails the record; a field too short to judge does not.
- **Two uses of one criterion in a goal had the same name in a report.** Fixed in commit 5906c0d with an optional label.

## M6 Approval gate and outbox (2026-12-20)

- **Delivery is asked also when a run ends `not_done`.** Complete records that pass the criteria are still offered; the reason the run is not done is in the approval payload (`run_reason`). Delivery never changes `done` / `not_done`.
- **Not offered:** incomplete records, records failing a done criterion, records of a deleted parent, and anything whose dedupe key is already in the client's outbox from any run. Each gets a `skipped: <reason>` step row.
- **A parent's status is set only while it is still `new`.** A status the owner set (`contacted`, `do_not_contact`) and a deleted lead are never overwritten by a delivery.
- **Once delivery was asked, the executor never runs again for that run.** Answering and resuming only delivers and closes the run.
- **A decided approval closes delivery for its items.** Asking again is the owner's explicit `redeliver`, which writes NEW approval rows, ignores the goal's `deliver` condition (it is still behind an approval), works on `done` and `not_done` runs, and parks the run as `waiting_approval`, so the run is the client's one unfinished run of its goal again until it is answered and resumed. With another unfinished run of that goal it is refused.
- **Idempotence is held twice:** the sender's own check and the table's UNIQUE constraints on the item and on `(client, dedupe_key)`.
- **The hash covers channel, dedupe key and payload**, by one function used when the question is formed and when the sender checks it. A field that is not delivered can change without voiding an approval.
- **No live sender, by design.** `outbox.dry_run` can only be 1, `outbox.py` has no network code and reads no setting. A live sender would be a new table and module reading approved rows, not a flag.

Review fixes for M5 (commit 4a381fb):

- **`failed` is an open status.** `stop` closes a failed run, and a question left on a failed run can be answered.
- **Asking and parking are one transaction** (`Store.park`). A pending question on any resumable run is reused, never duplicated.
- **A model call cancelled or failing after it may have been sent is charged its estimate**, in a step row that says so. Only the ledger's own refusal and a connection that was never made cost nothing. It may over-charge a call the provider did not bill; under-charging was the worse error.
- **The cost estimate counts each non-ASCII character as one token** (ASCII: two characters per token). It is an estimate, not a tokenizer; real spend is still checked after every call.

Foundation seams added for the goals (in commit 8919c0c):

- **`GoalRunner(services=...)`** reaches every run's tools; the runner's own entries cannot be replaced.
- **`GoalSpec.preflight`**: configuration checks run at `start` (refusal, no run row) and again at `execute` (the run ends `failed` with the sentence). A preflight that raises is reported as a problem. Stored inputs that no longer validate also end the run `failed` instead of raising.
- **`ItemSpec.order_by`**: the order of every output form. Without it the order is the save order.
- **Criterion labels** are shown in reports and continuation text; two criteria a report could not tell apart are refused when the spec is built. The stored key stays the class name.

## M14 Spec-only goals (2026-12-20)

- **The list is the plan's nine, nothing merged, dropped or added:** market research report, competitor watch, ad campaign, SEO article series, landing page copy, email newsletter, review replies, short promo video, monthly performance report.
- **Only `promo_video` consumes another goal** (a `map` over the content plan's `short_video` items). A spec-only goal may select only from a ready goal, so the others have no upstream; the ad campaign's ticket says to revisit that once research is a ready goal.
- **`competitor_update` and `review_reply` are client-scoped**, so a later run does not report a change or answer a review twice. A quiet competitor gets a `no_change` record: a month with nothing new is a result.
- **The ad campaign goal only plans.** It stays terminal-only because the owner must see the browser to sign in, and a shared server-side profile would put every web account into one person's ad accounts. Its ticket names what a goal would need: per-account browser profiles, the launch gate as approval points and a spend-cap criterion.
- **Approval points:** promo video asks before spending on generation; ad campaign, newsletter and review replies deliver only behind an approval, and only when the `deliver` input is on (default off).
- **Each goal's `todo` is its work ticket**, including the criteria that do not exist yet (a numeric comparison with an input, "this value appears in the source file", a date within a window, reply language equals review language, a video header check, several character limits) and that `Select` has no cap on how many records it takes.
- **The refusal comes first:** starting a spec-only goal is refused before inputs, profile or prices are looked at.

## M7 Terminal surface (2026-12-20)

- **Approve and reject never resume a run.** They record the answer and print the resume command. Resuming can spend money (an approved budget pays for more model calls), so it stays the owner's own step.
- **Exit codes:** 0 for `done`, `not_done`, `waiting_approval` and `stopped`; 1 for any refusal and for a run that ends `failed` or `stale`; 2 for a command line that cannot be read.
- **`run.py` routes on the first word** (`goals`, `goal`, `leads`) before the agent parser, whose `--list` would otherwise answer `goals --list` with the agents. The older commands parse as before.
- **Inputs are `--input name=value`**, repeatable; a list field is split on commas; everything else goes to the goal's input model as text, so the model's own validation writes the error message and no type rule is repeated in the terminal.
- **Statuses an owner may set are `contacted`, `replied`, `do_not_contact`** (`leadbook.OWNER_STATUSES`). `new` and `approved_dry_run` are set by code only.
- **Deleting a lead is a tombstone:** the data is emptied, the key is kept, and a later run cannot bring the lead back.
- **Another client's run, approval or lead gets the same sentence as one that does not exist.**
- **Lead operations live in `marketing/goals/leadbook.py`**, shared by the terminal and the web app.
- Not covered: an item key containing a comma cannot be passed to `--items` (no current key has one); a real Ctrl+C during a segment was not tested.

## Review of M6 and the fixes (2026-12-21)

The independent review approved M6 and named five items, fixed in commit 0d9d0a4:

- **A parent the owner closed is not delivered to.** Checked when a batch is formed and again by the sender. `do_not_contact` blocks delivery for every goal; beyond that, a status the goal's own selection would no longer take blocks it. The rule is the selection's filters, not a new field on the delivery point: who a goal writes to is stated once. The status the goal itself sets on delivery never blocks, or a lead's second channel would be refused after its first.
- **The payload may take the parent record** (`payload(record, parent)`, also `dedupe_key`), read from the function's signature. The address a message goes to is now part of what the owner is shown and of the hash, so a lead re-collected with another contact voids the approval for that item.
- **The parent status is one compare-and-set** (only while still `new`).
- **`stop` closes the run's unanswered approvals in the same transaction**, as refused with a reply that says the run was stopped. No surface shows a question that cannot be answered.
- **No tool or goal definition may name the outbox writer or an approval decision**; a test scans them.
- Two read helpers for the surfaces: `runner.delivery_outcomes` (where each record's delivery stands and why) and `runner.redeliverable` (whether asking again would ask anything; writes nothing).

Foundation defects found by Goals 2, 3 and 5, fixed in the same commit:

- **A `map` agent was never shown the run's inputs.** The per-record message now carries them, fenced. Without this a real model could not see the requested channels, the ask, or the number of steps; the scripted tests passed regardless.
- **`Select.skip(record, inputs)`**: a selected record can be set aside with a reason before any model call, listed in the output and the report. It does not settle the record for good and changes nothing about "done".
- **Approval payloads keep the payload function's field order** (to, channel, subject, body); the hash does not depend on the order.
- **A preflight may take the validated inputs**, so "images are on but no image provider is set" can refuse the start.
- **`ItemSpec.file_fields_enabled_by`** switches the file requirement by a boolean input. It is per run, not per record. No ready goal uses it yet: Goal 5 needs a per-record rule (a post over the image cap has no file) and keeps its criteria for that.

Known and left as it is:

- **A `map` record message cannot carry related records of another goal.** Goal 3 therefore reads a lead's first messages through a free read tool, which costs one extra model call per lead. A `Select.context` hook would remove it.
- **`Select.skip` has no lookup**, so Goal 3 cannot use it to set aside a lead with no first message; such a lead costs one read and one reply per run and is listed as `no_first_message`.
- **A before-run approval's text cannot see the runner's services**, so Goal 5's images question shows the model and estimate from the environment settings.

## M10 Goal 2, first-contact messages (2026-12-21)

- **The model never writes an address.** The record has no `to`; the payload takes it by code from the lead's contact that fits the channel. A lead with no fitting contact cannot be delivered to.
- **A lead is selected only when it has no message on any requested channel.** To add a channel later the owner asks for that channel alone.
- **Excluded leads:** `do_not_contact`, deleted, and also `contacted` and `replied` (the owner already wrote to them).
- **A message counts** when it is in a run that ended `done` or `not_done`, or it has an outbox row; messages of stale, stopped and failed runs do not.
- **The goal has no tools.** The agent writes from the fenced lead record and looks nothing up.
- **Leads with no fitting channel are listed as `no_channel`.**
- **Key** `<lead key>#<channel>`; **dedupe key** `first_contact:<channel>:<address>` (by address since the review; it was by lead).
- **Limits:** `max_steps` 200, `budget_usd` 1.50, `budget_step_usd` 1.50, `max_rounds` 1, role `writer`. About 3.5 model calls per lead; 10 leads on 2 channels is estimated at $0.77 (English) to $1.05 (Arabic) at the default model's price. An estimate from the test's call counts, not a measured run.
- WhatsApp and LinkedIn first-contact rules are the platforms' and the owner's responsibility at send time; this phase only records approved text.

## M11 Goal 3, follow-up sequence (2026-12-21)

- **One sequence per lead, on the channel of its first message** (a message in the outbox first, else the channel order in `channels.py`).
- **A lead with no first message is left out and listed as `no_first_message`.** A sequence with no earlier text would have to invent what it follows up.
- **Leads whose first message was only approved in dry-run are marked in every record** (`lead_status`, checked against the store, and an `owner_note` written by code): the lead may never have received the first message.
- **Similarity is checked after Arabic normalisation** and against all of the lead's first messages. A fully vowelled copy of the first message scores under 0.7 on raw text and 1.00 normalised, so the normalised check is the one that counts.
- **The owner's schedule is enforced by code:** step k goes out k times the spacing after the first message.
- **No invented events:** phrases such as "have not replied", "our call", "as discussed" are refused (English and Arabic).
- **Delivery does not change the lead's status.** A lead with a sequence that counts is not selected again.
- **Three new criteria:** `ExactPerReference`, `ParentStatus`, `ClosingLine`.
- **Limits:** `max_steps` 200, `budget_usd` 1.50, `budget_step_usd` 1.50, `max_rounds` 1, role `writer`. 10 leads x 3 steps is about 35 model calls, estimated at $0.84 to $1.16.

## M13 Goal 5, post copy and images (2026-12-21)

- **Images are off by default** and capped (default 8, at most 30). The cap is by selection order, enforced by the tool.
- **The image prompt is in English.** Image models draw Arabic as broken letters; the text belongs in the caption. The style prefix is built by code from the profile's colours and style words and always ends with the no-text instruction; the model supplies only the scene, which is refused if it asks for words or is not in Latin script.
- **At most two paid image requests per post per run.** An image already on disk is re-attached for free; a bad image (wrong header, short side under 512 px) is charged once and not kept.
- **"Complete only with its image" is held by criteria on posts whose image was generated**, because the file switch on the item is per run and a post over the cap has no file.
- **Hashtag caps are a house rule:** instagram 10, tiktok 5, facebook 3, linkedin 3, x 2.
- **Dedupe key** `post:<record id>`; delivering a post does not change the plan item.
- **Limits:** `max_steps` 260, `budget_usd` 2.5, `budget_step_usd` 2.0. Three model calls per post with images on, two with images off; 15 posts with images are estimated at $0.65 (English) to $0.90 (Arabic), plus images at the configured estimate (`IMAGE_ESTIMATED_USD`, default $0.10 each).
- **No live image call was made.**

## M9 Web surface (2026-12-21)

- **An executing goal segment is the account's one active run**, together with agent runs. Parked, interrupted and failed goal runs do not count.
- **At most 5 open goal runs per account** (a constant). A `failed` run can still be resumed, so it counts (changed after review, commit 6c96a31).
- **A goal start uses one daily run; resume and redeliver do not**, like agent retries.
- **The daily spend cap counts goal spend from every client**, terminal clients included, by when each step was spent (not by when its run was created; changed after review, commit 6c96a31), and reserves the remaining budget of each executing segment.
- **Segment timeout:** `MARKETING_WEB_GOAL_SEGMENT_MINUTES` (default 30), counted from the moment the segment holds a slot. On timeout the run is `interrupted` with an explanation.
- **Answering an approval only records the answer;** Resume is a separate button, as in the terminal.
- **Another account's run, approval, lead or file is a 404 identical to a missing one.** Downloads are served only by fixed names from the run's own folder.
- **Only http(s) values become links.** Right-to-left languages: ar, fa, he, ur, ps, sd, ug, yi, ckb, dv.
- **The existing CSRF protection is used** (session token plus the same-origin check); nothing new was added.
- The ads agent stays terminal-only.

## Reviews of M7 to M14 and the fixes (2026-12-21)

Every milestone was checked by an independent reviewer that did not build it. Verdicts: M7, M8, M9, M10, M11, M12, M14 approved with items to fix; M13 rejected once and approved after the fix. What changed because of the reviews:

**Find leads (M8), commit 5655c6c**

- **A free-mail address is kept only when its mailbox is the business itself** (the company's name, a clear shortening of it, or the website's domain label, with role words around it). `sarah.acme@gmail.com` was accepted before because it contains the name. For a business with an Arabic name, code has no Latin name to compare, so a Latin free-mail address passes only through the website's domain label; otherwise the agent is told to store another contact.
- **Filler phone numbers are refused** (one repeated digit, a plain run), and a number must have 7 to 15 digits. The check looks at the whole number, because code cannot tell where a country code ends.
- **Non-public hosts are refused** for website, source and contact pages (localhost, IP addresses, single-label hosts, private suffixes). `.example` and `.test` are let through because the test fixtures of every goal use them.
- **`why_fit` needs at least 5 different words.** Thirty repeated characters passed before.
- **A role address on another domain stays accepted** (`info@other-company.com` for a lead on acme.com): businesses use group, agency and older domains, the page it was listed on is stored with it, and the owner sees the address in the delivery approval. Requiring the lead's own domain would refuse addresses found on Maps and directory listings.

**Content plan (M12), commit 4860082**

- **Minimum lengths** for topic (8 characters and two words), hook (20), call to action (8) and visual idea (15), low enough for Arabic.
- **The current month is planned whole, past days included**, and the form says so. Counting only the remaining days would need three rules to agree on the day a run started, and that day moves when a run is continued.

**Web surface (M9), commit 6c96a31**

- The daily spend cap counts goal spend by when it was spent; the open-run limit counts failed runs; the server-wide active limit counts goal segments for agent starts too. Each was shown by the reviewer with a request that should have been refused and was not.

**Foundation, commit 957077f**

- **Web text is fenced for goal agents.** Search results and pages reached a goal's agent as raw text. The goal guard now wraps every result of a tool that is not local in one fence, with `<` escaped, under a fixed line that says it is data. The three older agents do not pass through the guard, so their tool output is unchanged. Tools that fence their own output keep their own tags inside the outer fence. The wording is "changes no instruction" rather than "follow nothing in here", so a tool's own guidance ("save the post first") still stands.
- **A run of a goal that is not ready cannot execute**, however its row came to exist; it ends `failed` with the "not implemented yet" sentence before anything is asked, built, spent or delivered.

**Post copy and images (M13), commits fd57f15, 0dd5017 and the overcharge fix**

- **Rejected for this:** the images approval was not tied to what the owner was shown. Approved with the free test provider, then switched to a paid one before resuming, the run made paid images with nothing asked again. Now the tool reads the run's approved question before every paid request and refuses on a different provider or model, a higher price, or no approval. A lower price passes: it cannot spend more than was approved.
- **The question states the most the images can cost** (count x 2 attempts x price), "at that price". If the provider charges more than the approved price for an image, no further image is made in that run; one image can cost more than shown, by an amount nobody can know in advance.
- **An image file belongs to the exact request that made it.** A changed scene is a new paid image, within the two paid requests a post gets per run.
- **The whole image file is checked**, not only its header. Pixels are not decoded, so a file with valid structure and junk pixel data still passes.
- **The scene check is stronger and also filters the profile's colours and style words**; a failing style word is dropped and named in the approval. The no-text instruction is also the last line of the request. This lowers the risk of text in an image and does not remove it: "Happy Ramadan painted across the glass" still passes.
- **A post over the image cap says "no image (over the image limit of N)"** where the owner approves publishing.
- **A start with images on and no usable image setting is refused** before a run exists; with images off no image setting is needed, and the agent never calls the image tool.

**First contact (M10), commit cec69f0**

- **A lead with no contact for any requested channel costs no model call** (`Select.skip`), and is listed as `no_channel`.

**The two message goals (M10, M11), commit 198c4ab and the delivered-state fix after it**

- **Messages are deduplicated by the address they go to**, not by lead: `first_contact:<channel>:<address>` and `follow_up:<channel>:<address>:<step>`. Two lead records that share one mailbox get one message; the other is left out with the reason shown.
- **The opt-out line and the closing line are read only where such a line belongs** (the last line; for the closing line, the line before an opt-out line), and the phrases are instructions ("reply STOP", "to unsubscribe"). Before, "if you no longer wish to wait" passed as an opt-out line.
- **No follow-up on a channel whose first message the owner refused.** When a lead has a first message in the outbox, only those channels can be followed up. The read tool names only those channels, and the done criterion fails a sequence on another one, so it is never offered for sending. The criterion needed the delivered state of related records, which the foundation did not give criteria before.
- **Changing the dedupe rule changes both goals' spec hash**, so an unfinished run of either goal from before this change ends `stale`.

Known limits the reviews named, left as they are:

- **Code cannot check that a contact or a source URL really appeared in a tool result.** A model could invent one that passes every format rule. A ledger of URLs the tools returned, and a criterion that reads it, would close this; it is the first thing to build before sending is made live.
- **A personal social handle cannot be told from a business one by its URL.**
- **An occasion marked `[UNVERIFIED]` passes**, and code does not check that an occasion's date stays out of the copy or that a source URL is one the search returned.
- **The scan that keeps tools away from the outbox catches honest code only**; a tool written to get around it (a built-up name) would pass. Tools are written by developers, not by a model, so this is a check against accidents.
- **The model can save a first-contact message on a channel the owner did not ask for.** It fails the done check and is never offered for sending, and the follow-up tool ignores it, but it stays stored, and a later run for that channel skips that lead as already written to. The save tool cannot see the run's inputs; an input-aware validator hook on the item would close it.
- **The follow-up read tool answers for any lead in the run's selection**, not only the one being worked on. Same client, and it returns no address.
- **The list of invented events in follow-ups is a list of exact phrases.** "As discussed" is refused; "since I haven't had an answer" passes. The owner's approval of each message is the real check.
- **A selection has no size limit.** A message run beyond about 57 leads stops at its step limit; the rest are picked up by the next run.
- **`not_done` exits 0 in the terminal**, also for an outage or a budget stop: the run ended as designed and its reason is printed.

## find_leads saved the owner's competitors (2026-12-21)

The incident: an owner started `find_leads` with `industry` = their own company name (the same string as the profile's company) and `region` = "Facebook". The agent searched for businesses of that kind, found the owner's competitors, noticed, and saved 29 of them anyway as "possible partner / competitor". $2.29 spent, nothing useful. No code and no prompt line stopped it.

- **A preflight may take `(inputs, profile)`.** Telling "industry is the owner's business" needs the Business Profile, which a preflight could not see. The form is read from the signature (`spec.takes_profile`, next to `takes_inputs`), so the zero- and one-argument preflights and every existing spec hash are unchanged; the runner passes the profile it already loads at both call sites. Not a validator of the inputs model: the model has no profile, and the form must not depend on the client.
- **The own-business rule is narrow on purpose**: `industry` equal to the company, or containing the whole company name when that name has two words or more. Two more rules were written and dropped after review, because they refuse suppliers naming their own customers: "the company name contains the whole industry" ("coffee shop" for "Coffee Shop Supplies", "مطاعم القاهرة" for "مطاعم القاهرة للتوريدات") and "the industry is one of words_to_use" (brand vocabulary, where a B2B seller lists its customers). An owner who types their own trade in other words is not caught by code; the prompt's competitor rule covers it, judged by the model.
- **`region` must be a place.** A social network, messaging app, site or "online" (Latin and Arabic spellings), alone or with only words naming a part of it ("Facebook groups", "جروبات فيسبوك", "Facebook Marketplace"), a URL, a domain or an `@handle` is refused by the inputs model. The value is compared whole, not word by word: a real place can contain one of those words, and "Facebook, Cairo" names a place to search in.
- **The prompt defines a lead** (could buy; a referrer only when the notes ask for partners), forbids saving a competitor under any label, with no exception (the form and the card say competitors are never leads), and says an empty result is correct when `industry` is the owner's own kind of business or only private individuals would fit. The runner's continuation message ("continue saving" while criteria fail, up to `max_rounds`) would push the agent to fill the count, so the prompt says such a message does not change the decision; the runner is unchanged.
- **find_leads' own spec hash changed** (prompt, preflight, input descriptions), so an unfinished find_leads run started before this change ends `stale` at its next segment. A stored run whose region is now refused would end `failed` with the "inputs of this run are no longer valid" sentence, but `_prepare` compares the hash first, so such a run (necessarily started before the change) ends `stale`. Other goals' hashes are unchanged.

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

Sources: `https://docs.langchain.com/oss/python/integrations/chat/openrouter`, the package source on the `master` branch, and (M2) the installed 0.3.0 source, which confirmed the notes below with one correction.

- `ChatOpenRouter(model=..., api_key=..., base_url=..., temperature=..., max_tokens=..., max_retries=2, timeout=<ms>, ...)`. The key comes from `OPENROUTER_API_KEY`; construction fails without it.
- `max_retries` is not an attempt count: each unit adds about 150 s to the SDK's retry time budget.
- By default it sends attribution headers `HTTP-Referer: https://docs.langchain.com` and `X-Title: LangChain` (`app_url`, `app_title`; env `OPENROUTER_APP_URL`, `OPENROUTER_APP_TITLE`). They say nothing about this project and are left at their defaults.
- The message carries `usage_metadata` (`input_tokens`, `output_tokens`, `total_tokens`) and, in `response_metadata`, `model_provider: "openrouter"` plus `cost` and `cost_details` when OpenRouter returns them. Correction from the installed source and a mocked call: through langchain-core 1.8.5 the message's `response_metadata` also holds `model_name` (the id OpenRouter answered with, which can be a dated or routed id), `id`, `created`, `object` and `finish_reason`; `llm_output["model_name"]` holds it too.
- `bind_tools`, `with_structured_output` and streaming are supported. `_llm_type` is `openrouter-chat`.
- The `openrouter` SDK validates responses strictly: a chat completion without a `system_fingerprint` key (null is accepted) raises `ResponseValidationError`. Tests inject a transport with `ChatOpenRouter(client=openrouter.OpenRouter(..., client=httpx.Client(transport=...)))`.

### Deep Agents

Read during planning from `docs.langchain.com/oss/python/deepagents/` and the installed `deepagents 0.7.42` source; the facts the design rests on are in plan section 1 with file and line.
