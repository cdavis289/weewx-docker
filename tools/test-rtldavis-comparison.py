"""Offline regression tests for archive comparison."""

# Standard Python Libraries
from contextlib import closing, redirect_stdout
import csv
import hashlib
import io
import json
from pathlib import Path
import runpy
import sqlite3
import tempfile
import unittest

tool = runpy.run_path("tools/compare-rtldavis.py")


class ComparisonTests(unittest.TestCase):
    """Exercise archive comparison using independent SQLite fixtures."""

    def setUp(self):
        """Create disposable archive paths."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.baseline = self.root / "baseline.sdb"
        self.candidate = self.root / "candidate.sdb"

    def archive(self, path, rows, extra=""):
        """Create a minimal archive with optional additional columns."""
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(  # nosec B608
                "CREATE TABLE archive (dateTime INTEGER PRIMARY KEY, "
                "usUnits INTEGER, interval INTEGER, rxCheckPercent REAL, "
                "outTemp REAL, windSpeed REAL, windDir REAL, rain REAL" + extra + ")"
            )
            connection.executemany(
                "INSERT INTO archive VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def test_window_and_missing(self):
        """Exclude partial intervals and distinguish missing records and NULLs."""
        self.archive(
            self.baseline,
            [
                (300, 1, 5, 0, 50, 1, 359, 0),
                (600, 1, 5, 99, 50, 1, 359, 0),
                (900, 1, 5, None, 50, 1, 359, 0),
                (1500, 1, 5, 100, 50, 1, 359, 0),
            ],
        )
        self.archive(
            self.candidate,
            [
                (600, 1, 5, 100, 50, 1, 1, 0),
                (900, 1, 5, 98, 50, 1, 1, 0),
                (1200, 1, 5, 99, 50, 1, 1, 0),
            ],
        )
        before = [
            hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (self.baseline, self.candidate)
        ]
        report = tool["compare"](self.baseline, self.candidate, 1, 1801, 5)
        self.assertEqual(
            report["coverage"],
            {
                "expected": 5,
                "baseline_records": 3,
                "candidate_records": 3,
                "matched": 2,
                "baseline_missing": 2,
                "candidate_missing": 2,
                "both_missing": 1,
                "baseline_only": 1,
                "candidate_only": 1,
            },
        )
        rx = report["observations"]["rxCheckPercent"]
        self.assertEqual(rx["baseline"]["null"], 1)
        self.assertEqual(rx["matched"]["count"], 1)
        self.assertEqual(rx["matched"]["candidate_better"], 1)
        self.assertEqual(rx["matched"]["bias"], 1)
        self.assertEqual(report["observations"]["windDir"]["matched"]["bias"], 2)
        self.assertFalse(report["observations"]["UV"]["baseline"]["supported"])
        self.assertEqual(
            before,
            [
                hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (self.baseline, self.candidate)
            ],
        )

    def test_normalization(self):
        """Normalize WeeWX metric and metricwx observations into US units."""
        normalize = tool["normalize"]
        for units, speed, rain in ((16, 16.09344, 2.54), (17, 4.4704, 25.4)):
            with self.subTest(units=units):
                self.assertAlmostEqual(normalize("windSpeed", speed, units), 10)
                self.assertAlmostEqual(normalize("rain", rain, units), 1)
                self.assertAlmostEqual(normalize("rainRate", rain, units), 1)
                self.assertAlmostEqual(normalize("outTemp", 10, units), 50)
                self.assertAlmostEqual(
                    normalize("barometer", 1013.25, units), 29.9213, places=3
                )
                self.assertEqual(normalize("rxCheckPercent", 99, units), 99)
                self.assertIsNone(normalize("rain", None, units))

    def test_rx_comparison(self):
        """Compare only available paired observations."""
        result = tool["compare_field"](
            "rxCheckPercent",
            {1: 99, 2: 100, 3: 100, 4: None, 5: 98},
            {1: 100, 2: 98, 3: 100, 4: 100, 6: 99},
        )
        matched = result["matched"]
        self.assertEqual(matched["count"], 3)
        self.assertEqual(matched["candidate_better"], 1)
        self.assertEqual(matched["baseline_better"], 1)
        self.assertEqual(matched["equal"], 1)
        self.assertAlmostEqual(matched["bias"], -1 / 3)
        self.assertEqual(matched["mae"], 1)
        self.assertEqual(matched["max_abs_difference"], 2)

    def test_unsupported_field(self):
        """Distinguish an unsupported field from a supported NULL field."""
        result = tool["compare_field"]("UV", None, {1: None})
        self.assertFalse(result["baseline"]["supported"])
        self.assertIsNone(result["baseline"]["null"])
        self.assertTrue(result["candidate"]["supported"])
        self.assertEqual(result["candidate"]["null"], 1)
        self.assertIsNone(result["matched"]["bias"])

    def test_time(self):
        """Require explicit timezone offsets and align timestamps."""
        self.assertEqual(tool["parse_time"]("1970-01-01T00:05:00Z"), 300)
        self.assertEqual(tool["parse_time"]("1969-12-31T16:05:00-08:00"), 300)
        with self.assertRaises(ValueError):
            tool["parse_time"]("2026-12-03T13:05:18")

    def test_bad_metadata(self):
        """Reject unsupported interval lengths, timestamps and units."""
        for timestamp, units, interval in ((301, 1, 5), (300, 1, 10), (300, 0, 5)):
            with self.subTest(timestamp=timestamp, units=units, interval=interval):
                self.candidate.unlink(missing_ok=True)
                self.archive(
                    self.candidate,
                    [(timestamp, units, interval, 99, 50, 1, 0, 0)],
                )
                with closing(sqlite3.connect(self.candidate)) as connection:
                    connection.row_factory = sqlite3.Row
                    with self.assertRaises(ValueError):
                        tool["read_archive"](connection, 0, 600, 5)

    def test_read_only(self):
        """Reject writes and avoid creating nonexistent archives."""
        with self.assertRaises(FileNotFoundError):
            tool["open_archive"](self.baseline)
        self.assertFalse(self.baseline.exists())
        self.archive(self.baseline, [(300, 1, 5, 99, 50, 1, 0, 0)])
        connection = tool["open_archive"](self.baseline)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("DELETE FROM archive")
        finally:
            connection.close()

    def test_csv(self):
        """Export summaries without overwriting an existing output."""
        rows = [(300, 1, 5, 99, 50, 1, 0, 0)]
        self.archive(self.baseline, rows)
        self.archive(self.candidate, rows)
        report = tool["compare"](self.baseline, self.candidate, 0, 300, 5)
        path = self.root / "report.csv"
        tool["write_csv"](path, report)
        with path.open(encoding="utf-8", newline="") as stream:
            results = list(csv.DictReader(stream))
        self.assertEqual(len(results), len(tool["FIELDS"]))
        self.assertEqual(results[0]["matched_count"], "1")
        with self.assertRaises(FileExistsError):
            tool["write_csv"](path, report)

    def test_terminal_formats(self):
        """Keep all output modes read-only and distinguish zero from missing."""
        rows = [(300, 1, 5, 99, 50, 1, 0, 0)]
        self.archive(self.baseline, rows)
        self.archive(self.candidate, rows)
        report = tool["compare"](self.baseline, self.candidate, 0, 300, 5)
        before = json.dumps(report, sort_keys=True)
        for mode in ("table", "detailed", "legacy"):
            with self.subTest(mode=mode):
                stream = io.StringIO()
                with redirect_stdout(stream):
                    tool["print_report"](report, mode)
                output = stream.getvalue()
                if mode == "legacy":
                    self.assertIn("=== RTL-Davis archive comparison ===", output)
                else:
                    self.assertIn("ARCHIVE COVERAGE", output)
                    self.assertIn("N/A", output)
                    self.assertNotIn("\\x1b", output)
                if mode == "detailed":
                    self.assertIn("DETAIL: OBSERVATIONS", output)
                self.assertEqual(json.dumps(report, sort_keys=True), before)

    def test_terminal_display_options(self):
        """Display a named timezone and labels without mutating exports."""
        rows = [(300, 1, 5, 99, 50, 1, 0, 0)]
        self.archive(self.baseline, rows)
        self.archive(self.candidate, rows)
        report = tool["compare"](self.baseline, self.candidate, 0, 300, 5)
        before = json.dumps(report, sort_keys=True)
        stream = io.StringIO()
        with redirect_stdout(stream):
            tool["print_report"](
                report, "table", "America/Los_Angeles", ("Production", "Test")
            )
        output = stream.getvalue()
        self.assertIn("1969-12-31 16:00:00 PST -0800", output)
        self.assertIn("Duration: 5 minutes", output)
        self.assertIn("COMPARISON SUMMARY", output)
        self.assertIn("Production", output)
        self.assertIn("Temperature", output)
        self.assertEqual(json.dumps(report, sort_keys=True), before)

    def test_same_archive(self):
        """Reject comparisons against the same database."""
        self.archive(self.baseline, [(300, 1, 5, 99, 50, 1, 0, 0)])
        with self.assertRaises(ValueError):
            tool["compare"](self.baseline, self.baseline, 0, 300, 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
