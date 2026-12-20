"""tests/cases/goals.yaml stays true: offline, no model, no provider.

The file holds live cases for the five ready goals that tests/run_cases.py does
not run. These tests check what code can: each case names a ready goal, its
inputs validate against that goal's inputs model, its intake answers give a
complete business profile, `after` names the goal the case's goal requires, and
`budget_usd` is the spec's. A month typed into the YAML must not make them fail
next year, so a month that has ended is moved to the next one before it is
validated (the YAML header tells the person running a case to do the same).
"""

import datetime as dt
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
import yaml

from marketing.core.profile import missing_fields, profile_from_answers
from marketing.goals import registry

TESTS = Path(__file__).resolve().parent
CASES_FILE = TESTS / "cases" / "goals.yaml"
DOC: dict[str, Any] = yaml.safe_load(CASES_FILE.read_text(encoding="utf-8"))
CASES: list[dict[str, Any]] = DOC["cases"]
BY_NAME = {case["name"]: case for case in CASES}
CASE_IDS = [case["name"] for case in CASES]
READY = {spec.key for spec in registry.ready_goals()}


def _current_inputs(case: dict[str, Any]) -> dict[str, Any]:
    """The case's inputs, with a month that has ended moved to the next month."""
    inputs = dict(case["inputs"])
    month = inputs.get("month")
    if month:
        today = dt.date.today()
        year, number = (int(part) for part in str(month).split("-"))
        if (year, number) < (today.year, today.month):
            year, number = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        inputs["month"] = f"{year:04d}-{number:02d}"
    return inputs


def test_file_has_between_ten_and_fourteen_cases() -> None:
    assert 10 <= len(CASES) <= 14


def test_names_are_unique() -> None:
    assert [n for n, count in Counter(CASE_IDS).items() if count > 1] == []


def test_every_ready_goal_has_at_least_two_cases() -> None:
    counts = Counter(case["goal"] for case in CASES)
    assert {key: counts[key] for key in READY if counts[key] < 2} == {}


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_case_names_a_ready_goal_and_has_every_field(case: dict[str, Any]) -> None:
    assert case["goal"] in READY
    for field in ("profile", "inputs", "expect", "budget_usd"):
        assert case.get(field), f"{case['name']} has no {field}"
    assert case["expect"].get("check_by_hand"), "a human needs to be told what to read"


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_inputs_validate_against_the_goals_inputs_model(case: dict[str, Any]) -> None:
    spec = registry.get(case["goal"])
    spec.inputs.model_validate(_current_inputs(case))


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_profile_answers_give_a_complete_profile(case: dict[str, Any]) -> None:
    profile = profile_from_answers(case["profile"])
    assert missing_fields(profile) == []


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_budget_is_the_specs(case: dict[str, Any]) -> None:
    assert case["budget_usd"] == registry.get(case["goal"]).budget_usd


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_after_is_an_earlier_case_of_the_required_goal(case: dict[str, Any]) -> None:
    spec = registry.get(case["goal"])
    position = CASE_IDS.index(case["name"])
    for earlier in [case["after"]] if case.get("after") else []:
        assert earlier in CASE_IDS[:position], f"{earlier} must be listed before {case['name']}"
        assert BY_NAME[earlier]["goal"] == spec.requires
        assert BY_NAME[earlier]["profile"] == case["profile"], "a chain runs in one client"
    if spec.requires:
        assert case.get("after"), f"{case['name']} needs an `after`: {spec.key} requires {spec.requires}"
    else:
        assert "after" not in case
    for earlier in case.get("also_first", []):
        assert earlier in CASE_IDS[:position]


def test_the_two_languages_and_the_branches_the_task_names_are_covered() -> None:
    languages = {profile_from_answers(case["profile"]).language for case in CASES}
    assert languages == {"en", "ar"}
    by_goal = {key: [c for c in CASES if c["goal"] == key] for key in READY}
    assert {c["inputs"]["deliver"] for c in by_goal["first_contact"]} == {True, False}
    assert {c["inputs"]["steps"] for c in by_goal["follow_up"]} >= {2, 3}
    assert any(len(c["inputs"]["channels"]) == 2 for c in by_goal["content_plan"])
    assert {c["inputs"]["images"] for c in by_goal["post_copy"]} == {True, False}
    assert any(c["inputs"]["images"] and "IMAGE_PROVIDER" in c.get("needs", "") for c in by_goal["post_copy"])


def test_the_file_does_not_say_it_was_run() -> None:
    header = CASES_FILE.read_text(encoding="utf-8").split("\nprofiles:")[0]
    assert "NOT RUN BY tests/run_cases.py" in header and "NEVER RUN" in header


def test_run_cases_discovery_is_unaffected_by_the_new_file() -> None:
    sys.path.insert(0, str(TESTS))
    try:
        import run_cases
    finally:
        sys.path.remove(str(TESTS))
    assert "goals" not in run_cases.CHECKS
    assert (run_cases.CASES_DIR / "goals.yaml").is_file()
    for agent in sorted(run_cases.CHECKS):
        cases = run_cases.load_cases(agent)
        assert cases and all(isinstance(c["name"], str) for c in cases)
        assert not {c["name"] for c in cases} & set(CASE_IDS)
    assert sorted(run_cases.CHECKS) == ["ads", "content", "research"]
