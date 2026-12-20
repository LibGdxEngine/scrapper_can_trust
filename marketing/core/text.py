"""Text rules the goals check by code: language, name matching, domains, file slugs.

Standard library only, so every layer (criteria, channels, save tools, exports)
can use it without pulling in a model or a network client.

Arabic is a first-class language here. Nothing in this module folds user text
to ASCII: names are compared after an Arabic-aware normalisation that keeps
the letters, and only file names are reduced to ASCII, by falling back to an
id instead of transliterating.
"""

import re
import unicodedata
from urllib.parse import urlsplit

# --- language -----------------------------------------------------------------

# Letters of the Arabic script: the main block, the supplement, extended-A and
# the presentation forms (NFKC folds most of those, but text is not always
# normalised before it is checked).
_ARABIC_LETTER = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
# URLs, e-mail addresses and inline code are Latin in every language; counting
# them would make an Arabic message with a link look English.
_LATIN_NOISE = re.compile(r"https?://\S+|www\.\S+|\S+@\S+\.\S+|`[^`]*`")

# The stop-word method of tests/checks.py, copied here (not imported: the
# application must not depend on the test folder). A text is the language whose
# list it hits most.
STOPWORDS: dict[str, frozenset[str]] = {
    "en": frozenset({"the", "and", "of", "to", "is", "for", "with", "are", "not"}),
    "de": frozenset({"und", "der", "die", "das", "nicht", "ist", "mit", "für", "ein"}),
    "fr": frozenset({"le", "la", "les", "et", "des", "est", "pour", "une", "pas"}),
}
_LATIN_WORD = re.compile(r"[a-zàâçéèêëîïôûùüÿœäöß]+")

# Languages this module can check. Any other code is "cannot check", never a guess.
CHECKABLE_LANGUAGES: frozenset[str] = frozenset({"ar", *STOPWORDS})

# A profile may hold a language name instead of a code; these are understood.
_LANGUAGE_NAMES = {
    "arabic": "ar", "العربية": "ar", "عربي": "ar",
    "english": "en", "french": "fr", "français": "fr", "francais": "fr",
    "german": "de", "deutsch": "de",
}


def language_code(language: str) -> str:
    """'ar-EG' -> 'ar', 'English' -> 'en'. Unknown names come back lower-cased as given."""
    value = language.strip().casefold()
    if value in _LANGUAGE_NAMES:
        return _LANGUAGE_NAMES[value]
    return re.split(r"[-_]", value, maxsplit=1)[0]


def arabic_share(text: str) -> float:
    """Share of the letters in `text` that are Arabic, ignoring URLs, e-mails and code.

    0.0 when the text has no letters at all.
    """
    text = _LATIN_NOISE.sub(" ", text)
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    arabic = sum(1 for c in letters if _ARABIC_LETTER.match(c))
    return arabic / len(letters)


def is_arabic(text: str) -> bool:
    """True when the text is written in Arabic script.

    The threshold is the one tests/checks.py uses (Arabic letters more than half
    the Latin ones, i.e. more than a third of all letters), so an Arabic
    sentence with a Latin brand name, a URL or digits still counts as Arabic.
    """
    return arabic_share(text) > 1 / 3


def stopword_language(text: str) -> str | None:
    """'en', 'fr' or 'de' by stop-word hits; None when no stop word is found or it is a tie."""
    text = _LATIN_NOISE.sub(" ", text)
    words = _LATIN_WORD.findall(text.lower())
    scores = {lang: sum(w in sw for w in words) for lang, sw in STOPWORDS.items()}
    best = max(scores.values())
    if best == 0:
        return None
    winners = [lang for lang, score in scores.items() if score == best]
    return winners[0] if len(winners) == 1 else None


def detect_language(text: str) -> str | None:
    """'ar' by script, else 'en' / 'fr' / 'de' by stop words; None when it cannot tell."""
    if is_arabic(text):
        return "ar"
    return stopword_language(text)


def matches_language(text: str, code: str) -> bool | None:
    """Is `text` written in the language `code`?

    True or False when it can tell. None when it cannot: a language this module
    has no method for (anything but ar, en, fr, de), a text with no letters, or
    a Latin text with no stop word to go on. None is never a pass.
    """
    lang = language_code(code)
    if lang not in CHECKABLE_LANGUAGES:
        return None
    if not any(c.isalpha() for c in _LATIN_NOISE.sub(" ", text)):
        return None
    if lang == "ar":
        return is_arabic(text)
    if is_arabic(text):
        return False
    found = stopword_language(text)
    if found is None:
        return None
    return found == lang


# --- names --------------------------------------------------------------------

# Harakat, Quranic marks and the superscript alef; they change pronunciation,
# not the name.
_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06DC\u06DF-\u06E8\u06EA-\u06ED]")
_TATWEEL = "\u0640"
_LETTER_FORMS = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",  # alef with hamza, madda, wasla -> bare alef
    "ى": "ي",  # alef maqsura -> ya: both spellings are common at the end of a word
    "ة": "ه",  # ta marbuta -> ha: often written without the dots
})


def normalise_name(text: str) -> str:
    """Text reduced for comparing names: same letters, no styling.

    NFKC, case-fold, Arabic diacritics and tatweel removed, alef forms, ya /
    alef maqsura and ta marbuta / ha unified, punctuation and symbols turned
    into spaces, whitespace collapsed. Letters are never folded to ASCII:
    "Café" stays "café", "مقهى" stays Arabic.
    """
    text = unicodedata.normalize("NFKC", text).casefold()
    text = _DIACRITICS.sub("", text).replace(_TATWEEL, "")
    text = text.translate(_LETTER_FORMS)
    text = "".join(" " if unicodedata.category(c)[0] in "PSZC" else c for c in text)
    return " ".join(text.split())


# An Arabic word can carry attached particles: wa-/fa- (and), bi-/li-/ka- (with,
# for, like) and the article al-, alone or combined ("وبالمقهى", "للمقهى").
_ARABIC_CLITICS = r"(?:[وف]?(?:لل|[بلك])?(?:ال)?)"


def contains_name(text: str, name: str) -> bool:
    """True when `name` appears in `text` as whole words after normalise_name.

    Whole words, so "Ace" is not found in "Grace"; an Arabic name may carry an
    attached particle or article ("بمقهى الشام" contains "مقهى الشام").
    An empty name is never contained.
    """
    needle = normalise_name(name)
    if not needle:
        return False
    haystack = normalise_name(text)
    pattern = rf"(?:^|\s){_ARABIC_CLITICS}{re.escape(needle)}(?=\s|$)"
    return re.search(pattern, haystack) is not None


# --- domains and slugs ----------------------------------------------------------


def _idna(label: str) -> str:
    """One host label in its ASCII (A-label) form, so 'مثال' and its xn-- form match."""
    if label.isascii():
        return label
    try:
        return label.encode("idna").decode("ascii")
    except UnicodeError:
        # Python's codec is IDNA 2003 and refuses some valid labels; the
        # normalised Unicode label is still a stable key.
        return label


# Leading labels that name the mobile edition of a site, not another site:
# m.acme.com and acme.com are one business, so one lead key.
_MOBILE_LABELS = ("m", "mobile")
# Second-level labels of country suffixes (acme.com.eg): "m.com.eg" is not
# acme's mobile host, so "com.eg" is never what remains after a fold.
_SUFFIX_LABELS = frozenset({"com", "co", "net", "org", "gov", "edu", "ac", "biz", "info", "ltd", "plc"})


def _fold_mobile(host: str) -> str:
    """'m.acme.com' -> 'acme.com', only when a registrable domain remains.

    The label is dropped only when at least two labels remain and those two
    are not a country suffix such as "com.eg" or "co.uk": "m.co" and
    "m.com.eg" stay as they are, since "co" and "com.eg" name no site.
    """
    labels = host.split(".")
    if labels[0] not in _MOBILE_LABELS:
        return host
    rest = labels[1:]
    if len(rest) < 2 or (len(rest) == 2 and rest[0] in _SUFFIX_LABELS):
        return host
    return ".".join(rest)


def normalise_domain(url: str) -> str:
    """The host of `url`: lower-case, no 'www.', no mobile label ('m.', 'mobile.'),
    no port or trailing dot, IDNA A-labels.

    'www.' is dropped, then one mobile label when a registrable domain remains
    after it (see _fold_mobile): 'm.acme.com' and 'acme.com' are one key, but
    'm.co' stays 'm.co'. Accepts a bare host ("Example.com") as well as a URL.
    Returns "" when there is no host.
    """
    url = url.strip()
    if not url:
        return ""
    if "://" not in url:
        url = "//" + url.lstrip("/")
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    host = unicodedata.normalize("NFKC", host).casefold().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return _fold_mobile(".".join(_idna(label) for label in host.split(".") if label))


_SLUG_RUN = re.compile(r"[^a-z0-9]+")


def slug(text: str, fallback: str, max_length: int = 60) -> str:
    """An ASCII file-name part made from `text`, or from `fallback` if `text` is not ASCII.

    Non-ASCII text (Arabic, but also "Café") is never transliterated into a
    path: the caller's id is used instead. Raises ValueError when neither gives
    a usable slug.
    """
    for candidate in (text, fallback):
        if not candidate.isascii():
            continue
        value = _SLUG_RUN.sub("-", candidate.lower()).strip("-")[:max_length].strip("-")
        if value:
            return value
    raise ValueError(f"No ASCII slug can be made from {text!r} or the fallback {fallback!r}")
