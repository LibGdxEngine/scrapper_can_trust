"""Settings for the content agent (environment variables override the defaults)."""

import os

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv calls below)

NAME = "content"
DESCRIPTION = ("Plans and drafts marketing content (posts, articles, emails, landing pages, "
               "ad copy, video scripts) from the client's brand profile and research.")

MODEL = os.getenv("CONTENT_MODEL", "claude-sonnet-5-5")
HAS_BROWSER = False       # content is written from files; fact lookups use Tavily
USE_BROWSER = False
OUTPUT_FOLDER = "content"  # the only folder this agent may write to
ARCHIVE_EACH_REQUEST = None  # content adds up; follow-ups ("shorten post 2") share one thread
USES_BRAND = True          # the prompts carry /brand.md; the runner hints if it is missing

# Hard limits for ONE writer or editor task (one piece). The prompts ask for less.
MAX_WRITER_MODEL_CALLS = 25
MAX_EDITOR_MODEL_CALLS = 20
MAX_FACT_LOOKUPS = 5  # per tool (tavily_search, tavily_extract), per piece
# Writer + editor tasks the lead may start in one request (about 12 pieces with
# one re-edit each). The money cap is MARKETING_MAX_USD_PER_REQUEST (core/limits.py).
MAX_TASKS = 36
