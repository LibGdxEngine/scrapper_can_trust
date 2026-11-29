"""Every tool, handed to agents by name through a Toolbox."""

from pathlib import Path

from marketing.tools import web
from marketing.tools.files import make_read_spreadsheet
from marketing.tools.human import ask_human
from marketing.tools.keywords import google_suggest
from marketing.tools.links import make_check_links


class Toolbox:
    """Builds each tool on first use, so an agent pays only for what it asks for.

    Args:
        root: the client folder the agent sees as "/".
        wrap: optional function applied to the paid / network tools
            (search, extract, suggest), e.g. a disk cache in tests.
    """

    WRAPPED = {"search", "extract", "suggest"}

    def __init__(self, root: Path, wrap=None):
        self.root = Path(root)
        self.wrap = wrap or (lambda t: t)
        self._builders = {
            "search": web.make_search,  # one instance shared by all agents
            "extract": web.make_extract,
            "suggest": lambda: google_suggest,
            "ask_human": lambda: ask_human,
            "read_spreadsheet": lambda: make_read_spreadsheet(self.root),
            "check_links": lambda: make_check_links(self.root),
        }
        self._built: dict = {}

    def get(self, *names: str) -> list:
        """Return the named tools, building each one once."""
        tools = []
        for name in names:
            if name not in self._builders:
                raise KeyError(f"Unknown tool {name!r}. Known tools: {', '.join(self._builders)}")
            if name not in self._built:
                built = self._builders[name]()
                self._built[name] = self.wrap(built) if name in self.WRAPPED else built
            tools.append(self._built[name])
        return tools
