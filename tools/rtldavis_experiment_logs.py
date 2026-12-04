"""Retrieve bounded read-only Docker log evidence for an experiment."""

# Standard Python Libraries
from pathlib import Path
import re
import shutil
import subprocess  # nosec B404 - required for Docker log retrieval
import tempfile
import time

# Third-Party Libraries
from rtldavis_experiment_config import timestamp
from rtldavis_rf_comparison import log_timestamp

MAX_BYTES = 32 * 1024 * 1024
MAX_TAIL = 100000


def retrieve_logs(container_id, start, end, tail=None, timeout=30, max_bytes=MAX_BYTES):
    """Return timestamped records and retrieval metadata.

    Capture streams separately in temporary files. Bound retained output and
    terminate the child if observed output exceeds the limit.
    """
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
    reason = None
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        with subprocess.Popen(  # nosec B603 - fixed command and validated ID
            command, stdout=stdout, stderr=stderr
        ) as process:
            deadline = time.monotonic() + timeout
            try:
                while process.poll() is None:
                    if stdout.tell() + stderr.tell() > max_bytes:
                        reason = "output_limit"
                        break
                    if time.monotonic() >= deadline:
                        reason = "timeout"
                        break
                    time.sleep(0.05)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
            returncode = process.returncode
        size = stdout.tell() + stderr.tell()
        if size > max_bytes:
            reason = "output_limit"
        records = set()
        unparsed = 0
        if reason is None:
            for stream in (stdout, stderr):
                stream.seek(0)
                for raw in stream:
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    try:
                        epoch = log_timestamp(line)
                    except (ValueError, IndexError, OverflowError):
                        unparsed += 1
                        continue
                    if lower < epoch <= upper:
                        records.add(line)
    ordered = sorted(records, key=lambda line: (log_timestamp(line), line))
    return ordered, {
        "method": "range" if tail is None else "tail",
        "tail": tail,
        "returncode": returncode,
        "failure": reason,
        "output_bytes": size,
        "unparsed_lines": unparsed,
        "retained_lines": len(ordered),
        "first_timestamp": ordered[0].split()[0] if ordered else None,
        "last_timestamp": ordered[-1].split()[0] if ordered else None,
    }
