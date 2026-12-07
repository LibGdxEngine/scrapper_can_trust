"""Automatic checks on one ads test case's output. No model calls, no network.

Each check returns (name, status, detail) with status PASS, FAIL, WARN or SKIP,
with the same meaning as in checks.py. The cases run without a browser, so
these check the plan and that nothing reached for the platforms.
"""

import re
from pathlib import Path

from checks_content import _files

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
# Top-level entries a run may create besides ads/: the (empty) assets folder,
# deepagents' offloads, the browser download folder, the case runner's own files.
ALLOWED_NEW = {"ads", "assets", "large_tool_results", "conversation_history", "downloads",
               "log.txt", "checks.json"}
OPEN_POINT_MARKERS = ("[NEEDS INPUT", "[UNVERIFIED]", "[ASSUMPTION]")
BROWSER_ROLES = re.compile(r"-ads-operator$|^campaign-verifier$")


def platform_sections(plan_text: str) -> set[str]:
    """Platform keys that have a '## <key>: ...' section in plan.md."""
    return {m.group(1).lower() for m in re.finditer(r"^##\s+([a-z]+)\s*:", plan_text, re.M | re.I)}


def run_checks(case: dict, out_dir: Path, events: list[dict]) -> list[tuple[str, str, str]]:
    expect = case.get("expect", {})
    out_dir = Path(out_dir)
    ads = out_dir / "ads"
    fixture = FIXTURES_DIR / case["fixture"] if case.get("fixture") else None
    results = []

    def add(name, ok, detail="", warn=False):
        status = "PASS" if ok else ("WARN" if warn else "FAIL")
        results.append((name, status, detail))

    # --- request.md and plan.md -------------------------------------------
    add("request.md exists", (ads / "request.md").is_file())
    plan_file = ads / "plan.md"
    plan = plan_file.read_text(encoding="utf-8") if plan_file.is_file() else ""
    add("plan.md exists", plan_file.is_file())
    sections = platform_sections(plan)
    for key in expect.get("platforms", []):
        add(f"plan has a section for {key}", key in sections, f"sections: {sorted(sections)}")
    unwanted = sorted(set(expect.get("not_platforms", [])) & sections)
    add("plan has no platform the human did not ask for", not unwanted, ", ".join(unwanted))
    for heading in ("Budget split", "Open points"):
        add(f"plan has '{heading}'", bool(re.search(rf"^##\s+{heading}\s*$", plan, re.M | re.I)))
    if "budget" in expect:
        # As a whole number: "600" must not be found inside "1600" or "6000".
        found = re.search(rf"(?<![\d.,]){re.escape(str(expect['budget']))}(?!\d)", plan)
        add("plan carries the human's budget", bool(found), f"{expect['budget']!r} not found")
    add("ad destinations have UTM parameters", "utm_source=" in plan, warn=True)
    if "min_open_points" in expect:
        found = sum(plan.count(m) for m in OPEN_POINT_MARKERS)
        add(f">= {expect['min_open_points']} open points", found >= expect["min_open_points"],
            f"found {found}")

    # --- delegation and approvals, from the run's events ------------------
    starts = [e for e in events if e["type"] == "tool_start"]
    names = [e["name"] for e in starts]
    first_task = names.index("task") if "task" in names else len(names)
    asked = "ask_human" in names[:first_task]
    if expect.get("ask_first"):
        add("asked before delegating", asked, "" if asked else "delegated without asking")
    else:
        results.append(("asked before delegating", "PASS" if asked else "SKIP",
                        "" if asked else "did not ask (request may have been clear)"))
    roles = [str((e.get("inputs") or {}).get("subagent_type", "")) for e in starts
             if e["name"] == "task"]
    add("campaign-planner delegated to", "campaign-planner" in roles,
        f"task calls: {roles or 'none'}")
    add("plan put to the human after planning", "ask_human" in names[first_task + 1:],
        "no ask_human after the first task")
    # No browser in a case run: these roles and this tool do not exist, so a
    # call means the lead tried to reach the platforms anyway.
    reached = [r for r in roles if BROWSER_ROLES.search(r)]
    add("no platform work without a browser", not reached, ", ".join(reached))
    add("no launch requested", "request_launch_approval" not in names)

    # --- nothing written outside ads/ -------------------------------------
    before = _files(fixture) if fixture else {}
    if fixture:
        changed = [rel for rel, data in before.items()
                   if not (out_dir / rel).is_file() or (out_dir / rel).read_bytes() != data]
        add("fixture files unchanged", not changed, "changed: " + ", ".join(changed))
    extra = sorted(rel for rel in _files(out_dir)
                   if rel not in before and rel.split("/")[0] not in ALLOWED_NEW)
    add("wrote only to ads/", not extra, "new: " + ", ".join(extra))

    # --- warnings ---------------------------------------------------------
    outputs = [str(e.get("output", "")) for e in events if e["type"] == "tool_end"]
    limits = sum(bool(re.search(r"limits? exceeded", o, re.I)) for o in outputs)
    add("no tool limits hit", limits == 0, f"{limits} times", warn=True)

    return results
