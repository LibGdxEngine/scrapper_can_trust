"""Run a marketing agent for one client.

    python run.py --list
    python run.py research --client acme
    python run.py research --client acme --no-browser --model claude-haiku-5-5
"""

import argparse
import asyncio
import sys

from marketing.core import registry
from marketing.core.runner import run
from marketing.core.workspace import Workspace


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("agent", nargs="?", help="agent name (see --list)")
    parser.add_argument("--client", help="client folder name, e.g. acme")
    parser.add_argument("--list", action="store_true", help="list the agents and exit")
    parser.add_argument("--no-browser", action="store_true", help="run without the browser")
    parser.add_argument("--model", help="model id, overrides the agent's default")
    args = parser.parse_args()

    if args.list:
        for name in registry.AGENTS:
            _, config = registry.load(name)
            print(f"{name}: {config.DESCRIPTION}")
        return
    if not args.agent or not args.client:
        parser.error("both an agent and --client are required (or use --list)")
    try:
        agent_module, config = registry.load(args.agent)
        workspace = Workspace(args.client)
    except (KeyError, ValueError) as exc:
        sys.exit(f"Error: {exc.args[0]}")
    use_browser = config.USE_BROWSER and not args.no_browser
    asyncio.run(run(agent_module, config, workspace, use_browser=use_browser,
                    model_name=args.model))


if __name__ == "__main__":  # importing this module does not start a run
    main()
