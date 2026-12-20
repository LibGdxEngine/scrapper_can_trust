"""M14: the spec-only goals are complete definitions that cannot be started.

The tests are parametrised over the default registry, so a spec-only goal added
later is covered without a new test.
"""

import re
from pathlib import Path
from typing import Any

import pytest

from goal_toys import ANSWERS
from marketing.core import profile as profile_module
from marketing.core.store import Store
from marketing.core.workspace import Workspace
from marketing.goals.items import StartRefused
from marketing.goals.registry import all_goals, default_registry, ready_goals, toolbox_effects
from marketing.goals.runner import GoalRunner
from marketing.goals.spec import GoalSpec, spec_hash

CLIENT = "acme"
SPEC_ONLY = [spec for spec in all_goals() if spec.status == "spec_only"]
KEYS = [spec.key for spec in SPEC_ONLY]

# Valid inputs for each goal, so the start is refused for the status and not for a bad form.
# A goal added later without an entry here is still tried with {}.
INPUTS: dict[str, dict[str, Any]] = {
    "market_research_report": {},
    "competitor_watch": {"competitors": ["Rival Roasters"]},
    "ad_campaign": {"platforms": ["meta"]},
    "seo_article_series": {},
    "landing_page_copy": {},
    "email_newsletter": {"first_send_date": "2099-03-04"},
    "review_replies": {"reviews_file": "assets/reviews.csv"},
    "promo_video": {},
    "monthly_performance_report": {"month": "2020-01", "data_file": "assets/numbers.csv"},
}

PLACEHOLDER_TEXT = re.compile(r"\bTBD\b|\bTODO:?\s*$|lorem ipsum|\bFIXME\b|\bXXX\b|to be decided", re.I)

PROPOSED = {"market_research_report", "competitor_watch", "ad_campaign", "seo_article_series",
            "landing_page_copy", "email_newsletter", "review_replies", "promo_video",
            "monthly_performance_report"}


def by_key(key: str) -> GoalSpec:
    return default_registry().get(key)


def test_the_expected_goals_are_registered_as_spec_only():
    assert set(KEYS) == PROPOSED
    assert len(KEYS) == len(set(KEYS))


@pytest.mark.parametrize("key", KEYS)
def test_a_spec_only_goal_is_complete(key):
    spec = by_key(key)
    assert spec.status == "spec_only"
    assert spec.title.strip() and spec.description.strip()
    assert spec.todo.strip()
    assert spec.lead_prompt.strip(), "a one-paragraph statement of the agent's job"
    assert spec.done, "done criteria in code"
    assert spec.item.complete_fields


@pytest.mark.parametrize("key", KEYS)
def test_the_inputs_model_builds_the_web_form_with_a_title_and_description_on_every_field(key):
    spec = by_key(key)
    schema = spec.inputs.model_json_schema()
    assert schema["properties"], "a goal with no input has no form"
    for name, field in spec.inputs.model_fields.items():
        assert field.title and field.title.strip(), f"{key}.{name} has no title"
        assert field.description and field.description.strip(), f"{key}.{name} has no description"
        assert "title" in schema["properties"][name] and "description" in schema["properties"][name]
    spec.item.model.model_json_schema()


@pytest.mark.parametrize("key", KEYS)
def test_the_fixture_inputs_are_valid_for_the_form(key):
    spec = by_key(key)
    spec.inputs.model_validate(INPUTS.get(key, {}))


def test_keys_and_item_kinds_are_unique_across_all_goals():
    goals = all_goals()
    assert len({g.key for g in goals}) == len(goals)
    assert len({g.item.kind for g in goals}) == len(goals)


@pytest.mark.parametrize("key", KEYS)
def test_the_tools_exist_and_have_an_effect(key):
    effects = toolbox_effects()
    for tool in by_key(key).all_tools():
        assert effects.get(tool) in {"read", "local", "spend"}, f"{key} lists {tool!r}"
        assert tool != "ask_human"


@pytest.mark.parametrize("key", KEYS)
def test_an_upstream_goal_is_a_ready_goal_that_exists(key):
    spec = by_key(key)
    if spec.requires is not None:
        upstream = by_key(spec.requires)
        assert upstream.status == "ready", "a spec-only goal may not build on another unfinished goal"
        assert spec.select is not None and spec.select.kind == upstream.item.kind


def test_the_ready_list_has_none_of_them_and_the_all_list_has_every_goal():
    ready = {g.key for g in ready_goals()}
    assert ready.isdisjoint(KEYS)
    assert {"find_leads", "content_plan"} <= ready
    everything = {g.key for g in all_goals()}
    assert set(KEYS) | {"find_leads", "content_plan"} <= everything


def test_the_web_can_list_coming_soon_goals_from_the_registry():
    """The page calls all_goals() and keeps status == "spec_only"; the card text is on the spec."""
    coming_soon = [g for g in all_goals() if g.status == "spec_only"]
    assert {g.key for g in coming_soon} == PROPOSED
    assert all(g.title and g.description and g.todo for g in coming_soon)


@pytest.mark.parametrize("key", KEYS)
def test_the_spec_hash_is_stable(key):
    spec = by_key(key)
    assert spec_hash(spec) == spec_hash(spec)
    assert len(spec_hash(spec)) == 64


@pytest.mark.parametrize("key", KEYS)
def test_no_placeholder_text_in_the_todo_or_the_description(key):
    spec = by_key(key)
    for name, text in (("todo", spec.todo), ("description", spec.description), ("title", spec.title),
                       ("lead_prompt", spec.lead_prompt)):
        assert not PLACEHOLDER_TEXT.search(text), f"{key}.{name} holds a placeholder"
    assert len(spec.todo) > 200, "a todo is a work ticket, not a word"


def test_the_placeholder_check_catches_what_it_is_for():
    for text in ("TBD", "do it TODO:", "Lorem ipsum dolor", "to be decided"):
        assert PLACEHOLDER_TEXT.search(text), text


def never_a_model(*_args: object, **_kwargs: object) -> Any:
    raise AssertionError("a spec-only goal must not build a model")


class FailingProvider:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a spec-only goal must not call a provider ({name})")


@pytest.mark.parametrize("key", KEYS)
def test_starting_a_spec_only_goal_is_refused_and_nothing_is_created_or_called(tmp_path: Path, key):
    clients = tmp_path / "clients"
    store = Store(tmp_path / "goals.db")
    profile_module.save_profile(store, Workspace(CLIENT, clients), ANSWERS)
    runner = GoalRunner(store, clients_dir=clients, model_factory=never_a_model,
                        tool_wrapper=never_a_model, image_provider=FailingProvider())
    spec = by_key(key)

    with pytest.raises(StartRefused) as refused:
        runner.start(CLIENT, key, INPUTS.get(key, {}))

    message = str(refused.value)
    assert "not implemented yet" in message
    assert spec.title in message
    assert store.list_runs() == []
    # The same refusal for a form the goal would reject: the status is checked first.
    with pytest.raises(StartRefused, match="not implemented yet"):
        runner.start(CLIENT, key, {"nonsense": 1})
    assert store.list_runs() == []


def test_the_ready_goals_are_not_refused_for_their_status(tmp_path: Path):
    """The refusal is about status: a ready goal gets past it (and here stops at its own inputs)."""
    clients = tmp_path / "clients"
    store = Store(tmp_path / "goals.db")
    profile_module.save_profile(store, Workspace(CLIENT, clients), ANSWERS)
    runner = GoalRunner(store, clients_dir=clients, model_factory=never_a_model)
    with pytest.raises(StartRefused) as refused:
        runner.start(CLIENT, "find_leads", {})
    assert "not implemented yet" not in str(refused.value)
