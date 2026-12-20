"""GoalRegistry: every goal definition, validated against the Toolbox and each other.

The default registry discovers `marketing/goals/definitions/*.py` on first
use: each module exposes `SPEC` (one GoalSpec) or `SPECS` (a sequence).
Adding a goal is one new file there, nothing else. Discovery registers the
specs in dependency order, so a definition file may require a goal defined in
another file regardless of file names.

Tests build their own `GoalRegistry()` and register toy specs; the default
registry is never touched by that.
"""

import importlib
import pkgutil
from collections.abc import Iterable, Mapping
from types import ModuleType

from marketing.goals.spec import GoalSpec, SpecError
from marketing.tools import Toolbox

DEFINITIONS_PACKAGE = "marketing.goals.definitions"

# Toolbox tools a goal may never list. ask_human is a LangGraph interrupt: it
# lives only in the in-memory checkpointer, so after a restart the question and
# its answer are gone and the run cannot be resumed. A goal pauses only through
# a database state: an approval point (BeforeRun / Deliver), or a missing fact
# written into the record's open_points as [NEEDS INPUT: ...] (plan, section 3).
FORBIDDEN_GOAL_TOOLS: dict[str, str] = {
    "ask_human": ("goals have no ask_human: an in-graph interrupt cannot be resumed after a restart. "
                  "Use an approval point (BeforeRun) to ask the owner before the run, or let the agent "
                  "write the missing fact into the record's open_points as [NEEDS INPUT: ...]"),
}


def toolbox_effects() -> dict[str, str | None]:
    """Every Toolbox tool name with its effect (None if it has none)."""
    return {name: Toolbox.EFFECTS.get(name) for name in Toolbox.names()}


class GoalRegistry:
    """Goal key -> GoalSpec, with the cross-checks a single spec cannot make.

    tool_effects: tool name -> effect; defaults to the Toolbox's table. Tests
    pass their own to check the refusals.
    """

    def __init__(self, tool_effects: Mapping[str, str | None] | None = None):
        self._tool_effects = dict(toolbox_effects() if tool_effects is None else tool_effects)
        self._specs: dict[str, GoalSpec] = {}

    def register(self, spec: GoalSpec) -> GoalSpec:
        """Validate `spec` against the registered goals and the tools, then add it.

        Raises SpecError. An upstream goal must be registered first.
        """
        if not isinstance(spec, GoalSpec):
            raise SpecError(f"Not a GoalSpec: {spec!r}")
        if spec.key in self._specs:
            raise SpecError(f"Goal {spec.key!r} is registered twice")
        for tool in spec.all_tools():
            if tool in FORBIDDEN_GOAL_TOOLS:
                owners = (["the lead"] if tool in spec.tools else []) + [
                    f"subagent {sub.name!r}" for sub in spec.subagents if tool in sub.tools]
                raise SpecError(f"Goal {spec.key!r}: tool {tool!r} is listed by {', '.join(owners)}; "
                                f"{FORBIDDEN_GOAL_TOOLS[tool]}")
            if tool not in self._tool_effects:
                raise SpecError(f"Goal {spec.key!r}: unknown tool {tool!r}. "
                                f"Known tools: {', '.join(sorted(self._tool_effects))}")
            if self._tool_effects[tool] not in Toolbox.EFFECT_VALUES:
                raise SpecError(f"Goal {spec.key!r}: tool {tool!r} has no effect "
                                f"(one of {', '.join(Toolbox.EFFECT_VALUES)}) in Toolbox.EFFECTS")
        for other in self._specs.values():
            if other.item.kind == spec.item.kind:
                raise SpecError(f"Goal {spec.key!r}: item kind {spec.item.kind!r} is already produced "
                                f"by goal {other.key!r}")
        if spec.requires is not None:
            upstream = self._specs.get(spec.requires)
            if upstream is None:
                raise SpecError(f"Goal {spec.key!r} requires goal {spec.requires!r}, which is not registered")
            if spec.select is not None and spec.select.kind != upstream.item.kind:
                raise SpecError(f"Goal {spec.key!r} selects kind {spec.select.kind!r} but goal "
                                f"{upstream.key!r} produces {upstream.item.kind!r}")
        self._specs[spec.key] = spec
        return spec

    def register_all(self, specs: Iterable[GoalSpec]) -> None:
        """Register specs in dependency order (upstream first)."""
        pending = {}
        for spec in specs:
            if spec.key in pending:
                raise SpecError(f"Goal {spec.key!r} is defined twice")
            pending[spec.key] = spec
        while pending:
            ready = [s for s in pending.values()
                     if s.requires is None or s.requires in self._specs or s.requires not in pending]
            if not ready:
                raise SpecError(f"Goals require each other in a cycle: {', '.join(sorted(pending))}")
            for spec in sorted(ready, key=lambda s: s.key):
                self.register(spec)
                del pending[spec.key]

    def get(self, key: str) -> GoalSpec:
        if key not in self._specs:
            raise KeyError(f"Unknown goal {key!r}. Known goals: {', '.join(sorted(self._specs)) or 'none'}")
        return self._specs[key]

    def all(self) -> list[GoalSpec]:
        return [self._specs[k] for k in sorted(self._specs)]

    def ready(self) -> list[GoalSpec]:
        return [s for s in self.all() if s.status == "ready"]

    def __contains__(self, key: object) -> bool:
        return key in self._specs


def _specs_of(module: ModuleType) -> list[GoalSpec]:
    found: list[GoalSpec] = []
    if hasattr(module, "SPEC"):
        found.append(module.SPEC)
    if hasattr(module, "SPECS"):
        found.extend(module.SPECS)
    if not found:
        raise SpecError(f"Definition module {module.__name__} has neither SPEC nor SPECS")
    bad = [s for s in found if not isinstance(s, GoalSpec)]
    if bad:
        raise SpecError(f"Definition module {module.__name__} exposes non-GoalSpec values: {bad!r}")
    return found


def discover(package: str = DEFINITIONS_PACKAGE, tool_effects: Mapping[str, str | None] | None = None
             ) -> GoalRegistry:
    """A new registry holding every spec of every module in `package` (modules
    whose name starts with "_" are skipped)."""
    pkg = importlib.import_module(package)
    specs: list[GoalSpec] = []
    for info in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda i: i.name):
        if info.name.startswith("_") or info.ispkg:
            continue
        specs += _specs_of(importlib.import_module(f"{package}.{info.name}"))
    registry = GoalRegistry(tool_effects)
    registry.register_all(specs)
    return registry


_default: GoalRegistry | None = None


def default_registry() -> GoalRegistry:
    """The registry of marketing/goals/definitions, discovered on first use."""
    global _default
    if _default is None:
        _default = discover()
    return _default


def get(key: str) -> GoalSpec:
    return default_registry().get(key)


def all_goals() -> list[GoalSpec]:
    return default_registry().all()


def ready_goals() -> list[GoalSpec]:
    return default_registry().ready()
