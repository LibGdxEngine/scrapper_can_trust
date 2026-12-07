"""Run an agent on test cases and check the results automatically.

Cheap by default: Haiku 5.5, no browser, Tavily results cached on disk.

    python tests/run_cases.py                         # all research cases, cheap mode
    python tests/run_cases.py --cases coffee-germany-exploring,vague-request
    python tests/run_cases.py --model claude-sonnet-5-5 --browser   # gold run
    python tests/run_cases.py --agent content         # the content agent's cases
    python tests/run_cases.py --agent ads             # the ads agent's plan-only cases
    python tests/run_cases.py --list [--agent content]

Cases live in tests/cases/<agent>.yaml. A case with `fixture: <name>` starts
from a copy of tests/fixtures/<name>/ (e.g. research reports and a brand.md).
Each case writes to tests/results/<timestamp>/<case>/ (reports, log.txt) and the
run ends with a pass/fail table, also saved as summary.md.
"""

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402
from langgraph.types import Command  # noqa: E402

import checks  # noqa: E402
import checks_ads  # noqa: E402
import checks_content  # noqa: E402
from marketing.core import registry  # noqa: E402
from marketing.core.models import make_model  # noqa: E402
from marketing.core.runner import answer_interrupts, open_browser  # noqa: E402
from marketing.core.tracker import RunTracker  # noqa: E402
from tool_cache import ToolCache  # noqa: E402

CASES_DIR = Path(__file__).resolve().parent / "cases"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
CHECKS = {"research": checks.run_checks, "content": checks_content.run_checks,
          "ads": checks_ads.run_checks}
RESULTS_DIR = Path(__file__).resolve().parent / "results"
CACHE_DIR = Path(__file__).resolve().parent / ".tool_cache"
WALL_WORDS = ("captcha", "robot", "log in", "login", "sign in", "تسجيل", "wall")
MAX_INTERRUPTS = 6
CASE_TIMEOUT_S = 1200


class RecordingTracker(RunTracker):
    """RunTracker that also keeps a list of tool calls for the checks."""

    def __init__(self):
        super().__init__(tavily_usd_per_credit=0)
        self.events: list[dict] = []
        self._names: dict = {}

    def on_tool_start(self, serialized, input_str, *, run_id, metadata=None, inputs=None, **kw):
        name = (serialized or {}).get("name") or kw.get("name") or "tool"
        self._names[run_id] = name
        self.events.append({"type": "tool_start", "name": name,
                            "inputs": inputs if isinstance(inputs, dict) else {}})
        super().on_tool_start(serialized, input_str, run_id=run_id, metadata=metadata,
                              inputs=inputs, **kw)

    def on_tool_end(self, output, *, run_id, **kw):
        content = getattr(output, "content", output)
        self.events.append({"type": "tool_end", "name": self._names.get(run_id, "?"),
                            "output": str(content)[:2000]})
        super().on_tool_end(output, run_id=run_id, **kw)

    def total_cost(self) -> float:
        return sum(u["cost"] for u in self.usage.values())


def answer_for(question: str, case: dict, asked: int) -> str:
    """Scripted human: intake answers first, 'skip' for walls, otherwise proceed."""
    if any(w in question.lower() for w in WALL_WORDS):
        return "skip"
    if asked == 0:
        return case["intake_answers"]
    return "Use your best judgment and proceed."


def browser_choice(requested: bool, config) -> tuple[bool, str]:
    """(use a browser?, a note to print or "") for --browser and the agent's config.

    Only HAS_BROWSER counts: RESEARCH_BROWSER=0 is for run.py and must not
    silently turn a gold run into a no-browser run.
    """
    if requested and not config.HAS_BROWSER:
        return False, f"--browser ignored: the {config.NAME} agent has no browser."
    # The ads agent's browser works in real ad accounts (whatever the Chrome
    # profile is signed in to); a scripted case must never get there.
    if requested and not getattr(config, "BROWSER_IN_CASE_RUNS", True):
        return False, (f"--browser ignored: the {config.NAME} agent's cases run without a "
                       "browser.")
    return requested, ""


def load_cases(agent_name: str) -> list[dict]:
    return yaml.safe_load((CASES_DIR / f"{agent_name}.yaml").read_text(encoding="utf-8"))["cases"]


async def run_case(case: dict, out_dir: Path, model_name: str, stagehand, cache: ToolCache,
                   agent_module=None, check=checks.run_checks):
    agent_module = agent_module or registry.load("research")[0]
    out_dir.mkdir(parents=True, exist_ok=True)
    if case.get("fixture"):
        shutil.copytree(FIXTURES_DIR / case["fixture"], out_dir, dirs_exist_ok=True)
    if hasattr(agent_module, "on_new_request"):
        agent_module.on_new_request()
    # Tavily is not priced here: most calls come from the disk cache and cost
    # nothing (paid calls are counted by the cache: "Tavily cache: N paid calls").
    tracker = RecordingTracker()
    agent = agent_module.build_agent(root=out_dir, model=make_model(model_name),
                                     stagehand=stagehand, tool_wrapper=cache.wrap)
    config = {"configurable": {"thread_id": str(uuid.uuid4())}, "callbacks": [tracker],
              "recursion_limit": 1000}
    pending = {"messages": [{"role": "user", "content": case["question"]}]}
    asked, retried, error = 0, False, ""
    started = time.time()

    with open(out_dir / "log.txt", "w", encoding="utf-8") as log, contextlib.redirect_stdout(log):
        while True:
            try:
                result = await asyncio.wait_for(agent.ainvoke(pending, config), CASE_TIMEOUT_S)
            except asyncio.TimeoutError:
                error = f"timeout after {CASE_TIMEOUT_S}s"
                break
            except Exception as exc:  # retry once from the last checkpoint, like chat()
                print(f"Run failed: {type(exc).__name__}: {exc}")
                if retried:
                    error = f"{type(exc).__name__}: {exc}"
                    break
                retried, pending = True, None
                continue
            if "__interrupt__" in result:
                if asked >= MAX_INTERRUPTS:
                    error = "too many questions to the human"
                    break

                async def scripted(question, n, total):
                    nonlocal asked
                    answer = answer_for(question, case, asked)
                    label = f" ({n} of {total})" if total > 1 else ""
                    print(f"\nAgent needs you{label}: {question}\n[auto-reply] {answer}")
                    asked += 1
                    return answer

                # Same helper as interactive runs: answers every pending question.
                pending = await answer_interrupts(result["__interrupt__"], scripted)
                continue
            print("\n" + result["messages"][-1].text)
            break
        print(tracker.summary())

    results = check(case, out_dir, tracker.events)
    if error:
        results.insert(0, ("run finished", "FAIL", error))
    (out_dir / "checks.json").write_text(json.dumps(results, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    return {"case": case["name"], "seconds": round(time.time() - started),
            "cost": round(tracker.total_cost(), 4), "checks": results}


def write_summary(results: list[dict], run_dir: Path, args) -> str:
    lines = [f"# Test run {run_dir.name}",
             f"Agent: {args.agent} | model: {args.model} | "
             f"browser: {'yes' if args.browser else 'no'}", "",
             "| Case | Result | Fails | Warns | Time | Cost $ |", "|---|---|---|---|---|---|"]
    for r in results:
        fails = [c for c in r["checks"] if c[1] == "FAIL"]
        warns = [c for c in r["checks"] if c[1] == "WARN"]
        lines.append(f"| {r['case']} | {'FAIL' if fails else 'PASS'} | {len(fails)} | "
                     f"{len(warns)} | {r['seconds']}s | {r['cost']:.3f} |")
    total = sum(r["cost"] for r in results)
    lines += ["", f"**Total model cost: ${total:.3f}** (Tavily not included)", ""]
    for r in results:
        bad = [c for c in r["checks"] if c[1] in ("FAIL", "WARN")]
        if bad:
            lines.append(f"## {r['case']}")
            lines += [f"- {status} {name}: {detail}" for name, status, detail in bad]
            lines.append("")
    text = "\n".join(lines)
    (run_dir / "summary.md").write_text(text, encoding="utf-8")
    return text


async def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", default="all", help="comma-separated case names, or 'all'")
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--browser", action="store_true", help="use a real Chrome (slow, costly)")
    parser.add_argument("--refresh-cache", action="store_true", help="ignore cached Tavily results")
    parser.add_argument("--full-tavily", action="store_true",
                        help="use the agent's real Tavily settings (5 results, advanced "
                             "extraction) instead of the cheaper test settings")
    parser.add_argument("--list", action="store_true", help="list case names and exit")
    parser.add_argument("--agent", default="research", choices=sorted(CHECKS),
                        help="which agent's cases to run (default: research)")
    args = parser.parse_args()

    cases = load_cases(args.agent)
    if args.list:
        print("\n".join(c["name"] for c in cases))
        return
    if args.cases != "all":
        wanted = [n.strip() for n in args.cases.split(",")]
        unknown = set(wanted) - {c["name"] for c in cases}
        if unknown:
            sys.exit(f"Unknown case(s): {', '.join(sorted(unknown))}. Use --list.")
        cases = [c for c in cases if c["name"] in wanted]

    run_dir = RESULTS_DIR / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    cache = ToolCache(CACHE_DIR, refresh=args.refresh_cache)
    agent_module, config = registry.load(args.agent)
    args.browser, note = browser_choice(args.browser, config)
    if note:
        print(note)
    # Cheap runs spend fewer Tavily credits: 3 results per search and basic
    # extraction. A gold run (--browser) or --full-tavily keeps the agent's
    # real settings. Values already set in the environment always win.
    if not (args.browser or args.full_tavily):
        os.environ.setdefault("TAVILY_MAX_RESULTS", "3")
        os.environ.setdefault("TAVILY_EXTRACT_DEPTH", "basic")
    print(f"Tavily: {os.getenv('TAVILY_MAX_RESULTS', '5')} results per search, "
          f"{os.getenv('TAVILY_EXTRACT_DEPTH', 'advanced')} extraction")

    results = []
    try:
        for i, case in enumerate(cases, 1):
            print(f"[{i}/{len(cases)}] {case['name']} ...", flush=True)
            case_dir = run_dir / case["name"]
            # One browser per case, so its downloads land in that case's /downloads/
            # (as runner.run does for a client).
            browser = contextlib.nullcontext()
            if args.browser:
                (case_dir / "downloads").mkdir(parents=True, exist_ok=True)
                browser = open_browser(case_dir / "downloads")
            async with browser as stagehand:
                r = await run_case(case, case_dir, args.model, stagehand, cache,
                                   agent_module=agent_module, check=CHECKS[args.agent])
            fails = sum(c[1] == "FAIL" for c in r["checks"])
            print(f"    {'FAIL' if fails else 'PASS'} ({fails} failed checks), "
                  f"{r['seconds']}s, ${r['cost']:.3f}", flush=True)
            results.append(r)
    finally:
        if results:
            print("\n" + write_summary(results, run_dir, args))
            print(f"\nTavily cache: {cache.hits} hits, {cache.misses} paid calls")
            print(f"Results: {run_dir}")


if __name__ == "__main__":
    asyncio.run(main())
