"""attach_file: put a client file (an ad image or video) into a file input in the browser."""

import inspect
from pathlib import Path
from urllib.parse import urlparse

from langchain_core.tools import tool

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # Stagehand's set_input_files limit


async def _value(x):
    """`x`, awaited if the Stagehand call returned an awaitable (it differs by method)."""
    return await x if inspect.isawaitable(x) else x


def page_allowed(url: str, places) -> bool:
    """Is `url` on one of `places`? A place is a host, or a host with a path prefix.

    "ads.google.com" allows that host and its subdomains (not docs.google.com);
    "www.linkedin.com/campaignmanager" allows only pages under that path.
    """
    parsed = urlparse(url)
    host, path = (parsed.hostname or "").lower(), parsed.path or "/"
    for place in places:
        place_host, _, prefix = place.partition("/")
        prefix = "/" + prefix.strip("/") if prefix else ""
        if (host == place_host or host.endswith("." + place_host)) and (
                not prefix or path == prefix or path.startswith(prefix + "/")):
            return True
    return False


def make_attach_file(root, stagehand, *, folder: str = "assets", allowed_domains=()):
    """Build an attach_file tool for files under <root>/<folder>.

    Browser scripts cannot do this themselves: the `run` tool's
    setInputFiles() takes no file paths ("only supported in Node.js"), so the
    upload goes through Stagehand's Python client, on the same open page.

    Args:
        root: the client folder the agent sees as "/".
        stagehand: the Stagehand instance the agent's browser tools use.
        folder: the only folder files may be taken from.
        allowed_domains: the open page must be on one of these places (see
            page_allowed); a page elsewhere never receives a client file.
    """
    base = (Path(root) / folder).resolve()

    @tool
    async def attach_file(selector: str, file_path: str) -> str:
        """Attach a file from /assets/ to a file input on the page that is open now,
        for example to upload an ad image or video.

        Args:
            selector: CSS selector or XPath of the file input, usually
                'input[type="file"]' (it works on a hidden input too; do not
                click the upload button first, that opens a system dialog
                you cannot use).
            file_path: the file, e.g. "/assets/summer-sale-1080x1920.mp4".
        """
        path = (Path(root) / file_path.lstrip("/\\")).resolve()
        inside = base in path.parents and not any(
            p.startswith(".") for p in path.relative_to(base).parts)  # no dot-names below /assets/
        if not inside or not path.is_file():
            return f"Not found: {file_path}. Only files in /{folder}/ can be attached."
        if path.stat().st_size > MAX_UPLOAD_BYTES:
            return (f"{file_path} is larger than 50 MB; it cannot be attached here. Ask the "
                    "human to upload it in the browser window.")
        try:
            page = await _value(stagehand.browser.context.active_page())
            url = str(await _value(page.url()))
            if not page_allowed(url, allowed_domains):
                return (f"Refused: the open page ({urlparse(url).hostname}) is not this "
                        f"platform's ads manager ({', '.join(allowed_domains)}). Open it first.")
            await _value(page.locator(selector).set_input_files(str(path)))
        except Exception as exc:  # e.g. no such element, page closed
            return f"Could not attach {file_path}: {type(exc).__name__}: {exc}"
        return f"Attached {path.name} to {selector}. Take a snapshot to see the upload."

    return attach_file
