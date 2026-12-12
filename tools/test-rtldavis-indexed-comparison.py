"""Regression tests for natural-weather indexed gust comparison."""

# Standard Python Libraries
from contextlib import redirect_stdout
import csv
import io
from pathlib import Path
import tempfile
import unittest

# Third-Party Libraries
from rtldavis_indexed_comparison import analyze, read_shadow, write_interval_csv
from rtldavis_terminal_report import indexed_report


def shadow(end=600, receiver=2.0, iss=None):
    """Construct an observer log payload."""
    return {
        "archive_end": end,
        "interval_seconds": 300,
        "receiver_mph": receiver,
        "eligible_iss_mph": iss,
        "indexed_mph": receiver if iss is None else max(receiver, iss),
        "samples": 99,
        "max_gap_seconds": 6.0,
        "coverage_proxy": True,
        "recovered": iss is not None and iss > receiver,
        "eligible": int(iss is not None),
        "historical": 4 if iss is None else 0,
        "ambiguous": 0,
        "invalid": 0,
    }


class IndexedTests(unittest.TestCase):
    """Verify boundaries, quality, duplicates and matched metrics."""

    def setUp(self):
        """Create disposable log fixture."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.log = Path(directory.name) / "candidate.log"

    def write(self, *rows):
        """Write log lines with a deliberately delayed delivery timestamp."""
        self.log.write_text(
            "".join(
                f"1970-01-01T00:30:00Z Wind indexed gust shadow {row!r}\n"
                for row in rows
            ),
            encoding="utf-8",
        )

    def test_boundary_duplicates(self):
        """Use archive end and reject conflicting duplicate observations."""
        self.write(shadow(300), shadow(), shadow(), shadow(900), shadow(900, 4))
        rows, quality = read_shadow(self.log, 300, 900, 300)
        self.assertEqual(set(rows), {600})
        self.assertEqual(quality["duplicates"], 1)
        self.assertEqual(quality["conflicting_archives"], 1)

    def test_metrics(self):
        """Use paired qualified samples without treating uplift as truth."""
        self.write(shadow(), shadow(900, 2, 3))
        baseline = {
            600: {"windGust": 3, "rxCheckPercent": 100, "usUnits": 1},
            900: {"windGust": 3, "rxCheckPercent": 90, "usUnits": 1},
        }
        candidate = {
            600: {"windGust": 3, "rxCheckPercent": 100, "usUnits": 1},
            900: {"windGust": 3, "rxCheckPercent": 100, "usUnits": 1},
        }
        result = analyze(
            self.log,
            300,
            900,
            300,
            baseline,
            candidate,
            lambda field, value, units: value,
        )
        self.assertEqual(result["all_shadow"]["uplift_archives"], 1)
        self.assertEqual(result["qualified_matched"]["archives"], 1)
        metrics = result["agreement"]["qualified"]["versus_candidate_receiver"]
        self.assertEqual(metrics["algorithms"]["indexed_mph"]["mae"], 0)
        self.assertEqual(metrics["algorithms"]["production_gust_mph"]["rmse"], 1)
        self.assertEqual(metrics["reduction_vs"]["production_gust_mph"]["mae"], 100)
        self.assertEqual(result["wind_strength"]["0-10"]["summary"]["archives"], 1)
        self.assertEqual(result["wind_strength"]["10-15"]["summary"]["archives"], 0)
        empty = result["wind_strength"]["10-15"]["agreement"]["reduction_vs"]
        self.assertIsNone(empty["production_gust_mph"]["mae"])
        output = io.StringIO()
        with redirect_stdout(output):
            indexed_report(result, False)
        self.assertIn("INDEXED GUST ATTRIBUTION", output.getvalue())
        self.assertIn("100.00%", output.getvalue())
        path = self.log.with_suffix(".csv")
        write_interval_csv(path, result)
        with path.open(encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["indexed_mph"], "2.0")
        with self.assertRaises(FileExistsError):
            write_interval_csv(path, result)

    def test_missing_and_malformed(self):
        """Do not fill missing evidence with zeros."""
        self.write({"archive_end": 600})
        result = analyze(
            self.log,
            300,
            600,
            300,
            {600: {}},
            {600: {}},
            lambda field, value, units: value,
        )
        self.assertEqual(result["missing_shadow_for_matched"], 1)
        self.assertEqual(result["log_quality"]["malformed"], 1)
        self.assertIsNone(
            result["agreement"]["qualified"]["versus_candidate_receiver"]["algorithms"][
                "indexed_mph"
            ]["mae"]
        )


if __name__ == "__main__":
    unittest.main()
