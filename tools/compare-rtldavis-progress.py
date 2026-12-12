"""Compare cumulative RTL-Davis experiment progress from verified reports."""

# Standard Python Libraries
import argparse
import json
from pathlib import Path
import sys

# Third-Party Libraries
from rtldavis_experiment_config import timestamp, validate_experiment
from rtldavis_experiment_manifest import unique_object, verify_manifest
from rtldavis_experiment_recovery import private_open
from rtldavis_experiment_snapshot import sha256_file

METRICS = (
    "matched_archive_intervals",
    "matched_archive_coverage_percent",
    "candidate_matched_mean_rx_percent",
    "matched_rx_regression_pp",
    "baseline_receiver_nominal_coverage_percent",
    "candidate_receiver_nominal_coverage_percent",
    "unique_qualified_iss_reports",
    "qualified_aligned_receiver_peak_mph",
    "calibration_mae_improvement_percent",
)


def load_report(directory):
    """Read a verified report package and preserve its fingerprint."""
    root = Path(directory).resolve(strict=True)
    before = verify_manifest(root)
    if not before["valid"]:
        raise ValueError(f"Invalid report manifest: {root}")
    digest = sha256_file(root / "manifest.json")
    with (root / "evaluation.json").open(encoding="utf-8") as stream:
        report = json.load(stream, object_pairs_hook=unique_object)
    config = report["experiment"]
    policy = validate_experiment(config)
    if report["effective_thresholds"] != policy:
        raise ValueError("Report policy disagrees with experiment configuration")
    if config["mode"] != "parallel" or len(config["phases"]) != 1:
        raise ValueError("Progress comparison requires single parallel phases")
    if report["schema_version"] != 1 or len(report["phases"]) != 1:
        raise ValueError("Unsupported evaluation report")
    phase = config["phases"][0]
    evaluation = report["phases"][0]
    if evaluation["id"] != phase["id"]:
        raise ValueError("Report phase identity disagrees")
    checks = {}
    for section in evaluation["evaluation"]["sections"].values():
        for check in section["checks"]:
            if check["name"] in checks:
                raise ValueError("Duplicate evaluation check")
            checks[check["name"]] = check
    metrics = {name: checks[name] for name in METRICS}
    if (
        not verify_manifest(root)["valid"]
        or sha256_file(root / "manifest.json") != digest
    ):
        raise ValueError("Report changed while reading")
    indexed = evaluation.get("comparison", {}).get("indexed_gust")
    indexed_metrics = None
    if indexed is not None:
        indexed_metrics = {
            "qualified_archives": indexed["qualified_matched"]["archives"],
            "historical_reports": indexed["qualified_matched"]["report_counts"][
                "historical"
            ],
            "uplift_archives": indexed["qualified_matched"]["uplift_archives"],
            "missing_shadow": indexed["missing_shadow_for_matched"],
            "agreement": indexed["agreement"]["qualified"],
        }
    return {
        "indexed_enabled": config.get("indexed_gust", False),
        "indexed_metrics": indexed_metrics,
        "experiment_id": config["experiment_id"],
        "phase": phase,
        "policy": policy,
        "status": report["status"],
        "metrics": metrics,
        "report_manifest_sha256": digest,
        "evidence_manifest_sha256": report["preserved_evidence"]["manifest_sha256"],
        "collection_coverage_target_met": report["preserved_evidence"][
            "collection_coverage_target_met"
        ],
    }


def compare_progress(directories):
    """Compare strictly increasing cumulative windows with fixed assignments."""
    reports = [load_report(path) for path in directories]
    if len(reports) < 2:
        raise ValueError("At least two report packages are required")
    first = reports[0]
    previous_end = timestamp(first["phase"]["start"])
    for item in reports:
        phase = item["phase"]
        if (
            item["experiment_id"] != first["experiment_id"]
            or item["policy"] != first["policy"]
            or item["indexed_enabled"] != first["indexed_enabled"]
            or timestamp(phase["start"]) != timestamp(first["phase"]["start"])
            or phase["interval_minutes"] != first["phase"]["interval_minutes"]
        ):
            raise ValueError("Experiment identity, start, interval or policy changed")
        for role in ("baseline", "candidate"):
            for key in ("sdr_serial", "driver_revision", "image_digest"):
                if phase[role][key] != first["phase"][role][key]:
                    raise ValueError(f"Receiver assignment changed: {role} {key}")
        end = timestamp(phase["end"])
        if end <= previous_end:
            raise ValueError("Report ends must be strictly increasing")
        previous_end = end
    return {
        "schema_version": 1,
        "experiment_id": first["experiment_id"],
        "interpretation": (
            "Cumulative overlapping windows, not independent samples. "
            "Report manifests verify saved bytes, not the original evidence packages."
        ),
        "reports": reports,
    }


def main():
    """Print cumulative metrics and optionally save a private JSON comparison."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", action="append", required=True, type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    try:
        if args.json is not None:
            output = args.json.expanduser().resolve()
            for directory in args.report:
                root = directory.resolve(strict=True)
                if output == root or root in output.parents:
                    raise ValueError("Comparison must be outside report packages")
        result = compare_progress(args.report)
        serialized = json.dumps(result, indent=2, allow_nan=False) + "\n"
        if args.json is not None:
            with private_open(output) as stream:
                stream.write(serialized)
        print("Experiment:", result["experiment_id"])
        print(result["interpretation"])
        for item in result["reports"]:
            print("\nEnd:", item["phase"]["end"], "|", item["status"])
            for name, check in item["metrics"].items():
                value = check["value"]
                observed = "n/a" if value is None else f"{value:.6g}"
                print(f"  {name}: {observed} [{check['status']}]")
            indexed = item["indexed_metrics"]
            if indexed is not None:
                for key in (
                    "qualified_archives",
                    "historical_reports",
                    "uplift_archives",
                    "missing_shadow",
                ):
                    print(f"  indexed {key}: {indexed[key]}")
                for name, comparison in indexed["agreement"].items():
                    metrics = comparison["algorithms"]["indexed_mph"]
                    print(f"  indexed {name}: n={metrics['count']}")
                    for key in ("mae", "rmse", "bias"):
                        value = metrics[key]
                        display = "n/a" if value is None else f"{value:.4f}"
                        print(f"    {key}: {display}")
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        print(f"Progress comparison failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
