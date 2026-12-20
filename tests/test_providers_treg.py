"""Offline tests: the treg client (marketing/providers/treg.py) on httpx.MockTransport."""

import json
import traceback
from pathlib import Path

import httpx
import pytest

from conftest import SENTINEL_KEYS
from marketing.providers import treg
from marketing.providers.treg import (
    ALLOWED_ENDPOINTS,
    ESTIMATED_COST_USD,
    TregClient,
    TregConfigError,
    TregEndpointNotAllowed,
    TregError,
    TregInsufficientBalance,
    TregInvalidIdentity,
    TregMaxCostExceeded,
    TregProviderError,
    TregRateLimited,
    TregRefused,
    TregTimeout,
    TregUpstreamFailed,
)

FIXTURES = Path(__file__).parent / "fixtures" / "providers"
TOKEN = SENTINEL_KEYS["TREG_TOKEN"]


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Recorder:
    """A mock transport that answers every request the same way and keeps the requests."""

    def __init__(self, status=200, body=None, headers=None, error: Exception | None = None):
        self.requests: list[httpx.Request] = []
        self.status, self.body, self.headers, self.error = status, body, headers or {}, error

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if isinstance(self.body, (dict, list)):
            return httpx.Response(self.status, json=self.body, headers=self.headers)
        return httpx.Response(self.status, text=self.body or "", headers=self.headers)

    def client(self, **kwargs) -> TregClient:
        return TregClient(transport=httpx.MockTransport(self), **kwargs)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("TREG_MAX_COST_PER_CALL_USD", raising=False)


def test_the_allowlist_is_exactly_the_four_read_endpoints():
    expected = {"treg.google.serp.maps", "treg.web.search", "treg.web.extract", "treg.google.serp.organic"}
    assert expected == ALLOWED_ENDPOINTS


@pytest.mark.parametrize("endpoint", ["treg.people.email.find", "treg.people.phone.find",
                                      "treg.google.serp.maps.extra", ""])
def test_endpoint_outside_the_allowlist_makes_no_request(endpoint):
    recorder = Recorder(body=fixture("treg_maps.json"))
    with pytest.raises(TregEndpointNotAllowed):
        recorder.client().call(endpoint, {"q": "x"})
    assert recorder.requests == []


def test_call_sends_the_documented_headers_and_body():
    recorder = Recorder(body=fixture("treg_maps.json"),
                        headers={"X-Treg-Cost-Micro": "280", "X-Treg-Call-Id": "call_maps_1"})
    result = recorder.client().call("treg.google.serp.maps", {"q": "coffee Cairo", "country": "eg"},
                                    idempotency_key="key-1")
    (request,) = recorder.requests
    assert request.method == "POST"
    assert str(request.url) == "https://treg.to/call/treg.google.serp.maps"
    assert request.headers["X-Treg-Token"] == TOKEN
    assert request.headers["X-Treg-Route-Max-Cost"] == "0.05"
    assert request.headers["Idempotency-Key"] == "key-1"
    assert json.loads(request.content) == {"q": "coffee Cairo", "country": "eg"}
    assert result.cost_usd == pytest.approx(0.00028)
    assert result.call_id == "call_maps_1" and result.idempotency_key == "key-1"
    assert result.served_by == "serp-provider-a"
    assert not result.cached and not result.empty and not result.replayed


def test_idempotency_key_is_generated_and_max_cost_read_from_env(monkeypatch):
    monkeypatch.setenv("TREG_MAX_COST_PER_CALL_USD", "0.02")
    recorder = Recorder(body=fixture("treg_search.json"))
    client = recorder.client()
    first = client.call("treg.web.search", {"q": "a"})
    second = client.call("treg.web.search", {"q": "a"})
    keys = [r.headers["Idempotency-Key"] for r in recorder.requests]
    assert keys[0] and keys[0] != keys[1] and keys == [first.idempotency_key, second.idempotency_key]
    assert {r.headers["X-Treg-Route-Max-Cost"] for r in recorder.requests} == {"0.02"}


def test_missing_cost_header_is_zero_and_flags_are_read():
    recorder = Recorder(body=fixture("treg_empty.json"),
                        headers={"X-Treg-Cache": "hit", "X-Treg-Result-State": "empty",
                                 "X-Treg-Idempotent-Replay": "true"})
    result = recorder.client().call("treg.google.serp.maps", {"q": "nothing"})
    assert result.cost_usd == 0.0
    assert result.cached and result.empty and result.replayed


def test_an_empty_list_is_empty_without_the_header():
    result = Recorder(body=fixture("treg_empty.json")).client().call("treg.google.serp.maps", {"q": "x"})
    assert result.empty and treg.places_from(result) == []


def test_find_places_reads_items_defensively():
    recorder = Recorder(body=fixture("treg_maps.json"))
    places = recorder.client().find_places("coffee", country="eg", language="ar")
    assert json.loads(recorder.requests[0].content) == {"q": "coffee", "country": "eg", "language": "ar"}
    first, second, bare = places
    assert (first.name, first.website, first.phone) == ("Café Nil", "https://cafenil.example",
                                                         "+20 2 1234 5678")
    assert first.maps_url == "https://maps.google.com/?cid=1234567890"
    assert first.raw["rating"] == 4.6  # unknown fields are kept on the raw item
    assert second.name == "مقهى القاهرة" and second.website == "https://www.facebook.com/cairocafe"
    assert second.address == "Zamalek, Cairo" and second.category == "cafe\nbakery"
    assert bare.name == "No Details Roastery"
    assert bare.website is bare.phone is bare.address is bare.maps_url is None


def test_search_and_extract_read_items_defensively():
    results = Recorder(body=fixture("treg_search.json")).client().search("roasters", limit=2, contents=True)
    assert results[0].content == "Roaster one sells beans.\nRoaster two has a cafe."
    assert (results[1].title, results[1].url, results[1].snippet) == (
        "Directory", "https://dir.example/coffee", "Coffee directory")
    recorder = Recorder(body=fixture("treg_extract.json"))
    (page,) = recorder.client().extract("https://cafenil.example/contact")
    assert json.loads(recorder.requests[0].content) == {"url": "https://cafenil.example/contact"}
    assert page.title == "Contact us" and "info@cafenil.example" in (page.content or "")


def test_odd_shapes_do_not_crash():
    for body in ({"output": None}, {"output": {"places": "n/a"}}, {"output": [1, "x", {"title": "T"}]},
                 [], {"output": {"places": [{"name": {"text": "Nested"}, "website": ["a", 3]}]}}):
        result = Recorder(body=body).client().call("treg.google.serp.maps", {"q": "x"})
        treg.places_from(result)
        treg.search_results_from(result)
        treg.pages_from(result)


@pytest.mark.parametrize("status, code, cls", [
    (402, "insufficient_balance", TregInsufficientBalance),
    (402, "route_max_cost", TregMaxCostExceeded),
    (422, "invalid_identity", TregInvalidIdentity),
    (429, "org_rate_limit", TregRateLimited),
    (429, "provider_rate_limited", TregRateLimited),
    (502, "route_failed", TregUpstreamFailed),
    (503, "upstream_busy", TregUpstreamFailed),
    (400, "something_new", TregRefused),
])
def test_treg_refusals_map_to_named_errors(status, code, cls):
    recorder = Recorder(status=status, body={"message": f"no: {code}"},
                        headers={"X-Treg-Error": "1", "X-Treg-Error-Code": code, "Retry-After": "7"})
    with pytest.raises(cls) as caught:
        recorder.client().call("treg.web.search", {"q": "x"}, idempotency_key="k")
    error = caught.value
    assert error.refused_by_treg and error.code == code and error.status == status
    assert error.retry_after == 7.0 and error.idempotency_key == "k"
    assert f"no: {code}" in str(error) and "treg refused" in str(error)
    assert len(recorder.requests) == 1  # no retry


@pytest.mark.parametrize("field", ["message", "error", "detail"])
def test_provider_errors_are_not_treg_refusals(field):
    recorder = Recorder(status=500, body={field: "upstream exploded"})
    with pytest.raises(TregProviderError) as caught:
        recorder.client().call("treg.web.extract", {"url": "https://a.example"})
    assert not caught.value.refused_by_treg and caught.value.code is None
    assert "upstream exploded" in str(caught.value) and "provider" in str(caught.value)


def test_provider_rate_limit_is_a_rate_limit_but_not_a_refusal():
    http_date = "Wed, 21 Oct 2026 07:28:00 GMT"
    recorder = Recorder(status=429, body="slow down", headers={"Retry-After": http_date})
    with pytest.raises(TregRateLimited) as caught:
        recorder.client().call("treg.web.search", {"q": "x"})
    assert not caught.value.refused_by_treg and caught.value.retry_after is None


def test_timeout_raises_once_with_the_idempotency_key():
    recorder = Recorder(error=httpx.ReadTimeout("timed out"))
    with pytest.raises(TregTimeout) as caught:
        recorder.client().call("treg.google.serp.organic", {"q": "x"}, idempotency_key="again-1")
    assert caught.value.idempotency_key == "again-1" and "again-1" in str(caught.value)
    assert len(recorder.requests) == 1


def all_text(error: BaseException) -> str:
    return str(error) + repr(error) + "".join(traceback.format_exception(error))


def test_the_token_appears_in_no_error_or_repr():
    echo = Recorder(status=401, body={"message": f"bad token {TOKEN}"},
                    headers={"X-Treg-Error": "1", "X-Treg-Error-Code": "unauthorized"})
    client = echo.client()
    assert TOKEN not in repr(client) and TOKEN not in str(client)
    errors: list[BaseException] = []
    for recorder, endpoint in ((echo, "treg.web.search"),
                               (Recorder(status=500, body=f"oops {TOKEN}"), "treg.web.search"),
                               (Recorder(error=httpx.ReadTimeout("t")), "treg.web.search"),
                               (Recorder(error=httpx.ConnectError("c")), "treg.web.search"),
                               (echo, "treg.people.email.find")):
        with pytest.raises(TregError) as caught:
            recorder.client().call(endpoint, {"q": "x"})
        errors.append(caught.value)
    for error in errors:
        assert TOKEN not in all_text(error), type(error).__name__
    assert "***" in str(errors[0])


def test_missing_token_is_a_configuration_error(monkeypatch):
    monkeypatch.delenv("TREG_TOKEN")
    with pytest.raises(TregConfigError, match="TREG_TOKEN"):
        TregClient(transport=httpx.MockTransport(Recorder()))


def test_bad_max_cost_setting_is_refused(monkeypatch):
    monkeypatch.setenv("TREG_MAX_COST_PER_CALL_USD", "free")
    with pytest.raises(TregConfigError, match="TREG_MAX_COST_PER_CALL_USD"):
        TregClient(transport=httpx.MockTransport(Recorder()))


def test_estimates_cover_every_endpoint_above_the_catalog_price():
    catalog = {"treg.google.serp.maps": 0.00028, "treg.web.search": 0.00089,
               "treg.web.extract": 0.00038, "treg.google.serp.organic": 0.00048}
    assert set(ESTIMATED_COST_USD) == set(ALLOWED_ENDPOINTS)
    for endpoint, price in catalog.items():
        assert ESTIMATED_COST_USD[endpoint] >= 5 * price


def test_fixtures_are_marked_unverified():
    for path in FIXTURES.glob("treg_*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["_unverified"] is True and "not recorded" in data["_note"], path.name


# ---- cost: a missing header is never $0 -------------------------------------------------

@pytest.mark.parametrize("endpoint", sorted(ALLOWED_ENDPOINTS))
@pytest.mark.parametrize("header", [None, "", "abc", "-5", "1.5"])
def test_missing_or_unparsable_cost_header_is_the_estimate_and_flagged(endpoint, header):
    headers = {} if header is None else {"X-Treg-Cost-Micro": header}
    result = Recorder(body=fixture("treg_search.json"), headers=headers).client().call(endpoint, {"q": "x"})
    assert result.cost_usd == ESTIMATED_COST_USD[endpoint] > 0
    assert result.cost_reported is False


def test_a_cache_hit_without_the_header_is_not_free():
    result = Recorder(body=fixture("treg_maps.json"), headers={"X-Treg-Cache": "hit"}).client().call(
        "treg.google.serp.maps", {"q": "x"})
    assert result.cached and result.cost_usd == ESTIMATED_COST_USD["treg.google.serp.maps"]
    assert not result.cost_reported


def test_a_reported_cost_including_zero_is_kept_and_flagged_reported():
    replay = Recorder(body=fixture("treg_maps.json"),
                      headers={"X-Treg-Cost-Micro": "0", "X-Treg-Idempotent-Replay": "true",
                               "X-Treg-Cache": "hit"}).client().call("treg.google.serp.maps", {"q": "x"})
    assert replay.cost_usd == 0.0 and replay.cost_reported and replay.replayed
    paid = Recorder(body=fixture("treg_maps.json"),
                    headers={"X-Treg-Cost-Micro": "890"}).client().call("treg.web.search", {"q": "x"})
    assert paid.cost_usd == pytest.approx(0.00089) and paid.cost_reported


def test_convenience_methods_say_they_drop_the_cost():
    for method in (TregClient.find_places, TregClient.search, TregClient.extract):
        assert "call(" in method.__doc__ and "money" in method.__doc__
