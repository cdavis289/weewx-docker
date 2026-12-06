"""Offline tests for conservative cleanup ordering and mutation gates."""

# Standard Python Libraries
import json
import unittest
from unittest.mock import patch

# Third-Party Libraries
from ghcr_retention_executor import (
    delete_version,
    deletion_order,
    execute,
    guard,
    parse_maximum,
)

INDEX = "application/vnd.oci.image.index.v1+json"
IMAGE = "application/vnd.oci.image.manifest.v1+json"


def key(number):
    """Return a deterministic fixture digest."""
    return f"sha256:{number:064x}"


def fixture():
    """Build a small graph with index, child, attachment and isolated object."""
    versions = {
        key(n): {"updated_at": "2026-01-01", "tags": [], "id": n} for n in range(1, 5)
    }
    manifests = {item: {"mediaType": IMAGE} for item in versions}
    manifests[key(1)] = {"mediaType": INDEX, "manifests": [{"digest": key(2)}]}
    manifests[key(3)]["subject"] = {"digest": key(1)}
    refs = {item: set() for item in versions}
    records = [{"digest": item, "status": "eligible"} for item in versions]
    return versions, manifests, refs, records


class CleanupTests(unittest.TestCase):
    """Ensure unsafe deletions are not ordered or executed."""

    def test_order(self):
        """Delete attachments before subjects and indexes before children."""
        order = deletion_order(*fixture())
        self.assertEqual(set(order), {key(n) for n in range(1, 5)})
        self.assertLess(order.index(key(3)), order.index(key(1)))
        self.assertLess(order.index(key(1)), order.index(key(2)))

    def test_retained_parent(self):
        """A retained parent prevents removal of its child."""
        versions, manifests, refs, records = fixture()
        records[0]["status"] = "protected"
        order = deletion_order(versions, manifests, refs, records)
        self.assertNotIn(key(1), order)
        self.assertNotIn(key(2), order)

    def test_cycle(self):
        """Never break a circular reference by guessing deletion order."""
        versions, manifests, refs, records = fixture()
        manifests[key(2)]["subject"] = {"digest": key(1)}
        order = deletion_order(versions, manifests, refs, records)
        self.assertNotIn(key(1), order)
        self.assertNotIn(key(2), order)

    def test_legacy_tag(self):
        """An attachment tag creates an actual ordering dependency."""
        versions, manifests, refs, records = fixture()
        manifests[key(3)].pop("subject")
        versions[key(3)]["tags"] = ["sha256-" + key(1)[7:]]
        order = deletion_order(versions, manifests, refs, records)
        self.assertLess(order.index(key(3)), order.index(key(1)))

    def test_dispatch_maximum(self):
        """Accept exact integers and Actions decimal representations."""
        for value, expected in (
            ("1", 1),
            ("25", 25),
            ("25.0", 25),
            ("100.0", 100),
            ("2000.0", 2000),
            ("25.000", 25),
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_maximum(value), expected)

    def test_invalid_dispatch_maximum(self):
        """Reject fractional, out-of-range and ambiguous numeric inputs."""
        for value in (
            "0",
            "0.0",
            "-1",
            "25.1",
            "25.000000000000001",
            "2001",
            "2001.0",
            "2.5e1",
            "NaN",
            "inf",
            "",
            " 25",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_maximum(value)

    def test_invalid_mode_and_limit(self):
        """Reject unauthorized modes and oversized requests before any API call."""
        with patch("ghcr_retention_executor.command") as api:
            with self.assertRaises(ValueError):
                execute({}, "pilot", 26, None)
            with self.assertRaises(ValueError):
                execute({}, "bulk", 2001, None)
            with self.assertRaises(ValueError):
                execute({}, "unknown", 1, None)
        api.assert_not_called()

    def test_guard(self):
        """Do not allow local or untrusted workflow deletion."""
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(RuntimeError):
                guard()

    def test_guard_checks_only_publishers(self):
        """Do not block cleanup on a read-only rescan."""
        environment = {
            "GITHUB_ACTIONS": "true",
            "GITHUB_REPOSITORY": "cdavis289/weewx-docker",
            "GITHUB_REF": "refs/heads/develop",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_SHA": "a" * 40,
        }
        prefix = "/repos/cdavis289/weewx-docker"
        responses = [
            json.dumps({"commit": {"sha": environment["GITHUB_SHA"]}}),
            json.dumps({"total_count": 0}),
            json.dumps({"total_count": 0}),
        ]
        with (
            patch.dict("os.environ", environment, clear=True),
            patch("ghcr_retention_executor.command", side_effect=responses) as api,
        ):
            guard()
        self.assertEqual(
            [call.args[-1] for call in api.call_args_list],
            [
                prefix + "/branches/develop",
                prefix + "/actions/workflows/build.yml/runs?status=in_progress",
                prefix + "/actions/workflows/build.yml/runs?status=waiting",
            ],
        )

    def test_guard_blocks_active_or_waiting_publisher(self):
        """Keep blocking actual or potentially uncoordinated publishers."""
        environment = {
            "GITHUB_ACTIONS": "true",
            "GITHUB_REPOSITORY": "cdavis289/weewx-docker",
            "GITHUB_REF": "refs/heads/develop",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_SHA": "a" * 40,
        }
        for counts in ((1,), (0, 1)):
            responses = [
                json.dumps({"commit": {"sha": environment["GITHUB_SHA"]}}),
                *(json.dumps({"total_count": count}) for count in counts),
            ]
            with (
                self.subTest(counts=counts),
                patch.dict("os.environ", environment, clear=True),
                patch("ghcr_retention_executor.command", side_effect=responses),
                self.assertRaisesRegex(RuntimeError, "Active or waiting build.yml"),
            ):
                guard()

    def test_invalid_target(self):
        """Limit deletion targets to known package names and integer IDs."""
        with patch("ghcr_retention_executor.command") as api:
            with self.assertRaises(ValueError):
                delete_version("other", 1)
            with self.assertRaises(ValueError):
                delete_version("weewx", "1")
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
