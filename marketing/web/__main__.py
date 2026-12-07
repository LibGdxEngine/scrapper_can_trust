"""Start the web app:  python -m marketing.web [--host 0.0.0.0] [--port 8000]

Always ONE worker process: runs live in its memory (see jobs.py). In production,
put it behind an HTTPS proxy and set MARKETING_WEB_SECURE_COOKIES=1.
"""

import argparse

import uvicorn

from marketing.web.app import create_app


def main():
    parser = argparse.ArgumentParser(description="Run the marketing agents web app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run(create_app(), host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    main()
