"""marketing.goals.channels: limits, contact rules, the channel map, lead keys."""

import re

import pytest

from marketing.goals.channels import (
    CONTACT_TYPES,
    LIMITS,
    MESSAGE_TO_CONTACT,
    char_limit,
    domain_label,
    fitting_channel,
    lead_key,
    validate_contact,
)

LISTED = "https://maps.example.org/acme"


# --- limits -------------------------------------------------------------------


def test_every_limit_has_a_number_a_date_and_a_reason_when_unverified():
    for limit in LIMITS:
        assert limit.chars > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", limit.read_on)
        if limit.verified:
            assert limit.source_url.startswith("https://")
        else:
            assert limit.note, f"{limit.channel}/{limit.part} is unverified and says nothing about why"


def test_limits_cover_the_channels_the_goals_use():
    for channel in ("facebook", "instagram", "linkedin", "x", "tiktok"):
        assert char_limit(channel, "post") is not None
    for channel in ("email", "whatsapp", "linkedin"):
        assert char_limit(channel, "message") is not None
    assert char_limit("email", "subject") is not None
    assert char_limit("whatsapp", "subject") is None
    assert char_limit("Instagram", "post").chars == 2200
    assert char_limit("x", "post").chars == 280


def test_email_limits_are_house_rules():
    for part in ("subject", "message"):
        limit = char_limit("email", part)
        assert not limit.verified and "house rule" in limit.note.lower()


# --- contacts -----------------------------------------------------------------


@pytest.mark.parametrize("address", [
    "info@acme.com", "Sales@acme.com", "booking.cairo@acme.com", "mabiaat@acme.com.eg",
    "istifsar@acme.com.eg", "hagz@acme.com.eg", "orders+web@acme.com",
])
def test_role_mailboxes_are_accepted(address):
    assert validate_contact("email_generic", address, LISTED, "Acme", "https://acme.com")


def test_mailbox_naming_the_company_or_domain_is_accepted():
    assert validate_contact("email_generic", "acmecoffee@acme.com", LISTED, "Acme Coffee", "")
    assert validate_contact("email_generic", "hello.nilecafe@gmail.com", LISTED, "Nile Cafe", "")
    assert validate_contact("email_generic", "bestbeans.eg@gmail.com", LISTED, "مقهى", "https://bestbeans.com.eg")


def test_personal_mailboxes_are_refused():
    personal = validate_contact("email_generic", "ahmed.hassan@acme.com", LISTED, "Acme", "https://acme.com")
    assert not personal and "person" in personal.reason
    free = validate_contact("email_generic", "info@gmail.com", LISTED, "Acme", "https://acme.com")
    assert not free and "free-mail" in free.reason  # a role word is not enough on free mail
    assert not validate_contact("email_generic", "not-an-email", LISTED)


def test_phone_and_whatsapp():
    assert validate_contact("phone_business", "+20 2 1234 5678", LISTED)
    assert not validate_contact("phone_business", "call us", LISTED)
    assert validate_contact("whatsapp_business", "https://wa.me/201001234567", LISTED)
    assert validate_contact("whatsapp_business", "https://api.whatsapp.com/send?phone=201001234567", LISTED)
    assert validate_contact("whatsapp_business", "+201001234567", LISTED)
    assert not validate_contact("whatsapp_business", "https://wa.me/", LISTED)


def test_contact_form_and_company_pages():
    assert validate_contact("contact_form", "https://acme.com/contact", LISTED)
    assert not validate_contact("contact_form", "acme contact page", LISTED)
    assert validate_contact("company_page", "https://www.linkedin.com/company/acme/", LISTED)
    assert validate_contact("company_page", "https://facebook.com/acmecafe", LISTED)
    person = validate_contact("company_page", "https://www.linkedin.com/in/ahmed-hassan", LISTED)
    assert not person and "linkedin.com/in/" in person.reason
    assert not validate_contact("company_page", "https://linkedin.com/feed/", LISTED)
    assert not validate_contact("company_page", "https://facebook.com/", LISTED)


def test_every_contact_needs_its_listing_url_and_a_known_type():
    no_listing = validate_contact("phone_business", "+20212345678", "")
    assert not no_listing and "listed on" in no_listing.reason
    assert not validate_contact("personal_mobile", "+20212345678", LISTED)
    assert set(MESSAGE_TO_CONTACT.values()) <= set(CONTACT_TYPES)


# --- channel map -----------------------------------------------------------------


LEAD = {
    "company": "Acme", "website": "https://acme.com",
    "contacts": [
        {"type": "phone_business", "value": "+20212345678", "listed_on": LISTED},
        {"type": "email_generic", "value": "info@acme.com", "listed_on": LISTED},
        {"type": "company_page", "value": "https://facebook.com/acme", "listed_on": LISTED},
    ],
}


def test_fitting_channel_map():
    assert fitting_channel("email", LEAD)["value"] == "info@acme.com"
    assert fitting_channel("whatsapp", LEAD) is None  # a phone is not a WhatsApp contact
    assert fitting_channel("linkedin", LEAD) is None  # a Facebook page is not a LinkedIn company page
    lead = {**LEAD, "contacts": [
        *LEAD["contacts"],
        {"type": "whatsapp_business", "value": "https://wa.me/201001234567", "listed_on": LISTED},
        {"type": "company_page", "value": "https://linkedin.com/company/acme", "listed_on": LISTED},
    ]}
    assert fitting_channel("whatsapp", lead)["type"] == "whatsapp_business"
    assert fitting_channel("linkedin", lead)["value"] == "https://linkedin.com/company/acme"
    assert fitting_channel("fax", lead) is None


def test_fitting_channel_skips_invalid_contacts():
    lead = {"company": "Acme", "website": "https://acme.com", "contacts": [
        {"type": "email_generic", "value": "ahmed@gmail.com", "listed_on": LISTED},
        {"type": "company_page", "value": "https://linkedin.com/in/ahmed", "listed_on": LISTED},
        {"type": "email_generic", "value": "info@acme.com", "listed_on": ""},
    ]}
    assert fitting_channel("email", lead) is None
    assert fitting_channel("linkedin", lead) is None


# --- lead keys -------------------------------------------------------------------


def test_two_facebook_pages_are_two_leads():
    a = lead_key("https://www.facebook.com/AcmeCafe", "Acme", "Cairo")
    b = lead_key("https://facebook.com/NileBakery/", "Nile", "Cairo")
    assert a != b
    assert a == "facebook.com/acmecafe"


def test_www_case_path_and_mobile_hosts_are_ignored():
    assert lead_key("https://WWW.Acme.com/about-us", None, None) == lead_key("http://acme.com", None, None)
    assert lead_key("https://m.facebook.com/acmecafe?ref=x", None, None) == "facebook.com/acmecafe"
    assert lead_key("https://fb.com/AcmeCafe", None, None) == "facebook.com/acmecafe"


def test_platform_section_words_do_not_end_the_key():
    assert lead_key("https://linkedin.com/company/acme/about", None, None) == "linkedin.com/company/acme"
    assert (lead_key("https://facebook.com/profile.php?id=123", None, None)
            != lead_key("https://facebook.com/profile.php?id=456", None, None))
    assert lead_key("https://wa.me/201001234567", None, None) == "wa.me/201001234567"
    assert lead_key("https://linktr.ee/acme", None, None) == "linktr.ee/acme"
    assert (lead_key("https://www.google.com.eg/maps/place/Acme+Cafe/@30,31", None, None)
            != lead_key("https://www.google.com/maps/place/Nile+Bakery/@30,31", None, None))


def test_no_url_gives_name_plus_region_normalised():
    key = lead_key(None, "مَقْهَى الشَّام", "القاهرة")
    assert key == lead_key("", "مقهي الشام", "القاهره")
    assert key.startswith("name:")
    assert key != lead_key(None, "مقهى الشام", "دمشق")
    assert lead_key("https://facebook.com/", "Acme", "Cairo") == "name:acme|cairo"
    with pytest.raises(ValueError):
        lead_key(None, "  ", "Cairo")


def test_domain_label():
    assert domain_label("https://www.acme.com.eg/x") == "acme"
    assert domain_label("shop.acme.de") == "acme"
