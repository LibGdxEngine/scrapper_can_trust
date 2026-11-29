"""google_suggest: real Google autocomplete suggestions."""

import time

import httpx
from langchain_core.tools import tool

from marketing.tools.links import HEADERS

SUGGEST_URL = "https://suggestqueries.google.com/complete/search"


# Lookups done during the current user request: (query, language, country).
# Repeats are refused, so the agent reuses earlier results instead of paying
# (in tokens and time) for the same answer twice.
_suggest_seen: set[tuple[str, str, str]] = set()


def reset_suggest_cache() -> None:
    """Forget earlier lookups. Call once at the start of each user request."""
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
    with httpx.Client(timeout=10, headers=HEADERS) as client:
        for q in queries:
            key = (" ".join(q.lower().split()), language.lower(), country.lower())
            if key in _suggest_seen:
                lines.append(f"## {q}\n(already looked up earlier; reuse that result)")
                continue
            _suggest_seen.add(key)
            try:
                r = client.get(SUGGEST_URL, params={"client": "chrome", "q": q,
                                                    "hl": language, "gl": country})
                r.raise_for_status()
                suggestions = r.json()[1]
            except Exception as exc:  # network error or Google refused
                lines.append(f"## {q}\n(error: {exc})")
                continue
            body = "\n".join(f"- {s}" for s in suggestions) or "- (no suggestions)"
            lines.append(f"## {q}\n{body}")
            time.sleep(0.3)  # stay polite to the endpoint
    return f"Google autocomplete ({language}-{country}):\n\n" + "\n\n".join(lines)
