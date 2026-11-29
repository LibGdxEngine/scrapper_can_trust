"""Paths and .env loading shared by every agent. Creates no folders on import."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent.parent  # the project root
PROFILE_DIR = BASE_DIR / "chrome-profile"  # shared by all clients (it holds your logins)
CLIENTS_DIR = Path(os.getenv("MARKETING_CLIENTS_DIR", BASE_DIR / "clients"))
