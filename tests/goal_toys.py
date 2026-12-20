"""Toy goals, toy tools and scripted models for the goal runner tests. Not a test file.

Two goals, registered on a private GoalRegistry by the tests (never in
marketing/goals/definitions/):

- `toy_leads` (agentic): a lead with a declared subagent `scout`; records are
  client-scope `toy_lead` rows with a required source URL.
- `toy_cards` (map): selects `toy_lead` records with status `new` and writes
  one `toy_card` per lead, with an artifact file written by the toy tool
  `toy_artifact` (effect `local`).

Two more that deliver, for the approval gate and outbox tests (the tests
that use them build their World with them):

- `toy_notes` (map over `toy_lead`): one `toy_note` per lead on the channel
  `email` or `whatsapp`, with a `send` Deliver point that is on only with
  the input `deliver`, and sets the lead to `approved_dry_run`.
- `toy_posts` (agentic): `toy_post` records with a `publish` Deliver point,
  no condition and no parent.

The fake models report a provider and a model name the price table knows
(anthropic / claude-haiku-5-5: $0.10 per million input tokens, $0.50 output)
and carry usage_metadata, so every cost in a test is a real number computed
by the tracker: 1,000,000 input tokens is exactly $0.10.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from marketing.core import profile as profile_module
from marketing.core.store import Store
from marketing.core.workspace import Workspace
from marketing.goals.criteria import ExactPerParent, FileExists, MinItems, NoDuplicateKeys, inputs
from marketing.goals.registry import GoalRegistry, toolbox_effects
from marketing.goals.runner import GoalRunner
from marketing.goals.spec import BeforeRun, Deliver, GoalSpec, ItemSpec, Select, Subagent
from marketing.tools.metering import ToolCost, ToolDef, report_cost

CLIENT = "acme"
MODEL = "claude-haiku-5-5"
MILLION = 1_000_000  # input tokens that cost exactly $0.10 on the toy model

ANSWERS = {
    "business_name": "Acme Coffee",
    "offer": "specialty coffee beans",
    "price": "EUR 12 per bag",
    "model": "B2C subscription",
    "difference": "roasted weekly",
    "country": "Germany",
    "languages": "German",
    "output_language": "English",
    "buyers": "home baristas",
    "problems": "stale supermarket coffee",
    "goal": "100 subscribers",
    "outputs": "content",
    "voice": "warm, precise",
    "use": "roast",
    "avoid": "cheap, guaranteed",
    "proof": "4.9 stars from 120 reviews",
    "links": "acme.example",
    "never": "never promise health benefits",
    "visual": "navy blue, gold, clean minimal photos",
}

ARABIC_ANSWERS = {
    "business_name": "بيت اللُّغة Bayt",
    "offer": "دروس عربيّة أونلاين للأطفال مع Zoom",
    "price": "١٢٠٠ جنيه شهريًا",
    "model": "B2C subscription",
    "country": "مصر والسعودية",
    "languages": "العامية المصرية",
    "output_language": "العربية",
    "buyers": "أمهات ٢٨-٤٥",
    "goal": "٥٠ مشترك",
    "outputs": "research",
    "voice": "دافئ، بسيط",
    "use": "درس، حصة",
    "avoid": "رخيص، مضمون",
    "never": "لا نعد بالطلاقة في وقت محدد",
    "links": "example.com instagram.com/bayt",
    "visual": "كحلي، ذهبي، #F5F0E6، صور دافئة لعائلات حقيقية",
}


# ---- scripted models ----------------------------------------------------------------


def say(text: str, **usage: int) -> AIMessage:
    """A final reply (no tool call ends an agent's loop)."""
    message = AIMessage(content=text)
    if usage:
        message.usage_metadata = _usage(**usage)
    return message


def call(_tool: str, _tokens: int | None = None, /, **args: Any) -> AIMessage:
    """A reply that calls one tool. `_tokens`: input tokens of this reply (default: the model's)."""
    message = AIMessage(content="", tool_calls=[
        {"name": _tool, "args": args, "id": f"call_{uuid.uuid4().hex}", "type": "tool_call"}])
    if _tokens is not None:
        message.usage_metadata = _usage(input_tokens=_tokens)
    return message


def calls(*pairs: tuple[str, dict[str, Any]]) -> AIMessage:
    """A reply that calls several tools at once."""
    return AIMessage(content="", tool_calls=[
        {"name": name, "args": args, "id": f"call_{uuid.uuid4().hex}", "type": "tool_call"}
        for name, args in pairs])


def _usage(input_tokens: int = 1000, output_tokens: int = 0) -> Any:
    return {"input_tokens": input_tokens, "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens}


class Script:
    """The replies of one fake model, in order; then `then(messages)`, or a final "done".

    A step is an AIMessage, an exception (raised as the provider's error) or
    a function of the messages. `calls` records the messages of every request
    that reached the "provider", so a test can count real model calls.
    """

    def __init__(self, *steps: Any, then: Callable[[list[BaseMessage]], Any] | None = None) -> None:
        self.steps = list(steps)
        self.then = then
        self.calls: list[list[BaseMessage]] = []
        self._lock = threading.Lock()

    def reply(self, messages: list[BaseMessage]) -> AIMessage:
        with self._lock:
            self.calls.append(list(messages))
            step = self.steps.pop(0) if self.steps else self.then
        if step is None:
            return say("Nothing more to do.")
        if callable(step) and not isinstance(step, BaseMessage):
            step = step(messages)
        if isinstance(step, BaseException):
            raise step
        return step.model_copy()

    def texts(self) -> list[str]:
        """The human messages the model was sent, one per request (the last human message of each)."""
        out = []
        for messages in self.calls:
            humans = [m for m in messages if isinstance(m, HumanMessage)]
            out.append(str(humans[-1].content) if humans else "")
        return out


class ScriptedModel(BaseChatModel):
    """A chat model that answers from a Script and reports usage like a real provider."""

    script: Any
    model_name: str = MODEL
    provider: str = "anthropic"
    input_tokens: int = 1000
    output_tokens: int = 0
    with_usage: bool = True

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self

    def _get_ls_params(self, stop: Any = None, **kwargs: Any) -> Any:
        params = super()._get_ls_params(stop=stop, **kwargs)
        params["ls_provider"] = self.provider
        params["ls_model_name"] = self.model_name
        return params

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None,
                  **kwargs: Any) -> ChatResult:
        reply = self.script.reply(messages)
        if self.with_usage and reply.usage_metadata is None:
            reply.usage_metadata = _usage(self.input_tokens, self.output_tokens)
        reply.response_metadata = {**reply.response_metadata, "model_name": self.model_name}
        return ChatResult(generations=[ChatGeneration(message=reply)])


class Models:
    """A model factory for GoalRunner: one Script per model role (`default`, `fast`, ...)."""

    def __init__(self, default: Script | None = None, fast: Script | None = None, **options: Any) -> None:
        self.scripts = {"default": default or Script(), "fast": fast or Script(), "writer": Script()}
        self.options = options
        self.built: list[tuple[str, str]] = []

    def __call__(self, role: str, goal_key: str) -> ScriptedModel:
        self.built.append((role, goal_key))
        return ScriptedModel(script=self.scripts[role], **self.options)

    def calls(self) -> int:
        """Requests that reached any fake provider."""
        return sum(len(script.calls) for script in self.scripts.values())


def tool_results(messages: list[BaseMessage]) -> list[ToolMessage]:
    """The tool results since the last human message."""
    out: list[ToolMessage] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            out = []
        elif isinstance(message, ToolMessage):
            out.append(message)
    return out


def last_human(messages: list[BaseMessage]) -> str:
    humans = [m for m in messages if isinstance(m, HumanMessage)]
    return str(humans[-1].content) if humans else ""


def record_in(text: str) -> dict[str, Any]:
    """The record fenced in a map agent's message."""
    match = re.search(r"<record>\n(.*?)\n</record>", text, re.S)
    assert match, text
    return json.loads(match.group(1))


# ---- toy tools ----------------------------------------------------------------------


class FakeSearch:
    """A tool_wrapper that replaces the Tavily search tool by one that never leaves the process.

    `requests` counts the calls that reached the "provider". With `fail` it
    answers the way langchain_tavily does on an error: a dict with "error".
    """

    def __init__(self, fail: bool = False) -> None:
        self.requests: list[str] = []
        self.fail = fail

    def __call__(self, tool: Any) -> Any:
        if tool.name != "tavily_search":
            return tool

        def tavily_search(query: str) -> dict[str, Any]:
            """Search the web."""
            self.requests.append(query)
            if self.fail:
                return {"error": "tavily is down"}
            return {"query": query, "results": [{"url": "https://example.com/a", "content": "a result"}]}

        return StructuredTool.from_function(func=tavily_search, name="tavily_search")


class ToyTools:
    """The toy tools as `extra_tools` of a GoalRunner, with what a test wants to observe."""

    def __init__(self) -> None:
        self.lookups: list[str] = []
        self.lookup_error: Exception | None = None
        self.lookup_reports: float | None = None  # what toy_lookup reports as its cost; None: says nothing
        self.samples: list[tuple[float, float]] = []  # (goal_runs.cost_usd, SUM(steps)) seen mid-run
        self.on_artifact: Callable[[], None] | None = None
        self.inner_model: Any = None  # the model toy_inner calls, outside any agent's guard
        self.services_seen: dict[str, Any] = {}  # the Toolbox services toy_places was built with

    def defs(self) -> dict[str, ToolDef]:
        return {
            "toy_artifact": ToolDef(build=self._artifact, effect="local"),
            "toy_lookup": ToolDef(build=self._lookup, effect="spend",
                                  cost=ToolCost(estimate=_lookup_estimate)),
            "toy_big": ToolDef(build=_big, effect="read"),
            "toy_inner": ToolDef(build=self._inner, effect="read"),
            "toy_inner_async": ToolDef(build=self._inner_async, effect="read"),
            "toy_places": ToolDef(build=self._places, effect="read"),
        }

    def _places(self, toolbox: Any) -> Any:
        self.services_seen = dict(toolbox.services)

        def toy_places(q: str) -> str:
            """Find businesses through the client the runner was given (services["treg_client"])."""
            places = toolbox.services["treg_client"].find_places(q)
            return ", ".join(place.name or "?" for place in places)

        return StructuredTool.from_function(func=toy_places, name="toy_places")

    def _inner(self, toolbox: Any) -> Any:
        def toy_inner(text: str) -> str:
            """Ask another model about a text (a model call no agent's guard wraps)."""
            return str(self.inner_model.invoke(f"Shorten: {text}").content)

        return StructuredTool.from_function(func=toy_inner, name="toy_inner")

    def _inner_async(self, toolbox: Any) -> Any:
        async def toy_inner_async(text: str) -> str:
            """The same, awaited in the agent's own task: a cancelled run cancels this call too."""
            return str((await self.inner_model.ainvoke(f"Shorten: {text}")).content)

        return StructuredTool.from_function(coroutine=toy_inner_async, name="toy_inner_async")

    def _artifact(self, toolbox: Any) -> Any:
        services = toolbox.services

        def toy_artifact(name: str, text: str) -> str:
            """Write a card file for a record and return its path."""
            if self.on_artifact is not None:
                self.on_artifact()
            # One statement, so both numbers are of the same moment: the step
            # writer is adding rows on its own thread while this tool runs.
            store: Store = services["store"]
            db = sqlite3.connect(store.path)
            try:
                self.samples.append(db.execute(
                    "SELECT r.cost_usd, (SELECT COALESCE(SUM(cost_usd), 0) FROM goal_steps "
                    "WHERE run_id = r.id) FROM goal_runs r WHERE r.id = ?", (services["run_id"],)).fetchone())
            finally:
                db.close()
            folder = Path(services["run_dir"]) / "cards"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{hashlib.sha1(name.encode('utf-8')).hexdigest()[:12]}.txt"
            path.write_text(text, encoding="utf-8")
            return path.relative_to(toolbox.root).as_posix()

        return StructuredTool.from_function(func=toy_artifact, name="toy_artifact")

    def _lookup(self, toolbox: Any) -> Any:
        def toy_lookup(query: str) -> str:
            """Look a company up in a paid directory."""
            self.lookups.append(query)
            if self.lookup_error is not None:
                raise self.lookup_error
            if self.lookup_reports is not None:
                report_cost(self.lookup_reports)
            return f"directory entry for {query}"

        return StructuredTool.from_function(func=toy_lookup, name="toy_lookup")


def _big(toolbox: Any) -> Any:
    def toy_big(topic: str) -> str:
        """Read a long page about a topic."""
        return f"{topic}: " + "lorem ipsum dolor sit amet " * 300

    return StructuredTool.from_function(func=toy_big, name="toy_big")


LOOKUP_ESTIMATE_USD = 0.05


def _lookup_estimate(args: Any) -> float:
    return LOOKUP_ESTIMATE_USD


# ---- toy goals (every callable is a module-level function, as a spec requires) -------------


class LeadInputs(BaseModel):
    count: int = Field(2, ge=1, le=50, title="How many leads")
    confirm: bool = Field(False, title="Ask before the run")


class ToyLead(BaseModel):
    company: str
    source_url: str = ""
    note: str = ""


def toy_lead_key(data: Any) -> str:
    return str(data["company"]).strip().lower()


def wants_confirmation(run_inputs: Any) -> bool:
    return bool(run_inputs.confirm)


def confirmation_payload(run_inputs: Any, selection: Any, profile: Any) -> dict[str, Any]:
    return {"leads": run_inputs.count, "selected": len(selection), "company": profile.company}


def leads_spec(**changes: Any) -> GoalSpec:
    base: dict[str, Any] = dict(
        key="toy_leads",
        title="Toy leads",
        description="Find companies.",
        inputs=LeadInputs,
        executor="agentic",
        item=ItemSpec(kind="toy_lead", model=ToyLead, key=toy_lead_key, scope="client",
                      complete_fields=("company", "source_url"), source_field="source_url",
                      source_required=True),
        done=(MinItems(n=inputs("count")), NoDuplicateKeys(against_earlier=False)),
        max_steps=30,
        budget_usd=1.0,
        budget_step_usd=0.5,
        max_rounds=2,
        tools=("search", "toy_lookup"),
        subagents=(Subagent(name="scout", description="Searches the web for candidate companies.",
                            prompt="You find candidate companies.", tools=("search",),
                            model_role="fast"),),
        approval_points=(BeforeRun(name="confirm", question="Start collecting leads?",
                                   payload=confirmation_payload, condition=wants_confirmation),),
        model_role="default",
        lead_prompt="You collect leads for the business below.",
    )
    base.update(changes)
    return GoalSpec(**base)


class CardInputs(BaseModel):
    note: str = Field("", title="A note for every card")


class ToyCard(BaseModel):
    lead: str
    text: str = ""
    file: str = ""


def toy_card_key(data: Any) -> str:
    return f"{data['lead']}/card"


def cards_spec(**changes: Any) -> GoalSpec:
    base: dict[str, Any] = dict(
        key="toy_cards",
        title="Toy cards",
        description="Write one card per lead.",
        inputs=CardInputs,
        executor="map",
        item=ItemSpec(kind="toy_card", model=ToyCard, key=toy_card_key, scope="run",
                      complete_fields=("text",), parent_field="lead", file_fields=("file",)),
        done=(ExactPerParent(n=1), FileExists(field="file")),
        max_steps=40,
        budget_usd=1.0,
        budget_step_usd=0.5,
        tools=("toy_artifact",),
        requires="toy_leads",
        select=Select(goal="toy_leads", kind="toy_lead", include_status=("new",)),
        model_role="default",
        lead_prompt="You write a short card for one company.",
        record_prompt="Write the card for this company and save it.",
    )
    base.update(changes)
    return GoalSpec(**base)


def card_script(messages: list[BaseMessage]) -> AIMessage:
    """The map agent, done right: write the artifact, save the card with its path, stop."""
    record = record_in(last_human(messages))
    results = tool_results(messages)
    company = record["data"]["company"]
    if len(results) == 0:
        return call("toy_artifact", name=record["key"], text=f"card for {company}")
    if len(results) == 1:
        return call("save_toy_card", text=f"card for {company}", file=str(results[0].content))
    return say("Saved.")


def lead_calls(*companies: str, tokens: int | None = None) -> list[AIMessage]:
    """One save_toy_lead call per company, each its own model reply."""
    return [call("save_toy_lead", tokens, company=company,
                 source_url=f"https://example.com/{index}") for index, company in enumerate(companies)]


# ---- a world to run in ---------------------------------------------------------------


# ---- toy goals that deliver ---------------------------------------------------------------


class NoteInputs(BaseModel):
    deliver: bool = Field(False, title="Send the notes after approval")


class ToyNote(BaseModel):
    lead: str
    channel: str = ""
    text: str = ""
    memo: str = ""  # an internal remark: stored, never delivered, so not part of what is approved


def toy_note_key(data: Any) -> str:
    return f"{data['lead']}/note"


def note_payload(record: Any) -> dict[str, Any]:
    return {"to": record.data["lead"], "text": record.data["text"]}


def note_dedupe(record: Any) -> str:
    return f"{record.data['channel']}:{record.data['lead']}:first-contact"


def wants_delivery(run_inputs: Any) -> bool:
    return bool(run_inputs.deliver)


def note_payload_to(record: Any, parent: Any) -> dict[str, Any]:
    """The two-argument form: the address is the lead's (the toy lead keeps it in `note`)."""
    return {"to": parent["note"], "text": record.data["text"]}


def note_dedupe_to(record: Any, parent: Any) -> str:
    return f"{record.data['channel']}:{parent['company'].lower()}:first-contact"


def addressed_notes_spec(**changes: Any) -> GoalSpec:
    """`toy_notes` whose payload and dedupe key read the lead the note was written for."""
    return notes_spec(approval_points=(Deliver(
        kind="send", channel_field="channel", payload=note_payload_to, dedupe_key=note_dedupe_to,
        condition=wants_delivery, parent_status="approved_dry_run"),), **changes)


def notes_spec(**changes: Any) -> GoalSpec:
    base: dict[str, Any] = dict(
        key="toy_notes",
        title="Toy notes",
        description="Write one note per lead and send it after approval.",
        inputs=NoteInputs,
        executor="map",
        item=ItemSpec(kind="toy_note", model=ToyNote, key=toy_note_key, scope="run",
                      complete_fields=("channel", "text"), parent_field="lead"),
        done=(ExactPerParent(n=1),),
        max_steps=40,
        budget_usd=1.0,
        budget_step_usd=0.5,
        requires="toy_leads",
        select=Select(goal="toy_leads", kind="toy_lead", include_status=("new",)),
        approval_points=(Deliver(kind="send", channel_field="channel", payload=note_payload,
                                 dedupe_key=note_dedupe, condition=wants_delivery,
                                 parent_status="approved_dry_run"),),
        model_role="default",
        lead_prompt="You write a short note to one company.",
        record_prompt="Write the note for this company and save it.",
    )
    base.update(changes)
    return GoalSpec(**base)


def notes_script(*whatsapp: str, text: Callable[[str], str] | None = None, skip: tuple[str, ...] = (),
                 tool: str = "save_toy_note") -> Callable[[list[BaseMessage]], AIMessage]:
    """The map agent of `toy_notes`: one note per lead, on WhatsApp for the companies named, else by email.

    text: the note for a company (default "Hello <company>"). skip: companies it saves
    without a text, so their record is not complete. tool: the save tool's name.
    """
    def step(messages: list[BaseMessage]) -> AIMessage:
        company = record_in(last_human(messages))["data"]["company"]
        if tool_results(messages):
            return say("Saved.")
        body = "" if company in skip else (text(company) if text else f"Hello {company}")
        return call(tool, channel="whatsapp" if company in whatsapp else "email", text=body)

    return step


class PostInputs(BaseModel):
    count: int = Field(1, ge=1, le=20, title="How many posts")


class ToyPost(BaseModel):
    title: str
    channel: str = ""
    body: str = ""


def toy_post_key(data: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "-", data["title"].lower()).strip("-")


def post_payload(record: Any) -> dict[str, Any]:
    return {"title": record.data["title"], "body": record.data["body"]}


def post_dedupe(record: Any) -> str:
    return f"{record.data['channel']}:{record.key}"


def posts_spec(**changes: Any) -> GoalSpec:
    base: dict[str, Any] = dict(
        key="toy_posts",
        title="Toy posts",
        description="Write posts and publish them after approval.",
        inputs=PostInputs,
        executor="agentic",
        item=ItemSpec(kind="toy_post", model=ToyPost, key=toy_post_key, scope="run",
                      complete_fields=("channel", "body")),
        done=(MinItems(n=inputs("count")),),
        max_steps=20,
        budget_usd=1.0,
        budget_step_usd=0.5,
        max_rounds=1,
        approval_points=(Deliver(kind="publish", channel_field="channel", payload=post_payload,
                                 dedupe_key=post_dedupe),),
        model_role="default",
        lead_prompt="You write posts for the business below.",
    )
    base.update(changes)
    return GoalSpec(**base)


# ---- the compiled graph ------------------------------------------------------------------


def closure_of(fn: Any) -> dict[str, Any]:
    return dict(zip(fn.__code__.co_freevars, (cell.cell_contents for cell in fn.__closure__), strict=True))


def agent_tools(graph: Any, lead: str = "lead") -> dict[str, list[Any]]:
    """Agent name -> the tools its model is given, for the lead and every subagent `task` can start.

    Read from the compiled graph, not from the spec: this is what the model
    is really handed, deepagents' own tools included.
    """
    task = graph.nodes["tools"].bound.tools_by_name["task"]
    agents = {lead: graph, **closure_of(task.coroutine)["subagent_graphs"]}
    return {name: list(closure_of(agent.nodes["model"].bound.afunc)["default_tools"])
            for name, agent in agents.items()}


class World:
    """A database, a clients folder and a client with a complete profile."""

    def __init__(self, tmp_path: Path, *specs: GoalSpec, answers: dict[str, str] | None = None,
                 with_profile: bool = True) -> None:
        self.tmp_path = tmp_path
        self.clients_dir = tmp_path / "clients"
        self.store = Store(tmp_path / "goals.db")
        self.tools = ToyTools()
        self.search = FakeSearch()
        self.registry = make_registry(self.tools, *(specs or (leads_spec(), cards_spec())))
        if with_profile:
            profile_module.save_profile(self.store, Workspace(CLIENT, self.clients_dir), answers or ANSWERS)

    @property
    def root(self) -> Path:
        return self.clients_dir / CLIENT

    def runner(self, models: Models, *, registry: GoalRegistry | None = None, **options: Any) -> GoalRunner:
        """A new runner object on the same database (what a restart is)."""
        return GoalRunner(self.store, registry=registry or self.registry, clients_dir=self.clients_dir,
                          model_factory=models, tool_wrapper=self.search, extra_tools=self.tools.defs(),
                          **options)


def make_registry(tools: ToyTools, *specs: GoalSpec) -> GoalRegistry:
    effects = {**toolbox_effects(), **{name: definition.effect for name, definition in tools.defs().items()}}
    registry = GoalRegistry(tool_effects=effects)
    for spec in specs:
        registry.register(spec)
    return registry
