"""Offline regression tests for the RTL-Davis experiment collector."""

# Standard Python Libraries
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import runpy
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

# Third-Party Libraries
from rtldavis_experiment_archive import (
    archive_latest,
    evaluation_boundary,
    resolve_archive,
)
from rtldavis_experiment_discovery import (
    inspect_receiver,
    verify_distinct,
    verify_unchanged,
)
from rtldavis_experiment_manifest import verify_manifest
from rtldavis_experiment_recovery import GROUPS
from rtldavis_experiment_source import (
    MODULES,
    collect_source,
    driver_version,
    receiver_settings,
    verify_receiver_settings,
)

COLLECTOR = Path(__file__).with_name("collect-rtldavis-experiment.py")
CONFIG = """WEEWX_ROOT = /data
[Rtldavis]
    driver = user.rtldavis
    device = 00000915
    transceiver_frequency = US
    iss_channel = 8
[StdArchive]
    archive_interval = 300
    data_binding = wx_binding
[DataBindings]
    [[wx_binding]]
        database = archive_sqlite
        table_name = archive
[Databases]
    [[archive_sqlite]]
        database_name = weewx.sdb
        database_type = SQLite
[DatabaseTypes]
    [[SQLite]]
        SQLITE_ROOT = archive
"""


class CollectionTests(unittest.TestCase):
    """Exercise discovery using synthetic files and Docker metadata."""

    def setUp(self):
        """Prepare independent data directories and minimal archives."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.baseline = self.root / "baseline"
        self.candidate = self.root / "candidate"
        for root, serial in (
            (self.baseline, "00000915"),
            (self.candidate, "00000433"),
        ):
            (root / "bin/user").mkdir(parents=True)
            (root / "archive").mkdir()
            config = CONFIG.replace("00000915", serial)
            (root / "weewx.conf").write_text(config, encoding="utf-8")
            for name in MODULES:
                (root / "bin/user" / name).write_text(
                    "DRIVER_VERSION = '0.23.0'\n", encoding="utf-8"
                )
            with closing(sqlite3.connect(root / "archive/weewx.sdb")) as db:
                db.execute(
                    "CREATE TABLE archive (dateTime INTEGER PRIMARY KEY, "
                    "interval INTEGER, usUnits INTEGER)"
                )
                db.execute("INSERT INTO archive VALUES (1796333400, 5, 1)")
                db.commit()

    def test_source(self):
        """Fingerprint expected modules and preserve literal version."""
        source = collect_source(self.baseline)
        self.assertEqual(source["installed_driver_version"], "0.23.0")
        self.assertEqual(set(source["installed_module_sha256"]), set(MODULES))
        expected = hashlib.sha256(
            (self.baseline / "bin/user/rtldavis.py").read_bytes()
        ).hexdigest()
        self.assertEqual(source["installed_module_sha256"]["rtldavis.py"], expected)

    def test_version(self):
        """Reject dynamic and duplicate version assignments."""
        for source in (
            b"DRIVER_VERSION = make_version()",
            b"DRIVER_VERSION = '1.0'\nDRIVER_VERSION = '2.0'",
            b"DRIVER_VERSION = 1",
        ):
            with self.subTest(source=source), self.assertRaises(ValueError):
                driver_version(source)

    def test_missing_source(self):
        """Reject absent or symbolic-link driver modules."""
        path = self.baseline / "bin/user/rtldavis.py"
        path.unlink()
        with self.assertRaises(OSError):
            collect_source(self.baseline)
        path.symlink_to(self.candidate / "bin/user/rtldavis.py")
        with self.assertRaises(ValueError):
            collect_source(self.baseline)

    def test_settings(self):
        """Preserve leading zeros and check matching receiver settings."""
        baseline = receiver_settings(self.baseline)
        candidate = receiver_settings(self.candidate)
        self.assertEqual(baseline["sdr_serial"], "00000915")
        verify_receiver_settings(baseline, candidate)
        with self.assertRaises(ValueError):
            verify_receiver_settings(baseline, baseline)
        candidate["iss_channel"] = 7
        with self.assertRaises(ValueError):
            verify_receiver_settings(baseline, candidate)

    def test_duplicate_setting(self):
        """Reject ambiguous explicit receiver configuration."""
        path = self.baseline / "weewx.conf"
        path.write_text(
            CONFIG.replace(
                "    iss_channel = 8", "    iss_channel = 8\n    iss_channel = 7"
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            receiver_settings(self.baseline)

    def test_archive_binding(self):
        """Resolve configured archive instead of selecting a backup."""
        expected = self.baseline / "archive/weewx.sdb"
        (self.baseline / "archive/backup.sdb").touch()
        self.assertEqual(resolve_archive(self.baseline), expected)
        path = self.baseline / "weewx.conf"
        path.write_text(
            CONFIG.replace("SQLITE_ROOT = archive", "SQLITE_ROOT = /data/archive"),
            encoding="utf-8",
        )
        self.assertEqual(resolve_archive(self.baseline), expected)
        self.assertEqual(resolve_archive(self.baseline, expected), expected)

    def test_archive_rejection(self):
        """Reject unsupported bindings, external paths and missing files."""
        path = self.baseline / "weewx.conf"
        for config in (
            CONFIG.replace("database_type = SQLite", "database_type = MySQL"),
            CONFIG.replace("SQLITE_ROOT = archive", "SQLITE_ROOT = ../archive"),
            CONFIG.replace("database_name = weewx.sdb", "database_name = missing.sdb"),
        ):
            path.write_text(config, encoding="utf-8")
            with self.subTest(config=config), self.assertRaises((ValueError, OSError)):
                resolve_archive(self.baseline)
        with self.assertRaises(ValueError):
            resolve_archive(self.baseline, self.candidate / "archive/weewx.sdb")

    def test_archive_latest(self):
        """Read the archive high-water mark without modifying database bytes."""
        path = resolve_archive(self.baseline)
        original = path.read_bytes()
        self.assertEqual(archive_latest(path, 5), 1796333400)
        self.assertEqual(path.read_bytes(), original)
        with self.assertRaises(ValueError):
            archive_latest(path, 10)
        missing = path.with_name("missing.sdb")
        with self.assertRaises(sqlite3.Error):
            archive_latest(missing, 5)
        self.assertFalse(missing.exists())

    def test_boundary(self):
        """Cap the evaluation at the earlier high-water mark."""
        self.assertEqual(
            evaluation_boundary("2026-12-03T21:05:18Z", 1796333400, 1796333700, 5),
            "2026-12-03T21:30:00+00:00",
        )
        with self.assertRaises(ValueError):
            evaluation_boundary("2026-12-03T21:30:00Z", 1796333400, 1796333700, 5)

    def docker_fixture(self, root, char, started):
        """Build minimal synthetic inspection responses."""
        image_id = "sha256:" + char * 64
        container = {
            "Id": char * 64,
            "Name": "/" + root.name,
            "Image": image_id,
            "State": {"Running": True, "StartedAt": started},
            "Config": {"Image": "example:test", "Env": ["SECRET=hidden"]},
            "Mounts": [{"Destination": "/data", "Source": str(root), "Type": "bind"}],
            "RestartCount": 0,
            "HostConfig": {"LogConfig": {"Type": "json-file"}},
        }
        image = {
            "Id": image_id,
            "Config": {
                "Labels": {
                    "io.github.rtldavis.revision": char * 40,
                    "io.github.rtldavis.version": "v0.23.0",
                    "unapproved": "secret",
                }
            },
        }
        return container, image

    def test_docker_command_rejection(self):
        """Reject mutation commands and invalid identifiers."""
        # Third-Party Libraries
        from rtldavis_experiment_discovery import docker_json

        with (
            patch(
                "rtldavis_experiment_discovery.shutil.which",
                return_value="/usr/bin/docker",
            ),
            patch("rtldavis_experiment_discovery.subprocess.run") as run,
        ):
            for args in (
                ("container", "restart", "baseline"),
                ("container", "inspect", "--help"),
                ("container", "inspect", "baseline; reboot"),
                ("image", "inspect"),
                ("exec", "baseline", "sh"),
            ):
                with self.subTest(args=args):
                    with self.assertRaises(ValueError):
                        docker_json(*args)
            run.assert_not_called()

    def test_docker_missing_executable(self):
        """Reject inspection when Docker is unavailable."""
        # Third-Party Libraries
        from rtldavis_experiment_discovery import docker_json

        with (
            patch(
                "rtldavis_experiment_discovery.shutil.which",
                return_value=None,
            ),
            patch("rtldavis_experiment_discovery.subprocess.run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "not found"):
                docker_json("container", "inspect", "baseline")
            run.assert_not_called()

    def test_inspection(self):
        """Extract allowlisted metadata and reject stopped containers."""
        container, image = self.docker_fixture(
            self.baseline, "a", "2026-12-03T21:00:00Z"
        )
        with patch(
            "rtldavis_experiment_discovery.docker_json",
            side_effect=[[container], [image]],
        ):
            info = inspect_receiver("baseline")
        self.assertEqual(info["container_id"], "a" * 64)
        self.assertNotIn("unapproved", info["image_labels"])
        self.assertNotIn("Env", info)
        with self.assertRaises(ValueError):
            verify_distinct(info, info)
        changed = {**info, "restart_count": 1}
        with self.assertRaises(ValueError):
            verify_unchanged(info, changed)
        container["State"]["Running"] = False
        with patch(
            "rtldavis_experiment_discovery.docker_json", return_value=[container]
        ):
            with self.assertRaises(ValueError):
                inspect_receiver("baseline")

    def test_integration(self):
        """Generate a compatible config from independent live-reference inputs."""
        namespace = runpy.run_path(str(COLLECTOR))
        first = self.docker_fixture(self.baseline, "a", "2026-12-03T21:00:00Z")
        second = self.docker_fixture(
            self.candidate, "b", "2026-12-03T21:05:18.01567714Z"
        )
        responses = [[first[0]], [first[1]], [second[0]], [second[1]]] * 2
        args = argparse.Namespace(
            baseline="baseline",
            candidate="candidate",
            baseline_archive=None,
            candidate_archive=None,
            baseline_log=None,
            candidate_log=None,
            experiment_id="test",
            phase_id="parallel",
            start="auto",
            end="2026-12-03T21:25:00Z",
        )
        with patch("rtldavis_experiment_discovery.docker_json", side_effect=responses):
            config, provenance = namespace["build_configuration"](args)
        phase = config["phases"][0]
        self.assertEqual(phase["start"], "2026-12-03T21:05:18.01567714Z")
        self.assertEqual(phase["end"], "2026-12-03T21:25:00+00:00")
        self.assertEqual(phase["candidate"]["sdr_serial"], "00000433")
        self.assertEqual(provenance["requested_start"], "auto")
        args.start = "2026-12-03T21:05:18Z"
        with patch("rtldavis_experiment_discovery.docker_json", side_effect=responses):
            with self.assertRaisesRegex(ValueError, "predates"):
                namespace["build_configuration"](args)

    def test_preserved_package(self):
        """Collect a portable manifested package with no live Docker access."""
        first = self.docker_fixture(self.baseline, "a", "2026-12-03T21:00:00Z")
        second = self.docker_fixture(self.candidate, "b", "2026-12-03T21:00:00Z")
        responses = [[first[0]], [first[1]], [second[0]], [second[1]]] * 3
        output = self.root / "evidence"
        lines = [
            f"2026-12-03T21:{minute:02d}:00Z RF diagnostics {group} "
            "interval=300s counters={'accepted_frames': 100}"
            for minute in (5, 10, 15, 20, 25)
            for group in GROUPS
        ]
        originals = {
            root: (root / "archive/weewx.sdb").read_bytes()
            for root in (self.baseline, self.candidate)
        }
        argv = [
            str(COLLECTOR),
            "--baseline",
            "baseline",
            "--candidate",
            "candidate",
            "--experiment-id",
            "test",
            "--end",
            "2026-12-03T21:25:00Z",
            "--preserve-evidence",
            "--output",
            str(output),
        ]
        with (
            patch.object(sys, "argv", argv),
            patch("rtldavis_experiment_discovery.docker_json", side_effect=responses),
            patch(
                "rtldavis_experiment_recovery.retrieve_logs",
                return_value=(lines, {"method": "range", "tail": None}),
            ),
        ):
            with self.assertRaises(SystemExit) as result:
                runpy.run_path(str(COLLECTOR), run_name="__main__")
        self.assertEqual(result.exception.code, 0)
        self.assertTrue(verify_manifest(output)["valid"])
        self.assertEqual(verify_manifest(output)["expected_files"], 7)
        config = json.loads((output / "experiment.json").read_text(encoding="utf-8"))
        collection = json.loads(
            (output / "collection.json").read_text(encoding="utf-8")
        )
        self.assertTrue(collection["coverage_target_met"])
        phase = config["phases"][0]
        self.assertEqual(phase["end"], "2026-12-03T21:25:00+00:00")
        for role in ("baseline", "candidate"):
            self.assertEqual(phase[role]["archive"], f"{role}.sdb")
            self.assertEqual(phase[role]["log"], f"{role}.log")
            self.assertNotIn("data_dir", phase[role])
        for root, original in originals.items():
            self.assertEqual((root / "archive/weewx.sdb").read_bytes(), original)
        for path in output.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(output.stat().st_mode & 0o777, 0o700)
        relocated = self.root / "relocated"
        output.rename(relocated)
        self.assertTrue(verify_manifest(relocated)["valid"])

    def test_changed_receiver_rejected(self):
        """Reject a receiver identity change during the final provenance check."""
        namespace = runpy.run_path(str(COLLECTOR))
        first = self.docker_fixture(self.baseline, "a", "2026-12-03T21:00:00Z")
        second = self.docker_fixture(self.candidate, "b", "2026-12-03T21:00:00Z")
        changed = {**first[0], "RestartCount": 1}
        responses = [[first[0]], [first[1]], [second[0]], [second[1]]] * 2
        responses.extend([[changed], [first[1]]])
        args = argparse.Namespace(
            baseline="baseline",
            candidate="candidate",
            baseline_archive=None,
            candidate_archive=None,
            baseline_log=None,
            candidate_log=None,
            experiment_id="test",
            phase_id="parallel",
            start="auto",
            end="2026-12-03T21:25:00Z",
        )
        output = self.root / "evidence"
        output.mkdir()
        lines = [
            f"2026-12-03T21:{minute:02d}:00Z RF diagnostics {group} "
            "interval=300s counters={'accepted_frames': 100}"
            for minute in (5, 10, 15, 20, 25)
            for group in GROUPS
        ]
        with (
            patch("rtldavis_experiment_discovery.docker_json", side_effect=responses),
            patch(
                "rtldavis_experiment_recovery.retrieve_logs",
                return_value=(lines, {"method": "range", "tail": None}),
            ),
        ):
            config, provenance = namespace["build_configuration"](args)
            with self.assertRaises(ValueError):
                namespace["preserve_evidence"](args, config, provenance, output)
        self.assertFalse((output / "manifest.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
