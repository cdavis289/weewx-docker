"""Evaluate two preserved RTL-Davis phases with exchanged SDR assignments."""

# Standard Python Libraries
import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import runpy
import sqlite3
import sys

# Third-Party Libraries
from rtldavis_experiment_config import validate_experiment
from rtldavis_experiment_evaluation import verdict
from rtldavis_experiment_manifest import create_manifest, verify_manifest
from rtldavis_experiment_package import evaluate_package
from rtldavis_experiment_recovery import private_open


def evaluate_crossover(directories):
    """Combine verified phase results without copying or editing evidence."""
    roots = [Path(path).resolve(strict=True) for path in directories]
    if len(roots) != 2 or roots[0] == roots[1]:
        raise ValueError("Exactly two distinct evidence packages are required")
    results = [evaluate_package(root) for root in roots]
    first, second = results
    configs = [item["experiment"] for item in results]
    if configs[0]["experiment_id"] != configs[1]["experiment_id"]:
        raise ValueError("Crossover experiment identities must match")
    if first["effective_thresholds"] != second["effective_thresholds"]:
        raise ValueError("Crossover acceptance policies must match")
    phases = []
    for index, config in enumerate(configs, start=1):
        original = config["phases"][0]
        phase = {**original, "id": f"phase-{index}"}
        for role in ("baseline", "candidate"):
            phase[role] = {
                **original[role],
                "archive": f"phase-{index}/{original[role]['archive']}",
                "log": f"phase-{index}/{original[role]['log']}",
            }
        phases.append(phase)
    config = {
        "schema_version": 1,
        "experiment_id": configs[0]["experiment_id"],
        "mode": "crossover",
        "thresholds": first["effective_thresholds"],
        "phases": phases,
    }
    validate_experiment(config)
    evaluated = [
        {**item["phases"][0], "id": f"phase-{index}"}
        for index, item in enumerate(results, start=1)
    ]
    runner = runpy.run_path(
        str(Path(__file__).with_name("evaluate-rtldavis-experiment.py"))
    )
    return {
        "schema_version": 1,
        "experiment": config,
        "effective_thresholds": first["effective_thresholds"],
        "status": verdict(evaluated),
        "phases": evaluated,
        "crossover": runner["crossover_summary"](evaluated),
        "phase_evidence": [
            {
                "id": f"phase-{index}",
                "source_phase_id": item["experiment"]["phases"][0]["id"],
                "configuration_sha256": item["configuration_sha256"],
                **item["preserved_evidence"],
            }
            for index, item in enumerate(results, start=1)
        ],
        "provenance": (
            "Independently verified preserved phases; software identities are "
            "observed declarations, not runtime attestations."
        ),
        "interpretation": (
            "Archive and log paths in the combined configuration are descriptive "
            "phase-local references, not a standalone runnable configuration. "
            "No physical SDR changes or deployment actions are performed."
        ),
    }


def main():
    """Write a new private crossover report outside both evidence packages."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase-a", required=True, type=Path)
    parser.add_argument("--phase-b", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        roots = [args.phase_a.resolve(strict=True), args.phase_b.resolve(strict=True)]
        output = args.output.expanduser().resolve()
        if any(output == root or root in output.parents for root in roots):
            raise ValueError("Report output must be outside preserved evidence")
        if output.exists():
            raise FileExistsError(output)
        result = evaluate_crossover(roots)
        runner = runpy.run_path(
            str(Path(__file__).with_name("evaluate-rtldavis-experiment.py"))
        )
        summary = io.StringIO()
        with redirect_stdout(summary):
            runner["print_report"](result)
            print("\n" + result["interpretation"])
            for phase in result["phase_evidence"]:
                print(phase["id"], "manifest SHA-256:", phase["manifest_sha256"])
        serialized = json.dumps(result, indent=2, allow_nan=False) + "\n"
        output.mkdir(mode=0o700)
        for name, content in (
            ("evaluation.json", serialized),
            ("summary.txt", summary.getvalue()),
        ):
            with private_open(output / name) as stream:
                stream.write(content)
        create_manifest(output)
        if not verify_manifest(output)["valid"]:
            raise ValueError("Crossover report integrity check failed")
        print(summary.getvalue(), end="")
        print("Crossover report:", output)
        print("Report manifest verification: PASS")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
        sqlite3.Error,
    ) as exc:
        print(f"Crossover evaluation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
