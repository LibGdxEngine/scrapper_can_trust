"""Offline tests for marketing.tools, marketing.core.tracker, checks.py and tool_cache.py.

Network calls are replaced with httpx.MockTransport, so these run without keys.
"""

import asyncio
import json

import httpx
import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.tools import tool

from checks import detect_language, run_checks
from marketing.core.tracker import RunTracker
from marketing.tools import files, keywords, links
from tool_cache import ToolCache


# --- helpers ---------------------------------------------------------------

def patch_http(monkeypatch, handler):
    """Route the tools' httpx clients through `handler(request) -> Response`."""
    transport = httpx.MockTransport(handler)
    real_client, real_async = httpx.Client, httpx.AsyncClient
    monkeypatch.setattr(keywords.httpx, "Client", lambda **kw: real_client(transport=transport, **kw))
    monkeypatch.setattr(links.httpx, "AsyncClient",
                        lambda **kw: real_async(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(keywords.time, "sleep", lambda s: None)


# --- google_suggest --------------------------------------------------------

@pytest.fixture
def suggest_calls(monkeypatch):
    calls = []

    def handler(request):
        params = dict(request.url.params)
        calls.append(params)
        return httpx.Response(200, json=[params["q"], [params["q"] + " preis"]])

    patch_http(monkeypatch, handler)
    keywords.reset_suggest_cache()
    return calls


def test_suggest_returns_suggestions(suggest_calls):
    out = keywords.google_suggest.invoke({"query": "kaffee abo", "language": "de", "country": "de"})
    assert "- kaffee abo preis" in out
    assert len(suggest_calls) == 1


def test_suggest_blocks_repeats_ignoring_case_and_spaces(suggest_calls):
    keywords.google_suggest.invoke({"query": "kaffee abo", "language": "de", "country": "de"})
    out = keywords.google_suggest.invoke({"query": "Kaffee  Abo", "language": "DE", "country": "de",
                                    "modifiers": ["test"]})
    assert "already looked up" in out
    # Only the new modifier went to the network: 1 (first call) + 1 ("kaffee abo test").
    assert len(suggest_calls) == 2


def test_suggest_reset_allows_lookup_again(suggest_calls):
    keywords.google_suggest.invoke({"query": "x", "language": "en", "country": "us"})
    keywords.reset_suggest_cache()
    out = keywords.google_suggest.invoke({"query": "x", "language": "en", "country": "us"})
    assert "already looked up" not in out
    assert len(suggest_calls) == 2


def test_suggest_sends_lowercase_codes(suggest_calls):
    keywords.google_suggest.invoke({"query": "x", "language": "DE", "country": "DE"})
    assert suggest_calls[0]["hl"] == "de" and suggest_calls[0]["gl"] == "de"


# --- read_spreadsheet ------------------------------------------------------

def test_spreadsheet_reads_excel_saved_as_csv(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Rates, effective October 1, 2026"])
    ws.append(["Market", "Marketing", "Utility"])
    for country, a, b in [("Argentina", 0.0618, 0.026), ("Egypt", 0.0644, 0.0036)]:
        ws.append([country, a, b])
    (tmp_path / "downloads").mkdir()
    wb.save(tmp_path / "downloads" / "rates.csv")  # Excel content, .csv name

    read = files.make_read_spreadsheet(tmp_path)
    out = read.invoke({"file_path": "/downloads/rates.csv", "contains": "egypt"})
    assert "Egypt | 0.0644 | 0.0036" in out
    assert "Market | Marketing | Utility" in out  # headers kept (first rows)


def test_spreadsheet_reads_real_csv_with_filter(tmp_path):
    rows = ["title"] * 8 + ["Market,Price", "France,10", "Germany,12"]
    (tmp_path / "p.csv").write_text("\n".join(rows), encoding="utf-8")
    read = files.make_read_spreadsheet(tmp_path)
    out = read.invoke({"file_path": "/p.csv", "contains": "germany"})
    assert "Germany | 12" in out and "France" not in out


def test_spreadsheet_blocks_paths_outside_root(tmp_path):
    read = files.make_read_spreadsheet(tmp_path / "inner")
    (tmp_path / "inner").mkdir()
    (tmp_path / "secret.csv").write_text("a,b", encoding="utf-8")
    assert read.invoke({"file_path": "/../secret.csv"}).startswith("Not found")


# --- check_links -----------------------------------------------------------

def test_check_links_classifies_links_and_future_years(tmp_path, monkeypatch):
    status = {"ok.example": 200, "gone.example": 404, "wall.example": 403}

    def handler(request):
        return httpx.Response(status[request.url.host])

    patch_http(monkeypatch, handler)
    (tmp_path / "research").mkdir()
    (tmp_path / "research" / "r.md").write_text(
        "Fact https://ok.example/a\nOld https://gone.example/b\n"
        "Blocked https://wall.example/c\nThe 2099 report says so.\n", encoding="utf-8")
    check = links.make_check_links(tmp_path)
    out = asyncio.run(check.ainvoke({"file_path": "/research/r.md"}))
    assert "3 unique links, 1 ok, 2 need attention" in out
    assert "BROKEN (404): https://gone.example/b" in out
    assert "blocked (403)" in out
    assert "line 4" in out  # the future year


# --- tracker cost math -----------------------------------------------------

def test_tracker_cost_for_sonnet_with_cache():
    msg = AIMessage(content="hi", response_metadata={"model_name": "claude-sonnet-5-5"},
                    usage_metadata={"input_tokens": 12000, "output_tokens": 500, "total_tokens": 12500,
                                    "input_token_details": {"cache_read": 10000, "cache_creation": 1000}})
    t = RunTracker()
    t.on_llm_end(LLMResult(generations=[[ChatGeneration(message=msg)]]), run_id="r")
    # 1000 in * $2 + 500 out * $10 + 10000 cache read * $0.10 + 1000 cache write * $2.50, per 1M
    assert t.usage["claude-sonnet-5-5"]["cost"] == pytest.approx(0.0105)


# --- checks.py -------------------------------------------------------------

def test_detect_language():
    assert detect_language("هذا تقرير عن السوق في مصر") == "ar"
    assert detect_language("The market is small and the price is high for the buyers.") == "en"
    assert detect_language("Der Markt ist klein und die Preise sind nicht niedrig.") == "de"
    assert detect_language("Le marché est petit et les prix sont pour les clients.") == "fr"


def test_goal_check_reads_the_goal_line_only(tmp_path):
    research = tmp_path / "research"
    research.mkdir()
    (research / "request.md").write_text(
        "- Goal: EXPLORING, then SELLING if promising\n- Product: x\n- Market: y\n"
        "- Report language: English\n- Decision: z\n- Note: user is not yet selling; not buying.",
        encoding="utf-8")
    ok = {n: s for n, s, _ in run_checks({"expect": {"goal": "EXPLORING"}}, tmp_path, [])}
    bad = {n: s for n, s, _ in run_checks({"expect": {"goal": "SELLING"}}, tmp_path, [])}
    assert ok["goal"] == "PASS" and bad["goal"] == "FAIL"


def test_checks_flag_missing_reports_and_wrong_language(tmp_path):
    research = tmp_path / "research"
    research.mkdir()
    (research / "request.md").write_text(
        "Goal: EXPLORING\nProduct: x\nMarket: y\nReport language: English\nDecision: z",
        encoding="utf-8")
    (research / "brief.md").write_text("هذا ملخص باللغة العربية فقط", encoding="utf-8")
    case = {"expect": {"goal": "EXPLORING", "language": "en"}}
    results = {name: status for name, status, _ in run_checks(case, tmp_path, [])}
    assert results["request.md has 5 fields"] == "PASS"
    assert results["goal"] == "PASS"
    assert results["audience.md exists"] == "FAIL"
    assert results["language = en"] == "FAIL"


# --- tool_cache.py ---------------------------------------------------------

def test_cache_answers_repeat_calls_from_disk(tmp_path):
    calls = []

    @tool("tavily_search")
    async def fake_search(query: str) -> dict:
        """Fake paid search."""
        calls.append(query)
        return {"results": [query]}

    cached = ToolCache(tmp_path).wrap(fake_search)
    first = asyncio.run(cached.ainvoke({"query": "q"}))
    again = ToolCache(tmp_path).wrap(fake_search)  # a later run, same cache folder
    second = asyncio.run(again.ainvoke({"query": "q"}))
    assert first == second == {"results": ["q"]}
    assert len(calls) == 1
    assert json.loads(next(tmp_path.glob("tavily_search-*.json")).read_text()) == first


def test_cache_leaves_free_tools_alone(tmp_path):
    assert ToolCache(tmp_path).wrap(keywords.google_suggest) is keywords.google_suggest
