#!/usr/bin/env python3
"""Safely add extended RTL-Davis wind observations to a WeeWX archive."""

# Standard Python Libraries
import argparse
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import sys

WIND_FIELDS = (
    "windGust10",
    "windGust10Raw",
    "windGust5Rx",
    "windGust10Rx",
    "windGust10RxAtIss",
    "windGust10Age",
    "windGust10Timestamp",
    "windGust5RxSamples",
    "windGust10RxSamples",
    "windGust10RxSpan",
    "windGust10RxSamplesAtIss",
    "windGust10RxSpanAtIss",
)

SCALAR_SCHEMA = (
    ("dateTime", "INTEGER", 1, None, 1),
    ("min", "REAL", 0, None, 0),
    ("mintime", "INTEGER", 0, None, 0),
    ("max", "REAL", 0, None, 0),
    ("maxtime", "INTEGER", 0, None, 0),
    ("sum", "REAL", 0, None, 0),
    ("count", "INTEGER", 0, None, 0),
    ("wsum", "REAL", 0, None, 0),
    ("sumtime", "INTEGER", 0, None, 0),
)


def quote(name):
    """Quote a SQLite identifier."""
    return '"' + name.replace('"', '""') + '"'


def table_info(conn, table):
    """Return column definitions without positional indexes."""
    return tuple(
        tuple(row[1:]) for row in conn.execute(f"PRAGMA table_info({quote(table)})")
    )


def schema_objects(conn):
    """Return existing SQLite schema objects."""
    return {
        (kind, name): (table, sql)
        for kind, name, table, sql in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master"
        )
    }


def check_integrity(conn):
    """Reject an inconsistent database."""
    result = conn.execute("PRAGMA integrity_check").fetchall()
    if result != [("ok",)]:
        raise RuntimeError(f"Integrity check failed: {result}")


def fingerprint(conn, table, columns):
    """Fingerprint all selected values in stable row order."""
    projection = ", ".join(quote(name) for name in columns)
    digest = hashlib.sha256()
    count = 0

    # Identifiers are escaped using quote().
    sql = f"SELECT {projection} FROM {quote(table)} ORDER BY rowid"  # nosec B608
    for row in conn.execute(sql):
        digest.update(repr(tuple(row)).encode("utf-8"))
        digest.update(b"\n")
        count += 1

    return count, digest.hexdigest()


def inspect_schema(conn):
    """Validate the archive and determine missing wind fields."""
    objects = schema_objects(conn)
    columns = {row[0]: row for row in table_info(conn, "archive")}

    for name in (
        "dateTime",
        "usUnits",
        "interval",
        "windSpeed",
        "windGust",
    ):
        if name not in columns:
            raise RuntimeError(f"Missing required column: {name}")

    if table_info(conn, "archive_day_windGust") != SCALAR_SCHEMA:
        raise RuntimeError("Unsupported scalar daily summary schema")

    metadata = dict(conn.execute("SELECT name, value FROM archive_day__metadata"))

    if metadata.get("Version") != "4.0":
        raise RuntimeError("Unsupported daily summary version")

    missing = []

    for name in WIND_FIELDS:
        table = f"archive_day_{name}"
        column_exists = name in columns
        table_exists = ("table", table) in objects

        if column_exists != table_exists:
            raise RuntimeError(f"Incomplete existing schema: {name}")

        if not column_exists:
            missing.append(name)
            continue

        if columns[name] != (name, "REAL", 0, None, 0):
            raise RuntimeError(f"Incompatible wind column: {name}")

        if table_info(conn, table) != SCALAR_SCHEMA:
            raise RuntimeError(f"Incompatible summary table: {table}")

    return missing


def migrate(path, apply=False):
    """Inspect or atomically migrate an existing SQLite database."""
    path = Path(path)

    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Expected an existing regular database file")

    path = path.resolve()
    mode = "rw" if apply else "ro"

    with closing(
        sqlite3.connect(
            path.as_uri() + f"?mode={mode}",
            uri=True,
            timeout=5,
            isolation_level=None,
        )
    ) as conn:

        conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")

        try:
            check_integrity(conn)
            missing = inspect_schema(conn)

            print(f"Database: {path}")
            print(f"Mode: {'APPLY' if apply else 'DRY RUN'}")
            print(f"Missing wind fields: {len(missing)}")

            for name in missing:
                print(f"  Add {name} and archive_day_{name}")

            if not missing:
                print("Schema already complete; no changes required.")
                conn.rollback()
                return

            if not apply:
                print("Dry run complete; database unchanged.")
                conn.rollback()
                return

            before_objects = schema_objects(conn)
            before_archive = table_info(conn, "archive")

            projections = {
                name: tuple(row[0] for row in table_info(conn, name))
                for kind, name in before_objects
                if kind == "table"
            }

            before = {
                name: fingerprint(conn, name, columns)
                for name, columns in projections.items()
            }

            scalar_definition = (
                "dateTime INTEGER NOT NULL PRIMARY KEY, "
                "min REAL, mintime INTEGER, "
                "max REAL, maxtime INTEGER, "
                "sum REAL, count INTEGER, "
                "wsum REAL, sumtime INTEGER"
            )

            for name in missing:
                conn.execute(f"ALTER TABLE archive " f"ADD COLUMN {quote(name)} REAL")

                table = quote(f"archive_day_{name}")

                conn.execute(f"CREATE TABLE {table} ({scalar_definition})")

            if inspect_schema(conn):
                raise RuntimeError("Migration schema incomplete")

            after_archive = table_info(conn, "archive")

            if after_archive[: len(before_archive)] != before_archive:
                raise RuntimeError("Existing archive schema changed")

            after_objects = schema_objects(conn)

            for key, definition in before_objects.items():
                if key == ("table", "archive"):
                    continue

                if after_objects.get(key) != definition:
                    raise RuntimeError(f"Schema object changed: {key}")

            for name, columns in projections.items():
                if fingerprint(conn, name, columns) != before[name]:
                    raise RuntimeError(f"Historical data changed: {name}")

            for name in missing:
                count = conn.execute(
                    f"SELECT COUNT(*) FROM archive "
                    f"WHERE {quote(name)} IS NOT NULL"  # nosec B608
                ).fetchone()[0]

                if count:
                    raise RuntimeError(f"Unexpected historical values: {name}")

                table = quote(f"archive_day_{name}")

                # Table identifier is already quoted.

                sql = f"SELECT COUNT(*) FROM {table}"  # nosec B608

                if conn.execute(sql).fetchone()[0]:
                    raise RuntimeError(f"Unexpected summary values: {name}")

            check_integrity(conn)

            conn.commit()

            print(f"Historical tables preserved: {len(before)}")
            print(f"Historical archive records: {before['archive'][0]}")
            print(f"Archive columns: {len(after_archive)}")
            print("Database integrity: PASS")
            print("Historical data equivalence: PASS")
            print("Migration committed successfully.")

        except BaseException:
            conn.rollback()
            raise


def main():
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--database",
        required=True,
        type=Path,
        help="Existing SQLite archive database",
    )

    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply migration; default is read-only inspection",
    )

    args = parser.parse_args()

    try:
        migrate(args.database, args.apply)
    except (OSError, sqlite3.Error, RuntimeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
