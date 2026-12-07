"""Offline tests for conservative cleanup ordering and mutation gates."""

# Standard Python Libraries
import json
import subprocess  # nosec B404
import unittest
from unittest.mock import Mock, patch

# Third-Party Libraries
from ghcr_retention_executor import (
    ApiError,
    command,
    delete_version,
    deletion_order,
    execute,
    guard,
    parse_maximum,
    recover,
    verify,
    verify_rows,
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

    def test_live_verification_worker(self):
        """Check every tag and digest with a private uncached client."""
        client = Mock()
        rows = [(key(1), {"tags": ["old", "older"]}), (key(2), {"tags": []})]
        with patch("ghcr_retention_executor.Registry", return_value=client) as create:
            self.assertEqual(verify_rows("weewx", rows, True, 1), 2)
        create.assert_called_once_with("weewx")
        self.assertEqual(
            [call.args for call in client.verify_tag.call_args_list],
            [("old", key(1)), ("older", key(1))],
        )
        self.assertEqual(
            [call.args for call in client.manifest.call_args_list],
            [(key(1),), (key(2),)],
        )
        self.assertEqual(
            [call.kwargs for call in client.manifest.call_args_list],
            [{"live": True}, {"live": True}],
        )
        client.close.assert_called_once()

    def test_verification_worker_closes_on_failure(self):
        """Close the connection and propagate a live manifest failure."""
        client = Mock()
        client.manifest.side_effect = RuntimeError("missing manifest")
        with (
            patch("ghcr_retention_executor.Registry", return_value=client),
            self.assertRaisesRegex(RuntimeError, "missing manifest"),
        ):
            verify_rows("weewx", [(key(1), {"tags": []})], True, 1)
        client.close.assert_called_once()

    def test_parallel_verification_covers_every_version(self):
        """Partition the complete inventory without duplicate or missing rows."""
        versions = {key(n): {"tags": []} for n in range(1, 18)}
        registry = Mock()
        registry.tags.return_value = set()
        with (
            patch("ghcr_retention_executor.package_versions", return_value=versions),
            patch(
                "ghcr_retention_executor.verify_rows",
                side_effect=lambda package, rows, full, worker: len(rows),
            ) as worker,
        ):
            verify("weewx", versions, registry)
        self.assertEqual(worker.call_count, 4)
        checked = [item for call in worker.call_args_list for item, _ in call.args[1]]
        self.assertCountEqual(checked, versions)
        self.assertEqual(registry.tags.call_count, 2)

    def test_parallel_verification_propagates_failure(self):
        """Do not report success when any parallel verification fails."""
        versions = {key(1): {"tags": []}}
        registry = Mock()
        registry.tags.return_value = set()
        with (
            patch("ghcr_retention_executor.package_versions", return_value=versions),
            patch(
                "ghcr_retention_executor.verify_rows",
                side_effect=RuntimeError("missing manifest"),
            ),
            self.assertRaisesRegex(RuntimeError, "missing manifest"),
        ):
            verify("weewx", versions, registry)

    def test_parallel_verification_detects_drift(self):
        """Reject a changed inventory after the workers complete."""
        versions = {key(1): {"tags": []}}
        registry = Mock()
        registry.tags.return_value = set()
        with (
            patch(
                "ghcr_retention_executor.package_versions", side_effect=[versions, {}]
            ),
            patch("ghcr_retention_executor.verify_rows", return_value=1),
            self.assertRaisesRegex(RuntimeError, "Inventory changed"),
        ):
            verify("weewx", versions, registry)

    def test_final_batch_uses_global_verification(self):
        """Do not repeat the last package sweep or skip intermediate sweeps."""
        versions = {
            key(n): {"updated_at": "2026-01-01", "tags": [], "id": n}
            for n in range(1, 102)
        }
        live = versions.copy()
        manifests = {item: {"mediaType": IMAGE} for item in versions}
        refs = {item: set() for item in versions}

        def classify(package, expected, *args):
            return [{"digest": item, "status": "eligible"} for item in expected]

        def target(row):
            item = key(row[0]["id"])
            return {item: live[item]}

        def delete(package, version_id):
            del live[key(version_id)]

        def read_target(*args):
            return json.dumps({"id": int(args[-1].rsplit("/", 1)[-1])})

        sweep = Mock()
        check = Mock()
        audit_log = Mock()
        with patch.multiple(
            "ghcr_retention_executor",
            PACKAGES=("weewx",),
            guard=Mock(),
            pull_requests=Mock(return_value={}),
            package_versions=Mock(side_effect=lambda package: live.copy()),
            Registry=Mock(),
            snapshot=Mock(return_value=(manifests, refs)),
            evaluate=Mock(side_effect=classify),
            inventory=Mock(side_effect=target),
            command=Mock(side_effect=read_target),
            delete_version=Mock(side_effect=delete),
            verify=check,
            verify_all=sweep,
            journal=audit_log,
            budget=Mock(return_value=5000),
            time=Mock(),
        ):
            self.assertEqual(execute({}, "bulk", 101, None), 101)
        self.assertEqual(
            [call.args[2] for call in sweep.call_args_list],
            ["pre-deletion", "final"],
        )
        self.assertEqual(
            [call.kwargs["full"] for call in check.call_args_list],
            [False, True, False],
        )
        self.assertEqual(
            [
                call.kwargs["deleted"]
                for call in audit_log.call_args_list
                if call.args[1] == "verified"
            ],
            [100, 101],
        )
        self.assertEqual(live, {})

    def test_api_diagnostics(self):
        """Report numeric status and rate hints without leaking response text."""
        result = subprocess.CompletedProcess(
            [],
            1,
            stdout="HTTP/2 403\nRetry-After: 90\nX-RateLimit-Remaining: 0\n\nprivate",
            stderr="gh: secondary rate limit (HTTP 403) private",
        )
        error = ApiError("DELETE", result)
        self.assertEqual(error.status, 403)
        self.assertEqual(error.retry_after, 90)
        self.assertTrue(error.rate_limited)
        self.assertNotIn("private", str(error))

    def test_command_extracts_body(self):
        """Strip included response headers before decoding JSON."""
        result = subprocess.CompletedProcess(
            [], 0, stdout='HTTP/2 200\nX-Test: value\n\n{"ok": true}', stderr=""
        )
        with (
            patch("ghcr_retention_executor.shutil.which", return_value="/usr/bin/gh"),
            patch("ghcr_retention_executor.subprocess.run", return_value=result),
        ):
            self.assertEqual(
                json.loads(command("--method", "GET", "/rate_limit")), {"ok": True}
            )

    def test_recover_confirmed_missing(self):
        """Count only the pending deletion when all other identities match."""
        row = {"id": 1, "tags": []}
        expected = {"weewx": {key(1): row, key(2): {"id": 2}}}
        with (
            patch(
                "ghcr_retention_executor.package_versions",
                return_value={key(2): {"id": 2}},
            ),
            patch("ghcr_retention_executor.verify_all") as sweep,
            patch("ghcr_retention_executor.journal") as log,
        ):
            recover(
                expected, {}, ("weewx", key(1), row), 10, None, RuntimeError("failed")
            )
        self.assertNotIn(key(1), expected["weewx"])
        sweep.assert_called_once_with(expected, {}, "interrupted-run")
        self.assertEqual(log.call_args.args[1], "recovery-verified")
        self.assertEqual(log.call_args.kwargs["deleted"], 11)

    def test_recover_unchanged(self):
        """Do not count or replay a deletion when the attempted object remains."""
        row = {"id": 1, "tags": []}
        expected = {"weewx": {key(1): row}}
        with (
            patch(
                "ghcr_retention_executor.package_versions",
                return_value=expected["weewx"].copy(),
            ),
            patch("ghcr_retention_executor.verify_all") as sweep,
            patch("ghcr_retention_executor.journal") as log,
            patch("ghcr_retention_executor.delete_version") as delete,
        ):
            recover(
                expected, {}, ("weewx", key(1), row), 10, None, RuntimeError("failed")
            )
        self.assertIn(key(1), expected["weewx"])
        sweep.assert_called_once()
        delete.assert_not_called()
        self.assertEqual(log.call_args.kwargs["deleted"], 10)

    def test_recover_unexpected_drift(self):
        """Never accept unrelated disappearance during failure reconciliation."""
        row = {"id": 1, "tags": []}
        expected = {"weewx": {key(1): row, key(2): {"id": 2}}}
        with (
            patch("ghcr_retention_executor.package_versions", return_value={}),
            patch("ghcr_retention_executor.verify_all") as sweep,
            patch("ghcr_retention_executor.journal") as log,
        ):
            recover(
                expected, {}, ("weewx", key(1), row), 10, None, RuntimeError("failed")
            )
        sweep.assert_not_called()
        self.assertEqual(log.call_args.args[1], "recovery-blocked")
        self.assertEqual(len(expected["weewx"]), 2)

    def test_recover_waits_for_rate_limit(self):
        """Honor a bounded retry delay for recovery reads, not writes."""
        result = subprocess.CompletedProcess(
            [], 1, stdout="Retry-After: 90\n", stderr="HTTP 429"
        )
        with (
            patch("ghcr_retention_executor.time.sleep") as sleep,
            patch("ghcr_retention_executor.verify_all") as sweep,
            patch("ghcr_retention_executor.journal"),
        ):
            recover({}, {}, None, 10, None, ApiError("DELETE", result))
        sleep.assert_called_once_with(90)
        sweep.assert_called_once()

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
