"""Run a fresh GHCR cleanup plan or explicitly authorized manual deletion."""

# Standard Python Libraries
import argparse
import json
import os
from pathlib import Path
import sys

# Third-Party Libraries
from ghcr_retention_executor import LIMITS, execute, journal, parse_maximum
from ghcr_retention_policy import config


def main():
    """Validate authorization and preserve a private append-only journal."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["dry-run", *LIMITS], default="dry-run")
    parser.add_argument("--maximum", type=parse_maximum, default=25)
    parser.add_argument("--confirmation", default="")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args()
    if args.mode != "dry-run" and args.confirmation != "DELETE":
        parser.error("Deletion requires explicit DELETE confirmation")
    settings_path = Path(__file__).resolve().parents[1] / "config/ghcr-retention.json"
    settings = config(json.loads(settings_path.read_text(encoding="utf-8")))
    with os.fdopen(
        os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as stream:
        try:
            journal(stream, "start", mode=args.mode, maximum=args.maximum)
            deleted = execute(settings, args.mode, args.maximum, stream, args.cache)
        except Exception as exc:
            journal(stream, "blocked", error=str(exc))
            print(f"BLOCKED: {exc}", file=sys.stderr)
            return 1
    print(f"Deleted: {deleted}; journal: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
