"""Regression tests for the experimental offline gust attribution evaluator."""

# Standard Python Libraries
import importlib.util
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location(
    "attribution", Path(__file__).with_name("evaluate-rtldavis-gust-attribution.py")
)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Cannot load attribution evaluator")
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


class AttributionTests(unittest.TestCase):
    """Exercise archive eligibility, decoding and packet-loss behavior."""

    def report(self, **kwargs):
        """Construct a synthetic Type 9 observation."""
        return dict(
            dict(time=240, gust=45, index=0, start=180, end=240, payload=""),
            **kwargs,
        )

    def test_valid(self):
        """Accept a fully contained report."""
        self.assertTrue(m.eligible(self.report(), 0, 300))

    def test_previous(self):
        """Reject a historical gust."""
        self.assertFalse(m.eligible(self.report(), 300, 600))

    def test_crossing(self):
        """Reject ambiguous occurrence windows."""
        self.assertFalse(m.eligible(self.report(start=-20, end=40), 0, 300))

    def test_future(self):
        """Reject reports received after archive completion."""
        self.assertFalse(m.eligible(self.report(time=360, index=2), 0, 300))

    def test_invalid(self):
        """Reject unknown index values."""
        self.assertFalse(m.eligible(self.report(index=10), 0, 300))

    def test_boundary(self):
        """Accept a bucket starting at the archive boundary."""
        self.assertTrue(m.eligible(self.report(start=0, end=60), 0, 300))

    def test_fraction(self):
        """Decode the Type 9 fractional nibble."""
        self.assertEqual(m.decode_speed(bytes.fromhex("9702000080010000")), 2.5)

    def test_other_fraction(self):
        """Decode the ordinary fractional nibble."""
        self.assertEqual(m.decode_speed(bytes.fromhex("87020000000f0000")), 2.9375)

    def test_unsupported(self):
        """Exclude unsupported wind messages."""
        self.assertIsNone(m.decode_speed(bytes.fromhex("37020000000f0000")))

    def test_remove_type9(self):
        """Remove the report when its RF frame is lost."""
        samples = [(240, 38, "abc"), (243, 30, "def")]
        reports = [self.report(payload="abc")]
        self.assertEqual(m.simulate(samples, reports, {0})["indexed"], 30)

    def test_incomplete(self):
        """Flag sparse coverage."""
        self.assertFalse(m.coverage([(30, 5, "")], 0, 300)["complete_proxy"])

    def test_complete(self):
        """Qualify complete nominal coverage."""
        samples = [(t, 5, "") for t in range(3, 301, 3)]
        self.assertTrue(m.coverage(samples, 0, 300)["complete_proxy"])

    def test_sparse_simulations(self):
        """Skip impossible consecutive and targeted loss scenarios."""
        for size in range(1, 11):
            samples = [(3 * i, float(i), str(i)) for i in range(size)]
            result = m.simulations(samples, [], trials=2)
            for row in result["consecutive"]:
                self.assertEqual(row["trials"], max(0, size - row["drop"] + 1))
            self.assertTrue(all(row["drop"] <= size for row in result["targeted"]))

    def test_empty_simulations(self):
        """Handle empty capture intervals."""
        self.assertEqual(m.simulations([], []), {})

    def test_repeat_survives_loss(self):
        """Retain separately received identical reports."""
        payload = "9702002d00000000"
        frames = [dict(timestamp=t, payload_hex=payload) for t in (240, 243)]
        rr = m.reports(frames)
        self.assertEqual(len(rr), 2)
        samples = m.interval_samples(frames, 0, 300)
        self.assertEqual(m.simulate(samples, rr, {0})["indexed"], 45)
        self.assertIsNone(m.simulate(samples, rr, {0, 1})["indexed"])


if __name__ == "__main__":
    unittest.main()
