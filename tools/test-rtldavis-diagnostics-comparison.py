"""Offline tests for extended wind and RF diagnostic comparisons."""

# Standard Python Libraries
from pathlib import Path
import statistics
import tempfile
import unittest

# Third-Party Libraries
from rtldavis_rf_comparison import TIMING_BUCKETS, analyze_log, capture_inventory
from rtldavis_wind_comparison import WIND_FIELDS, analyze, calibration


def normalize(field, value, units):
    """Identity conversion for US-unit synthetic fixtures."""
    return value


def describe(values):
    """Minimal statistics callback for synthetic fixtures."""
    return {"count": len(values), "mean": statistics.fmean(values) if values else None}


def wind_row(timestamp=540, age=60, span=599, samples=198):
    """Construct a complete wind validation observation."""
    return {
        "usUnits": 1,
        "windGust10": 10,
        "windGust10Raw": 9,
        "windGust10RxAtIss": 10.5,
        "windGust10Rx": 12,
        "windGust10Timestamp": timestamp,
        "windGust10Age": age,
        "windGust10RxSpanAtIss": span,
        "windGust10RxSamplesAtIss": samples,
    }


class WindTests(unittest.TestCase):
    """Verify calibration and archive quality analysis."""

    def test_calibration(self):
        """Compare paired errors with the same receiver reference."""
        rows = [
            {"windGust10Raw": 9, "windGust10": 10, "windGust10RxAtIss": 10},
            {"windGust10Raw": 9, "windGust10": 10, "windGust10RxAtIss": 9},
            {"windGust10Raw": 9, "windGust10": 9, "windGust10RxAtIss": 10},
        ]
        result = calibration(rows)
        self.assertEqual(result["improved"], 1)
        self.assertEqual(result["degraded"], 1)
        self.assertEqual(result["equal"], 1)
        self.assertAlmostEqual(result["raw"]["mae"], 2 / 3)
        self.assertAlmostEqual(result["corrected"]["mae"], 2 / 3)

    def test_quality(self):
        """Separate warm-up, stale and missing metadata."""
        records = {
            600: wind_row(),
            900: wind_row(840, span=330, samples=109),
            1200: wind_row(1000, age=200),
            1500: wind_row(1510),
            1800: wind_row(1740, samples=None),
        }
        result = analyze(WIND_FIELDS, records, normalize, describe)
        self.assertEqual(result["all_pairs"]["raw"]["count"], 5)
        self.assertEqual(result["quality_filtered"]["raw"]["count"], 1)
        self.assertEqual(result["excluded_pairs"], 4)
        self.assertEqual(
            result["quality_flags"],
            {
                "missing_metadata": 1,
                "short_history": 1,
                "low_sample_count": 1,
                "stale_or_negative_age": 1,
                "invalid_timestamp": 1,
            },
        )

    def test_duplicate_iss(self):
        """Do not count repeated qualified report timestamps twice."""
        records = {600: wind_row(), 660: wind_row(age=120)}
        result = analyze(WIND_FIELDS, records, normalize, describe)
        self.assertEqual(result["quality_filtered"]["raw"]["count"], 2)
        self.assertEqual(result["unique_qualified_iss_reports"]["raw"]["count"], 1)
        self.assertEqual(result["repeated_qualified_reports"], 1)

    def test_corroborated_wind(self):
        """A 163 mph receiver spike cannot qualify against calm baseline wind."""
        normal = wind_row()
        spike = wind_row(840)
        spike["windGust10RxAtIss"] = 163.25
        records = {600: normal, 900: spike}
        baseline = {
            300: {"usUnits": 1, "windGust": 3},
            600: {"usUnits": 1, "windGust": 11},
            900: {"usUnits": 1, "windGust": 5},
        }
        result = analyze(
            WIND_FIELDS, records, normalize, describe, baseline=baseline
        )
        self.assertEqual(result["unique_qualified_aligned_peak_mph"], 163.25)
        screened = result["corroborated"]
        self.assertEqual(screened["aligned_peak_mph"], 10.5)
        self.assertEqual(screened["excluded_disagreement"], 1)
        self.assertEqual(screened["pairs"]["raw"]["count"], 1)

    def test_alignment(self):
        """Preserve signed alignment errors and age consistency."""
        result = analyze(WIND_FIELDS, {600: wind_row()}, normalize, describe)
        self.assertEqual(result["current_minus_aligned_receiver"]["mae"], 1.5)
        self.assertEqual(
            result["archive_end_minus_iss_timestamp_minus_age_seconds"]["mean"], 0
        )

    def test_unavailable(self):
        """Unsupported fields must not become zero observations."""
        result = analyze([], {600: {"usUnits": 1}}, normalize, describe)
        self.assertFalse(result["available"])
        self.assertIsNone(result["fields"]["windGust10"]["null"])
        self.assertIsNone(result["all_pairs"]["raw"]["mae"])

    def test_invalid_threshold(self):
        """Reject impossible advisory thresholds."""
        with self.assertRaises(ValueError):
            analyze([], {}, normalize, describe, min_span=601)


class RFTests(unittest.TestCase):
    """Verify log availability, aggregation and retained-file inventory."""

    def setUp(self):
        """Create isolated temporary files."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def log(self, lines):
        """Write a synthetic timestamped log."""
        path = self.root / "receiver.log"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_missing_logs(self):
        """Missing and empty logs have unavailable metrics."""
        for path in (None, self.log([])):
            report = analyze_log(path, 0, 900)
            self.assertFalse(report["available"])
            self.assertIsNone(report["accepted_frame_ratio_percent"])
            self.assertIn("receiver", report["missing_standard_groups"])

    def test_counters(self):
        """Aggregate interval deltas, not differences of deltas."""
        path = self.log(
            [
                "1970-01-01T00:05:00Z RF diagnostics receiver interval=300s counters={'accepted': 99, 'missed_predictions': 1}",
                "1970-01-01T00:10:00Z RF diagnostics receiver interval=300s counters={'accepted': 100, 'missed_predictions': 0}",
                "1970-01-01T00:10:00Z RF diagnostics radio max_queue_depth=4",
                "1970-01-01T00:15:00Z RF diagnostics radio max_queue_depth=2",
                "1970-01-01T00:15:00Z RF health connected=True locked=True syncing=False",
            ]
        )
        report = analyze_log(path, 0, 900)
        item = report["groups"]["receiver"]
        self.assertEqual(item["counter_totals"]["accepted"], 199)
        self.assertEqual(item["counter_totals"]["missed_predictions"], 1)
        self.assertAlmostEqual(item["nominal_coverage_percent"], 200 / 3)
        self.assertEqual(item["largest_summary_gap_seconds"], 300)
        self.assertEqual(report["accepted_frame_ratio_percent"], 99.5)
        self.assertEqual(report["max_reported_queue_depth"], 4)
        self.assertEqual(report["health_states"]["locked"], {"True": 1})

    def test_invalid_and_duplicate(self):
        """Exclude duplicates, overlap, negative deltas and bad counters."""
        line = "1970-01-01T00:05:00Z RF diagnostics receiver interval=300s counters={'accepted': 100, 'missed_predictions': 0}"
        path = self.log(
            [
                line,
                line,
                line.replace("00:05:00", "00:06:00"),
                "1970-01-01T00:10:00Z RF diagnostics receiver interval=300s counters={'accepted': 99, 'missed_predictions': -1}",
                "1970-01-01T00:15:00Z RF diagnostics receiver interval=300s counters={'accepted': True}",
            ]
        )
        report = analyze_log(path, 0, 900)
        self.assertEqual(report["duplicate_summaries"], 1)
        self.assertEqual(report["overlapping_summaries"], 1)
        self.assertEqual(report["negative_counter_deltas"], 1)
        self.assertEqual(report["malformed_lines"], 1)
        self.assertEqual(report["paired_receiver_summaries"], 1)
        self.assertEqual(report["accepted_frame_ratio_percent"], 100)

    def test_boundaries(self):
        """Exclude out-of-window and partial nominal summaries."""
        path = self.log(
            [
                "1970-01-01T00:05:00Z RF diagnostics receiver interval=300s counters={'accepted': 100}",
                "1970-01-01T00:10:00Z RF diagnostics receiver interval=300s counters={'accepted': 99}",
                "1970-01-01T00:15:00Z RF diagnostics receiver interval=300s counters={'accepted': 98}",
            ]
        )
        report = analyze_log(path, 1, 600)
        self.assertEqual(report["excluded_boundary_summaries"], 1)
        self.assertEqual(
            report["groups"]["receiver"]["counter_totals"], {"accepted": 99}
        )
        self.assertIsNone(report["accepted_frame_ratio_percent"])

    def test_candidate5_timing(self):
        """Read exact candidate 5 counter names and disjoint histograms."""
        counters = {
            f"timing_{kind}_le_{bucket}_ms": 0
            for kind in ("accepted", "rejected")
            for bucket in TIMING_BUCKETS
        }
        counters.update(
            {
                "timing_accepted_le_25_ms": 98,
                "timing_accepted_le_100_ms": 1,
                "timing_rejected_le_300_ms": 1,
                "timing_shadow_over_50_ms": 2,
                "timing_shadow_over_100_ms": 1,
                "timing_shadow_over_150_ms": 1,
                "timing_shadow_over_300_ms": 0,
                "timing_early_suppressed": 1,
                "timing_late_suppressed": 0,
                "timing_rejection_recovered": 1,
                "timing_rejection_missed": 0,
                "timing_rejection_unresolved": 0,
            }
        )
        path = self.log(
            [
                "1970-01-01T00:05:00Z RF diagnostics receiver "
                f"interval=300s counters={counters}",
                "1970-01-01T00:05:00Z RF diagnostics gust_storage "
                "interval=300s counters={'duplicate_receiver_triggers': 3}",
            ]
        )
        timing = analyze_log(path, 0, 300)["timing"]
        self.assertEqual(timing["candidate_count"], 100)
        self.assertEqual(timing["counts"], {"accepted": 99, "rejected": 1})
        self.assertTrue(timing["counter_consistent"])
        self.assertEqual(timing["slot_outcomes"]["recovered"], 1)
        self.assertEqual(timing["duplicate_receiver_gust_triggers"], 3)
        self.assertEqual(timing["accepted_percentile_upper_bin_ms"]["p99"], "100")

    def test_legacy_timing_is_missing(self):
        """Legacy early-only counters cannot imply a zero symmetric histogram."""
        path = self.log(
            [
                "1970-01-01T00:05:00Z RF diagnostics receiver "
                "interval=300s counters={'timing_early_suppressed': 0}",
            ]
        )
        timing = analyze_log(path, 0, 300)["timing"]
        self.assertFalse(timing["available"])
        self.assertIsNone(timing["candidate_count"])
        self.assertIsNone(timing["late_rejections"])
        self.assertIsNone(timing["duplicate_receiver_gust_triggers"])

    def test_captures(self):
        """Count only matching retained regular files inside the window."""
        receiver = self.root / "receiver-diagnostics"
        receiver.mkdir()
        good = receiver / "receiver-19700101T000500Z-abcdef123456.json"
        good.write_text("{}", encoding="utf-8")
        (receiver / "phase-c-19700101T000500Z-abcdef123456.json").write_text(
            "{}", encoding="utf-8"
        )
        (receiver / "receiver-19700101T001500Z-abcdef123456.json").write_text(
            "{}", encoding="utf-8"
        )
        (receiver / "other.json").write_text("{}", encoding="utf-8")
        (receiver / "receiver-19700101T000501Z-abcdef123456.json").symlink_to(good)
        report = capture_inventory(self.root, 0, 600)
        self.assertEqual(report["receiver"]["retained"], 1)
        self.assertEqual(report["receiver"]["retained_bytes"], 2)
        self.assertEqual(report["phase_c"]["retained"], 1)
        self.assertEqual(report["gust"]["status"], "directory_missing")
        self.assertIsNone(report["gust"]["retained"])
        gust = self.root / "gust-diagnostics"
        gust.mkdir()
        (gust / "gust-19700101T000500123456Z-123456.json").write_text(
            "{}", encoding="utf-8"
        )
        self.assertEqual(capture_inventory(self.root, 0, 600)["gust"]["retained"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
