"""Run a marketing agent for one client.

    python run.py --list
    python run.py research --client acme
    python run.py research --client acme --no-browser --model claude-haiku-5-5
    python run.py ads --client acme          # research -> campaigns; you sign in, you approve
    python run.py ads --client acme --no-browser   # only the plan, clients/acme/ads/plan.md
    python run.py --intake --client acme     # client questions -> clients/acme/brand.md

Goals (marketing/goals/cli.py has the whole list of commands):

    python run.py goals --list
    python run.py goal find_leads --client acme --input industry="coffee shops" --input count=5
    python run.py goal --client acme --runs
    python run.py goal --client acme --approve 12 [--items k1,k2]    # or --reject 12
    python run.py goal --client acme --resume 7      # --stop 7, --redeliver 7
    python run.py leads --client acme [--set-status KEY contacted] [--delete KEY]
"""

import argparse
import asyncio
import sys

from marketing.core import intake, profile, registry
from marketing.core.runner import run
from marketing.core.store import Store
from marketing.core.workspace import RunLocked, Workspace


def run_intake(workspace: Workspace, store: Store | None = None) -> None:
    """Ask the intake questions in the terminal; save the answers and the business
    profile in the store and regenerate brand.md from them.

    main() always passes the project's store. Without one only brand.md is
    written: the store's default is the real database file, which a caller
    that did not ask for it (an offline test) must not touch.
    """
    path = workspace.root / "brand.md"
    if path.exists() and input(f"{path} exists. Replace it? (y/N): ").strip().lower() != "y":
        print("Kept the existing brand.md.")
        return
    stored = profile.stored_answers(store, workspace.client) if store else {}
    print(f"Client intake for {workspace.client!r}. Required questions must be answered; "
          "press Enter to skip the others"
          + (", or to keep the answer you saved last time." if stored else "."))

    def ask(q: intake.Question) -> str:
        answer = intake.ask_in_terminal(q)
        if not answer.strip() and stored.get(q.key):
            print(f"  kept: {stored[q.key]}")
            return str(stored[q.key])
        return answer

    answers = intake.ask_all(ask)
    if store is None:
        workspace.root.mkdir(parents=True, exist_ok=True)
        path.write_text(intake.brand_markdown(answers, workspace.client), encoding="utf-8")
        print(f"\nSaved {path}. Edit it any time; the agents read it on every run.")
        return
    saved = profile.save_profile(store, workspace, answers)
    print(f"\nSaved the business profile and {path}. The agents read brand.md on every run; "
          "run the intake again to change the profile (edits to brand.md are overwritten then).")
    if missing := profile.missing_fields(saved):
        print("Goal runs need these answers too: " + ", ".join(missing) + ".")


GOAL_COMMANDS = ("goals", "goal", "leads")


def main():
    if len(sys.argv) > 1 and sys.argv[1] in GOAL_COMMANDS:
        # Their own parsers: the agent parser below takes `agent` as a free word
        # and `--list` means "list the agents", which `goals --list` must not.
        from marketing.goals import cli
        sys.exit(cli.main(sys.argv[1:]))
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("agent", nargs="?", help="agent name (see --list)")
    parser.add_argument("--client", help="client folder name, e.g. acme")
    parser.add_argument("--list", action="store_true", help="list the agents and exit")
    parser.add_argument("--intake", action="store_true",
                        help="ask the client intake questions and save them as brand.md")
    parser.add_argument("--no-browser", action="store_true", help="run without the browser")
    parser.add_argument("--model", help="model id, overrides the agent's default")
    args = parser.parse_args()

    if args.list:
        for name in registry.AGENTS:
            _, config = registry.load(name)
            print(f"{name}: {config.DESCRIPTION}")
        return
    if args.intake:
        if not args.client:
            parser.error("--intake needs --client")
        try:
            run_intake(Workspace(args.client), Store())
        except ValueError as exc:
            sys.exit(f"Error: {exc.args[0]}")
        return
    if not args.agent or not args.client:
        parser.error("both an agent and --client are required (or use --list)")
    try:
        agent_module, config = registry.load(args.agent)
        workspace = Workspace(args.client)
    except (KeyError, ValueError) as exc:
        sys.exit(f"Error: {exc.args[0]}")
    use_browser = config.USE_BROWSER and not args.no_browser
    try:
        asyncio.run(run(agent_module, config, workspace, use_browser=use_browser,
                        model_name=args.model))
    except RunLocked as exc:
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":  # importing this module does not start a run
    main()
