#!/usr/bin/env python3
"""Evaluate a versioned RTL-Davis experiment using read-only host inputs."""

# Standard Python Libraries
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import sqlite3
import statistics

# Third-Party Libraries
from rtldavis_experiment_config import timestamp, validate_experiment
from rtldavis_experiment_evaluation import evaluate, verdict


def unique_object(pairs):
    """Reject duplicate JSON keys rather than silently changing policy."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def reject_constant(value):
    """Reject nonstandard JSON numeric constants."""
    raise ValueError(f"Invalid JSON constant: {value}")


def input_path(root, receiver, key):
    """Resolve supplied paths relative to the experiment configuration."""
    value = receiver.get(key)
    return (root / value).resolve() if value is not None else None


def crossover_summary(phases):
    """Summarize per-phase RX differences without weighting by phase length.

    The equal-weight mean is descriptive only; time-varying conditions and
    hardware/software interactions are not controlled by this calculation.
    """
    biases = [
        phase["comparison"]["observations"]["rxCheckPercent"]["matched"]["bias"]
        for phase in phases
    ]
    return {
        "phase_rx_bias_pp": biases,
        "equal_weight_rx_bias_pp": (
            statistics.fmean(biases) if all(x is not None for x in biases) else None
        ),
        "phase_difference_pp": (
            biases[1] - biases[0] if all(x is not None for x in biases) else None
        ),
        "interpretation": "Descriptive crossover result; not a causal hardware estimate.",
    }


def run_experiment(config, root):
    """Execute all declared phases and preserve raw comparisons and verdicts."""
    policy = validate_experiment(config)
    comparison = runpy.run_path(str(Path(__file__).with_name("compare-rtldavis.py")))
    phases = []
    for phase in config["phases"]:
        baseline, candidate = phase["baseline"], phase["candidate"]
        report = comparison["compare"](
            input_path(root, baseline, "archive"),
            input_path(root, candidate, "archive"),
            timestamp(phase["start"]),
            timestamp(phase["end"]),
            phase["interval_minutes"],
            wind_validation=True,
            indexed_log=(
                input_path(root, candidate, "log")
                if config.get("indexed_gust")
                else None
            ),
        )
        comparison["add_rf_report"](
            report,
            input_path(root, baseline, "log"),
            input_path(root, candidate, "log"),
            input_path(root, baseline, "data_dir"),
            input_path(root, candidate, "data_dir"),
        )
        assessment = evaluate(report, policy)
        phases.append(
            {
                "id": phase["id"],
                "status": assessment["status"],
                "evaluation": assessment,
                "comparison": report,
            }
        )
    result = {
        "schema_version": 1,
        "experiment": config,
        "configuration_directory": str(root.resolve()),
        "effective_thresholds": policy,
        "provenance": "Receiver identities are operator-declared, not runtime verified.",
        "status": verdict(phases),
        "phases": phases,
    }
    if config["mode"] == "crossover":
        result["crossover"] = crossover_summary(phases)
    return result


def print_report(result):
    """Print individual advisory results without hiding incomplete evidence."""
    print(f"Experiment: {result['experiment']['experiment_id']}")
    print(f"Overall advisory verdict: {result['status']}")
    for phase in result["phases"]:
        print(f"\nPhase {phase['id']}: {phase['status']}")
        for name, section in phase["evaluation"]["sections"].items():
            print(f"  {name}: {section['status']}")
            for rule in section["checks"]:
                value = rule["value"]
                observed = "n/a" if value is None else f"{value:.6g}"
                print(
                    f"    {rule['status']}: {rule['name']} = {observed}; "
                    f"required {rule['operator']} {rule['threshold']}"
                )
    if "crossover" in result:
        print(f"\nCrossover: {json.dumps(result['crossover'])}")
    print("\nAdvisory only; no deployment actions taken.")


def main():
    """Read an experiment configuration and optionally export the full report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    try:
        source = args.config.resolve(strict=True)
        raw = source.read_bytes()
        config = json.loads(
            raw, object_pairs_hook=unique_object, parse_constant=reject_constant
        )
        result = run_experiment(config, source.parent)
        result["configuration_sha256"] = hashlib.sha256(raw).hexdigest()
        print_report(result)
        if args.json is not None:
            serialized = json.dumps(result, indent=2, allow_nan=False)
            with args.json.open("x", encoding="utf-8") as stream:
                stream.write(serialized + "\n")
    except (OSError, ValueError, OverflowError, sqlite3.Error) as error:
        parser.exit(1, f"Experiment failed: {error}\n")


if __name__ == "__main__":
    main()
