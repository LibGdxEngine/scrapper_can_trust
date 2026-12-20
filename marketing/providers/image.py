"""Image generation: OpenRouter, or a fake that draws a real PNG in code. Chosen by IMAGE_PROVIDER.

There is no silent default: with IMAGE_PROVIDER unset, image_provider() raises.
A placeholder image in a client's post must be a choice someone made, not
what happens when a setting is missing.

OpenRouter API (DECISIONS.md, "OpenRouter"): `POST /api/v1/images` with
`model`, `prompt`, `aspect_ratio`, `output_format`, `response_format`;
the image is `data[0].b64_json`, its cost `usage.cost` (USD). When the
response has no cost, the configured estimate (IMAGE_ESTIMATED_USD) is
charged and the image is marked `cost_reported=False`.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import math
import os
import struct
import zlib
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv below)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_IMAGE_ESTIMATED_USD = 0.10
FAKE_SHORT_SIDE = 1024
OUTPUT_FORMATS = ("png", "jpeg", "webp")


class MediaConfigError(RuntimeError):
    """An image or video provider is not configured (or configured wrongly)."""


class MediaProviderError(RuntimeError):
    """The provider refused or failed a request. Never carries the API key.

    Money (plan, "Prices fail closed": what may have been charged is never
    counted as $0 and never dropped):
    - request_sent False: the paid request never left (the host could not be
      reached, or the error came before the call). Nothing was charged: release
      the reservation.
    - request_sent True: the paid request (the image POST, the video submit)
      reached the provider, so it may have been charged. cost_usd is the cost
      the provider reported, or None when it is unknown: then settle the
      reservation with the estimate (the provider's estimated_usd); never
      release it and never record 0.
    A refused request (HTTP 4xx/5xx) counts as sent: the code cannot tell
    whether the provider charged for it.
    """

    def __init__(self, message: str, *, status: int | None = None, cost_usd: float | None = None,
                 request_sent: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.cost_usd = cost_usd
        self.request_sent = request_sent


# Transport errors raised before any byte of the request reached the provider.
NOT_SENT_ERRORS: tuple[type[Exception], ...] = (httpx.ConnectError, httpx.ConnectTimeout,
                                                httpx.UnsupportedProtocol)


@dataclass(frozen=True)
class GeneratedImage:
    data: bytes
    media_type: str
    cost_usd: float
    model: str
    cost_reported: bool  # False: cost_usd is the configured estimate, not the provider's figure


class ImageProvider(Protocol):
    model: str
    estimated_usd: float  # per image, for the runner's reservation before the call

    def generate(self, prompt: str, *, aspect_ratio: str = "1:1",
                 output_format: str = "png") -> GeneratedImage: ...


def image_estimated_usd() -> float:
    """IMAGE_ESTIMATED_USD (default 0.10): the per-image estimate used for reservations, read now."""
    return non_negative_float("IMAGE_ESTIMATED_USD", os.getenv("IMAGE_ESTIMATED_USD"),
                           DEFAULT_IMAGE_ESTIMATED_USD)


def non_negative_float(name: str, text: str | None, default: float) -> float:
    text = (text or "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise MediaConfigError(f"{name} must be a number, not {text!r}.") from None
    if not math.isfinite(value) or value < 0:
        raise MediaConfigError(f"{name} must be a number >= 0, not {text!r}.")
    return value


def sniff_media_type(data: bytes) -> str | None:
    """image/png, image/jpeg or image/webp from the file's first bytes, else None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def api_key() -> str:
    """OPENROUTER_API_KEY, read now; raises when it is missing."""
    key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
    if not key:
        raise MediaConfigError("OPENROUTER_API_KEY is not set; OpenRouter images and video need it.")
    return key


def usage_cost(payload: Any) -> float | None:
    """OpenRouter's `usage.cost` in USD, or None when the response does not carry a usable one."""
    usage = payload.get("usage") if isinstance(payload, dict) else None
    cost = usage.get("cost") if isinstance(usage, dict) else None
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0:
        return float(cost)
    return None


def error_message(response: httpx.Response, key: str) -> str:
    """The provider's error text (`error.message`, `message` or `detail`), never the key."""
    message = ""
    try:
        body: Any = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
        elif isinstance(error, str):
            message = error
        message = message or str(body.get("message") or body.get("detail") or "")
    message = (message or response.text.strip()[:300] or response.reason_phrase).strip()
    return message.replace(key, "***") if key else message


class OpenRouterImages:
    """OpenRouter image generation. One request per image, no retry (a retry can be charged twice)."""

    def __init__(self, model: str, *, key: str | None = None, base_url: str = OPENROUTER_BASE_URL,
                 transport: httpx.BaseTransport | None = None, timeout: float = 180.0,
                 estimated_usd: float | None = None) -> None:
        if not (model or "").strip():
            raise MediaConfigError("IMAGE_MODEL is not set; name an OpenRouter image model, "
                                   "e.g. IMAGE_MODEL=google/gemini-2.5-flash-image.")
        self.model = model.strip()
        self.__key = key if key is not None else api_key()
        self.estimated_usd = image_estimated_usd() if estimated_usd is None else estimated_usd
        self._http = httpx.Client(base_url=base_url, transport=transport, timeout=timeout)

    def __repr__(self) -> str:
        return f"OpenRouterImages(model={self.model!r})"

    def close(self) -> None:
        self._http.close()

    def generate(self, prompt: str, *, aspect_ratio: str = "1:1",
                 output_format: str = "png") -> GeneratedImage:
        if output_format not in OUTPUT_FORMATS:
            raise ValueError(f"output_format must be one of {OUTPUT_FORMATS}, not {output_format!r}.")
        body = {"model": self.model, "prompt": prompt, "n": 1, "response_format": "b64_json",
                "aspect_ratio": aspect_ratio, "output_format": output_format}
        try:
            response = self._http.post("/images", json=body,
                                       headers={"Authorization": f"Bearer {self.__key}"})
        except NOT_SENT_ERRORS as exc:
            raise MediaProviderError(f"OpenRouter could not be reached ({type(exc).__name__}); "
                                     "nothing was sent.") from None
        except httpx.TimeoutException:
            raise MediaProviderError("OpenRouter image request timed out; it may still be charged.",
                                     request_sent=True) from None
        except httpx.HTTPError as exc:
            raise MediaProviderError(f"OpenRouter image request failed ({type(exc).__name__}); "
                                     "it may still be charged.", request_sent=True) from None
        # From here on the request reached OpenRouter: every error carries what is
        # known of its cost (usually nothing, so None) and request_sent=True.
        payload: Any = None
        with contextlib.suppress(ValueError):  # a body that is not JSON: payload stays None
            payload = response.json()
        cost = usage_cost(payload)
        if response.status_code >= 400:
            raise MediaProviderError(f"OpenRouter refused the image (HTTP {response.status_code}): "
                                     f"{error_message(response, self.__key)}", status=response.status_code,
                                     cost_usd=cost, request_sent=True)
        try:
            item = payload["data"][0]
            data = base64.b64decode(item["b64_json"], validate=True)
        except (ValueError, KeyError, IndexError, TypeError, binascii.Error):
            raise MediaProviderError("OpenRouter returned no decodable image (data[0].b64_json).",
                                     status=response.status_code, cost_usd=cost, request_sent=True) from None
        sniffed = sniff_media_type(data)
        if sniffed is None:
            # Checked here so a broken file never reaches a client's post.
            raise MediaProviderError("OpenRouter returned bytes that are not a PNG, JPEG or WebP image.",
                                     status=response.status_code, cost_usd=cost, request_sent=True)
        return GeneratedImage(data=data, media_type=sniffed,
                              cost_usd=cost if cost is not None else self.estimated_usd,
                              model=self.model, cost_reported=cost is not None)


def _png(width: int, height: int, rows: list[bytes]) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + row for row in rows)  # filter type 0 (None) on every row
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def fake_size(aspect_ratio: str, short_side: int = FAKE_SHORT_SIDE) -> tuple[int, int]:
    """(width, height) with the short side `short_side`, e.g. "16:9" -> (1820, 1024)."""
    try:
        w_text, h_text = aspect_ratio.split(":")
        w, h = float(w_text), float(h_text)
    except ValueError:
        raise ValueError(f"aspect_ratio must look like '16:9', not {aspect_ratio!r}.") from None
    if w <= 0 or h <= 0:
        raise ValueError(f"aspect_ratio must be positive, not {aspect_ratio!r}.")
    if w >= h:
        return round(short_side * w / h), short_side
    return short_side, round(short_side * h / w)


class FakeImages:
    """A valid PNG drawn in code (two colour bands from the prompt's hash), free and deterministic.

    Always PNG: output_format is accepted for the protocol but a fake has no
    reason to imitate other encoders.
    """

    model = "fake"

    def __init__(self, short_side: int = FAKE_SHORT_SIDE) -> None:
        self.short_side = short_side
        self.estimated_usd = 0.0

    def generate(self, prompt: str, *, aspect_ratio: str = "1:1",
                 output_format: str = "png") -> GeneratedImage:
        width, height = fake_size(aspect_ratio, self.short_side)
        digest = hashlib.sha256(prompt.encode("utf-8")).digest()
        top = bytes(digest[0:3]) * width
        bottom = bytes(digest[3:6]) * width
        rows = [top if y < height // 2 else bottom for y in range(height)]
        return GeneratedImage(data=_png(width, height, rows), media_type="image/png", cost_usd=0.0,
                              model=self.model, cost_reported=True)


def image_provider(*, transport: httpx.BaseTransport | None = None) -> ImageProvider:
    """The provider named by IMAGE_PROVIDER (`openrouter` or `fake`), read now. No silent default."""
    choice = (os.getenv("IMAGE_PROVIDER") or "").strip().lower()
    if choice == "openrouter":
        return OpenRouterImages((os.getenv("IMAGE_MODEL") or "").strip(), transport=transport)
    if choice == "fake":
        return FakeImages()
    if not choice:
        raise MediaConfigError("IMAGE_PROVIDER is not set. Set IMAGE_PROVIDER=openrouter (real images, "
                               "with IMAGE_MODEL and OPENROUTER_API_KEY) or IMAGE_PROVIDER=fake "
                               "(placeholder images, free).")
    raise MediaConfigError(f"IMAGE_PROVIDER={choice!r} is not known; use 'openrouter' or 'fake'.")
