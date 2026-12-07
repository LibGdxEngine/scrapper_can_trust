"""Settings for the research agent (environment variables override the defaults)."""

import os

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv calls below)

NAME = "research"
DESCRIPTION = "Market research: audience, competitors and keywords, then a brief."
MODEL = os.getenv("RESEARCH_MODEL", "claude-sonnet-5-5")
HAS_BROWSER = True  # the agent can drive a browser; RESEARCH_BROWSER=0 turns it off for run.py
USE_BROWSER = HAS_BROWSER and os.getenv("RESEARCH_BROWSER", "1") != "0"
OUTPUT_FOLDER = "research"
# Moved to archive/ at the start of each request, which also gets a fresh chat
# thread: a researcher treats an existing report as its own interrupted work.
ARCHIVE_EACH_REQUEST = "research"
USES_BRAND = False

# Hard limits per researcher task; they survive a crash + retry (the prompts ask for less).
MAX_BROWSER_SCRIPTS = 20
MAX_MODEL_CALLS = 60
MAX_SUGGEST_CALLS = 15  # keyword researcher's google_suggest calls
# Subagent tasks the lead may start in one request: 3 researchers plus retries.
# The money cap for the whole request is MARKETING_MAX_USD_PER_REQUEST (core/limits.py).
MAX_TASKS = 8
