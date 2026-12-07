"""Offline tests for the client intake (marketing/core/intake.py, run.py --intake)."""

import re
from pathlib import Path

import pytest

import run
from marketing.agents.market_research.prompts import MAIN_PROMPT
from marketing.core import intake
from marketing.core.workspace import Workspace, read_brand

TEMPLATE = Path(intake.__file__).resolve().parent.parent / "brand_template.md"


def answering(answers: dict, asked: list | None = None):
    """An `ask` function that answers by question key ('' if not given)."""
    def ask(q):
        if asked is not None:
            asked.append(q.key)
        return answers.get(q.key, "")
    return ask


REQUIRED = {q.key: f"answer {q.key}" for q in intake.QUESTIONS if q.required}


def test_conditional_questions_follow_the_answers():
    asked = []
    intake.ask_all(answering({**REQUIRED, "model": "B2C subscription", "regulated": "no"}, asked))
    assert not {"decider", "cycle", "city", "rules"} & set(asked)

    asked = []
    intake.ask_all(answering({**REQUIRED, "model": "B2B SaaS, local clinic network",
                              "regulated": "health"}, asked))
    assert {"decider", "cycle", "city", "rules"} <= set(asked)


def test_required_questions_are_asked_again_until_answered():
    replies = {"offer": iter(["", "  ", "coffee beans"])}

    def ask(q):
        if q.key in replies:
            return next(replies[q.key])
        return REQUIRED.get(q.key, "")

    answers = intake.ask_all(ask)
    assert answers["offer"] == "coffee beans"
    assert "difference" not in answers  # optional and skipped: left out


def test_brand_markdown_has_every_template_heading():
    md = intake.brand_markdown(intake.ask_all(answering(REQUIRED)), "acme")
    headings = set(re.findall(r"^## (.+)$", md, re.M))
    template = set(re.findall(r"^## (.+)$", TEMPLATE.read_text(encoding="utf-8"), re.M))
    assert headings == template
    assert "- What we sell: answer offer" in md
    assert "(not given yet)" in md  # e.g. Words to avoid, all optional


def test_run_intake_writes_brand_md_and_keeps_existing(tmp_path, monkeypatch):
    ws = Workspace("acme", clients_dir=tmp_path)
    monkeypatch.setattr(intake, "ask_in_terminal", answering(REQUIRED))
    run.run_intake(ws)
    assert "- Main goal: answer goal" in read_brand(ws.root)

    (ws.root / "brand.md").write_text("hand-written", encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    run.run_intake(ws)
    assert read_brand(ws.root) == "hand-written"


@pytest.mark.parametrize("phrase", ["/brand.md", "known competitors"])
def test_research_lead_reads_the_intake(phrase):
    assert phrase in MAIN_PROMPT
