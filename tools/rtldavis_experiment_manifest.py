"""Create and verify portable SHA-256 manifests for experiment evidence."""

# Standard Python Libraries
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

# Third-Party Libraries
from rtldavis_experiment_snapshot import sha256_file

MANIFEST_NAME = "manifest.json"


def evidence_files(directory):
    """Inventory regular evidence files without following symbolic links."""
    root = Path(directory).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Evidence root must be a directory")
    files = {}
    for current, directories, names in os.walk(root, followlinks=False):
        folder = Path(current)
        for name in directories:
            if (folder / name).is_symlink():
                raise ValueError("Evidence directories must not be symbolic links")
        for name in names:
            path = folder / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Unsupported evidence file: {relative}")
            if relative == MANIFEST_NAME:
                continue
            before = path.stat()
            digest = sha256_file(path)
            after = path.stat()
            if (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            ) != (
                after.st_dev,
                after.st_ino,
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise ValueError(f"Evidence changed while hashing: {relative}")
            files[relative] = {
                "size_bytes": after.st_size,
                "sha256": digest,
            }
    return dict(sorted(files.items()))


def create_manifest(directory):
    """Write a new manifest, never replacing a previous evidence manifest."""
    root = Path(directory).resolve(strict=True)
    destination = root / MANIFEST_NAME
    files = evidence_files(root)
    if not files:
        raise ValueError("Cannot manifest an empty evidence directory")
    manifest = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "algorithm": "sha256",
        "files": files,
    }
    encoded = json.dumps(manifest, indent=2, allow_nan=False) + "\n"
    with os.fdopen(
        os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as stream:
        stream.write(encoded)
    return manifest


def unique_object(pairs):
    """Reject ambiguous JSON objects containing duplicate keys."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate manifest key")
        result[key] = value
    return result


def verify_manifest(directory):
    """Compare saved fingerprints with the complete current file inventory."""
    root = Path(directory).resolve(strict=True)
    path = root / MANIFEST_NAME
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular evidence manifest")
    with path.open(encoding="utf-8") as stream:
        manifest = json.load(stream, object_pairs_hook=unique_object)
    if (
        not isinstance(manifest, dict)
        or type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
        or manifest.get("algorithm") != "sha256"
        or not isinstance(manifest.get("files"), dict)
        or not manifest["files"]
    ):
        raise ValueError("Unsupported or empty evidence manifest")
    expected = manifest["files"]
    for name, entry in expected.items():
        parts = name.split("/")
        if (
            any(part in ("", ".", "..") for part in parts)
            or name == MANIFEST_NAME
            or not isinstance(entry, dict)
            or set(entry) != {"size_bytes", "sha256"}
            or type(entry["size_bytes"]) is not int
            or entry["size_bytes"] < 0
            or not isinstance(entry["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        ):
            raise ValueError("Invalid manifest file entry")
    actual = evidence_files(root)
    missing = sorted(expected.keys() - actual.keys())
    unexpected = sorted(actual.keys() - expected.keys())
    modified = sorted(
        name
        for name in expected.keys() & actual.keys()
        if expected[name] != actual[name]
    )
    return {
        "valid": not (missing or unexpected or modified),
        "expected_files": len(expected),
        "actual_files": len(actual),
        "missing": missing,
        "unexpected": unexpected,
        "modified": modified,
    }
