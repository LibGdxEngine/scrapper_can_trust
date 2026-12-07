"""Agent name -> package. Loaded by name so core never imports an agent directly."""

import importlib

AGENTS = {
    "research": "marketing.agents.market_research",
    "content": "marketing.agents.content",
    "ads": "marketing.agents.ads",
}


def load(name: str):
    """Return (agent module, config module) for a registered agent name."""
    if name not in AGENTS:
        raise KeyError(f"Unknown agent {name!r}. Known agents: {', '.join(sorted(AGENTS))}")
    package = AGENTS[name]
    return (importlib.import_module(f"{package}.agent"),
            importlib.import_module(f"{package}.config"))
