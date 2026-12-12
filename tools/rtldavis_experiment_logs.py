"""Retrieve bounded read-only Docker RF log evidence for an experiment."""

# Standard Python Libraries
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess  # nosec B404 - required for Docker log retrieval
import time

# Third-Party Libraries
from rtldavis_experiment_config import timestamp
from rtldavis_rf_comparison import log_timestamp

MAX_BYTES = 32 * 1024 * 1024
MAX_TAIL = 100000
MAX_SCAN_BYTES = 512 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024


def relevant(line):
    """Retain diagnostic markers, including malformed diagnostic messages."""
    return any(
        marker in line
        for marker in (
            "RF diagnostics",
            "RF health",
            "Wind indexed gust shadow",
            "Wind Type 9 report",
            "Wind indexed gust report",
        )
    )


def stream_records(process, lower, upper, timeout, max_bytes):
    """Drain both pipes concurrently with bounded memory and a deadline."""
    records = set()
    retained = scanned = discarded = unparsed = 0
    reason = None
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as selector:
        for stream in (process.stdout, process.stderr):
            selector.register(stream, selectors.EVENT_READ, bytearray())
        while selector.get_map() and reason is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reason = "timeout"
                break
            for key, _ in selector.select(remaining):
                chunk = os.read(key.fd, 65536)
                scanned += len(chunk)
                if scanned > MAX_SCAN_BYTES:
                    reason = "scan_limit"
                    break
                buffer = key.data
                buffer.extend(chunk)
                if not chunk:
                    selector.unregister(key.fileobj)
                    buffer.extend(b"\n")
                while True:
                    end = buffer.find(b"\n")
                    if end < 0:
                        break
                    raw = bytes(buffer[:end])
                    del buffer[: end + 1]
                    if len(raw) > MAX_LINE_BYTES:
                        reason = "line_limit"
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip("\r")
                    if not relevant(line):
                        discarded += bool(line)
                        continue
                    try:
                        epoch = log_timestamp(line)
                    except (ValueError, IndexError, OverflowError):
                        unparsed += 1
                        # Keep malformed RF evidence visible to the evaluator.
                        epoch = None
                    if epoch is not None and not lower < epoch <= upper:
                        continue
                    if line not in records:
                        retained += len(line.encode("utf-8")) + 1
                        if retained > max_bytes:
                            reason = "output_limit"
                            break
                        records.add(line)
                if reason is None and len(buffer) > MAX_LINE_BYTES:
                    reason = "line_limit"
                if reason is not None:
                    break
    return records, scanned, discarded, unparsed, reason


def retrieve_logs(container_id, start, end, tail=None, timeout=30, max_bytes=MAX_BYTES):
    """Return RF-only records; raw scanned bytes have a separate safety cap."""
    if not re.fullmatch(r"[0-9a-f]{64}", container_id):
        raise ValueError("Expected an immutable container ID")
    lower, upper = timestamp(start), timestamp(end)
    if lower >= upper:
        raise ValueError("Invalid log time window")
    if timeout <= 0 or max_bytes <= 0:
        raise ValueError("Retrieval limits must be positive")
    docker = shutil.which("docker")
    if docker is None:
        raise ValueError("Docker executable not found")
    command = [
        str(Path(docker).resolve(strict=True)),
        "logs",
        "--timestamps",
        "--until",
        end,
    ]
    if tail is None:
        command.extend(["--since", start])
    else:
        if type(tail) is not int or not 1 <= tail <= MAX_TAIL:
            raise ValueError("Invalid bounded tail size")
        command.extend(["--tail", str(tail)])
    command.append(container_id)
    with subprocess.Popen(  # nosec B603 - fixed command and validated ID
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as process:
        try:
            records, scanned, discarded, unparsed, reason = stream_records(
                process, lower, upper, timeout, max_bytes
            )
            if reason is None:
                try:
                    process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    reason = "timeout"
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
        returncode = process.returncode
    if returncode and reason is None:
        reason = "docker_exit"
    if reason is not None:
        records.clear()
    ordered = sorted(records)
    return ordered, {
        "method": "range" if tail is None else "tail",
        "tail": tail,
        "returncode": returncode,
        "failure": reason,
        "output_bytes": scanned,
        "retained_bytes": sum(len(line.encode("utf-8")) + 1 for line in ordered),
        "discarded_non_rf_lines": discarded,
        "unparsed_lines": unparsed,
        "retained_lines": len(ordered),
        "first_timestamp": ordered[0].split()[0] if ordered else None,
        "last_timestamp": ordered[-1].split()[0] if ordered else None,
    }
