"""check_links: a link checker for report files."""

import asyncio
import ipaddress
import re
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from langchain_core.tools import tool

# A URL runs to whitespace or a character that cannot end one in markdown text.
# Parentheses are allowed here and balanced afterwards (_clean_url), so
# "https://en.wikipedia.org/wiki/Coffee_(beverage)" stays whole.
URL_RE = re.compile(r"https?://[^\s\]<>\"'`،|]+")
TRAILING = ".,;:!?*_>|"  # punctuation or markdown that ends a sentence or wraps a URL
# A year written as a source date, in any report language:
#   after a date word: "as of 2027", "published March 3, 2027", "updated: 12 Jan 2027";
#   or as year-month:  "2027-03", "2027-03-15" (the prompts' "(as of YYYY-MM)" form).
# Forecast years ("by 2030", "CAGR 2025-2030") are normal and not flagged.
DATED_YEAR_RE = re.compile(
    r"\b(?:as of|published|updated|retrieved|accessed|posted|dated|last checked)\b"
    r"[\s:,(]*(?:Q[1-4]\s+)?(?:\d{1,2}\s+)?(?:[A-Za-z]{3,9}\.?\s+)?(?:\d{1,2},?\s+)?"
    r"(20\d\d)\b"
    r"|\b(20\d\d)-(?:0[1-9]|1[0-2])\b", re.I)
# Sites that refuse plain HTTP clients; a 4xx from them does not mean the link is broken.
BOT_WALLED = ("facebook.com", "instagram.com", "linkedin.com", "x.com", "twitter.com", "tiktok.com")


def _clean_url(url: str) -> str:
    """Strip trailing punctuation and markdown, and any ')' that has no '(' in the URL."""
    while url:
        if url[-1] in TRAILING:
            url = url[:-1]
        elif url[-1] == ")" and url.count(")") > url.count("("):
            url = url[:-1]  # the ")" closes a markdown link or a sentence, not the URL
        else:
            break
    return url


def find_urls(text: str) -> list[str]:
    """Unique URLs in `text`, sorted; markdown links and wrappers handled."""
    return sorted({_clean_url(m) for m in URL_RE.findall(text)} - {"http://", "https://"})


def is_bot_walled(url: str) -> bool:
    """True if the URL's host is one of BOT_WALLED or a subdomain of one."""
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in BOT_WALLED)


def future_dated_lines(text: str, this_year: int) -> list[tuple[int, str]]:
    """(line number, line) for lines that give a source date after `this_year`."""
    return [(n, line) for n, line in enumerate(text.splitlines(), 1)
            if any(int(y) > this_year
                   for groups in DATED_YEAR_RE.findall(line) for y in groups if y)]
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) research-link-check"}
MAX_REDIRECTS = 5
ALLOWED_PORTS = {80, 443}


async def _resolve(host: str) -> list[str]:
    """The IP addresses `host` resolves to (patched in tests)."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    return [info[4][0] for info in infos]


async def refuse_internal(url: str) -> str | None:
    """Why `url` must not be fetched from this server, or None if it may.

    Report text can come from a prompt-injected page or user, so a link must
    never make the server probe its own network (SSRF): only http(s) on ports
    80/443 to hosts whose every address is public. A DNS answer that changes
    between this check and the request (rebinding) is not covered.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "not a web address"
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return "bad port"
    if port not in ALLOWED_PORTS:
        return f"port {port} not allowed"
    try:
        addresses = await _resolve(parts.hostname)
    except OSError:
        return "host not found"
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if not ip.is_global or ip.is_multicast:
            return "private or internal address"
    return None if addresses else "host not found"


def make_check_links(root: Path):
    """Build a check_links tool that reads report files under `root`."""
    root = root.resolve()

    async def _check(client: httpx.AsyncClient, url: str) -> tuple[str, str]:
        try:
            target = url
            for _ in range(MAX_REDIRECTS + 1):
                # Checked before every hop: a public page may redirect inward.
                if refusal := await refuse_internal(target):
                    return url, f"not checked ({refusal})"
                r = await client.get(target)
                if r.is_redirect and "location" in r.headers:
                    target = urljoin(target, r.headers["location"])
                    continue
                break
            else:
                return url, "BROKEN (too many redirects)"
            code = r.status_code
            if code < 400:
                return url, "ok"
            if code in (401, 403, 429) or is_bot_walled(url):
                return url, f"blocked ({code}), site may refuse bots; check by hand"
            return url, f"BROKEN ({code})"
        except httpx.TimeoutException:
            return url, "timeout; check by hand"
        except Exception as exc:
            return url, f"BROKEN ({type(exc).__name__})"

    @tool
    async def check_links(file_path: str) -> str:
        """Check every URL in a report file, and flag source dates later than today.

        Args:
            file_path: a report path such as "/research/competitors.md".

        Returns a list of broken or unreachable links and of lines whose source
        date ("as of", "published", "updated" ...) is in a future year; forecast
        years such as "by 2030" are not flagged. Run it on each report before
        writing the brief.
        """
        path = (root / file_path.lstrip("/\\")).resolve()
        if root not in path.parents or not path.is_file():
            return f"Not found: {file_path}"
        text = path.read_text(encoding="utf-8")

        urls = find_urls(text)
        limits = httpx.Limits(max_connections=10)
        async with httpx.AsyncClient(timeout=15, follow_redirects=False,  # see _check
                                     headers=HEADERS, limits=limits) as client:
            results = await asyncio.gather(*(_check(client, u) for u in urls))

        problems = [f"- {status}: {url}" for url, status in results if status != "ok"]
        ok = len(results) - len(problems)

        this_year = date.today().year
        future = [f"- line {n}: {line.strip()[:160]}"
                  for n, line in future_dated_lines(text, this_year)]

        out = [f"{file_path}: {len(urls)} unique links, {ok} ok, {len(problems)} need attention."]
        if problems:
            out += ["", "Links needing attention:"] + problems
        if future:
            out += ["", f"Lines with a source date after {this_year} (check the source):"] + future
        return "\n".join(out)

    return check_links
