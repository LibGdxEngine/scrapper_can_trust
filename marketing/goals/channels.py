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

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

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


def _check_email(value: str, company_name: str, website: str) -> ContactVerdict:
    value = value.strip().removeprefix("mailto:")
    if not _EMAIL.match(value):
        return _refuse(f"{value!r} is not an e-mail address")
    local, _, domain = value.lower().rpartition("@")
    local = local.split("+", 1)[0]
    names = [n for n in (_compact(company_name), domain_label(website)) if len(n) >= 3]
    local_compact = re.sub(r"[^a-z0-9]", "", local)
    names_company = any(n in local_compact for n in names)
    if normalise_domain(domain) in FREE_MAIL_DOMAINS:
        if names_company:
            return _OK
        return _refuse(f"{value!r} is a personal mailbox on a free-mail domain: on free mail only an "
                       "address that names the company is accepted")
    first = re.split(r"[._\-0-9]", local, maxsplit=1)[0]
    if local in ROLE_LOCAL_PARTS or first in ROLE_LOCAL_PARTS or names_company:
        return _OK
    return _refuse(f"{value!r} looks like a person's mailbox: only role addresses (info@, sales@, ...) "
                   "or addresses that name the company are accepted")


def _check_phone(value: str) -> ContactVerdict:
    digits = _phone_digits(value)
    if not digits.isdigit() or not 7 <= len(digits) <= 15:
        return _refuse(f"{value!r} is not a phone number (7 to 15 digits)")
    return _OK


def _whatsapp_number(value: str) -> str:
    """The digits of a WhatsApp number, from a number or a wa.me / api.whatsapp.com link."""
    value = value.strip()
    if "://" in value or value.startswith(("wa.me", "api.whatsapp.com")):
        url = value if "://" in value else "https://" + value
        parts = urlsplit(url)
        host = normalise_domain(url)
        if host == "wa.me":
            return parts.path.strip("/").split("/")[0]
        if host.endswith("whatsapp.com"):
            return parse_qs(parts.query).get("phone", [""])[0]
        return ""
    return value


def _check_company_page(value: str) -> ContactVerdict:
    if not _is_http_url(value):
        return _refuse(f"{value!r} is not an http(s) URL")
    host = normalise_domain(value)
    segments = [s for s in urlsplit(value).path.lower().split("/") if s]
    if host.endswith("linkedin.com"):
        if segments[:1] in (["company"], ["showcase"]) and len(segments) >= 2:
            return _OK
        if segments[:1] == ["in"]:
            return _refuse(f"{value!r} is a person's LinkedIn profile (linkedin.com/in/); "
                           "only company pages are accepted")
        return _refuse(f"{value!r} is not a LinkedIn company page (linkedin.com/company/...)")
    if not segments and host in PLATFORM_HOSTS:
        return _refuse(f"{value!r} is the platform's home page, not a brand page")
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
        return _OK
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
        if message_channel == "linkedin" and not normalise_domain(value).endswith("linkedin.com"):
            continue  # a brand page elsewhere is a contact, but not a LinkedIn one
        return contact
    return None


# --- lead keys ----------------------------------------------------------------------------

# Hosts where many businesses share one domain, so the page path tells them apart.
PLATFORM_HOSTS: frozenset[str] = frozenset({
    "facebook.com", "instagram.com", "linkedin.com", "wa.me", "linktr.ee", "google.com",
    "x.com", "tiktok.com", "youtube.com", "t.me", "snapchat.com", "pinterest.com",
    "threads.net", "yelp.com", "tripadvisor.com", "booking.com", "talabat.com", "elmenus.com",
    "foursquare.com", "beacons.ai", "bio.link", "sites.google.com",
})
# Other spellings of the same platforms.
_HOST_ALIASES = {
    "fb.com": "facebook.com", "fb.me": "facebook.com", "twitter.com": "x.com",
    "api.whatsapp.com": "wa.me", "maps.google.com": "google.com",
}
# Mobile and regional sub-hosts of a platform.
_SUB_HOST = re.compile(r"^(?:m|web|mobile|business|touch|mbasic|[a-z]{2}(?:-[a-z]{2})?)\.")
# Path segments that are a section of the platform, not the business's own name.
_GENERIC_SEGMENTS = frozenset({"pages", "pg", "company", "showcase", "school", "maps", "place",
                               "biz", "groups", "people", "channel", "c", "user", "s"})


def _platform_host(host: str) -> str | None:
    """The platform a host belongs to, or None for an ordinary website."""
    host = _HOST_ALIASES.get(host, host)
    if host in PLATFORM_HOSTS:
        return host
    bare = _SUB_HOST.sub("", host, count=1)
    bare = _HOST_ALIASES.get(bare, bare)
    if bare in PLATFORM_HOSTS:
        return bare
    if re.fullmatch(r"google\.(?:com?\.)?[a-z]{2,3}", host):
        return "google.com"  # google.com.eg, google.de, ...
    return None


def _platform_path(platform: str, url: str) -> str:
    """The part of a platform URL that names one business, '' when there is none."""
    parts = urlsplit(url if "://" in url else "https://" + url)
    raw = [s for s in parts.path.split("/") if s]
    segments = [normalise_name(unquote(s)).replace(" ", "+") for s in raw]
    if platform == "wa.me":
        return _phone_digits(_whatsapp_number(url))
    if raw[:1] and raw[0].lower() == "profile.php":
        page_id = parse_qs(parts.query).get("id", [""])[0]
        return f"profile.php?id={page_id}" if page_id else ""
    kept: list[str] = []
    for segment in segments:
        kept.append(segment)
        if segment not in _GENERIC_SEGMENTS:
            return "/".join(kept)
    return ""


def lead_key(website: str | None, name: str | None, region: str | None) -> str:
    """The key that makes two records the same lead.

    - an ordinary website: its normalised domain ("acme.com"), whatever the path;
    - a platform URL (Facebook, Instagram, LinkedIn, wa.me, Linktree, Google
      Maps and the others in PLATFORM_HOSTS): the platform plus the path part
      that names the business ("facebook.com/acmecafe"), so two businesses on
      Facebook are two leads; section words such as "pages" or "company" are
      kept but do not end the key;
    - no usable URL: "name:" plus the normalised name and region.
    Raises ValueError when there is neither a URL nor a name.
    """
    url = (website or "").strip()
    host = normalise_domain(url) if url else ""
    if host:
        platform = _platform_host(host)
        if platform is None:
            return host
        path = _platform_path(platform, url)
        if path:
            return f"{platform}/{path}"
    norm_name = normalise_name(name or "")
    if not norm_name:
        raise ValueError("A lead needs a website or page URL, or a name, to make its key")
    return f"name:{norm_name}|{normalise_name(region or '')}"
