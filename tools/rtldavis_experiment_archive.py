"""Discover SQLite archives and select fixed read-only evaluation boundaries."""

# Standard Python Libraries
from contextlib import closing
from datetime import datetime, timezone
import math
from pathlib import Path, PurePosixPath
import re
import sqlite3

# Third-Party Libraries
from rtldavis_experiment_config import timestamp
from rtldavis_experiment_source import read_regular, scalar

SECTIONS = {"StdArchive", "DataBindings", "Databases", "DatabaseTypes"}
KEYS = {
    ("StdArchive",): {"data_binding"},
    ("DataBindings", "*"): {"database", "table_name"},
    ("Databases", "*"): {"database_name", "database_type"},
    ("DatabaseTypes", "*"): {"SQLITE_ROOT"},
}


def archive_settings(data_dir):
    """Parse the explicit subset of ConfigObj needed for archive discovery."""
    source = read_regular(data_dir, Path("weewx.conf")).decode("utf-8")
    path = ()
    sections = set()
    values = {}
    for raw in source.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            match = re.fullmatch(r"(\[+)([^\[\]]+)(\]+)\s*(?:#.*)?", line)
            if not match or len(match[1]) != len(match[3]):
                raise ValueError("Unsupported configuration section syntax")
            depth = len(match[1])
            if depth > len(path) + 1:
                raise ValueError("Invalid configuration nesting")
            path = (*path[: depth - 1], match[2].strip())
            if path[0] in SECTIONS:
                if path in sections:
                    raise ValueError("Duplicate archive configuration section")
                sections.add(path)
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        pattern = path if len(path) < 2 else (path[0], "*", *path[2:])
        if not separator or key not in KEYS.get(pattern, set()):
            continue
        entry = (*path, key)
        if entry in values:
            raise ValueError("Duplicate archive configuration setting")
        values[entry] = scalar(value)
    return values


def resolve_archive(data_dir, override=None):
    """Resolve the configured archive within the /data bind mount."""
    root = Path(data_dir).resolve(strict=True)
    if override is not None:
        path = Path(override).expanduser().absolute()
    else:
        values = archive_settings(root)
        try:
            binding = values[("StdArchive", "data_binding")]
            database = values[("DataBindings", binding, "database")]
            table = values.get(("DataBindings", binding, "table_name"), "archive")
            kind = values[("Databases", database, "database_type")]
            filename = values[("Databases", database, "database_name")]
            directory = values[("DatabaseTypes", kind, "SQLITE_ROOT")]
        except KeyError as exc:
            raise ValueError("Incomplete explicit archive configuration") from exc
        if kind != "SQLite" or table != "archive":
            raise ValueError("Only SQLite archive tables are supported")
        name = PurePosixPath(filename)
        folder = PurePosixPath(directory)
        if (
            name.name != filename
            or name.suffix != ".sdb"
            or ".." in folder.parts
            or "%" in directory
            or "$" in directory
            or "%" in filename
            or "$" in filename
        ):
            raise ValueError("Unsupported SQLite path configuration")
        if folder.is_absolute():
            try:
                folder = folder.relative_to("/data")
            except ValueError as exc:
                raise ValueError("SQLite root must be within /data") from exc
        else:
            # The supported container layout uses /data as WEEWX_ROOT.
            pass
        path = root / Path(str(folder)) / filename
    resolved = path.resolve(strict=True)
    if resolved != path or not resolved.is_relative_to(root):
        raise ValueError("Archive must be a nonsymlink path inside the data mount")
    if not resolved.is_file():
        raise ValueError("Archive must be a regular file")
    return resolved


def archive_latest(path, interval_minutes):
    """Read the newest archive timestamp without creating or modifying a DB."""
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    ) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute(
            "SELECT dateTime, interval, usUnits FROM archive "
            "ORDER BY dateTime DESC LIMIT 1"
        ).fetchone()
    if row is None:
        raise ValueError("Archive contains no records")
    end, interval, units = row
    if (
        type(end) is not int
        or end <= 0
        or end % (interval_minutes * 60)
        or interval != interval_minutes
        or units not in (1, 16, 17)
    ):
        raise ValueError("Invalid latest archive record metadata")
    return end


def evaluation_boundary(start, baseline, candidate, interval_minutes, end=None):
    """Cap the requested window at both archive high-water marks and now."""
    step = interval_minutes * 60
    start_epoch = timestamp(start)
    limits = [baseline, candidate, datetime.now(timezone.utc).timestamp()]
    if end is not None:
        limits.append(timestamp(end))
    boundary = math.floor(min(limits) / step) * step
    if boundary <= math.ceil(start_epoch / step) * step:
        raise ValueError("No complete archive intervals in evaluation window")
    return datetime.fromtimestamp(boundary, timezone.utc).isoformat()
