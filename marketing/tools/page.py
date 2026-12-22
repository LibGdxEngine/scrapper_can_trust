"""read_page: the visible text and contact links of one public page, read by a local Chrome (free).

Why it exists. The lead goal reads business pages with Tavily `extract`,
which fails on Facebook business pages. A logged-out, headless Chrome reads
them (name, intro, phone numbers) in a few seconds. So goal agents get a
READ-ONLY page reader: one URL in, the page's text and its contact links out.

Why a tool and not `StagehandMiddleware` (the browser agent the research and
ads agents use). Goal agents get no browser agent (`marketing/goals/agents.py`):
a login wall needs `ask_human`, an interrupt a goal run cannot resume after a
restart. A browser agent also spends several model calls on one page, where
this reader costs the one call that asks for it. And it needs no login: it
runs on an empty throwaway profile, so it holds nobody's sessions and also
works in the web app, where a shared browser profile would hand one account
the owner's logins. It never clicks, types, fills a form or signs in.

Rules, and why each one exists:

- The tool never raises. A read tool that raises would end the whole goal
  run; every failure is an answer that starts with `Not read: ` and says what
  to do instead (go on without the page; never "use extract", which is
  what failed before the agent came here).
- Checked before anything is launched, so a refused address starts no
  browser: the kill switch `MARKETING_PAGE_READER=0` (read at call time, so
  an owner can switch it off without a restart); an http(s) address on a
  public host (`channels.public_url_problem`: no localhost, IP literal,
  single-label host or private suffix); not a person's page
  (`channels.person_page`): leads are businesses, and a person's page is
  never read.
- The default loader resolves the host and refuses every address that is
  not a global one (private, loopback, link-local, shared 100.64/10,
  reserved, unspecified, multicast): a public-looking name can point at
  127.0.0.1 or 169.254.169.254 (cloud metadata), and this browser runs on
  the owner's machine or the web server, unlike Tavily's.
- Checked after the load: the FINAL address again, by its name in the tool
  and, when it is on another host than the first, by what that host
  resolves to in the loader (a public page can redirect to
  "169.254.169.254.nip.io", a public-looking name for a private address);
  the content of such a page is not returned. And `blocked_reason`, which
  tells a block, challenge or login page from the content, so the agent does
  not save a Cloudflare page as a business.
- One page at a time per tool instance, an overall timeout per page, and at
  most MAX_QUEUED reads asked for at once (a model reply may ask for many;
  the rest are answered "Busy: ... ask again", not "Not read", which the
  agent takes as final), so pages that never settle cannot hold a run for
  longer than MAX_QUEUED timeouts, each with the time Chrome gets to close.
- A browser failure reaches the agent as its type and Chrome's own error
  code (net::ERR_...) only: the full text can name folders of this machine.
- Every good read says that only a contact the page gives as the business's
  own counts: a Facebook page's text also holds visitors' comments, and a
  phone number in a comment belongs to a private person. That is an
  instruction to the model, not a check: code cannot tell the two apart.
- The output is plain text. The goal guard fences it as data and escapes
  every "<" itself (`goals/guard.py` `fence_result`), so the text of a
  stranger's page cannot pass for an instruction.

Known limits, not closed: a redirect is checked only at the end, so the
browser has already requested every address in the chain, a private one
included (its content is not returned, but the request was made); the host
is resolved by this code and again by Chrome, so a name that changes its
answer in between (DNS rebinding) is not caught; scripts on the page run in
a real browser, isolated only by Chrome's own sandbox and the empty profile;
`blocked_reason` knows a short list of block pages, not all of them.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import re
import socket
import tempfile
import weakref
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from langchain_core.tools import BaseTool, StructuredTool

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv below)
from marketing.goals import channels
from marketing.goals.criteria import is_http_url

if TYPE_CHECKING:
    from marketing.tools import Toolbox

TOOL_NAME = "read_page"
MAX_TEXT = 6000          # characters of page text returned
MAX_LINKS = 30           # contact links returned
MAX_LINK = 300           # characters kept of one link
TIMEOUT_SECONDS = 60.0   # the whole read: launch, load, settle, read, close
MAX_QUEUED = 5           # reads asked for at once; one more is answered "ask again"
BUSY = "Busy"            # how that answer starts; every other failure starts "Not read"
CLOSE_SECONDS = 10.0     # for Chrome to close; a browser that does not answer is left behind
GOTO_TIMEOUT_MS = 30000
SETTLE_MS = 2500         # single-page sites draw after the load event

PageLoader = Callable[[str], Awaitable["LoadedPage"]]
Resolver = Callable[..., Iterable[Any]]

# Read in the page: its title, the visible text, and the contact links only.
PAGE_JS = r"""(() => {
  const links = [...document.querySelectorAll('a[href]')].map(a => a.href)
    .filter(h => /^(tel:|mailto:|https?:\/\/(wa\.me|api\.whatsapp\.com)\/)/i.test(h));
  return {title: document.title, text: document.body ? document.body.innerText : '',
          links: [...new Set(links)].slice(0, 60)};
})()"""

_CONTACT_LINK = re.compile(r"^(tel:|mailto:|https?://(wa\.me|api\.whatsapp\.com)/)", re.IGNORECASE)
_NET_ERROR = re.compile(r"\bERR_[A-Z0-9_]+")
# Said with every page: the text of a page is not all the business's own.
OWN_CONTACTS_ONLY = ("Only a contact the page gives as the business's own counts (its intro, about or "
                     "contact section). A number or an address in a visitor's comment, a review or a post "
                     "about someone else is not the business's contact.")


@dataclass(frozen=True)
class LoadedPage:
    """What a loader read: the address it ended on, the title, the visible text and the links."""
    final_url: str
    title: str
    text: str
    links: tuple[str, ...]


class PageReadError(RuntimeError):
    """A page that could not be read; the message is one sentence the agent can act on."""


# --- what a page is not ---------------------------------------------------------------

# A short list of pages that are not the content. It lowers wasted retries and
# saves no block page as a business; it is not complete.
_BLOCK_TITLES = (
    ("attention required! | cloudflare", "a Cloudflare block page"),
    ("just a moment...", "a Cloudflare challenge page"),
    ("access denied", "an 'Access denied' page"),
    ("403 forbidden", "a '403 Forbidden' page"),
)
_LOGIN_HOSTS = ("facebook.com", "instagram.com", "linkedin.com")
_LOGIN_PATHS = ("/login", "/checkpoint", "/accounts/login", "/authwall", "/uas/login")


def blocked_reason(page: LoadedPage) -> str:
    """Why `page` is not the page's content ("" when it is)."""
    title = " ".join(page.title.split()).lower()
    for blocked, what in _BLOCK_TITLES:
        if title == blocked:
            return what
    try:
        parts = urlsplit(page.final_url)
        host = (parts.hostname or "").lower()
    except ValueError:
        host, parts = "", urlsplit("")
    if any(host == h or host.endswith("." + h) for h in _LOGIN_HOSTS):
        path = parts.path.lower()
        if any(path == p or path.startswith(p + "/") or path.startswith(p + ".") for p in _LOGIN_PATHS):
            return f"a login page ({host}{parts.path})"
    if not page.text.split():
        return "an empty page (no text)"
    return ""


def contact_links(links: Iterable[str]) -> list[str]:
    """tel:, mailto: and WhatsApp links only, de-duplicated in order, at most MAX_LINKS, each cut."""
    kept: list[str] = []
    for link in links:
        value = str(link or "").strip()[:MAX_LINK]
        if value and _CONTACT_LINK.match(value) and value not in kept:
            kept.append(value)
        if len(kept) >= MAX_LINKS:
            break
    return kept


def format_page(page: LoadedPage) -> str:
    """The answer of a good read: address, title, contact links, text (whitespace collapsed, cut)."""
    text = " ".join(page.text.split())
    title = " ".join(page.title.split())
    lines = [f"Page read: {page.final_url} (for a contact found here, listed_on is this address)",
             OWN_CONTACTS_ONLY, f"Title: {title}"]
    links = contact_links(page.links)
    if links:
        lines.append("Contact links on the page: " + ", ".join(links))
    if len(text) > MAX_TEXT:
        lines.append(f"Text (first {MAX_TEXT} of {len(text)} characters):")
        text = text[:MAX_TEXT]
    else:
        lines.append(f"Text ({len(text)} characters):")
    lines.append(text)
    return "\n".join(lines)


# --- the default loader: a local headless Chrome on an empty profile ---------------------

def private_address(host: str, resolve: Resolver | None = None) -> str:
    """Why `host` must not be opened ("" when every address it resolves to is public).

    resolve: getaddrinfo-like; None means socket.getaddrinfo, looked up at call
    time. A host that does not resolve is a reason too.
    """
    resolver = resolve or socket.getaddrinfo
    try:
        infos = list(resolver(host, None))
    except Exception:  # any resolver failure means: do not open it
        return f"the host {host!r} does not resolve"
    if not infos:
        return f"the host {host!r} does not resolve"
    for info in infos:
        try:
            address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except (ValueError, IndexError, TypeError):
            return f"the host {host!r} resolves to an address that cannot be read"
        mapped = getattr(address, "ipv4_mapped", None)
        if mapped is not None:
            address = mapped
        # "Not global" and not a list of ranges: it also covers the shared
        # address space 100.64.0.0/10 (carrier NAT, some clouds' metadata),
        # which `is_private` does not, and whatever is reserved next.
        if not address.is_global or address.is_multicast:
            return f"the host {host!r} points at a private or local address"
    return ""


def browser_error(exc: BaseException) -> str:
    """A browser failure as its type and Chrome's error code, e.g. "RuntimeError, ERR_NAME_NOT_RESOLVED".

    Never the message: it can name the Chrome folder or the profile folder
    under the owner's user name, and this text goes to the model, the model's
    provider and the run's step rows.
    """
    code = _NET_ERROR.search(str(exc))
    return type(exc).__name__ + (f", {code.group(0)}" if code else "")


async def chrome_loader(url: str) -> LoadedPage:
    """Read `url` in a headless local Chrome on an empty throwaway profile. PageReadError on failure."""
    host = urlsplit(url).hostname or ""
    problem = await asyncio.to_thread(private_address, host)
    if problem:
        raise PageReadError(f"{problem}.")
    # Imported here: `import marketing.tools` must never need a browser.
    from stagehand import Stagehand, StagehandClientLoggingConfig, local_browser

    final = ""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:  # no cookies, no logins
        try:
            browser = await local_browser.launch(headless=True, user_data_dir=profile, accept_downloads=False)
            try:
                # Needed before browser.context exists; no model is passed. Only errors are logged.
                await Stagehand.create(browser=browser, logging=StagehandClientLoggingConfig(level="error"))
                page = await browser.context.new_page()
                await page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
                await page.wait_for_timeout(SETTLE_MS)
                data = await page.evaluate(PAGE_JS)
                final = await page.url()
            finally:
                # Bounded: after a timeout this runs in a cancelled task that
                # nothing cancels a second time, and a Chrome that never
                # answers would hold the tool's lock for good.
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(browser.close(), timeout=CLOSE_SECONDS)
        except Exception as exc:  # every browser failure becomes one short sentence
            raise PageReadError(f"the browser could not read the page ({browser_error(exc)}).") from None
    # Where the page ended, by what the name resolves to: the tool's check of
    # the final address reads only the name.
    try:
        ended_on = urlsplit(str(final)).hostname or ""
    except ValueError:
        ended_on = ""
    if ended_on and ended_on.lower() != host.lower():
        problem = await asyncio.to_thread(private_address, ended_on)
        if problem:
            raise PageReadError(f"the page redirected to another address, and {problem}.")
    if not isinstance(data, dict):
        raise PageReadError("the page gave no readable content.")
    links = data.get("links")
    return LoadedPage(final_url=str(final or url), title=str(data.get("title") or ""),
                      text=str(data.get("text") or ""),
                      links=tuple(str(link) for link in links) if isinstance(links, list) else ())


# --- the tool --------------------------------------------------------------------------

# What every failed read ends with. The reader is the fallback for a page
# `extract` could not read, so "use extract" would send the agent in a circle.
GO_ON = ("Do not ask for this address again, with read_page or with extract: go on without it, or find the "
         "business's contacts on another page.")


def _refusal(url: str) -> str:
    """Why `url` is not read at all ("" when it may be loaded)."""
    if os.getenv("MARKETING_PAGE_READER", "1") == "0":
        return "the page reader is switched off (MARKETING_PAGE_READER=0); read pages with extract only."
    if not is_http_url(url):
        return f"{url!r} is not an http(s) address; do not retry it."
    problem = channels.public_url_problem(url)
    if problem:
        return f"{problem}; do not retry this address."
    person = channels.person_page(url)
    if person:
        return f"this is {person}; leads are businesses, so a person's page is never read. Do not retry it."
    return ""


def make_read_page(toolbox: Toolbox) -> BaseTool:
    """Build the tool for this Toolbox; `services["page_loader"]` replaces the default Chrome loader."""
    # One lock per event loop: a lock waited on in one loop cannot be used in
    # another, and one runner (so one tool) serves every `asyncio.run` of a
    # terminal session or a test. Taking it must never raise: this tool's
    # failures are answers.
    locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
    # Reads waiting or running. A soft cap: it is read and written between
    # awaits of one event loop, which is where a run's tool calls are made.
    queued = [0]

    async def read_page(url: str) -> str:
        """Read one public business page (a Facebook page, a site that extract could not read) in a browser.

        Returns the page's title, visible text and contact links (phone, e-mail, WhatsApp). It cannot
        log in, click or fill forms. url: the full http(s) address of the page.
        """
        address = str(url or "").strip()
        refused = _refusal(address)
        if refused:
            return "Not read: " + refused
        loader: PageLoader = toolbox.services.get("page_loader") or chrome_loader
        if queued[0] >= MAX_QUEUED:
            # Not "Not read": that means the page cannot be read, and the
            # agent is told to drop such an address for good.
            return (f"{BUSY}: {MAX_QUEUED} pages are already being read, so this one was not tried. Ask for "
                    f"it again in your next reply, and ask for at most {MAX_QUEUED} pages in one reply.")
        queued[0] += 1
        try:
            async with locks.setdefault(asyncio.get_running_loop(), asyncio.Lock()):
                try:
                    page = await asyncio.wait_for(loader(address), timeout=TIMEOUT_SECONDS)
                except PageReadError as exc:
                    return f"Not read: {exc} {GO_ON}"
                except TimeoutError:
                    return f"Not read: the page did not load within {TIMEOUT_SECONDS:g} seconds. {GO_ON}"
                except Exception as exc:  # a read tool that raises would end the goal run
                    return f"Not read: the page reader failed ({type(exc).__name__}). {GO_ON}"
        finally:
            queued[0] -= 1
        if not is_http_url(page.final_url):
            return f"Not read: the page did not load (the browser ended on no web page). {GO_ON}"
        problem = channels.public_url_problem(page.final_url)
        if problem:
            return f"Not read: the page redirected to an address that is not public ({problem}). {GO_ON}"
        blocked = blocked_reason(page)
        if blocked:
            return f"Not read: the site answered with {blocked}, not the page's content. {GO_ON}"
        return format_page(page)

    return StructuredTool.from_function(coroutine=read_page, name=TOOL_NAME,
                                        description=read_page.__doc__ or "")
