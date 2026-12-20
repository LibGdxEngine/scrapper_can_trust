"""Shared setup for the offline tests: import paths, dummy API keys, no network.

The offline tests never call a real API. The dummy keys only satisfy the
constructors of ChatAnthropic and the Tavily tools.
"""

import os
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("TAVILY_API_KEY", "test-key")

# The keys of the goals platform's providers are forced, not defaulted: a real
# key in the shell or in .env must never reach a test, and a test can assert
# that these exact strings appear in no database row, log line or export.
# This runs before marketing.core.settings is imported, and load_dotenv does
# not replace a variable that is already set.
SENTINEL_KEYS = {
    "OPENROUTER_API_KEY": "sentinel-openrouter-key-do-not-leak",
    "TREG_TOKEN": "sentinel-treg-token-do-not-leak",
}
os.environ.update(SENTINEL_KEYS)


class NetworkBlocked(RuntimeError):
    """An offline test tried to reach a host that is not this machine."""


def _is_loopback(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return True  # not an internet address (None, a pipe name): nothing to block
    host = host.strip("[]").lower()
    return host in ("", "localhost", "::1") or host.startswith("127.")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail any test that opens a connection to a non-loopback address.

    Offline tests replace the network with httpx.MockTransport. This guard is
    what makes "no test spends money or sends anything" a checked property
    rather than a habit. Loopback stays open because asyncio on Windows
    builds its wake-up pipe from a pair of 127.0.0.1 sockets.

    Three doors are closed: socket.connect (blocking clients), getaddrinfo
    (every client resolves a host name first) and, on Windows, the proactor's
    connect, which asyncio uses without going through socket.connect. The
    attempt is also recorded and checked after the test, because code under
    test often catches Exception and turns it into a message for the model.
    """
    attempts: list[str] = []

    def refuse(host):
        attempts.append(str(host))
        raise NetworkBlocked(f"offline tests may not connect to {host!r}")

    def address_host(address):
        return address[0] if isinstance(address, tuple) and address else address

    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def connect(self, address, *args, **kwargs):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address_host(address)):
            refuse(address_host(address))
        return real_connect(self, address, *args, **kwargs)

    def connect_ex(self, address, *args, **kwargs):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address_host(address)):
            refuse(address_host(address))
        return real_connect_ex(self, address, *args, **kwargs)

    def getaddrinfo(host, *args, **kwargs):
        if not _is_loopback(host):
            refuse(host)
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)

    if sys.platform == "win32":
        from asyncio import windows_events

        real_proactor_connect = windows_events.IocpProactor.connect

        def proactor_connect(self, conn, address):
            if not _is_loopback(address_host(address)):
                refuse(address_host(address))
            return real_proactor_connect(self, conn, address)

        monkeypatch.setattr(windows_events.IocpProactor, "connect", proactor_connect)

    yield attempts
    assert not attempts, f"the test tried to reach the network: {attempts}"
