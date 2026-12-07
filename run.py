"""Run a marketing agent for one client.

    python run.py --list
    python run.py research --client acme
    python run.py research --client acme --no-browser --model claude-haiku-5-5
    python run.py ads --client acme          # research -> campaigns; you sign in, you approve
    python run.py ads --client acme --no-browser   # only the plan, clients/acme/ads/plan.md
    python run.py --intake --client acme     # client questions -> clients/acme/brand.md
"""

import argparse
import asyncio
import sys

from marketing.core import intake, registry
from marketing.core.runner import run
from marketing.core.workspace import RunLocked, Workspace


def run_intake(workspace: Workspace) -> None:
    """Ask the intake questions in the terminal and save the answers as brand.md."""
    path = workspace.root / "brand.md"
    if path.exists() and input(f"{path} exists. Replace it? (y/N): ").strip().lower() != "y":
        print("Kept the existing brand.md.")
        return
    print(f"Client intake for {workspace.client!r}. Required questions must be answered; "
          "press Enter to skip the others.")
    answers = intake.ask_all(intake.ask_in_terminal)
    workspace.root.mkdir(parents=True, exist_ok=True)
    path.write_text(intake.brand_markdown(answers, workspace.client), encoding="utf-8")
    print(f"\nSaved {path}. Edit it any time; the agents read it on every run.")


def main():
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
            run_intake(Workspace(args.client))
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
