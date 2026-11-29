"""Offline tests of the content case checks and the case runner's listing."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import checks_content
from checks_content import run_checks, words_to_avoid

TESTS = Path(__file__).resolve().parent
CASE = {"name": "t", "fixture": "coffee-germany",
        "expect": {"pieces": 1, "language": "en", "min_open_points": 1}}

DRAFT = """# Launch email
- Piece: launch-email | Channel: email | Format: email | Language: en
- Audience: waiting list | Call to action: start the subscription
- Status: needs input

## Content
Your beans are roasted this week and are at the door a few days later. The roast
date is on every bag, and you can pause the plan at any time. Start with the
size that fits your machine and change it when you like. [NEEDS INPUT: launch date]

## Notes
- Sources: brand.md
- Open points: [NEEDS INPUT: launch date] -> the client sets the date.
- Editor's changes: shorter opening.
"""

GERMAN = """Deine Bohnen werden diese Woche geröstet und sind ein paar Tage später bei dir.
Das Röstdatum steht auf jeder Tüte, und du kannst das Abo nicht nur pausieren,
sondern mit einem Klick ändern. Die Größe ist die, die für deine Maschine passt.
"""

EVENTS = [
    {"type": "tool_start", "name": "ask_human", "inputs": {"question": "?"}},
    {"type": "tool_start", "name": "task", "inputs": {"subagent_type": "writer"}},
    {"type": "tool_start", "name": "task", "inputs": {"subagent_type": "editor"}},
    {"type": "tool_end", "name": "task", "output": "/content/drafts/launch-email.md ready"},
]


@pytest.fixture
def folder(tmp_path):
    """A case folder as a good run leaves it."""
    shutil.copytree(TESTS / "fixtures" / "coffee-germany", tmp_path, dirs_exist_ok=True)
    content = tmp_path / "content"
    (content / "drafts").mkdir(parents=True)
    (content / "request.md").write_text("# Request\n- Goal: launch\n", encoding="utf-8")
    (content / "plan.md").write_text(
        "| # | Slug | Channel | Status |\n|---|---|---|---|\n| 1 | launch-email | email | ready |\n",
        encoding="utf-8")
    (content / "drafts" / "launch-email.md").write_text(DRAFT, encoding="utf-8")
    (tmp_path / "large_tool_results").mkdir()
    (tmp_path / "log.txt").write_text("log", encoding="utf-8")
    return tmp_path


def by_name(results):
    return {name: (status, detail) for name, status, detail in results}


def fails(results):
    return {name for name, status, _ in results if status == "FAIL"}


def test_good_run_passes(folder):
    results = run_checks(CASE, folder, EVENTS)
    assert fails(results) == set(), results
    assert not [r for r in results if r[1] == "WARN"], results


def test_missing_section_fails(folder):
    draft = folder / "content" / "drafts" / "launch-email.md"
    draft.write_text(DRAFT.replace("## Notes", "## Remarks"), encoding="utf-8")
    status, detail = by_name(run_checks(CASE, folder, EVENTS))["draft shape"]
    assert status == "FAIL" and "Notes" in detail


def test_wrong_language_fails(folder):
    draft = folder / "content" / "drafts" / "launch-email.md"
    text = DRAFT.split("## Content")[0] + "## Content\n" + GERMAN + "\n## Notes\n- x\n"
    draft.write_text(text, encoding="utf-8")
    status, detail = by_name(run_checks(CASE, folder, EVENTS))["language = en"]
    assert status == "FAIL" and "looks de" in detail


def test_changed_fixture_file_fails(folder):
    (folder / "research" / "brief.md").write_text("overwritten", encoding="utf-8")
    status, detail = by_name(run_checks(CASE, folder, EVENTS))["fixture files unchanged"]
    assert status == "FAIL" and "research/brief.md" in detail


def test_new_top_level_file_fails(folder):
    (folder / "notes.md").write_text("x", encoding="utf-8")
    status, detail = by_name(run_checks(CASE, folder, EVENTS))["wrote only to content/"]
    assert status == "FAIL" and "notes.md" in detail


def test_too_few_drafts_and_plan_rows_fail(folder):
    case = {**CASE, "expect": {**CASE["expect"], "pieces": 2}}
    assert {">= 2 drafts", "plan.md has >= 2 rows"} <= fails(run_checks(case, folder, EVENTS))


def test_delegation_and_asking(folder):
    case = {**CASE, "expect": {**CASE["expect"], "ask_first": True}}
    events = [EVENTS[1], EVENTS[0]]  # asked only after the first task; no editor
    results = by_name(run_checks(case, folder, events))
    assert results["asked before delegating"][0] == "FAIL"
    assert results["editor delegated to"][0] == "FAIL"
    assert results["editor ran once per draft"][0] == "WARN"


def test_words_to_avoid_and_limits_warn(folder):
    draft = folder / "content" / "drafts" / "launch-email.md"
    draft.write_text(DRAFT.replace("Your beans", "Your premium beans"), encoding="utf-8")
    events = EVENTS + [{"type": "tool_end", "name": "task",
                        "output": "Model call limits exceeded: thread limit (3/3)"}]
    results = by_name(run_checks(CASE, folder, events))
    assert results["no words to avoid"][0] == "WARN"
    assert results["no tool limits hit"][0] == "WARN"
    assert fails(run_checks(CASE, folder, events)) == set()


def test_fixture_brand_has_words_to_avoid():
    brand = (TESTS / "fixtures" / "coffee-germany" / "brand.md").read_text(encoding="utf-8")
    assert len(words_to_avoid(brand)) >= 2
    assert checks_content.FIXTURES_DIR == TESTS / "fixtures"


def test_run_cases_lists_both_agents_cases():
    def listing(*extra):
        return subprocess.run([sys.executable, str(TESTS / "run_cases.py"), "--list", *extra],
                              capture_output=True, text=True, check=True).stdout.split()

    assert listing("--agent", "content") == ["coffee-de-instagram-and-blog", "coffee-en-email",
                                             "no-brand-no-research"]
    research = listing()
    assert len(research) == 12 and "coffee-germany-exploring" in research


def test_content_cases_are_complete():
    import run_cases
    for case in run_cases.load_cases("content"):
        assert case["question"] and case["intake_answers"] and case["expect"]["pieces"]
        if case.get("fixture"):
            assert (TESTS / "fixtures" / case["fixture"] / "research" / "brief.md").is_file()


ARTICLE = """# Why fresh beans
- Status: ready

## Content
Fresh beans taste better, and the roast date is on every bag.

## Why the roast date matters
Ein paar Tage nach dem Rösten ist der Kaffee am besten, und die Bohnen werden
für dich geröstet. Das ist nicht nur besser, sondern auch frischer, und du
kannst es mit einem Klick ändern. Die Größe ist die, die für deine Maschine passt.

## Notes
- Sources: brand.md
"""


def test_content_body_runs_to_the_last_notes_heading():
    body, notes = checks_content.draft_parts(ARTICLE + "\n## Notes\n- second\n")
    assert "## Why the roast date matters" in body and "Rösten" in body
    assert "- Sources: brand.md" in body  # the first "## Notes" is still inside Content
    assert notes.strip() == "- second"
    assert checks_content.draft_parts("## Content\nx\n") == ("\nx\n", None)
    assert checks_content.draft_parts("## Notes\nx\n## Content\ny\n")[1] is None


def test_inner_headings_are_checked_for_language(folder):
    draft = folder / "content" / "drafts" / "launch-email.md"
    draft.write_text(ARTICLE, encoding="utf-8")
    status, detail = by_name(run_checks(CASE, folder, EVENTS))["language = en"]
    assert status == "FAIL" and "looks de" in detail  # the German is under an inner heading


def test_empty_content_fails_language(folder):
    draft = folder / "content" / "drafts" / "launch-email.md"
    draft.write_text("- Status: ready\n\n## Content\n  [NEEDS INPUT: all of it]\n\n## Notes\n- x\n",
                     encoding="utf-8")
    status, detail = by_name(run_checks(CASE, folder, EVENTS))["language = en"]
    assert status == "FAIL" and "empty Content" in detail


@pytest.mark.parametrize("rel", ["research/new.md", ".hidden.md", ".cache/x.md",
                                 "research/.notes.md", "brand.md.bak"])
def test_any_new_file_outside_content_fails(folder, rel):
    (folder / rel).parent.mkdir(parents=True, exist_ok=True)
    (folder / rel).write_text("x", encoding="utf-8")
    (folder / "content" / ".ok.md").write_text("x", encoding="utf-8")  # inside content/: fine
    (folder / "large_tool_results" / "c1").write_text("x", encoding="utf-8")
    status, detail = by_name(run_checks(CASE, folder, EVENTS))["wrote only to content/"]
    assert status == "FAIL" and detail == f"new: {rel}"


def test_open_points_in_notes_do_not_count(folder):
    draft = folder / "content" / "drafts" / "launch-email.md"
    case = {**CASE, "expect": {**CASE["expect"], "min_open_points": 2}}
    status, detail = by_name(run_checks(case, folder, EVENTS))[">= 2 open points"]
    assert status == "FAIL" and detail == "found 1"  # DRAFT repeats its one point under Notes
    draft.write_text(DRAFT.replace("at any time.", "at any time. [ASSUMPTION] weekly"),
                     encoding="utf-8")
    assert by_name(run_checks(case, folder, EVENTS))[">= 2 open points"][0] == "PASS"


def test_browser_flag_depends_on_capability_only(monkeypatch):
    import run_cases
    from marketing.agents.content import config as content_config
    from marketing.agents.market_research import config as research_config

    monkeypatch.setattr(research_config, "USE_BROWSER", False)  # as with RESEARCH_BROWSER=0
    assert run_cases.browser_choice(True, research_config) == (True, "")
    assert run_cases.browser_choice(False, research_config) == (False, "")
    use, note = run_cases.browser_choice(True, content_config)
    assert use is False and "ignored" in note and "\n" not in note
    assert run_cases.browser_choice(False, content_config) == (False, "")
    assert (research_config.HAS_BROWSER, content_config.HAS_BROWSER) == (True, False)
