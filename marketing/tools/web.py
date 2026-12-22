"""Tavily web search and page extraction (paid, needs TAVILY_API_KEY).

Environment variables override the defaults; the cheap test runs use them to
spend fewer Tavily credits:
    TAVILY_MAX_RESULTS    results per search (default 5)
    TAVILY_EXTRACT_DEPTH  "advanced" (default; renders JavaScript pages) or
                          "basic" (cheaper, misses JavaScript-only content)
"""

import os

from langchain_tavily import TavilyExtract, TavilySearch


def make_search(max_results: int | None = None) -> TavilySearch:
    """The search tool. max_results: a fixed result count for a caller that
    needs one (tools/leads.py, listings); None: TAVILY_MAX_RESULTS."""
    if max_results is None:
        max_results = int(os.getenv("TAVILY_MAX_RESULTS", "5"))
    return TavilySearch(max_results=max_results)


def make_extract() -> TavilyExtract:
    # "advanced" renders JavaScript pages; costs more Tavily credits than "basic".
    return TavilyExtract(extract_depth=os.getenv("TAVILY_EXTRACT_DEPTH", "advanced"))
