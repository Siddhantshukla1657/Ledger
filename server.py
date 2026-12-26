#!/usr/bin/env python3
"""One-command foreground server launcher for Ledger (agent-search/1)."""

from __future__ import annotations

import argparse
import os
import sys

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the Ledger evidence engine.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8787")),
        help="Bind port (default: 8787)",
    )
    parser.add_argument(
        "--seeds",
        default=os.environ.get("LEDGER_SEEDS", ""),
        help="Comma-separated seed URLs for discovery",
    )
    args = parser.parse_args()

    if args.seeds:
        os.environ["LEDGER_SEEDS"] = args.seeds

    uvicorn.run(
        "ledger.api:app",
        host=args.host,
        port=args.port,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
