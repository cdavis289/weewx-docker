"""Offline regression tests for conservative container build selection."""

# Standard Python Libraries
import subprocess  # nosec B404
import unittest
from unittest.mock import patch

# Third-Party Libraries
from build_selection import changed_paths, decide, select_paths

BASE = "a" * 40
HEAD = "b" * 40
SOURCE = "c" * 40
REPO = "cdavis289/weewx-docker"
REF = "refs/heads/develop"


class SelectionTests(unittest.TestCase):
    """Verify build selection does not silently ignore container inputs."""

    def test_safe_changes(self):
        """Skip only reviewed non-container paths."""
        self.assertFalse(
            select_paths(["docs/ghcr-retention.md", "tools/ghcr-retention.py"])
        )
        self.assertFalse(select_paths(["tools/rtldavis_experiment_archive.py"]))

    def test_container_inputs(self):
        """Require all images for runtime, CI, test and unclassified changes."""
        for path in (
            "Dockerfile",
            "Dockerfile.rtldavis",
            "README.md",
            "README.md.j2",
            "pyproject.toml",
            "uv.lock",
            ".dockerignore",
            "src/version.txt",
            "src/entrypoint.sh",
            "test-assets/rtldavis/rtldavis.py",
            "test-assets/rtldavis-testing/extensions.py",
            ".github/workflows/build.yml",
            "tools/test-rtldavis-image.sh",
            "tests/container_test.py",
            "tools/new-script.py",
            "docs/../Dockerfile",
        ):
            with self.subTest(path=path):
                self.assertTrue(select_paths(["docs/notes.md", path]))

    def test_empty(self):
        """Treat an empty change list as a full build."""
        self.assertTrue(select_paths([]))

    def test_rename_paths(self):
        """Include both sides of a rename, including the deleted runtime file."""
        with patch(
            "build_selection.git", return_value=b"Dockerfile\0docs/old.md\0"
        ) as git:
            paths = changed_paths(BASE, HEAD)
        self.assertTrue(select_paths(paths))
        self.assertIn("--no-renames", git.call_args.args)

    def test_invalid_path_data(self):
        """Reject incomplete null-delimited output."""
        with patch("build_selection.git", return_value=b"docs/notes.md"):
            with self.assertRaises(ValueError):
                changed_paths(BASE, HEAD)

    def test_mandatory_events(self):
        """Always build for schedules, release publication and manual dispatch."""
        for event in ("schedule", "release", "workflow_dispatch", "unknown"):
            self.assertTrue(decide(event, {}, HEAD, REF, REPO)[0])

    def test_pr_merge_commit(self):
        """Compare the actual merge tree with its verified base parent."""
        payload = {"pull_request": {"base": {"sha": BASE}, "head": {"sha": SOURCE}}}
        responses = [HEAD.encode(), f"{HEAD} {BASE} {SOURCE}".encode()]
        with (
            patch("build_selection.git", side_effect=responses),
            patch("build_selection.changed_paths", return_value=["docs/a.md"]),
        ):
            self.assertFalse(decide("pull_request", payload, HEAD, REF, REPO)[0])

    def test_pr_parent_mismatch(self):
        """An unexpected merge parent must trigger a full build."""
        payload = {"pull_request": {"base": {"sha": BASE}, "head": {"sha": SOURCE}}}
        with patch("build_selection.git", side_effect=[HEAD.encode(), HEAD.encode()]):
            self.assertTrue(decide("pull_request", payload, HEAD, REF, REPO)[0])

    def test_push_baseline(self):
        """Skip only when the prior push completed successfully."""
        payload = {"before": BASE, "after": HEAD, "forced": False}
        for passed in (True, False):
            with (
                patch("build_selection.git", side_effect=[HEAD.encode(), b""]),
                patch("build_selection.previous_push_passed", return_value=passed),
                patch("build_selection.changed_paths", return_value=["docs/a.md"]),
            ):
                self.assertEqual(
                    decide("push", payload, HEAD, REF, REPO)[0], not passed
                )

    def test_merge_group(self):
        """Evaluate the full merge-group range rather than individual commits."""
        payload = {"merge_group": {"base_sha": BASE, "head_sha": HEAD}}
        with (
            patch("build_selection.git", side_effect=[HEAD.encode(), b""]),
            patch("build_selection.changed_paths", return_value=["docs/a.md"]),
        ):
            self.assertFalse(decide("merge_group", payload, HEAD, REF, REPO)[0])

    def test_forced_push(self):
        """Never skip a forced push."""
        payload = {"before": BASE, "after": HEAD, "forced": True}
        with patch("build_selection.git", return_value=HEAD.encode()):
            self.assertTrue(decide("push", payload, HEAD, REF, REPO)[0])

    def test_detection_failure(self):
        """A missing commit, failed git command or missing event forces a build."""
        with patch(
            "build_selection.git", side_effect=subprocess.CalledProcessError(1, "git")
        ):
            self.assertTrue(decide("push", {}, HEAD, REF, REPO)[0])
        self.assertTrue(decide("push", {}, "invalid", REF, REPO)[0])


if __name__ == "__main__":
    unittest.main()
