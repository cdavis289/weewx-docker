"""Offline regression tests for the RTL-Davis candidate builder."""

# Standard Python Libraries
import hashlib
import json
from pathlib import Path
import runpy
import subprocess  # nosec B404
import tempfile
import unittest
from unittest.mock import patch

builder = runpy.run_path("tools/build-rtldavis-candidate.py")
namespace = builder["build"].__globals__
BASE = "ghcr.io/cdavis289/weewx-rtldavis-test@sha256:" + "a" * 64


class CandidateTests(unittest.TestCase):
    """Exercise candidate source selection and build safeguards."""

    def setUp(self):
        """Create an independent Git repository containing synthetic modules."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "driver"
        self.source.mkdir()
        self.directory = self.source / "bin/user"
        self.directory.mkdir(parents=True)
        self.modules = {name: b"# fixture\n" for name in builder["MODULES"]}
        self.modules["rtldavis.py"] = b'DRIVER_VERSION = "0.23.0"\n'
        for name, data in self.modules.items():
            (self.directory / name).write_bytes(data)
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.commit = builder["resolve_commit"](self.source, "HEAD")

    def git(self, *args):
        """Run Git against the fixture only, with independent identity."""
        subprocess.run(  # nosec B603 B607
            [
                "git",
                "-C",
                str(self.source),
                "-c",
                "user.name=Candidate Test",
                "-c",
                "user.email=candidate@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
        )

    def test_resolve_tag(self):
        """Resolve a tag and full SHA to the same commit."""
        self.git("tag", "fixture")
        for ref in ("fixture", "HEAD", self.commit):
            self.assertEqual(builder["resolve_commit"](self.source, ref), self.commit)

    def test_commit_ignores_edits(self):
        """Committed snapshots must not read dirty source files."""
        (self.directory / "rtldavis.py").write_bytes(b"# modified\n")
        actual = builder["committed_modules"](self.source, self.commit)
        self.assertEqual(actual, self.modules)

    def test_working_tree_includes_edits(self):
        """Explicit working-tree mode must preserve exact local bytes."""
        modified = self.modules["rtldavis.py"] + b"# local\n"
        (self.directory / "rtldavis.py").write_bytes(modified)
        actual = builder["working_modules"](self.source)
        self.assertEqual(actual["rtldavis.py"], modified)

    def test_missing_module(self):
        """Reject a missing module in either source mode."""
        (self.directory / "rtldavis_dsp.py").unlink()
        with self.assertRaisesRegex(ValueError, "Unexpected module set"):
            builder["working_modules"](self.source)
        self.git("add", "-A")
        self.git("commit", "-qm", "missing")
        commit = builder["resolve_commit"](self.source, "HEAD")
        with self.assertRaisesRegex(ValueError, "Unexpected module set"):
            builder["committed_modules"](self.source, commit)

    def test_extra_module(self):
        """Reject an unexpected module in either source mode."""
        (self.directory / "rtldavis_extra.py").write_bytes(b"# extra\n")
        with self.assertRaisesRegex(ValueError, "Unexpected module set"):
            builder["working_modules"](self.source)
        self.git("add", ".")
        self.git("commit", "-qm", "extra")
        commit = builder["resolve_commit"](self.source, "HEAD")
        with self.assertRaisesRegex(ValueError, "Unexpected module set"):
            builder["committed_modules"](self.source, commit)

    def test_symlink(self):
        """Reject symbolic links in both source modes."""
        path = self.directory / "rtldavis_dsp.py"
        path.unlink()
        path.symlink_to("rtldavis.py")
        with self.assertRaisesRegex(ValueError, "Not a regular source"):
            builder["working_modules"](self.source)
        self.git("add", ".")
        self.git("commit", "-qm", "symlink")
        commit = builder["resolve_commit"](self.source, "HEAD")
        with self.assertRaisesRegex(ValueError, "Not a regular Git file"):
            builder["committed_modules"](self.source, commit)

    def test_syntax(self):
        """Reject invalid Python without executing driver code."""
        self.modules["rtldavis_dsp.py"] = b"def broken(\n"
        with self.assertRaises(SyntaxError):
            builder["driver_version"](self.modules)

    def test_version(self):
        """Reject missing, dynamic, duplicate and malformed versions."""
        for data in (
            b"# missing\n",
            b"DRIVER_VERSION = 1\n",
            b'DRIVER_VERSION = "invalid version"\n',
            b'DRIVER_VERSION = "1"\nDRIVER_VERSION = "2"\n',
            b"DRIVER_VERSION = unknown()\n",
        ):
            with self.subTest(data=data):
                self.modules["rtldavis.py"] = data
                with self.assertRaises(ValueError):
                    builder["driver_version"](self.modules)

    def test_variant_selection(self):
        """Allow both new layouts without weakening legacy validation."""
        modules = {name: b"# fixture\n" for name in builder["FULL_MODULES"]}
        modules["rtldavis.py"] = self.modules["rtldavis.py"]
        modules["rtldavis_variant.py"] = b'DRIVER_VARIANT = "diagnostics"\n'
        select = builder["select_variant"]
        standard = select(modules, "standard")
        self.assertEqual(set(standard), builder["STANDARD_MODULES"])
        self.assertEqual(
            standard["rtldavis_variant.py"], b"DRIVER_VARIANT = 'standard'\n"
        )
        self.assertEqual(set(select(modules, "diagnostics")), builder["FULL_MODULES"])
        with self.assertRaisesRegex(ValueError, "variant-aware"):
            select(self.modules, "standard")
        context = self.root / "standard-context"
        context.mkdir()
        manifest = builder["prepare_context"](
            context, modules, self.commit, "commit", BASE, "standard"
        )
        self.assertEqual(manifest["driver_variant"], "standard")
        self.assertEqual(set(manifest["modules"]), builder["STANDARD_MODULES"])
        self.assertEqual(
            manifest["modules"]["rtldavis_variant.py"]["source_sha256"],
            hashlib.sha256(modules["rtldavis_variant.py"]).hexdigest(),
        )
        self.assertEqual(
            (context / "modules/rtldavis_variant.py").read_bytes(),
            standard["rtldavis_variant.py"],
        )

    def test_base(self):
        """Accept only the digest-pinned testing repository."""
        builder["validate_base"](BASE)
        for base in (
            "ghcr.io/cdavis289/weewx-rtldavis-test:develop",
            BASE.replace("-test@", "@"),
            BASE.replace("sha256:", "sha512:"),
            BASE[:-1],
        ):
            with self.subTest(base=base):
                with self.assertRaises(ValueError):
                    builder["validate_base"](base)

    def test_runtime(self):
        """Reject incorrect runtime variants, users and entrypoints."""
        valid = {
            "Labels": {"io.github.rtldavis.image.variant": "testing"},
            "User": "weewx",
            "Entrypoint": ["/usr/local/bin/start-weewx-rtldavis-test"],
        }
        for changes in (
            {},
            {"Labels": {"io.github.rtldavis.image.variant": "production"}},
            {"User": "root"},
            {"Entrypoint": ["/bin/sh"]},
        ):
            with (
                self.subTest(changes=changes),
                patch.dict(
                    namespace,
                    {
                        "run": lambda command: None,
                        "output": lambda command: json.dumps(valid | changes).encode(),
                    },
                ),
            ):
                if changes:
                    with self.assertRaises(ValueError):
                        builder["inspect_base"](BASE)
                else:
                    builder["inspect_base"](BASE)

    def test_manifest(self):
        """Record deterministic metadata and exact hashes in the build context."""
        manifests = []
        for index in range(3):
            context = self.root / f"context-{index}"
            context.mkdir()
            if index == 2:
                self.modules["rtldavis.py"] += b"# changed\n"
            manifest = builder["prepare_context"](
                context, self.modules, self.commit, "commit", BASE
            )
            for name, data in self.modules.items():
                self.assertEqual((context / "modules" / name).read_bytes(), data)
                self.assertEqual(
                    manifest["modules"][name]["sha256"],
                    hashlib.sha256(data).hexdigest(),
                )
            self.assertEqual(manifest["customizations"], [])
            manifests.append((context / "source-manifest.json").read_bytes())
        self.assertEqual(manifests[0], manifests[1])
        self.assertNotEqual(manifests[1], manifests[2])


if __name__ == "__main__":
    unittest.main(verbosity=2)
