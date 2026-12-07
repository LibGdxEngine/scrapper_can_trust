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
    monkeypatch.setattr(links, "_resolve", fake_dns)


async def fake_dns(host: str) -> list[str]:
    """Test hosts resolve to a public address, except the ones named as internal."""
    internal = {"internal.example": "10.0.0.5", "metadata.example": "169.254.169.254"}
    if host in internal:
        return [internal[host]]
    try:
        import ipaddress
        ipaddress.ip_address(host)
        return [host]  # a literal IP stays itself
    except ValueError:
        return ["93.184.216.34"]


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


def test_suggest_threads_do_not_share_lookups(suggest_calls):
    """Two sessions (threads) at once: B is not told to reuse A's result."""
    args = {"query": "coffee", "language": "en", "country": "de"}
    keywords.google_suggest.invoke(args, config={"configurable": {"thread_id": "A"}})
    out_b = keywords.google_suggest.invoke(args, config={"configurable": {"thread_id": "B"}})
    out_a = keywords.google_suggest.invoke(args, config={"configurable": {"thread_id": "A"}})
    assert "already looked up" not in out_b and "- coffee preis" in out_b
    assert "already looked up" in out_a
    assert len(suggest_calls) == 2


def test_suggest_failed_lookup_can_be_retried(monkeypatch):
    responses = iter([httpx.Response(429), httpx.Response(200, json=["x", ["x price"]])])
    patch_http(monkeypatch, lambda request: next(responses))
    keywords.reset_suggest_cache()
    args = {"query": "x", "language": "en", "country": "us"}
    first = keywords.google_suggest.invoke(args)
    assert "error" in first and "try this lookup again" in first
    second = keywords.google_suggest.invoke(args)
    assert "already looked up" not in second and "- x price" in second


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
        "Blocked https://wall.example/c\nPrice (as of 2099-03).\n"
        "Market to reach $4B by 2099.\n", encoding="utf-8")
    check = links.make_check_links(tmp_path)
    out = asyncio.run(check.ainvoke({"file_path": "/research/r.md"}))
    assert "3 unique links, 1 ok, 2 need attention" in out
    assert "BROKEN (404): https://gone.example/b" in out
    assert "blocked (403)" in out
    assert "line 4" in out  # a source date in a future year
    assert "line 5" not in out  # a forecast year is normal


@pytest.mark.parametrize("text, expected", [
    ("[Coffee](https://en.wikipedia.org/wiki/Coffee_(beverage)).",
     ["https://en.wikipedia.org/wiki/Coffee_(beverage)"]),
    ("**https://a.com/x** and (see https://b.com/y).", ["https://a.com/x", "https://b.com/y"]),
    ("| https://c.com/z| <https://d.com/q>", ["https://c.com/z", "https://d.com/q"]),
    ("Source: https://e.com/p?a=1&b=2, then https://e.com/p?a=1&b=2.", ["https://e.com/p?a=1&b=2"]),
])
def test_find_urls_handles_markdown(text, expected):
    assert links.find_urls(text) == expected


@pytest.mark.parametrize("url, walled", [
    ("https://x.com/user", True), ("https://m.facebook.com/page", True),
    ("https://www.fedex.com/rates", False), ("https://netflix.com", False),
    ("https://dropbox.com/s/1", False), ("https://notlinkedin.com", False),
])
def test_bot_wall_matches_host_not_substring(url, walled):
    assert links.is_bot_walled(url) is walled


def test_dead_link_on_lookalike_host_is_broken(tmp_path, monkeypatch):
    patch_http(monkeypatch, lambda request: httpx.Response(404))
    (tmp_path / "r.md").write_text("https://www.fedex.com/old-rates", encoding="utf-8")
    out = asyncio.run(links.make_check_links(tmp_path).ainvoke({"file_path": "/r.md"}))
    assert "BROKEN (404): https://www.fedex.com/old-rates" in out


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.5:8080/x", "https://public.example:6379/", "http://internal.example/",
    "http://[::1]/", "http://0.0.0.0/",
])
def test_check_links_never_fetches_internal_addresses(url, tmp_path, monkeypatch):
    fetched = []
    patch_http(monkeypatch, lambda request: fetched.append(str(request.url)) or httpx.Response(200))
    (tmp_path / "r.md").write_text(f"See {url}", encoding="utf-8")
    out = asyncio.run(links.make_check_links(tmp_path).ainvoke({"file_path": "/r.md"}))
    assert fetched == []  # nothing left the process
    # [::1] is cut at "]" by URL_RE and reported BROKEN, also without a request.
    assert "not checked (" in out or "BROKEN (ValueError)" in out


def test_check_links_does_not_follow_a_redirect_inward(tmp_path, monkeypatch):
    fetched = []

    def handler(request):
        fetched.append(request.url.host)
        if request.url.host == "public.example":
            return httpx.Response(302, headers={"location": "http://metadata.example/latest/"})
        return httpx.Response(200)

    patch_http(monkeypatch, handler)
    (tmp_path / "r.md").write_text("https://public.example/start", encoding="utf-8")
    out = asyncio.run(links.make_check_links(tmp_path).ainvoke({"file_path": "/r.md"}))
    assert fetched == ["public.example"]
    assert "not checked (private or internal address): https://public.example/start" in out


def test_check_links_follows_public_redirects(tmp_path, monkeypatch):
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(200)

    patch_http(monkeypatch, handler)
    (tmp_path / "r.md").write_text("https://public.example/old", encoding="utf-8")
    out = asyncio.run(links.make_check_links(tmp_path).ainvoke({"file_path": "/r.md"}))
    assert "1 unique links, 1 ok" in out


@pytest.mark.parametrize("line, flagged", [
    ("reach $4.1B by 2030 (Statista, as of 2026-05)", False),
    ("CAGR 2025-2030", False),
    ("forecast for 2027 shows growth", False),
    ("price (as of 2027-03)", True),
    ("published March 3, 2028", True),
    ("updated: 12 Jan 2029", True),
    ("as of Q3 2027", True),
    ("السعر (اعتبارًا من 2027-02)", True),  # a translated "as of" keeps the YYYY-MM date
])
def test_future_source_dates_not_forecasts(line, flagged):
    assert bool(links.future_dated_lines(line, 2026)) is flagged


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


# --- fixes from the 12-case sweep -----------------------------------------

def _write_request(research, goal):
    research.mkdir(parents=True, exist_ok=True)
    (research / "request.md").write_text(
        f"- Goal: {goal}\n- Product: x\n- Market: y\n- Report language: English\n- Decision: z",
        encoding="utf-8")


def test_allowed_skip_passes_only_when_brief_names_the_file(tmp_path):
    research = tmp_path / "research"
    _write_request(research, "BUYING")
    (research / "competitors.md").write_text("The table and the sources.", encoding="utf-8")
    case = {"expect": {"goal": "BUYING", "may_skip": ["audience", "keyword"]}}

    (research / "brief.md").write_text("The answer is X.", encoding="utf-8")
    silent = {n: s for n, s, _ in run_checks(case, tmp_path, [])}
    assert "audience.md exists" not in silent  # skipping is allowed here ...
    assert silent["audience.md skip explained"] == "FAIL"  # ... but not without a reason

    (research / "brief.md").write_text(
        "## Researchers\n- audience.md: skipped, because ...\n- keywords.md: skipped, because ...",
        encoding="utf-8")
    explained = {n: s for n, s, _ in run_checks(case, tmp_path, [])}
    assert explained["audience.md skip explained"] == "PASS"
    assert explained["keywords.md skip explained"] == "PASS"


def test_go_no_go_check_follows_the_chosen_goal(tmp_path):
    research = tmp_path / "research"
    _write_request(research, "SELLING")
    (research / "brief.md").write_text("Lead with the e-invoicing message.", encoding="utf-8")
    case = {"expect": {"goal": ["SELLING", "EXPLORING"], "language": "en"}}
    names = {n for n, _, _ in run_checks(case, tmp_path, [])}
    assert "brief has go / no-go" not in names  # SELLING was chosen, so no go / no-go needed


def test_cache_key_includes_tool_settings(tmp_path):
    calls = []

    def make(depth):
        @tool("tavily_extract")
        async def fake_extract(urls: list[str]) -> dict:
            """Fake paid extract."""
            calls.append(depth)
            return {"depth": depth}
        # Give the fake the same setting TavilyExtract has (tools refuse normal
        # attribute assignment, so bypass it).
        object.__setattr__(fake_extract, "extract_depth", depth)
        return fake_extract

    cache = ToolCache(tmp_path)
    basic = asyncio.run(cache.wrap(make("basic")).ainvoke({"urls": ["https://x"]}))
    advanced = asyncio.run(cache.wrap(make("advanced")).ainvoke({"urls": ["https://x"]}))
    assert basic == {"depth": "basic"} and advanced == {"depth": "advanced"}
    assert calls == ["basic", "advanced"]  # different settings, so no cross-over


def test_tavily_settings_come_from_environment(monkeypatch):
    from marketing.tools import web
    monkeypatch.delenv("TAVILY_MAX_RESULTS", raising=False)
    monkeypatch.delenv("TAVILY_EXTRACT_DEPTH", raising=False)
    assert web.make_search().max_results == 5
    assert web.make_extract().extract_depth == "advanced"
    monkeypatch.setenv("TAVILY_MAX_RESULTS", "3")
    monkeypatch.setenv("TAVILY_EXTRACT_DEPTH", "basic")
    assert web.make_search().max_results == 3
    assert web.make_extract().extract_depth == "basic"


def test_translated_marker_check_ignores_normal_arabic_prose():
    from checks import OLD_MARKER_RE
    assert not OLD_MARKER_RE.search("الادعاءات كلها غير مؤكدة حتى الآن")  # a normal sentence
    assert OLD_MARKER_RE.search("تغطية 360dialog (غير مؤكدة).")         # used as a tag
    assert OLD_MARKER_RE.search("السعر [غير مؤكد]")
    assert OLD_MARKER_RE.search("(تاريخ غير معروف)")
    assert not OLD_MARKER_RE.search("[UNVERIFIED]")


def test_failing_web_search_fails_the_case(tmp_path):
    research = tmp_path / "research"
    _write_request(research, "BUYING")
    ok = {"type": "tool_end", "name": "tavily_search", "output": "{'results': [{'url': 'x'}]}"}
    bad = {"type": "tool_end", "name": "tavily_search", "output": "{'error': Exception('Error 432: ')}"}
    case = {"expect": {"goal": "BUYING"}}
    mostly_bad = {n: s for n, s, _ in run_checks(case, tmp_path, [ok, bad, bad])}
    mostly_ok = {n: s for n, s, _ in run_checks(case, tmp_path, [ok, ok, bad])}
    assert mostly_bad["web search worked"] == "FAIL"
    assert mostly_ok["web search worked"] == "PASS"
