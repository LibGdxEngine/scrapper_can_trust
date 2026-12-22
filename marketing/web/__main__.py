"""Start the web app:  python -m marketing.web [--host 0.0.0.0] [--port 8000]

Serves the API and the built frontend (frontend/out; build it once with
`npm install` and `npm run build` in frontend/).

To work on the frontend, run this server with --dev-origin http://localhost:3000
and `npm run dev` in frontend/: the development server on port 3000 passes
/api on to this one, and its requests carry its own address as their origin.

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
    parser.add_argument("--dev-origin", default="", metavar="URL",
                        help="also accept requests from the frontend's development server at URL")
    args = parser.parse_args()
    uvicorn.run(create_app(dev_origin=args.dev_origin.rstrip("/")), host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    main()
