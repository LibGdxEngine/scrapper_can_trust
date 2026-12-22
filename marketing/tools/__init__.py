"""Every tool, handed to agents by name through a Toolbox."""

from pathlib import Path

from marketing.tools import web
from marketing.tools.files import make_read_spreadsheet
from marketing.tools.human import ask_human
from marketing.tools.keywords import google_suggest
from marketing.tools.leads import FIND_BUSINESSES_COST, make_find_businesses
from marketing.tools.links import make_check_links
from marketing.tools.media import POST_IMAGE_COST, make_post_image
from marketing.tools.messages import make_read_first_messages
from marketing.tools.metering import TAVILY_EXTRACT, TAVILY_SEARCH, ToolCost, ToolDef, report_cost
from marketing.tools.page import make_read_page

__all__ = ["ToolCost", "ToolDef", "Toolbox", "report_cost"]


class Toolbox:
    """Builds each tool on first use, so an agent pays only for what it asks for.

    Args:
        root: the client folder the agent sees as "/".
        wrap: optional function applied to the paid / network tools
            (search, extract, suggest), e.g. a disk cache in tests.
        extra: tools of this instance only, name -> ToolDef (tools/metering.py).
            Tests register toy tools here; a name already in the Toolbox is
            refused, so an extra can never replace a real tool.
        services: what a tool builder may need besides the folder. The goal
            runner fills it for each run: "store", "client", "goal", "run_id",
            "run_dir" (the run's export folder) and "image_provider".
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
        "find_businesses": "spend",   # business listings from treg (Maps) or Tavily, billed per call
        "generate_post_image": "spend",  # one image per post from the image provider, billed per image
        "read_first_messages": "read",   # a lead's first messages from the goals store, no money
        "read_page": "read",             # one public page in a local headless Chrome, no key and no bill
    }

    # The cost rule of every spend tool, required like its effect: a goal run
    # reserves the estimate before the call and refuses the call when the
    # budget cannot carry it (goals/guard.py). A spend tool without a rule
    # could not be refused, so the Toolbox refuses to exist with one.
    COSTS = {
        "search": TAVILY_SEARCH,
        "extract": TAVILY_EXTRACT,
        "find_businesses": FIND_BUSINESSES_COST,  # the tool reports its real cost (tools/leads.py)
        "generate_post_image": POST_IMAGE_COST,  # reports its real cost (tools/media.py)
    }

    def __init__(self, root: Path, wrap=None, *, extra=None, services=None):
        self.root = Path(root)
        self.wrap = wrap or (lambda t: t)
        self.services = dict(services or {})
        self._builders = {
            "search": web.make_search,  # one instance shared by all agents
            "extract": web.make_extract,
            "suggest": lambda: google_suggest,
            "ask_human": lambda: ask_human,
            "read_spreadsheet": lambda: make_read_spreadsheet(self.root),
            "check_links": lambda: make_check_links(self.root),
            # Built on first use only: an agent without it never needs a lead source configured.
            "find_businesses": lambda: make_find_businesses(self),
            # The image provider is resolved at the first image, so a run without images needs none.
            "generate_post_image": lambda: make_post_image(self),
            # Reads the store the goal runner hands over in `services`.
            "read_first_messages": lambda: make_read_first_messages(self),
            # Chrome starts at the first read only; `services["page_loader"]` replaces it (tests).
            "read_page": lambda: make_read_page(self),
        }
        self._built: dict = {}
        missing = set(self._builders) - set(self.EFFECTS)
        if missing:
            raise RuntimeError(f"Tools without an effect in Toolbox.EFFECTS: {', '.join(sorted(missing))}")
        self._effects = dict(self.EFFECTS)
        self._costs = dict(self.COSTS)
        for name, definition in (extra or {}).items():
            if name in self._builders:
                raise RuntimeError(f"Extra tool {name!r} has the name of an existing tool")
            if definition.effect not in self.EFFECT_VALUES:
                raise RuntimeError(
                    f"Extra tool {name!r} has no effect (one of {', '.join(self.EFFECT_VALUES)})")
            self._builders[name] = lambda definition=definition: definition.build(self)
            self._effects[name] = definition.effect
            if definition.cost is not None:
                self._costs[name] = definition.cost
        unmetered = sorted(n for n in self._builders if self._effects[n] == "spend" and n not in self._costs)
        if unmetered:
            raise RuntimeError(f"Spend tools without a cost rule in Toolbox.COSTS: {', '.join(unmetered)}")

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

    def effect_of(self, name: str) -> str:
        """The effect of a tool of THIS toolbox, its extra tools included. KeyError if unknown."""
        if name not in self._effects:
            raise KeyError(f"Tool {name!r} has no effect in this Toolbox")
        return self._effects[name]

    def cost_of(self, name: str) -> ToolCost | None:
        """The cost rule of a spend tool of this toolbox; None for a tool that costs nothing."""
        return self._costs.get(name)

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
