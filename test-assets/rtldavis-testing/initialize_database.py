"""Initialize and validate the isolated RTL-Davis testing database."""

import sqlite3
import sys
from pathlib import Path

from configobj import ConfigObj

import weewx.manager

sys.path.insert(0, "/data/bin")

from user.rtldavis_test_schema import schema


def validate_database(path):
    """Validate an existing database without modifying it."""

    with sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    ) as connection:

        result = connection.execute(
            "PRAGMA quick_check"
        ).fetchall()

        if result != [("ok",)]:
            raise RuntimeError(f"Database integrity check failed: {result}")

        columns = {
            row[1]: row[2].upper()
            for row in connection.execute(
                "PRAGMA table_info(archive)"
            )
        }

        expected = {name for name, _ in schema["table"]}
        missing = expected - columns.keys()

        if missing:
            raise RuntimeError(
                "Missing archive columns: "
                + ", ".join(sorted(missing))
            )

        # Validate declared SQLite types for required columns.
        expected_types = {
            name: definition.split()[0].upper()
            for name, definition in schema["table"]
        }

        mismatches = [
            f"{name}: expected {expected_type}, found {columns[name]}"
            for name, expected_type in expected_types.items()
            if columns[name] != expected_type
        ]

        if mismatches:
            raise RuntimeError(
                "Incompatible archive column types: "
                + "; ".join(sorted(mismatches))
            )

        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

        expected_tables = {
            f"archive_day_{name}"
            for name, _ in schema["day_summaries"]
        }

        expected_tables.add("archive_day__metadata")

        missing_tables = expected_tables - tables

        if missing_tables:
            raise RuntimeError(
                "Missing daily summary tables: "
                + ", ".join(sorted(missing_tables))
            )

        records = connection.execute(
            "SELECT COUNT(*) FROM archive"
        ).fetchone()[0]

        print(f"Archive columns: {len(columns)}")
        print(f"Database tables: {len(tables)}")
        print(f"Archive records: {records}")
        print("Database compatibility validation passed.")


def main():
    config = ConfigObj("/data/weewx.conf", file_error=True)

    if config.get("WEEWX_ROOT") != "/data":
        raise RuntimeError("WEEWX_ROOT must be /data")

    archive = config["StdArchive"]
    binding = config["DataBindings"]["wx_binding"]
    database = config["Databases"]["archive_sqlite"]
    sqlite = config["DatabaseTypes"]["SQLite"]

    required = (
        (archive, "data_binding", "wx_binding"),
        (binding, "database", "archive_sqlite"),
        (binding, "table_name", "archive"),
        (binding, "manager", "weewx.manager.DaySummaryManager"),
        (binding, "schema", "user.rtldavis_test_schema.schema"),
        (database, "database_type", "SQLite"),
        (sqlite, "driver", "weedb.sqlite"),
        (sqlite, "SQLITE_ROOT", "/data/archive"),
    )

    for section, key, expected in required:
        if section.get(key) != expected:
            raise RuntimeError(
                f"Invalid testing database setting: {key}"
            )

    filename = database["database_name"]

    if Path(filename).name != filename or not filename.endswith(".sdb"):
        raise RuntimeError("Invalid testing database filename")

    path = Path("/data/archive") / filename

    if path.is_symlink():
        raise RuntimeError("Database must not be a symbolic link")

    if path.exists():
        if not path.is_file():
            raise RuntimeError("Database path is not a regular file")

        print(f"Validating existing database: {path}")
    else:
        print(f"Initializing new database: {path}")

        with weewx.manager.open_manager_with_config(
            config,
            "wx_binding",
            initialize=True,
        ):
            pass

    validate_database(path)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"ERROR: {error}") from error
