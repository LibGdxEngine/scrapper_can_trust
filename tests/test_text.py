"""marketing.core.text: language, Arabic-aware name matching, domains, slugs."""

import pytest

from marketing.core.text import (
    contains_name,
    detect_language,
    is_arabic,
    language_code,
    matches_language,
    normalise_domain,
    normalise_name,
    slug,
)

ARABIC_MIXED = ("مرحباً، نحن فريق Acme Coffee Roasters ونقدم قهوة مختصة في القاهرة. "
                "زوروا https://acme-coffee-roasters.example.com/ar/menu أو اتصلوا على 0123456789")


def test_arabic_by_script_even_with_latin_brand_url_and_digits():
    assert is_arabic(ARABIC_MIXED)
    assert detect_language(ARABIC_MIXED) == "ar"
    assert matches_language(ARABIC_MIXED, "ar") is True
    assert matches_language(ARABIC_MIXED, "ar-EG") is True
    assert matches_language(ARABIC_MIXED, "en") is False


def test_stopword_languages():
    assert matches_language("The coffee is fresh and the beans are roasted for you.", "en") is True
    assert matches_language("Le café est frais et les grains sont torréfiés pour vous.", "fr") is True
    assert matches_language("Der Kaffee ist frisch und die Bohnen sind nicht alt.", "de") is True
    assert matches_language("The coffee is fresh and the beans are roasted for you.", "de") is False
    assert matches_language("The coffee is fresh and the beans are roasted.", "ar") is False


def test_unknown_language_or_no_evidence_is_not_a_guess():
    assert matches_language("Il caffè è fresco e buono.", "it") is None
    assert matches_language("Kahve taze.", "tr") is None
    assert matches_language("Acme Coffee", "en") is None  # no stop word to go on
    assert matches_language("12345 https://example.com", "ar") is None


def test_language_code_accepts_names_and_regions():
    assert language_code("ar-EG") == "ar"
    assert language_code("English") == "en"
    assert language_code("العربية") == "ar"
    assert language_code("pt_BR") == "pt"


@pytest.mark.parametrize("variant", [
    "مُؤَسَّسَة الأَمَل",      # diacritics
    "مؤسســـة الامل",          # tatweel, bare alef
    "مؤسسه الإمل",             # ta marbuta as ha, alef with hamza below
    "مؤسسة آلامل",             # alef madda
])
def test_name_matches_across_arabic_letter_forms(variant):
    assert normalise_name(variant) == normalise_name("مؤسسة الأمل")
    assert contains_name(f"نتشرف بالتواصل مع {variant} اليوم", "مؤسسة الأمل")


def test_alef_maqsura_and_ya():
    assert contains_name("مرحبا بفريق مقهي النيل", "مقهى النيل")
    assert contains_name("مرحبا بفريق مقهى النيل", "مقهي النيل")


def test_name_with_attached_particles():
    assert contains_name("شكرا لمقهى الشام على وقتكم", "مقهى الشام")
    assert contains_name("وبمقهى الشام", "مقهى الشام")


def test_latin_names_whole_words_case_and_punctuation():
    assert contains_name("Hello ACME-Coffee team!", "Acme Coffee")
    assert contains_name("Dear Café Müller,", "café müller")
    assert not contains_name("Grace is here", "Ace")
    assert not contains_name("anything", "")


def test_never_ascii_folds():
    assert normalise_name("Café") == "café"
    assert normalise_name("مقهى") != ""
    assert not contains_name("Cafe Muller", "Café Müller")


def test_normalise_domain():
    assert normalise_domain("https://WWW.Example.COM:8080/path?q=1") == "example.com"
    assert normalise_domain("example.com") == "example.com"
    assert normalise_domain("http://sub.example.com.") == "sub.example.com"
    assert normalise_domain("") == ""
    assert normalise_domain("https://مثال.مصر/") == normalise_domain("https://xn--mgbh0fb.xn--wgbh1c/")
    assert normalise_domain("https://مثال.مصر/").isascii()


@pytest.mark.parametrize(("url", "host"), [
    ("https://m.acme.com/menu", "acme.com"),
    ("https://mobile.acme.com", "acme.com"),
    ("https://www.m.acme.com", "acme.com"),
    ("https://M.Acme.com.eg/", "acme.com.eg"),
    ("m.facebook.com", "facebook.com"),
    ("https://m.co", "m.co"),            # two labels: nothing registrable would remain
    ("https://m.com.eg", "m.com.eg"),    # "com.eg" is a suffix, not a site
    ("https://m.co.uk/x", "m.co.uk"),
    ("https://m.me/acmecafe", "m.me"),    # Messenger's own host, not a mobile edition
    ("https://mail.acme.com", "mail.acme.com"),
    ("https://m2.acme.com", "m2.acme.com"),
])
def test_normalise_domain_folds_mobile_hosts_only_when_a_domain_remains(url, host):
    assert normalise_domain(url) == host


def test_slug_is_ascii_and_never_transliterated():
    assert slug("Acme Coffee: Spring 2027!", "item-1") == "acme-coffee-spring-2027"
    assert slug("مقهى الشام", "lead-17") == "lead-17"
    assert slug("Café Müller", "lead-18") == "lead-18"
    assert slug("x" * 100, "f", max_length=10) == "x" * 10
    with pytest.raises(ValueError):
        slug("مقهى", "مقهى")
