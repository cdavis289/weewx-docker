"""Offline tests for verified RTL-Davis experiment orchestration."""

# Standard Python Libraries
from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import runpy
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

# Third-Party Libraries
from rtldavis_experiment_manifest import create_manifest, verify_manifest
from rtldavis_experiment_package import evaluate_package

TOOLS = Path(__file__).resolve().parent
CROSSOVER = runpy.run_path(str(TOOLS / "evaluate-rtldavis-crossover.py"))
PROGRESS = runpy.run_path(str(TOOLS / "compare-rtldavis-progress.py"))
REPORT = runpy.run_path(str(TOOLS / "evaluate-rtldavis-package.py"))
RUN = runpy.run_path(str(TOOLS / "run-rtldavis-experiment.py"))


class OrchestrationTests(unittest.TestCase):
    """Use synthetic archives and logs, never live receivers."""

    def setUp(self):
        """Allocate isolated fixtures."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def package(self, name, start=0, end=10, swapped=False, change=None):
        """Create a manifested synthetic phase with matching provenance."""
        root = self.root / name
        root.mkdir()
        phase = {
            "id": name,
            "start": f"1970-01-01T00:{start:02d}:00Z",
            "end": f"1970-01-01T00:{end:02d}:00Z",
            "interval_minutes": 5,
        }
        for index, role in enumerate(("baseline", "candidate")):
            char = "ab"[index]
            phase[role] = {
                "sdr_serial": ("00000915", "00000433")[index ^ int(swapped)],
                "driver_revision": char * 40,
                "image_digest": "sha256:" + char * 64,
                "archive": f"{role}.sdb",
                "log": f"{role}.log",
            }
            with closing(sqlite3.connect(root / f"{role}.sdb")) as db:
                db.execute(
                    "CREATE TABLE archive (dateTime INTEGER PRIMARY KEY, "
                    "usUnits INTEGER, interval INTEGER, rxCheckPercent REAL)"
                )
                db.executemany(
                    "INSERT INTO archive VALUES (?, 1, 5, ?)",
                    [
                        (minute * 60, 99.9 - index * 0.1)
                        for minute in range(start + 5, end + 1, 5)
                    ],
                )
                db.commit()
            (root / f"{role}.log").touch()
        config = {
            "schema_version": 1,
            "experiment_id": "synthetic-test",
            "mode": "parallel",
            "phases": [phase],
            "thresholds": {},
        }
        if change is not None:
            change(config)
        provenance = {
            "schema_version": 1,
            "selected_start": phase["start"],
            "selected_end": phase["end"],
            "receivers": {
                role: {
                    "sdr_serial": phase[role]["sdr_serial"],
                    "driver_revision": phase[role]["driver_revision"],
                    "image_id": phase[role]["image_digest"],
                }
                for role in ("baseline", "candidate")
            },
        }
        collection = {
            "schema_version": 1,
            "start": phase["start"],
            "end": phase["end"],
            "coverage_target_met": False,
            "receivers": {
                role: {"capture_inventory": {}} for role in ("baseline", "candidate")
            },
        }
        for filename, data in (
            ("experiment.json", config),
            ("provenance.json", provenance),
            ("collection.json", collection),
        ):
            (root / filename).write_text(json.dumps(data), encoding="utf-8")
        create_manifest(root)
        return root

    def report(self, evidence, name):
        """Invoke the real report CLI entrypoint."""
        output = self.root / name
        argv = [
            "evaluate-rtldavis-package.py",
            "--evidence",
            str(evidence),
            "--output",
            str(output),
        ]
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
            self.assertEqual(REPORT["main"](), 0)
        return output

    def test_package(self):
        """Evaluate preserved databases without modifying their bytes."""
        root = self.package("a")
        result = evaluate_package(root)
        self.assertEqual(result["status"], "INSUFFICIENT DATA")
        self.assertEqual(result["phases"][0]["comparison"]["coverage"]["matched"], 2)
        self.assertEqual(result["preserved_evidence"]["verified_files"], 7)
        self.assertTrue(verify_manifest(root)["valid"])

    def test_tamper(self):
        """Reject changed evidence before evaluation."""
        root = self.package("a")
        (root / "baseline.log").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "integrity"):
            evaluate_package(root)

    def test_external_path(self):
        """Reject a manifest-valid config that refers outside saved evidence."""

        def change(config):
            config["phases"][0]["baseline"]["archive"] = "../external.sdb"

        root = self.package("a", change=change)
        with self.assertRaisesRegex(ValueError, "saved evidence only"):
            evaluate_package(root)

    def test_report_package(self):
        """Save private reports and preserve original evidence integrity."""
        root = self.package("a")
        output = self.report(root, "report")
        self.assertTrue(verify_manifest(root)["valid"])
        self.assertTrue(verify_manifest(output)["valid"])
        self.assertEqual(verify_manifest(output)["expected_files"], 2)
        for path in output.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_report_inside_evidence(self):
        """Prevent reports from invalidating input manifests."""
        root = self.package("a")
        argv = [
            "evaluate-rtldavis-package.py",
            "--evidence",
            str(root),
            "--output",
            str(root / "report"),
        ]
        with patch.object(sys, "argv", argv):
            self.assertEqual(REPORT["main"](), 1)
        self.assertTrue(verify_manifest(root)["valid"])

    def test_crossover(self):
        """Evaluate two genuine synthetic windows with exchanged assignments."""
        first = self.package("a")
        second = self.package("b", start=10, end=20, swapped=True)
        result = CROSSOVER["evaluate_crossover"]([first, second])
        self.assertEqual(result["experiment"]["mode"], "crossover")
        self.assertEqual(result["status"], "INSUFFICIENT DATA")
        self.assertEqual(len(result["phase_evidence"]), 2)
        self.assertAlmostEqual(result["crossover"]["equal_weight_rx_bias_pp"], -0.1)
        self.assertAlmostEqual(result["crossover"]["phase_difference_pp"], 0)
        for root in (first, second):
            self.assertTrue(verify_manifest(root)["valid"])
        output = self.root / "crossover-report"
        argv = [
            "evaluate-rtldavis-crossover.py",
            "--phase-a",
            str(first),
            "--phase-b",
            str(second),
            "--output",
            str(output),
        ]
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
            self.assertEqual(CROSSOVER["main"](), 0)
        self.assertTrue(verify_manifest(output)["valid"])

    def test_crossover_duplicate(self):
        """Reject repeated evidence roots."""
        first = self.package("a")
        with self.assertRaisesRegex(ValueError, "distinct"):
            CROSSOVER["evaluate_crossover"]([first, first])

    def test_crossover_overlap(self):
        """Reject overlapping experiment windows."""
        first = self.package("a")
        second = self.package("b", start=5, end=15, swapped=True)
        with self.assertRaisesRegex(ValueError, "non-overlapping"):
            CROSSOVER["evaluate_crossover"]([first, second])

    def test_crossover_unswapped(self):
        """Reject identical physical receiver assignments."""
        first = self.package("a")
        second = self.package("b", start=10, end=20)
        with self.assertRaisesRegex(ValueError, "exchange SDR"):
            CROSSOVER["evaluate_crossover"]([first, second])

    def test_crossover_software(self):
        """Reject a changed software identity across phases."""

        def change(config):
            config["phases"][0]["candidate"]["driver_revision"] = "f" * 40

        first = self.package("a")
        second = self.package("b", start=10, end=20, swapped=True, change=change)
        with self.assertRaisesRegex(ValueError, "software identities"):
            CROSSOVER["evaluate_crossover"]([first, second])

    def test_crossover_policy(self):
        """Reject incompatible acceptance thresholds."""

        def change(config):
            config["thresholds"]["min_matched_intervals"] = 10

        first = self.package("a")
        second = self.package("b", start=10, end=20, swapped=True, change=change)
        with self.assertRaisesRegex(ValueError, "policies"):
            CROSSOVER["evaluate_crossover"]([first, second])

    def test_progress(self):
        """Compare successive cumulative evaluations with stable assignments."""
        first = self.report(self.package("a"), "report-a")
        second = self.report(self.package("b", end=20), "report-b")
        result = PROGRESS["compare_progress"]([first, second])
        self.assertEqual(
            [
                item["metrics"]["matched_archive_intervals"]["value"]
                for item in result["reports"]
            ],
            [2, 4],
        )
        for paths in ([second, first], [first, first], [first]):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                PROGRESS["compare_progress"](paths)

    def test_progress_changed_receiver(self):
        """Reject cumulative comparisons across changed hardware assignments."""
        first = self.report(self.package("a"), "report-a")
        second = self.report(self.package("b", end=20, swapped=True), "report-b")
        with self.assertRaisesRegex(ValueError, "Receiver assignment changed"):
            PROGRESS["compare_progress"]([first, second])

    def test_progress_tamper(self):
        """Reject altered report bytes."""
        first = self.report(self.package("a"), "report-a")
        second = self.report(self.package("b", end=20), "report-b")
        (second / "summary.txt").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid report manifest"):
            PROGRESS["compare_progress"]([first, second])

    def test_run_orchestration(self):
        """Exercise run packaging using a fixture collector and real evaluator."""
        fixture = self.package("fixture")
        output = self.root / "run"

        def collect():
            target = Path(sys.argv[sys.argv.index("--output") + 1])
            shutil.copytree(fixture, target)
            return 0

        original_run_path = runpy.run_path

        def load(path):
            if Path(path).name == "collect-rtldavis-experiment.py":
                return {"main": collect}
            return original_run_path(path)

        argv = [
            "run-rtldavis-experiment.py",
            "--baseline",
            "a",
            "--candidate",
            "b",
            "--experiment-id",
            "synthetic-test",
            "--output",
            str(output),
        ]
        with (
            patch.object(sys, "argv", argv),
            patch("runpy.run_path", side_effect=load),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(RUN["main"](), 0)
        self.assertEqual(verify_manifest(output)["expected_files"], 11)
        for root in (output, output / "evidence", output / "report"):
            self.assertTrue(verify_manifest(root)["valid"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
