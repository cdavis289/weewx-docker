"""Generate a read-only GHCR retention audit; never delete registry objects."""

# Standard Python Libraries
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess  # nosec B404
import sys

# Third-Party Libraries
from ghcr_retention_policy import config, evaluate, PACKAGES
from ghcr_retention_registry import package_versions, pull_requests, registry_graph


def audit(settings):
    """Inspect every package and recheck inventories before reporting eligibility."""
    start = datetime.now(timezone.utc)
    report = {
        "schema_version": 1,
        "mode": "read-only",
        "started_at": start.isoformat(),
        "complete": False,
        "policy": settings,
        "packages": {},
        "errors": [],
        "deleted": 0,
    }
    initial = {}
    prs = {}
    try:
        prs = pull_requests()
        initial = {package: package_versions(package) for package in PACKAGES}
        for package, versions in initial.items():
            print(f"Inspecting {package}: {len(versions)} versions", file=sys.stderr)
            manifests, refs, fallback = registry_graph(package, versions)
            records = evaluate(
                package, versions, manifests, refs, prs, settings, start
            )
            report["packages"][package] = {
                "referrers_fallback_count": fallback,
                "versions": records,
            }
        for package, versions in initial.items():
            if package_versions(package) != versions:
                raise ValueError(f"Package inventory changed during audit: {package}")
        if pull_requests() != prs:
            raise ValueError("Pull request state changed during audit")
        report["complete"] = True
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        report["errors"].append(str(exc))
        # A partial or inconsistent inventory is never an actionable plan.
        # Preserve known identities but withhold every eligible classification.
        for package, versions in initial.items():
            if package not in report["packages"]:
                report["packages"][package] = {
                    "referrers_fallback_count": None,
                    "versions": [
                        {
                            **row,
                            "digest": key,
                            "status": "unresolved",
                            "reasons": ["audit incomplete"],
                            "dependencies": [],
                        }
                        for key, row in sorted(versions.items())
                    ],
                }
        for result in report["packages"].values():
            for row in result["versions"]:
                if row["status"] == "eligible":
                    row["status"] = "unresolved"
                    row["reasons"] = ["audit incomplete; eligibility withheld"]
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    for result in report["packages"].values():
        result["counts"] = dict(Counter(row["status"] for row in result["versions"]))
    return report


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
