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

# Stop words per language: very common function words (articles, pronouns,
# prepositions, conjunctions, auxiliaries, common adverbs). Content words are
# left out on purpose, so a business name or a product never decides a language.
# Words several lists share ("in", "on", "die", "est", "no") are kept in every
# list they belong to: the scoring below halves, thirds, ... their weight, so
# a shared word alone cannot decide. Elided forms are written with the
# apostrophe ("l'", "qu'", "dell'"); contractions whole ("don't").
_STOPWORD_TEXT: dict[str, str] = {
    "en": """the a an and or but of to in on at by for with from as is are was were be been am it its
        this that these those i you he she we they me him her us them my your his our their not no
        do does did have has had will would can could should may might must what which who when where
        why how if then than so such there here about into over after before between through also
        very just more most some any all each other only same too up out again because while during
        under until without within across don't it's isn't we're they're you're i'm can't won't that's
        there's i'll we'll you'll let's both every few still now""",
    "de": """der die das den dem des ein eine einen einem einer eines und oder aber nicht kein keine
        ist sind war waren sein wird werden wurde wurden hat haben hatte kann können muss müssen soll
        will wollen ich du er sie es wir ihr mich mir dich dir ihn ihm uns euch ihnen mein meine dein
        unser unsere ihre in im an auf aus bei mit nach von vom zu zum zur für über unter um durch
        gegen ohne bis seit als wie wenn dass weil ob auch noch nur schon sehr mehr hier dort da so
        dann doch immer wieder alle diese dieser dieses jetzt heute""",
    "fr": """le la les l' un une des du de d' et ou mais donc car ni que qu' qui quoi dont où ce cet cette
        ces c' c'est ceci mon ma mes ton ta tes son sa ses notre nos votre vos leur leurs je j' tu il
        elle on nous vous ils elles me m' te t' se s' lui y en ne n' pas plus jamais rien très bien
        aussi encore déjà toujours tout tous toute toutes comme comment pourquoi quand si alors puis
        avec sans pour par sur sous dans chez vers entre depuis pendant avant après est sont était
        étaient être suis es sommes êtes a ont avoir ai avons avez peut peuvent faire ici là cela ça
        mieux""",
    "es": """el la los las un una unos unas lo al del de y e o u pero sino que quien quienes cuyo cual
        cuales cuando donde como porque si no ni ya muy más menos también tampoco aquí allí ahí ahora
        siempre nunca todo todos toda todas otro otros mismo cada este esta esto estos estas ese esa
        eso esos esas aquel mi mis tu tus su sus nuestro nuestra nuestros nuestras yo tú él ella usted
        ustedes nosotros nosotras vosotros ellos ellas me te se nos os le les en a con sin por para
        sobre entre hasta desde hacia durante contra según es son soy eres somos está están estoy
        estamos era eran fue fueron ser estar ha han he hemos hay había tiene tienen tengo tenemos tener
        puede pueden podemos queremos quiero hacer hace bien así solo sólo mucho muchos mucha muchas
        poco tan tanto antes después qué quién cómo cuándo dónde cuál""",
    "pt": """o a os as um uma uns umas ao aos à às do da dos das no na nos nas num numa de em e ou mas que
        quem qual quais cujo quando onde como porque porquê se não nem já muito muitos muita muitas
        mais menos também aqui ali lá agora sempre nunca tudo todo todos toda todas outro outros outra
        mesmo próprio própria próprios próprias cada este esta isto estes estas esse essa isso esses essas
        aquele meu minha meus minhas
        teu tua seu sua seus suas nosso nossa nossos nossas eu tu ele ela você vocês nós eles elas me
        te lhe lhes com sem por para pra sobre entre até desde durante contra segundo é são sou és
        somos está estão estou estamos era eram foi foram ser estar há houve tem têm tenho ter pode
        podem fazer faz bem assim só pouco tão tanto após ainda depois antes""",
    "it": """il lo la i gli le l' un uno una un' di del dello della dei degli delle dell' a al allo alla
        ai agli alle all' da dal dallo dalla dai dagli dalle in nel nello nella nei negli nelle nell'
        con su sul sullo sulla sui per tra fra e ed o ma però anche né che chi cui quale quali quando
        dove come perché se non più meno molto molti molta molte poco tanto già ancora sempre mai solo
        soltanto qui qua lì là ora adesso oggi tutto tutti tutta tutte altro altri altra stesso ogni
        questo questa questi queste quello quella mio mia miei mie tuo tua suo sua suoi sue nostro
        nostra nostri nostre vostro vostra loro io tu lui lei noi voi essi mi ti si ci vi ne è sono
        sei siamo siete era erano fu essere ho hai ha abbiamo avete hanno avere c'è può possono fare
        fa bene così dopo prima senza sopra sotto verso dentro fuori quindi dunque mentre perciò
        oppure d' c'""",
    "nl": """de het een en of maar want dat die dit deze wat wie welke waar wanneer hoe waarom als dan
        omdat terwijl toen zodat ook nog wel niet geen nooit altijd nu hier daar er zo zeer heel veel
        meer minder weinig te erg ik jij je u hij zij ze wij we jullie hen hun mij me jou hem haar ons
        onze mijn jouw zijn uw van in op aan bij met naar voor uit over onder door tussen tot tegen
        zonder na om sinds is ben bent was waren wordt worden werd werden heeft hebben had hadden kan
        kunnen moet moeten zal zullen wil willen mag mogen doen gaan""",
    "tr": """ve veya ama fakat ancak çünkü cunku ki ile için icin gibi kadar daha çok cok az bir bu şu o
        bunu şunu onu bunlar şunlar onlar ben sen biz siz beni seni bizi sizi benim senin bizim sizin
        onun onların bana sana ona bize size onlara ne nasıl neden niçin nerede nereye kim kime hangi
        kaç mi mı mu mü değil degil yok var evet hayır da de hem hiç her tüm bütün bazı başka diğer
        aynı sadece yalnızca bile artık hâlâ şimdi sonra önce bugün yarın dün burada orada üzerinde
        uzerinde altında içinde arasında hakkında hakkinda tarafından göre rağmen karşı olarak olan
        oldu olur olmak olacak olduğu etmek yapmak ise eğer belki zaten yine tekrar hemen gerek lazım
        olmadan ediyor ediyoruz yapıyor yapıyoruz kendi bunun şunun buna buraya oraya böyle şöyle öyle""",
}
STOPWORDS: dict[str, frozenset[str]] = {
    lang: frozenset(words.split()) for lang, words in _STOPWORD_TEXT.items()
}

# word -> {language: weight}. A word that is in k lists weighs 1/k in each of
# them, so a word that two languages share counts half for both and cannot
# decide between them; a word only one language has counts in full.
_WORD_WEIGHTS: dict[str, dict[str, float]] = {}
for _lang, _words in STOPWORDS.items():
    for _word in _words:
        _WORD_WEIGHTS.setdefault(_word, {})[_lang] = 0.0
for _word, _langs in _WORD_WEIGHTS.items():
    for _lang in _langs:
        _langs[_lang] = 1 / len(_langs)

# A word (letters in any script, so "café" and "ağır" stay whole), optionally with
# one apostrophe part ("l'entreprise", "don't").
_LATIN_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")

# Deciding needs at least one word's worth of evidence and a lead of half a word
# over the runner-up; anything closer is a tie, and a tie is "cannot decide".
_MIN_SCORE = 1.0
_MIN_LEAD = 0.5

# Letters the Arabic script uses for Persian and Urdu and Arabic does not:
# pe, che, zhe, gaf, keheh, Farsi yeh, yeh barree, noon ghunna, tteh, ddal, rreh,
# heh goal, heh doachashmee. A Persian or Urdu text is full of them; an Arabic
# text has one at most, in a loan name.
_PERSO_URDU_LETTER = frozenset("پچژگکیےںٹڈڑہھ")
# Share of the Arabic-script letters, and the least number of them, that make
# a text Persian or Urdu and not Arabic. One letter in a name must not flip
# an Arabic text; a Persian sentence has them in about every eighth letter.
_PERSO_URDU_SHARE = 0.10
_PERSO_URDU_MIN = 2

# Languages this module can check. Any other code is "cannot check", never a guess.
CHECKABLE_LANGUAGES: frozenset[str] = frozenset({"ar", *STOPWORDS})

# A profile may hold a language name instead of a code; these are understood.
_LANGUAGE_NAMES = {
    "arabic": "ar", "العربية": "ar", "عربي": "ar",
    "english": "en", "french": "fr", "français": "fr", "francais": "fr",
    "german": "de", "deutsch": "de",
    "spanish": "es", "español": "es", "espanol": "es", "castellano": "es",
    "italian": "it", "italiano": "it",
    "portuguese": "pt", "português": "pt", "portugues": "pt",
    "dutch": "nl", "nederlands": "nl",
    "turkish": "tr", "türkçe": "tr", "turkce": "tr",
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


def _perso_urdu_share(text: str) -> tuple[int, float]:
    """(count, share) of Persian / Urdu letters among the Arabic-script letters of `text`."""
    text = _LATIN_NOISE.sub(" ", text)
    arabic = [c for c in text if _ARABIC_LETTER.match(c)]
    if not arabic:
        return 0, 0.0
    count = sum(1 for c in arabic if c in _PERSO_URDU_LETTER)
    return count, count / len(arabic)


def is_arabic(text: str) -> bool:
    """True when the text is written in Arabic, not only in the Arabic script.

    The threshold is the one tests/checks.py uses (Arabic letters more than half
    the Latin ones, i.e. more than a third of all letters), so an Arabic
    sentence with a Latin brand name, a URL or digits still counts as Arabic.
    Persian and Urdu share the script and would pass that test, so a text whose
    Arabic-script letters are at least a tenth Persian / Urdu letters (and at
    least two of them) is not Arabic. A share, not a single letter: an Arabic
    text with a Persian loan name keeps its verdict.
    """
    if arabic_share(text) <= 1 / 3:
        return False
    count, share = _perso_urdu_share(text)
    return not (count >= _PERSO_URDU_MIN and share >= _PERSO_URDU_SHARE)


def _scores(text: str) -> dict[str, float]:
    """Stop-word score per language: the summed weight of the words of `text` found in its list."""
    text = unicodedata.normalize("NFC", _LATIN_NOISE.sub(" ", text))
    # "İ".lower() is "i" + a combining dot, which would split the word.
    text = text.lower().replace("i\u0307", "i").replace("\u2019", "'")
    scores = dict.fromkeys(STOPWORDS, 0.0)
    for word in _LATIN_WORD.findall(text):
        parts = [word]
        if "'" in word and word not in _WORD_WEIGHTS:
            # Elision: "l'entreprise" is "l'" + "entreprise", "qu'il" is "qu'" + "il".
            head, _, tail = word.partition("'")
            parts = [head + "'", tail]
        for part in parts:
            for lang, weight in _WORD_WEIGHTS.get(part, {}).items():
                scores[lang] += weight
    return scores


def stopword_language(text: str) -> str | None:
    """The language whose stop words `text` hits, or None when it cannot tell.

    Decision rule: every stop word found adds 1 / k to each of the k languages
    that list it (a word only one language has counts 1, "in" or "est" counts
    a fraction), so shared words cannot decide alone. The best language wins
    when its score is at least 1 (one distinctive word's worth of evidence) and
    leads the runner-up by at least 0.5. Less evidence (a brand name, a URL,
    numbers) or a closer race (a real tie, or a mixed text) gives None; that is
    never a pass, and never a guess.
    """
    scores = _scores(text)
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    (best_lang, best), (_, second) = ranked[0], ranked[1]
    if best < _MIN_SCORE or best - second < _MIN_LEAD:
        return None
    return best_lang


def detect_language(text: str) -> str | None:
    """'ar' by script, else the stop-word language (see stopword_language); None when it cannot tell."""
    if is_arabic(text):
        return "ar"
    return stopword_language(text)


def matches_language(text: str, code: str) -> bool | None:
    """Is `text` written in the language `code`?

    True or False when it can tell. None when it cannot: a language this module
    has no method for (anything outside CHECKABLE_LANGUAGES), a text with no
    letters, or a Latin text with too little stop-word evidence (see
    stopword_language). None is never a pass.
    """
    lang = language_code(code)
    if lang not in CHECKABLE_LANGUAGES:
        return None
    if not any(c.isalpha() for c in _LATIN_NOISE.sub(" ", text)):
        return None
    if lang == "ar":
        return is_arabic(text)
    # Mostly Arabic script (Arabic, Persian, Urdu): not any of the Latin languages.
    if arabic_share(text) > 1 / 3:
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
