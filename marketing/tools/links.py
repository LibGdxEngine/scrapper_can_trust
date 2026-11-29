"""check_links: a link checker for report files."""

import asyncio
import re
from datetime import date
from pathlib import Path

import httpx
from langchain_core.tools import tool

URL_RE = re.compile(r"https?://[^\s)\]>\"'`،]+")
YEAR_RE = re.compile(r"\b(20\d\d)\b")
# Sites that refuse plain HTTP clients; a 4xx from them does not mean the link is broken.
BOT_WALLED = ("facebook.com", "instagram.com", "linkedin.com", "x.com", "twitter.com", "tiktok.com")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) research-link-check"}


def make_check_links(root: Path):
    """Build a check_links tool that reads report files under `root`."""
    root = root.resolve()

    async def _check(client: httpx.AsyncClient, url: str) -> tuple[str, str]:
        try:
            r = await client.get(url)
            code = r.status_code
            if code < 400:
                return url, "ok"
            if code in (401, 403, 429) or any(d in url for d in BOT_WALLED):
                return url, f"blocked ({code}), site may refuse bots; check by hand"
            return url, f"BROKEN ({code})"
        except httpx.TimeoutException:
            return url, "timeout; check by hand"
        except Exception as exc:
            return url, f"BROKEN ({type(exc).__name__})"

    @tool
    async def check_links(file_path: str) -> str:
        """Check every URL in a report file, and flag years later than today.

        Args:
            file_path: a report path such as "/research/competitors.md".

        Returns a list of broken or unreachable links and of lines that
        mention a future year. Run it on each report before writing the brief.
        """
        path = (root / file_path.lstrip("/\\")).resolve()
        if root not in path.parents or not path.is_file():
            return f"Not found: {file_path}"
        text = path.read_text(encoding="utf-8")

        urls = sorted({u.rstrip(".,;:") for u in URL_RE.findall(text)})
        limits = httpx.Limits(max_connections=10)
        async with httpx.AsyncClient(timeout=15, follow_redirects=True,
                                     headers=HEADERS, limits=limits) as client:
            results = await asyncio.gather(*(_check(client, u) for u in urls))

        problems = [f"- {status}: {url}" for url, status in results if status != "ok"]
        ok = len(results) - len(problems)

        this_year = date.today().year
        future = [f"- line {n}: {line.strip()[:160]}"
                  for n, line in enumerate(text.splitlines(), 1)
                  if any(int(y) > this_year for y in YEAR_RE.findall(line))]

        out = [f"{file_path}: {len(urls)} unique links, {ok} ok, {len(problems)} need attention."]
        if problems:
            out += ["", "Links needing attention:"] + problems
        if future:
            out += ["", f"Lines mentioning a year after {this_year} (check the source):"] + future
        return "\n".join(out)

    return check_links
