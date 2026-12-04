"""Preserve consistent SQLite archive snapshots without stopping receivers."""

# Standard Python Libraries
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import time

# Third-Party Libraries
from rtldavis_experiment_archive import archive_latest


def sha256_file(path):
    """Hash a saved evidence file without loading it entirely into memory."""
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def snapshot_archive(source, destination, interval_minutes, timeout=30):
    """Copy a live SQLite archive through its online backup API.

    Each archive has its own consistent snapshot; this does not create a
    simultaneous transaction across receivers. The destination must be new.
    """
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    if not source.is_file():
        raise ValueError("Source archive must be a regular file")
    if timeout <= 0:
        raise ValueError("Backup timeout must be positive")
    deadline = time.monotonic() + timeout

    def progress(_status, _remaining, _total):
        if time.monotonic() >= deadline:
            raise TimeoutError("SQLite archive backup exceeded its time budget")

    # Reserve the destination exclusively before SQLite opens it.
    destination.touch(mode=0o600, exist_ok=False)
    try:
        with (
            closing(
                sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)
            ) as original,
            closing(sqlite3.connect(destination, timeout=5)) as copy,
        ):
            original.execute("PRAGMA query_only=ON")
            original.backup(copy, pages=128, progress=progress, sleep=0.05)
            copy.execute("PRAGMA journal_mode=DELETE")
            if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("Archive snapshot failed SQLite quick_check")

        latest = archive_latest(destination, interval_minutes)
        return {
            "source": str(source),
            "snapshot": str(destination),
            "archive_latest_epoch": latest,
            "size_bytes": destination.stat().st_size,
            "sha256": sha256_file(destination),
        }
    except BaseException:
        # Remove only the newly reserved destination, never source evidence.
        destination.unlink(missing_ok=True)
        raise
