"""Offline tests: the tracker prices by reported cost, then by the requested spec; add_cost; reservations."""

import json
import os
import threading
from pathlib import Path

import httpx
import openrouter
import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_openrouter import ChatOpenRouter

from marketing.core.tracker import RunTracker

FIXTURES = Path(__file__).parent / "fixtures" / "providers"


@pytest.fixture(autouse=True)
def clean_price_env(monkeypatch):
    monkeypatch.delenv("MARKETING_MODEL_PRICES", raising=False)


def chat_body(*, cost: bool = True) -> dict:
    body = json.loads((FIXTURES / "openrouter_chat.json").read_text(encoding="utf-8"))
    if not cost:
        del body["usage"]["cost"]
    return body


def openrouter_model(body: dict, requests: list) -> ChatOpenRouter:
    """A real ChatOpenRouter whose SDK client answers from `body` through a mock transport."""
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=body)

    transport = httpx.MockTransport(handler)
    sdk = openrouter.OpenRouter(api_key=os.environ["OPENROUTER_API_KEY"],
                                client=httpx.Client(transport=transport),
                                async_client=httpx.AsyncClient(transport=transport))
    return ChatOpenRouter(model="openai/gpt-x", client=sdk)


def test_openrouter_call_is_priced_by_its_reported_cost():
    requests: list = []
    tracker = RunTracker()
    reply = openrouter_model(chat_body(), requests).invoke("hi", config={"callbacks": [tracker]})
    assert reply.response_metadata["cost"] == 0.0123  # where langchain-openrouter 0.3.0 puts it
    assert len(requests) == 1 and requests[0].url.path == "/api/v1/chat/completions"
    (call,) = tracker.calls
    assert call.source == "reported" and call.priced
    assert call.requested == "openrouter:openai/gpt-x"
    assert call.model == "openai/gpt-x-2026-12-01"  # the response names a dated id
    assert tracker.total_cost() == pytest.approx(0.0123)


def test_call_without_reported_cost_is_priced_by_the_requested_spec(monkeypatch):
    # The response's dated name has no price; the requested spec does.
    monkeypatch.setenv("MARKETING_MODEL_PRICES",
                       '{"openrouter:openai/gpt-x": {"input": 2.0, "output": 10.0}}')
    tracker = RunTracker()
    openrouter_model(chat_body(cost=False), []).invoke("hi", config={"callbacks": [tracker]})
    (call,) = tracker.calls
    assert call.source == "requested" and call.priced
    # 1000 input at $2 + 200 output at $10, per million tokens
    assert call.cost_usd == pytest.approx(0.004)
    assert tracker.total_cost() == pytest.approx(0.004)


def test_call_with_no_price_anywhere_is_flagged_not_counted_as_free():
    tracker = RunTracker()
    openrouter_model(chat_body(cost=False), []).invoke("hi", config={"callbacks": [tracker]})
    (call,) = tracker.calls
    assert not call.priced and call.source == "none" and call.cost_usd == 0.0
    assert tracker.unpriced_calls == 1
    assert "openrouter:openai/gpt-x" in tracker.unpriced


def test_free_model_is_priced_at_zero_not_unpriced(monkeypatch):
    monkeypatch.setenv("MARKETING_MODEL_PRICES",
                       '{"openrouter:openai/gpt-x": {"input": 0, "output": 0}}')
    tracker = RunTracker()
    openrouter_model(chat_body(cost=False), []).invoke("hi", config={"callbacks": [tracker]})
    (call,) = tracker.calls
    assert call.priced and call.cost_usd == 0.0 and tracker.unpriced_calls == 0


def anthropic_reply(name: str) -> LLMResult:
    msg = AIMessage(content="hi", response_metadata={"model_name": name},
                    usage_metadata={"input_tokens": 1_000_000, "output_tokens": 0,
                                    "total_tokens": 1_000_000})
    return LLMResult(generations=[[ChatGeneration(message=msg)]])


def test_call_without_usage_or_cost_is_recorded_as_unpriced():
    """A reply that says nothing about tokens or cost must not pass as a free call."""
    tracker = RunTracker()
    tracker.on_chat_model_start({}, [[]], run_id="r1",
                                metadata={"ls_provider": "anthropic", "ls_model_name": "claude-haiku-5-5"})
    silent = LLMResult(generations=[[ChatGeneration(message=AIMessage(content="hi"))]])
    tracker.on_llm_end(silent, run_id="r1")
    (call,) = tracker.calls
    assert not call.priced and call.source == "none" and call.cost_usd == 0.0
    assert call.requested == "anthropic:claude-haiku-5-5" and call.model == "claude-haiku-5-5"
    assert tracker.unpriced_calls == 1 and "anthropic:claude-haiku-5-5" in tracker.unpriced
    # Nothing is added to the token table or the total: older agents' sums stay as they were.
    assert dict(tracker.usage) == {} and tracker.total_cost() == 0.0
    # A call with usage and a known price is priced exactly as before.
    tracker.on_chat_model_start({}, [[]], run_id="r2",
                                metadata={"ls_provider": "anthropic", "ls_model_name": "claude-haiku-5-5"})
    tracker.on_llm_end(anthropic_reply("claude-haiku-5-5"), run_id="r2")
    assert tracker.calls[-1].priced and tracker.calls[-1].cost_usd == pytest.approx(0.10)
    assert tracker.unpriced_calls == 1 and tracker.total_cost() == pytest.approx(0.10)


def test_requested_spec_beats_the_response_name():
    tracker = RunTracker()
    tracker.on_chat_model_start({}, [[]], run_id="r1",
                                metadata={"ls_provider": "anthropic", "ls_model_name": "claude-haiku-5-5"})
    tracker.on_llm_end(anthropic_reply("claude-sonnet-5-5"), run_id="r1")
    (call,) = tracker.calls
    assert call.source == "requested"
    assert call.cost_usd == pytest.approx(0.10)  # Haiku's $0.10, not Sonnet's $2.00


def test_without_a_start_event_the_response_name_prices_as_before():
    tracker = RunTracker()
    tracker.on_llm_end(anthropic_reply("claude-sonnet-5-5"), run_id="r")
    (call,) = tracker.calls
    assert call.source == "response" and call.cost_usd == pytest.approx(2.0)
    assert tracker.usage["claude-sonnet-5-5"]["cost"] == pytest.approx(2.0)


# ---- add_cost and reservations ---------------------------------------------

def test_add_cost_counts_in_the_total_and_the_summary():
    tracker = RunTracker(tavily_usd_per_credit=0)
    tracker.add_cost(0.00028, kind="treg", name="treg.google.serp.maps")
    tracker.add_cost(0.04, kind="image", name="google/gemini-2.5-flash-image")
    assert tracker.total_cost() == pytest.approx(0.04028)
    assert tracker.other_costs[("treg", "treg.google.serp.maps")] == pytest.approx(0.00028)
    assert "other (treg, images)" in tracker.summary()
    with pytest.raises(ValueError):
        tracker.add_cost(-1, kind="treg", name="x")


def test_reservations_add_up_settle_and_release_once():
    tracker = RunTracker(tavily_usd_per_credit=0)
    tracker.add_cost(1.0, kind="treg", name="a")
    first = tracker.reserve(0.5, kind="treg", name="maps")
    second = tracker.reserve(0.25)
    assert tracker.reserved_usd() == pytest.approx(0.75)
    assert tracker.total_cost() == pytest.approx(1.0)  # reservations are not spend
    assert tracker.committed_usd() == pytest.approx(1.75)
    assert first.settle(0.1) is True
    assert tracker.reserved_usd() == pytest.approx(0.25)
    assert tracker.total_cost() == pytest.approx(1.1)
    assert first.settle(0.1) is False and first.release() is False  # idempotent
    assert second.release() is True and second.release() is False
    assert tracker.reserved_usd() == 0.0
    assert tracker.spent_usd() == tracker.committed_usd() == pytest.approx(1.1)


def test_reservations_are_thread_safe():
    tracker = RunTracker(tavily_usd_per_credit=0)

    def work():
        for _ in range(200):
            tracker.reserve(0.01, kind="treg", name="x").settle(0.001)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert tracker.reserved_usd() == pytest.approx(0.0, abs=1e-9)
    assert tracker.total_cost() == pytest.approx(8 * 200 * 0.001)
