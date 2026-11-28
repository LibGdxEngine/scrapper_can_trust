"""Extra tools for the research agents: Google autocomplete and a link checker."""

import asyncio
import re
import time
from datetime import date
from pathlib import Path

import httpx
from langchain_core.tools import tool

SUGGEST_URL = "https://suggestqueries.google.com/complete/search"
URL_RE = re.compile(r"https?://[^\s)\]>\"'`،]+")
YEAR_RE = re.compile(r"\b(20\d\d)\b")
# Sites that refuse plain HTTP clients; a 4xx from them does not mean the link is broken.
BOT_WALLED = ("facebook.com", "instagram.com", "linkedin.com", "x.com", "twitter.com", "tiktok.com")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) research-link-check"}


# Lookups done during the current user request: (query, language, country).
# Repeats are refused, so the agent reuses earlier results instead of paying
# (in tokens and time) for the same answer twice.
_suggest_seen: set[tuple[str, str, str]] = set()


def reset_suggest_cache() -> None:
    """Forget earlier lookups. Call once at the start of each user request."""
    _suggest_seen.clear()


@tool
def google_suggest(query: str, language: str, country: str,
                   modifiers: list[str] | None = None) -> str:
    """Get real Google autocomplete suggestions: what people actually type.

    Args:
        query: the start of a search, in the market's language,
            e.g. "standing desk", "cours de yoga", "سعر".
        language: language code of the market, e.g. "en", "fr", "ar", "de".
        country: two-letter country code of the market, e.g. "us", "fr", "eg".
        modifiers: optional words to add after the query to find long-tail
            searches, e.g. ["price", "best", "near me", "vs"] or the local
            words for them. Each one is a separate lookup (max 15).

    Suggestions show what people search, in their own words. They do NOT show
    how many people search.
    """
    language, country = language.strip().lower(), country.strip().lower()
    queries = [query] + [f"{query} {m}" for m in (modifiers or [])[:15]]
    lines = []
    with httpx.Client(timeout=10, headers=HEADERS) as client:
        for q in queries:
            key = (" ".join(q.lower().split()), language.lower(), country.lower())
            if key in _suggest_seen:
                lines.append(f"## {q}\n(already looked up earlier; reuse that result)")
                continue
            _suggest_seen.add(key)
            try:
                r = client.get(SUGGEST_URL, params={"client": "chrome", "q": q,
                                                    "hl": language, "gl": country})
                r.raise_for_status()
                suggestions = r.json()[1]
            except Exception as exc:  # network error or Google refused
                lines.append(f"## {q}\n(error: {exc})")
                continue
            body = "\n".join(f"- {s}" for s in suggestions) or "- (no suggestions)"
            lines.append(f"## {q}\n{body}")
            time.sleep(0.3)  # stay polite to the endpoint
    return f"Google autocomplete ({language}-{country}):\n\n" + "\n\n".join(lines)


def make_read_spreadsheet(root: Path):
    """Build a read_spreadsheet tool for .xlsx/.csv files under `root`."""
    root = root.resolve()

    def _rows(path: Path):
        """Yield (sheet_name, row_values). Detects Excel by content, not extension."""
        with open(path, "rb") as f:
            is_excel = f.read(2) == b"PK"  # .xlsx is a zip; sites often mislabel it .csv
        if is_excel:
            import openpyxl  # imported here so the agent still runs without it
            with open(path, "rb") as f:
                wb = openpyxl.load_workbook(f, read_only=True, data_only=True)
                for ws in wb.worksheets:
                    for row in ws.iter_rows(values_only=True):
                        yield ws.title, ["" if c is None else str(c) for c in row]
            return
        import csv
        for encoding in ("utf-8-sig", "cp1256", "latin-1"):
            try:
                text = path.read_text(encoding=encoding)
                break
            except UnicodeDecodeError:
                continue
        for row in csv.reader(text.splitlines()):
            yield "csv", row

    @tool
    def read_spreadsheet(file_path: str, contains: str = "", max_rows: int = 60) -> str:
        """Read a spreadsheet (.xlsx or .csv), e.g. a price list from /downloads/.

        Works even when an Excel file is saved with a .csv name.

        Args:
            file_path: e.g. "/downloads/rates.csv".
            contains: optional text; return only rows containing it
                (case-insensitive), plus the first 8 rows of each sheet so you
                see the title and column headers. E.g. a country or product.
            max_rows: most rows to return per sheet.
        """
        path = (root / file_path.lstrip("/\\")).resolve()
        if root not in path.parents or not path.is_file():
            return f"Not found: {file_path}"
        needle = contains.lower()
        sheets: dict[str, list[str]] = {}
        seen: dict[str, int] = {}
        try:
            for sheet, row in _rows(path):
                i = seen.get(sheet, 0)
                seen[sheet] = i + 1
                cells = [c.replace("\n", " ").strip() for c in row]
                while cells and not cells[-1]:
                    cells.pop()  # drop empty trailing columns
                if not cells:
                    continue
                keep = i < 8 or not needle or any(needle in c.lower() for c in cells)
                out = sheets.setdefault(sheet, [])
                if keep and len(out) < max_rows:
                    out.append(" | ".join(cells))
        except Exception as exc:
            return f"Could not read {file_path}: {exc}"
        parts = [f"## Sheet: {name} ({seen[name]} rows in total)\n" + "\n".join(rows)
                 for name, rows in sheets.items()]
        return "\n\n".join(parts) or "No rows found."

    return read_spreadsheet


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
