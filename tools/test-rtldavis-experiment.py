"""Offline regression tests for experiment configuration and evaluation."""

# Standard Python Libraries
from copy import deepcopy
import json
from pathlib import Path
import runpy
import sqlite3
import tempfile
import unittest

# Third-Party Libraries
from rtldavis_experiment_config import validate_experiment
from rtldavis_experiment_evaluation import evaluate

ROOT = Path(__file__).resolve().parent.parent
RUNNER = runpy.run_path(str(ROOT / "tools/evaluate-rtldavis-experiment.py"))
EXAMPLE = ROOT / "test-assets/rtldavis-testing/experiment.json.example"


def configuration():
    """Load a fresh example for each test."""
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def report():
    """Construct sufficient synthetic archive, RF and wind evidence."""
    groups = {}
    for group, counters in (
        ("receiver", ("sync_losses",)),
        (
            "radio",
            (
                "usb_dropped_blocks",
                "usb_zero_blocks",
                "usb_stream_restarts",
                "usb_reconnections",
                "usb_tune_errors",
            ),
        ),
        ("receiver_storage", ("write_failures", "dropped_captures")),
        ("gust_storage", ("write_failures", "dropped_captures")),
    ):
        groups[group] = {
            "summaries": 288,
            "nominal_coverage_percent": 100,
            "counter_totals": dict.fromkeys(counters, 0),
            "counter_observations": dict.fromkeys(counters, 288),
            "invalid_negative_deltas": {},
        }
    return {
        "coverage": {
            "expected": 288,
            "matched": 288,
            "baseline_records": 288,
            "candidate_records": 288,
        },
        "observations": {
            "rxCheckPercent": {
                "matched": {
                    "count": 288,
                    "candidate_mean": 99.8,
                    "bias": -0.1,
                }
            }
        },
        "rf_diagnostics": {
            role: {"log": {"groups": deepcopy(groups)}}
            for role in ("baseline", "candidate")
        },
        "wind_validation": {
            "candidate": {
                "unique_qualified_aligned_peak_mph": 30,
                "corroborated": {
                    "aligned_peak_mph": 30,
                    "pairs": {
                        "raw": {"count": 200, "mae": 1.2},
                        "corrected": {"count": 200, "mae": 0.5},
                    },
                },
            }
        },
    }


class ConfigurationTests(unittest.TestCase):
    """Reject invalid or ambiguous experiment declarations."""

    def test_example(self):
        """Validate the documented example and effective policy."""
        policy = validate_experiment(configuration())
        self.assertEqual(policy["min_matched_intervals"], 288)
        self.assertEqual(policy["min_rf_coverage_percent"], 95)

    def test_crossover(self):
        """Require exchanged physical SDRs and stable software."""
        for key, value in (
            ("sdr_serial", "00000001"),
            ("driver_revision", "f" * 40),
            ("image_digest", "sha256:" + "f" * 64),
        ):
            config = configuration()
            config["phases"][1]["candidate"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_experiment(config)

    def test_phase_boundaries(self):
        """Reject overlapping, naive and incomplete phase windows."""
        for start in (
            "2026-12-01T12:00:00Z",
            "2026-12-03T00:00:00",
            "2026-12-03T23:59:59Z",
        ):
            config = configuration()
            config["phases"][1]["start"] = start
            with self.subTest(start=start), self.assertRaises(ValueError):
                validate_experiment(config)

    def test_invalid_policy(self):
        """Reject unknown keys, booleans and invalid limits."""
        for overrides in (
            {"unknown": 1},
            {"min_matched_intervals": True},
            {"min_matched_intervals": 0},
            {"min_rf_coverage_percent": 101},
            {"max_usb_errors": 0.5},
            {"min_candidate_rx_percent": float("nan")},
        ):
            config = configuration()
            config["thresholds"] = overrides
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                validate_experiment(config)

    def test_duplicate_keys(self):
        """Reject ambiguous JSON and nonstandard numeric constants."""
        with self.assertRaises(ValueError):
            json.loads('{"a": 1, "a": 2}', object_pairs_hook=RUNNER["unique_object"])
        with self.assertRaises(ValueError):
            json.loads('{"a": NaN}', parse_constant=RUNNER["reject_constant"])


class EvaluationTests(unittest.TestCase):
    """Verify the distinction between observed failures and missing evidence."""

    def setUp(self):
        """Initialize the default experiment acceptance policy."""
        self.policy = validate_experiment(configuration())

    def test_pass(self):
        """Complete satisfactory evidence passes."""
        result = evaluate(report(), self.policy)
        self.assertEqual(result["status"], "PASS")

    def test_candidate5_policy_requires_timing(self):
        """Opt-in timing evidence cannot pass with legacy logs."""
        self.policy["min_timing_candidates"] = 100
        self.assertEqual(evaluate(report(), self.policy)["status"], "INSUFFICIENT DATA")

    def test_candidate5_policy_complete_and_inconsistent(self):
        """Complete counters pass; contradictory histograms fail."""
        self.policy["min_timing_candidates"] = 100
        data = report()
        log = data["rf_diagnostics"]["candidate"]["log"]
        log["timing"] = {"candidate_count": 100, "counter_consistent": True}
        for group, counters in (
            (
                "receiver",
                (
                    "timing_rejection_recovered",
                    "timing_rejection_missed",
                    "timing_rejection_unresolved",
                ),
            ),
            ("gust_storage", ("duplicate_receiver_triggers",)),
        ):
            item = log["groups"][group]
            item["counter_totals"].update(dict.fromkeys(counters, 0))
            item["counter_observations"].update(dict.fromkeys(counters, 288))
        self.assertEqual(evaluate(data, self.policy)["status"], "PASS")
        log["timing"]["counter_consistent"] = False
        self.assertEqual(evaluate(data, self.policy)["status"], "FAIL")

    def test_missing_rf(self):
        """Unavailable baseline diagnostics must not pass."""
        data = report()
        data["rf_diagnostics"].pop("baseline")
        result = evaluate(data, self.policy)
        self.assertEqual(result["sections"]["rf"]["status"], "INSUFFICIENT DATA")
        self.assertEqual(result["status"], "INSUFFICIENT DATA")

    def test_partial_counter(self):
        """A partially observed zero counter is insufficient evidence."""
        data = report()
        radio = data["rf_diagnostics"]["candidate"]["log"]["groups"]["radio"]
        radio["counter_observations"]["usb_tune_errors"] = 287
        self.assertEqual(evaluate(data, self.policy)["status"], "INSUFFICIENT DATA")

    def test_fault_with_missing_evidence(self):
        """An observed candidate fault dominates missing baseline evidence."""
        data = report()
        data["rf_diagnostics"].pop("baseline")
        receiver = data["rf_diagnostics"]["candidate"]["log"]["groups"]["receiver"]
        receiver["counter_totals"]["sync_losses"] = 1
        receiver["nominal_coverage_percent"] = 20
        self.assertEqual(evaluate(data, self.policy)["status"], "FAIL")

    def test_baseline_warning(self):
        """Observed baseline faults require review, not candidate rejection."""
        data = report()
        data["rf_diagnostics"]["baseline"]["log"]["groups"]["receiver"][
            "counter_totals"
        ]["sync_losses"] = 1
        self.assertEqual(evaluate(data, self.policy)["status"], "WARNING")

    def test_wind_evidence(self):
        """Low wind and zero raw MAE cannot establish improvement."""
        for peak, mae in ((16, 1.2), (30, 0)):
            data = report()
            wind = data["wind_validation"]["candidate"]
            wind["corroborated"]["aligned_peak_mph"] = peak
            wind["corroborated"]["pairs"]["raw"]["mae"] = mae
            self.assertEqual(evaluate(data, self.policy)["status"], "INSUFFICIENT DATA")

    def test_wind_regression(self):
        """Sufficient evidence of degraded calibration fails."""
        data = report()
        data["wind_validation"]["candidate"]["corroborated"]["pairs"]["corrected"][
            "mae"
        ] = 2
        self.assertEqual(evaluate(data, self.policy)["status"], "FAIL")

    def test_crossover_summary(self):
        """Report equally weighted phase biases without hiding missing values."""

        def phase(bias):
            return {
                "comparison": {
                    "observations": {"rxCheckPercent": {"matched": {"bias": bias}}}
                }
            }

        result = RUNNER["crossover_summary"]([phase(-0.2), phase(0.4)])
        self.assertAlmostEqual(result["equal_weight_rx_bias_pp"], 0.1)
        self.assertAlmostEqual(result["phase_difference_pp"], 0.6)
        result = RUNNER["crossover_summary"]([phase(None), phase(0.4)])
        self.assertIsNone(result["equal_weight_rx_bias_pp"])


class RunnerTests(unittest.TestCase):
    """Exercise actual read-only SQLite comparisons through the runner."""

    def test_read_only_experiment(self):
        """Resolve relative paths, preserve databases and report missing evidence."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = configuration()
            config["mode"] = "parallel"
            config["phases"] = config["phases"][:1]
            phase = config["phases"][0]
            phase["start"] = "1970-01-01T00:00:00Z"
            phase["end"] = "1970-01-01T00:10:00Z"
            originals = {}
            for role in ("baseline", "candidate"):
                receiver = phase[role]
                receiver["archive"] = f"{role}.sdb"
                receiver.pop("log")
                receiver.pop("data_dir")
                path = root / receiver["archive"]
                connection = sqlite3.connect(path)
                try:
                    with connection:
                        connection.execute(
                            "CREATE TABLE archive (dateTime INTEGER PRIMARY KEY, "
                            "usUnits INTEGER, interval INTEGER, rxCheckPercent REAL)"
                        )
                        connection.executemany(
                            "INSERT INTO archive VALUES (?, ?, ?, ?)",
                            [(300, 1, 5, 99.9), (600, 1, 5, 99.9)],
                        )
                finally:
                    connection.close()
                originals[path] = path.read_bytes()
            result = RUNNER["run_experiment"](config, root)
            self.assertEqual(result["status"], "INSUFFICIENT DATA")
            self.assertEqual(
                result["phases"][0]["comparison"]["coverage"]["matched"], 2
            )
            self.assertEqual(result["experiment"], config)
            for path, contents in originals.items():
                self.assertEqual(path.read_bytes(), contents)


if __name__ == "__main__":
    unittest.main(verbosity=2)
