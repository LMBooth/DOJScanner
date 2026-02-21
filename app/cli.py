from __future__ import annotations

import argparse
import webbrowser

import uvicorn


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="DOJScanner",
        description="Run the DOJScanner dashboard server.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Port to bind (default: 8000)")
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload for local development.",
    )
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Open the dashboard URL in your default browser.",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    dashboard_url = f"http://{args.host}:{args.port}"
    print(f"DOJScanner dashboard: {dashboard_url}")
    print("Press Ctrl+C to stop.")

    if args.open_browser:
        try:
            webbrowser.open(dashboard_url)
        except Exception:
            # Non-fatal: keep server startup even if browser launch fails.
            pass

    uvicorn.run(
        "app.server:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
