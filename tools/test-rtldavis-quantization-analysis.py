"""Regression coverage for cumulative quantization hypotheses."""

# Standard Python Libraries
import unittest

# Third-Party Libraries
from rtldavis_quantization_analysis import analyze_quantization


def row(end, receiver, iss, qualified=True):
    """Construct a matched indexed archive observation."""
    return {
        "archive_end": end,
        "receiver_mph": receiver,
        "eligible_iss_mph": iss,
        "qualified": qualified,
    }


class QuantizationTests(unittest.TestCase):
    """Check shared denominators, exclusions and advisory compatibility."""

    def test_all_relations(self):
        """Include lower and equal ISS values, not only uplift events."""
        result = analyze_quantization(
            [
                row(300, 1.25, 2),
                row(600, 1.5625, 2),
                row(900, 2, 2),
                row(1200, 2.75, 2),
                row(1500, 5.875, 6.000000000000001),
            ]
        )
        self.assertEqual(result["all_pairs"]["pairs"], 5)
        self.assertEqual(result["all_pairs"]["nearest_half_up"]["compatible"], 3)
        self.assertEqual(result["all_pairs"]["ceiling"]["compatible"], 4)
        self.assertEqual(result["all_pairs"]["floor"]["compatible"], 2)
        self.assertEqual(result["by_relation"]["iss_above"]["pairs"], 3)
        self.assertEqual(result["by_relation"]["equal"]["pairs"], 1)
        self.assertEqual(result["by_relation"]["iss_below"]["pairs"], 1)
        self.assertEqual(sum(result["compatibility_patterns"].values()), 5)

    def test_exclusions(self):
        """Count missing, unqualified and invalid pairs separately."""
        result = analyze_quantization(
            [
                row(300, 1, None),
                row(600, 1, 2, False),
                row(900, float("nan"), 2),
                row(1200, 1, 255),
                row(1500, 0, 0),
            ]
        )
        self.assertEqual(result["all_pairs"]["pairs"], 1)
        self.assertEqual(
            result["excluded"],
            {
                "no_eligible_iss": 1,
                "unqualified": 1,
                "invalid_receiver": 1,
                "invalid_iss": 1,
            },
        )
        self.assertEqual(result["all_pairs"]["floor"]["compatible_percent"], 100)

    def test_empty_and_bands(self):
        """Avoid fabricated percentages for empty strata."""
        result = analyze_quantization([row(300, 25, 25)])
        self.assertEqual(result["by_receiver_speed_mph"]["25+"]["pairs"], 1)
        self.assertIsNone(
            result["by_receiver_speed_mph"]["0-2"]["ceiling"]["compatible_percent"]
        )
        self.assertEqual(analyze_quantization([])["all_pairs"]["pairs"], 0)

    def test_duplicate_boundary(self):
        """Reject duplicated archives rather than silently overweighting them."""
        with self.assertRaises(ValueError):
            analyze_quantization([row(300, 1, 2), row(300, 1, 2)])


if __name__ == "__main__":
    unittest.main()
