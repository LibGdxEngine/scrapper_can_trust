"""Disk cache for paid tool calls during tests.

Wraps a LangChain tool so a call with the same arguments is answered from disk
instead of the network. Re-running the test cases after a prompt edit then
costs model tokens only; each distinct Tavily query is paid for once.

Only use this in tests: cached web results go stale.
"""

import hashlib
import json
from pathlib import Path

from langchain_core.tools import BaseTool, StructuredTool

CACHED_TOOLS = {"tavily_search", "tavily_extract"}  # paid; google_suggest is free


def _is_error(result) -> bool:
    """True for a failed call. langchain_tavily returns {"error": ...} instead of raising."""
    return isinstance(result, dict) and "error" in result


class ToolCache:
    def __init__(self, cache_dir: Path, refresh: bool = False):
        self.dir = Path(cache_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.refresh = refresh  # True = ignore stored results and fetch again
        self.hits = 0
        self.misses = 0

    def _path(self, name: str, args: dict) -> Path:
        key = json.dumps([name, args], sort_keys=True, ensure_ascii=False, default=str)
        return self.dir / f"{name}-{hashlib.sha256(key.encode()).hexdigest()[:16]}.json"

    def wrap(self, tool: BaseTool) -> BaseTool:
        """Return a cached copy of `tool`, or `tool` itself if it is not a paid tool."""
        if tool.name not in CACHED_TOOLS:
            return tool

        # The tool's own settings change its answer, so they are part of the key:
        # a 3-result search must not be served a cached 5-result one.
        settings = {k: getattr(tool, k) for k in ("max_results", "extract_depth")
                    if getattr(tool, k, None) is not None}

        async def acall(**kwargs):
            args = {k: v for k, v in kwargs.items() if v is not None}
            path = self._path(tool.name, {**args, "_settings": settings} if settings else args)
            if path.exists() and not self.refresh:
                self.hits += 1
                return json.loads(path.read_text(encoding="utf-8"))
            self.misses += 1
            result = await tool.ainvoke(args)
            if _is_error(result):
                return result  # e.g. out of credits: a later run must try again
            try:
                path.write_text(json.dumps(result, ensure_ascii=False, default=str),
                                encoding="utf-8")
            except TypeError:
                pass  # not JSON-serialisable: just do not cache it
            return result

        return StructuredTool.from_function(
            coroutine=acall,
            name=tool.name,
            description=tool.description,
            args_schema=tool.args_schema,
        )
