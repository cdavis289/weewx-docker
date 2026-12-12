"""Merge bounded log retrievals and explicitly supplied historical evidence."""

# Standard Python Libraries
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import re
import tempfile

# Third-Party Libraries
from rtldavis_experiment_config import timestamp
from rtldavis_experiment_logs import MAX_BYTES, relevant, retrieve_logs
from rtldavis_rf_comparison import analyze_log, log_timestamp

GROUPS = (
    "receiver",
    "radio",
    "demodulator",
    "frame",
    "receiver_storage",
    "gust_storage",
)
TAILS = (5000, 25000, 100000)
MAX_CHUNKS = 28
CHUNK_SECONDS = 21600


def normalize_record(line):
    """Normalize UTC fractional padding without rounding nanosecond timestamps."""
    match = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?"
        r"(Z|\+00:00)([ \t].*)?",
        line,
    )
    if match is None:
        return line
    seconds, fraction, _zone, message = match.groups()
    return f"{seconds}.{(fraction or '').ljust(9, '0')}Z{message or ''}"


def private_open(path):
    """Create new owner-only evidence without overwriting existing files."""
    return os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    )


def coverage(path, lower, upper, target):
    """Summarize collection coverage without replacing acceptance policy."""
    report = analyze_log(path, lower, upper)
    groups = {
        name: report["groups"].get(name, {}).get("nominal_coverage_percent") or 0
        for name in GROUPS
    }
    anomalies = {
        key: report[key]
        for key in (
            "malformed_lines",
            "overlapping_summaries",
            "negative_counter_deltas",
            "duplicate_summaries",
        )
    }
    return {
        "coverage_percent": groups,
        "minimum_coverage_percent": min(groups.values()),
        "anomalies": anomalies,
        "target_met": min(groups.values()) >= target and not any(anomalies.values()),
    }


def historical_records(path, lower, upper):
    """Read explicitly supplied bounded historical evidence."""
    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("Historical log must be a regular file within size limit")
    records = set()
    unparsed = 0
    total = 0
    with path.open("rb") as stream:
        for raw in stream:
            total += len(raw)
            if total > MAX_BYTES:
                raise ValueError("Historical log exceeded size limit")
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not relevant(line):
                continue
            try:
                epoch = log_timestamp(line)
            except (ValueError, IndexError, OverflowError):
                unparsed += 1
                records.add(line)
                continue
            if lower < epoch <= upper:
                records.add(line)
    return records, {
        "method": "historical",
        "source": str(path),
        "output_bytes": total,
        "unparsed_lines": unparsed,
        "retained_lines": len(records),
    }


def collect_logs(
    container_id,
    start,
    end,
    destination,
    historical=None,
    target=95.0,
    delivery_grace=0,
):
    """Preserve useful records across non-monotonic retrieval attempts.

    Historical inputs are operator-supplied, not authenticated container logs.
    The destination is new and is never overwritten.
    """
    if not math.isfinite(target) or not 0 < target <= 100:
        raise ValueError("Invalid coverage target")
    lower, upper = timestamp(start), timestamp(end)
    if lower >= upper:
        raise ValueError("Invalid collection window")
    if not math.isfinite(delivery_grace) or not 0 <= delivery_grace <= 300:
        raise ValueError("Invalid log delivery grace")
    delivery_upper = upper + delivery_grace
    delivery_end = (
        datetime.fromtimestamp(delivery_upper, timezone.utc).isoformat()
        if delivery_grace
        else end
    )
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    records = set()
    attempts = []
    retained_bytes = 0
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory) / "merged.log"

        def merge(new, metadata):
            nonlocal retained_bytes
            normalized = {normalize_record(line) for line in new}
            unique = normalized - records
            size = sum(len(line.encode("utf-8")) + 1 for line in unique)
            if retained_bytes + size > MAX_BYTES:
                raise ValueError("Merged log exceeded size limit")
            records.update(unique)
            retained_bytes += size
            ordered = sorted(records)
            with scratch.open("w", encoding="utf-8") as stream:
                for line in ordered:
                    stream.write(line + "\n")
            result = coverage(scratch, lower, upper, target)
            attempts.append(
                {
                    **metadata,
                    "normalized_duplicates": len(new) - len(normalized),
                    "already_retained_lines": len(normalized) - len(unique),
                    "new_unique_lines": len(unique),
                    "merged": result,
                }
            )
            return result

        new, metadata = retrieve_logs(container_id, start, delivery_end)
        result = merge(set(new), metadata)
        if historical is not None:
            new, metadata = historical_records(historical, lower, delivery_upper)
            result = merge(new, metadata)
        if not result["target_met"] and attempts[0].get("failure") in {
            "scan_limit",
            "timeout",
            "output_limit",
        }:
            # Retry bounded six-hour ranges; overlap one second so a
            # boundary record is not lost to Docker timestamp rounding.
            cursor = lower
            for _ in range(MAX_CHUNKS):
                if cursor >= delivery_upper or result["target_met"]:
                    break
                boundary = min(cursor + CHUNK_SECONDS, delivery_upper)
                chunk_start = datetime.fromtimestamp(
                    max(lower, cursor - 1), timezone.utc
                ).isoformat()
                chunk_end = datetime.fromtimestamp(boundary, timezone.utc).isoformat()
                new, metadata = retrieve_logs(container_id, chunk_start, chunk_end)
                result = merge(
                    set(new),
                    {**metadata, "chunk_start": chunk_start, "chunk_end": chunk_end},
                )
                cursor = boundary
        for tail in TAILS:
            if result["target_met"]:
                break
            new, metadata = retrieve_logs(container_id, start, delivery_end, tail=tail)
            result = merge(set(new), metadata)
        with private_open(destination) as stream:
            with scratch.open(encoding="utf-8") as source:
                for line in source:
                    stream.write(line)
    return {
        "path": str(destination),
        "target_percent": target,
        "attempts": attempts,
        "retained_lines": len(records),
        "retained_bytes": retained_bytes,
        "final": result,
    }
