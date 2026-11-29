"""Automatic checks on one content test case's output. No model calls, no network.

Each check returns (name, status, detail) with status PASS, FAIL, WARN or SKIP,
with the same meaning as in checks.py.
"""

import re
from pathlib import Path

from checks import detect_language

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
# Top-level entries a run may create besides content/: deepagents' offloads,
# the browser download folder, and the case runner's own files.
ALLOWED_NEW = {"content", "large_tool_results", "conversation_history", "downloads",
               "log.txt", "checks.json"}
OPEN_POINT_MARKERS = ("[NEEDS INPUT", "[UNVERIFIED]", "[ASSUMPTION]")


def _section(text: str, heading: str) -> str | None:
    """Body of a '## heading' section, or None if there is none."""
    match = re.search(rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return match.group(1) if match else None


def draft_parts(text: str) -> tuple[str | None, str | None]:
    """(Content body, Notes section) of a draft; None for a missing heading.

    Content runs from '## Content' to the LAST '## Notes' (an article has its
    own '##' headings inside), Notes from there to the end.
    """
    content = re.search(r"^##\s+Content\s*$", text, re.M)
    notes = list(re.finditer(r"^##\s+Notes\s*$", text, re.M))
    last = notes[-1] if notes and (not content or notes[-1].start() > content.end()) else None
    body = None
    if content:
        body = text[content.end(): last.start() if last else len(text)]
    return body, (text[last.end():] if last else None)


def _without_markers(text: str) -> str:
    """Text with the [MARKER ...] tags removed (they are always English)."""
    return re.sub(r"\[[^\]]*\]", " ", text)


def _table_rows(text: str) -> int:
    """Data rows of the first Markdown table (header and separator not counted)."""
    rows, in_table = 0, False
    for line in text.splitlines():
        if line.strip().startswith("|"):
            # The first table line is the header; separator lines are not rows.
            if in_table and not re.fullmatch(r"\|[\s:|-]+\|?", line.strip()):
                rows += 1
            in_table = True
        elif in_table:
            break
    return rows


def words_to_avoid(brand_text: str) -> list[str]:
    """The comma- or line-separated entries under '## Words to avoid'."""
    body = _section(brand_text, "Words to avoid") or ""
    return [w.strip(" -*") for w in re.split(r"[,\n]", body) if w.strip(" -*")]


def _files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in folder.rglob("*") if p.is_file()}


def run_checks(case: dict, out_dir: Path, events: list[dict]) -> list[tuple[str, str, str]]:
    expect = case.get("expect", {})
    out_dir = Path(out_dir)
    content = out_dir / "content"
    fixture = FIXTURES_DIR / case["fixture"] if case.get("fixture") else None
    pieces = expect.get("pieces", 1)
    results = []

    def add(name, ok, detail="", warn=False):
        status = "PASS" if ok else ("WARN" if warn else "FAIL")
        results.append((name, status, detail))

    # --- request.md and plan.md -------------------------------------------
    add("request.md exists", (content / "request.md").is_file())
    plan = content / "plan.md"
    rows = _table_rows(plan.read_text(encoding="utf-8")) if plan.is_file() else 0
    add(f"plan.md has >= {pieces} rows", plan.is_file() and rows >= pieces,
        f"found {rows}" if plan.is_file() else "plan.md missing")

    # --- drafts -----------------------------------------------------------
    drafts = sorted((content / "drafts").glob("*.md")) if (content / "drafts").is_dir() else []
    texts = {p.name: p.read_text(encoding="utf-8") for p in drafts}
    add(f">= {pieces} drafts", len(drafts) >= pieces, f"found {len(drafts)}")

    bad_shape = []
    for name, text in texts.items():
        missing = [h for h, part in zip(("Content", "Notes"), draft_parts(text)) if part is None]
        if not re.search(r"^\s*(?:-\s*)?Status:", text, re.M):
            missing.append("Status line")
        if missing:
            bad_shape.append(f"{name} lacks {', '.join(missing)}")
    add("draft shape", not bad_shape, "; ".join(bad_shape))

    bodies = {n: draft_parts(t)[0] or "" for n, t in texts.items()}
    lang = expect.get("language")
    if lang:
        # Markers are always English; they must not tip the guess. An empty
        # body has no language (detect_language("") would say "en").
        seen = {n: (detect_language(_without_markers(b)) if _without_markers(b).strip()
                    else "empty Content") for n, b in bodies.items()}
        wrong = {n: l for n, l in seen.items() if l != lang}
        add(f"language = {lang}", not wrong,
            ", ".join(f"{n}: {l}" if l == "empty Content" else f"{n} looks {l}"
                      for n, l in wrong.items()))

    # --- delegation, from the run's events --------------------------------
    starts = [e for e in events if e["type"] == "tool_start"]
    names = [e["name"] for e in starts]
    first_task = names.index("task") if "task" in names else None
    asked = "ask_human" in names[: first_task if first_task is not None else len(names)]
    if expect.get("ask_first"):
        add("asked before delegating", asked, "" if asked else "delegated without asking")
    else:
        results.append(("asked before delegating", "PASS" if asked else "SKIP",
                        "" if asked else "did not ask (request may have been clear)"))

    roles = [str((e.get("inputs") or {}).get("subagent_type", "")) for e in starts
             if e["name"] == "task"]
    for role in ("writer", "editor"):
        add(f"{role} delegated to", role in roles, f"task calls: {roles or 'none'}")
    editor_runs = roles.count("editor")
    add("editor ran once per draft", editor_runs >= len(drafts),
        f"{editor_runs} editor tasks, {len(drafts)} drafts", warn=True)

    # --- nothing written outside content/ ---------------------------------
    before = _files(fixture) if fixture else {}
    if fixture:
        changed = [rel for rel, data in before.items()
                   if not (out_dir / rel).is_file() or (out_dir / rel).read_bytes() != data]
        add("fixture files unchanged", not changed, "changed: " + ", ".join(changed))
    # Every file, at any depth and dot-files included: fixture files, or under
    # (or equal to) an allowed top-level name.
    extra = sorted(rel for rel in _files(out_dir)
                   if rel not in before and rel.split("/")[0] not in ALLOWED_NEW)
    add("wrote only to content/", not extra, "new: " + ", ".join(extra))

    # --- open points ------------------------------------------------------
    if "min_open_points" in expect:
        # In the Content body only: the Notes repeat the open points.
        found = sum(b.count(m) for b in bodies.values() for m in OPEN_POINT_MARKERS)
        add(f">= {expect['min_open_points']} open points", found >= expect["min_open_points"],
            f"found {found}")

    # --- warnings ---------------------------------------------------------
    brand = fixture / "brand.md" if fixture else None
    if brand and brand.is_file():
        avoid = words_to_avoid(brand.read_text(encoding="utf-8"))
        hits = [f"{n}: {w}" for n, b in bodies.items() for w in avoid if w.lower() in b.lower()]
        add("no words to avoid", not hits, ", ".join(hits), warn=True)

    outputs = [str(e.get("output", "")) for e in events if e["type"] == "tool_end"]
    limits = sum(bool(re.search(r"limits? exceeded", o, re.I)) for o in outputs)
    add("no tool limits hit", limits == 0, f"{limits} times", warn=True)

    return results
