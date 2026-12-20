"""Paths and .env loading shared by every agent. Creates no folders on import."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent.parent  # the project root
CLIENTS_DIR = Path(os.getenv("MARKETING_CLIENTS_DIR", BASE_DIR / "clients"))
# The one SQLite file of the project: the web app's users, sessions and runs,
# and the goal store (core/store.py). The web app and the terminal both read
# this constant, so `run.py goal ... --client user3` and the web account 3
# see the same runs and records.
DB_PATH = Path(os.getenv("MARKETING_WEB_DB", BASE_DIR / "web.db"))

# Chrome profiles hold logins and cookies. They live OUTSIDE the client folders,
# which the agents can read.
#   MARKETING_BROWSER_PROFILE=per-client (default): one profile per client, so
#       clients never share logins, cookies or a locked profile.
#   MARKETING_BROWSER_PROFILE=shared: one profile with your own logins for every
#       client (single-operator use only).
PROFILE_DIR = BASE_DIR / "chrome-profile"  # the shared profile
CLIENT_PROFILES_DIR = Path(os.getenv("MARKETING_PROFILES_DIR", BASE_DIR / "chrome-profiles"))
BROWSER_PROFILE = os.getenv("MARKETING_BROWSER_PROFILE", "per-client").strip().lower()
if BROWSER_PROFILE not in {"per-client", "shared"}:
    raise ValueError(f"MARKETING_BROWSER_PROFILE must be 'per-client' or 'shared', "
                     f"not {BROWSER_PROFILE!r}")
# 1 = no browser window (needed on a server without a desktop).
BROWSER_HEADLESS = os.getenv("MARKETING_BROWSER_HEADLESS", "0") == "1"
