"""google_suggest: real Google autocomplete suggestions."""

import time
from collections import OrderedDict

import httpx
from langchain_core.tools import tool
from langgraph.config import get_config

from marketing.tools.links import HEADERS

SUGGEST_URL = "https://suggestqueries.google.com/complete/search"


# Lookups done in each conversation thread: thread_id -> {(query, language, country)}.
# Repeats are refused, so the agent reuses earlier results instead of paying
# (in tokens and time) for the same answer twice. Keyed by thread, so two
# sessions never share or clear each other's lookups, and a research request
# (a fresh thread each time, see runner.chat) starts with none.
_suggest_seen: OrderedDict[str, set[tuple[str, str, str]]] = OrderedDict()
MAX_THREADS = 200  # the oldest threads are forgotten first


def _seen_for_this_thread() -> set[tuple[str, str, str]]:
    try:
        thread = str(get_config().get("configurable", {}).get("thread_id"))
    except RuntimeError:  # called outside any run
        thread = "None"
    if thread not in _suggest_seen:
        _suggest_seen[thread] = set()
        while len(_suggest_seen) > MAX_THREADS:
            _suggest_seen.popitem(last=False)
    _suggest_seen.move_to_end(thread)
    return _suggest_seen[thread]


def reset_suggest_cache() -> None:
    """Forget every thread's lookups (used by tests)."""
    _suggest_seen.clear()


@tool
def google_suggest(query: str, language: str, country: str,
                   modifiers: list[str] | None = None) -> str:
    """Get real Google autocomplete suggestions: what people actually type.

    Args:
        query: the start of a search, in the market's language,
            e.g. "standing desk", "cours de yoga", "سعر".
        language: language code of the market, e.g. "en", "fr", "ar", "de".
        country: two-letter country code of the market, e.g. "us", "fr", "eg".
        modifiers: optional words to add after the query to find long-tail
            searches, e.g. ["price", "best", "near me", "vs"] or the local
            words for them. Each one is a separate lookup (max 15).

    Suggestions show what people search, in their own words. They do NOT show
    how many people search.
    """
    language, country = language.strip().lower(), country.strip().lower()
    queries = [query] + [f"{query} {m}" for m in (modifiers or [])[:15]]
    lines = []
    seen = _seen_for_this_thread()
    with httpx.Client(timeout=10, headers=HEADERS) as client:
        for q in queries:
            key = (" ".join(q.lower().split()), language, country)
            if key in seen:
                lines.append(f"## {q}\n(already looked up earlier; reuse that result)")
                continue
            try:
                r = client.get(SUGGEST_URL, params={"client": "chrome", "q": q,
                                                    "hl": language, "gl": country})
                r.raise_for_status()
                suggestions = r.json()[1]
            except Exception as exc:  # network error or Google refused: may be retried
                lines.append(f"## {q}\n(error: {exc}; you may try this lookup again)")
                continue
            seen.add(key)  # only after a real answer, so a failed lookup can be retried
            body = "\n".join(f"- {s}" for s in suggestions) or "- (no suggestions)"
            lines.append(f"## {q}\n{body}")
            time.sleep(0.3)  # stay polite to the endpoint
    return f"Google autocomplete ({language}-{country}):\n\n" + "\n\n".join(lines)
