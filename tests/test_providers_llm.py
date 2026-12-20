"""Offline tests: model specs, roles and fail-closed prices (marketing/providers/llm.py, prices.py)."""

import importlib
import os

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_openrouter import ChatOpenRouter

from marketing.core.models import make_model
from marketing.providers import llm, prices
from marketing.providers.llm import ModelSpec, ModelSpecError, goal_model, parse_spec, resolve_role
from marketing.providers.prices import PriceError, price_for, require_price

PRICED = '{"openrouter:openai/gpt-x": {"input": 1.25, "output": 10.0}}'


@pytest.fixture(autouse=True)
def clean_model_env(monkeypatch):
    """A developer's .env must not decide these tests."""
    for name in list(os.environ):
        if name.startswith("GOAL_MODEL") or name in ("GOAL_MAX_TOKENS", "MARKETING_MODEL_PRICES"):
            monkeypatch.delenv(name)


# ---- parsing ---------------------------------------------------------------

@pytest.mark.parametrize("text, provider, model", [
    ("anthropic:claude-sonnet-5-5", "anthropic", "claude-sonnet-5-5"),
    ("claude-haiku-5-5", "anthropic", "claude-haiku-5-5"),
    ("  Anthropic:claude-opus-5-5 ", "anthropic", "claude-opus-5-5"),
    ("openrouter:openai/gpt-x", "openrouter", "openai/gpt-x"),
    ("openrouter:meta-llama/llama-x:free", "openrouter", "meta-llama/llama-x:free"),
])
def test_accepted_specs_parse(text, provider, model):
    spec = parse_spec(text)
    assert spec == ModelSpec(provider, model, f"{provider}:{model}")


@pytest.mark.parametrize("text", [
    "", "   ", "gpt-4o", "sonnet", "openai:gpt-x", "anthropic:", "openrouter:", "openrouter:gpt-x",
    "openrouter:/gpt-x", "openrouter:openai/",
])
def test_other_specs_are_refused_with_the_accepted_forms(text):
    with pytest.raises(ModelSpecError) as caught:
        parse_spec(text)
    message = str(caught.value)
    assert "anthropic:" in message and "openrouter:" in message


def test_anthropic_through_openrouter_is_refused_naming_the_direct_form():
    with pytest.raises(ModelSpecError) as caught:
        parse_spec("openrouter:anthropic/claude-sonnet-5-5")
    assert "'anthropic:claude-sonnet-5-5'" in str(caught.value)


# ---- make_model: the three older agents ------------------------------------

def test_bare_claude_id_builds_the_same_object_as_before():
    before = ChatAnthropic(model="claude-sonnet-5-5", max_retries=6)
    for name in ("claude-sonnet-5-5", "anthropic:claude-sonnet-5-5"):
        model = make_model(name)
        assert type(model) is ChatAnthropic
        assert model.model_dump() == before.model_dump()


def test_bare_claude_id_without_a_price_still_builds():
    # The older agents behave as today: an unknown Claude id is counted as $0
    # in their summary, not refused.
    assert price_for("claude-unreleased-9") is None
    assert isinstance(make_model("claude-unreleased-9"), ChatAnthropic)


def test_unpriced_openrouter_spec_is_refused_and_names_the_price_variable():
    with pytest.raises(PriceError) as caught:
        make_model("openrouter:openai/gpt-x")
    message = str(caught.value)
    assert "MARKETING_MODEL_PRICES" in message and '"input"' in message and '"output"' in message


def test_openrouter_spec_builds_once_priced_in_env(monkeypatch):
    monkeypatch.setenv("MARKETING_MODEL_PRICES", PRICED)
    model = make_model("openrouter:openai/gpt-x")
    assert isinstance(model, ChatOpenRouter) and model.model_name == "openai/gpt-x"


def test_research_model_on_an_unpriced_openrouter_spec_refuses_to_build(monkeypatch, tmp_path):
    """The real path: RESEARCH_MODEL is read by config.py, build_agent() makes the model."""
    from marketing.agents.market_research import agent as ra
    from marketing.agents.market_research import config

    monkeypatch.setenv("RESEARCH_MODEL", "openrouter:openai/gpt-x")
    try:
        importlib.reload(config)
        assert config.MODEL == "openrouter:openai/gpt-x"
        with pytest.raises(PriceError, match="MARKETING_MODEL_PRICES"):
            ra.build_agent(root=tmp_path / "a")
        monkeypatch.setenv("MARKETING_MODEL_PRICES", PRICED)
        assert ra.build_agent(root=tmp_path / "b") is not None
    finally:
        monkeypatch.undo()
        importlib.reload(config)


# ---- prices ----------------------------------------------------------------

def test_anthropic_prices_come_from_the_tracker_table():
    from marketing.core.tracker import PRICES

    p_in, p_out, p_read = PRICES["claude-sonnet-5-5"]
    assert price_for("claude-sonnet-5-5") == prices.ModelPrice(p_in, p_out, p_read)
    assert price_for("anthropic:claude-sonnet-5-5-20261201") == prices.ModelPrice(p_in, p_out, p_read)


def test_no_openrouter_price_is_written_in_code():
    assert prices.PRICES == {}


def test_env_price_wins_and_normalises_its_key(monkeypatch):
    monkeypatch.setenv("MARKETING_MODEL_PRICES",
                       '{"claude-sonnet-5-5": {"input": 9, "output": 99, "cache_read": 0.9}}')
    assert price_for("anthropic:claude-sonnet-5-5") == prices.ModelPrice(9.0, 99.0, 0.9)


@pytest.mark.parametrize("value, expected", [
    ("{not json", "not valid JSON"),
    ('["openrouter:openai/gpt-x"]', "JSON object"),
    ('{"openrouter:openai/gpt-x": 3}', "must be an object"),
    ('{"openrouter:openai/gpt-x": {"input": 1}}', "needs both"),
    ('{"openrouter:openai/gpt-x": {"input": "1", "output": 2}}', "must be a number"),
    ('{"openrouter:openai/gpt-x": {"input": -1, "output": 2}}', ">= 0"),
    ('{"openrouter:openai/gpt-x": {"input": 1, "output": 2, "per_image": 3}}', "unknown fields"),
    ('{"gpt-x": {"input": 1, "output": 2}}', "is not a model spec"),
])
def test_bad_price_env_gives_a_clear_error(monkeypatch, value, expected):
    monkeypatch.setenv("MARKETING_MODEL_PRICES", value)
    with pytest.raises(PriceError, match=expected):
        price_for("openrouter:openai/gpt-x")


def test_require_price_raises_for_any_unpriced_spec(monkeypatch):
    for spec in ("claude-unreleased-9", "openrouter:openai/gpt-x"):
        with pytest.raises(PriceError, match="MARKETING_MODEL_PRICES"):
            require_price(spec)
    monkeypatch.setenv("MARKETING_MODEL_PRICES", PRICED)
    assert require_price("openrouter:openai/gpt-x") == prices.ModelPrice(1.25, 10.0)


# ---- goal roles ------------------------------------------------------------

def test_role_defaults():
    assert resolve_role("default").spec == "anthropic:claude-sonnet-5-5"
    assert resolve_role("fast").spec == "anthropic:claude-haiku-5-5"
    assert resolve_role("writer").spec == "anthropic:claude-sonnet-5-5"


def test_writer_follows_goal_model_unless_set(monkeypatch):
    monkeypatch.setenv("GOAL_MODEL", "anthropic:claude-opus-5-5")
    assert resolve_role("writer").spec == "anthropic:claude-opus-5-5"
    monkeypatch.setenv("GOAL_MODEL_WRITER", "claude-haiku-5-5")
    assert resolve_role("writer").spec == "anthropic:claude-haiku-5-5"
    assert resolve_role("default").spec == "anthropic:claude-opus-5-5"


def test_changing_goal_model_switches_the_provider_with_no_code_change(monkeypatch):
    monkeypatch.setenv("MARKETING_MODEL_PRICES", PRICED)
    monkeypatch.setenv("GOAL_MODEL", "anthropic:claude-sonnet-5-5")
    first = goal_model("default")
    monkeypatch.setenv("GOAL_MODEL", "openrouter:openai/gpt-x")
    second = goal_model("default")
    assert type(first) is ChatAnthropic and type(second) is ChatOpenRouter
    assert first.max_tokens == 4096 and second.max_tokens == 4096


def test_per_goal_override_wins_for_every_role(monkeypatch):
    monkeypatch.setenv("GOAL_MODEL_FAST", "claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MODEL__FIND_LEADS", "anthropic:claude-opus-5-5")
    for role in llm.ROLES:
        assert resolve_role(role, "find_leads").spec == "anthropic:claude-opus-5-5"
        assert resolve_role(role, "find-leads").spec == "anthropic:claude-opus-5-5"
    assert resolve_role("fast", "other_goal").spec == "anthropic:claude-haiku-5-5"


def test_goal_max_tokens_is_applied(monkeypatch):
    monkeypatch.setenv("GOAL_MAX_TOKENS", "1500")
    assert goal_model("fast").max_tokens == 1500
    monkeypatch.setenv("GOAL_MAX_TOKENS", "lots")
    with pytest.raises(ValueError, match="GOAL_MAX_TOKENS"):
        goal_model("fast")


def test_goal_model_fails_closed_on_an_unpriced_anthropic_model(monkeypatch):
    monkeypatch.setenv("GOAL_MODEL", "claude-unreleased-9")
    with pytest.raises(PriceError):
        goal_model("default")


def test_unknown_role_is_refused():
    with pytest.raises(ValueError, match="roles are"):
        resolve_role("cheap")


# ---- plan risk 15 ----------------------------------------------------------

def test_deep_agent_compiles_with_an_openrouter_model(monkeypatch):
    from deepagents import create_deep_agent

    monkeypatch.setenv("MARKETING_MODEL_PRICES", PRICED)
    graph = create_deep_agent(model=make_model("openrouter:openai/gpt-x"), tools=[], system_prompt="x")
    assert hasattr(graph, "ainvoke")
