"""Offline regression tests for preserved RTL-Davis experiment evidence."""

# Standard Python Libraries
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

# Third-Party Libraries
from rtldavis_experiment_config import timestamp
from rtldavis_experiment_logs import retrieve_logs
from rtldavis_experiment_manifest import create_manifest, verify_manifest
from rtldavis_experiment_recovery import (
    GROUPS,
    collect_logs,
    historical_records,
    normalize_record,
)
from rtldavis_experiment_snapshot import sha256_file, snapshot_archive

START = "2026-12-03T21:00:00Z"
END = "2026-12-03T21:10:00Z"
CONTAINER = "a" * 64


def summaries(minute):
    """Generate one five-minute summary for each diagnostic group."""
    return [
        f"2026-12-03T21:{minute:02d}:00.000000000Z "
        f"RF diagnostics {group} interval=300s counters={{'accepted_frames': 100}}"
        for group in GROUPS
    ]


def response(lines, tail=None):
    """Return synthetic Docker retrieval results."""
    return lines, {"method": "range" if tail is None else "tail", "tail": tail}


class EvidenceTests(unittest.TestCase):
    """Exercise preserved evidence using isolated temporary files."""

    def setUp(self):
        """Allocate disposable storage."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def archive(self):
        """Create a minimal valid archive."""
        source = self.root / "source.sdb"
        with closing(sqlite3.connect(source)) as db:
            db.execute(
                "CREATE TABLE archive (dateTime INTEGER PRIMARY KEY, "
                "interval INTEGER, usUnits INTEGER)"
            )
            db.execute("INSERT INTO archive VALUES (1796333400, 5, 1)")
            db.commit()
        return source

    def test_snapshot(self):
        """Preserve a consistent independent database and its fingerprint."""
        source = self.archive()
        original = sha256_file(source)
        destination = self.root / "copy.sdb"
        result = snapshot_archive(source, destination, 5)
        self.assertEqual(result["archive_latest_epoch"], 1796333400)
        self.assertEqual(result["sha256"], sha256_file(destination))
        self.assertEqual(sha256_file(source), original)
        self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(source)) as db:
            db.execute("INSERT INTO archive VALUES (1796333700, 5, 1)")
            db.commit()
        with closing(sqlite3.connect(destination)) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM archive").fetchone(), (1,)
            )

    def test_snapshot_exclusive(self):
        """Never overwrite a prior snapshot or its source."""
        source = self.archive()
        original = sha256_file(source)
        with self.assertRaises(FileExistsError):
            snapshot_archive(source, source, 5)
        self.assertEqual(sha256_file(source), original)

    def test_invalid_snapshot(self):
        """Remove a failed new backup without changing the source."""
        source = self.root / "invalid.sdb"
        source.write_bytes(b"not a database")
        destination = self.root / "copy.sdb"
        with self.assertRaises(sqlite3.Error):
            snapshot_archive(source, destination, 5)
        self.assertFalse(destination.exists())
        self.assertEqual(source.read_bytes(), b"not a database")

    def test_normalization(self):
        """Normalize padding while retaining distinct nanosecond timestamps."""
        first = "2026-12-03T21:05:00.849982770Z record"
        self.assertEqual(
            normalize_record(first),
            normalize_record(first.replace("849982770", "84998277")),
        )
        self.assertNotEqual(
            normalize_record(first),
            normalize_record(first.replace("849982770", "849982771")),
        )

    def test_early_stop(self):
        """Avoid fallback once every diagnostic group meets coverage."""
        with patch(
            "rtldavis_experiment_recovery.retrieve_logs",
            return_value=response(summaries(5) + summaries(10)),
        ) as retrieve:
            result = collect_logs(CONTAINER, START, END, self.root / "saved.log")
        self.assertTrue(result["final"]["target_met"])
        self.assertEqual(retrieve.call_count, 1)
        self.assertEqual((self.root / "saved.log").stat().st_mode & 0o777, 0o600)

    def test_recovery_union(self):
        """Keep records from earlier attempts even when a larger tail is worse."""
        responses = [
            response(summaries(5)[:3]),
            response(summaries(5)[3:], 5000),
            response(summaries(10), 25000),
        ]
        with patch(
            "rtldavis_experiment_recovery.retrieve_logs", side_effect=responses
        ) as retrieve:
            result = collect_logs(CONTAINER, START, END, self.root / "saved.log")
        self.assertTrue(result["final"]["target_met"])
        self.assertEqual(result["retained_lines"], 12)
        self.assertEqual(retrieve.call_count, 3)

    def test_insufficient_coverage(self):
        """Exhaust bounded fallback without declaring missing data complete."""
        with patch(
            "rtldavis_experiment_recovery.retrieve_logs",
            return_value=response(summaries(5)),
        ) as retrieve:
            result = collect_logs(CONTAINER, START, END, self.root / "saved.log")
        self.assertFalse(result["final"]["target_met"])
        self.assertEqual(retrieve.call_count, 4)

    def test_historical_merge(self):
        """Remove equivalent timestamp padding across historical and live logs."""
        history = self.root / "history.log"
        history.write_text(
            "\n".join(line.replace(".000000000Z", "Z") for line in summaries(5)),
            encoding="utf-8",
        )
        with patch(
            "rtldavis_experiment_recovery.retrieve_logs",
            return_value=response(summaries(5) + summaries(10)),
        ):
            result = collect_logs(
                CONTAINER, START, END, self.root / "saved.log", historical=history
            )
        self.assertTrue(result["final"]["target_met"])
        self.assertEqual(result["retained_lines"], 12)
        self.assertEqual(result["attempts"][1]["already_retained_lines"], 6)

    def test_conflicting_summary(self):
        """Keep differing counter values at the same summary timestamp."""
        lines = summaries(5) + summaries(10)
        lines.append(lines[0].replace("100", "99"))
        with patch(
            "rtldavis_experiment_recovery.retrieve_logs", return_value=response(lines)
        ):
            result = collect_logs(CONTAINER, START, END, self.root / "saved.log")
        self.assertFalse(result["final"]["target_met"])
        self.assertGreater(result["final"]["anomalies"]["duplicate_summaries"], 0)

    def test_historical_limit(self):
        """Reject oversized historical inputs before reading them."""
        history = self.root / "history.log"
        history.write_bytes(b"12345")
        with patch("rtldavis_experiment_recovery.MAX_BYTES", 4):
            with self.assertRaises(ValueError):
                historical_records(history, timestamp(START), timestamp(END))

    def test_log_command_rejection(self):
        """Reject invalid immutable identifiers and tail requests."""
        with patch("rtldavis_experiment_logs.subprocess.Popen") as popen:
            with self.assertRaises(ValueError):
                retrieve_logs("--help", START, END)
            with patch("rtldavis_experiment_logs.shutil.which", return_value="/bin/sh"):
                with self.assertRaises(ValueError):
                    retrieve_logs(CONTAINER, START, END, tail=100001)
            popen.assert_not_called()

    def test_log_retrieval(self):
        """Filter both streams before enforcing the retained-output limit."""
        fixture = self.root / "docker-fixture"
        fixture.write_text(
            "#!/bin/sh\n"
            "i=0\n"
            'while [ "$i" -lt 2000 ]; do\n'
            "  printf '%s\\n' 'unrelated high-volume message'\n"
            "  i=$((i + 1))\n"
            "done\n"
            f"printf '%s\\n' '{START} RF health excluded'\n"
            f"printf '%s\\n' '{END} RF health included'\n"
            "printf '%s\\n' 'RF diagnostics malformed' >&2\n",
            encoding="utf-8",
        )
        fixture.chmod(0o700)
        docker_path = str(fixture)
        with patch("rtldavis_experiment_logs.shutil.which", return_value=docker_path):
            lines, metadata = retrieve_logs(CONTAINER, START, END, max_bytes=1024)
            expected = [END + " RF health included", "RF diagnostics malformed"]
            self.assertEqual(lines, expected)
            self.assertEqual(metadata["unparsed_lines"], 1)
            self.assertGreater(metadata["output_bytes"], 1024)
            self.assertEqual(metadata["discarded_non_rf_lines"], 2000)
            self.assertIsNone(metadata["failure"])
            lines, metadata = retrieve_logs(CONTAINER, START, END, max_bytes=1)
            self.assertEqual(lines, [])
            self.assertEqual(metadata["failure"], "output_limit")

    def test_chunk_recovery(self):
        """Recover a failed full range without falling back to newest logs."""
        responses = [
            ([], {"method": "range", "failure": "scan_limit"}),
            response(summaries(5) + summaries(10)),
        ]
        with patch(
            "rtldavis_experiment_recovery.retrieve_logs", side_effect=responses
        ) as retrieve:
            result = collect_logs(CONTAINER, START, END, self.root / "saved.log")
        self.assertTrue(result["final"]["target_met"])
        self.assertEqual(retrieve.call_count, 2)
        self.assertIn("chunk_start", result["attempts"][1])

    def test_manifest_integrity(self):
        """Detect modified, missing and additional files after relocation."""
        evidence = self.root / "evidence"
        evidence.mkdir()
        path = evidence / "archive.sdb"
        path.write_bytes(b"original")
        create_manifest(evidence)
        relocated = self.root / "relocated"
        evidence.rename(relocated)
        path = relocated / path.name
        self.assertTrue(verify_manifest(relocated)["valid"])
        path.write_bytes(b"modified")
        self.assertEqual(verify_manifest(relocated)["modified"], [path.name])
        path.unlink()
        self.assertEqual(verify_manifest(relocated)["missing"], [path.name])
        path.write_bytes(b"original")
        (relocated / "extra").touch()
        self.assertEqual(verify_manifest(relocated)["unexpected"], ["extra"])
        (relocated / "extra").unlink()
        self.assertTrue(verify_manifest(relocated)["valid"])
        with self.assertRaises(FileExistsError):
            create_manifest(relocated)
        self.assertEqual((relocated / "manifest.json").stat().st_mode & 0o777, 0o600)

    def test_manifest_symlink(self):
        """Reject symbolic links rather than fingerprint external content."""
        source = self.root / "source"
        source.touch()
        (self.root / "link").symlink_to(source)
        with self.assertRaises(ValueError):
            create_manifest(self.root)

    def test_manifest_duplicate_keys(self):
        """Reject ambiguous serialized manifests."""
        (self.root / "manifest.json").write_text(
            '{"schema_version": 1, "schema_version": 1}', encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            verify_manifest(self.root)


if __name__ == "__main__":
    unittest.main(verbosity=2)
