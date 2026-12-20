"""Ground rules of the repo, checked: env names are documented, tests stay offline."""

import re
import socket
from pathlib import Path

import pytest

from conftest import ROOT, SENTINEL_KEYS, NetworkBlocked

# Every way this codebase reads an environment variable by a literal name.
# Names built at run time (GOAL_MODEL__<KEY>) are documented by their prefix
# and are listed in DYNAMIC_PREFIXES.
ENV_READ = re.compile(
    r"""(?:os\.getenv\(|os\.environ\.get\(|os\.environ\[|from_env\(|secret_from_env\(|env_(?:str|int|float|bool)\()"""
    r"""\s*["']([A-Z][A-Z0-9_]*)["']"""
)
DYNAMIC_PREFIXES = ("GOAL_MODEL__",)


def env_names_read_by_code() -> dict[str, str]:
    """Map each env name read in marketing/ and run.py to the first file reading it."""
    found: dict[str, str] = {}
    files = [ROOT / "run.py", *sorted((ROOT / "marketing").rglob("*.py"))]
    for path in files:
        for name in ENV_READ.findall(path.read_text(encoding="utf-8")):
            found.setdefault(name, str(path.relative_to(ROOT)))
    return found


def env_names_in_example() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]*)=", text, flags=re.MULTILINE))


def test_every_env_name_the_code_reads_is_in_env_example():
    documented = env_names_in_example()
    missing = {name: where for name, where in env_names_read_by_code().items() if name not in documented}
    assert not missing, f"add these to .env.example: {missing}"


def test_env_scan_sees_the_known_settings():
    # Guards the regex itself: if it stops matching, the test above passes on nothing.
    found = env_names_read_by_code()
    for name in ("RESEARCH_MODEL", "MARKETING_WEB_DB", "MARKETING_MAX_USD_PER_REQUEST", "TAVILY_MAX_RESULTS"):
        assert name in found


def test_dynamic_prefixes_are_documented():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for prefix in DYNAMIC_PREFIXES:
        assert prefix in text


def test_env_example_holds_no_secret_values():
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        match = re.match(r"^#?\s*([A-Z][A-Z0-9_]*)=(.*)$", line)
        # TOKEN but not TOKENS: GOAL_MAX_TOKENS is a number of tokens, not a secret.
        if match and re.search(r"KEY|TOKEN(?!S)|SECRET|PASSWORD", match.group(1)):
            assert match.group(2).strip() == "", f"{match.group(1)} must be empty in .env.example"


def test_provider_keys_are_sentinels_in_tests():
    import os

    for name, value in SENTINEL_KEYS.items():
        assert os.environ[name] == value


def test_blocking_connection_to_the_internet_is_refused(no_network):
    with pytest.raises(NetworkBlocked), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.connect(("93.184.216.34", 80))
    assert no_network == ["93.184.216.34"]
    no_network.clear()  # the attempt was the point of this test


def test_host_name_lookup_is_refused(no_network):
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("example.com", 443)
    no_network.clear()


def test_httpx_request_to_the_internet_is_refused(no_network):
    import httpx

    with pytest.raises(Exception) as caught:
        httpx.get("https://example.com/", timeout=2)
    assert "offline tests may not connect" in str(caught.value) or isinstance(caught.value, NetworkBlocked)
    assert no_network, "the guard did not see the attempt"
    no_network.clear()


async def _async_get():
    import httpx

    async with httpx.AsyncClient(timeout=2) as client:
        await client.get("https://93.184.216.34/")


def test_async_connection_to_the_internet_is_refused(no_network):
    # asyncio on Windows connects through the proactor, not socket.connect.
    import asyncio

    with pytest.raises(Exception):  # noqa: B017  (httpx wraps the guard's error in its own type)
        asyncio.run(_async_get())
    assert no_network, "the guard did not see the attempt"
    no_network.clear()


def test_loopback_stays_open(no_network):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    try:
        with socket.create_connection(server.getsockname(), timeout=2):
            pass
    finally:
        server.close()
    assert no_network == []


def test_plan_copy_keeps_the_operating_rules():
    plan = (Path(ROOT) / "docs" / "goals-platform-plan.md").read_text(encoding="utf-8")
    assert "## 11. Operating Rules" in plan
    assert "Never send a real message, email, or post." in plan
