"""Assemble a consistent read-only retention report from live registry data."""

# Standard Python Libraries
from collections import Counter
from datetime import datetime, timezone
import subprocess  # nosec B404
import sys

# Third-Party Libraries
from ghcr_retention_policy import PACKAGES, evaluate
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
        for package in PACKAGES:
            initial[package] = package_versions(package)
        for package, versions in initial.items():
            print(
                f"Inspecting {package}: {len(versions)} versions", file=sys.stderr
            )
            manifests, refs, fallback = registry_graph(package, versions)
            records = evaluate(package, versions, manifests, refs, prs, settings, start)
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
    except (
        AttributeError,
        KeyError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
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
        result["counts"] = dict(
            Counter(row["status"] for row in result["versions"])
        )
    return report
