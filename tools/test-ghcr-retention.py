"""Offline regression tests for GHCR retention and dependency protection."""

# Standard Python Libraries
from datetime import datetime, timedelta, timezone
import hashlib
import json
import subprocess  # nosec B404
import unittest
from unittest.mock import MagicMock, patch

# Third-Party Libraries
from ghcr_retention_audit import audit
from ghcr_retention_policy import PACKAGES, config, evaluate, inventory
from ghcr_retention_registry import (
    Registry,
    gh_pages,
    next_page,
    parse_pages,
    registry_graph,
)

NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_IMAGE = "application/vnd.oci.image.manifest.v1+json"
PACKAGE = PACKAGES[0]


def key(number):
    """Generate a deterministic fixture digest."""
    return f"sha256:{number:064x}"


def row(number, tags=(), days=90, updated=None):
    """Create a package-version fixture."""
    return {
        "name": key(number),
        "id": number,
        "created_at": (NOW - timedelta(days=days)).isoformat(),
        "updated_at": (
            NOW - timedelta(days=days if updated is None else updated)
        ).isoformat(),
        "metadata": {"container": {"tags": list(tags)}},
    }


def image(subject=None):
    """Create an OCI image or attestation manifest fixture."""
    result = {
        "mediaType": OCI_IMAGE,
        "schemaVersion": 2,
        "config": {"digest": key(1000)},
        "layers": [],
    }
    if subject is not None:
        result["subject"] = {"digest": key(subject)}
    return result


def index(*children):
    """Create a multi-platform index fixture."""
    return {
        "mediaType": OCI_INDEX,
        "schemaVersion": 2,
        "manifests": [{"digest": key(child)} for child in children],
    }


def settings():
    """Create validated default policy without real deployment pins."""
    return config(
        {
            "closed_pr_retention_days": 14,
            "development_retention_days": 30,
            "orphan_retention_days": 30,
            "minimum_recent_development_builds": 5,
            "protected_digests": {package: {} for package in PACKAGES},
        }
    )


def classify(rows, docs=None, refs=None, prs=None, policy=None):
    """Evaluate synthetic inventory with complete default manifest metadata."""
    versions = inventory(rows)
    manifests = {digest: image() for digest in versions}
    manifests.update(docs or {})
    referrers = {digest: set() for digest in versions}
    referrers.update(refs or {})
    records = evaluate(
        PACKAGE, versions, manifests, referrers, prs or {}, policy or settings(), NOW
    )
    return {record["digest"]: record for record in records}


class PolicyTests(unittest.TestCase):
    """Exercise graph closure, retention boundaries and fail-closed behavior."""

    def test_shared_children_and_attachments(self):
        """Retain children shared with a stable index and all attached objects."""
        result = classify(
            [
                row(1, ["latest", "5"]),
                row(2),
                row(3),
                row(4),
                row(5, ["sha256-" + key(2)[7:] + ".sig"]),
                row(6),
                row(7),
                row(8),
            ],
            {key(1): index(2, 3), key(4): index(2, 6), key(7): image(3)},
            {key(1): {key(8)}},
        )
        for number in (1, 2, 3, 5, 7, 8):
            self.assertEqual(result[key(number)]["status"], "protected")
        for number in (4, 6):
            self.assertEqual(result[key(number)]["status"], "eligible")

    def test_all_retained_roots_protect_dependencies(self):
        """Retain children of recent untagged objects as well as tagged roots."""
        result = classify([row(1, days=1), row(2)], {key(1): index(2)})
        self.assertEqual(result[key(2)]["status"], "protected")

    def test_pr_states_and_multiple_tags(self):
        """Protect active, missing, recently closed and version-tagged PRs."""
        old = (NOW - timedelta(days=40)).isoformat()
        recent = (NOW - timedelta(days=4)).isoformat()
        prs = {
            1: {"state": "open", "closed_at": None},
            2: {"state": "closed", "closed_at": recent},
            3: {"state": "closed", "closed_at": old},
            5: {"state": "closed", "closed_at": old},
            6: {"state": "closed", "closed_at": old},
            7: {"state": "closed", "closed_at": old},
        }
        result = classify(
            [
                row(1, ["pr-1"]),
                row(2, ["pr-2"]),
                row(3, ["pr-3"]),
                row(4, ["pr-4"]),
                row(5, ["pr-5", "5.6.0-r5"]),
                row(6, ["pr-6"], days=15),
                row(7, ["pr-7"], updated=13),
            ],
            prs=prs,
        )
        self.assertEqual(result[key(3)]["status"], "eligible")
        self.assertEqual(result[key(6)]["status"], "eligible")
        for number in (1, 2, 4, 5, 7):
            self.assertEqual(result[key(number)]["status"], "protected")

    def test_recent_build_floor_and_update(self):
        """Preserve the newest five development builds and recently updated objects."""
        rows = [row(n, [f"sha-{n:07x}"], days=90 - n) for n in range(1, 8)]
        rows.append(row(8, updated=1))
        result = classify(rows)
        for number in (1, 2):
            self.assertEqual(result[key(number)]["status"], "eligible")
        for number in range(3, 9):
            self.assertEqual(result[key(number)]["status"], "protected")

    def test_pin_unknown_and_missing_subject(self):
        """Preserve pins, unknown tags and legacy attachments with missing subjects."""
        policy = settings()
        policy["protected_digests"][PACKAGE][key(1)] = "deployed"
        result = classify(
            [row(1), row(2, ["unknown-branch"]), row(3, ["sha256-" + key(99)[7:]])],
            policy=policy,
        )
        self.assertEqual(result[key(1)]["status"], "protected")
        self.assertEqual(result[key(2)]["status"], "protected")
        self.assertEqual(result[key(3)]["status"], "unresolved")

    def test_missing_dependencies_fail_closed(self):
        """Reject any missing index child, subject, referrer or explicit pin."""
        for docs, refs in (
            ({key(1): index(99)}, None),
            ({key(1): image(99)}, None),
            (None, {key(1): {key(99)}}),
        ):
            with self.subTest(docs=docs, refs=refs):
                with self.assertRaises(ValueError):
                    classify([row(1)], docs, refs)
        policy = settings()
        policy["protected_digests"][PACKAGE][key(99)] = "deployed"
        with self.assertRaises(ValueError):
            classify([row(1)], policy=policy)

    def test_unknown_manifest(self):
        """Reject unknown manifest formats rather than guessing relationships."""
        with self.assertRaises(ValueError):
            classify([row(1)], {key(1): {"mediaType": "unknown"}})

    def test_incomplete_graph(self):
        """Reject partial manifest and referrer collections."""
        versions = inventory([row(1)])
        with self.assertRaises(ValueError):
            evaluate(PACKAGE, versions, {}, {}, {}, settings(), NOW)

    def test_duplicate_identity(self):
        """Reject duplicate version IDs, digests and tag ownership."""
        for rows in (
            [row(1), row(1)],
            [row(1, ["latest"]), row(2, ["latest"])],
        ):
            with self.assertRaises(ValueError):
                inventory(rows)

    def test_policy_minimum(self):
        """Disallow shortened safety retention windows."""
        policy = settings()
        policy["orphan_retention_days"] = 0
        with self.assertRaises(ValueError):
            config(policy)

    def test_expired_orphan(self):
        """An old, confirmed unreferenced object can be classified as eligible."""
        result = classify([row(1), row(2, days=29), row(3, days=30)])
        self.assertEqual(result[key(1)]["status"], "eligible")
        self.assertEqual(result[key(2)]["status"], "protected")
        self.assertEqual(result[key(3)]["status"], "eligible")


class RegistryTests(unittest.TestCase):
    """Verify digest and pagination safety without making network requests."""

    def test_legacy_pagination(self):
        """Decode adjacent and whitespace-separated page arrays."""
        output = '[{"id":1}][{"id":2}]\n []'
        self.assertEqual(parse_pages(output), [{"id": 1}, {"id": 2}])
        self.assertEqual(parse_pages("[]"), [])

    def test_invalid_pagination(self):
        """Reject truncated pages, errors, non-object rows and absent output."""
        for value in ("", "  ", '[{"id":1}][', "{}", "[1]", "[]bad"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_pages(value)

    def test_gh_pages_compatibility(self):
        """Use legacy-compatible pagination and collect every page."""
        result = subprocess.CompletedProcess(
            [], 0, stdout='[{"id":1}][{"id":2}]', stderr=""
        )
        with (
            patch("ghcr_retention_registry.shutil.which", return_value="/usr/bin/gh"),
            patch("ghcr_retention_registry.subprocess.run", return_value=result) as run,
        ):
            self.assertEqual(gh_pages("/test"), [{"id": 1}, {"id": 2}])
        self.assertIn("--paginate", run.call_args.args[0])
        self.assertNotIn("--slurp", run.call_args.args[0])

    def test_gh_pages_failure(self):
        """Reject partial output and report a safe error without leaking stderr."""
        result = subprocess.CompletedProcess(
            [], 1, stdout='[{"id":1}]', stderr="gh: HTTP 403 (private detail)"
        )
        with (
            patch("ghcr_retention_registry.shutil.which", return_value="/usr/bin/gh"),
            patch("ghcr_retention_registry.subprocess.run", return_value=result),
            self.assertRaisesRegex(RuntimeError, r"exit 1 \(HTTP 403\)$"),
        ):
            gh_pages("/test")

    def test_manifest_hash(self):
        """Require the returned registry bytes to match the requested digest."""
        registry = Registry(PACKAGE)
        body = json.dumps(image()).encode()
        target = "sha256:" + hashlib.sha256(body).hexdigest()
        with patch.object(registry, "get", return_value=(200, {}, body)):
            self.assertEqual(registry.manifest(target)["mediaType"], OCI_IMAGE)
            with self.assertRaises(ValueError):
                registry.manifest(key(1))

    def test_referrer_fallback(self):
        """Accept unsupported referrers API only as explicit fallback."""
        registry = Registry(PACKAGE)
        with patch.object(registry, "get", return_value=(404, {}, b"")):
            self.assertIsNone(registry.referrers(key(1)))
        with patch.object(registry, "get", return_value=(403, {}, b"")):
            with self.assertRaises(RuntimeError):
                registry.referrers(key(1))

    def test_referrer_pagination(self):
        """Collect all referrer pages and reject duplicate relationships."""
        registry = Registry(PACKAGE)
        path = f"{registry.prefix}/referrers/{key(1)}"
        first = json.dumps(index(2)).encode()
        second = json.dumps(index(3)).encode()
        pages = [
            (200, {"Link": f'<{path}?last=2>; rel="next"'}, first),
            (200, {}, second),
        ]
        with patch.object(registry, "get", side_effect=pages):
            self.assertEqual(registry.referrers(key(1)), {key(2), key(3)})

    def test_pagination_origin(self):
        """Never forward registry authorization to an unexpected endpoint."""
        path = "/v2/example/tags/list"
        self.assertEqual(next_page('<?n=100>; rel="next"', path, path), path + "?n=100")
        for link in (
            '<https://example.com/v2/example/tags/list>; rel="next"',
            '</v2/other/tags/list>; rel="next"',
            '<https://ghcr.io/v2/example/tags/list#fragment>; rel="next"',
        ):
            with self.assertRaises(ValueError):
                next_page(link, path, path)

    def test_tag_digest_mismatch(self):
        """Reject stale or inconsistent tag-to-digest mappings."""
        registry = Registry(PACKAGE)
        body = json.dumps(image()).encode()
        target = "sha256:" + hashlib.sha256(body).hexdigest()
        with patch.object(registry, "get", return_value=(200, {}, body)):
            registry.verify_tag("latest", target)
            with self.assertRaises(ValueError):
                registry.verify_tag("latest", key(1))

    def test_inventory_mismatch(self):
        """Block registry inspection if tag enumeration and package API disagree."""
        versions = inventory([row(1, ["latest"])])
        mock = MagicMock()
        mock.tags.return_value = {"unexpected"}
        with patch("ghcr_retention_registry.Registry", return_value=mock):
            with self.assertRaises(ValueError):
                registry_graph(PACKAGE, versions)
        mock.close.assert_called_once()
        mock.manifest.assert_not_called()


class AuditTests(unittest.TestCase):
    """Exercise fail-closed reporting when live inventory cannot be confirmed."""

    def test_inventory_change_withholds_all_candidates(self):
        """Reject stale plans even if individual policy evaluations succeeded."""
        versions = inventory([row(1)])
        changed = inventory([row(1), row(2)])
        with (
            patch("ghcr_retention_audit.pull_requests", return_value={}),
            patch(
                "ghcr_retention_audit.package_versions",
                side_effect=[versions, versions, versions, changed],
            ),
            patch(
                "ghcr_retention_audit.registry_graph",
                return_value=({key(1): image()}, {key(1): set()}, 1),
            ),
        ):
            report = audit(settings())
        self.assertFalse(report["complete"])
        self.assertEqual(report["deleted"], 0)
        for package in PACKAGES:
            self.assertEqual(report["packages"][package]["counts"], {"unresolved": 1})

    def test_registry_failure_withholds_partial_results(self):
        """Do not expose eligible versions after a later package scan fails."""
        versions = inventory([row(1)])
        with (
            patch("ghcr_retention_audit.pull_requests", return_value={}),
            patch("ghcr_retention_audit.package_versions", return_value=versions),
            patch(
                "ghcr_retention_audit.registry_graph",
                side_effect=[
                    ({key(1): image()}, {key(1): set()}, 0),
                    RuntimeError("registry unavailable"),
                ],
            ),
        ):
            report = audit(settings())
        self.assertFalse(report["complete"])
        self.assertEqual(report["deleted"], 0)
        for package in PACKAGES:
            self.assertEqual(report["packages"][package]["counts"], {"unresolved": 1})


if __name__ == "__main__":
    unittest.main()
