"""Evaluate a preserved RTL-Davis package and export separate reports."""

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
from rtldavis_experiment_manifest import create_manifest, verify_manifest
from rtldavis_experiment_package import evaluate_package
from rtldavis_experiment_recovery import private_open


def main():
    """Evaluate a verified package without modifying its evidence directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        evidence = args.evidence.expanduser().resolve(strict=True)
        output = args.output.expanduser().resolve()
        if output == evidence or evidence in output.parents:
            raise ValueError("Report directory must be outside preserved evidence")
        if output.exists():
            raise FileExistsError(output)
        result = evaluate_package(evidence)
        runner = runpy.run_path(
            str(Path(__file__).with_name("evaluate-rtldavis-experiment.py"))
        )
        summary = io.StringIO()
        with redirect_stdout(summary):
            runner["print_report"](result)
            print("\nEvidence manifest: verified before and after evaluation")
            print("Manifest SHA-256:", result["preserved_evidence"]["manifest_sha256"])
            print(
                "RF collection target met:",
                result["preserved_evidence"]["collection_coverage_target_met"],
            )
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
            raise ValueError("Report manifest verification failed")
        print(summary.getvalue(), end="")
        print("Report package:", output)
        print("Report manifest verification: PASS")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
        sqlite3.Error,
    ) as exc:
        print(f"Package evaluation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
