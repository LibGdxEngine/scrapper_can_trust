"""Client intake: the questions that make the agents work for any industry.

The answers are saved as the client's /brand.md. The content agent copies it
into its prompts; the research lead reads it before asking the user anything.
Headings match marketing/brand_template.md, plus Market, Competitors and Goals.

    python run.py --intake --client acme
"""

from dataclasses import dataclass
from typing import Callable

Answers = dict[str, str]


NO_ANSWERS = ("", "no", "n", "none")


@dataclass(frozen=True)
class When:
    """Ask a question only if the answer to `key` mentions one of `words`, or,
    with no words, if it was answered with anything but "no". Plain data, so
    the web form can apply the same rule in the browser."""
    key: str
    words: tuple[str, ...] = ()

    def __call__(self, answers: Answers) -> bool:
        answer = answers.get(self.key, "").strip().lower()
        if self.words:
            return any(w in answer for w in self.words)
        return answer not in NO_ANSWERS


def _has(key: str, *words: str) -> When:
    return When(key, words)


def _not_no(key: str) -> When:
    return When(key)


@dataclass(frozen=True)
class Question:
    key: str
    section: str  # the brand.md heading it goes under
    label: str    # the short label written in brand.md
    text: str     # what the user is asked
    example: str = ""
    required: bool = False
    when: When | None = None  # asked only if this is true

    def applies(self, answers: Answers) -> bool:
        return self.when is None or self.when(answers)


QUESTIONS: tuple[Question, ...] = (
    # --- the business -------------------------------------------------------
    # Optional here so a saved intake never fails on it; the business profile
    # (core/profile.py) lists it as missing, and a goal run refuses without it.
    Question("business_name", "Business and offer", "Business name",
             "What is the name of your business, as customers see it?",
             "Bayt Al Lugha / بيت اللغة"),
    Question("offer", "Business and offer", "What we sell",
             "What do you sell? Product or service, physical or digital.",
             "online Arabic tutoring for kids, 1:1 video lessons", required=True),
    Question("price", "Business and offer", "Price and payment",
             "Price or price range, and how customers pay.",
             "EGP 1,200/month, card or Vodafone Cash", required=True),
    Question("model", "Business and offer", "Business model",
             "Business model: B2C, B2B, marketplace, subscription, local service, other?",
             "B2C subscription", required=True),
    Question("difference", "Business and offer", "What makes us different",
             "What makes you different from the alternatives?",
             "native teachers, free trial lesson"),
    Question("stage", "Business and offer", "Stage",
             "Stage: idea, just launched, or growing (with rough numbers if you have them)?",
             "launched 6 months ago, 40 paying families"),
    # --- market ---------------------------------------------------------------
    Question("country", "Market", "Country or region",
             "Which country or region do you sell in (or 'global')?", "Egypt and Saudi Arabia",
             required=True),
    Question("city", "Market", "City or area",
             "Which city or area do you serve, and your opening hours?", "Nasr City, 10am-10pm",
             when=_has("model", "local", "store", "shop", "clinic", "restaurant")),
    Question("languages", "Market", "Languages customers use",
             "Which languages or dialects do your customers use when they search and buy?",
             "Egyptian Arabic, often mixed with English", required=True),
    Question("output_language", "Market", "Language to write in",
             "Which language should your marketing be written in (and the dialect, if it matters)?",
             "Egyptian Arabic"),
    Question("regulated", "Market", "Regulated field",
             "Is your field regulated (health, finance, food, legal, children, alcohol...)? "
             "Say which, or 'no'.", "children's education"),
    Question("rules", "Market", "Rules on claims and ads",
             "What rules apply to what you may claim or advertise?",
             "no guaranteed results; parental consent for under-13s",
             when=_not_no("regulated")),
    # --- customers ------------------------------------------------------------
    Question("buyers", "Audience", "Who buys",
             "Who buys? Describe the typical customer.", "mothers 28-45 in big cities",
             required=True),
    Question("decider", "Audience", "Who decides and who pays",
             "In a company, who uses it, who decides, and who signs off on the budget?",
             "HR manager uses it, the CFO approves",
             when=_has("model", "b2b", "business", "company", "saas")),
    Question("cycle", "Audience", "Sales cycle",
             "How long does a deal usually take, from first contact to payment?",
             "4-8 weeks", when=_has("model", "b2b", "business", "company", "saas")),
    Question("problems", "Audience", "Their problems and needs",
             "What problem does it solve for them? What do they want?",
             "kids losing their Arabic abroad"),
    Question("objections", "Audience", "What holds them back",
             "What objections or questions stop people from buying?",
             "price, screen time, 'will my child sit for an hour?'"),
    Question("where", "Audience", "Where they spend time",
             "Where do they spend time online, and how do they look for options today?",
             "Facebook mom groups, Instagram, Google"),
    # --- competitors ----------------------------------------------------------
    Question("competitors", "Competitors", "Known competitors",
             "Name 3-5 competitors you know, with their websites or pages.",
             "Noon Academy (noonacademy.com), local tutors on Facebook"),
    Question("lose_to", "Competitors", "Who we lose customers to, and why",
             "Who do you lose customers to, and why?", "free YouTube channels: no cost"),
    # --- goals ----------------------------------------------------------------
    Question("goal", "Goals", "Main goal",
             "What is your main goal right now, and how will you measure success?",
             "50 new subscribers a month; leads from WhatsApp", required=True),
    Question("budget", "Goals", "Budget and timeframe",
             "Marketing budget range and timeframe?", "USD 500/month for 3 months"),
    Question("outputs", "Goals", "What we want from the agents",
             "What do you want: market research, content, or both? For content, which "
             "channels and formats?", "research first, then Instagram posts and a landing page",
             required=True),
    # --- brand (the sections of marketing/brand_template.md) ------------------
    Question("voice", "Voice and tone", "Voice",
             "How should you sound? Three or four adjectives, and an example sentence if you "
             "have one.", "warm, simple, encouraging"),
    Question("visual", "Visual style", "Colours and visual style",
             "Your brand colours (names or hex codes) and the look you want for images, in a few "
             "words.", "navy, gold, #F5F0E6, warm photos of real families"),
    Question("use", "Words to use", "Words to use",
             "Words, phrases and spellings you want to see.", "'lesson', not 'class'"),
    Question("avoid", "Words to avoid", "Words to avoid",
             "Words and phrases that must not appear.", "'cheap', 'guaranteed'"),
    Question("proof", "Proof we can cite (real numbers, testimonials, awards)", "Proof",
             "Real, checkable proof (numbers, testimonials, awards) with its source, or "
             "'none yet'.", "4.9 stars from 120 Google reviews"),
    Question("links", "Channels and links", "Links",
             "Your website, shop and social profile links.",
             "example.com, instagram.com/example"),
    Question("never", "Must never say or promise", "Never",
             "Claims, promises or topics that are off limits, legally or for the brand. "
             "Write 'none' if there are none.", "never promise fluency in a fixed time",
             required=True),
)

SECTIONS = tuple(dict.fromkeys(q.section for q in QUESTIONS))  # in order, no repeats


def ask_all(ask: Callable[[Question], str]) -> Answers:
    """Ask every question that applies, in order. Required ones are asked until answered.

    ask: function (question) -> the user's answer.
    """
    answers: Answers = {}
    for q in QUESTIONS:
        if not q.applies(answers):
            continue
        answer = ask(q).strip()
        while q.required and not answer:
            answer = ask(q).strip()
        if answer:
            answers[q.key] = answer
    return answers


def brand_markdown(answers: Answers, client: str) -> str:
    """The intake answers as the client's brand.md."""
    lines = [f"# Brand profile: {client}", "",
             "From the client intake (python run.py --intake). Edit freely; the agents mark "
             "what is missing.", ""]
    for section in SECTIONS:
        lines += [f"## {section}"]
        filled = [q for q in QUESTIONS if q.section == section and answers.get(q.key)]
        lines += ([f"- {q.label}: {answers[q.key]}" for q in filled] if filled
                  else ["(not given yet)"])
        lines += [""]
    return "\n".join(lines)


def ask_in_terminal(q: Question) -> str:
    mark = " (required)" if q.required else " (Enter to skip)"
    print(f"\n[{q.section}] {q.text}{mark}")
    if q.example:
        print(f"  e.g. {q.example}")
    return input("> ")
