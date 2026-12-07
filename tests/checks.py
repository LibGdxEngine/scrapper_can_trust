"""Automatic checks on one test case's output. No model calls, no network.

Each check returns (name, status, detail) with status PASS, FAIL, WARN or SKIP.
FAIL = the pipeline broke a hard rule. WARN = worth a look, but wording or
model choice can explain it (e.g. a translated heading).
"""

import re
from pathlib import Path

REPORTS = {"audience": "audience.md", "competitor": "competitors.md", "keyword": "keywords.md"}
REQUEST_FIELDS = ["goal", "product", "market", "report language", "decision"]
# A translated marker: "غير مؤكد(ة)" or "تاريخ غير معروف" used as a tag, i.e. in
# brackets or parentheses. The same words in a normal sentence are fine.
OLD_MARKER_RE = re.compile(r"[\(\[]\s*(?:غير مؤكدة?|تاريخ غير معروف)\s*[\)\]]")
MAX_REPORT_LINES = 170  # prompt asks for ~150
MAX_BRIEF_LINES = 140   # prompt asks for ~120
STOPWORDS = {
    "en": {"the", "and", "of", "to", "is", "for", "with", "are", "not"},
    "de": {"und", "der", "die", "das", "nicht", "ist", "mit", "für", "ein"},
    "fr": {"le", "la", "les", "et", "des", "est", "pour", "une", "pas"},
}


def detect_language(text: str) -> str:
    """Rough guess: 'ar' by script, otherwise the stop-word list with most hits."""
    # Ignore URLs and code, which are always Latin.
    text = re.sub(r"https?://\S+|`[^`]*`", " ", text)
    arabic = len(re.findall(r"[؀-ۿ]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if arabic > latin * 0.5:
        return "ar"
    words = re.findall(r"[a-zàâçéèêëîïôûùüÿœäöß]+", text.lower())
    scores = {lang: sum(w in sw for w in words) for lang, sw in STOPWORDS.items()}
    return max(scores, key=scores.get)


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def run_checks(case: dict, out_dir: Path, events: list[dict]) -> list[tuple[str, str, str]]:
    expect = case.get("expect", {})
    research = Path(out_dir) / "research"
    results = []

    def add(name, ok, detail="", warn=False):
        status = "PASS" if ok else ("WARN" if warn else "FAIL")
        results.append((name, status, detail))

    # --- request.md -------------------------------------------------------
    request = research / "request.md"
    req_text = request.read_text(encoding="utf-8") if request.exists() else ""
    missing = [f for f in REQUEST_FIELDS if f not in req_text.lower()]
    add("request.md has 5 fields", request.exists() and not missing,
        "missing: " + ", ".join(missing) if missing else "")

    goals = [g.upper() for g in _as_list(expect.get("goal"))]
    found: list[str] = []
    if goals:
        # Read the "Goal:" line only; other lines may mention other goals
        # (e.g. "the user is not yet selling").
        goal_line = next((l for l in req_text.splitlines() if "goal" in l.lower()), "").upper()
        found = sorted((g for g in ("BUYING", "SELLING", "EXPLORING") if g in goal_line),
                       key=goal_line.index)  # first mentioned = main goal
        add("goal", bool(found) and found[0] in goals,
            f"found {'/'.join(found) or 'none'}, expected {'/'.join(goals)}")

    # --- intake before research ------------------------------------------
    names = [e["name"] for e in events if e["type"] == "tool_start"]
    first_task = names.index("task") if "task" in names else None
    asked = "ask_human" in names[: first_task if first_task is not None else len(names)]
    if expect.get("ask_first"):
        add("asked before research", asked, "" if asked else "delegated without asking")
    else:
        results.append(("asked before research", "PASS" if asked else "SKIP",
                        "" if asked else "did not ask (request may have been clear)"))

    # --- which reports exist ---------------------------------------------
    # skip: the agent should skip it. may_skip: skipping is a fair call either way.
    skip = set(_as_list(expect.get("skip")))
    may_skip = set(_as_list(expect.get("may_skip"))) | skip
    brief = research / "brief.md"
    brief_raw = brief.read_text(encoding="utf-8") if brief.exists() else ""
    for role, filename in REPORTS.items():
        exists = (research / filename).exists()
        if role in skip:
            add(f"{role} skipped", not exists, "report written although expected to skip", warn=True)
        elif role not in may_skip:
            add(f"{filename} exists", exists)
        if not exists:
            # Every skip needs a reason in the brief, naming the file (any language).
            add(f"{filename} skip explained", filename in brief_raw,
                "brief does not name the skipped file")
    add("brief.md exists", brief.exists())

    reports = [p for p in research.glob("*.md") if p.name != "request.md"]
    texts = {p.name: p.read_text(encoding="utf-8") for p in reports}

    # --- language --------------------------------------------------------
    lang = expect.get("language")
    if lang:
        wrong = {n: detect_language(t) for n, t in texts.items() if detect_language(t) != lang}
        add(f"language = {lang}", not wrong,
            ", ".join(f"{n} looks {l}" for n, l in wrong.items()))

    # --- size ------------------------------------------------------------
    too_long = []
    for name, text in texts.items():
        limit = MAX_BRIEF_LINES if name == "brief.md" else MAX_REPORT_LINES
        n = text.count("\n") + 1
        if n > limit:
            too_long.append(f"{name} {n} lines")
    add("length limits", not too_long, ", ".join(too_long), warn=True)

    # --- markers ---------------------------------------------------------
    old = [n for n, t in texts.items() if OLD_MARKER_RE.search(t)]
    add("English markers only", not old, "old Arabic markers in: " + ", ".join(old) if old else "")
    unverified = sum(t.count("[UNVERIFIED]") for t in texts.values())
    if "min_unverified" in expect:
        add(f">= {expect['min_unverified']} [UNVERIFIED]", unverified >= expect["min_unverified"],
            f"found {unverified}")

    # --- brief content ---------------------------------------------------
    brief_text = texts.get("brief.md", "")
    link_lines = [l for l in brief_text.splitlines()
                  if re.search(r"\b\w+\.md\b", l) and re.search(r"\d+", l)
                  and re.search(r"link|رابط|روابط|lien|Link", l, re.I)]
    add("brief has link-check results", bool(link_lines))
    # Use the goal the agent chose, not every goal the case accepts.
    if found[:1] == ["EXPLORING"] and lang == "en":
        add("brief has go / no-go", bool(re.search(r"no[- ]go|go\s*/\s*no", brief_text, re.I)))

    # --- tool use from the run's events ---------------------------------
    checked = {e["inputs"].get("file_path", "") for e in events
               if e["type"] == "tool_start" and e["name"] == "check_links"
               and isinstance(e.get("inputs"), dict)}
    unchecked = [f for f in (p.name for p in reports if p.name != "brief.md")
                 if not any(c.endswith(f) for c in checked)]
    add("check_links ran on every report", not unchecked, "missing: " + ", ".join(unchecked))

    outputs = [str(e.get("output", "")) for e in events if e["type"] == "tool_end"]
    # Research written without working web search is not a pass, e.g. when the
    # Tavily key runs out of credits (every call returns "Error 432").
    web = [str(e.get("output", "")) for e in events if e["type"] == "tool_end"
           and e["name"] in ("tavily_search", "tavily_extract")]
    failed = sum(o.lstrip().startswith("{'error'") or "Error 4" in o[:80] for o in web)
    if web:
        add("web search worked", failed <= len(web) / 2,
            f"{failed} of {len(web)} Tavily calls failed (out of credits?)")
    repeats = sum(o.count("already looked up") for o in outputs)
    add("no repeated google_suggest lookups", repeats == 0, f"{repeats} repeats blocked", warn=True)
    limits = sum("limit exceeded" in o.lower() for o in outputs)
    add("no tool limits hit", limits == 0, f"{limits} times", warn=True)

    wanted = set(_as_list(expect.get("suggest_languages")))
    if wanted:
        used = {str(e["inputs"].get("language", "")).lower() for e in events
                if e["type"] == "tool_start" and e["name"] == "google_suggest"
                and isinstance(e.get("inputs"), dict)}
        add("google_suggest languages", wanted <= used,
            f"used {sorted(used) or 'none'}, expected {sorted(wanted)}")

    return results
