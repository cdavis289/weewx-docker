"""Collect and evaluate a parallel RTL-Davis experiment in one command."""

# Standard Python Libraries
import argparse
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

# Third-Party Libraries
from rtldavis_experiment_manifest import create_manifest, verify_manifest


def main():
    """Create separate preserved evidence and verified report packages."""
    parser = argparse.ArgumentParser(description=__doc__)
    for role in ("baseline", "candidate"):
        parser.add_argument(f"--{role}", required=True)
        parser.add_argument(f"--{role}-archive")
        parser.add_argument(f"--{role}-log")
    parser.add_argument("--experiment-id", required=True)
    parser.add_argument("--phase-id", default="parallel")
    parser.add_argument("--start", default="auto")
    parser.add_argument("--end")
    parser.add_argument("--indexed-gust", action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        output = args.output.expanduser().absolute()
        output.mkdir(mode=0o700)
        tools = Path(__file__).resolve().parent
        collector = runpy.run_path(str(tools / "collect-rtldavis-experiment.py"))
        evaluator = runpy.run_path(str(tools / "evaluate-rtldavis-package.py"))
        command = [
            str(tools / "collect-rtldavis-experiment.py"),
            "--preserve-evidence",
            "--output",
            str(output / "evidence"),
        ]
        for name in (
            "baseline",
            "candidate",
            "baseline_archive",
            "candidate_archive",
            "baseline_log",
            "candidate_log",
            "experiment_id",
            "phase_id",
            "start",
            "end",
        ):
            value = getattr(args, name)
            if value is not None:
                command.extend(["--" + name.replace("_", "-"), value])
        if args.indexed_gust:
            command.append("--indexed-gust")
        with patch.object(sys, "argv", command):
            if collector["main"]() != 0:
                raise ValueError("Evidence collection failed")
        with patch.object(
            sys,
            "argv",
            [
                str(tools / "evaluate-rtldavis-package.py"),
                "--evidence",
                str(output / "evidence"),
                "--output",
                str(output / "report"),
            ],
        ):
            if evaluator["main"]() != 0:
                raise ValueError("Package evaluation failed")
        create_manifest(output)
        if not verify_manifest(output)["valid"]:
            raise ValueError("Run manifest verification failed")
        print("Completed experiment run:", output)
        print("Run manifest verification: PASS")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Experiment run failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
