"""Offline tests: image and video providers (marketing/providers/image.py, video.py)."""

import json
import struct
import zlib
from pathlib import Path

import httpx
import pytest

from conftest import SENTINEL_KEYS
from marketing.providers.image import (
    FakeImages,
    GeneratedImage,
    MediaConfigError,
    MediaProviderError,
    OpenRouterImages,
    image_provider,
)
from marketing.providers.video import (
    FakeVideos,
    OpenRouterVideos,
    VideoJobFailed,
    VideoNotReady,
    video_provider,
)

FIXTURES = Path(__file__).parent / "fixtures" / "providers"
KEY = SENTINEL_KEYS["OPENROUTER_API_KEY"]
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("IMAGE_PROVIDER", "IMAGE_MODEL", "IMAGE_ESTIMATED_USD", "VIDEO_PROVIDER", "VIDEO_MODEL",
                 "VIDEO_ESTIMATED_USD"):
        monkeypatch.delenv(name, raising=False)


def read_png(data: bytes) -> tuple[int, int, bytes]:
    """(width, height, decompressed pixel rows) of a PNG, checking each chunk's CRC."""
    assert data.startswith(PNG_SIGNATURE)
    pos, width, height, idat, kinds = 8, 0, 0, b"", []
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        kind, payload = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])
        assert crc == zlib.crc32(kind + payload) & 0xFFFFFFFF, kind
        kinds.append(kind)
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", payload[:10])
            assert (depth, colour) == (8, 2)
        elif kind == b"IDAT":
            idat += payload
        pos += 12 + length
    assert kinds[0] == b"IHDR" and kinds[-1] == b"IEND"
    return width, height, zlib.decompress(idat)


def recorder(responses):
    """A mock transport that answers from `responses` (a list, used in order) and keeps the requests."""
    seen: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        return answer(request) if callable(answer) else answer

    return httpx.MockTransport(handler), seen


# ---- images ----------------------------------------------------------------

def test_openrouter_image_request_and_decoding():
    transport, seen = recorder([httpx.Response(200, json=fixture("openrouter_image.json"))])
    image = OpenRouterImages("google/gemini-2.5-flash-image", transport=transport).generate(
        "a cup of coffee, no text", aspect_ratio="4:3", output_format="png")
    (request,) = seen
    assert str(request.url) == "https://openrouter.ai/api/v1/images"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body == {"model": "google/gemini-2.5-flash-image", "prompt": "a cup of coffee, no text", "n": 1,
                    "response_format": "b64_json", "aspect_ratio": "4:3", "output_format": "png"}
    assert image.data.startswith(PNG_SIGNATURE) and read_png(image.data)[:2] == (4, 3)
    assert image.media_type == "image/png"
    assert image.cost_usd == pytest.approx(0.04) and image.cost_reported


def test_image_without_reported_cost_is_charged_the_estimate(monkeypatch):
    transport, _ = recorder([httpx.Response(200, json=fixture("openrouter_image_no_cost.json"))])
    image = OpenRouterImages("m/x", transport=transport).generate("p")
    assert image.cost_usd == pytest.approx(0.10) and not image.cost_reported
    monkeypatch.setenv("IMAGE_ESTIMATED_USD", "0.3")
    transport, _ = recorder([httpx.Response(200, json=fixture("openrouter_image_no_cost.json"))])
    assert OpenRouterImages("m/x", transport=transport).generate("p").cost_usd == pytest.approx(0.3)


def test_image_errors_are_named_and_never_carry_the_key():
    body = {"error": {"message": f"Insufficient credits for key {KEY}", "code": 402}}
    transport, _ = recorder([httpx.Response(402, json=body)])
    client = OpenRouterImages("m/x", transport=transport)
    with pytest.raises(MediaProviderError) as caught:
        client.generate("p")
    assert caught.value.status == 402 and "Insufficient credits" in str(caught.value)
    assert KEY not in str(caught.value) and KEY not in repr(caught.value) and KEY not in repr(client)


def test_image_bytes_that_are_not_an_image_are_refused():
    body = fixture("openrouter_image.json")
    body["data"][0]["b64_json"] = "bm90IGFuIGltYWdl"  # "not an image"
    transport, _ = recorder([httpx.Response(200, json=body)])
    with pytest.raises(MediaProviderError, match="not a PNG"):
        OpenRouterImages("m/x", transport=transport).generate("p")


def test_fake_image_is_a_valid_png_of_the_stated_size():
    image = FakeImages().generate("سوق القهوة")
    assert isinstance(image, GeneratedImage) and image.cost_usd == 0.0 and image.media_type == "image/png"
    width, height, pixels = read_png(image.data)
    assert (width, height) == (1024, 1024)
    assert len(pixels) == height * (1 + 3 * width)
    assert FakeImages().generate("سوق القهوة").data == image.data  # deterministic
    assert FakeImages().generate("another prompt").data != image.data
    wide = read_png(FakeImages().generate("x", aspect_ratio="16:9").data)
    tall = read_png(FakeImages().generate("x", aspect_ratio="9:16").data)
    assert wide[:2] == (1820, 1024) and tall[:2] == (1024, 1820)


def test_image_provider_has_no_silent_default(monkeypatch):
    with pytest.raises(MediaConfigError) as caught:
        image_provider()
    assert "openrouter" in str(caught.value) and "fake" in str(caught.value)
    monkeypatch.setenv("IMAGE_PROVIDER", "fake")
    assert isinstance(image_provider(), FakeImages)
    monkeypatch.setenv("IMAGE_PROVIDER", "openrouter")
    with pytest.raises(MediaConfigError, match="IMAGE_MODEL"):
        image_provider()
    monkeypatch.setenv("IMAGE_MODEL", "google/gemini-2.5-flash-image")
    provider = image_provider()
    assert isinstance(provider, OpenRouterImages) and provider.model == "google/gemini-2.5-flash-image"
    monkeypatch.setenv("IMAGE_PROVIDER", "dalle")
    with pytest.raises(MediaConfigError, match="not known"):
        image_provider()


# ---- video -----------------------------------------------------------------

VIDEO_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16


def video_client(responses, **kwargs):
    transport, seen = recorder(responses)
    sleeps: list[float] = []
    client = OpenRouterVideos("google/veo-3.1", transport=transport, sleep=sleeps.append, **kwargs)
    return client, seen, sleeps


def test_video_submits_polls_to_completion_and_downloads():
    client, seen, sleeps = video_client([
        httpx.Response(202, json=fixture("openrouter_video_submit.json")),
        httpx.Response(200, json=fixture("openrouter_video_in_progress.json")),
        httpx.Response(200, json=fixture("openrouter_video_completed.json")),
        httpx.Response(200, content=VIDEO_BYTES, headers={"Content-Type": "video/mp4"}),
    ], poll_seconds=5)
    video = client.generate("a coffee shop at dawn", duration=8, aspect_ratio="9:16")
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/api/v1/videos"), ("GET", "/api/v1/videos/vid_123"), ("GET", "/api/v1/videos/vid_123"),
        ("GET", "/api/v1/videos/vid_123/content")]
    assert json.loads(seen[0].content) == {"model": "google/veo-3.1", "prompt": "a coffee shop at dawn",
                                           "duration": 8, "aspect_ratio": "9:16"}
    assert all(r.headers["Authorization"] == f"Bearer {KEY}" for r in seen)
    assert sleeps == [5, 5]
    assert video.data == VIDEO_BYTES and video.media_type == "video/mp4"
    assert video.cost_usd == pytest.approx(1.75) and video.cost_reported and video.job_id == "vid_123"


def test_video_polling_is_bounded():
    client, seen, sleeps = video_client([
        httpx.Response(202, json=fixture("openrouter_video_submit.json")),
        httpx.Response(200, json=fixture("openrouter_video_in_progress.json")),
    ], max_polls=3)
    with pytest.raises(VideoNotReady) as caught:
        client.generate("p")
    assert caught.value.job_id == "vid_123" and caught.value.last_status == "in_progress"
    assert len(seen) == 1 + 3 and len(sleeps) == 3


def test_failed_video_job_is_reported_with_its_cost():
    client, seen, _ = video_client([
        httpx.Response(202, json=fixture("openrouter_video_submit.json")),
        httpx.Response(200, json=fixture("openrouter_video_failed.json")),
    ])
    with pytest.raises(VideoJobFailed) as caught:
        client.generate("p")
    assert caught.value.final_status == "failed" and caught.value.cost_usd == pytest.approx(0.5)
    assert "content policy" in str(caught.value)
    assert len(seen) == 2  # no download of a failed job


def test_video_key_is_not_sent_to_another_host():
    completed = fixture("openrouter_video_completed.json")
    completed["unsigned_urls"] = ["https://cdn.example/v/vid_123.mp4"]
    client, seen, _ = video_client([
        httpx.Response(202, json={**fixture("openrouter_video_submit.json"), "status": "completed",
                                  "unsigned_urls": completed["unsigned_urls"], "usage": {"cost": 1.0}}),
        httpx.Response(200, content=VIDEO_BYTES),
    ])
    client.generate("p")
    assert seen[-1].url.host == "cdn.example" and "Authorization" not in seen[-1].headers


def test_video_error_never_carries_the_key():
    client, _, _ = video_client([httpx.Response(401, json={"error": {"message": f"bad key {KEY}"}})])
    with pytest.raises(MediaProviderError) as caught:
        client.submit("p")
    assert caught.value.status == 401 and KEY not in str(caught.value) and KEY not in repr(client)


def test_fake_video_and_video_provider_factory(monkeypatch):
    video = FakeVideos().generate("p")
    assert video.data[4:8] == b"ftyp" and video.cost_usd == 0.0
    with pytest.raises(MediaConfigError) as caught:
        video_provider()
    assert "openrouter" in str(caught.value) and "fake" in str(caught.value)
    monkeypatch.setenv("VIDEO_PROVIDER", "fake")
    assert isinstance(video_provider(), FakeVideos)
    monkeypatch.setenv("VIDEO_PROVIDER", "openrouter")
    with pytest.raises(MediaConfigError, match="VIDEO_MODEL"):
        video_provider()
    monkeypatch.setenv("VIDEO_MODEL", "google/veo-3.1")
    assert isinstance(video_provider(), OpenRouterVideos)


# ---- money on errors: never $0, never dropped ---------------------------------------------

def failing_transport(error: Exception) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error
    return httpx.MockTransport(handler)


def test_image_error_before_any_request_was_sent_says_nothing_was_sent():
    client = OpenRouterImages("m/x", transport=failing_transport(httpx.ConnectError("refused")))
    with pytest.raises(MediaProviderError) as caught:
        client.generate("p")
    assert caught.value.request_sent is False and caught.value.cost_usd is None
    with pytest.raises(MediaConfigError):  # configuration: unchanged, raised before any request
        OpenRouterImages("")


@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("cut")])
def test_image_transport_error_after_sending_may_be_charged(error):
    client = OpenRouterImages("m/x", transport=failing_transport(error))
    with pytest.raises(MediaProviderError) as caught:
        client.generate("p")
    assert caught.value.request_sent is True and caught.value.cost_usd is None


def _image_body(b64: str | None = None, cost: float | None = None) -> dict:
    body = fixture("openrouter_image.json")
    if b64 is not None:
        body["data"][0]["b64_json"] = b64
    if cost is None:
        body.pop("usage", None)
    else:
        body["usage"] = {"cost": cost}
    return body


@pytest.mark.parametrize(("response", "cost"), [
    (httpx.Response(200, json=_image_body("bm90IGFuIGltYWdl", cost=0.04)), 0.04),   # not an image, cost known
    (httpx.Response(200, json=_image_body("bm90IGFuIGltYWdl")), None),              # not an image, no cost
    (httpx.Response(200, json=_image_body("%%%not base64%%%", cost=0.05)), 0.05),   # undecodable
    (httpx.Response(200, json={"data": [], "usage": {"cost": 0.02}}), 0.02),        # no image
    (httpx.Response(200, text="<html>gateway</html>"), None),                       # not JSON
    (httpx.Response(500, json={"error": {"message": "boom"}}), None),               # refused
])
def test_image_error_after_the_request_left_carries_its_cost(response, cost):
    transport, _ = recorder([response])
    with pytest.raises(MediaProviderError) as caught:
        OpenRouterImages("m/x", transport=transport).generate("p")
    assert caught.value.request_sent is True
    assert caught.value.cost_usd == (pytest.approx(cost) if cost is not None else None)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_video_redirect_on_poll_is_an_error_not_an_empty_success(status):
    location = f"https://evil.example/steal?sig=SECRET{status}"
    client, seen, _ = video_client([
        httpx.Response(202, json=fixture("openrouter_video_submit.json")),
        httpx.Response(status, headers={"Location": location}),
    ])
    with pytest.raises(MediaProviderError) as caught:
        client.generate("p")
    message = str(caught.value)
    assert caught.value.status == status and f"HTTP {status}" in message
    assert KEY not in message and "SECRET" not in message and "evil.example" not in message
    assert caught.value.request_sent is True  # the job was submitted
    assert all(r.url.host != "evil.example" for r in seen)


@pytest.mark.parametrize("status", [302, 204, 199])
def test_video_download_outside_2xx_or_empty_is_an_error(status):
    completed = fixture("openrouter_video_completed.json")
    completed["unsigned_urls"] = ["https://cdn.example/v/vid_123.mp4?X-Amz-Signature=SECRETSIG"]
    client, _, _ = video_client([
        httpx.Response(202, json={**fixture("openrouter_video_submit.json"), "status": "completed",
                                  "unsigned_urls": completed["unsigned_urls"], "usage": {"cost": 1.25}}),
        httpx.Response(status, headers={"Location": "https://other.example/x?sig=SECRETSIG"}),
    ])
    with pytest.raises(MediaProviderError) as caught:
        client.generate("p")
    message = str(caught.value)
    assert f"HTTP {status}" in message and "SECRETSIG" not in message and KEY not in message
    assert caught.value.request_sent is True and caught.value.cost_usd == pytest.approx(1.25)


def test_video_download_with_an_empty_body_is_an_error():
    client, _, _ = video_client([
        httpx.Response(202, json={**fixture("openrouter_video_submit.json"), "status": "completed",
                                  "unsigned_urls": ["https://openrouter.ai/api/v1/videos/vid_123/content"]}),
        httpx.Response(200, content=b""),
    ])
    with pytest.raises(MediaProviderError, match="empty body") as caught:
        client.generate("p")
    assert caught.value.request_sent is True and caught.value.cost_usd is None


def test_failed_video_job_with_unknown_cost_is_none_not_zero():
    failed = {k: v for k, v in fixture("openrouter_video_failed.json").items() if k != "usage"}
    client, _, _ = video_client([httpx.Response(202, json=fixture("openrouter_video_submit.json")),
                                 httpx.Response(200, json=failed)])
    with pytest.raises(VideoJobFailed) as caught:
        client.generate("p")
    assert caught.value.cost_usd is None and caught.value.job_id == "vid_123"
    assert caught.value.request_sent is True
    assert "estimate" in VideoJobFailed.__doc__ and "None" in VideoJobFailed.__doc__


def test_video_not_ready_carries_job_id_and_cost():
    client, _, _ = video_client([httpx.Response(202, json=fixture("openrouter_video_submit.json")),
                                 httpx.Response(200, json=fixture("openrouter_video_in_progress.json"))],
                                max_polls=1)
    with pytest.raises(VideoNotReady) as caught:
        client.generate("p")
    assert caught.value.job_id == "vid_123" and caught.value.cost_usd is None and caught.value.request_sent
    assert "estimate" in VideoNotReady.__doc__ and "None" in VideoNotReady.__doc__
    in_progress = {**fixture("openrouter_video_in_progress.json"), "usage": {"cost": 0.4}}
    client, _, _ = video_client([httpx.Response(202, json=fixture("openrouter_video_submit.json")),
                                 httpx.Response(200, json=in_progress)], max_polls=1)
    with pytest.raises(VideoNotReady) as caught:
        client.generate("p")
    assert caught.value.cost_usd == pytest.approx(0.4)


def test_video_submit_that_never_left_says_so():
    transport = failing_transport(httpx.ConnectError("refused"))
    client = OpenRouterVideos("google/veo-3.1", transport=transport, sleep=lambda s: None)
    with pytest.raises(MediaProviderError) as caught:
        client.generate("p")
    assert caught.value.request_sent is False
