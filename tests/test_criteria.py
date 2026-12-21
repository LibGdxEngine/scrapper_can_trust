"""marketing.goals.criteria: every done criterion with passing, failing and not_checked records."""

import struct
import zlib

import pytest
from pydantic import BaseModel

from marketing.core.text import matches_language
from marketing.goals import channels, criteria
from marketing.goals.criteria import (
    FAILED,
    NOT_CHECKED,
    PASSED,
    AllowedValues,
    CategoryShare,
    CheckContext,
    ClosingLine,
    ContainsName,
    Criterion,
    DatesInMonth,
    EveryValueUsed,
    ExactlyOneFlagged,
    ExactPerParent,
    ExactPerReference,
    FileExists,
    ImageHeader,
    LanguageMatches,
    MinItems,
    MinItemsForMonth,
    MinLength,
    MinShortSide,
    NoBannedWords,
    NoDuplicateKeys,
    NoPlaceholder,
    NoRepeatInGroup,
    OptOutLine,
    ParentStatus,
    ProfileLike,
    Record,
    RequiredFields,
    SimilarityBelow,
    SourceOrUnverified,
    StartsWithPrefix,
    StrictlyIncreasing,
    UrlField,
    ValidContacts,
    Where,
    WithinCharLimit,
    expected_post_count,
    image_check,
    image_format,
    image_size,
    inputs,
    profile,
)

TESTED: set[str] = set()


def run(criterion: Criterion, **ctx):
    TESTED.add(type(criterion).__name__)
    return criterion.check(CheckContext(**ctx))


def rec(key, data=None, parent=None, kind="item", source=None, status="new"):
    return Record(key=key, kind=kind, data=data or {}, parent_key=parent, source_url=source, status=status)


class Inputs(BaseModel):
    count: int = 2
    channels: list[str] = ["email", "whatsapp"]
    month: str = "2027-02"
    posts_per_week: int = 3
    images: bool = True
    steps: int = 3


AR_PROFILE = {"language": "ar", "company": "مؤسسة الأمل", "banned_words": ["رخيص", "مجاناً"]}
EN_PROFILE = {"language": "en", "company": "Acme", "banned_words": ["cheap"]}


# --- counts ---------------------------------------------------------------------


def test_min_items_with_literal_and_input_reference():
    records = [rec("a"), rec("b")]
    assert run(MinItems(n=2), records=records).status == PASSED
    assert run(MinItems(n=3), records=records).status == FAILED
    assert run(MinItems(n=inputs("count")), records=records, inputs=Inputs(count=2)).status == PASSED
    assert run(MinItems(n=inputs("count")), records=records, inputs=Inputs(count=5)).status == FAILED
    # a reference that cannot be resolved is not_checked, and not_checked is not passed
    result = run(MinItems(n=inputs("count")), records=records, inputs=None)
    assert result.status == NOT_CHECKED and not result.passed


def lead(key, *contact_types):
    contacts = []
    for t in contact_types:
        value = {"email_generic": "info@x.com", "whatsapp_business": "https://wa.me/201001234567",
                 "phone_business": "+20212345678"}[t]
        contacts.append({"type": t, "value": value, "listed_on": "https://maps.example.org/x"})
    return rec(key, {"company": key, "website": "https://x.com", "contacts": contacts}, kind="lead")


def lead_fits(parent: Record, channel: str) -> bool:
    return channels.fitting_channel(channel, parent.data) is not None


def test_exact_per_parent_per_channel_with_no_channel_allowance():
    selected = [lead("a", "email_generic", "whatsapp_business"), lead("b", "email_generic"),
                lead("c", "phone_business")]
    crit = ExactPerParent(n=1, channel_field="channel", channels=inputs("channels"), fits=lead_fits)
    good = [rec("a/email", {"channel": "email"}, "a"), rec("a/whatsapp", {"channel": "whatsapp"}, "a"),
            rec("b/email", {"channel": "email"}, "b")]
    result = run(crit, records=good, selected=selected, inputs=Inputs())
    assert result.status == PASSED
    assert "no_channel: c" in result.detail
    assert crit.excluded_parents(CheckContext(records=good, selected=selected, inputs=Inputs())) == ["c"]

    missing = run(crit, records=good[:2], selected=selected, inputs=Inputs())
    assert missing.status == FAILED and missing.failing_keys == ("b",)
    # a message on a channel the lead has no contact for, or for an unselected lead, fails
    extra = [*good, rec("b/whatsapp", {"channel": "whatsapp"}, "b"),
             rec("z/email", {"channel": "email"}, "z")]
    result = run(crit, records=extra, selected=selected, inputs=Inputs())
    assert result.status == FAILED and set(result.failing_keys) == {"b/whatsapp", "z/email"}
    twice = [*good, rec("a/email2", {"channel": "email"}, "a")]
    assert run(crit, records=twice, selected=selected, inputs=Inputs()).status == FAILED


def test_exact_per_parent_steps_without_channels():
    selected = [rec("a", kind="lead"), rec("b", kind="lead")]
    records = [rec(f"{p}/{i}", {"step": i}, p) for p in "ab" for i in (1, 2, 3)]
    crit = ExactPerParent(n=inputs("steps"))
    assert run(crit, records=records, selected=selected, inputs=Inputs(steps=3)).status == PASSED
    assert run(crit, records=records[:-1], selected=selected, inputs=Inputs(steps=3)).status == FAILED
    assert run(crit, records=records, selected=selected, inputs=None).status == NOT_CHECKED


def test_expected_post_count():
    assert expected_post_count(3, "2027-02") == 12   # 28 days -> 4 weeks
    assert expected_post_count(3, "2026-12") == 15   # 31 days -> 5
    records = [rec(str(i)) for i in range(12)]
    crit = MinItemsForMonth(posts_per_week=inputs("posts_per_week"), month=inputs("month"))
    assert run(crit, records=records, inputs=Inputs()).status == PASSED
    assert run(crit, records=records[:11], inputs=Inputs()).status == FAILED
    assert run(crit, records=records, inputs=Inputs(month="February")).status == NOT_CHECKED


# --- fields ---------------------------------------------------------------------


def test_required_fields():
    crit = RequiredFields(fields=("company", "why_fit"))
    assert run(crit, records=[rec("a", {"company": "A", "why_fit": "x"})]).status == PASSED
    result = run(crit, records=[rec("a", {"company": "A", "why_fit": "  "}), rec("b", {"company": "B"})])
    assert result.status == FAILED and result.failing_keys == ("a", "b")


def test_min_length_counts_arabic_characters():
    crit = MinLength(field="why_fit", n=30)
    long_ar = "هذه الشركة تبيع القهوة المختصة في القاهرة وتحتاج إلى عملاء جدد"
    assert run(crit, records=[rec("a", {"why_fit": long_ar})]).status == PASSED
    assert run(crit, records=[rec("a", {"why_fit": "قصير"})]).status == FAILED


def test_url_field():
    crit = UrlField(field="website")
    assert run(crit, records=[rec("a", {"website": "https://acme.com"})]).status == PASSED
    assert run(crit, records=[rec("a", {"website": "ftp://acme.com"})]).status == FAILED
    assert run(crit, records=[rec("a", {"website": "acme.com"})]).status == FAILED
    assert run(UrlField(field="website", required=False), records=[rec("a", {})]).status == PASSED


def test_source_or_unverified():
    crit = SourceOrUnverified(field="occasion_source", only_if="occasion")
    records = [rec("a", {"occasion": "Ramadan", "occasion_source": "https://example.org/r"}),
               rec("b", {"occasion": "Mother's day", "occasion_source": "[UNVERIFIED]"}),
               rec("c", {"occasion": ""})]
    assert run(crit, records=records).status == PASSED
    bad = run(crit, records=[rec("d", {"occasion": "Eid", "occasion_source": "a blog"})])
    assert bad.status == FAILED and bad.failing_keys == ("d",)
    column = SourceOrUnverified()
    assert run(column, records=[rec("a", source="https://x.org")]).status == PASSED
    assert run(column, records=[rec("a")]).status == FAILED


def test_allowed_values_with_list_path():
    crit = AllowedValues(field="contacts.type", values=channels.CONTACT_TYPES)
    ok = rec("a", {"contacts": [{"type": "email_generic"}, {"type": "phone_business"}]})
    bad = rec("b", {"contacts": [{"type": "personal_mobile"}]})
    assert run(crit, records=[ok]).status == PASSED
    assert run(crit, records=[ok, bad]).failing_keys == ("b",)
    assert run(crit, records=[rec("c", {"contacts": []})]).status == FAILED
    one = AllowedValues(field="channel", values=("email",))
    assert run(one, records=[rec("a", {"channel": "email"})]).passed


def test_valid_contacts_refuse_personal_mailbox_and_profile():
    good = lead("acme", "email_generic")
    assert run(ValidContacts(), records=[good]).status == PASSED
    personal = rec("p", {"company": "Acme", "website": "https://acme.com", "contacts": [
        {"type": "email_generic", "value": "ahmed@gmail.com", "listed_on": "https://x.org"}]})
    profile_page = rec("q", {"company": "Acme", "contacts": [
        {"type": "company_page", "value": "https://linkedin.com/in/ahmed", "listed_on": "https://x.org"}]})
    result = run(ValidContacts(), records=[good, personal, profile_page])
    assert result.status == FAILED and result.failing_keys == ("p", "q")


# --- text ------------------------------------------------------------------------


def test_language_matches_profile_language_on_mixed_arabic():
    crit = LanguageMatches(fields=("subject", "body"), language=profile("language"))
    body = "مرحباً فريق Acme، نقدم خدمات تسويق عبر https://example.com لمساعدتكم على النمو."
    assert run(crit, records=[rec("a", {"body": body})], profile=AR_PROFILE).status == PASSED
    english = rec("b", {"body": "Hello, we are a team for your marketing and the growth of your shop."})
    result = run(crit, records=[rec("a", {"body": body}), english], profile=AR_PROFILE)
    assert result.status == FAILED and result.failing_keys == ("b",)
    assert run(crit, records=[english], profile=EN_PROFILE).status == PASSED


AR_TOPIC = "قهوة مختصة تناسب صباحك في القاهرة"
AR_CTA = "اطلب الآن"
EN_HOOK = "Discover the best coffee in town and enjoy it with your friends"
LANG = LanguageMatches(fields=("topic", "hook", "call_to_action"), language=profile("language"))


def test_language_one_field_in_the_wrong_language_fails_the_record():
    # Joined, this record is more than a third Arabic and would pass; the hook alone is English.
    mixed = rec("a", {"topic": AR_TOPIC, "hook": EN_HOOK, "call_to_action": AR_CTA})
    ok = rec("b", {"topic": AR_TOPIC, "hook": "اكتشف أفضل قهوة في المدينة واستمتع بها مع أصدقائك",
                   "call_to_action": AR_CTA})
    result = run(LANG, records=[mixed, ok], profile=AR_PROFILE)
    assert result.status == FAILED and result.failing_keys == ("a",)
    assert "hook" in result.detail and "a:" in result.detail and "b:" not in result.detail
    # the same with an English profile and one Arabic field
    en_mixed = rec("c", {"topic": "Specialty coffee for your morning in the city",
                         "hook": "اكتشف أفضل قهوة في المدينة واستمتع بها مع أصدقائك",
                         "call_to_action": "Order now and get it today"})
    result = run(LANG, records=[en_mixed], profile=EN_PROFILE)
    assert result.status == FAILED and "hook" in result.detail


def test_language_short_undecidable_field_does_not_block_a_decided_record():
    # "Shop now" is short; the hook decides.
    en = rec("a", {"topic": "Coffee", "hook": "Discover the best coffee in town and enjoy it with friends",
                   "call_to_action": "Shop now"})
    assert run(LANG, records=[en], profile=EN_PROFILE).status == PASSED
    # a Latin brand name inside an Arabic field, or alone in a field, is not a wrong language
    brand_inside = rec("b", {"topic": "قهوة Acme المختصة في القاهرة", "hook": "Acme Coffee",
                             "call_to_action": AR_CTA})
    assert matches_language("Acme Coffee", "ar") is False  # the text module's verdict for any Latin text
    assert run(LANG, records=[brand_inside], profile=AR_PROFILE).status == PASSED
    # an empty optional field is ignored
    empty = rec("c", {"topic": AR_TOPIC, "hook": "", "call_to_action": None})
    assert run(LANG, records=[empty], profile=AR_PROFILE).status == PASSED


def test_language_short_english_phrase_in_an_arabic_record_is_a_wrong_field():
    # An English phrase with a stop word of its own is evidence, even when short.
    record = rec("a", {"topic": AR_TOPIC, "hook": "Buy it today", "call_to_action": AR_CTA})
    result = run(LANG, records=[record], profile=AR_PROFILE)
    assert result.status == FAILED and "hook" in result.detail


def test_language_all_fields_undecidable_is_not_checked():
    crit = LanguageMatches(fields=("hook", "call_to_action"), language=profile("language"))
    names = rec("a", {"hook": "Acme Coffee", "call_to_action": "Brew Lab"})
    result = run(crit, records=[names], profile=EN_PROFILE)
    assert result.status == NOT_CHECKED and not result.passed
    blank = rec("b", {"hook": "", "call_to_action": ""})
    assert run(crit, records=[blank], profile=EN_PROFILE).status == NOT_CHECKED


def test_label_tells_two_instances_apart_without_changing_name_or_params():
    subject = LanguageMatches(fields=("subject",), language="en", label="subject")
    body = LanguageMatches(fields=("body",), language="en", label="body")
    plain = LanguageMatches(fields=("body",), language="en")
    assert subject.name == body.name == "LanguageMatches"
    assert (subject.display, body.display, plain.display) == (
        "LanguageMatches[subject]", "LanguageMatches[body]", "LanguageMatches")
    # a label is cosmetic: not a parameter, so it is not in the spec hash
    assert "label" not in body.params() and body.params() == plain.params()
    records = [rec("a", {"subject": "Hello and welcome to the shop", "body": "مرحبا بكم في المتجر الجديد"})]
    results = {c.display: run(c, records=records) for c in (subject, body)}
    assert results["LanguageMatches[subject]"].status == PASSED
    bad = results["LanguageMatches[body]"]
    assert bad.status == FAILED and bad.name == "LanguageMatches" and bad.display == "LanguageMatches[body]"
    # an unlabelled result shows its name; the not-applicable and unresolved paths carry the label too
    assert run(plain, records=records).display == "LanguageMatches"
    gated = run(WithinCharLimit(field="x", part="post", enabled_by="images", label="hook"),
                records=[], inputs=Inputs(images=False))
    assert gated.display == "WithinCharLimit[hook]"


def test_language_unknown_is_not_checked():
    crit = LanguageMatches(fields=("body",), language=profile("language"))
    result = run(crit, records=[rec("a", {"body": "Merhaba, kahve taze."})], profile={"language": "tr"})
    assert result.status == NOT_CHECKED and not result.passed
    assert run(crit, records=[rec("a", {"body": "x"})], profile={}).status == NOT_CHECKED


def test_contains_name_of_parent_after_arabic_normalisation():
    parent = rec("lead1", {"company": "مؤسسة الأمل"}, kind="lead")
    crit = ContainsName(field="body", name_field="parent.company")
    ok = rec("m1", {"body": "السلام عليكم فريق مؤسسه الامل، يسعدنا التواصل"}, "lead1")
    with_marks = rec("m2", {"body": "إلى مُؤَسَّسَــة الإمل"}, "lead1")
    missing = rec("m3", {"body": "السلام عليكم، يسعدنا التواصل"}, "lead1")
    assert run(crit, records=[ok, with_marks], selected=[parent]).status == PASSED
    assert run(crit, records=[missing], selected=[parent]).failing_keys == ("m3",)
    orphan = run(crit, records=[rec("m4", {"body": "x"}, "nobody")], selected=[parent])
    assert orphan.status == NOT_CHECKED


def test_contains_name_from_profile():
    crit = ContainsName(field="body", name_value=profile("company"))
    assert run(crit, records=[rec("a", {"body": "Acme says hi"})], profile=EN_PROFILE).passed
    assert run(crit, records=[rec("a", {"body": "Hi"})], profile=EN_PROFILE).status == FAILED
    with pytest.raises(ValueError):
        ContainsName(field="body")


def test_no_banned_words_in_arabic_and_english():
    crit = NoBannedWords(fields=("body",), words=profile("banned_words"))
    assert run(crit, records=[rec("a", {"body": "قهوة مختصة بسعر مناسب"})], profile=AR_PROFILE).passed
    hit = run(crit, records=[rec("a", {"body": "قهوة مختصة وبسعر رخيص جداً"})], profile=AR_PROFILE)
    assert hit.status == FAILED and "رخيص" in hit.detail
    variant = run(crit, records=[rec("a", {"body": "التوصيل مجانا"})], profile=AR_PROFILE)
    assert variant.status == FAILED  # tanween stripped by normalisation
    assert run(crit, records=[rec("a", {"body": "Not CHEAP at all"})], profile=EN_PROFILE).status == FAILED
    assert run(crit, records=[rec("a", {"body": "x"})], profile={}).status == NOT_CHECKED


def test_no_placeholder_in_body_but_needs_input_allowed_in_open_points():
    crit = NoPlaceholder(fields=("subject", "body"))
    clean = rec("a", {"body": "Hello Acme team", "open_points": "[NEEDS INPUT: the price list]"})
    assert run(crit, records=[clean]).status == PASSED
    for body in ("Hello [Name]", "Hello {first_name}", "Hello <company>", "[NEEDS INPUT: price]"):
        assert run(crit, records=[rec("b", {"body": body})]).status == FAILED, body
    with pytest.raises(ValueError):
        NoPlaceholder(fields=("body", "open_points"))


def test_opt_out_line_by_language():
    crit = OptOutLine(field="body", language=profile("language"), when=Where("channel", ("email",)))
    ar = rec("a", {"channel": "email",
                   "body": "يسعدنا التعاون.\nإذا لم ترغب في رسائل أخرى فأخبرنا ولن نتواصل معك مرة أخرى."})
    assert run(crit, records=[ar], profile=AR_PROFILE).status == PASSED
    ar_variant = rec("b", {"channel": "email", "body": "لالغاء الاشتراك رد بكلمة توقف"})
    assert run(crit, records=[ar_variant], profile=AR_PROFILE).status == PASSED
    none = rec("c", {"channel": "email", "body": "يسعدنا التعاون معكم."})
    assert run(crit, records=[none], profile=AR_PROFILE).failing_keys == ("c",)
    whatsapp = rec("d", {"channel": "whatsapp", "body": "مرحبا"})
    assert run(crit, records=[whatsapp], profile=AR_PROFILE).status == PASSED  # not an e-mail
    en = rec("e", {"channel": "email", "body": "Reply STOP and we will not contact you again."})
    assert run(crit, records=[en], profile=EN_PROFILE).status == PASSED
    assert run(crit, records=[en], profile={"language": "tr"}).status == NOT_CHECKED


@pytest.mark.parametrize(("lang", "with_phrase", "without"), [
    ("es", "Si no quieres recibir más correos, responde STOP.", "Gracias por tu tiempo."),
    ("it", "Per disiscriverti rispondi STOP a questo messaggio.", "Grazie per il tuo tempo."),
    ("pt", "Para cancelar a inscrição, responda STOP.", "Obrigado pelo seu tempo."),
    ("nl", "Wil je dit niet meer ontvangen? Antwoord STOP.", "Bedankt voor je tijd."),
])
def test_opt_out_line_in_the_other_checkable_languages(lang, with_phrase, without):
    crit = OptOutLine(field="body", language=profile("language"))
    assert run(crit, records=[rec("a", {"body": with_phrase})], profile={"language": lang}).status == PASSED
    assert run(crit, records=[rec("b", {"body": without})], profile={"language": lang}).failing_keys == ("b",)


# One (opt-out line, sales sentence that holds common words of an opt-out) per language with phrases.
OPT_OUT_CASES = {
    "en": ("If you would rather not hear from us, reply and we will not contact you again.",
           "If you no longer wish to wait for slow suppliers, we can help."),
    "ar": ("إذا لم ترغب في تلقي رسائل منا، يكفي أن ترد علينا ولن نتواصل معك مرة أخرى.",
           "إذا كنت لا ترغب في خسارة عملائك، فنحن هنا لمساعدتك."),
    "fr": ("Pour ne plus recevoir nos messages, répondez STOP.",
           "Vous ne voulez plus attendre vos livraisons ?"),
    "de": ("Wenn Sie keine weiteren Nachrichten erhalten möchten, antworten Sie mit STOP.",
           "Sie möchten nicht mehr auf Lieferungen warten?"),
    "es": ("Si no quieres recibir más correos, responde STOP.", "Si no quieres perder clientes, hablemos."),
    "it": ("Per disiscriverti rispondi STOP a questo messaggio.",
           "Non vuoi più perdere clienti? Parliamone."),
    "pt": ("Para cancelar a inscrição, responda STOP.", "Não quer mais perder clientes? Vamos conversar."),
    "nl": ("Wil je dit niet meer ontvangen? Antwoord STOP.", "Wil je geen klanten meer verliezen?"),
}


@pytest.mark.parametrize("lang", sorted(OPT_OUT_CASES))
def test_opt_out_line_is_an_instruction_on_the_last_line(lang):
    assert set(OPT_OUT_CASES) == set(criteria.OPT_OUT_PHRASES)
    crit = OptOutLine(field="body", language=profile("language"))
    line, sales = OPT_OUT_CASES[lang]
    prof = {"language": lang}
    last = rec("a", {"body": f"{sales}\n{line}\n\n"})  # trailing blank lines do not count
    assert run(crit, records=[last], profile=prof).status == PASSED
    # the same opt-out line, but not at the end: not an opt-out line
    earlier = rec("b", {"body": f"{line}\n{sales}"})
    assert run(crit, records=[earlier], profile=prof).failing_keys == ("b",)
    # common words of an opt-out in a sales sentence, on the last line: not one either
    assert run(crit, records=[rec("c", {"body": sales})], profile=prof).failing_keys == ("c",)
    assert run(crit, records=[rec("d", {"body": "  \n "})], profile=prof).failing_keys == ("d",)
    assert run(crit, records=[last], profile={"language": "tr"}).status == NOT_CHECKED


def test_within_char_limit_from_channels():
    crit = WithinCharLimit(field="body", part="message")
    assert run(crit, records=[rec("a", {"channel": "whatsapp", "body": "x" * 4096})]).status == PASSED
    assert run(crit, records=[rec("a", {"channel": "whatsapp", "body": "x" * 4097})]).status == FAILED
    assert run(crit, records=[rec("a", {"channel": "pigeon", "body": "x"})]).status == NOT_CHECKED
    subject = WithinCharLimit(field="subject", part="subject", when=Where("channel", ("email",)))
    assert run(subject, records=[rec("a", {"channel": "email", "subject": "s" * 71})]).status == FAILED
    post = WithinCharLimit(field="copy", part="post", channel_field="parent.channel")
    plan_item = rec("p1", {"channel": "x"}, kind="plan_item")
    assert run(post, records=[rec("a", {"copy": "ق" * 280}, "p1")], selected=[plan_item]).passed
    assert run(post, records=[rec("a", {"copy": "ق" * 281}, "p1")], selected=[plan_item]).status == FAILED


def test_similarity_within_group_and_against_reference():
    first = rec("lead1/email", {"body": "مرحبا فريق مؤسسة الأمل، نقدم خدمات التسويق الرقمي للمطاعم"},
                "lead1", kind="message")
    crit = SimilarityBelow(field="body", threshold=0.7, reference_kind="message")
    assert crit.kinds_needed() == ("message",)
    steps = [rec("f1", {"body": "هل اطلعتم على رسالتنا السابقة؟ يسعدنا ترتيب مكالمة قصيرة"}, "lead1"),
             rec("f2", {"body": "نشارككم دراسة حالة لمطعم زاد مبيعاته بنسبة عشرين بالمئة"}, "lead1")]
    assert run(crit, records=steps, related={"message": [first]}).status == PASSED
    copy = rec("f3", {"body": first.data["body"] + "!"}, "lead1")
    result = run(crit, records=[*steps, copy], related={"message": [first]})
    assert result.status == FAILED and "f3" in result.failing_keys
    near = [steps[0], rec("f4", {"body": steps[0].data["body"]}, "lead1")]
    assert run(SimilarityBelow(field="body", threshold=0.7), records=near).status == FAILED
    assert run(crit, records=steps).status == NOT_CHECKED  # reference kind not loaded


def test_similarity_without_a_reference_record_is_not_checked():
    crit = SimilarityBelow(field="body", threshold=0.7, reference_kind="message")
    first = rec("lead1/email", {"body": "مرحبا فريق مؤسسة الأمل"}, "lead1", kind="message")
    orphan = rec("f9", {"body": "نص مختلف تماما عن أي رسالة أخرى"}, "lead2")
    covered = rec("f1", {"body": "هل اطلعتم على رسالتنا السابقة؟"}, "lead1")
    result = run(crit, records=[covered, orphan], related={"message": [first]})
    assert result.status == NOT_CHECKED and result.failing_keys == ("f9",)
    assert run(crit, records=[orphan], related={"message": []}).status == NOT_CHECKED
    # a near-copy elsewhere still fails, whatever else is unchecked
    copy = rec("f3", {"body": first.data["body"]}, "lead1")
    assert run(crit, records=[copy, orphan], related={"message": [first]}).status == FAILED
    # the within-group comparison without reference_kind is unchanged
    plain = SimilarityBelow(field="body", threshold=0.7)
    assert run(plain, records=[orphan]).status == PASSED


def test_exactly_one_flagged_and_last():
    crit = ExactlyOneFlagged(flag_field="is_closing", order_field="step")
    good = [rec("1", {"step": 1, "is_closing": False}, "a"), rec("2", {"step": 2, "is_closing": True}, "a")]
    assert run(crit, records=good).status == PASSED
    not_last = [rec("1", {"step": 1, "is_closing": True}, "a"),
                rec("2", {"step": 2, "is_closing": False}, "a")]
    assert run(crit, records=not_last).status == FAILED
    two = [rec("1", {"step": 1, "is_closing": True}, "a"), rec("2", {"step": 2, "is_closing": True}, "a")]
    assert run(crit, records=two).status == FAILED
    assert run(crit, records=[rec("1", {"step": 1, "is_closing": False}, "b")]).status == FAILED


# --- structure ----------------------------------------------------------------------


def test_dates_in_month():
    crit = DatesInMonth(field="date", month=inputs("month"))
    ok = [rec("a", {"date": "2027-02-01"}), rec("b", {"date": "2027-02-28"})]
    assert run(crit, records=ok, inputs=Inputs()).status == PASSED
    bad = [rec("c", {"date": "2027-03-01"}), rec("d", {"date": "2027-02-30"})]
    assert run(crit, records=bad, inputs=Inputs()).failing_keys == ("c", "d")
    assert run(crit, records=ok, inputs=Inputs(month="2027-13")).status == NOT_CHECKED


def test_strictly_increasing_delays():
    crit = StrictlyIncreasing(field="delay_days", order_field="step")
    ok = [rec("2", {"step": 2, "delay_days": 7}, "a"), rec("1", {"step": 1, "delay_days": 3}, "a"),
          rec("3", {"step": 1, "delay_days": 3}, "b")]
    assert run(crit, records=ok).status == PASSED
    flat = [rec("1", {"step": 1, "delay_days": 3}, "a"), rec("2", {"step": 2, "delay_days": 3}, "a")]
    assert run(crit, records=flat).status == FAILED
    missing = [rec("1", {"step": 1}, "a")]
    assert run(crit, records=missing).status == FAILED


def test_every_value_used():
    crit = EveryValueUsed(field="channel", values=inputs("channels"))
    records = [rec("a", {"channel": "email"}), rec("b", {"channel": "whatsapp"})]
    assert run(crit, records=records, inputs=Inputs()).status == PASSED
    result = run(crit, records=records[:1], inputs=Inputs())
    assert result.status == FAILED and "whatsapp" in result.detail


def test_category_share_and_distinct():
    crit = CategoryShare(field="pillar", max_share=0.5, min_distinct=3)
    ok = [rec(str(i), {"pillar": p}) for i, p in enumerate(["تعليم", "عروض", "قصص", "تعليم"])]
    assert run(crit, records=ok).status == PASSED
    heavy = [rec(str(i), {"pillar": p}) for i, p in enumerate(["تعليم", "تعليم", "تعليم", "عروض", "قصص"])]
    assert run(crit, records=heavy).status == FAILED
    few = [rec(str(i), {"pillar": p}) for i, p in enumerate(["a", "b"])]
    assert run(crit, records=few).status == FAILED


def test_no_repeat_in_group_normalised():
    crit = NoRepeatInGroup(field="topic", group_by="channel")
    ok = [rec("a", {"channel": "x", "topic": "قهوة الصباح"}),
          rec("b", {"channel": "instagram", "topic": "قهوة الصباح"})]
    assert run(crit, records=ok).status == PASSED
    repeat = [rec("a", {"channel": "x", "topic": "قهوة الصباح"}),
              rec("b", {"channel": "x", "topic": "قَهوة  الصباح!"})]
    assert run(crit, records=repeat).failing_keys == ("a", "b")


def test_no_duplicate_keys_against_earlier():
    crit = NoDuplicateKeys()
    assert run(crit, records=[rec("a"), rec("b")], earlier_keys=frozenset({"c"})).status == PASSED
    assert run(crit, records=[rec("a"), rec("a")]).status == FAILED
    assert run(crit, records=[rec("a"), rec("c")], earlier_keys=frozenset({"c"})).failing_keys == ("c",)


# --- files ---------------------------------------------------------------------------


def png(width, height):
    ihdr = b"IHDR" + struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + ihdr


def jpeg(width, height):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, height, width, 3) + b"\x00" * 9
    return b"\xff\xd8" + app0 + b"\xff\xc4\x00\x04\x00\x00" + sof + b"\xff\xd9"


def webp_vp8(width, height):
    body = b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", width, height)
    chunk = b"VP8 " + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def webp_vp8l(width, height):
    bits = (width - 1) | ((height - 1) << 14)
    body = b"\x2f" + bits.to_bytes(4, "little")
    chunk = b"VP8L" + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def webp_vp8x(width, height):
    body = b"\x00\x00\x00\x00" + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    chunk = b"VP8X" + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


@pytest.mark.parametrize(("data", "kind", "size"), [
    (png(1024, 768), "png", (1024, 768)),
    (jpeg(640, 480), "jpeg", (640, 480)),
    (webp_vp8(800, 600), "webp", (800, 600)),
    (webp_vp8l(300, 200), "webp", (300, 200)),
    (webp_vp8x(2048, 1536), "webp", (2048, 1536)),
])
def test_image_header_parsing(data, kind, size):
    assert image_format(data) == kind
    assert image_size(data) == size


def png_file(width, height):
    """A complete PNG: IHDR, one IDAT, IEND, each with its CRC (the pixels are not decoded)."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\x00" * 16))
            + chunk(b"IEND", b""))


def jpeg_file(width, height):
    """A complete JPEG: SOI, APP0, SOF0, SOS, scan bytes, EOI."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    sos = b"\xff\xda" + struct.pack(">HB", 8, 1) + b"\x01\x00\x00\x3f\x00"
    return b"\xff\xd8" + app0 + sof + sos + b"\x12\x34\xff\x00\x56" + b"\xff\xd9"


@pytest.mark.parametrize(("data", "info"), [
    (png_file(1024, 768), ("png", 1024, 768)),
    (jpeg_file(640, 480), ("jpeg", 640, 480)),
    (webp_vp8(800, 600), ("webp", 800, 600)),
    (webp_vp8l(300, 200), ("webp", 300, 200)),
    (webp_vp8x(2048, 1536), ("webp", 2048, 1536)),
], ids=["png", "jpeg", "webp_vp8", "webp_vp8l", "webp_vp8x"])
def test_image_check_passes_complete_files(data, info):
    assert image_check(data) == info


def test_image_check_refuses_a_header_over_garbage_and_broken_files():
    good_png, good_jpeg, good_webp = png_file(1024, 1024), jpeg_file(800, 800), webp_vp8x(900, 900)
    forged = png(4096, 4096) + b"\x00garbage" * 50          # a header that claims 4096x4096
    assert image_format(forged) == "png" and image_size(forged) == (4096, 4096)  # the header alone passes
    broken_crc = bytearray(good_png)
    broken_crc[29] ^= 0xFF                                    # a byte of IHDR's CRC
    no_idat = png_file(10, 10).replace(b"IDAT", b"IDAX")      # CRC breaks too, and no IDAT
    cases = {
        "forged png header": forged,
        "png with a wrong crc": bytes(broken_crc),
        "png without idat": no_idat,
        "png cut short": good_png[:-6],
        "png with bytes after iend": good_png + b"x",
        "png length past the end": good_png[:8] + struct.pack(">I", 10**6) + good_png[12:],
        "jpeg without eoi": good_jpeg[:-2],
        "jpeg without a frame": good_jpeg.replace(b"\xff\xc0", b"\xff\xe1"),
        "jpeg header only": jpeg(640, 480)[:20] + b"\xff\xd9",
        "jpeg segment past the end": b"\xff\xd8\xff\xe0\xff\xff" + b"\x00" * 10 + b"\xff\xd9",
        "webp riff size wrong": good_webp[:4] + struct.pack("<I", 9999) + good_webp[8:],
        "webp cut short": good_webp[:-2],
        "webp unknown chunk": good_webp[:12] + b"ABCD" + good_webp[16:],
        "not an image": b"GIF89a" + b"\x00" * 40,
        "empty": b"",
    }
    for name, data in cases.items():
        assert image_check(data) is None, name


def test_not_an_image():
    assert image_format(b"GIF89a....") is None
    assert image_size(b"hello") is None


def test_file_criteria(tmp_path):
    images = tmp_path / "goals" / "posts" / "1" / "images"
    images.mkdir(parents=True)
    (images / "big.png").write_bytes(png_file(1024, 1024))
    (images / "small.jpg").write_bytes(jpeg_file(800, 400))
    (images / "forged.png").write_bytes(png(4096, 4096) + b"\x00" * 64)  # a header over garbage
    (images / "fake.png").write_bytes(b"not an image")
    (images / "wide.webp").write_bytes(webp_vp8x(1600, 900))
    (tmp_path.parent / "outside.png").write_bytes(png(1024, 1024))
    big = rec("big", {"image_path": "goals/posts/1/images/big.png"})
    small = rec("small", {"image_path": "/goals/posts/1/images/small.jpg"})
    fake = rec("fake", {"image_path": "goals/posts/1/images/fake.png"})
    wide = rec("wide", {"image_path": "goals/posts/1/images/wide.webp"})
    missing = rec("missing", {"image_path": "goals/posts/1/images/none.png"})
    escape = rec("escape", {"image_path": "../outside.png"})

    exists = FileExists(field="image_path")
    assert run(exists, records=[big, small, fake], root=tmp_path).status == PASSED
    assert run(exists, records=[missing, escape], root=tmp_path).failing_keys == ("missing", "escape")
    assert run(exists, records=[big]).status == NOT_CHECKED  # no workspace root

    header = ImageHeader(field="image_path")
    assert run(header, records=[big, small, wide], root=tmp_path).status == PASSED
    assert run(header, records=[fake], root=tmp_path).status == FAILED
    forged = rec("forged", {"image_path": "goals/posts/1/images/forged.png"})
    assert run(header, records=[forged], root=tmp_path).failing_keys == ("forged",)

    side = MinShortSide(field="image_path", pixels=512)
    assert run(side, records=[big, wide], root=tmp_path).status == PASSED
    assert run(side, records=[small, fake], root=tmp_path).failing_keys == ("small", "fake")
    assert run(side, records=[forged], root=tmp_path).failing_keys == ("forged",)


def test_image_criteria_off_when_images_disabled(tmp_path):
    crit = FileExists(field="image_path", enabled_by="images")
    missing = rec("m", {"image_path": "nothing.png"})
    assert run(crit, records=[missing], root=tmp_path, inputs=Inputs(images=False)).status == PASSED
    assert run(crit, records=[missing], root=tmp_path, inputs=Inputs(images=True)).status == FAILED
    assert run(crit, records=[missing], root=tmp_path, inputs={}).status == NOT_CHECKED


def style_prefix(profile_value) -> str:
    colours = ", ".join(profile_value["colours"])
    return f"Brand style: {colours}. No text in the image. "


def test_starts_with_prefix_built_from_profile():
    crit = StartsWithPrefix(field="image_prompt", prefix=style_prefix)
    prof = {"colours": ["navy", "gold"]}
    ok = rec("a", {"image_prompt": "Brand style: navy, gold. No text in the image. A cup of coffee"})
    assert run(crit, records=[ok], profile=prof).status == PASSED
    assert run(crit, records=[rec("b", {"image_prompt": "A cup of coffee"})], profile=prof).status == FAILED
    assert run(crit, records=[ok]).status == NOT_CHECKED


def test_profile_protocol_accepts_an_object():
    class Profile:
        language = "ar"
        company = "مؤسسة الأمل"
        banned_words = ("رخيص",)

    assert isinstance(Profile(), ProfileLike)
    crit = LanguageMatches(fields=("body",), language=profile("language"))
    assert run(crit, records=[rec("a", {"body": "مرحبا بكم في مؤسسة الأمل"})], profile=Profile()).passed


# --- criteria of the follow-up goal (M11) -------------------------------------------------


def test_exact_per_reference_counts_steps_per_lead_with_a_first_message():
    crit = ExactPerReference(n=inputs("steps"), reference_kind="message", exclusion_reason="no_first_message")
    assert crit.kinds_needed() == ("message",)
    leads = [rec("a"), rec("b"), rec("c")]
    firsts = [rec("a#email", {"channel": "email"}, "a", kind="message"),
              rec("a#whatsapp", {"channel": "whatsapp"}, "a", kind="message"),
              rec("b#whatsapp", {"channel": "whatsapp"}, "b", kind="message")]

    def steps(parent, channel, n=3):
        return [rec(f"{parent}#step-{i}", {"channel": channel, "step": i}, parent) for i in range(1, n + 1)]

    ok = run(crit, records=[*steps("a", "email"), *steps("b", "whatsapp")], selected=leads,
             related={"message": firsts}, inputs=Inputs())
    assert ok.status == PASSED and "no_first_message: c" in ok.detail
    short = run(crit, records=[*steps("a", "email", 2), *steps("b", "whatsapp")], selected=leads,
                related={"message": firsts}, inputs=Inputs())
    assert short.status == FAILED and "a" in short.failing_keys
    assert "a has 2, exactly 3 required" in short.detail
    missing = run(crit, records=steps("a", "email"), selected=leads, related={"message": firsts},
                  inputs=Inputs())
    assert missing.status == FAILED and missing.failing_keys == ("b",)
    mixed = [*steps("a", "email", 2), rec("a#step-3", {"channel": "whatsapp", "step": 3}, "a"),
             *steps("b", "whatsapp")]
    result = run(crit, records=mixed, selected=leads, related={"message": firsts}, inputs=Inputs())
    assert result.status == FAILED and "uses 2 channels" in result.detail
    # b's first message is on WhatsApp: an e-mail sequence follows up nothing
    wrong = run(crit, records=[*steps("a", "email"), *steps("b", "email")], selected=leads,
                related={"message": firsts}, inputs=Inputs())
    assert wrong.status == FAILED and "b is on email, which has no message" in wrong.detail
    # a lead with no first message, or one not selected, gets nothing
    extra = run(crit, records=[*steps("a", "email"), *steps("b", "whatsapp"), *steps("c", "email", 1),
                               *steps("z", "email", 1)],
                selected=leads, related={"message": firsts}, inputs=Inputs())
    assert extra.status == FAILED and {"c#step-1", "z#step-1"} <= set(extra.failing_keys)
    assert run(crit, records=steps("a", "email"), selected=leads, inputs=Inputs()).status == NOT_CHECKED


def test_exact_per_reference_follows_up_only_a_delivered_first_message_when_there_is_one():
    """The owner approved a's e-mail and refused its WhatsApp message; b's messages were never delivered."""
    def first(key, parent, channel, row_id):
        return Record(key=key, kind="message", data={"channel": channel}, parent_key=parent, id=row_id)

    def steps(parent, channel):
        return [rec(f"{parent}#step-{i}", {"channel": channel, "step": i}, parent) for i in (1, 2, 3)]

    leads = [rec("a"), rec("b")]
    firsts = [first("a#email", "a", "email", 1), first("a#whatsapp", "a", "whatsapp", 2),
              first("b#email", "b", "email", 3), first("b#whatsapp", "b", "whatsapp", 4)]
    crit = ExactPerReference(n=3, reference_kind="message", prefer_delivered=True)
    world = {"selected": leads, "related": {"message": firsts}, "delivered": frozenset({1})}

    assert run(crit, records=[*steps("a", "email"), *steps("b", "whatsapp")], **world).status == PASSED
    refused = run(crit, records=[*steps("a", "whatsapp"), *steps("b", "whatsapp")], **world)
    assert refused.status == FAILED
    assert refused.failing_keys == ("a", "a#step-1", "a#step-2", "a#step-3")
    assert "a is on whatsapp, whose message is not in the outbox (in the outbox: email)" in refused.detail
    # a channel with no first message at all keeps its own sentence
    assert "b is on linkedin, which has no message" in run(
        crit, records=[*steps("a", "email"), *steps("b", "linkedin")], **world).detail
    # nothing delivered for anybody: every first message is a reference, as without the parameter
    nothing = {**world, "delivered": frozenset()}
    assert run(crit, records=[*steps("a", "whatsapp"), *steps("b", "email")], **nothing).status == PASSED
    # both of a's delivered: either channel
    both = {**world, "delivered": frozenset({1, 2})}
    assert run(crit, records=[*steps("a", "whatsapp"), *steps("b", "email")], **both).status == PASSED
    # a reference with no row id cannot be a delivered one
    unsaved = [rec("a#email", {"channel": "email"}, "a", kind="message"), *firsts[1:]]
    assert run(crit, records=[*steps("a", "whatsapp"), *steps("b", "email")],
               **{**world, "related": {"message": unsaved}}).status == PASSED
    # The outbox was not read: not "nothing was delivered", so never a pass.
    blind = run(crit, records=[*steps("a", "email"), *steps("b", "email")], selected=leads,
                related={"message": firsts})
    assert blind.status == NOT_CHECKED and not blind.passed and "outbox was not loaded" in blind.detail
    # Off (the default), the delivered state changes nothing and need not be there.
    plain = ExactPerReference(n=3, reference_kind="message")
    assert plain.prefer_delivered is False
    records = [*steps("a", "whatsapp"), *steps("b", "email")]
    assert run(plain, records=records, **world).status == PASSED
    assert run(plain, records=records, selected=leads, related={"message": firsts}).status == PASSED
    assert CheckContext(records=[]).delivered is None


def test_parent_status_is_the_stored_status_of_the_selected_parent():
    crit = ParentStatus(field="lead_status")
    leads = [rec("a", status="approved_dry_run"), rec("b", status="contacted")]
    good = [rec("a#1", {"lead_status": "approved_dry_run"}, "a"),
            rec("b#1", {"lead_status": "contacted"}, "b")]
    assert run(crit, records=good, selected=leads).status == PASSED
    copied_wrong = [rec("a#1", {"lead_status": "contacted"}, "a")]
    result = run(crit, records=copied_wrong, selected=leads)
    assert result.status == FAILED and result.failing_keys == ("a#1",)
    assert run(crit, records=[rec("z#1", {"lead_status": "contacted"}, "z")], selected=leads).status == FAILED


# (closing line, a line that names an earlier message) per language with closing phrases.
CLOSING_CASES = {
    "en": ("This is my last message about this.", "In my last message I wrote about our weekly roasts."),
    "ar": ("هذهِ آخِر رسالةٍ منّا بخصوص هذا الموضوع.", "في آخر رسالة لنا كتبنا عن دروسنا."),
    "fr": ("C'est mon dernier message à ce sujet.", "Dans mon dernier message, je parlais de nos cafés."),
    "de": ("Das ist meine letzte Nachricht zu diesem Thema.",
           "In meiner letzten Nachricht ging es um Kaffee."),
}


@pytest.mark.parametrize("lang", sorted(CLOSING_CASES))
def test_closing_line_is_the_last_line_before_the_opt_out(lang):
    assert set(CLOSING_CASES) == set(criteria.CLOSING_PHRASES)
    assert set(criteria.CLOSING_PHRASES) <= set(criteria.OPT_OUT_PHRASES)
    crit = ClosingLine(field="body", language=profile("language"), when=Where("is_closing", (True,)))
    closing, earlier_message = CLOSING_CASES[lang]
    opt_out = OPT_OUT_CASES[lang][0]
    prof = {"language": lang}

    def body(*lines):
        return rec("a", {"body": "\n".join(lines), "is_closing": True})

    assert run(crit, records=[body("Hello.", closing)], profile=prof).status == PASSED
    # an e-mail: the closing line comes just before the opt-out line
    assert run(crit, records=[body("Hello.", closing, opt_out)], profile=prof).status == PASSED
    # the phrase earlier in the text is not the closing line
    assert run(crit, records=[body(closing, "Hello again.", opt_out)], profile=prof).status == FAILED
    # a line about an earlier message is not a closing line, even at the end
    assert run(crit, records=[body("Hello.", earlier_message)], profile=prof).status == FAILED
    # the opt-out line alone is not a closing line
    assert run(crit, records=[body("Hello.", opt_out)], profile=prof).status == FAILED
    # not the closing step: not checked
    assert run(crit, records=[rec("b", {"body": "Hello.", "is_closing": False})], profile=prof).passed
    assert run(crit, records=[body("Hello.", closing)], profile={"language": "tr"}).status == NOT_CHECKED


def test_every_criterion_in_the_library_is_tested():
    # Runs last in this file (pytest keeps definition order): every Criterion
    # subclass must have been exercised by a test above.
    library = {name for name, obj in vars(criteria).items()
               if isinstance(obj, type) and issubclass(obj, Criterion) and obj is not Criterion}
    assert library - TESTED == set()
    for name in library:
        assert getattr(criteria, name).description, f"{name} has no description"
