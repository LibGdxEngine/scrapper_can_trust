"""Video generation: OpenRouter (asynchronous jobs) or a fake. Chosen by VIDEO_PROVIDER.

No goal uses video yet; the adapter is complete so a future goal (the
spec-only promo video) only has to call it.

OpenRouter API (DECISIONS.md, "OpenRouter"): `POST /api/v1/videos` returns 202
with `id`, `polling_url` and `status`; `GET` the polling URL until the status
is final (`completed`, `failed`, `cancelled`, `expired`); a completed job has
`unsigned_urls` and `usage.cost`. A failed job may still be charged, so its
cost is carried on the error.

The API key is sent only to OpenRouter's own hosts. The polling and download
URLs come from the response, and following one to another host with the key
attached would hand the key to whoever runs that host.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urljoin, urlparse

import httpx

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv below)
from marketing.providers.image import (
    NOT_SENT_ERRORS,
    OPENROUTER_BASE_URL,
    MediaConfigError,
    MediaProviderError,
    api_key,
    error_message,
    non_negative_float,
    usage_cost,
)

FINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "expired"})
DEFAULT_VIDEO_ESTIMATED_USD = 2.00
DEFAULT_MAX_POLLS = 60
DEFAULT_POLL_SECONDS = 10.0


class VideoJobFailed(MediaProviderError):
    """The job ended failed, cancelled or expired. A failed job may still be charged.

    cost_usd is the cost OpenRouter reported for the job, or None when it
    reported none: None means unknown, not free. Settle the reservation with
    the estimate (the provider's estimated_usd); do not release it and do not
    record $0. request_sent is always True (the job was submitted).
    """

    def __init__(self, message: str, *, job_id: str, final_status: str,
                 cost_usd: float | None = None) -> None:
        super().__init__(message, cost_usd=cost_usd, request_sent=True)
        self.job_id = job_id
        self.final_status = final_status


class VideoNotReady(MediaProviderError):
    """The bounded number of polls ran out. The job may still finish: poll job_id later.

    The job was submitted, so it may be charged: cost_usd is the cost reported
    so far, or None (unknown, usually). None means: settle the reservation
    with the estimate (estimated_usd), do not release it; a later poll of
    job_id can tell the real cost. request_sent is always True.
    """

    def __init__(self, message: str, *, job_id: str, last_status: str, cost_usd: float | None = None) -> None:
        super().__init__(message, cost_usd=cost_usd, request_sent=True)
        self.job_id = job_id
        self.last_status = last_status


@dataclass(frozen=True)
class VideoJob:
    id: str
    status: str
    polling_url: str | None = None
    urls: tuple[str, ...] = ()
    cost_usd: float | None = None
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def final(self) -> bool:
        return self.status in FINAL_STATUSES


@dataclass(frozen=True)
class GeneratedVideo:
    data: bytes
    media_type: str
    cost_usd: float
    model: str
    cost_reported: bool
    job_id: str


class VideoProvider(Protocol):
    model: str
    estimated_usd: float

    def generate(self, prompt: str, *, duration: int | None = None, resolution: str | None = None,
                 aspect_ratio: str | None = None) -> GeneratedVideo: ...


def video_estimated_usd() -> float:
    """VIDEO_ESTIMATED_USD (default 2.00): the per-video estimate used for reservations, read now."""
    return non_negative_float("VIDEO_ESTIMATED_USD", os.getenv("VIDEO_ESTIMATED_USD"),
                           DEFAULT_VIDEO_ESTIMATED_USD)


def _job(payload: Any, fallback_id: str = "") -> VideoJob:
    if not isinstance(payload, dict):
        raise MediaProviderError("OpenRouter returned a video job that is not a JSON object.")
    job_id = str(payload.get("id") or fallback_id)
    if not job_id:
        raise MediaProviderError("OpenRouter returned a video job without an id.")
    urls = payload.get("unsigned_urls") or []
    error = payload.get("error")
    if isinstance(error, dict):
        error = error.get("message")
    return VideoJob(id=job_id, status=str(payload.get("status") or "unknown"),
                    polling_url=payload.get("polling_url") or None,
                    urls=tuple(u for u in urls if isinstance(u, str)) if isinstance(urls, list) else (),
                    cost_usd=usage_cost(payload), error=str(error) if error else None, raw=payload)


class OpenRouterVideos:
    """OpenRouter video jobs: submit, poll, download, and generate() over them with bounded polling."""

    def __init__(self, model: str, *, key: str | None = None, base_url: str = OPENROUTER_BASE_URL,
                 transport: httpx.BaseTransport | None = None, timeout: float = 120.0,
                 sleep: Callable[[float], None] = time.sleep, max_polls: int = DEFAULT_MAX_POLLS,
                 poll_seconds: float = DEFAULT_POLL_SECONDS, estimated_usd: float | None = None) -> None:
        if not (model or "").strip():
            raise MediaConfigError("VIDEO_MODEL is not set; name an OpenRouter video model, "
                                   "e.g. VIDEO_MODEL=google/veo-3.1.")
        if max_polls < 1:
            raise ValueError("max_polls must be at least 1.")
        self.model = model.strip()
        self.__key = key if key is not None else api_key()
        self.base_url = base_url.rstrip("/") + "/"
        self.sleep = sleep
        self.max_polls = max_polls
        self.poll_seconds = poll_seconds
        self.estimated_usd = video_estimated_usd() if estimated_usd is None else estimated_usd
        self._http = httpx.Client(transport=transport, timeout=timeout, follow_redirects=False)

    def __repr__(self) -> str:
        return f"OpenRouterVideos(model={self.model!r})"

    def close(self) -> None:
        self._http.close()

    def _headers(self, url: str) -> dict[str, str]:
        """The bearer key, only for OpenRouter's own hosts (see the module docstring)."""
        host = (urlparse(url).hostname or "").lower()
        if host == "openrouter.ai" or host.endswith(".openrouter.ai") \
                or host == (urlparse(self.base_url).hostname or "").lower():
            return {"Authorization": f"Bearer {self.__key}"}
        return {}

    def _request(self, method: str, url: str, *, paid: bool = False, **kwargs: Any) -> httpx.Response:
        """One request. Any answer outside 2xx raises, a 3xx included: redirects
        are not followed (the key must not travel to another host), and a 3xx
        read as success would be a video of zero bytes. The message names the
        status, never the key or the URL (a signed URL's query is a credential).

        paid: this request is the one that is charged (the submit); its errors
        then say whether it left (MediaProviderError.request_sent).
        """
        try:
            response = self._http.request(method, url, headers=self._headers(url), **kwargs)
        except NOT_SENT_ERRORS as exc:
            raise MediaProviderError(f"OpenRouter could not be reached ({type(exc).__name__}).") from None
        except httpx.TimeoutException:
            raise MediaProviderError(f"OpenRouter video {method} timed out.", request_sent=paid) from None
        except httpx.HTTPError as exc:
            raise MediaProviderError(f"OpenRouter video {method} failed ({type(exc).__name__}).",
                                     request_sent=paid) from None
        status = response.status_code
        if 300 <= status < 400:
            raise MediaProviderError(f"OpenRouter answered the video {method} with a redirect "
                                     f"(HTTP {status}), which is not followed: the request has no result.",
                                     status=status, request_sent=paid)
        if not 200 <= status < 300:
            raise MediaProviderError(f"OpenRouter refused the video request (HTTP {status}): "
                                     f"{error_message(response, self.__key)}", status=status,
                                     request_sent=paid)
        return response

    def submit(self, prompt: str, *, duration: int | None = None, resolution: str | None = None,
               aspect_ratio: str | None = None, seed: int | None = None) -> VideoJob:
        body: dict[str, Any] = {"model": self.model, "prompt": prompt}
        for name, value in (("duration", duration), ("resolution", resolution),
                            ("aspect_ratio", aspect_ratio), ("seed", seed)):
            if value is not None:
                body[name] = value
        response = self._request("POST", urljoin(self.base_url, "videos"), paid=True, json=body)
        try:
            return _job(response.json())
        except ValueError:
            raise MediaProviderError("OpenRouter returned a video job that is not JSON.",
                                     request_sent=True) from None
        except MediaProviderError as exc:
            exc.request_sent = True  # the submit was answered: a job may exist and be charged
            raise

    def poll(self, job: VideoJob | str) -> VideoJob:
        """The job's current state (one request)."""
        if isinstance(job, str):
            job = VideoJob(id=job, status="unknown")
        url = urljoin(self.base_url, job.polling_url) if job.polling_url else \
            urljoin(self.base_url, f"videos/{job.id}")
        response = self._request("GET", url)
        try:
            return _job(response.json(), fallback_id=job.id)
        except ValueError:
            raise MediaProviderError("OpenRouter returned a video status that is not JSON.") from None

    def download(self, job: VideoJob) -> tuple[bytes, str]:
        """(bytes, media type) of the first output of a completed job."""
        if job.status != "completed" or not job.urls:
            raise MediaProviderError(f"video job {job.id} has nothing to download (status {job.status}).")
        response = self._request("GET", job.urls[0])
        if not response.content:
            raise MediaProviderError(f"video job {job.id}: the download answered HTTP {response.status_code} "
                                     "with an empty body.", status=response.status_code)
        media_type = response.headers.get("Content-Type", "video/mp4").split(";")[0].strip() or "video/mp4"
        return response.content, media_type

    def generate(self, prompt: str, *, duration: int | None = None, resolution: str | None = None,
                 aspect_ratio: str | None = None) -> GeneratedVideo:
        """Submit, poll at most max_polls times (sleeping poll_seconds between), download.

        Every error after the submit was answered carries request_sent=True and
        the job's reported cost, or None (see MediaProviderError).
        """
        job = self.submit(prompt, duration=duration, resolution=resolution, aspect_ratio=aspect_ratio)
        try:
            for _ in range(self.max_polls):
                if job.final:
                    break
                self.sleep(self.poll_seconds)
                job = self.poll(job)
            if not job.final:
                raise VideoNotReady(f"video job {job.id} was still {job.status!r} after {self.max_polls} "
                                    "polls; poll it again later.", job_id=job.id, last_status=job.status,
                                    cost_usd=job.cost_usd)
            if job.status != "completed":
                raise VideoJobFailed(f"video job {job.id} ended {job.status}"
                                     f"{': ' + job.error if job.error else ''}.", job_id=job.id,
                                     final_status=job.status, cost_usd=job.cost_usd)
            data, media_type = self.download(job)
        except MediaProviderError as exc:
            # A poll or download error after a submitted job: the job may be charged.
            exc.request_sent = True
            if exc.cost_usd is None:
                exc.cost_usd = job.cost_usd
            raise
        reported = job.cost_usd is not None
        return GeneratedVideo(data=data, media_type=media_type,
                              cost_usd=job.cost_usd if job.cost_usd is not None else self.estimated_usd,
                              model=self.model, cost_reported=reported, job_id=job.id)


class FakeVideos:
    """A few bytes with an MP4 `ftyp` header, free and deterministic. Not a playable video."""

    model = "fake"

    def __init__(self) -> None:
        self.estimated_usd = 0.0

    def generate(self, prompt: str, *, duration: int | None = None, resolution: str | None = None,
                 aspect_ratio: str | None = None) -> GeneratedVideo:
        body = prompt.encode("utf-8")[:64]
        data = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + body
        return GeneratedVideo(data=data, media_type="video/mp4", cost_usd=0.0, model=self.model,
                              cost_reported=True, job_id="fake")


def video_provider(*, transport: httpx.BaseTransport | None = None,
                   sleep: Callable[[float], None] = time.sleep) -> VideoProvider:
    """The provider named by VIDEO_PROVIDER (`openrouter` or `fake`), read now. No silent default."""
    choice = (os.getenv("VIDEO_PROVIDER") or "").strip().lower()
    if choice == "openrouter":
        return OpenRouterVideos((os.getenv("VIDEO_MODEL") or "").strip(), transport=transport, sleep=sleep)
    if choice == "fake":
        return FakeVideos()
    if not choice:
        raise MediaConfigError("VIDEO_PROVIDER is not set. Set VIDEO_PROVIDER=openrouter (real video, "
                               "with VIDEO_MODEL and OPENROUTER_API_KEY) or VIDEO_PROVIDER=fake "
                               "(placeholder bytes, free).")
    raise MediaConfigError(f"VIDEO_PROVIDER={choice!r} is not known; use 'openrouter' or 'fake'.")
