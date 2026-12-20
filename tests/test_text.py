"""marketing.core.text: language, Arabic-aware name matching, domains, slugs."""

import pytest

from marketing.core.text import (
    CHECKABLE_LANGUAGES,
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
    assert matches_language("Kaffet är färskt och gott.", "sv") is None  # Swedish: no list for it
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


# --- language detection by stop words ------------------------------------------------

SENTENCES: dict[str, list[str]] = {
    "en": [
        "Great match: they sell specialty coffee wholesale across Cairo.",
        "Why this business fits: it roasts its own beans and supplies small cafes.",
        "Hi Sara, I saw that you opened a second shop in Giza last month.",
        "We help local roasters reach new customers without hiring a sales team.",
        "Their website shows a wholesale page, so they likely buy in volume.",
        "If this is not relevant to you, just let me know and I will stop writing.",
        "The owner posts every week, which suggests an active and engaged brand.",
        "It would be great to show you how other shops grew their orders.",
        "Reply STOP if you do not want to hear from us again.",
        "Our free guide explains what to ask before you choose a supplier.",
    ],
    "de": [
        "Gute Passung: Das Unternehmen röstet selbst und beliefert kleine Cafés.",
        "Warum dieses Geschäft passt: Es verkauft Spezialitätenkaffee an Gastronomen.",
        "Hallo Frau Weber, ich habe gesehen, dass Sie eine zweite Filiale eröffnet haben.",
        "Wir helfen Röstereien dabei, neue Kunden zu gewinnen.",
        "Auf der Website gibt es eine Seite für Großhändler und Preise.",
        "Wenn Sie keine weiteren Nachrichten erhalten möchten, antworten Sie einfach mit Stop.",
        "Der Inhaber veröffentlicht jede Woche neue Beiträge und ist sehr aktiv.",
        "Es wäre schön, Ihnen zu zeigen, wie andere Geschäfte ihre Bestellungen steigern.",
        "Das ist nicht das, was wir uns vorgestellt haben, aber es ist ein guter Anfang.",
        "Unser kostenloser Leitfaden erklärt, worauf Sie bei der Wahl eines Lieferanten achten sollten.",
    ],
    "fr": [
        "Bonne correspondance : ils vendent du café de spécialité aux restaurants.",
        "Pourquoi cette entreprise convient : elle torréfie elle-même et fournit des cafés.",
        "Bonjour Sara, j'ai vu que vous avez ouvert une deuxième boutique le mois dernier.",
        "Nous aidons les torréfacteurs à trouver de nouveaux clients sans équipe commerciale.",
        "Leur site propose une page pour les professionnels, avec des tarifs de gros.",
        "Si ce message ne vous concerne pas, répondez simplement et je ne vous écrirai plus.",
        "Le propriétaire publie chaque semaine, ce qui montre une marque très active.",
        "Ce serait un plaisir de vous montrer comment d'autres boutiques ont augmenté leurs commandes.",
        "Il y a une offre pour les cafés qui cherchent un fournisseur fiable.",
        "Notre guide gratuit explique ce qu'il faut demander avant de choisir un fournisseur.",
    ],
    "es": [
        "Buena opción: venden café de especialidad al por mayor en toda la ciudad.",
        "Por qué encaja este negocio: tuesta sus propios granos y abastece a cafeterías.",
        "Hola Sara, vi que abrieron una segunda tienda el mes pasado en Madrid.",
        "Ayudamos a los tostadores a encontrar nuevos clientes sin un equipo de ventas.",
        "Su sitio web tiene una página para mayoristas, así que compran en volumen.",
        "Si no te interesa, responde y no volveré a escribirte.",
        "El dueño publica cada semana, lo que indica una marca muy activa.",
        "Sería un placer mostrarte cómo otras tiendas han aumentado sus pedidos.",
        "Tenemos una guía gratuita que explica qué preguntar antes de elegir un proveedor.",
        "No quiero molestarte, pero creo que esto puede ayudar a tu negocio.",
    ],
    "pt": [
        "Boa opção: eles vendem café especial por atacado em toda a cidade.",
        "Por que este negócio combina: torra os próprios grãos e abastece cafeterias.",
        "Olá Sara, vi que vocês abriram uma segunda loja no mês passado em Lisboa.",
        "Ajudamos torrefadores a encontrar novos clientes sem uma equipa de vendas.",
        "O site deles tem uma página para revendedores, então compram em volume.",
        "Se não for do seu interesse, é só responder e não escreverei mais.",
        "O dono publica toda semana, o que mostra uma marca muito ativa.",
        "Seria um prazer mostrar como outras lojas aumentaram os seus pedidos.",
        "Temos um guia gratuito que explica o que perguntar antes de escolher um fornecedor.",
        "Não quero incomodar você, mas acho que isso pode ajudar o seu negócio.",
    ],
    "it": [
        "Ottima scelta: vendono caffè di specialità all'ingrosso in tutta la città.",
        "Perché questa attività è adatta: tosta i propri chicchi e rifornisce i bar.",
        "Ciao Sara, ho visto che avete aperto un secondo negozio il mese scorso a Milano.",
        "Aiutiamo i torrefattori a trovare nuovi clienti senza un team di vendita.",
        "Il loro sito ha una pagina per i rivenditori, quindi comprano in grandi quantità.",
        "Se non ti interessa, rispondi pure e non ti scriverò più.",
        "Il titolare pubblica ogni settimana, il che indica un marchio molto attivo.",
        "Sarebbe un piacere mostrarti come altri negozi hanno aumentato gli ordini.",
        "Abbiamo una guida gratuita che spiega cosa chiedere prima di scegliere un fornitore.",
        "Non voglio disturbarti, ma penso che questo possa aiutare la tua attività.",
    ],
    "nl": [
        "Goede match: ze verkopen speciaalkoffie in het groot in de hele stad.",
        "Waarom dit bedrijf past: het rooster zelf en levert aan kleine cafés.",
        "Hallo Sara, ik zag dat jullie vorige maand een tweede winkel hebben geopend.",
        "Wij helpen branders om nieuwe klanten te vinden zonder verkoopteam.",
        "Op hun website staat een pagina voor groothandelaren, dus ze kopen veel in.",
        "Als dit niet voor jou is, antwoord dan gewoon en ik schrijf je niet meer.",
        "De eigenaar plaatst elke week iets nieuws, wat op een actief merk wijst.",
        "Het zou leuk zijn om je te laten zien hoe andere winkels hun bestellingen verhoogden.",
        "We hebben een gratis gids die uitlegt wat je moet vragen voor je een leverancier kiest.",
        "Ik wil je niet storen, maar ik denk dat dit je bedrijf kan helpen.",
    ],
    "tr": [
        "Güzel eşleşme: toptan özel kahve satıyorlar ve şehirdeki kafelere veriyorlar.",
        "Bu işletme neden uygun: kendi çekirdeklerini kavuruyor ve küçük kafelere satıyor.",
        "Merhaba Ayşe, geçen ay ikinci bir şube açtığınızı gördüm.",
        "Kavurucuların satış ekibi olmadan yeni müşteri bulmasına yardım ediyoruz.",
        "Web sitelerinde toptan satış için bir sayfa var, bu yüzden çok alım yapıyorlar.",
        "İlginizi çekmiyorsa yanıt verin, size bir daha yazmayacağım.",
        "Sahibi her hafta paylaşım yapıyor, bu da çok aktif bir marka olduğunu gösteriyor.",
        "Diğer dükkanların siparişlerini nasıl artırdığını size göstermek isterim.",
        "Bir tedarikçi seçmeden önce ne soracağınızı anlatan ücretsiz bir rehberimiz var.",
        "Sizi rahatsız etmek istemem ama bunun işinize yardımcı olacağını düşünüyorum.",
    ],
    "ar": [
        "مرحبا، نحن نقدم قهوة مختصة للمقاهي في القاهرة.",
        "لماذا يناسبنا هذا النشاط: يحمص حبوبه بنفسه ويورد للمقاهي الصغيرة.",
        "إذا لم ترغب في استلام رسائلنا، رد بكلمة توقف.",
    ],
}

SENTENCE_CASES = [(text, lang) for lang, texts in SENTENCES.items() for text in texts]


@pytest.mark.parametrize(("text", "lang"), SENTENCE_CASES)
def test_each_language_is_detected(text, lang):
    assert detect_language(text) == lang
    assert matches_language(text, lang) is True
    for other in CHECKABLE_LANGUAGES - {lang}:
        assert matches_language(text, other) is False, other


def test_every_language_has_at_least_eight_sentences_and_is_checkable():
    for lang, texts in SENTENCES.items():
        assert lang in CHECKABLE_LANGUAGES
        assert lang == "ar" or len(texts) >= 8
    assert {"ar", "en", "de", "fr", "es", "pt", "it", "nl", "tr"} == CHECKABLE_LANGUAGES


CONFUSABLE_PAIRS = [
    ("en", "de", "This is the best offer for your shop and we are happy to help.",
     "Das ist das beste Angebot für Ihr Geschäft und wir helfen gerne."),
    ("en", "fr", "We are looking for a supplier with a fair price.",
     "Nous cherchons un fournisseur avec un prix juste pour la ville."),
    ("fr", "es", "Nous avons une offre pour les cafés qui cherchent un fournisseur.",
     "Tenemos una oferta para los cafés que buscan un proveedor."),
    ("es", "pt", "Tenemos una oferta muy buena para los negocios que quieren crecer.",
     "Temos uma oferta muito boa para os negócios que querem crescer."),
    ("es", "it", "Queremos ayudarte con tu tienda y con los pedidos de la semana.",
     "Vogliamo aiutarti con il tuo negozio e con gli ordini della settimana."),
    ("pt", "it", "Vocês também podem usar essa oferta para os pedidos do mês.",
     "Anche voi potete usare questa offerta per gli ordini del mese."),
    ("nl", "de", "Wij willen jullie helpen met de bestellingen van deze week.",
     "Wir möchten Ihnen mit den Bestellungen dieser Woche helfen."),
    ("nl", "en", "Het is een goede zaak voor de winkel en we zijn blij.",
     "It is a good deal for the shop and we are glad about it."),
]


@pytest.mark.parametrize(("a", "b", "text_a", "text_b"), CONFUSABLE_PAIRS)
def test_confusable_pairs_are_kept_apart(a, b, text_a, text_b):
    assert detect_language(text_a) == a
    assert detect_language(text_b) == b
    assert matches_language(text_a, b) is False
    assert matches_language(text_b, a) is False


@pytest.mark.parametrize("text", [
    "Acme Coffee Roasters",
    "Café Müller GmbH",
    "Bar Il Gelato",
    "https://acme-coffee.example.com/en/menu",
    "info@acme-coffee.example.com",
    "0123456789",
    "+20 10 1234 5678",
    "☕️🔥👍",
    "",
    "   ",
    "Die",
    "On",
    "Kahve taze.",
])
def test_no_evidence_is_undecided(text):
    assert detect_language(text) is None
    for lang in ("en", "de", "fr", "es", "pt", "it", "nl", "tr"):
        assert matches_language(text, lang) is None


def test_a_real_tie_is_undecided():
    # One English and one German function word, nothing else.
    assert detect_language("The Kaffee und") is None
    assert matches_language("The Kaffee und", "en") is None


def test_shared_words_do_not_decide_alone():
    # "in", "an", "die", "est", "no" belong to several lists.
    for text in ("in", "in an", "de la", "no", "Die Firma"):
        assert detect_language(text) is None


def test_mixed_text_is_decided_by_the_sentence():
    assert matches_language("We are happy to work with Müller Kaffeerösterei GmbH in Berlin.", "en") is True
    assert matches_language("We are happy to work with Müller Kaffeerösterei GmbH in Berlin.", "de") is False
    german = "Wir freuen uns über die Zusammenarbeit mit Acme Coffee Roasters Ltd."
    assert matches_language(german, "de") is True
    french = "Nous sommes heureux de travailler avec The Coffee House de Londres."
    assert matches_language(french, "fr") is True
    assert matches_language(french, "en") is False


def test_text_with_elisions_and_contractions():
    assert detect_language("C'est l'entreprise qu'il cherchait, n'est-ce pas ?") == "fr"
    assert detect_language("It's what we're after, and they don't mind.") == "en"
    assert detect_language("L'azienda è quella che cercavamo, dell'ingrosso.") == "it"
    assert detect_language("Caf\u00e9 und Brot ist nicht das, was wir wollen.") == "de"


def test_turkish_capital_dotted_i():
    assert detect_language("İLGİNİZİ ÇEKMİYORSA YANIT VERİN, BİZ ÇOK MEMNUNUZ.") == "tr"


def test_language_names_for_new_languages():
    assert language_code("Español") == "es"
    assert language_code("Italiano") == "it"
    assert language_code("Português") == "pt"
    assert language_code("Nederlands") == "nl"
    assert language_code("Türkçe") == "tr"
    assert language_code("pt-BR") == "pt"


PERSIAN = "این یک پیام برای شما است و ما از همکاری با شما خوشحال می‌شویم."
URDU = "یہ آپ کے لیے ایک پیغام ہے اور ہمیں آپ کے ساتھ کام کر کے خوشی ہوگی۔"


def test_persian_and_urdu_are_not_accepted_as_arabic():
    for text in (PERSIAN, URDU):
        assert is_arabic(text) is False
        assert matches_language(text, "ar") is False
        assert matches_language(text, "en") is False
        assert detect_language(text) is None


def test_one_persian_letter_in_an_arabic_text_does_not_flip_it():
    arabic_with_persian_name = "مرحبا بكم في مقهى گلنار، نقدم لكم أفضل أنواع القهوة المختصة في القاهرة."
    assert is_arabic(arabic_with_persian_name) is True
    assert matches_language(arabic_with_persian_name, "ar") is True
    # Short text, one such letter: still Arabic.
    assert is_arabic("أهلا بك يا گلنار") is True
    # Latin brand next to Arabic stays Arabic (the original rule).
    assert is_arabic("مرحبا بكم Acme Coffee") is True
