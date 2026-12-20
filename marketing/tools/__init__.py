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

    # What calling each tool can do, required for every tool (the goal registry
    # refuses a goal that lists a tool without one):
    #   read:  reads, costs no money (local files, free web requests);
    #   local: changes only local state (files, the run's own state);
    #   spend: a paid call (a metered provider).
    # There is deliberately no value for sending or publishing: senders are
    # never tools, they are called by the runner after an approval.
    EFFECT_VALUES = ("read", "local", "spend")
    EFFECTS = {
        "search": "spend",            # Tavily search, billed per call
        "extract": "spend",           # Tavily extract, billed per call
        "suggest": "read",            # Google's public autocomplete endpoint: network, but no key and no bill
        "ask_human": "local",         # pauses the run for an answer: run state, no money
        "read_spreadsheet": "read",   # reads a file in the client folder
        "check_links": "read",        # free HTTP requests to check report links
    }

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
        missing = set(self._builders) - set(self.EFFECTS)
        if missing:
            raise RuntimeError(f"Tools without an effect in Toolbox.EFFECTS: {', '.join(sorted(missing))}")

    @classmethod
    def names(cls) -> frozenset[str]:
        """Every tool name a Toolbox can build (no tool is built to answer)."""
        return frozenset(cls(Path("."))._builders)

    @classmethod
    def effect(cls, name: str) -> str:
        """The effect of tool `name`: "read", "local" or "spend". KeyError if it has none."""
        if name not in cls.EFFECTS:
            raise KeyError(f"Tool {name!r} has no effect in Toolbox.EFFECTS")
        return cls.EFFECTS[name]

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
