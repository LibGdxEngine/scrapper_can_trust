"""Tavily web search and page extraction (paid, needs TAVILY_API_KEY)."""

from langchain_tavily import TavilyExtract, TavilySearch


def make_search() -> TavilySearch:
    return TavilySearch(max_results=5)


def make_extract() -> TavilyExtract:
    # "advanced" renders JavaScript pages; costs more Tavily credits than "basic".
    return TavilyExtract(extract_depth="advanced")
