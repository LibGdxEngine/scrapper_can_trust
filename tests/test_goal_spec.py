"""GoalSpec validation, spec_hash, the GoalRegistry and discovery, and Toolbox effects."""

import dataclasses
import importlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from pydantic import BaseModel, Field

from marketing.goals import registry as registry_module
from marketing.goals import spec as spec_module
from marketing.goals.channels import lead_key
from marketing.goals.criteria import (
    ContainsName,
    ExactPerParent,
    MinItems,
    MinLength,
    NoDuplicateKeys,
    Record,
    inputs,
)
from marketing.goals.registry import GoalRegistry, discover
from marketing.goals.spec import (
    BeforeRun,
    Deliver,
    GoalSpec,
    ItemSpec,
    Select,
    SpecError,
    Subagent,
    spec_hash,
    takes_inputs,
    takes_parent,
    takes_profile,
)
from marketing.tools import Toolbox

ROOT = Path(__file__).resolve().parent.parent

# --- toy goals (module-level functions, as every spec callable must be) ---------------


class LeadInputs(BaseModel):
    industry: str = Field(title="Industry", description="What kind of business to find")
    count: int = Field(3, ge=1, le=50, title="How many leads")


class Lead(BaseModel):
    company: str
    website: str = ""
    region: str = ""
    source_url: str = ""
    why_fit: str = ""


def toy_lead_key(data) -> str:
    return lead_key(data.get("website"), data.get("company"), data.get("region"))


class MessageInputs(BaseModel):
    channels: list[str] = Field(default_factory=lambda: ["email"], title="Channels")
    deliver: bool = Field(False, title="Deliver after approval")


class Message(BaseModel):
    lead_key: str
    channel: str
    body: str
    open_points: str = ""


def toy_message_key(data) -> str:
    return f"{data['lead_key']}/{data['channel']}"


def toy_has_no_message(record: Record, run_inputs, lookup) -> bool:
    return not lookup.children("toy_message", record.key)


def toy_wants_delivery(run_inputs) -> bool:
    return bool(run_inputs.deliver)


def toy_payload(record: Record) -> dict:
    return {"to": record.parent_key, "body": record.data["body"]}


def toy_dedupe(record: Record) -> str:
    return f"{record.parent_key}/{record.data['channel']}"


def toy_estimate(run_inputs, selection, profile) -> dict:
    return {"messages": len(selection)}


def agentic_spec(**changes) -> GoalSpec:
    spec = GoalSpec(
        key="toy_leads", title="Toy leads", description="Find toy leads.",
        inputs=LeadInputs, executor="agentic",
        item=ItemSpec(kind="toy_lead", model=Lead, key=toy_lead_key, scope="client",
                      complete_fields=("company", "why_fit"), source_field="source_url",
                      source_required=True),
        done=(MinItems(n=inputs("count")), MinLength(field="why_fit", n=30), NoDuplicateKeys()),
        tools=("search", "extract"),
        subagents=(Subagent(name="checker", description="Checks one lead", prompt="Check the lead.",
                            tools=("extract",)),),
        max_steps=40, budget_usd=1.0, budget_step_usd=0.5,
        lead_prompt="Find businesses that fit.",
    )
    return dataclasses.replace(spec, **changes) if changes else spec


def map_spec(**changes) -> GoalSpec:
    spec = GoalSpec(
        key="toy_messages", title="Toy messages", description="Write one message per lead.",
        inputs=MessageInputs, executor="map",
        requires="toy_leads",
        select=Select(goal="toy_leads", kind="toy_lead", exclude_status=("deleted", "do_not_contact"),
                      predicate=toy_has_no_message),
        item=ItemSpec(kind="toy_message", model=Message, key=toy_message_key, scope="run",
                      complete_fields=("body",), parent_field="lead_key"),
        done=(ExactPerParent(n=1, channel_field="channel", channels=inputs("channels")),
              ContainsName(field="body", name_field="parent.company")),
        max_steps=20, budget_usd=0.5, budget_step_usd=0.25,
        approval_points=(BeforeRun(name="confirm", question="Write these messages?", payload=toy_estimate),
                         Deliver(kind="send", channel_field="channel", payload=toy_payload,
                                 dedupe_key=toy_dedupe, condition=toy_wants_delivery,
                                 parent_status="approved_dry_run")),
        lead_prompt="You write one first-contact message.", record_prompt="Write the message for this lead.",
    )
    return dataclasses.replace(spec, **changes) if changes else spec


def registry_with_both() -> GoalRegistry:
    reg = GoalRegistry()
    reg.register(agentic_spec())
    reg.register(map_spec())
    return reg


# --- validation at construction ------------------------------------------------------


def test_toy_specs_are_valid_and_register():
    reg = registry_with_both()
    assert [s.key for s in reg.all()] == ["toy_leads", "toy_messages"]
    assert reg.get("toy_messages").deliver.kind == "send"
    assert [p.name for p in reg.get("toy_messages").before_run] == ["confirm"]
    assert reg.get("toy_leads").all_tools() == ("search", "extract")
    assert [s.key for s in reg.ready()] == ["toy_leads", "toy_messages"]
    with pytest.raises(KeyError, match="Unknown goal 'nope'"):
        reg.get("nope")


@pytest.mark.parametrize(("make", "changes", "message"), [
    (agentic_spec, {"key": "Toy-Leads"}, "must be lower-case ASCII"),
    (agentic_spec, {"key": "فرص"}, "must be lower-case ASCII"),
    (agentic_spec, {"executor": "parallel"}, "unknown executor 'parallel'"),
    (agentic_spec, {"status": "beta"}, "unknown status 'beta'"),
    (agentic_spec, {"done": ()}, "no done criterion"),
    (agentic_spec, {"max_steps": 0}, "max_steps must be a positive integer"),
    (agentic_spec, {"max_rounds": -1}, "max_rounds must be a positive integer"),
    (agentic_spec, {"budget_usd": 0}, "budget_usd must be a positive amount"),
    (agentic_spec, {"budget_step_usd": 0.0}, "budget_step_usd must be a positive amount"),
    (agentic_spec, {"budget_step_usd": -1}, "budget_step_usd must be a positive amount"),
    (agentic_spec, {"lead_prompt": " "}, "a ready goal needs lead_prompt"),
    (agentic_spec, {"status": "spec_only"}, "a spec_only goal needs todo"),
    (agentic_spec, {"record_prompt": "x"}, "record_prompt is for map goals"),
    (map_spec, {"select": None, "requires": None}, "a map executor needs select"),
    (map_spec, {"select": None}, "select is not set"),
    (map_spec, {"requires": "other_goal"}, "select names goal 'toy_leads' but requires is 'other_goal'"),
    (map_spec, {"record_prompt": ""}, "a ready map goal needs record_prompt"),
    (map_spec, {"subagents": (Subagent(name="s", description="d", prompt="p"),)}, "declares no subagents"),
])
def test_invalid_specs_fail_with_a_clear_message(make, changes, message):
    with pytest.raises(SpecError, match=message.replace("(", r"\(").replace(")", r"\)")):
        make(**changes)


def test_item_rules_are_validated():
    item = agentic_spec().item
    with pytest.raises(SpecError, match="unknown item scope 'global'"):
        agentic_spec(item=dataclasses.replace(item, scope="global"))
    with pytest.raises(SpecError, match="not fields of Lead"):
        agentic_spec(item=dataclasses.replace(item, complete_fields=("phone",)))
    with pytest.raises(SpecError, match="module-level function"):
        agentic_spec(item=dataclasses.replace(item, key=lambda d: d["company"]))
    with pytest.raises(SpecError, match=r"item\.source_required needs item\.source_field"):
        agentic_spec(item=dataclasses.replace(item, source_field=None))


def test_spec_only_goal_with_todo_is_valid_without_prompts():
    spec = agentic_spec(status="spec_only", todo="Needs the competitor tool.", lead_prompt="",
                        subagents=(Subagent(name="s", description="d", prompt=""),))
    reg = GoalRegistry()
    reg.register(spec)
    assert reg.ready() == []


def test_deliver_needs_a_way_to_produce_payload_and_dedupe_key():
    good = map_spec().deliver
    for changes, message in (({"payload": None}, "deliver has no payload"),
                             ({"dedupe_key": None}, "deliver has no dedupe_key"),
                             ({"channel_field": "phone"}, "deliver.channel_field 'phone' is not a field"),
                             ({"kind": "post"}, "deliver kind 'post' is unknown")):
        point = dataclasses.replace(good, **changes)
        with pytest.raises(SpecError, match=message):
            map_spec(approval_points=(point,))
    agentic_deliver = dataclasses.replace(good, channel_field="company")
    with pytest.raises(SpecError, match=r"parent_status needs item\.parent_field"):
        agentic_spec(approval_points=(agentic_deliver,))


def test_select_inputs_must_exist():
    select = dataclasses.replace(map_spec().select, run_input="plan_run")
    with pytest.raises(SpecError, match="input 'plan_run'"):
        map_spec(select=select)


# --- registry ----------------------------------------------------------------------------


def test_unknown_tool_is_refused():
    with pytest.raises(SpecError, match="Goal 'toy_leads': unknown tool 'send_email'"):
        GoalRegistry().register(agentic_spec(tools=("search", "send_email")))


def test_unknown_subagent_tool_is_refused():
    sub = Subagent(name="checker", description="d", prompt="p", tools=("browser",))
    with pytest.raises(SpecError, match="unknown tool 'browser'"):
        GoalRegistry().register(agentic_spec(subagents=(sub,)))


def test_tool_without_an_effect_is_refused():
    reg = GoalRegistry(tool_effects={"search": None, "extract": "spend"})
    with pytest.raises(SpecError, match="Goal 'toy_leads': tool 'search' has no effect"):
        reg.register(agentic_spec())
    reg = GoalRegistry(tool_effects={"search": "send", "extract": "spend"})
    with pytest.raises(SpecError, match="tool 'search' has no effect"):
        reg.register(agentic_spec())


def test_ask_human_is_refused_for_the_lead_and_for_subagents():
    with pytest.raises(SpecError, match=r"Goal 'toy_leads': tool 'ask_human' is listed by the lead; "
                                        r"goals have no ask_human.*approval point"):
        GoalRegistry().register(agentic_spec(tools=("search", "ask_human")))
    sub = Subagent(name="checker", description="d", prompt="p", tools=("extract", "ask_human"))
    with pytest.raises(SpecError, match=r"listed by subagent 'checker'.*cannot be resumed after a restart"):
        GoalRegistry().register(agentic_spec(subagents=(sub,)))
    assert "ask_human" in Toolbox.names()  # the old agents keep it; only goals are refused


def test_deleted_records_are_never_selected():
    with pytest.raises(SpecError, match="include_status names 'deleted'"):
        Select(goal="toy_leads", kind="toy_lead", include_status=("new", "deleted"))
    select = Select(goal="toy_leads", kind="toy_lead", exclude_status=("do_not_contact",))
    assert select.exclude_status == ("do_not_contact", "deleted")
    assert Select(goal="toy_leads", kind="toy_lead", exclude_status=()).exclude_status == ("deleted",)
    assert Select(goal="toy_leads", kind="toy_lead").exclude_status == ("deleted",)
    assert map_spec().select.exclude_status == ("deleted", "do_not_contact")  # unchanged when present
    # dataclasses.replace runs __post_init__ again, so a later edit cannot drop it either
    assert "deleted" in dataclasses.replace(select, exclude_status=()).exclude_status


def test_missing_upstream_is_refused():
    with pytest.raises(SpecError, match="requires goal 'toy_leads', which is not registered"):
        GoalRegistry().register(map_spec())


def test_select_kind_must_match_upstream_item():
    reg = GoalRegistry()
    reg.register(agentic_spec())
    select = dataclasses.replace(map_spec().select, kind="lead")
    with pytest.raises(SpecError, match="selects kind 'lead' but goal 'toy_leads' produces 'toy_lead'"):
        reg.register(map_spec(select=select))


def test_duplicate_keys_and_item_kinds_are_refused():
    reg = GoalRegistry()
    reg.register(agentic_spec())
    with pytest.raises(SpecError, match="registered twice"):
        reg.register(agentic_spec())
    with pytest.raises(SpecError, match="item kind 'toy_lead' is already produced by goal 'toy_leads'"):
        reg.register(agentic_spec(key="other_leads"))


def test_register_all_orders_by_dependency_and_finds_cycles():
    reg = GoalRegistry()
    reg.register_all([map_spec(), agentic_spec()])
    assert "toy_messages" in reg
    with pytest.raises(SpecError, match="cycle"):
        GoalRegistry().register_all([
            map_spec(),
            agentic_spec(requires="toy_messages",
                         select=Select(goal="toy_messages", kind="toy_message")),
        ])


def test_registries_are_independent():
    registry_with_both()
    assert "toy_leads" not in registry_module.default_registry()


# --- discovery -----------------------------------------------------------------------


DEFINITION = '''
from pydantic import BaseModel
from marketing.goals.criteria import MinItems
from marketing.goals.spec import GoalSpec, ItemSpec, Select


class Inputs(BaseModel):
    count: int = 1


class Item(BaseModel):
    name: str
    parent: str = ""


def item_key(data):
    return data["name"]


SPEC = GoalSpec(
    key="{key}", title="{key}", description="test goal", inputs=Inputs, executor="{executor}",
    item=ItemSpec(kind="{key}_item", model=Item, key=item_key, scope="run", complete_fields=("name",),
                  parent_field={parent_field}),
    done=(MinItems(n=1),), tools=("search",), max_steps=5, budget_usd=0.1, budget_step_usd=0.1,
    requires={requires}, select={select},
    lead_prompt="Do it.", record_prompt={record_prompt},
)
'''


def definition(key, executor="agentic", upstream=None, with_select=True):
    select = f'Select(goal="{upstream}", kind="{upstream}_item")' if upstream and with_select else "None"
    return textwrap.dedent(DEFINITION).format(
        key=key, executor=executor, requires=f'"{upstream}"' if upstream else "None", select=select,
        parent_field='"parent"' if executor == "map" else "None",
        record_prompt='"Per record."' if executor == "map" else '""')


@pytest.fixture
def toy_package(tmp_path, monkeypatch):
    """A temporary definitions package on sys.path; its modules are removed afterwards."""
    name = "toy_goal_definitions"
    package = tmp_path / name
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield name, package
    for module in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
        del sys.modules[module]


def test_discovery_finds_definition_files_and_one_new_file_adds_a_goal(toy_package):
    name, package = toy_package
    (package / "alpha.py").write_text(definition("alpha"), encoding="utf-8")
    (package / "_helpers.py").write_text("X = 1\n", encoding="utf-8")
    assert [s.key for s in discover(name).all()] == ["alpha"]

    # A new goal that depends on the first: one new file, nothing else changes.
    (package / "aaa_beta.py").write_text(definition("beta", "map", upstream="alpha"), encoding="utf-8")
    importlib.invalidate_caches()
    reg = discover(name)
    assert [s.key for s in reg.all()] == ["alpha", "beta"]
    assert reg.get("beta").select.kind == "alpha_item"


def test_a_broken_definition_fails_at_import_with_a_clear_message(toy_package):
    name, package = toy_package
    (package / "alpha.py").write_text(definition("alpha"), encoding="utf-8")
    (package / "broken.py").write_text(definition("broken", "map"), encoding="utf-8")
    with pytest.raises(SpecError, match="Goal 'broken': a map executor needs select"):
        discover(name)


def test_discovery_refuses_a_module_without_spec(toy_package):
    name, package = toy_package
    (package / "empty.py").write_text("X = 1\n", encoding="utf-8")
    with pytest.raises(SpecError, match="neither SPEC nor SPECS"):
        discover(name)


def test_discovery_checks_upstreams_across_files(toy_package):
    name, package = toy_package
    (package / "beta.py").write_text(definition("beta", "map", upstream="alpha"), encoding="utf-8")
    with pytest.raises(SpecError, match="requires goal 'alpha', which is not registered"):
        discover(name)


def test_default_registry_discovers_the_definitions_folder(tmp_path, monkeypatch):
    import marketing.goals.definitions as definitions

    extra = tmp_path / "defs"
    extra.mkdir()
    (extra / "toy_default.py").write_text(definition("toy_default"), encoding="utf-8")
    monkeypatch.setattr(definitions, "__path__", [*definitions.__path__, str(extra)])
    monkeypatch.setattr(registry_module, "_default", None)
    try:
        assert registry_module.get("toy_default").title == "toy_default"
        assert "toy_default" in [s.key for s in registry_module.all_goals()]
        assert registry_module.default_registry() is registry_module.default_registry()
    finally:
        sys.modules.pop("marketing.goals.definitions.toy_default", None)


def test_the_real_definitions_validate():
    reg = discover()
    for spec in reg.all():
        assert reg.get(spec.key) is spec


# --- spec_hash ---------------------------------------------------------------------------


def test_spec_hash_changes_with_what_affects_a_run():
    base = spec_hash(agentic_spec())
    assert spec_hash(agentic_spec()) == base
    assert spec_hash(agentic_spec(max_steps=41)) != base
    assert spec_hash(agentic_spec(budget_step_usd=0.75)) != base
    assert spec_hash(agentic_spec(lead_prompt="Find other businesses.")) != base
    assert spec_hash(agentic_spec(tools=("search",))) != base
    assert spec_hash(agentic_spec(done=(MinItems(n=inputs("count")), MinLength(field="why_fit", n=40),
                                        NoDuplicateKeys()))) != base
    sub = Subagent(name="checker", description="Checks one lead", prompt="Check it twice.",
                   tools=("extract",))
    assert spec_hash(agentic_spec(subagents=(sub,))) != base
    # shown to people only
    assert spec_hash(agentic_spec(title="Renamed", description="New words")) == base


def test_spec_hash_changes_with_the_item_schema():
    class LeadV2(Lead):
        phone: str = ""

    item = dataclasses.replace(agentic_spec().item, model=LeadV2)
    assert spec_hash(agentic_spec(item=item)) != spec_hash(agentic_spec())


def test_spec_hash_is_stable_across_processes():
    script = ("import test_goal_spec as t; "
              "print(t.spec_hash(t.agentic_spec())); print(t.spec_hash(t.map_spec()))")
    outputs = []
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed,
               "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "tests")])}
        done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env,
                              cwd=str(ROOT), timeout=120, check=True)
        outputs.append(done.stdout.split())
    assert outputs[0] == outputs[1]
    assert outputs[0] == [spec_hash(agentic_spec()), spec_hash(map_spec())]


KEY_RULE = '''
def same_name_key(data):
    return {body}
'''


def test_spec_hash_changes_when_a_function_body_changes(tmp_path, monkeypatch):
    """Two modules define a key rule with the same name and module path but a
    different body (an edited definition file between two processes)."""
    keys = []
    for folder, body in (("v1", 'data["company"]'), ("v2", 'data["company"].lower()')):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "toy_key_rule.py").write_text(textwrap.dedent(KEY_RULE).format(body=body),
                                                           encoding="utf-8", newline="\r\n" if folder == "v1"
                                                           else "\n")
        monkeypatch.syspath_prepend(str(tmp_path / folder))
        sys.modules.pop("toy_key_rule", None)
        importlib.invalidate_caches()
        keys.append(importlib.import_module("toy_key_rule").same_name_key)
        monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(tmp_path / folder)])
    sys.modules.pop("toy_key_rule", None)
    assert keys[0].__module__ == keys[1].__module__ and keys[0].__qualname__ == keys[1].__qualname__
    hashes = [spec_hash(agentic_spec(item=dataclasses.replace(agentic_spec().item, key=k))) for k in keys]
    assert hashes[0] != hashes[1]
    # the same body hashes the same, whatever the line ends of the file (v1 was written with CRLF)
    (tmp_path / "v3").mkdir()
    (tmp_path / "v3" / "toy_key_rule.py").write_text(textwrap.dedent(KEY_RULE).format(body='data["company"]'),
                                                     encoding="utf-8", newline="\n")
    monkeypatch.syspath_prepend(str(tmp_path / "v3"))
    importlib.invalidate_caches()
    same = importlib.import_module("toy_key_rule").same_name_key
    sys.modules.pop("toy_key_rule", None)
    assert spec_hash(agentic_spec(item=dataclasses.replace(agentic_spec().item, key=same))) == hashes[0]


# --- Toolbox effects ---------------------------------------------------------------------


def test_every_toolbox_tool_has_an_effect_and_none_sends():
    names = Toolbox.names()
    assert names == set(Toolbox.EFFECTS)
    assert set(Toolbox.EFFECT_VALUES) == {"read", "local", "spend"}
    for name in names:
        assert Toolbox.effect(name) in Toolbox.EFFECT_VALUES
    assert Toolbox.effect("search") == "spend" and Toolbox.effect("extract") == "spend"
    assert Toolbox.effect("read_spreadsheet") == "read"
    with pytest.raises(KeyError):
        Toolbox.effect("send_email")


def test_a_toolbox_tool_without_an_effect_cannot_be_built(tmp_path, monkeypatch):
    monkeypatch.setattr(Toolbox, "EFFECTS", {k: v for k, v in Toolbox.EFFECTS.items() if k != "search"})
    with pytest.raises(RuntimeError, match="search"):
        Toolbox(tmp_path)


# ---- Deliver functions that read the parent --------------------------------------------------


def toy_payload_to(record: Record, parent) -> dict:
    return {"to": parent["company"], "body": record.data["body"]}


def toy_dedupe_to(record: Record, parent) -> str:
    return f"{parent['company']}/{record.data['channel']}"


def toy_payload_three(record: Record, parent, extra) -> dict:
    return {}


def toy_payload_none() -> dict:
    return {}


def toy_payload_any(*records) -> dict:
    return {}


def test_deliver_functions_take_the_record_or_the_record_and_its_parent():
    good = map_spec().deliver
    assert not takes_parent(toy_payload) and not takes_parent(toy_dedupe)
    assert takes_parent(toy_payload_to) and takes_parent(toy_dedupe_to)
    # The two forms can be mixed: each function is read on its own.
    mixed = map_spec(approval_points=(dataclasses.replace(good, payload=toy_payload_to),))
    both = map_spec(approval_points=(dataclasses.replace(good, payload=toy_payload_to,
                                                         dedupe_key=toy_dedupe_to),))
    for name, fn in (("payload", toy_payload_three), ("payload", toy_payload_none),
                     ("dedupe_key", toy_payload_any)):
        with pytest.raises(SpecError, match=rf"deliver\.{name} must take \(record\) or \(record, parent\)"):
            map_spec(approval_points=(dataclasses.replace(good, **{name: fn}),))

    # The form is read from the function, so nothing but the function is in the hash: a goal with
    # one-argument functions hashes as before the second form existed.
    assert set(spec_module._canonical(good)) == {"__type__", "kind", "channel_field", "payload",
                                                 "dedupe_key", "condition", "parent_status"}
    plain = map_spec(approval_points=(good,))
    assert len({spec_hash(plain), spec_hash(mixed), spec_hash(both)}) == 3
    assert spec_hash(plain) == spec_hash(map_spec(approval_points=(dataclasses.replace(good),)))


# ---- a preflight that reads the inputs, a file switch, a skip rule ---------------------------


def toy_preflight() -> str:
    return ""


def toy_preflight_for(run_inputs) -> str:
    return "" if run_inputs.count < 40 else "TOY_BULK is not set."


def toy_preflight_two(run_inputs, business) -> str:
    return ""


def toy_preflight_three(run_inputs, business, more) -> str:
    return ""


def test_preflight_takes_nothing_the_inputs_or_the_profile_and_only_the_function_is_hashed():
    assert not takes_inputs(toy_preflight) and takes_inputs(toy_preflight_for)
    assert takes_profile(toy_preflight_two) and not takes_inputs(toy_preflight_two)
    assert not any(takes_profile(fn) for fn in (toy_preflight, toy_preflight_for))
    plain, reading = agentic_spec(preflight=toy_preflight), agentic_spec(preflight=toy_preflight_for)
    comparing = agentic_spec(preflight=toy_preflight_two)
    for bad in (toy_preflight_three, toy_payload_any):
        with pytest.raises(SpecError, match=r"nothing, \(inputs\) or \(inputs, profile\)"):
            agentic_spec(preflight=bad)
    # The form is read from the function: the spec has no field for it, so a
    # zero-argument preflight hashes as it did, and no preflight as before the field existed.
    assert "preflight" not in spec_module._canonical(agentic_spec())
    assert spec_module._canonical(plain)["preflight"] == spec_module._canonical(toy_preflight)
    assert len({spec_hash(agentic_spec()), spec_hash(plain), spec_hash(reading), spec_hash(comparing)}) == 4


class PictureMessage(Message):
    picture: str = ""


def picture_item(**changes) -> ItemSpec:
    return dataclasses.replace(
        ItemSpec(kind="toy_message", model=PictureMessage, key=toy_message_key, scope="run",
                 complete_fields=("body",), parent_field="lead_key", file_fields=("picture",)), **changes)


def test_file_fields_switch_names_a_boolean_input_and_is_hashed_only_when_set():
    always = map_spec(item=picture_item())
    switched = map_spec(item=picture_item(file_fields_enabled_by="deliver"))
    assert "file_fields_enabled_by" not in spec_module._canonical(always.item)
    assert spec_module._canonical(switched.item)["file_fields_enabled_by"] == "deliver"
    assert spec_hash(always) != spec_hash(switched)

    for name in ("pictures", "channels"):  # not an input; an input that is not a boolean
        with pytest.raises(SpecError, match=f"file_fields_enabled_by names '{name}', which is not a boolean"):
            map_spec(item=picture_item(file_fields_enabled_by=name))
    with pytest.raises(SpecError, match="file_fields_enabled_by is set but item\\.file_fields is empty"):
        map_spec(item=picture_item(file_fields=(), file_fields_enabled_by="deliver"))


def toy_skip(record: Record, run_inputs) -> str:
    return "" if record.data.get("website") else "no_channel"


def toy_skip_other(record: Record, run_inputs) -> str:
    return "" if record.data.get("region") else "no_channel"


def toy_skip_one(record: Record) -> str:
    return ""


def test_select_skip_is_a_map_goals_two_argument_function_hashed_only_when_set():
    select = map_spec().select
    plain = map_spec()
    skipping = map_spec(select=dataclasses.replace(select, skip=toy_skip))
    other = map_spec(select=dataclasses.replace(select, skip=toy_skip_other))
    assert "skip" not in spec_module._canonical(select)  # a goal without one hashes as before
    assert len({spec_hash(plain), spec_hash(skipping), spec_hash(other)}) == 3

    with pytest.raises(SpecError, match=r"select.skip must take \(record, inputs\)"):
        map_spec(select=dataclasses.replace(select, skip=toy_skip_one))
    with pytest.raises(SpecError, match=r"select\.skip must be a module-level function"):
        map_spec(select=dataclasses.replace(select, skip=lambda record, run_inputs: ""))
    with pytest.raises(SpecError, match=r"select\.skip is for map goals"):
        map_spec(executor="agentic", record_prompt="", approval_points=(),
                 item=dataclasses.replace(map_spec().item, parent_field=None),
                 done=(MinItems(n=1),), select=dataclasses.replace(select, skip=toy_skip))
