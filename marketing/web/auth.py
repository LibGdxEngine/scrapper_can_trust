"""Passwords (scrypt, standard library), session tokens and CSRF tokens."""

import base64
import hashlib
import hmac
import re
import secrets
import time
from collections import OrderedDict, deque

# scrypt cost: about 16 MB and ~50 ms per hash; strong enough for login, cheap enough to serve.
SCRYPT = {"n": 2**14, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}
MIN_PASSWORD = 10
MAX_EMAIL = 254  # RFC 5321; longer input is refused before any hashing
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(key).decode()


def check_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, key_b64 = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    key = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), **SCRYPT)
    return hmac.compare_digest(key, base64.b64decode(key_b64))


# Run once at import, so a login for an unknown email takes as long as a wrong password.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def check_login(password: str, stored: str | None) -> bool:
    """check_password, in the same time whether or not the user exists."""
    if stored is None:
        check_password(password, _DUMMY_HASH)
        return False
    return check_password(password, stored)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """What the database stores for a session token: a leaked web.db holds no live sessions."""
    return hashlib.sha256(token.encode()).hexdigest()


def normal_email(email: str) -> str:
    """One spelling per address, for lookups and limits (" A@x.io" == "a@x.io")."""
    return email.strip().lower()


class Limiter:
    """At most `limit` events per key in `window_s` seconds, in memory.

    Keeps at most `max_keys` keys (the oldest are dropped first), so a flood of
    random keys cannot grow it without bound.
    """

    def __init__(self, limit: int, window_s: float, max_keys: int = 10_000):
        self.limit, self.window_s, self.max_keys = limit, window_s, max_keys
        self._events: OrderedDict[str, deque] = OrderedDict()

    def _recent(self, key: str) -> deque:
        events = self._events.get(key)
        if events is None:
            return deque()
        while events and events[0] < time.time() - self.window_s:
            events.popleft()
        return events

    def blocked(self, key: str) -> bool:
        return len(self._recent(key)) >= self.limit

    def hit(self, key: str) -> None:
        events = self._recent(key)
        events.append(time.time())
        self._events[key] = events
        self._events.move_to_end(key)
        while len(self._events) > self.max_keys:
            self._events.popitem(last=False)

    def clear(self, key: str) -> None:
        self._events.pop(key, None)


def same_token(a: str | None, b: str | None) -> bool:
    # As bytes: compare_digest raises on text that is not ASCII, such as an invite code typed in Arabic.
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def signup_problem(email: str, password: str) -> str | None:
    """A reason the sign-up is refused, or None if it is fine."""
    if not EMAIL_RE.fullmatch(email.strip()) or len(email) > MAX_EMAIL:
        return "Enter a valid email address."
    if len(password) < MIN_PASSWORD:
        return f"Use a password of at least {MIN_PASSWORD} characters."
    if len(password) > 200:
        return "That password is too long."
    return None
