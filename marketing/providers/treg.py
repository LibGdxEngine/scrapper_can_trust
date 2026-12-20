"""treg.to adapter: business listings (Google Maps), web search, page reading. Paid per call.

API (DECISIONS.md, "treg.to"): `POST https://treg.to/call/<endpoint-id>` with a
JSON body of raw top-level parameters, header `X-Treg-Token`. The cost of a
call is in `X-Treg-Cost-Micro` (millionths of a USD).

Rules held in code here:
- Only the endpoints in ALLOWED_ENDPOINTS can be called, and the list is not
  configurable. Person-level finders (email, phone of a person) are not in it,
  so no goal can collect private contact data through this client; a call to
  any other id raises before a request is built.
- Every call carries `X-Treg-Route-Max-Cost` (TREG_MAX_COST_PER_CALL_USD,
  default $0.05; treg refuses a route above it and charges nothing) and an
  `Idempotency-Key`.
- One request per call: no retry and no loop. A timeout raises TregTimeout
  carrying the idempotency key, because the first request may have been
  charged; the caller decides whether to repeat it with the same key (treg
  replays it at no cost).
- The token is never logged and never put in an exception message or a repr.

treg publishes no example response for these endpoints (BLOCKERS.md B1), so
`places_from`, `search_results_from` and `pages_from` read each item through
lists of candidate field names, keep the raw item, and never fail on a
missing field.
"""

from __future__ import annotations

import math
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv below)

BASE_URL = "https://treg.to"
DEFAULT_MAX_COST_USD = 0.05
DEFAULT_TIMEOUT_SECONDS = 60.0

MAPS = "treg.google.serp.maps"
WEB_SEARCH = "treg.web.search"
WEB_EXTRACT = "treg.web.extract"
ORGANIC = "treg.google.serp.organic"
ALLOWED_ENDPOINTS: frozenset[str] = frozenset({MAPS, WEB_SEARCH, WEB_EXTRACT, ORGANIC})

# USD per call, for the goal runner's reservations. The catalog lists maps
# $0.00028, web search $0.00089, extract $0.00038, organic $0.00048 per
# successful call (DECISIONS.md), and says costs vary by route; these are
# rounded up about tenfold so a reservation is never the smaller number.
ESTIMATED_COST_USD: dict[str, float] = {
    MAPS: 0.003,
    WEB_SEARCH: 0.01,
    WEB_EXTRACT: 0.005,
    ORGANIC: 0.005,
}


# ---- errors --------------------------------------------------------------

class TregError(Exception):
    """A treg call that did not return a result.

    status: HTTP status (None before or without a response).
    code: treg's own error code (X-Treg-Error-Code) when treg itself refused.
    refused_by_treg: True when the response carried `X-Treg-Error: 1`; False
        for an error passed through from the upstream provider.
    request_sent / cost_usd: what the goal guard needs to charge a failed
        paid call (goals/guard.py `_settle`, the same attributes as
        providers/image.py MediaProviderError). request_sent is False only
        when the request certainly never left (an endpoint outside the
        allowlist, a bad setting, no connection): nothing was charged.
        cost_usd is the cost treg named for the failed call (its
        `X-Treg-Cost-Micro` header, or 0.0 for `route_max_cost`, which treg
        documents as not charged); None when unknown, and the caller then
        charges its estimate. Unknown is never counted as $0.
    """

    def __init__(self, message: str, *, endpoint: str = "", status: int | None = None,
                 code: str | None = None, retry_after: float | None = None,
                 refused_by_treg: bool = False, idempotency_key: str | None = None,
                 request_sent: bool | None = None, cost_usd: float | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.endpoint = endpoint
        self.status = status
        self.code = code
        self.retry_after = retry_after
        self.refused_by_treg = refused_by_treg
        self.idempotency_key = idempotency_key
        self.request_sent = request_sent
        self.cost_usd = cost_usd


class TregConfigError(TregError):
    """TREG_TOKEN is missing, or a setting is invalid."""


class TregEndpointNotAllowed(TregError):
    """The endpoint id is not in ALLOWED_ENDPOINTS; no request was made."""


class TregTimeout(TregError):
    """No answer in time. The call may have been charged; repeat with the same idempotency_key."""


class TregRefused(TregError):
    """treg itself refused the call with a code not mapped to a subclass below."""


class TregInsufficientBalance(TregRefused):
    """402 insufficient_balance: the treg account has no money left."""


class TregMaxCostExceeded(TregRefused):
    """402 route_max_cost: the route costs more than X-Treg-Route-Max-Cost. Nothing was charged."""


class TregInvalidIdentity(TregRefused):
    """422 invalid_identity: a parameter is not a usable value (e.g. a placeholder URL)."""


class TregRateLimited(TregError):
    """429: too many calls (treg's org_rate_limit / provider_rate_limited, or the provider's own)."""


class TregUpstreamFailed(TregRefused):
    """502 route_failed / 503 upstream_busy: no provider could serve the call."""


class TregProviderError(TregError):
    """An error from the upstream provider (no X-Treg-Error header)."""


_CODE_CLASSES: dict[str, type[TregError]] = {
    "insufficient_balance": TregInsufficientBalance,
    "route_max_cost": TregMaxCostExceeded,
    "invalid_identity": TregInvalidIdentity,
    "org_rate_limit": TregRateLimited,
    "provider_rate_limited": TregRateLimited,
    "route_failed": TregUpstreamFailed,
    "upstream_busy": TregUpstreamFailed,
}


# ---- results -------------------------------------------------------------

@dataclass(frozen=True)
class TregResult:
    """One successful call.

    cost_usd is the call's cost. cost_reported says where it comes from:
    - True: treg's `X-Treg-Cost-Micro` header (0 on a replayed or unmetered
      call that says so), or an idempotent replay without the header (treg
      documents a replay as free, DECISIONS.md "treg.to");
    - False: the header was missing or unparsable, so cost_usd is the
      endpoint's ESTIMATED_COST_USD. A call that may have been charged is
      never counted as $0 (plan, "Prices fail closed"); the caller records
      the estimate and can say the figure is not treg's.
    """

    endpoint: str
    output: Any
    raw: Any
    cost_usd: float
    call_id: str | None
    served_by: str | None
    cached: bool
    empty: bool
    replayed: bool
    idempotency_key: str
    cost_reported: bool = True


@dataclass(frozen=True)
class Place:
    """A business listing. Fields are None when the listing did not carry them."""

    name: str | None
    website: str | None
    phone: str | None
    address: str | None
    maps_url: str | None
    category: str | None
    raw: Mapping[str, Any] = field(compare=False, repr=False)


@dataclass(frozen=True)
class SearchResult:
    title: str | None
    url: str | None
    snippet: str | None
    content: str | None
    raw: Mapping[str, Any] = field(compare=False, repr=False)


@dataclass(frozen=True)
class Page:
    url: str | None
    title: str | None
    content: str | None
    raw: Mapping[str, Any] = field(compare=False, repr=False)


# Candidate field names per attribute, most likely first. treg documents the
# envelope but not the items (BLOCKERS.md B1); compare with a real response
# when a token exists.
PLACE_FIELDS: dict[str, tuple[str, ...]] = {
    "name": ("name", "title", "business_name", "place_name"),
    "website": ("website", "url", "link", "site", "domain"),
    "phone": ("phone", "phone_number", "phoneNumber", "international_phone_number", "telephone"),
    "address": ("address", "formatted_address", "full_address", "street_address", "vicinity"),
    "maps_url": ("maps_url", "place_url", "google_maps_url", "mapsUrl", "placeUrl", "cid_url"),
    "category": ("category", "type", "categories", "types"),
}
RESULT_FIELDS: dict[str, tuple[str, ...]] = {
    "title": ("title", "name"),
    "url": ("url", "link", "href"),
    "snippet": ("snippet", "description", "summary"),
    "content": ("content", "contents", "markdown", "text", "passages", "highlights"),
}
PAGE_FIELDS: dict[str, tuple[str, ...]] = {
    "url": ("url", "link", "source_url", "final_url"),
    "title": ("title", "name"),
    "content": ("content", "markdown", "text", "body", "raw_content"),
}


def _text(value: Any) -> str | None:
    """A field value as text: strings and numbers as they are, a list of strings joined."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, Sequence):
        parts = [_text(v) for v in value]
        joined = "\n".join(p for p in parts if p)
        return joined or None
    if isinstance(value, Mapping):
        for key in ("text", "content", "value", "url", "name"):
            if (found := _text(value.get(key))) is not None:
                return found
    return None


def _pick(item: Mapping[str, Any], names: tuple[str, ...]) -> str | None:
    for name in names:
        if (value := _text(item.get(name))) is not None:
            return value
    return None


def _items(output: Any, key: str) -> list[Mapping[str, Any]]:
    """The list under output[key] (or output itself when it is a list), keeping only objects."""
    found: Any = output
    if isinstance(output, Mapping):
        found = next((output[k] for k in (key, "items", "data") if isinstance(output.get(k), list)), None)
    if not isinstance(found, list):
        return []
    return [item for item in found if isinstance(item, Mapping)]


def places_from(result: TregResult) -> list[Place]:
    places = []
    for item in _items(result.output, "places"):
        maps_url = _pick(item, PLACE_FIELDS["maps_url"])
        if maps_url is None and (cid := _text(item.get("cid"))):
            maps_url = f"https://maps.google.com/?cid={cid}"
        places.append(Place(
            name=_pick(item, PLACE_FIELDS["name"]), website=_pick(item, PLACE_FIELDS["website"]),
            phone=_pick(item, PLACE_FIELDS["phone"]), address=_pick(item, PLACE_FIELDS["address"]),
            maps_url=maps_url, category=_pick(item, PLACE_FIELDS["category"]), raw=dict(item)))
    return places


def search_results_from(result: TregResult) -> list[SearchResult]:
    return [SearchResult(title=_pick(item, RESULT_FIELDS["title"]), url=_pick(item, RESULT_FIELDS["url"]),
                         snippet=_pick(item, RESULT_FIELDS["snippet"]),
                         content=_pick(item, RESULT_FIELDS["content"]), raw=dict(item))
            for item in _items(result.output, "results")]


def pages_from(result: TregResult, requested_url: str | None = None) -> list[Page]:
    items = _items(result.output, "pages")
    if not items and isinstance(result.output, Mapping) and _pick(result.output, PAGE_FIELDS["content"]):
        items = [result.output]  # one page returned as the output itself
    return [Page(url=_pick(item, PAGE_FIELDS["url"]) or requested_url,
                 title=_pick(item, PAGE_FIELDS["title"]),
                 content=_pick(item, PAGE_FIELDS["content"]), raw=dict(item))
            for item in items]


# ---- client --------------------------------------------------------------

def max_cost_per_call_usd() -> float:
    """TREG_MAX_COST_PER_CALL_USD (default 0.05), read now."""
    text = (os.getenv("TREG_MAX_COST_PER_CALL_USD") or "").strip()
    if not text:
        return DEFAULT_MAX_COST_USD
    try:
        value = float(text)
    except ValueError:
        raise TregConfigError(f"TREG_MAX_COST_PER_CALL_USD must be a number, not {text!r}.") from None
    if not math.isfinite(value) or value <= 0:
        raise TregConfigError(f"TREG_MAX_COST_PER_CALL_USD must be above 0, not {text!r}.")
    return value


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["Retry-After"])
    except (KeyError, ValueError):
        return None  # absent, or an HTTP date: the caller waits by its own rule


def _cost_header(response: httpx.Response) -> float | None:
    """`X-Treg-Cost-Micro` in USD, or None when the header is missing or unusable."""
    try:
        micro = int(response.headers["X-Treg-Cost-Micro"])
    except (KeyError, ValueError):
        return None
    return micro / 1_000_000 if micro >= 0 else None


class TregClient:
    """A thin client over httpx. Pass `transport` (httpx.MockTransport) in tests."""

    def __init__(self, token: str | None = None, *, base_url: str = BASE_URL,
                 transport: httpx.BaseTransport | None = None,
                 timeout: float = DEFAULT_TIMEOUT_SECONDS, max_cost_usd: float | None = None) -> None:
        token = token if token is not None else os.getenv("TREG_TOKEN")
        if not (token or "").strip():
            raise TregConfigError("TREG_TOKEN is not set; treg lead search needs it "
                                  "(or use LEADS_SOURCE=tavily).")
        self.__token = (token or "").strip()
        self.max_cost_usd = max_cost_per_call_usd() if max_cost_usd is None else max_cost_usd
        if not math.isfinite(self.max_cost_usd) or self.max_cost_usd <= 0:
            raise TregConfigError(f"max_cost_usd must be above 0, not {self.max_cost_usd!r}.")
        self._http = httpx.Client(base_url=base_url, transport=transport, timeout=timeout)

    def __repr__(self) -> str:
        return f"TregClient(base_url={str(self._http.base_url)!r}, max_cost_usd={self.max_cost_usd})"

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> TregClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _scrub(self, text: str) -> str:
        """Defence in depth: an error text never carries the token, even if a server echoes it."""
        return text.replace(self.__token, "***") if self.__token else text

    def call(self, endpoint: str, params: Mapping[str, Any], *, idempotency_key: str | None = None,
             max_cost_usd: float | None = None) -> TregResult:
        """One request to `endpoint` with `params` as the JSON body. No retry."""
        if endpoint not in ALLOWED_ENDPOINTS:
            allowed = ", ".join(sorted(ALLOWED_ENDPOINTS))
            raise TregEndpointNotAllowed(f"treg endpoint {endpoint!r} is not allowed; allowed: {allowed}.",
                                         endpoint=endpoint, request_sent=False)
        key = idempotency_key or uuid.uuid4().hex
        cap = self.max_cost_usd if max_cost_usd is None else max_cost_usd
        if not math.isfinite(cap) or cap <= 0:
            raise TregConfigError(f"max_cost_usd must be above 0, not {cap!r}.", endpoint=endpoint,
                                  request_sent=False)
        headers = {
            "X-Treg-Token": self.__token,
            "X-Treg-Route-Max-Cost": f"{cap:.6f}".rstrip("0").rstrip("."),
            "Idempotency-Key": key,
            "Accept": "application/json",
        }
        try:
            response = self._http.post(f"/call/{endpoint}", json=dict(params), headers=headers)
        except httpx.TimeoutException:
            raise TregTimeout(f"treg {endpoint} timed out; it may have been charged. Repeat with "
                              f"idempotency key {key} to get the same result at no extra cost.",
                              endpoint=endpoint, idempotency_key=key, request_sent=True) from None
        except httpx.HTTPError as exc:
            # A failed connection sent nothing; any other transport error may
            # have happened after the request left, so its cost is unknown.
            sent = False if isinstance(exc, httpx.ConnectError) else None
            raise TregError(f"treg {endpoint} could not be reached: {self._scrub(type(exc).__name__)}",
                            endpoint=endpoint, idempotency_key=key, request_sent=sent) from None
        if response.status_code >= 400:
            raise self._error(endpoint, response, key)
        return self._result(endpoint, response, key)

    def _error(self, endpoint: str, response: httpx.Response, key: str) -> TregError:
        refused = response.headers.get("X-Treg-Error") == "1"
        code = response.headers.get("X-Treg-Error-Code") if refused else None
        message = ""
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, Mapping):
            for name in ("message", "error", "detail"):
                value = body.get(name)
                if isinstance(value, Mapping):
                    value = value.get("message") or value.get("detail")
                if isinstance(value, str) and value.strip():
                    message = value.strip()
                    break
            if not code and refused and isinstance(body.get("code"), str):
                code = body["code"]
        if not message:
            message = response.text.strip()[:300] or response.reason_phrase
        cls: type[TregError]
        if refused:
            cls = _CODE_CLASSES.get(code or "", TregRefused)
        elif response.status_code == 429:
            cls = TregRateLimited
        else:
            cls = TregProviderError
        who = "treg refused" if refused else "the provider behind treg failed"
        text = f"{who} {endpoint} (HTTP {response.status_code}{', ' + code if code else ''}): {message}"
        cost = _cost_header(response)
        if cost is None and code == "route_max_cost":
            cost = 0.0  # treg documents a refused dearer route as not charged
        return cls(self._scrub(text), endpoint=endpoint, status=response.status_code, code=code,
                   retry_after=_retry_after(response), refused_by_treg=refused, idempotency_key=key,
                   request_sent=True, cost_usd=cost)

    def _result(self, endpoint: str, response: httpx.Response, key: str) -> TregResult:
        try:
            body = response.json()
        except ValueError:
            raise TregProviderError(f"treg {endpoint} returned a body that is not JSON.", endpoint=endpoint,
                                    status=response.status_code, idempotency_key=key, request_sent=True,
                                    cost_usd=_cost_header(response)) from None
        body = body if isinstance(body, Mapping) else {"output": body}
        found_meta = body.get("_treg")
        meta: Mapping[str, Any] = found_meta if isinstance(found_meta, Mapping) else {}
        replayed = response.headers.get("X-Treg-Idempotent-Replay", "").lower() == "true"
        try:
            micro = int(response.headers["X-Treg-Cost-Micro"])
        except (KeyError, ValueError):
            micro = None
        if micro is not None and micro >= 0:
            cost, reported = micro / 1_000_000, True
        elif micro is None and replayed:
            cost, reported = 0.0, True  # a replay is free (DECISIONS.md, "treg.to")
        else:
            # Missing or unusable header: the call may have been charged, and 0.0
            # would let it slip past the budget. The estimate stands in for it.
            cost, reported = ESTIMATED_COST_USD[endpoint], False
        output = body.get("output")
        lists = [v for v in output.values() if isinstance(v, list)] if isinstance(output, Mapping) else []
        empty = (response.headers.get("X-Treg-Result-State") == "empty"
                 or output in (None, [], {})
                 or (bool(lists) and all(not v for v in lists)))
        served_by = (response.headers.get("X-Treg-Served-By") or _text(meta.get("served_by"))
                     or _text(meta.get("provider")))
        return TregResult(
            endpoint=endpoint, output=output, raw=body.get("raw"), cost_usd=cost,
            call_id=response.headers.get("X-Treg-Call-Id") or _text(meta.get("call_id")),
            served_by=served_by, cached=response.headers.get("X-Treg-Cache", "").lower() == "hit",
            empty=empty, replayed=replayed, idempotency_key=key, cost_reported=reported)

    # ---- typed convenience methods ---------------------------------------
    # They drop the call's cost; a caller that counts money uses call() and
    # the *_from parsers, or reads ESTIMATED_COST_USD for its reservation.

    def find_places(self, q: str, *, country: str = "us", language: str = "en",
                    idempotency_key: str | None = None) -> list[Place]:
        """Business listings for `q`. Drops the call's cost: code that counts
        money must use call(MAPS, ...) and places_from() instead."""
        result = self.call(MAPS, {"q": q, "country": country, "language": language},
                           idempotency_key=idempotency_key)
        return places_from(result)

    def search(self, q: str, *, limit: int = 10, contents: bool = False,
               idempotency_key: str | None = None) -> list[SearchResult]:
        """Web search results for `q`. Drops the call's cost: code that counts
        money must use call(WEB_SEARCH, ...) and search_results_from() instead."""
        result = self.call(WEB_SEARCH, {"q": q, "limit": limit, "contents": contents},
                           idempotency_key=idempotency_key)
        return search_results_from(result)

    def extract(self, url: str, *, idempotency_key: str | None = None) -> list[Page]:
        """The pages read from `url`. Drops the call's cost: code that counts
        money must use call(WEB_EXTRACT, ...) and pages_from() instead."""
        result = self.call(WEB_EXTRACT, {"url": url}, idempotency_key=idempotency_key)
        return pages_from(result, requested_url=url)
