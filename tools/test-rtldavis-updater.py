#!/usr/bin/env python3
"""Offline regression tests for the production release updater."""

# Standard Python Libraries
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

updater = runpy.run_path("update-rtldavis")
release_key = updater["release_key"]
latest_release = updater["latest_release"]
main = updater["main"]
namespace = main.__globals__


def release(tag, draft=False, prerelease=False):
    """Construct mock GitHub release metadata."""
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
    }


class UpdaterTests(unittest.TestCase):
    """Test production release selection and safeguards."""

    def test_api_authentication(self):
        """Limit optional credentials to GitHub API requests."""
        for env, url, expected in (
            (
                {"GITHUB_TOKEN": "test-token"},
                "https://api.github.com/repos/test",
                "Bearer test-token",
            ),
            (
                {"GH_TOKEN": "test-token"},
                "https://api.github.com/repos/test",
                "Bearer test-token",
            ),
            ({}, "https://api.github.com/repos/test", None),
            ({"GITHUB_TOKEN": "test-token"}, "https://example.org/test", None),
        ):
            with (
                self.subTest(env=env, url=url),
                patch.dict(os.environ, env, clear=True),
                patch("urllib.request.urlopen") as opener,
                patch("json.load", return_value={}),
            ):
                self.assertEqual(updater["fetch_json"](url), {})
                request = opener.call_args.args[0]
                self.assertEqual(request.get_header("Authorization"), expected)
                self.assertNotIn("Authorization", request.headers)

    def test_valid_tags(self):
        """Accept supported production release tags."""
        self.assertEqual(
            release_key("v0.23.0-prod.1"),
            (0, 23, 0, 1),
        )
        self.assertEqual(
            release_key("v0.24.0-prod.10"),
            (0, 24, 0, 10),
        )

    def test_invalid_tags(self):
        """Reject unsupported release tags."""
        for tag in (
            "v0.23.0",
            "v0.23.0-prod.0",
            "v0.23.0-beta.1",
            "v0x23x0-prod.1",
            "v0.23.0-prod.1;echo",
        ):
            with self.subTest(tag=tag):
                with self.assertRaises(SystemExit):
                    release_key(tag)

    def test_numeric_release_order(self):
        """Compare release revisions numerically."""
        self.assertGreater(
            release_key("v0.23.0-prod.10"),
            release_key("v0.23.0-prod.2"),
        )

    def test_latest_approved_release(self):
        """Select the latest approved release."""
        releases = [
            release("v0.23.0"),
            release("v0.23.0-prod.2"),
            release("v0.23.0-prod.10"),
            release("v0.24.0-prod.1", draft=True),
            release("v0.25.0-prod.1", prerelease=True),
        ]

        with patch.dict(
            namespace,
            {"fetch_json": lambda url: releases},
        ):
            self.assertEqual(latest_release(), "v0.23.0-prod.10")

    def test_no_approved_releases(self):
        """Handle an empty approved release list."""
        with patch.dict(
            namespace,
            {"fetch_json": lambda url: [release("v0.23.0")]},
        ):
            self.assertIsNone(latest_release())

    def run_update(self, current, requested, commit=None):
        """Exercise the updater without network access."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "source-manifest.json"
            manifest.write_text(json.dumps(current))

            with (
                patch.dict(
                    namespace,
                    {
                        "DESTINATION": root,
                        "fetch_json": lambda url: release(requested),
                    },
                ),
                patch.object(sys, "argv", ["update-rtldavis", requested]),
                patch("subprocess.run"),
                patch(
                    "subprocess.check_output",
                    return_value=commit or "a" * 40,
                ),
            ):
                try:
                    main()
                finally:
                    self.assertEqual(
                        json.loads(manifest.read_text()),
                        current,
                    )

    def test_downgrade_rejected(self):
        """Reject older production releases."""
        with self.assertRaisesRegex(SystemExit, "downgrade"):
            self.run_update(
                {
                    "release": "v0.23.0-prod.2",
                    "driver_version": "0.23.0",
                    "commit": "a" * 40,
                },
                "v0.23.0-prod.1",
            )

    def test_unreleased_downgrade_rejected(self):
        """Protect the initial driver pin."""
        with self.assertRaisesRegex(SystemExit, "downgrade"):
            self.run_update(
                {
                    "release": "unreleased",
                    "driver_version": "0.23.0",
                    "commit": "a" * 40,
                },
                "v0.22.2-prod.1",
            )

    def test_moved_tag_rejected(self):
        """Reject changes to an installed tag."""
        with self.assertRaisesRegex(SystemExit, "tag has moved"):
            self.run_update(
                {
                    "release": "v0.23.0-prod.1",
                    "driver_version": "0.23.0",
                    "commit": "a" * 40,
                },
                "v0.23.0-prod.1",
                commit="b" * 40,
            )

    def test_same_release_is_noop(self):
        """Leave an installed release unchanged."""
        self.run_update(
            {
                "release": "v0.23.0-prod.1",
                "driver_version": "0.23.0",
                "commit": "a" * 40,
            },
            "v0.23.0-prod.1",
            commit="a" * 40,
        )

    def test_legacy_module_set(self):
        """Verify the legacy production module set."""
        modules = set(updater["modules_for_release"]("v0.23.0-prod.1"))
        self.assertEqual(len(modules), 8)
        self.assertIn("rtldavis_phase_c_diagnostics.py", modules)
        self.assertNotIn("rtldavis_receiver_diagnostics.py", modules)

    def test_production_module_set(self):
        """Verify the renamed production module set."""
        modules = set(updater["modules_for_release"]("v0.23.0-prod.2"))
        self.assertEqual(len(modules), 8)
        self.assertIn("rtldavis_receiver_diagnostics.py", modules)
        self.assertNotIn("rtldavis_phase_c_diagnostics.py", modules)

    def test_future_production_module_set(self):
        """Preserve the module set for subsequent releases."""
        expected = set(updater["modules_for_release"]("v0.23.0-prod.2"))

        for tag in (
            "v0.23.0-prod.10",
            "v0.24.0-prod.1",
            "v1.0.0-prod.1",
        ):
            with self.subTest(tag=tag):
                self.assertEqual(
                    set(updater["modules_for_release"](tag)),
                    expected,
                )

    def test_variant_release_layout(self):
        """Require a complete asset set and exact source module inventory."""
        tag = "v0.23.0-prod.3"
        legacy = set(updater["modules_for_release"](tag))
        full = legacy | updater["VARIANT_MODULES"]
        metadata = release(tag)
        metadata["assets"] = [
            {"name": f"weewx-rtldavis-0.23.0{suffix}.zip"}
            for suffix in ("", "-standard", "-diagnostics")
        ]
        select = updater["release_modules"]
        self.assertEqual(set(select(tag, "0.23.0", metadata, full)), full)
        with self.assertRaisesRegex(SystemExit, "Unexpected driver module set"):
            select(tag, "0.23.0", metadata, legacy)
        with self.assertRaisesRegex(SystemExit, "Unexpected driver module set"):
            select(tag, "0.23.0", release(tag), full)
        metadata["assets"].pop()
        with self.assertRaisesRegex(SystemExit, "Incomplete variant release"):
            select(tag, "0.23.0", metadata, full)

    def test_module_transition_only_changes_one_module(self):
        """Verify that only the diagnostic module is replaced."""
        old = set(updater["modules_for_release"]("v0.23.0-prod.1"))
        new = set(updater["modules_for_release"]("v0.23.0-prod.2"))

        self.assertEqual(
            old - new,
            {"rtldavis_phase_c_diagnostics.py"},
        )

        self.assertEqual(
            new - old,
            {"rtldavis_receiver_diagnostics.py"},
        )

    def test_validator_module_sets_match_updater(self):
        """Verify consistent updater and validator module sets."""
        validator = runpy.run_path("tools/validate-rtldavis.py")

        for tag in (
            "v0.23.0-prod.1",
            "v0.23.0-prod.2",
            "v0.24.0-prod.1",
        ):
            with self.subTest(tag=tag):
                self.assertEqual(
                    validator["modules_for_release"](tag),
                    set(updater["modules_for_release"](tag)),
                )

    def exercise_module_migration(self, invalid_module=None):
        """Exercise a complete production module transition offline."""
        # Standard Python Libraries
        import hashlib

        legacy = "rtldavis_phase_c_diagnostics.py"
        production = "rtldavis_receiver_diagnostics.py"

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "vendored"
            destination.mkdir()

            dockerfile = root / "Dockerfile.rtldavis"
            fixture = Path("Dockerfile.rtldavis").read_text()
            fixture = fixture.replace(
                f"test-assets/rtldavis/{production}",
                f"test-assets/rtldavis/{legacy}",
            )
            dockerfile.write_text(fixture)

            manifest_path = destination / "source-manifest.json"

            current = {
                "repository": "cdavis289/weewx-rtldavis-py",
                "release": "v0.23.0-prod.1",
                "driver_version": "0.23.0",
                "commit": "a" * 40,
                "modules": {},
            }

            manifest_path.write_text(json.dumps(current))

            for name in updater["modules_for_release"]("v0.23.0-prod.1"):
                (destination / name).write_text("# Legacy source\n")

            unrelated = destination / "keep.txt"
            unrelated.write_text("preserve")

            def snapshot():
                return {p.name: p.read_bytes() for p in destination.iterdir()}

            original_files = snapshot()
            original_dockerfile = dockerfile.read_bytes()

            def mock_clone(command, **kwargs):
                source = Path(command[-1]) / "bin/user"
                source.mkdir(parents=True)

                modules = updater["modules_for_release"]("v0.23.0-prod.2")

                for name in modules:
                    if name == "rtldavis.py":
                        content = (
                            'DRIVER_VERSION = "0.23.0"\n'
                            "class Driver:\n"
                            "    def __init__(self, config_dict):\n"
                            "        stn_dict = config_dict.get(DRIVER_NAME, {})\n"
                            "    def hardware_name(self):\n"
                            "        return 'Rtldavis'\n"
                        )
                    else:
                        content = "# Production source\n"

                    (source / name).write_text(content)

                if invalid_module == "extra":
                    (source / "rtldavis_unapproved.py").write_text(
                        "# Unexpected module\n"
                    )
                elif invalid_module == "missing":
                    (source / production).unlink()
                elif invalid_module == "both":
                    (source / legacy).write_text("# Obsolete module\n")

            with (
                patch.dict(
                    namespace,
                    {
                        "DESTINATION": destination,
                        "DOCKERFILE": dockerfile,
                        "fetch_json": lambda url: release("v0.23.0-prod.2"),
                    },
                ),
                patch.object(
                    sys,
                    "argv",
                    ["update-rtldavis", "v0.23.0-prod.2"],
                ),
                patch("subprocess.run", side_effect=mock_clone),
                patch(
                    "subprocess.check_output",
                    return_value="b" * 40,
                ),
            ):
                if invalid_module:
                    with self.assertRaisesRegex(
                        SystemExit,
                        "Unexpected driver module set",
                    ):
                        main()

                    self.assertEqual(snapshot(), original_files)
                    self.assertEqual(
                        dockerfile.read_bytes(),
                        original_dockerfile,
                    )
                    return

                main()

            manifest = json.loads(manifest_path.read_text())

            expected = set(updater["modules_for_release"]("v0.23.0-prod.2"))

            actual = {p.name for p in destination.glob("rtldavis*.py")}

            self.assertEqual(actual, expected)
            self.assertEqual(set(manifest["modules"]), expected)
            self.assertEqual(len(actual), 8)

            self.assertFalse((destination / legacy).exists())
            self.assertTrue((destination / production).is_file())
            self.assertEqual(unrelated.read_text(), "preserve")

            self.assertEqual(manifest["release"], "v0.23.0-prod.2")
            self.assertEqual(manifest["commit"], "b" * 40)

            for name, hashes in manifest["modules"].items():
                self.assertEqual(
                    hashlib.sha256((destination / name).read_bytes()).hexdigest(),
                    hashes["vendored_sha256"],
                )

            docker = dockerfile.read_text()

            self.assertNotIn(f"test-assets/rtldavis/{legacy}", docker)
            self.assertEqual(docker.count(f"test-assets/rtldavis/{production}"), 1)
            # Startup cleanup references must remain unchanged.
            original = original_dockerfile.decode()
            self.assertEqual(
                docker.count(f"/data/bin/user/{legacy}"),
                original.count(f"/data/bin/user/{legacy}"),
            )
            self.assertEqual(
                docker.count(f"/opt/weewx-extensions/weewx-rtldavis/{legacy}"),
                original.count(f"/opt/weewx-extensions/weewx-rtldavis/{legacy}"),
            )
            self.assertIn(
                "ARG RTL_DAVIS_RELEASE=v0.23.0-prod.2",
                docker,
            )
            self.assertIn(
                "ARG RTL_DAVIS_COMMIT=" + "b" * 40,
                docker,
            )

            validator = runpy.run_path("tools/validate-rtldavis.py")

            with patch.object(
                sys,
                "argv",
                [
                    "validate-rtldavis.py",
                    "--manifest",
                    str(manifest_path),
                    "--directory",
                    str(destination),
                    "--dockerfile",
                    str(dockerfile),
                ],
            ):
                validator["main"]()

    def test_complete_module_migration(self):
        """Verify the complete production module migration."""
        self.exercise_module_migration()

    def test_unexpected_module_rejected(self):
        """Reject unapproved driver modules."""
        self.exercise_module_migration("extra")

    def test_missing_module_rejected(self):
        """Reject releases with missing required modules."""
        self.exercise_module_migration("missing")

    def test_both_diagnostic_modules_rejected(self):
        """Reject releases containing both diagnostic modules."""
        self.exercise_module_migration("both")


if __name__ == "__main__":
    unittest.main(verbosity=2)
