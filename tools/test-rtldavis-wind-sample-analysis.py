"""Regression tests for triggered wind sample capture analysis."""

# Standard Python Libraries
import unittest

# Third-Party Libraries
from rtldavis_wind_sample_analysis import analyze_capture


def fixture():
    """Synthetic 1.25-to-2 mph archive with a known missed prediction."""
    frames = [
        {
            "sequence": i + 1,
            "timestamp_utc": stamp,
            "monotonic": stamp - 100,
            "transmitter": 7,
            "wind_speed_mph": 1.25,
            "sample_disposition": "accepted",
        }
        for i, stamp in enumerate((303, 306, 312, 315))
    ]
    slots = [
        {
            "sequence": i + 1,
            "monotonic": row["monotonic"],
            "transmitter": 7,
            "outcome": "accepted",
            "expected_visit_monotonic": row["monotonic"],
        }
        for i, row in enumerate(frames)
    ]
    slots.insert(
        2,
        {
            "sequence": 5,
            "monotonic": 209.2,
            "transmitter": 7,
            "outcome": "missed",
            "expected_visit_monotonic": 209,
        },
    )
    return {
        "schema_version": 2,
        "wind_transmitter": 7,
        "trigger": {
            "archive_end": 600,
            "interval_seconds": 300,
            "receiver_mph": 1.25,
            "eligible_iss_mph": 2,
            "indexed_mph": 2,
            "samples": 4,
            "max_gap_seconds": 285,
            "eligible": 1,
            "historical": 0,
            "ambiguous": 0,
            "invalid": 0,
        },
        "reports": [
            {
                "archive_end": 600,
                "interval_seconds": 300,
                "timestamp_utc": 370,
                "gust_mph": 2,
                "index": 0,
                "occurrence_lower_utc": 310,
                "occurrence_upper_utc": 370,
                "classification": "eligible",
            }
        ],
        "pre": frames,
        "post": [],
        "rf_slots": slots,
        "pre_full_span": True,
        "post_truncated": False,
        "completion_reason": "post_window_complete",
        "history_evictions": 0,
        "rf_slot_evictions_at_trigger": 0,
        "rf_slot_evictions_at_completion": 0,
    }


class CaptureTests(unittest.TestCase):
    """Exercise exact reconstruction and conservative evidence warnings."""

    def test_reconstruction(self):
        """Reconstruct samples and distinguish rounding hypotheses."""
        result = analyze_capture(fixture())
        self.assertTrue(result["reconciled"])
        self.assertEqual(result["reconstructed_receiver_mph"], 1.25)
        self.assertEqual(result["rf_outcomes"], {"accepted": 4, "missed": 1})
        self.assertFalse(result["quantization_hypotheses"]["nearest_half_up"])
        self.assertTrue(result["quantization_hypotheses"]["ceiling"])
        self.assertEqual(result["precision_mph"], 2)
        self.assertEqual(result["occurrence_windows"][0]["missed_slots"], [])

    def test_missed_slot_overlap(self):
        """Use predicted visit, not the later timeout, for overlap."""
        data = fixture()
        data["rf_slots"][2]["expected_visit_monotonic"] = 211
        data["rf_slots"][2]["monotonic"] = 211.2
        result = analyze_capture(data)
        self.assertEqual(
            len(result["occurrence_windows"][0]["missed_slots"]), 1
        )

    def test_incomplete_evidence(self):
        """Flag incomplete history without changing the reconstructed maximum."""
        data = fixture()
        data["pre_full_span"] = False
        data["completion_reason"] = "shutdown"
        data["rf_slot_evictions_at_completion"] = 2
        data["rf_slots"][0]["sequence"] = 10
        result = analyze_capture(data)
        self.assertTrue(result["reconciled"])
        self.assertGreaterEqual(len(result["warnings"]), 4)

    def test_reconstruction_mismatch(self):
        """Detect missing samples and inconsistent attribution metadata."""
        data = fixture()
        data["pre"].pop(0)
        data["reports"][0]["occurrence_lower_utc"] = 311
        result = analyze_capture(data)
        self.assertFalse(result["reconciled"])
        self.assertFalse(result["checks"]["sample_count_matches"])
        self.assertFalse(result["checks"]["report_windows_match"])
        self.assertEqual(len(result["unmatched_accepted_rf"]), 1)

    def test_invalid_schema(self):
        """Reject unsupported schema versions."""
        data = fixture()
        data["schema_version"] = 1
        with self.assertRaises(ValueError):
            analyze_capture(data)


if __name__ == "__main__":
    unittest.main()
