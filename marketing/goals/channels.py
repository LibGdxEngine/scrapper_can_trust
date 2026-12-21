"""Channels: character limits, the contact channels of a lead, and lead keys.

Everything here is data plus small pure functions, so the save tools, the done
criteria and the delivery phase apply one rule set. A goal milestone may add
entries (a new channel, a new limit); the functions stay generic.

Lead data, as the lead goal stores it (field names are shared with the
criteria and the message goals, so they are constants here):

    {"company": "...", "website": "https://...", "region": "...",
     "contacts": [{"type": "email_generic", "value": "info@acme.com",
                   "listed_on": "https://acme.com/contact"}, ...], ...}
"""

import ipaddress
import itertools
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote, unquote_plus, urlsplit

from marketing.core.text import normalise_domain, normalise_name

# --- character limits -------------------------------------------------------------

READ_ON = "2026-12-20"


@dataclass(frozen=True)
class CharLimit:
    """One length limit. `verified` is True only when `source_url` is an official
    page of the platform that states the number; otherwise `note` says why."""
    channel: str
    part: str  # "post", "message" or "subject"
    chars: int
    source_url: str
    read_on: str
    verified: bool
    note: str = ""


# Lengths are counted in Python characters (code points). X weighs some
# characters double and counts a URL as 23, and TikTok counts UTF-16 units; for
# Arabic and plain Latin text the code-point count is the same or lower, so a
# text inside these limits may still need a check by the platform for emoji.
LIMITS: tuple[CharLimit, ...] = (
    CharLimit("facebook", "post", 63206,
              "https://techcrunch.com/2011/11/30/status-update-character-limit/", READ_ON, False,
              "Meta's Graph API page/feed reference states no limit for 'message'; "
              "63,206 is the figure Facebook announced in 2011, reported by the press."),
    CharLimit("instagram", "post", 2200,
              "https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media",
              READ_ON, True, "Also: at most 30 hashtags and 20 @ tags."),
    CharLimit("linkedin", "post", 3000,
              "https://www.linkedin.com/help/linkedin/answer/86780", READ_ON, True),
    CharLimit("x", "post", 280,
              "https://docs.x.com/resources/fundamentals/counting-characters", READ_ON, True,
              "Standard account; weighted count (emoji count 2, a URL counts 23)."),
    CharLimit("tiktok", "post", 2200,
              "https://developers.tiktok.com/doc/content-posting-api-reference-direct-post", READ_ON, True,
              "Caption ('title') through the Content Posting API, counted in UTF-16 units."),
    CharLimit("whatsapp", "message", 4096,
              "https://developers.facebook.com/docs/whatsapp/cloud-api/messages/text-messages",
              READ_ON, True, "Cloud API text.body."),
    CharLimit("linkedin", "message", 8000,
              "https://connectsafely.ai/articles/linkedin-message-character-limit-guide-2026", READ_ON, False,
              "No LinkedIn page states a direct-message limit; 8,000 is the commonly cited "
              "figure, from a secondary source."),
    # E-mail has no platform limit. These are house rules: a first-contact
    # e-mail that does not fit a phone screen or a preview line is not read.
    CharLimit("email", "subject", 70, "", READ_ON, False,
              "House rule, not a platform limit: about what a mail client shows in a preview."),
    CharLimit("email", "message", 1500, "", READ_ON, False,
              "House rule, not a platform limit: a short first-contact e-mail."),
)

_LIMITS_BY_KEY = {(limit.channel, limit.part): limit for limit in LIMITS}
POST_CHANNELS: tuple[str, ...] = tuple(lim.channel for lim in LIMITS if lim.part == "post")
MESSAGE_CHANNELS: tuple[str, ...] = ("email", "whatsapp", "linkedin")


def char_limit(channel: str, part: str) -> CharLimit | None:
    """The limit for `part` ("post", "message", "subject") on `channel`, or None if none is known."""
    return _LIMITS_BY_KEY.get((channel.strip().lower(), part))


# Post formats a channel takes (Goal 4's plan items, Goal 5's posts). A house
# rule from how each platform's composer works, not a figure read from a
# platform page: Instagram has no text-only or link post, TikTok is video and
# photo carousels, X and Facebook take plain text. "story" is a 24-hour
# story; "short_video" is a Reel / Short / TikTok-style clip.
POST_FORMATS: dict[str, tuple[str, ...]] = {
    "facebook": ("image", "carousel", "short_video", "story", "text", "link"),
    "instagram": ("image", "carousel", "short_video", "story"),
    "linkedin": ("image", "carousel", "short_video", "text", "link"),
    "x": ("image", "short_video", "text", "link"),
    "tiktok": ("short_video", "carousel"),
}
ALL_POST_FORMATS: tuple[str, ...] = tuple(dict.fromkeys(f for fs in POST_FORMATS.values() for f in fs))


def post_formats(channel: str) -> tuple[str, ...]:
    """The formats `channel` takes, or () for a channel with no post formats."""
    return POST_FORMATS.get(channel.strip().lower(), ())


# --- contact channels of a lead -------------------------------------------------------

CONTACT_TYPES: tuple[str, ...] = (
    "email_generic", "phone_business", "whatsapp_business", "contact_form", "company_page",
)
LEAD_COMPANY_FIELD = "company"
LEAD_WEBSITE_FIELD = "website"
LEAD_REGION_FIELD = "region"
LEAD_CONTACTS_FIELD = "contacts"

# Role mailboxes: they reach a business, not a person. The transliterated words
# are how Arabic-market businesses often name the same mailboxes
# (mabiaat = sales, istifsar = enquiry, hajz = booking, talabat = orders,
# tawasol = contact, khidma = service, daam = support, marhaba / ahlan = hello).
ROLE_LOCAL_PARTS: frozenset[str] = frozenset({
    "info", "information", "contact", "contactus", "sales", "hello", "hi", "support", "office",
    "booking", "bookings", "book", "orders", "order", "admin", "enquiries", "enquiry",
    "inquiries", "inquiry", "reservations", "reservation", "reserve", "team", "help",
    "service", "services", "customerservice", "care", "mail", "general", "reception", "store", "shop",
    "mabiaat", "mabeat", "mabe3at", "istifsar", "estefsar", "istifsarat", "estefsarat",
    "hajz", "hagz", "7agz", "talabat", "tawasol", "tawasul", "khidma", "khedma", "daam", "da3m",
    "marhaba", "ahlan",
})
# Free-mail providers: an address there is somebody's own mailbox unless its
# local part names the company.
FREE_MAIL_DOMAINS: frozenset[str] = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.fr", "yahoo.de", "yahoo.co.uk", "ymail.com",
    "hotmail.com", "hotmail.fr", "hotmail.de", "outlook.com", "outlook.fr", "outlook.de", "live.com",
    "live.fr", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "gmx.de", "gmx.net", "gmx.com",
    "web.de", "t-online.de", "orange.fr", "free.fr", "laposte.net", "mail.ru", "yandex.com",
    "yandex.ru", "proton.me", "protonmail.com", "zoho.com", "mail.com",
})

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# Labels that are part of a public suffix ("acme.com.eg"), not the company's name.
_SECOND_LEVEL = frozenset({"com", "co", "net", "org", "gov", "edu", "ac", "biz", "info", "ltd", "plc"})


@dataclass(frozen=True)
class ContactVerdict:
    """The answer of validate_contact: ok, or not ok with the reason."""
    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


_OK = ContactVerdict(True)


def _refuse(reason: str) -> ContactVerdict:
    return ContactVerdict(False, reason)


def _is_http_url(value: str) -> bool:
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def domain_label(website: str) -> str:
    """The name part of a website's domain: 'https://www.acme.com.eg/x' -> 'acme'."""
    labels = normalise_domain(website).split(".")
    if len(labels) < 2:
        return labels[0] if labels else ""
    labels = labels[:-1]  # the top-level domain
    if len(labels) >= 2 and labels[-1] in _SECOND_LEVEL:
        labels = labels[:-1]
    return labels[-1]


def _compact(text: str) -> str:
    """Letters and digits of a normalised name, no spaces: 'Acme Coffee' -> 'acmecoffee'."""
    return "".join(c for c in normalise_name(text) if c.isalnum())


def _phone_digits(value: str) -> str:
    return re.sub(r"[\s().\-/]", "", value.strip()).removeprefix("+").removeprefix("00")


# Leading articles a mailbox usually leaves out ("The Nile Cafe" -> nilecafe@).
_ARTICLES = frozenset({"the", "al", "el", "le", "la", "les", "der", "die", "das"})
# Role words as they can appear inside a free-mail local part once digits and
# separators are gone; the few transliterations spelled with digits (7agz, da3m)
# are left out, because without their digits they are other short words.
_ROLE_AFFIXES = frozenset(w for w in ROLE_LOCAL_PARTS if w.isalpha())
# Words that say what kind of business it is, not which one: a mailbox may
# leave them out ("Acme Coffee Roasters" -> acme@), but they never stand for the
# business alone (cafe@ is not "Café Nil").
_GENERIC_NAME_WORDS = frozenset({
    "cafe", "coffee", "roasters", "roastery", "restaurant", "bakery", "kitchen", "bar", "shop", "store",
    "salon", "studio", "clinic", "hotel", "house", "center", "centre", "group", "company", "co", "ltd",
    "llc", "inc", "gmbh", "sarl", "trading", "services",
})
# A shortened name must be at least this long, so a word such as "nil" or "bon"
# alone does not stand for a business; the full name may be 3 letters.
_MIN_SHORT_NAME = 4


def _latin_letters(text: str) -> str:
    """Lower-case ASCII letters of `text`, accents folded ('Café' -> 'cafe'), all else dropped."""
    folded = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in folded if "a" <= c <= "z")


def _mailbox_names(company_name: str, website: str) -> set[str]:
    """The spellings a free-mail local part may have to stand for the business.

    The company's Latin words run together, after a leading article, whole or
    with generic words (_GENERIC_NAME_WORDS) dropped from either end ("The Acme
    Coffee Roasters" -> acmecoffeeroasters, acmecoffee, acme; "Café Nil" ->
    cafenil only, since "nil" is too short and "cafe" is generic), and the
    website's domain label. A name with no Latin letters (an Arabic name) gives
    nothing: code has no transliteration it could trust, so only the domain
    label can tie a Latin mailbox to such a business.
    """
    words = [w for w in (_latin_letters(w) for w in normalise_name(company_name).split()) if w]
    while len(words) > 1 and words[0] in _ARTICLES:
        words = words[1:]
    names = {"".join(words)} if len("".join(words)) >= 3 else set()
    start, end = 0, len(words)
    while end - start > 1 and words[end - 1] in _GENERIC_NAME_WORDS:
        end -= 1
        names.add("".join(words[start:end]))
    while end - start > 1 and words[start] in _GENERIC_NAME_WORDS:
        start += 1
        names.add("".join(words[start:end]))
    names = {n for n in names if len(n) >= _MIN_SHORT_NAME or n == "".join(words)}
    label = _latin_letters(domain_label(website)) if website.strip() else ""
    if len(label) >= 3:
        names.add(label)
    return names


def _place_affixes(website: str) -> set[str]:
    """Place words a free-mail local part may carry: the website's two-letter
    country suffix (bestbeans.com.eg -> "eg"). The lead's region is not used:
    the done criterion and the channel map call validate_contact without it, and
    a rule only the save tool could apply would let a stored lead fail later."""
    host = normalise_domain(website) if website.strip() else ""
    tld = host.rsplit(".", 1)[-1] if "." in host else ""
    return {tld} if len(tld) == 2 and tld.isalpha() else set()


def _is_business_mailbox(local: str, company_name: str, website: str) -> bool:
    """Is a free-mail local part the business itself (see _check_email)?"""
    names = _mailbox_names(company_name, website)
    if not names:
        return False
    affixes = _ROLE_AFFIXES | _place_affixes(website)
    seen = {_latin_letters(local)}
    frontier = set(seen)
    for _ in range(3):  # a role word and a place word on either side is plenty
        stripped = set()
        for text in frontier:
            for affix in affixes:
                if text.startswith(affix) and len(text) > len(affix):
                    stripped.add(text[len(affix):])
                if text.endswith(affix) and len(text) > len(affix):
                    stripped.add(text[:-len(affix)])
        frontier = stripped - seen
        seen |= stripped
    return bool(seen & names)


def _check_email(value: str, company_name: str, website: str) -> ContactVerdict:
    """An e-mail contact: a role mailbox or the business's own mailbox, never a person's.

    On the business's own domain: a role local part (info@, sales@, ...) or one
    that contains the company's name. Such a role address is accepted even when
    its domain is not the lead's website (info@other-company.com for acme.com):
    businesses do use a group, agency or older domain, a role mailbox reaches the
    business and not a person, the page it was listed on is stored with it, and
    the owner sees the address in the delivery approval before anything is sent.
    Requiring listed_on to be the lead's own site would refuse the common case of
    an address found on a Maps or directory listing, which is a larger change
    than the risk it removes.

    On a free-mail domain (gmail.com, ...) the mailbox is somebody's own unless
    the local part IS the business. With separators and digits removed and
    accents folded, it must equal one of _mailbox_names (the company's Latin
    words whole or without generic words such as cafe / coffee / shop at either
    end, or the website's domain label),
    optionally with role words (info, sales, contact, orders, hello, ...) or the
    website's country suffix before or after it. For "Acme Cafe" (acme.com):

    - accepted: acmecafe@, acme.cafe@, acme@, acmecafe2020@, acme.cafe.info@,
      info.acme@, orders.acme@; bestbeans.eg@ for a site bestbeans.com.eg.
    - refused: sarah.acme@, acmejohn@, john.acme.cafe@, info@ (a role word alone
      names no business), cafe@ (a generic word alone is not the name).

    The name merely appearing next to other letters is not enough: that is how a
    person's mailbox at the business looks (sarah.acme@gmail.com).

    An Arabic-named business ("كافيه النيل") has no Latin letters code could
    compare, so a Latin mailbox such as elnilecafe@gmail.com can be tied to it only
    through the website's domain label (elnilecafe.com). Without that it is
    refused, and the agent is told to store another contact.
    """
    value = value.strip().removeprefix("mailto:")
    if not _EMAIL.match(value):
        return _refuse(f"{value!r} is not an e-mail address")
    local, _, domain = value.lower().rpartition("@")
    local = local.split("+", 1)[0]
    if normalise_domain(domain) in FREE_MAIL_DOMAINS:
        if _is_business_mailbox(local, company_name, website):
            return _OK
        if not _mailbox_names(company_name, website):
            return _refuse(f"{value!r} is on a free-mail domain and nothing ties it to the business: "
                           "the company name has no Latin letters to compare and no website domain "
                           "matches it. Store another contact (the business's phone, WhatsApp, page "
                           "or an address on its own domain)")
        return _refuse(f"{value!r} is a personal mailbox on a free-mail domain: on free mail only an "
                       "address whose name is the business itself (e.g. acmecafe@, info.acmecafe@) "
                       "is accepted, not one with a person's name next to it")
    names = [n for n in (_compact(company_name), domain_label(website)) if len(n) >= 3]
    names_company = any(n in re.sub(r"[^a-z0-9]", "", local) for n in names)
    first = re.split(r"[._\-0-9]", local, maxsplit=1)[0]
    if local in ROLE_LOCAL_PARTS or first in ROLE_LOCAL_PARTS or names_company:
        return _OK
    return _refuse(f"{value!r} looks like a person's mailbox: only role addresses (info@, sales@, ...) "
                   "or addresses that name the company are accepted")


# E.164: at most 15 digits with the country code. Below 7 digits a number is a
# short code or an extension, not a line a business publishes for the public.
MIN_PHONE_DIGITS = 7
MAX_PHONE_DIGITS = 15


def _is_digit_run(digits: str) -> bool:
    """One repeated digit (0000000), or a plain ascending or descending run
    (1234567, 0123456789, 9876543; wrapping 9 -> 0 counts): filler, not a number."""
    steps = {(int(b) - int(a)) % 10 for a, b in itertools.pairwise(digits)}
    return steps in ({0}, {1}, {9})


def _check_phone(value: str) -> ContactVerdict:
    """Digits after dropping spaces, dots, dashes, brackets, slashes and a leading
    + or 00: MIN_PHONE_DIGITS to MAX_PHONE_DIGITS of them, and not filler. The
    filler rule looks at the whole number only: a country code followed by a
    run (+20 1234567) is not caught, since code cannot tell where a country
    code ends for every country."""
    digits = _phone_digits(value)
    if not digits.isdigit() or not MIN_PHONE_DIGITS <= len(digits) <= MAX_PHONE_DIGITS:
        return _refuse(f"{value!r} is not a phone number ({MIN_PHONE_DIGITS} to {MAX_PHONE_DIGITS} "
                       "digits, E.164 allows at most 15)")
    if _is_digit_run(digits):
        return _refuse(f"{value!r} is one repeated digit or a plain run of digits, not a real number")
    return _OK


# Names that never reach the public internet: RFC 6761 / 6762 / 8375 special-use
# and the private suffixes companies use inside their networks.
_PRIVATE_SUFFIXES = ("localhost", "local", "internal", "intranet", "lan", "home.arpa",
                     "localdomain", "corp", "private")


def public_url_problem(url: str) -> str:
    """Why `url` is not a public http(s) web page ("" when it is one).

    Refused: a scheme other than http(s), no host, localhost, an IP address
    (v4 or v6), a host without a dot, a host whose last label is a number, and
    the private suffixes in _PRIVATE_SUFFIXES (.local, .internal, .lan, ...).
    A lead is public business data, so its website, source and the pages its
    contacts were listed on must be pages anyone can open.

    The documentation names .example and .test (RFC 2606) are let through on
    purpose: they cannot appear on the real web either, but the test fixtures of
    every goal use them (zamalekroasters.example, ...) as stand-ins for a real
    site, and refusing them would make those fixtures invalid leads.
    """
    text = (url or "").strip()
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return f"{text!r} is not a URL"
    if parts.scheme not in ("http", "https") or not host:
        return f"{text!r} is not an http(s) URL"
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return f"{text!r} points at an IP address, not a public web site"
    labels = host.lower().split(".")
    if len(labels) < 2 or labels[-1].isdigit():
        return f"{text!r} has no public domain name ({host!r})"
    if any(host.lower() == s or host.lower().endswith("." + s) for s in _PRIVATE_SUFFIXES):
        return f"{text!r} is on a private or local name ({host!r}), not a public web site"
    return ""


def _host_is(host: str, domain: str) -> bool:
    """`host` is `domain` or one of its sub-hosts. Never a plain endswith:
    "notlinkedin.com".endswith("linkedin.com") is True, and that is another site."""
    return host == domain or host.endswith("." + domain)


def _whatsapp_number(value: str) -> str:
    """The digits of a WhatsApp number, from a number or a wa.me / api.whatsapp.com link."""
    value = value.strip()
    if "://" in value or value.startswith(("wa.me", "api.whatsapp.com")):
        url = value if "://" in value else "https://" + value
        parts = urlsplit(url)
        host = normalise_domain(url)
        if host == "wa.me":
            return parts.path.strip("/").split("/")[0]
        if _host_is(host, "whatsapp.com"):
            return parse_qs(parts.query).get("phone", [""])[0]
        return ""
    return value


# Leading LinkedIn path segments that come before the real path: the mobile-lite
# site (/mwlite/in/<x>) and a language code (/ar/in/<x>, /pt-br/in/<x>).
_LINKEDIN_PREFIX = re.compile(r"mwlite|[a-z]{2}(?:-[a-z]{2})?")


def _linkedin_segments(segments: list[str]) -> list[str]:
    """LinkedIn path segments with the mwlite / language prefixes dropped.
    "in" is never dropped although it looks like a language code: it is the
    profile section itself. Only leading segments go, so company/in-x and
    company/acme/in/x keep their first segment and stay company pages."""
    i = 0
    while i < len(segments) and segments[i] not in ("in", "pub") and _LINKEDIN_PREFIX.fullmatch(segments[i]):
        i += 1
    return segments[i:]


def person_page(url: str) -> str:
    """Why `url` is a person's page ("" when it is not).

    The plan allows public business data only, so a page that belongs to a
    person is refused for every contact type, as the contact itself and as the
    page it was listed on, and a goal's Lead model refuses it as the lead's
    website or source with this helper. These are the platform URL shapes that
    name a person and never a business: LinkedIn /in/<x> and /pub/<x> (also
    behind /mwlite/ or a language code) and the old /profile/view; Facebook
    /people/ and profile.php. On Instagram, X, TikTok and the others a person
    and a business use the same URL shape, so the URL cannot tell. Facebook
    also serves some newer business pages at profile.php?id=...; such a page
    is refused too, and the lead keeps its other contacts.
    """
    text = (url or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text if "://" in text else "https://" + text)
    except ValueError:
        return ""
    host = _platform_host(normalise_domain(text))
    segments = [s.lower() for s in parts.path.split("/") if s]
    if host == "linkedin.com":
        segments = _linkedin_segments(segments)
        if segments[:1] in (["in"], ["pub"]) and len(segments) > 1:
            return f"a person's LinkedIn profile (linkedin.com/{segments[0]}/)"
        if segments[:2] == ["profile", "view"]:
            return "a person's LinkedIn profile (linkedin.com/profile/view)"
    if host == "facebook.com":
        if segments[:1] == ["profile.php"]:
            return "a Facebook personal profile (facebook.com/profile.php)"
        if segments[:1] == ["people"]:
            return "a Facebook personal profile (facebook.com/people/)"
    return ""


_person_page = person_page  # the name the contact checks have used since the first review


def _check_company_page(value: str) -> ContactVerdict:
    if not _is_http_url(value):
        return _refuse(f"{value!r} is not an http(s) URL")
    not_public = public_url_problem(value)
    if not_public:
        return _refuse(not_public)
    host = normalise_domain(value)
    segments = [s for s in urlsplit(value).path.lower().split("/") if s]
    if _host_is(host, "linkedin.com"):
        if segments[:1] in (["company"], ["showcase"]) and len(segments) >= 2:
            return _OK
        if segments[:1] == ["in"]:
            return _refuse(f"{value!r} is a person's LinkedIn profile (linkedin.com/in/); "
                           "only company pages are accepted")
        return _refuse(f"{value!r} is not a LinkedIn company page (linkedin.com/company/...)")
    platform = _platform_host(host)
    if platform is not None and not segments:
        return _refuse(f"{value!r} is the platform's home page, not a brand page")
    if platform is not None and not _platform_path(platform, value):
        # a post, a search, a section of the platform: it names no one business
        return _refuse(f"{value!r} is not the page of one business on {platform}")
    return _OK


def validate_contact(channel_type: str, value: str, listed_on: str,
                     company_name: str = "", website: str = "") -> ContactVerdict:
    """Is (`channel_type`, `value`) a business contact we may store?

    `listed_on` is the public page the contact was found on; it is required for
    every type, so the owner can see where it came from.
    """
    if channel_type not in CONTACT_TYPES:
        return _refuse(f"unknown contact type {channel_type!r}; allowed: {', '.join(CONTACT_TYPES)}")
    if not value or not value.strip():
        return _refuse("the contact value is empty")
    if not _is_http_url(listed_on or ""):
        return _refuse("a contact needs the public http(s) URL it was listed on")
    not_public = public_url_problem(listed_on)
    if not_public:
        return _refuse(f"the page the contact was listed on is not public: {not_public}")
    for part, url in (("value", value), ("listed_on page", listed_on)):
        person = _person_page(url)
        if person:
            return _refuse(f"the contact's {part} {url.strip()!r} is {person}; only public business "
                           "data is stored, never a person's page")
    if channel_type == "email_generic":
        return _check_email(value, company_name, website)
    if channel_type == "phone_business":
        return _check_phone(value)
    if channel_type == "whatsapp_business":
        number = _whatsapp_number(value)
        if not number:
            return _refuse(f"{value!r} is not a WhatsApp number or wa.me link")
        return _check_phone(number)
    if channel_type == "contact_form":
        if not _is_http_url(value):
            return _refuse(f"{value!r} is not an http(s) URL of a contact form")
        not_public = public_url_problem(value)
        return _refuse(not_public) if not_public else _OK
    return _check_company_page(value)


# --- message channel -> lead contact ----------------------------------------------------

# A message on the left may go only to a lead contact of the type on the right.
MESSAGE_TO_CONTACT: dict[str, str] = {
    "email": "email_generic",
    "whatsapp": "whatsapp_business",
    "linkedin": "company_page",
}


def _contacts(lead_data: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    contacts = lead_data.get(LEAD_CONTACTS_FIELD) or []
    return [c for c in contacts if isinstance(c, Mapping)]


def fitting_channel(message_channel: str, lead_data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The lead's first valid contact a `message_channel` message may go to, or None.

    WhatsApp goes only to a whatsapp_business contact (not to any phone);
    LinkedIn only to a linkedin.com/company/ page, never to a person.
    """
    wanted = MESSAGE_TO_CONTACT.get(message_channel.strip().lower())
    if wanted is None:
        return None
    company = str(lead_data.get(LEAD_COMPANY_FIELD) or "")
    website = str(lead_data.get(LEAD_WEBSITE_FIELD) or "")
    for contact in _contacts(lead_data):
        if contact.get("type") != wanted:
            continue
        value = str(contact.get("value") or "")
        if not validate_contact(wanted, value, str(contact.get("listed_on") or ""), company, website):
            continue
        if message_channel == "linkedin" and not _host_is(normalise_domain(value), "linkedin.com"):
            continue  # a brand page elsewhere is a contact, but not a LinkedIn one
        return contact
    return None


# --- lead keys ----------------------------------------------------------------------------

# Store and site builders that serve many businesses under one host by PATH:
# salla.sa/<store> (Saudi shops) and taplink.cc/<name> (link-in-bio pages). The
# key is the host plus the first segment. Only builders known to be path-based
# are listed: a builder that gives each shop its own sub-domain (Shopify's
# <shop>.myshopify.com, Wix's own <user>.wixsite.com host, Blogger, WordPress.com,
# business.site, Squarespace, Weebly) needs no rule, because its host already
# differs per shop and the normalised host is the key.
PATH_SITE_BUILDERS: frozenset[str] = frozenset({"salla.sa", "taplink.cc"})
# Builders with a sub-domain per USER and a path per SITE: one user may run
# several businesses' sites, so the key is the user's sub-host plus the site
# segment (<user>.wixsite.com/<site>), never the sub-host alone.
USER_HOST_SITE_BUILDERS: frozenset[str] = frozenset({"wixsite.com"})
# Hosts where many businesses share one domain, so the page path tells them apart.
PLATFORM_HOSTS: frozenset[str] = frozenset({
    "facebook.com", "instagram.com", "linkedin.com", "wa.me", "linktr.ee", "google.com",
    "x.com", "tiktok.com", "youtube.com", "t.me", "snapchat.com", "pinterest.com",
    "threads.net", "yelp.com", "tripadvisor.com", "booking.com", "talabat.com", "elmenus.com",
    "foursquare.com", "beacons.ai", "bio.link", "sites.google.com", "youtu.be",
    *PATH_SITE_BUILDERS,
})
# Other spellings of the same platforms. A sub-host of any of these (m., web.,
# ar-ar., business., chat., docs., ...) belongs to the same platform: see _platform_host.
_HOST_ALIASES = {
    "fb.com": "facebook.com", "fb.me": "facebook.com", "m.me": "facebook.com",
    "twitter.com": "x.com", "instagr.am": "instagram.com", "threads.com": "threads.net",
    "telegram.me": "t.me", "api.whatsapp.com": "wa.me", "whatsapp.com": "wa.me",
    "maps.google.com": "google.com",
}
# Platforms with a domain per country: google.com.eg, tripadvisor.co.uk, yelp.de.
_COUNTRY_DOMAIN = re.compile(r"(google|tripadvisor|yelp|pinterest)\.(?:com?\.)?[a-z]{2,3}")
# Link shorteners, of a platform (maps.app.goo.gl, g.page, lnkd.in, pin.it) or
# general. The short id is all the URL says, so it is the key, with its case
# (short ids are case-sensitive): two businesses never share one, though one
# business shared twice may get two keys. Without these, every short link
# would be the one key "maps.app.goo.gl".
SHORT_LINK_HOSTS: frozenset[str] = frozenset({
    "maps.app.goo.gl", "goo.gl", "g.page", "g.co", "forms.gle", "lnkd.in", "pin.it",
    "bit.ly", "t.co", "tinyurl.com", "ow.ly", "buff.ly", "rebrand.ly", "cutt.ly", "is.gd",
    "wa.link",  # WhatsApp chat links made by a third-party generator
})
# Short-link path words that are a section, not an id (goo.gl/maps/<id>, g.page/r/<id>).
_SHORT_SECTIONS = frozenset({"maps", "r", "kgs"})
# Path segments that are a section of a platform, never a business's own name
# (the default rule for a platform without its own rule below).
_GENERIC_SEGMENTS = frozenset({"pages", "pg", "company", "showcase", "school", "maps", "place",
                               "biz", "groups", "people", "channel", "c", "user", "s"})


def _platform_host(host: str) -> str | None:
    """The platform a host belongs to, or None for an ordinary website.

    The host and then each parent domain is looked up, label by label, so any
    sub-host of a platform (business.facebook.com, chat.whatsapp.com,
    docs.google.com) is that platform and the most specific entry wins
    (sites.google.com before google.com). Comparing whole labels is what keeps
    "notfacebook.com" an ordinary website.
    """
    labels = host.split(".")
    for i in range(len(labels) - 1):
        candidate = ".".join(labels[i:])
        candidate = _HOST_ALIASES.get(candidate, candidate)
        if candidate in PLATFORM_HOSTS:
            return candidate
        country = _COUNTRY_DOMAIN.fullmatch(candidate)
        if country:
            return f"{country.group(1)}.com"
    return None


# --- the part of a platform URL that names one business ---------------------------------
#
# One rule per platform: (path segments, query) -> the identifying part, or ""
# when the URL names no single business (a post, a video, a search, a section
# of the platform, the home page). A rule never returns only section words.
# Hosts, "www.", the mobile host, a trailing slash, the query string and the
# fragment never reach the key unless the rule reads an id from the query.

def _handle(segment: str) -> str:
    """A user or page name as the platform resolves it: case does not matter,
    every other character does ("acme.cafe" and "acme_cafe" are two accounts)."""
    return unicodedata.normalize("NFKC", unquote(segment)).casefold()


def _place_name(segment: str) -> str:
    """A place name in a maps URL ("Acme+Cafe", "Acme%20Cafe"): a name, compared as names are."""
    return normalise_name(unquote_plus(segment)).replace(" ", "+")


def _first_handle(raw: list[str], no_business: frozenset[str]) -> str:
    """The first segment as a user name, unless it is a section of the platform."""
    if not raw:
        return ""
    first = raw[0].lower()
    if first in no_business or first in _GENERIC_SEGMENTS:
        return ""
    return _handle(raw[0])


def _default_path(raw: list[str], query: str) -> str:
    return _first_handle(raw, frozenset())


def _no_business(raw: list[str], query: str) -> str:
    return ""  # youtu.be/<id> is a video


_FACEBOOK_NO_BUSINESS = frozenset({
    "share", "sharer", "sharer.php", "watch", "reel", "reels", "photo", "photo.php", "photos",
    "story.php", "permalink.php", "posts", "videos", "video.php", "events", "hashtag", "search",
    "login", "login.php", "home.php", "marketplace", "gaming", "help", "policies", "privacy", "legal",
    "ads", "business", "l.php", "dialog", "plugins", "tr", "notes", "media", "stories", "friends",
    "messages", "notifications", "settings", "bookmarks", "groups", "live", "fundraisers", "jobs",
    "places", "public", "directory", "watchparty",
})


def _facebook(raw: list[str], query: str) -> str:
    low = [s.lower() for s in raw]
    if not raw:
        return ""
    if low[0] == "profile.php":
        page_id = parse_qs(query).get("id", [""])[0].strip()
        return f"profile.php?id={page_id}" if page_id.isdigit() else ""
    if low[0] == "p":  # facebook.com/p/<Name-123>/: the newer page address
        return f"p/{_handle(raw[1])}" if len(raw) > 1 else ""
    if low[0] == "pg":  # facebook.com/pg/<name>/about: the same page as facebook.com/<name>
        return _facebook_user(raw[1:])
    if low[0] == "pages":
        rest = raw[1:]
        if rest[:1] and rest[0].lower() == "category":
            rest = rest[2:3]  # pages/category/<category>/<name-id>: the category is not the page
        elif len(rest) > 1 and rest[1].isdigit():
            rest = rest[:2]  # pages/<name>/<id>: the id tells two pages of one name apart
        else:
            rest = rest[:1]
        return "pages/" + "/".join(_handle(s) for s in rest) if rest else ""
    if low[0] == "people":
        rest = raw[1:3] if len(raw) > 2 and raw[2].isdigit() else raw[1:2]
        return "people/" + "/".join(_handle(s) for s in rest) if rest else ""
    return _facebook_user(raw)


def _facebook_user(raw: list[str]) -> str:
    """A Facebook user name with its dots dropped. Facebook ignores dots in a
    user name (facebook.com/Acme.Cafe is facebook.com/acmecafe), so keeping
    them would give one page two keys. Only here: a /p/<Name-id> or pages/...
    segment is a title, not a user name, and on Instagram and the others a dot
    is part of the name (acme.cafe and acmecafe are two accounts)."""
    return _first_handle(raw, _FACEBOOK_NO_BUSINESS).replace(".", "")


_INSTAGRAM_NO_BUSINESS = frozenset({
    "p", "reel", "reels", "tv", "explore", "accounts", "direct", "about", "legal", "developer",
    "web", "challenge", "emails", "stories", "tags",
})


def _instagram(raw: list[str], query: str) -> str:
    low = [s.lower() for s in raw]
    if low[:2] == ["explore", "locations"] and len(raw) > 2:
        return f"explore/locations/{unquote(raw[2])}"  # a place page, by its id
    if low[:1] == ["stories"] and len(raw) > 1:
        return _first_handle(raw[1:], _INSTAGRAM_NO_BUSINESS | {"highlights"})  # the account's own key
    return _first_handle(raw, _INSTAGRAM_NO_BUSINESS)


def _linkedin(raw: list[str], query: str) -> str:
    raw = raw[len(raw) - len(_linkedin_segments([s.lower() for s in raw])):]  # /mwlite/, /ar/ prefixes
    low = [s.lower() for s in raw]
    if low[:1] in (["company"], ["showcase"], ["school"], ["in"]) and len(raw) > 1:
        return f"{low[0]}/{_handle(raw[1])}"
    if low[:1] == ["pub"] and len(raw) > 1:
        return "pub/" + "/".join(_handle(s) for s in raw[1:5])  # the id is in the segments after the name
    return ""  # feed, jobs, posts, pulse, search: no business


def _whatsapp(raw: list[str], query: str) -> str:
    low = [s.lower() for s in raw]
    if low[:1] == ["message"] and len(raw) > 1:
        return f"message/{unquote(raw[1])}"  # a business's short message link: its code is the id
    if low[:1] == ["c"] and len(raw) > 1:
        number = raw[1]  # wa.me/c/<number>: a business catalogue
    elif not raw or low[0] == "send":
        number = parse_qs(query).get("phone", [""])[0]
    else:
        number = raw[0]
    digits = _phone_digits(unquote(number))
    return digits if digits.isdigit() else ""  # a group invite or a channel names no business


_MAPS_FEATURE_ID = re.compile(r"0x[0-9a-f]+:(0x[0-9a-f]+)")
_MAPS_PLACE_ID = re.compile(r"place_id[:=]([A-Za-z0-9_-]{10,})")


def _google(raw: list[str], query: str) -> str:
    """A Maps place by its cid (also read from the hex feature id, whose second
    half is the cid, and from a search result's ludocid), else its place id
    (case-sensitive), else the place name segment of /maps/place/<name>.
    Directions, a search and a bare map name no business."""
    low = [s.lower() for s in raw]
    if low[:1] == ["maps"]:
        raw, low = raw[1:], low[1:]
    if low[:1] == ["dir"]:
        return ""  # directions carry two places' ids
    params = parse_qs(query)
    for name in ("cid", "ludocid"):
        value = params.get(name, [""])[0].strip()
        if value.isdigit():
            return f"maps?cid={int(value)}"
    text = unquote("/".join(raw) + "?" + query)
    feature = _MAPS_FEATURE_ID.search(text.lower())
    if feature:
        return f"maps?cid={int(feature.group(1), 16)}"
    place = _MAPS_PLACE_ID.search(text)
    if place:
        return f"maps/place_id/{place.group(1)}"
    if low[:1] == ["place"] and len(raw) > 1 and not raw[1].startswith("@"):
        # Only a name: two branches of one name share it, as they share the name.
        return f"maps/place/{_place_name(raw[1])}"
    return ""


def _google_sites(raw: list[str], query: str) -> str:
    low = [s.lower() for s in raw]
    if low[:1] in (["view"], ["site"]) and len(raw) > 1:
        return f"{low[0]}/{_handle(raw[1])}"
    if low[:1] == ["a"] and len(raw) > 2:
        return f"a/{_handle(raw[1])}/{_handle(raw[2])}"  # sites.google.com/a/<domain>/<site>
    return ""


_X_NO_BUSINESS = frozenset({
    "home", "search", "explore", "hashtag", "i", "intent", "share", "notifications", "messages",
    "settings", "login", "signup", "tos", "privacy", "compose", "logout", "search-advanced",
})


def _x(raw: list[str], query: str) -> str:
    return _first_handle(raw, _X_NO_BUSINESS)  # x.com/<user>/status/<id> is still <user>


def _at_handle(raw: list[str], query: str) -> str:
    """TikTok and Threads: only an @name is an account; anything else is content."""
    if raw and raw[0].startswith("@") and len(raw[0]) > 1:
        return _handle(raw[0])
    return ""


_YOUTUBE_NO_BUSINESS = frozenset({
    "watch", "shorts", "playlist", "results", "embed", "live", "feed", "hashtag", "redirect",
    "attribution_link", "account", "premium", "gaming", "music", "kids", "t", "about",
    "howyoutubeworks", "post", "signin", "logout",
})


def _youtube(raw: list[str], query: str) -> str:
    low = [s.lower() for s in raw]
    if not raw:
        return ""
    if raw[0].startswith("@") and len(raw[0]) > 1:
        return _handle(raw[0])
    if low[0] == "channel" and len(raw) > 1:
        return f"channel/{unquote(raw[1])}"  # channel ids are case-sensitive
    if low[0] in ("c", "user") and len(raw) > 1:
        return f"{low[0]}/{_handle(raw[1])}"
    return _first_handle(raw, _YOUTUBE_NO_BUSINESS)


_TELEGRAM_NO_BUSINESS = frozenset({
    "joinchat", "addstickers", "share", "proxy", "socks", "setlanguage", "addemoji", "iv", "login",
    "addlist", "boost",
})


def _telegram(raw: list[str], query: str) -> str:
    if raw[:1] and raw[0].lower() == "s":
        raw = raw[1:]  # t.me/s/<name>: the web preview of the same channel
    if raw and raw[0].startswith("+"):
        return ""  # an invite link
    return _first_handle(raw, _TELEGRAM_NO_BUSINESS)


def _snapchat(raw: list[str], query: str) -> str:
    if raw[:1] and raw[0].lower() == "add" and len(raw) > 1:
        return "@" + _handle(raw[1])  # snapchat.com/add/<name> is snapchat.com/@<name>
    return _at_handle(raw, query)


_PINTEREST_NO_BUSINESS = frozenset({
    "pin", "search", "ideas", "today", "explore", "categories", "business", "login", "settings",
    "topics", "_", "about", "videos",
})


def _pinterest(raw: list[str], query: str) -> str:
    return _first_handle(raw, _PINTEREST_NO_BUSINESS)


def _yelp(raw: list[str], query: str) -> str:
    if raw[:1] and raw[0].lower() == "biz" and len(raw) > 1:
        return f"biz/{_handle(raw[1])}"
    return ""


_TRIPADVISOR_ID = re.compile(r"-d(\d+)(?:-|\.html|$)")


def _tripadvisor(raw: list[str], query: str) -> str:
    # Restaurant_Review-g294201-d1234567-Reviews-Acme-Cairo.html: d<id> is the place
    match = _TRIPADVISOR_ID.search(raw[0]) if raw else None
    return f"d{match.group(1)}" if match else ""


def _booking(raw: list[str], query: str) -> str:
    low = [s.lower() for s in raw]
    if low[:1] == ["hotel"] and len(raw) > 2:
        slug = low[2].removesuffix(".html").split(".")[0]  # acme.en-gb.html -> acme
        return f"hotel/{low[1]}/{slug}" if slug else ""
    return ""


def _talabat(raw: list[str], query: str) -> str:
    low = [s.lower() for s in raw]
    for i, segment in enumerate(low[:-1]):
        if segment in ("restaurant", "restaurants") and low[i + 1].isdigit():
            return "/".join(low[:i + 2])  # <country>/restaurant/<id>
    return ""


_ELMENUS_NO_BUSINESS = frozenset({
    "search", "offers", "login", "signup", "about", "blog", "delivery", "dine-out", "restaurants",
    "collections",
})


def _elmenus(raw: list[str], query: str) -> str:
    low = [s.lower() for s in raw]
    if len(raw) >= 2 and low[0] not in _ELMENUS_NO_BUSINESS and low[1] not in _ELMENUS_NO_BUSINESS:
        return f"{low[0]}/{_handle(raw[1])}"  # elmenus.com/<city>/<place>
    return ""


def _foursquare(raw: list[str], query: str) -> str:
    low = [s.lower() for s in raw]
    if low[:1] == ["v"] and len(raw) > 2:
        return f"v/{low[2]}"  # v/<name>/<id>: the id is the venue
    if low[:1] == ["v"] and len(raw) == 2:
        return f"v/{_handle(raw[1])}"
    return ""


_LINK_IN_BIO_NO_BUSINESS = frozenset({
    "admin", "login", "register", "signup", "marketplace", "blog", "help", "privacy", "terms",
    "discover", "pricing", "features", "templates",
})


def _link_in_bio(raw: list[str], query: str) -> str:
    return _first_handle(raw, _LINK_IN_BIO_NO_BUSINESS)


_PATH_RULES: dict[str, Callable[[list[str], str], str]] = {
    "facebook.com": _facebook, "instagram.com": _instagram, "linkedin.com": _linkedin,
    "wa.me": _whatsapp, "google.com": _google, "sites.google.com": _google_sites, "x.com": _x,
    "tiktok.com": _at_handle, "threads.net": _at_handle, "youtube.com": _youtube,
    "youtu.be": _no_business, "t.me": _telegram, "snapchat.com": _snapchat,
    "pinterest.com": _pinterest, "yelp.com": _yelp, "tripadvisor.com": _tripadvisor,
    "booking.com": _booking, "talabat.com": _talabat, "elmenus.com": _elmenus,
    "foursquare.com": _foursquare, "linktr.ee": _link_in_bio, "beacons.ai": _link_in_bio,
    "bio.link": _link_in_bio,
    **{host: _default_path for host in PATH_SITE_BUILDERS},
}


def _split(url: str) -> tuple[list[str], str]:
    parts = urlsplit(url if "://" in url else "https://" + url)
    return [s for s in parts.path.split("/") if s], parts.query


def _platform_path(platform: str, url: str) -> str:
    """The part of a platform URL that names one business, '' when it names none."""
    raw, query = _split(url)
    return _PATH_RULES.get(platform, _default_path)(raw, query)


def _short_link_path(url: str) -> str:
    """The id of a short link, case kept; '' when the path holds no id."""
    raw, _ = _split(url)
    if not any(s.lower() not in _SHORT_SECTIONS for s in raw):
        return ""
    return "/".join(unquote(s) for s in raw)


def lead_key(website: str | None, name: str | None, region: str | None) -> str:
    """The key that makes two records the same lead.

    - an ordinary website: its normalised domain ("acme.com"; no "www.", no
      mobile "m."), whatever the path;
    - a platform URL (PLATFORM_HOSTS, their aliases and every sub-host of
      them): the platform plus the part of the path that names one business,
      by the platform's rule in _PATH_RULES ("facebook.com/acmecafe",
      "facebook.com/p/acme-123", "linkedin.com/company/acme",
      "google.com/maps?cid=123", "sites.google.com/view/acme");
    - a path-based store or site builder (PATH_SITE_BUILDERS): host plus the
      first segment ("salla.sa/acme-store"); a per-user sub-host builder
      (USER_HOST_SITE_BUILDERS): sub-host plus site ("acme.wixsite.com/cafe");
    - a short link (SHORT_LINK_HOSTS): the host plus the short id, case kept
      ("maps.app.goo.gl/AbC123");
    - otherwise "name:" plus the normalised name and region. That includes a
      platform URL that names no single business (an Instagram post, a Maps
      search, a bare platform host, a platform section such as linkedin.com/feed)
      and a person's page (person_page(), e.g. linkedin.com/in/<x>; Facebook
      profile.php?id= is kept, as business pages use it too): such a URL never
      becomes a key, because every lead found through one would then be the
      same lead, or a person.
    The key rule only declines to key a lead by a person's page. Refusing a
    person's page as a lead's website or source is the job of the goal's Lead
    model, with person_page(url) (non-empty: refuse, with that reason).
    A key is therefore never a bare platform host, nor a platform host followed
    only by section words. "www.", upper case, a trailing slash, a tracking
    query and a mobile host do not change it.

    Raises ValueError when no key can be made: no URL that names a business
    and no name. The caller (a save tool) reports it to the agent as a refused
    record; there is no shared fallback key.
    """
    url = (website or "").strip()
    host = normalise_domain(url) if url else ""
    if host:
        platform: str | None
        if host in SHORT_LINK_HOSTS:
            platform, path = host, _short_link_path(url)
        elif any(host.endswith("." + builder) for builder in USER_HOST_SITE_BUILDERS):
            platform, path = host, _default_path(*_split(url))  # <user>.wixsite.com/<site>
        else:
            platform = _platform_host(host)
            if platform is None:
                return host
            path = _platform_path(platform, url)
            if path and person_page(url) and not path.startswith("profile.php?"):
                # A person's profile never keys a lead (public business data only).
                # profile.php?id= is the exception: Facebook also serves business
                # pages there, and its numeric id names exactly one page.
                path = ""
        if path:
            return f"{platform}/{path}"
    norm_name = normalise_name(name or "")
    if not norm_name:
        if host:
            raise ValueError(f"{url!r} names no single business (a post, a search, or a platform page "
                             "shared by many) and the lead has no name: give the business's own website "
                             "or page URL, or its name, to make its key")
        raise ValueError("A lead needs a website or page URL, or a name, to make its key")
    return f"name:{norm_name}|{normalise_name(region or '')}"
