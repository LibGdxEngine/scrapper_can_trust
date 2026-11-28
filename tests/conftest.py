"""Shared setup for the offline tests: import paths and dummy API keys.

The offline tests never call a real API. The dummy keys only satisfy the
constructors of ChatAnthropic and the Tavily tools.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("TAVILY_API_KEY", "test-key")
