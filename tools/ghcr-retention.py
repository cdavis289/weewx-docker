"""Generate a read-only GHCR retention audit; never delete registry objects."""

# Standard Python Libraries
import argparse
import json
import os
from pathlib import Path
import sys

# Third-Party Libraries
from ghcr_retention_audit import audit
from ghcr_retention_policy import config


def main():
    """Write a new private JSON report and summarize its classification counts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "config/ghcr-retention.json",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    settings = config(json.loads(args.config.read_text(encoding="utf-8")))
    if args.output.exists():
        parser.error("output must not overwrite an existing report")
    report = audit(settings)
    with os.fdopen(
        os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    for package, result in report["packages"].items():
        print(f"{package}: {result['counts']}")
    for error in report["errors"]:
        print(f"BLOCKED: {error}", file=sys.stderr)
    print(f"Complete: {report['complete']}; deleted: 0; report: {args.output}")
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
