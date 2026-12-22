"""read_page: the read-only page reader of the goal agents, with a fake loader (offline)."""

import asyncio
import socket
import sys

import pytest

from marketing.tools import Toolbox
from marketing.tools import page as page_module
from marketing.tools.page import TOOL_NAME, LoadedPage, PageReadError, blocked_reason, private_address

GOOD_URL = "https://zamalekroasters.example/about"


class FakeLoader:
    """A loader that records the addresses it was asked for and returns a fixed page."""

    def __init__(self, page=None, error=None, hang=False):
        self.page = page or LoadedPage(final_url=GOOD_URL, title="Zamalek Roasters",
                                       text="Fresh coffee roasted daily.", links=())
        self.error = error
        self.hang = hang
        self.calls = []

    async def __call__(self, url):
        self.calls.append(url)
        if self.hang:
            await asyncio.sleep(3600)
        if self.error is not None:
            raise self.error
        return self.page


def read(tmp_path, loader, url=GOOD_URL):
    tool = Toolbox(tmp_path, services={"page_loader": loader}).get(TOOL_NAME)[0]
    return asyncio.run(tool.ainvoke({"url": url}))


def page(**fields):
    values = {"final_url": GOOD_URL, "title": "Zamalek Roasters", "text": "Fresh coffee.", "links": ()}
    values.update(fields)
    return LoadedPage(**values)


# --- a good read -----------------------------------------------------------------------

def test_a_good_read_returns_the_final_url_title_contact_links_and_text(tmp_path):
    loader = FakeLoader(page(final_url="https://zamalekroasters.example/en/about",
                             links=("tel:+20223456789", "mailto:hello@zamalekroasters.example")))
    answer = read(tmp_path, loader)
    assert loader.calls == [GOOD_URL]
    assert answer.startswith("Page read: https://zamalekroasters.example/en/about")
    assert "listed_on is this address" in answer.splitlines()[0]
    assert "Title: Zamalek Roasters" in answer
    # A page's text is not all the business's own (visitors' comments on a Facebook page).
    assert answer.splitlines()[1] == page_module.OWN_CONTACTS_ONLY and "visitor's comment" in answer
    assert "Contact links on the page: tel:+20223456789, mailto:hello@zamalekroasters.example" in answer
    assert "Text (13 characters):\nFresh coffee." in answer


def test_the_contact_links_line_is_left_out_when_the_page_has_none(tmp_path):
    assert "Contact links" not in read(tmp_path, FakeLoader(page()))


def test_text_longer_than_the_cap_is_cut_and_the_line_says_so(tmp_path):
    text = "word " * 2000
    answer = read(tmp_path, FakeLoader(page(text=text)))
    assert f"Text (first {page_module.MAX_TEXT} of 9999 characters):" in answer
    body = answer.split("characters):\n", 1)[1]
    assert len(body) == page_module.MAX_TEXT


def test_whitespace_in_the_text_and_title_is_collapsed(tmp_path):
    loader = FakeLoader(page(title="  Zamalek \n Roasters ", text="Fresh\n\n\tcoffee   daily."))
    answer = read(tmp_path, loader)
    assert "Title: Zamalek Roasters\n" in answer
    assert answer.endswith("Fresh coffee daily.")


def test_only_tel_mailto_and_whatsapp_links_are_listed_once_each_and_capped(tmp_path):
    links = ("https://zamalekroasters.example/menu", "tel:+20223456789", "javascript:alert(1)",
             "https://wa.me/20100000001", "tel:+20223456789", "https://api.whatsapp.com/send?phone=201",
             "https://evil.example/wa.me/1", "mailto:a@zamalekroasters.example",
             *(f"tel:+2010000{n:04d}" for n in range(40)))
    answer = read(tmp_path, FakeLoader(page(links=links)))
    line = next(row for row in answer.splitlines() if row.startswith("Contact links on the page: "))
    listed = line.removeprefix("Contact links on the page: ").split(", ")
    assert listed[:4] == ["tel:+20223456789", "https://wa.me/20100000001",
                          "https://api.whatsapp.com/send?phone=201", "mailto:a@zamalekroasters.example"]
    assert len(listed) == page_module.MAX_LINKS
    assert len(set(listed)) == len(listed)
    assert "javascript" not in answer and "evil.example" not in answer and "/menu" not in answer


def test_a_very_long_contact_link_is_cut(tmp_path):
    answer = read(tmp_path, FakeLoader(page(links=("mailto:" + "a" * 500 + "@x.example",))))
    line = next(row for row in answer.splitlines() if row.startswith("Contact links"))
    assert len(line.removeprefix("Contact links on the page: ")) == page_module.MAX_LINK


# --- refused before the loader -----------------------------------------------------------

@pytest.mark.parametrize("url", [
    "ftp://zamalekroasters.example/",
    "file:///C:/Windows/win.ini",
    "http://localhost:8000/admin",
    "http://127.0.0.1/",
    "http://169.254.169.254/latest/meta-data/",
    "http://[::1]/",
    "http://printer.local/",
    "http://intranet/",
    "https://www.linkedin.com/in/sarah-ahmed/",
    "https://www.facebook.com/profile.php?id=1000",
])
def test_an_address_that_is_not_public_or_is_a_persons_page_is_refused_before_the_loader(tmp_path, url):
    loader = FakeLoader()
    answer = read(tmp_path, loader, url)
    assert answer.startswith("Not read: ")
    assert loader.calls == []


def test_a_persons_page_is_refused_as_a_person(tmp_path):
    loader = FakeLoader()
    answer = read(tmp_path, loader, "https://www.linkedin.com/in/sarah-ahmed/")
    assert "person" in answer and loader.calls == []


def test_the_kill_switch_refuses_before_the_loader(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKETING_PAGE_READER", "0")
    loader = FakeLoader()
    answer = read(tmp_path, loader)
    assert answer.startswith("Not read: ") and "MARKETING_PAGE_READER=0" in answer
    assert loader.calls == []


# --- checked after the loader ------------------------------------------------------------

@pytest.mark.parametrize("final_url", ["http://127.0.0.1/admin", "http://router.lan/", "http://localhost/"])
def test_a_final_url_on_a_private_host_is_refused_and_its_text_is_not_returned(tmp_path, final_url):
    loader = FakeLoader(page(final_url=final_url, text="SECRET internal dashboard"))
    answer = read(tmp_path, loader)
    assert answer.startswith("Not read: ") and "redirected" in answer
    assert "SECRET" not in answer
    assert loader.calls == [GOOD_URL]


@pytest.mark.parametrize(("fields", "said"), [
    ({"title": "Attention Required! | Cloudflare"}, "Cloudflare block"),
    ({"title": "Just a moment..."}, "Cloudflare challenge"),
    ({"title": "Access Denied"}, "Access denied"),
    ({"title": "403 Forbidden"}, "403 Forbidden"),
    ({"final_url": "https://www.facebook.com/login/?next=https%3A%2F%2Fwww.facebook.com%2Facme"}, "login"),
    ({"final_url": "https://m.facebook.com/checkpoint/block"}, "login"),
    ({"final_url": "https://www.instagram.com/accounts/login/?next=/acme/"}, "login"),
    ({"final_url": "https://www.linkedin.com/authwall?trk=gf"}, "login"),
    ({"final_url": "https://www.linkedin.com/uas/login?session_redirect=x"}, "login"),
    ({"text": "  \n\t "}, "empty"),
])
def test_blocked_reason_names_each_page_that_is_not_the_content(fields, said):
    assert said in blocked_reason(page(**fields))


def test_a_blocked_page_is_not_returned_as_content(tmp_path):
    answer = read(tmp_path, FakeLoader(page(title="Just a moment...", text="Checking your browser")))
    assert answer.startswith("Not read: ") and "Checking your browser" not in answer


@pytest.mark.parametrize("fields", [
    {},
    {"final_url": "https://www.facebook.com/zamalekroasters", "title": "Zamalek Roasters | Facebook"},
    {"final_url": "https://www.facebook.com/loginpage-cafe"},
    {"final_url": "https://www.linkedin.com/company/acme/"},
    {"title": "How we handle access denied errors in our app"},
])
def test_a_normal_page_is_not_blocked(fields):
    assert blocked_reason(page(**fields)) == ""


# --- loader failures never raise ----------------------------------------------------------

def test_a_loader_that_raises_page_read_error_gives_not_read(tmp_path):
    answer = read(tmp_path, FakeLoader(error=PageReadError("the host 'x.example' does not resolve.")))
    assert answer.startswith("Not read: the host 'x.example' does not resolve.")


def test_a_loader_that_raises_any_error_gives_not_read_without_its_message(tmp_path):
    answer = read(tmp_path, FakeLoader(error=RuntimeError(r"C:\Users\secret\profile exploded")))
    assert answer.startswith("Not read: ") and "RuntimeError" in answer
    assert "secret" not in answer


def test_a_loader_that_never_returns_hits_the_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(page_module, "TIMEOUT_SECONDS", 0.05)
    answer = read(tmp_path, FakeLoader(hang=True))
    assert answer.startswith("Not read: ") and "did not load within" in answer


# --- private_address --------------------------------------------------------------------

def resolver_for(*addresses):
    def resolve(host, port, *args, **kwargs):
        family = socket.AF_INET6 if ":" in addresses[0] else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (address, 0)) for address in addresses]
    return resolve


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1",
                                     "0.0.0.0", "::ffff:127.0.0.1",
                                     # Shared address space (carrier NAT, a cloud's metadata host):
                                     # not "private" to the ipaddress module, and not public.
                                     "100.64.0.1", "100.100.100.200", "fc00::1", "224.0.0.1"])
def test_private_address_refuses_a_host_that_resolves_to_a_private_or_local_address(address):
    assert private_address("shop.example", resolve=resolver_for(address)) != ""


def test_private_address_refuses_a_host_when_any_of_its_addresses_is_private():
    assert private_address("shop.example", resolve=resolver_for("93.184.215.14", "127.0.0.1")) != ""


def test_private_address_lets_a_public_address_pass():
    assert private_address("shop.example", resolve=resolver_for("93.184.215.14")) == ""


def test_private_address_refuses_a_host_that_does_not_resolve():
    def fails(*args, **kwargs):
        raise socket.gaierror("no such host")
    assert "does not resolve" in private_address("nowhere.example", resolve=fails)


def test_the_default_loader_refuses_a_private_host_before_any_browser(monkeypatch):
    monkeypatch.setattr(page_module.socket, "getaddrinfo", resolver_for("127.0.0.1"))
    monkeypatch.delitem(sys.modules, "stagehand", raising=False)
    with pytest.raises(PageReadError, match="private or local"):
        asyncio.run(page_module.chrome_loader("https://rebind.example/"))
    assert "stagehand" not in sys.modules


def resolver_by_host(addresses):
    def resolve(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addresses[host], 0))]
    return resolve


class FakeChrome:
    """What `chrome_loader` needs of the `stagehand` module: a browser whose page ends on `final`."""

    def __init__(self, final=GOOD_URL, text="Fresh coffee.", launch_error=None, close_hangs=False):
        self.final, self.text, self.launch_error, self.close_hangs = final, text, launch_error, close_hangs
        self.opened, self.closed = [], 0
        self.local_browser = self
        self.Stagehand = self
        self.context = self

    def StagehandClientLoggingConfig(self, **_):  # the library's own name
        return None

    async def launch(self, **_):
        if self.launch_error is not None:
            raise self.launch_error
        return self

    async def create(self, **_):
        return self

    async def new_page(self):
        return self

    async def goto(self, url, **_):
        self.opened.append(url)

    async def wait_for_timeout(self, _ms):
        return None

    async def evaluate(self, _js):
        return {"title": "A page", "text": self.text, "links": []}

    async def url(self):
        return self.final

    async def close(self):
        self.closed += 1
        if self.close_hangs:
            await asyncio.sleep(3600)


def test_the_default_loader_reads_a_page_and_closes_the_browser(monkeypatch):
    chrome = FakeChrome(final="https://shop.example/en/")
    monkeypatch.setitem(sys.modules, "stagehand", chrome)
    monkeypatch.setattr(page_module.socket, "getaddrinfo", resolver_for("93.184.215.14"))
    loaded = asyncio.run(page_module.chrome_loader("https://shop.example/"))
    assert loaded == LoadedPage(final_url="https://shop.example/en/", title="A page", text="Fresh coffee.",
                                links=())
    assert chrome.opened == ["https://shop.example/"] and chrome.closed == 1


def test_a_chrome_that_never_closes_does_not_hold_the_reader(tmp_path, monkeypatch):
    chrome = FakeChrome(final="https://shop.example/", close_hangs=True)
    monkeypatch.setitem(sys.modules, "stagehand", chrome)
    monkeypatch.setattr(page_module.socket, "getaddrinfo", resolver_for("93.184.215.14"))
    monkeypatch.setattr(page_module, "CLOSE_SECONDS", 0.05)

    async def two_reads():
        tool = Toolbox(tmp_path).get(TOOL_NAME)[0]
        return [await tool.ainvoke({"url": "https://shop.example/"}) for _ in range(2)]

    first, second = asyncio.run(asyncio.wait_for(two_reads(), timeout=20))
    # The page was read before the close hung, and the lock was given back for the second read.
    assert first.startswith("Page read: https://shop.example/") and second == first
    assert chrome.closed == 2


def test_the_default_loader_refuses_a_redirect_to_a_public_looking_name_for_a_private_address(
        tmp_path, monkeypatch):
    # "169.254.169.254.nip.io" passes every check of the name; only what it resolves to is private.
    inner = "http://169.254.169.254.nip.io/latest/meta-data/"
    chrome = FakeChrome(final=inner, text="secret-token-123")
    monkeypatch.setitem(sys.modules, "stagehand", chrome)
    monkeypatch.setattr(page_module.socket, "getaddrinfo", resolver_by_host(
        {"shop.example": "93.184.215.14", "169.254.169.254.nip.io": "169.254.169.254"}))
    with pytest.raises(PageReadError, match="redirected to another address"):
        asyncio.run(page_module.chrome_loader("https://shop.example/"))
    assert chrome.closed == 1
    # Through the tool: an answer, and nothing of the page in it.
    tool = Toolbox(tmp_path).get(TOOL_NAME)[0]
    answer = asyncio.run(tool.ainvoke({"url": "https://shop.example/"}))
    assert answer.startswith("Not read: the page redirected to another address")
    assert "secret-token-123" not in answer


def test_a_browser_failure_reaches_the_agent_as_its_type_and_error_code_only(tmp_path, monkeypatch):
    error = RuntimeError(r"Failed to launch C:\Users\someone\AppData\Local\chrome.exe: "
                         r"net::ERR_NAME_NOT_RESOLVED at C:\Users\KIMOST~1\Temp\tmpabc")
    monkeypatch.setitem(sys.modules, "stagehand", FakeChrome(launch_error=error))
    monkeypatch.setattr(page_module.socket, "getaddrinfo", resolver_for("93.184.215.14"))
    answer = asyncio.run(Toolbox(tmp_path).get(TOOL_NAME)[0].ainvoke({"url": "https://shop.example/"}))
    assert answer.startswith("Not read: the browser could not read the page "
                             "(RuntimeError, ERR_NAME_NOT_RESOLVED).")
    assert "someone" not in answer and "KIMOST" not in answer and "Users" not in answer


def test_a_browser_that_ends_on_no_web_page_is_not_called_a_redirect(tmp_path):
    answer = read(tmp_path, FakeLoader(page(final_url="chrome-error://chromewebdata/", text="No internet")))
    assert answer.startswith("Not read: the page did not load") and "No internet" not in answer


def test_a_failed_read_never_sends_the_agent_back_to_extract(tmp_path, monkeypatch):
    # The reader is what the agent uses after extract failed: "use extract" would be a circle.
    monkeypatch.setattr(page_module, "TIMEOUT_SECONDS", 0.05)
    answers = [read(tmp_path, FakeLoader(error=PageReadError("the host 'x.example' does not resolve."))),
               read(tmp_path, FakeLoader(error=RuntimeError("boom"))),
               read(tmp_path, FakeLoader(hang=True)),
               read(tmp_path, FakeLoader(page(title="Just a moment...")))]
    for answer in answers:
        assert answer.startswith("Not read: ") and answer.endswith(page_module.GO_ON)
        assert "use extract" not in answer.lower()


def test_more_pages_asked_at_once_than_the_queue_holds_are_answered_ask_again(tmp_path, monkeypatch):
    monkeypatch.setattr(page_module, "MAX_QUEUED", 2)
    release = asyncio.Event()
    started = []

    async def slow(url):
        started.append(url)
        await release.wait()
        return page(final_url=url)

    async def scenario():
        tool = Toolbox(tmp_path, services={"page_loader": slow}).get(TOOL_NAME)[0]
        urls = [f"https://shop{i}.example/" for i in range(3)]
        tasks = [asyncio.create_task(tool.ainvoke({"url": url})) for url in urls[:2]]
        await asyncio.sleep(0.05)  # the first is loading, the second waits for it
        third = await tool.ainvoke({"url": urls[2]})  # answered at once: it does not wait
        release.set()
        first, second = await asyncio.gather(*tasks)
        after = await tool.ainvoke({"url": urls[2]})  # the queue is free again
        return first, second, third, after

    first, second, third, after = asyncio.run(scenario())
    assert first.startswith("Page read: https://shop0.example/")
    assert second.startswith("Page read: https://shop1.example/")
    # "Busy", not "Not read": the agent drops a "Not read" address for good, and this one was never tried.
    assert third.startswith("Busy: 2 pages are already being read") and "again in your next reply" in third
    assert after.startswith("Page read: https://shop2.example/")
    assert started == ["https://shop0.example/", "https://shop1.example/", "https://shop2.example/"]


# --- the Toolbox --------------------------------------------------------------------------

def test_read_page_is_a_free_read_tool_of_the_toolbox(tmp_path):
    assert Toolbox.EFFECTS[TOOL_NAME] == "read"
    assert Toolbox(tmp_path).cost_of(TOOL_NAME) is None
    assert TOOL_NAME not in Toolbox.WRAPPED


def test_building_read_page_launches_and_imports_no_browser(tmp_path, monkeypatch):
    monkeypatch.delitem(sys.modules, "stagehand", raising=False)
    tool = Toolbox(tmp_path).get(TOOL_NAME)[0]
    assert tool.name == TOOL_NAME
    assert "stagehand" not in sys.modules
