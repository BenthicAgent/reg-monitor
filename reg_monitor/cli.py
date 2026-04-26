"""Command line entry point for running Reg Monitor."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import load_settings
from .pipeline import poll_forever, poll_once, prepare_database


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser with operational commands."""

    parser = argparse.ArgumentParser(prog="reg-monitor")
    parser.add_argument(
        "--root",
        default=".",
        help="Project root containing .env. Defaults to the current directory.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("init-db", help="Create SQLite tables and seed sources.")
    subparsers.add_parser("poll", help="Run one polling pass.")
    subparsers.add_parser("worker", help="Run continuous polling on the configured interval.")
    serve = subparsers.add_parser("serve", help="Start the Flask dashboard.")
    serve.add_argument("--host", default=None, help="Override REG_MONITOR_HOST.")
    serve.add_argument("--port", type=int, default=None, help="Override REG_MONITOR_PORT.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute the requested command and return a process exit code."""

    args = build_parser().parse_args(argv)
    settings = load_settings(Path(args.root).resolve())
    if args.command == "init-db":
        prepare_database(settings)
        print(f"initialized database at {settings.database_path}")
        return 0
    if args.command == "poll":
        results = poll_once(settings)
        for result in results:
            status = "error" if result.error else "ok"
            print(
                f"{status} {result.agency} {result.source_name}: "
                f"fetched={result.fetched} inserted={result.inserted} delivered={result.delivered}"
            )
            if result.error:
                print(f"  error={result.error}")
        return 1 if any(result.error for result in results) else 0
    if args.command == "worker":
        poll_forever(settings)
        return 0
    if args.command == "serve":
        from .app import create_app

        app = create_app(settings)
        host = args.host or settings.host
        port = args.port or settings.port
        app.run(host=host, port=port)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
