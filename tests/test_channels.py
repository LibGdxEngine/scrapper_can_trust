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
    public_url_problem,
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


@pytest.mark.parametrize("address", [
    "acmecafe@gmail.com", "acme.cafe@gmail.com", "acme@gmail.com", "acmecafe2020@gmail.com",
    "acme.cafe.info@gmail.com", "info.acme@gmail.com", "orders_acme@hotmail.com",
    "contact-acme-cafe@yahoo.com",
])
def test_free_mail_that_is_the_business_is_accepted(address):
    assert validate_contact("email_generic", address, LISTED, "Acme Cafe", "https://acme.com")


@pytest.mark.parametrize("address", [
    "sarah.acme@gmail.com", "acmejohn@gmail.com", "john.acme.cafe@gmail.com", "acme.sarah.info@gmail.com",
    "cafe@gmail.com", "info@gmail.com",
])
def test_free_mail_with_the_name_next_to_other_letters_is_refused(address):
    verdict = validate_contact("email_generic", address, LISTED, "Acme Cafe", "https://acme.com")
    assert not verdict and "free-mail" in verdict.reason


def test_free_mail_shortening_and_accents_and_country_suffix():
    # "Café Nil": only cafenil; "cafe" is generic and "nil" too short to stand alone
    assert validate_contact("email_generic", "cafenil@gmail.com", LISTED, "Café Nil", "")
    assert not validate_contact("email_generic", "cafe@gmail.com", LISTED, "Café Nil", "")
    assert not validate_contact("email_generic", "nil@gmail.com", LISTED, "Café Nil", "")
    # a leading article may be left out; the country suffix of the site may be added
    assert validate_contact("email_generic", "nilecafe@gmail.com", LISTED, "The Nile Cafe", "")
    assert validate_contact("email_generic", "acme.eg@gmail.com", LISTED, "Acme", "https://acme.com.eg")
    assert not validate_contact("email_generic", "acme.eg@gmail.com", LISTED, "Acme", "https://acme.com")


def test_arabic_named_business_and_a_latin_free_mail():
    """Code cannot transliterate كافيه النيل, so only the website's domain ties a Latin mailbox to it."""
    refused = validate_contact("email_generic", "elnilecafe@gmail.com", LISTED, "كافيه النيل", "")
    assert not refused and "nothing ties it to the business" in refused.reason
    assert "Store another contact" in refused.reason
    other_site = validate_contact("email_generic", "elnilecafe@gmail.com", LISTED, "كافيه النيل",
                                  "https://cairocafe.com")
    assert not other_site and "free-mail" in other_site.reason
    assert validate_contact("email_generic", "elnilecafe@gmail.com", LISTED, "كافيه النيل",
                            "https://elnilecafe.com")
    assert validate_contact("email_generic", "info.elnilecafe@gmail.com", LISTED, "كافيه النيل",
                            "https://www.elnilecafe.com.eg")


def test_a_role_address_on_another_domain_is_accepted_on_purpose():
    """Businesses use group, agency and older domains; a role mailbox reaches the
    business, and the owner sees it in the delivery approval (see _check_email)."""
    assert validate_contact("email_generic", "info@other-company.com", LISTED, "Acme", "https://acme.com")
    assert not validate_contact("email_generic", "john@other-company.com", LISTED, "Acme", "https://acme.com")


@pytest.mark.parametrize("number", [
    "1234567", "0000000000", "+1111111111", "9876543", "0123456789", "7890123", "(987) 654-3210",
])
def test_filler_phone_numbers_are_refused(number):
    verdict = validate_contact("phone_business", number, LISTED)
    assert not verdict and "repeated digit or a plain run" in verdict.reason
    assert not validate_contact("whatsapp_business", number, LISTED)


@pytest.mark.parametrize("number, ok", [
    ("123456", False),                 # 6 digits: a short code, not a public line
    ("1357913", True),                 # 7 digits, not a run: the lower bound
    ("+20 100 555 0101 235", True),    # 15 digits: the E.164 maximum
    ("+20 100 555 0101 2357", False),  # 16 digits
    ("0020 2 1234 5678", True),        # a 00 prefix is dropped like +
])
def test_phone_length_bounds(number, ok):
    assert bool(validate_contact("phone_business", number, LISTED)) is ok


@pytest.mark.parametrize("url", [
    "http://localhost/", "http://shop.localhost/", "http://127.0.0.1/", "http://[::1]/x", "https://10.0.0.5:8080/",
    "https://intranet/contact", "http://acme.local/", "https://crm.acme.internal/", "http://nas.lan/",
    "http://router.home.arpa/", "http://0x7f.1/",
])
def test_non_public_hosts_are_refused_everywhere(url):
    assert public_url_problem(url)
    listed = validate_contact("phone_business", "+20 2 1234 5678", url)
    assert not listed and "not public" in listed.reason
    assert not validate_contact("contact_form", url, LISTED)
    assert not validate_contact("company_page", url, LISTED)


@pytest.mark.parametrize("url", [
    "https://acme.com/contact", "https://www.acme.com.eg/", "https://zamalekroasters.example/contact",
    "https://x.test/", "https://maps.example.org/acme",
])
def test_public_and_documentation_hosts_pass(url):
    """.example and .test (RFC 2606) are let through: every goal's fixtures use them."""
    assert public_url_problem(url) == ""


def test_public_url_problem_refuses_what_is_not_http():
    assert public_url_problem("ftp://acme.com/x")
    assert public_url_problem("acme.com")
    assert public_url_problem("")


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


# --- lead keys: one business, one key; two businesses, two keys ----------------------------

# Every row names one business; every URL in a row must give one key, and no two
# rows may share a key.
SAME_BUSINESS_GROUPS = [
    ["https://www.facebook.com/AcmeCafe", "https://m.facebook.com/acmecafe/?ref=bookmarks",
     "https://facebook.com/acmecafe/posts/123", "https://ar-ar.facebook.com/AcmeCafe/",
     "https://business.facebook.com/acmecafe", "https://fb.com/acmecafe", "https://m.me/AcmeCafe",
     "https://www.facebook.com/pg/AcmeCafe/about/"],
    ["https://www.facebook.com/p/Acme-Bakery-100083/", "https://facebook.com/p/acme-bakery-100083?mibextid=x"],
    ["https://www.facebook.com/p/Nile-Bakery-100099/"],
    ["https://facebook.com/pages/category/Restaurant/Acme-Grill-123456/",
     "https://facebook.com/pages/category/Cafe/Acme-Grill-123456"],
    ["https://facebook.com/pages/category/Restaurant/Nile-Grill-654321/"],
    ["https://facebook.com/pages/Acme-Diner/111", "https://facebook.com/pages/Acme-Diner/111/"],
    ["https://facebook.com/pages/Acme-Diner/222"],
    ["https://facebook.com/profile.php?id=123", "https://m.facebook.com/profile.php?id=123&ref=x"],
    ["https://facebook.com/profile.php?id=456"],
    ["https://www.instagram.com/acme.cafe/", "https://instagram.com/ACME.CAFE?igsh=abc",
     "https://instagram.com/acme.cafe/reels/", "https://instagr.am/acme.cafe",
     "https://www.instagram.com/stories/acme.cafe/123/"],
    ["https://instagram.com/acme_cafe"],
    ["https://www.instagram.com/explore/locations/2135/acme-cafe/"],
    ["https://www.linkedin.com/company/acme/", "https://eg.linkedin.com/company/Acme/about?trk=x"],
    ["https://linkedin.com/company/acme-group"],
    ["https://linkedin.com/showcase/acme"],
    ["https://wa.me/201001234567", "https://api.whatsapp.com/send?phone=201001234567&text=hi",
     "https://wa.me/c/201001234567"],
    ["https://wa.me/201009999999"],
    ["https://wa.me/message/ABCDEF123"],
    ["https://wa.me/message/ABCDEF124"],
    ["https://linktr.ee/acme", "https://linktr.ee/Acme/"],
    ["https://beacons.ai/acme"],
    ["https://bio.link/acme"],
    ["https://sites.google.com/view/acme-cafe/home", "https://sites.google.com/view/Acme-Cafe"],
    ["https://sites.google.com/view/nile-cafe"],
    ["https://www.google.com/maps/place/Acme+Cafe/@30.04,31.23,17z/data=!3m1!4b1!4m6!3m5"
     "!1s0x14583fa60b21beeb:0x79dfb296e8423bba!8m2",
     "https://maps.google.com/?cid=8781934159607249850", "https://www.google.com.eg/maps?cid=8781934159607249850",
     "https://www.google.com/search?q=acme+cafe&ludocid=8781934159607249850"],
    ["https://www.google.com/maps/place/Acme+Cafe/@30.10,31.30,17z/data=!4m6!3m5"
     "!1s0x14583fa60b21beeb:0x79dfb296e8423bbb!8m2"],  # another branch: another cid
    ["https://www.google.com/maps/search/?api=1&query=Acme&query_place_id=ChIJN1t_tDeuEmsRUsoyG83frY4",
     "https://www.google.com/maps/place/?q=place_id:ChIJN1t_tDeuEmsRUsoyG83frY4"],
    ["https://www.google.com/maps/place/?q=place_id:ChIJN1t_tDeuEmsRUsoyG83frY5"],
    ["https://www.google.com.eg/maps/place/Nile+Bakery/@30,31", "https://www.google.com/maps/place/Nile%20Bakery"],
    ["https://maps.app.goo.gl/AbCdEf123"],
    ["https://maps.app.goo.gl/abcdef123"],  # short ids are case-sensitive: another link
    ["https://goo.gl/maps/XyZ987"],
    ["https://g.page/acme-cafe"],
    ["https://bit.ly/3AcmeX"],
    ["https://x.com/acmecafe", "https://twitter.com/AcmeCafe/status/123", "https://mobile.twitter.com/acmecafe"],
    ["https://www.tiktok.com/@acmecafe", "https://www.tiktok.com/@AcmeCafe/video/123?lang=ar"],
    ["https://www.youtube.com/@acmecafe", "https://m.youtube.com/@AcmeCafe/videos"],
    ["https://www.youtube.com/channel/UCabcDEF123"],
    ["https://www.youtube.com/channel/UCabcdef123"],
    ["https://t.me/acmecafe", "https://t.me/s/AcmeCafe", "https://telegram.me/acmecafe/15"],
    ["https://www.snapchat.com/add/acmecafe", "https://snapchat.com/@AcmeCafe"],
    ["https://www.pinterest.com/acmecafe/", "https://www.pinterest.de/acmecafe/boards/"],
    ["https://www.threads.net/@acmecafe", "https://www.threads.com/@acmecafe/post/1"],
    ["https://www.yelp.com/biz/acme-cafe-cairo", "https://www.yelp.co.uk/biz/acme-cafe-cairo?osq=x"],
    ["https://www.yelp.com/biz/nile-cafe-cairo"],
    ["https://www.tripadvisor.com/Restaurant_Review-g294201-d1234567-Reviews-Acme-Cairo.html",
     "https://www.tripadvisor.com.eg/Restaurant_Review-g294201-d1234567-Reviews-or10-Acme-Cairo.html"],
    ["https://www.tripadvisor.co.uk/Restaurant_Review-g294201-d7654321-Reviews-Nile-Cairo.html"],
    ["https://www.booking.com/hotel/eg/acme.html", "https://www.booking.com/hotel/eg/acme.en-gb.html?aid=1"],
    ["https://www.booking.com/hotel/eg/nile.html"],
    ["https://www.talabat.com/egypt/restaurant/12345/acme-cafe", "https://talabat.com/egypt/restaurant/12345"],
    ["https://www.talabat.com/egypt/restaurant/54321/nile-cafe"],
    ["https://elmenus.com/cairo/acme-cafe-x1", "https://www.elmenus.com/cairo/acme-cafe-x1/menu"],
    ["https://foursquare.com/v/acme-cafe/4b5f1234abcd", "https://foursquare.com/v/acme-coffee/4b5f1234abcd"],
    ["https://acme.com", "https://WWW.ACME.com/about/", "https://m.acme.com/?utm_source=x", "http://mobile.acme.com"],
]


def test_one_business_keeps_one_key_and_two_businesses_never_share_one():
    keys_per_group = []
    for group in SAME_BUSINESS_GROUPS:
        keys = {lead_key(url, None, None) for url in group}
        assert len(keys) == 1, f"one business, several keys: {sorted(keys)} for {group}"
        keys_per_group.append(keys.pop())
    duplicates = [k for k in keys_per_group if keys_per_group.count(k) > 1]
    assert not duplicates, f"different businesses share a key: {duplicates}"


@pytest.mark.parametrize(("url", "key"), [
    ("https://www.facebook.com/p/Acme-Bakery-100083/", "facebook.com/p/acme-bakery-100083"),
    ("https://facebook.com/pages/category/Restaurant/Acme-Grill-123456/",
     "facebook.com/pages/acme-grill-123456"),
    ("https://sites.google.com/view/acme-cafe/home", "sites.google.com/view/acme-cafe"),
    ("https://maps.google.com/?cid=8781934159607249850", "google.com/maps?cid=8781934159607249850"),
    ("https://www.google.com/maps/place/Acme+Cafe/data=!1s0x1:0x79dfb296e8423bba",
     "google.com/maps?cid=8781934159607249850"),
    ("https://www.google.com/maps/place/Nile+Bakery/@30,31", "google.com/maps/place/nile+bakery"),
    ("https://maps.app.goo.gl/AbCdEf123?g_st=iw", "maps.app.goo.gl/AbCdEf123"),
    ("https://wa.me/message/ABCDEF123", "wa.me/message/ABCDEF123"),
    ("https://linkedin.com/company/acme/about", "linkedin.com/company/acme"),
])
def test_identifying_part_of_a_platform_url(url, key):
    assert lead_key(url, None, None) == key


# URLs that name no single business: the key falls back to name + region.
NO_BUSINESS_URLS = [
    "https://facebook.com/", "https://www.facebook.com", "https://facebook.com/pages/",
    "https://facebook.com/pages/category/Restaurant/", "https://facebook.com/p/",
    "https://facebook.com/watch/?v=1", "https://facebook.com/share/1AbC/", "https://facebook.com/groups/123",
    "https://facebook.com/search/top?q=acme", "https://facebook.com/events/1", "https://facebook.com/profile.php",
    "https://www.instagram.com/p/C1a2B3c4/", "https://instagram.com/reel/C1a2B3c4", "https://instagram.com/explore/",
    "https://instagram.com/", "https://www.linkedin.com/", "https://linkedin.com/feed/",
    "https://linkedin.com/company/", "https://linkedin.com/posts/acme_activity-1",
    "https://www.google.com/maps/search/acme+cafe+cairo", "https://www.google.com/maps/search/coffee/@30,31,14z",
    "https://www.google.com/maps", "https://www.google.com/maps/place/@30.1,31.2,17z",
    "https://www.google.com/maps/dir/Acme/Nile/data=!4m2!1m1!1s0x1:0x2", "https://www.google.com/search?q=acme",
    "https://google.com.eg/", "https://docs.google.com/forms/d/e/1FAIpQL/viewform",
    "https://sites.google.com/", "https://sites.google.com/view/", "https://maps.app.goo.gl/",
    "https://goo.gl/maps/", "https://g.page/r/", "https://wa.me/", "https://chat.whatsapp.com/AbCdEfGh123",
    "https://linktr.ee/", "https://x.com/home", "https://twitter.com/search?q=acme", "https://x.com/i/status/1",
    "https://www.tiktok.com/", "https://www.tiktok.com/t/ZM8abc/", "https://www.tiktok.com/tag/coffee",
    "https://youtu.be/dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://youtube.com/shorts/1",
    "https://t.me/joinchat/AAAA", "https://t.me/+AbCdEf", "https://www.snapchat.com/discover",
    "https://www.pinterest.com/pin/123/", "https://www.threads.net/", "https://www.yelp.com/search?find_desc=cafe",
    "https://www.tripadvisor.com/Restaurants-g294201-Cairo.html", "https://www.booking.com/searchresults.html",
    "https://www.talabat.com/egypt/restaurants", "https://elmenus.com/cairo", "https://foursquare.com/explore",
]


@pytest.mark.parametrize("url", NO_BUSINESS_URLS)
def test_a_url_that_names_no_business_falls_back_to_name_and_region(url):
    assert lead_key(url, "Acme Cafe", "Cairo") == "name:acme cafe|cairo"
    with pytest.raises(ValueError, match="names no single business"):
        lead_key(url, None, "Cairo")


PLATFORM_SECTION_WORDS = {
    "pages", "pg", "p", "company", "showcase", "school", "maps", "place", "search", "biz", "groups",
    "people", "channel", "c", "user", "s", "view", "site", "hotel", "v", "explore", "locations", "message",
    "r", "in", "pub", "category", "restaurant",
}


def test_a_key_is_never_a_bare_platform_host_or_only_section_words():
    from marketing.goals.channels import PLATFORM_HOSTS, SHORT_LINK_HOSTS

    hosts = PLATFORM_HOSTS | SHORT_LINK_HOSTS
    urls = [u for group in SAME_BUSINESS_GROUPS for u in group] + NO_BUSINESS_URLS
    for url in urls:
        key = lead_key(url, "Acme", "Cairo")
        if key.startswith("name:"):
            continue
        assert key not in hosts, url
        host, _, path = key.partition("/")
        if host in hosts or key.startswith("sites.google.com/") or key.startswith("maps.app.goo.gl/"):
            words = [w for w in re.split(r"[/?=]", path) if w]
            assert words and not set(words) <= PLATFORM_SECTION_WORDS, (url, key)


def test_every_platform_host_and_short_link_host_alone_falls_back():
    from marketing.goals.channels import PLATFORM_HOSTS, SHORT_LINK_HOSTS

    for host in sorted(PLATFORM_HOSTS | SHORT_LINK_HOSTS):
        for url in (f"https://{host}", f"https://www.{host}/", f"https://{host}/?utm_source=x"):
            assert lead_key(url, "Acme", "Cairo") == "name:acme|cairo", url


def test_lookalike_hosts_are_ordinary_websites():
    assert lead_key("https://notfacebook.com/acme", None, None) == "notfacebook.com"
    assert lead_key("https://facebook.com.evil.example/acme", None, None) == "facebook.com.evil.example"
    assert lead_key("https://mylinkedin.com/company/acme", None, None) == "mylinkedin.com"


# --- contacts: never a person's page ---------------------------------------------------------

PERSON_URLS = [
    "https://www.linkedin.com/in/ahmed-hassan", "https://eg.linkedin.com/in/ahmed-hassan/",
    "https://linkedin.com/pub/ahmed-hassan/12/345/678", "https://www.linkedin.com/profile/view?id=123",
    "https://www.facebook.com/profile.php?id=100012345", "https://m.facebook.com/profile.php?id=1",
    "https://www.facebook.com/people/Ahmed-Hassan/100012345/", "linkedin.com/in/ahmed",
]
CONTACT_EXAMPLES = {
    "email_generic": "info@acme.com",
    "phone_business": "+20212345678",
    "whatsapp_business": "https://wa.me/201001234567",
    "contact_form": "https://acme.com/contact",
    "company_page": "https://www.linkedin.com/company/acme/",
}


@pytest.mark.parametrize("channel_type", CONTACT_TYPES)
@pytest.mark.parametrize("person", PERSON_URLS)
def test_a_person_page_is_refused_as_value_and_as_listing(channel_type, person):
    assert validate_contact(channel_type, CONTACT_EXAMPLES[channel_type], LISTED, "Acme", "https://acme.com")
    listed = validate_contact(channel_type, CONTACT_EXAMPLES[channel_type], person if "://" in person
                              else "https://" + person, "Acme", "https://acme.com")
    assert not listed and "person" in listed.reason and "listed_on" in listed.reason
    as_value = validate_contact(channel_type, person, LISTED, "Acme", "https://acme.com")
    assert not as_value


@pytest.mark.parametrize("person", PERSON_URLS)
def test_a_person_page_as_value_names_the_reason(person):
    for channel_type in ("contact_form", "company_page"):
        verdict = validate_contact(channel_type, person, LISTED)
        assert not verdict and "person" in verdict.reason


def test_company_page_must_name_one_business():
    assert validate_contact("company_page", "https://business.facebook.com/acmecafe", LISTED)
    assert not validate_contact("company_page", "https://business.facebook.com/", LISTED)
    assert not validate_contact("company_page", "https://www.instagram.com/p/C1a2B3c4/", LISTED)
    assert not validate_contact("company_page", "https://www.google.com/maps/search/cafe", LISTED)
    assert validate_contact("company_page", "https://www.facebook.com/p/Acme-Bakery-100083/", LISTED)


def test_host_comparisons_are_exact_or_dot_suffix():
    # a look-alike host is not LinkedIn: its /in/ path is no person's LinkedIn profile, and it is
    # an ordinary brand page, but it never fits a LinkedIn message
    lookalike = "https://notlinkedin.com/company/acme"
    assert validate_contact("company_page", lookalike, LISTED)
    lead = {"company": "Acme", "website": "https://acme.com", "contacts": [
        {"type": "company_page", "value": lookalike, "listed_on": LISTED}]}
    assert fitting_channel("linkedin", lead) is None
    assert validate_contact("company_page", "https://notlinkedin.com/in/someone", LISTED)
    assert validate_contact("company_page", "https://www.linkedin.com/company/acme/", LISTED)
    lookalike_wa = "https://notwhatsapp.com/send?phone=201001234567"
    assert not validate_contact("whatsapp_business", lookalike_wa, LISTED)
    assert validate_contact("whatsapp_business", "https://api.whatsapp.com/send?phone=201001234567", LISTED)


# --- review follow-up: path-based site builders, person pages, LinkedIn prefixes, Facebook dots ---


@pytest.mark.parametrize(("a", "b"), [
    ("https://salla.sa/acme-store", "https://salla.sa/nile-store"),
    ("https://acme.wixsite.com/cafe", "https://nile.wixsite.com/cafe"),
    ("https://acme.wixsite.com/cafe", "https://acme.wixsite.com/bakery"),
    ("https://taplink.cc/acmecafe", "https://taplink.cc/nilecafe"),
    ("https://wa.link/abc123", "https://wa.link/xyz789"),
])
def test_path_based_site_builders_keep_two_businesses_apart(a, b):
    assert lead_key(a, None, None) != lead_key(b, None, None)


def test_path_based_site_builder_keys():
    assert lead_key("https://salla.sa/acme-store/products?utm=x", None, None) == "salla.sa/acme-store"
    assert lead_key("https://www.salla.sa/Acme-Store/", None, None) == "salla.sa/acme-store"
    assert lead_key("https://acme.wixsite.com/cafe/menu", None, None) == "acme.wixsite.com/cafe"
    assert lead_key("https://wa.link/AbC123", None, None) == "wa.link/AbC123"
    for bare in ("https://salla.sa/", "https://acme.wixsite.com/", "https://taplink.cc", "https://wa.link/"):
        assert lead_key(bare, "Acme", "Riyadh") == "name:acme|riyadh", bare


@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/in/john-doe", "https://linkedin.com/pub/john-doe/1/2/3",
    "https://www.linkedin.com/mwlite/in/john-doe", "https://www.facebook.com/people/John-Doe/1000123/",
])
def test_a_person_page_never_becomes_a_lead_key(url):
    from marketing.goals.channels import person_page

    assert person_page(url)
    assert lead_key(url, "Acme", "Cairo") == "name:acme|cairo"
    with pytest.raises(ValueError):
        lead_key(url, None, None)


@pytest.mark.parametrize(("url", "is_person"), [
    ("https://www.linkedin.com/mwlite/in/john-doe", True),
    ("https://www.linkedin.com/mwlite/pub/john-doe/1/2/3", True),
    ("https://www.linkedin.com/ar/in/john-doe/", True),
    ("https://www.linkedin.com/pt-br/in/john-doe", True),
    ("https://www.linkedin.com/company/in-something", False),
    ("https://www.linkedin.com/company/acme/in/x", False),
    ("https://www.linkedin.com/showcase/pub-crawl", False),
    ("https://www.linkedin.com/in/", False),
])
def test_person_page_covers_prefixed_linkedin_paths(url, is_person):
    from marketing.goals.channels import person_page

    assert bool(person_page(url)) is is_person
    company = "https://www.linkedin.com/company/acme/"
    assert bool(validate_contact("company_page", company, url)) is not is_person


def test_facebook_user_names_ignore_dots_but_other_platforms_do_not():
    assert lead_key("https://facebook.com/Acme.Cafe", None, None) == lead_key("https://facebook.com/acmecafe",
                                                                                None, None)
    assert lead_key("https://m.me/acme.cafe", None, None) == "facebook.com/acmecafe"
    assert lead_key("https://facebook.com/pg/Acme.Cafe/about", None, None) == "facebook.com/acmecafe"
    assert (lead_key("https://facebook.com/p/Acme.Cafe-100083/", None, None)
            == "facebook.com/p/acme.cafe-100083")
    assert (lead_key("https://facebook.com/pages/Acme.Diner/111", None, None)
            == "facebook.com/pages/acme.diner/111")
    assert lead_key("https://instagram.com/acme.cafe", None, None) != lead_key("https://instagram.com/acmecafe",
                                                                                None, None)
