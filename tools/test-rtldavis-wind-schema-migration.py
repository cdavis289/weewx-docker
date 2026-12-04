#!/usr/bin/env python3
"""Regression tests for the RTL-Davis wind schema migration."""

# Standard Python Libraries
from contextlib import closing, redirect_stdout
import io
from pathlib import Path
import runpy
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

MODULE = runpy.run_path(
    str(Path(__file__).with_name("migrate-rtldavis-wind-schema.py"))
)

MIGRATE = MODULE["migrate"]
FIELDS = MODULE["WIND_FIELDS"]
GLOBALS = MIGRATE.__globals__

SCALAR = (
    "dateTime INTEGER NOT NULL PRIMARY KEY, "
    "min REAL, mintime INTEGER, "
    "max REAL, maxtime INTEGER, "
    "sum REAL, count INTEGER, "
    "wsum REAL, sumtime INTEGER"
)


class MigrationTests(unittest.TestCase):
    """Verify migration correctness and failure safety."""

    def setUp(self):
        """Create an isolated synthetic WeeWX database."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.db = Path(self.temp.name) / "archive.sdb"

        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript(
                """
                CREATE TABLE archive (
                    dateTime INTEGER NOT NULL PRIMARY KEY,
                    usUnits INTEGER NOT NULL,
                    interval INTEGER NOT NULL,
                    windSpeed REAL,
                    windGust REAL,
                    outTemp REAL
                );

                INSERT INTO archive VALUES
                    (1796413800, 1, 5, 4.5, 10.0, 60.0),
                    (1796414100, 1, 5, 5.0, 12.5, 61.0);

                CREATE TABLE archive_day__metadata (
                    name CHAR(20) NOT NULL PRIMARY KEY,
                    value TEXT
                );

                INSERT INTO archive_day__metadata VALUES
                    ('Version', '4.0'),
                    ('lastUpdate', '1796414100');
            """
            )

            for name in ("windSpeed", "windGust", "outTemp"):
                conn.execute(f"CREATE TABLE archive_day_{name} ({SCALAR})")

                conn.execute(
                    f"INSERT INTO archive_day_{name} VALUES "  # nosec B608
                    "(1796342400, 1, 1796413800, "
                    "12.5, 1796414100, 13.5, 2, 4050, 600)"
                )

            conn.commit()

    def execute(self, sql, args=()):
        """Execute SQL on the synthetic database."""
        with closing(sqlite3.connect(self.db)) as conn:
            result = conn.execute(sql, args).fetchall()
            conn.commit()
            return result

    def migrate(self, apply=False):
        """Run the migration without verbose output."""
        with redirect_stdout(io.StringIO()):
            MIGRATE(self.db, apply)

    def columns(self):
        """Return archive column names."""
        return [row[1] for row in self.execute("PRAGMA table_info(archive)")]

    def add_pair(self, field, column_type="REAL"):
        """Create an existing column and daily summary pair."""
        self.execute(f"ALTER TABLE archive ADD COLUMN " f"{field} {column_type}")
        self.execute(f"CREATE TABLE archive_day_{field} ({SCALAR})")

    def test_dry_run_unchanged(self):
        """Verify that dry runs preserve database bytes."""
        before = self.db.read_bytes()
        self.migrate()
        self.assertEqual(self.db.read_bytes(), before)

    def test_successful_migration(self):
        """Verify all required columns and summaries are created."""
        self.migrate(apply=True)

        self.assertEqual(len(self.columns()), 18)

        for field in FIELDS:
            self.assertIn(field, self.columns())

            self.assertEqual(
                self.execute(f"SELECT {field} FROM archive"),  # nosec B608
                [(None,), (None,)],
            )

            self.assertEqual(
                self.execute(f"SELECT COUNT(*) FROM archive_day_{field}"),  # nosec B608
                [(0,)],
            )

        self.assertEqual(
            self.execute("PRAGMA integrity_check"),
            [("ok",)],
        )

    def test_preserve_existing_data(self):
        """Verify historical archive and summary values are preserved."""
        tables = (
            "archive",
            "archive_day_windGust",
            "archive_day_windSpeed",
            "archive_day_outTemp",
            "archive_day__metadata",
        )

        before = {
            table: self.execute(f"SELECT * FROM {table} ORDER BY rowid")  # nosec B608
            for table in tables
        }

        self.migrate(apply=True)

        for table in tables:
            after = self.execute(f"SELECT * FROM {table} ORDER BY rowid")  # nosec B608

            if table == "archive":
                after = [row[:6] for row in after]

            self.assertEqual(after, before[table], table)

    def test_idempotent_migration(self):
        """Verify repeated migrations leave the database unchanged."""
        self.migrate(apply=True)

        before = self.db.read_bytes()

        self.migrate(apply=True)

        self.assertEqual(self.db.read_bytes(), before)

    def test_preserve_existing_wind_pair(self):
        """Verify existing compatible wind observations are preserved."""
        field = FIELDS[0]

        self.add_pair(field)

        self.execute(f"UPDATE archive SET {field}=15.5")  # nosec B608

        self.execute(
            f"INSERT INTO archive_day_{field} "  # nosec B608
            "VALUES (1796342400, 15.5, 1796413800, "
            "15.5, 1796414100, 31, 2, 9300, 600)"
        )

        summary = self.execute(f"SELECT * FROM archive_day_{field}")  # nosec B608

        self.migrate(apply=True)

        self.assertEqual(
            self.execute(f"SELECT {field} FROM archive"),  # nosec B608
            [(15.5,), (15.5,)],
        )

        self.assertEqual(
            self.execute(f"SELECT * FROM archive_day_{field}"),  # nosec B608
            summary,
        )

    def test_reject_column_without_summary(self):
        """Reject an archive column without its daily summary."""
        self.execute(f"ALTER TABLE archive ADD COLUMN {FIELDS[0]} REAL")

        before = self.db.read_bytes()

        with self.assertRaisesRegex(RuntimeError, "Incomplete existing schema"):
            self.migrate(apply=True)

        self.assertEqual(self.db.read_bytes(), before)

    def test_reject_summary_without_column(self):
        """Reject a daily summary without its archive column."""
        self.execute(f"CREATE TABLE archive_day_{FIELDS[0]} ({SCALAR})")

        before = self.db.read_bytes()

        with self.assertRaisesRegex(RuntimeError, "Incomplete existing schema"):
            self.migrate(apply=True)

        self.assertEqual(self.db.read_bytes(), before)

    def test_reject_wrong_column_type(self):
        """Reject incompatible wind observation column types."""
        self.add_pair(FIELDS[0], "TEXT")

        before = self.db.read_bytes()

        with self.assertRaisesRegex(RuntimeError, "Incompatible wind column"):
            self.migrate(apply=True)

        self.assertEqual(self.db.read_bytes(), before)

    def test_reject_wrong_summary_schema(self):
        """Reject incompatible scalar daily summary schemas."""
        self.execute(f"ALTER TABLE archive ADD COLUMN {FIELDS[0]} REAL")

        self.execute(
            f"CREATE TABLE archive_day_{FIELDS[0]} " "(dateTime INTEGER PRIMARY KEY)"
        )

        before = self.db.read_bytes()

        with self.assertRaisesRegex(RuntimeError, "Incompatible summary table"):
            self.migrate(apply=True)

        self.assertEqual(self.db.read_bytes(), before)

    def test_reject_wrong_metadata_version(self):
        """Reject unsupported daily summary metadata versions."""
        self.execute(
            "UPDATE archive_day__metadata " "SET value='3.0' WHERE name='Version'"
        )

        before = self.db.read_bytes()

        with self.assertRaisesRegex(RuntimeError, "Unsupported daily summary version"):
            self.migrate(apply=True)

        self.assertEqual(self.db.read_bytes(), before)

    def test_rollback_after_ddl(self):
        """Verify rollback after transactional schema modifications."""
        original_check = GLOBALS["check_integrity"]
        calls = 0

        def fail_final_check(conn):
            nonlocal calls
            calls += 1

            if calls == 2:
                raise RuntimeError("Injected final validation failure")

            original_check(conn)

        before = self.db.read_bytes()

        with patch.dict(
            GLOBALS,
            {"check_integrity": fail_final_check},
        ):
            with self.assertRaisesRegex(
                RuntimeError, "Injected final validation failure"
            ):
                self.migrate(apply=True)

        self.assertEqual(calls, 2)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(len(self.columns()), 6)

    def test_reject_missing_database(self):
        """Reject missing databases without creating files."""
        missing = self.db.with_name("missing.sdb")

        with self.assertRaisesRegex(RuntimeError, "existing regular database"):
            MIGRATE(missing, True)

        self.assertFalse(missing.exists())

    def test_reject_symlink(self):
        """Reject symbolic links as migration targets."""
        link = self.db.with_name("link.sdb")
        link.symlink_to(self.db)

        with self.assertRaisesRegex(RuntimeError, "existing regular database"):
            MIGRATE(link, True)

    def test_database_lock(self):
        """Verify migration fails safely when the database is locked."""
        before = self.db.read_bytes()

        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("BEGIN IMMEDIATE")

            with self.assertRaises(sqlite3.OperationalError):
                self.migrate(apply=True)

            conn.rollback()

        self.assertEqual(self.db.read_bytes(), before)

    def test_preserve_indexes_and_triggers(self):
        """Verify existing indexes and triggers remain unchanged."""
        self.execute("CREATE INDEX archive_gust_index " "ON archive(windGust)")

        self.execute(
            """
            CREATE TRIGGER archive_update_trigger
            AFTER UPDATE ON archive
            BEGIN
                SELECT 1;
            END
        """
        )

        query = (
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE type IN ('index', 'trigger') "
            "ORDER BY type, name"
        )

        before = self.execute(query)

        self.migrate(apply=True)

        self.assertEqual(self.execute(query), before)

    def test_no_unrelated_columns_added(self):
        """Verify migration adds only required wind observations."""
        self.migrate(apply=True)

        self.assertNotIn("illuminance", self.columns())


if __name__ == "__main__":
    unittest.main(verbosity=2)
