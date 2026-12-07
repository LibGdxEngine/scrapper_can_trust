"""Settings for the ads agent (environment variables override the defaults)."""

import os

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv calls below)

NAME = "ads"
DESCRIPTION = ("Ads: turns the market research into campaigns on the ad platforms (Meta, "
               "TikTok, Google, Snapchat, LinkedIn, X) in your own browser session; "
               "nothing goes live without your approval.")
MODEL = os.getenv("ADS_MODEL", "claude-sonnet-5-5")
# The operators work in a browser window the user signs in to, so it must be
# visible: do not combine this agent with MARKETING_BROWSER_HEADLESS=1.
# ADS_BROWSER=0 (or run.py --no-browser) = plan only: /ads/plan.md, no platform work.
HAS_BROWSER = True
USE_BROWSER = HAS_BROWSER and os.getenv("ADS_BROWSER", "1") != "0"
# tests/run_cases.py never gives this agent a browser: it would build campaigns
# in whatever ad accounts the Chrome profile is signed in to.
BROWSER_IN_CASE_RUNS = False
# Not in the web app (no label in web/app.py AGENT_LABELS, so it refuses it):
# the user must see the browser window to sign in, and a server-side browser
# with a shared profile would put every web account into the owner's ad accounts.
OUTPUT_FOLDER = "ads"       # the only folder this agent may write to
ASSETS_FOLDER = "assets"    # the client's images and videos; the agent only reads and uploads them
# Not archived: campaigns live on for weeks, and follow-ups ("launch it", "pause
# the TikTok one", "how is it doing") need the plan, the logs and one chat thread.
ARCHIVE_EACH_REQUEST = None
USES_BRAND = False  # the lead reads /brand.md itself when it exists

# --- money --------------------------------------------------------------------
# Highest daily budget ONE campaign may be approved with, in the ad account's
# currency. request_launch_approval refuses above it without asking. 0 = no cap
# here (the human's approval is then the only limit). Set it.
MAX_DAILY_BUDGET = float(os.getenv("ADS_MAX_DAILY_BUDGET", "0"))
# The currency that cap is in, e.g. EGP. When set, a campaign in any other
# currency is refused: 500 EGP and 500 USD are not the same cap.
BUDGET_CURRENCY = os.getenv("ADS_BUDGET_CURRENCY", "")
# A launch approval is for that platform's operator's next task. This is how
# long it waits for that task to start and finish before it lapses.
APPROVAL_MINUTES = float(os.getenv("ADS_APPROVAL_MINUTES", "20"))

# --- hard limits per task; they survive a crash + retry (the prompts ask for less) ---
MAX_PLANNER_MODEL_CALLS = 30
MAX_PLANNER_LOOKUPS = 6        # per tool (tavily_search, tavily_extract)
# An ads manager form is many small steps, each one or two model calls.
MAX_OPERATOR_MODEL_CALLS = 150
MAX_OPERATOR_BROWSER_SCRIPTS = 120
MAX_VERIFIER_MODEL_CALLS = 80
MAX_VERIFIER_BROWSER_SCRIPTS = 60
# Subagent tasks the lead may start in one request: plan + per platform about
# six (build, check, fix, check, launch, status). The money cap for the model
# cost of a request is MARKETING_MAX_USD_PER_REQUEST (core/limits.py).
MAX_TASKS = 40
