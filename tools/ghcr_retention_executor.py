"""Plan and execute bounded GHCR cleanup from fresh registry evidence."""

# Standard Python Libraries
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import re
import shutil
import subprocess  # nosec B404
import time

# Third-Party Libraries
from ghcr_retention_policy import (
    ASSOCIATED,
    INDEX_TYPES,
    OWNER,
    PACKAGES,
    REPOSITORY,
    descriptor,
    evaluate,
    inventory,
)
from ghcr_retention_registry import Registry, package_versions, pull_requests

LIMITS = {"pilot": 25, "routine": 100, "bulk": 2000}
VERIFY_WORKERS = 4
DELETE_INTERVAL = 2.0
RECOVERY_WAIT = 60


def parse_maximum(value):
    """Accept exact whole-number dispatch inputs without float rounding."""
    if not re.fullmatch(r"[0-9]{1,4}(?:\.0+)?", value):
        raise ValueError("Maximum must be a whole number")
    maximum = int(value.split(".", 1)[0])
    if not 1 <= maximum <= LIMITS["bulk"]:
        raise ValueError("Maximum must be between 1 and 2000")
    return maximum


class ApiError(RuntimeError):
    """Expose only allowlisted API failure diagnostics."""

    def __init__(self, method, result):
        """Extract numeric status and rate headers without logging raw output."""
        status = re.search(r"\bHTTP ([1-5][0-9]{2})\b", result.stderr)
        headers = {}
        for name in ("retry-after", "x-ratelimit-remaining", "x-ratelimit-reset"):
            match = re.search(
                rf"^{name}:\s*([0-9]+)\s*$",
                result.stdout,
                re.IGNORECASE | re.MULTILINE,
            )
            if match:
                headers[name] = int(match.group(1))
        self.status = int(status.group(1)) if status else None
        self.retry_after = headers.get("retry-after")
        self.rate_reset = headers.get("x-ratelimit-reset")
        self.remaining = headers.get("x-ratelimit-remaining")
        self.rate_limited = (
            self.status == 429
            or self.remaining == 0
            or self.retry_after is not None
            or "secondary rate limit" in result.stderr.lower()
            or "rate limit exceeded" in result.stderr.lower()
        )
        details = [f"exit {result.returncode}"]
        if self.status is not None:
            details.append(f"HTTP {self.status}")
        if self.rate_limited:
            details.append("rate limit indicated")
        details.extend(f"{name}={value}" for name, value in sorted(headers.items()))
        super().__init__(f"GitHub API {method} failed: " + "; ".join(details))


def command(*args):
    """Run the authenticated CLI without a shell or printing credentials."""
    executable = shutil.which("gh")
    if not executable:
        raise RuntimeError("GitHub CLI unavailable")
    method = args[1] if len(args) >= 2 and args[0] == "--method" else "GET"
    try:
        result = subprocess.run(  # nosec B603
            [executable, "api", "--hostname", "github.com", "--include", *args],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"GitHub API {method} timed out; outcome unknown") from None
    if result.returncode:
        raise ApiError(method, result)
    # gh --include prefixes the body with HTTP headers. Never log them.
    response = result.stdout.replace("\r\n", "\n")
    if not response.startswith("HTTP/") or "\n\n" not in response:
        raise RuntimeError(f"GitHub API {method}: missing response headers")
    return response.split("\n\n", 1)[1]


def guard():
    """Require a current trusted workflow and no uncoordinated active writer."""
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REPOSITORY") != f"{OWNER}/{REPOSITORY}"
        or os.environ.get("GITHUB_REF") != "refs/heads/develop"
        or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
    ):
        raise RuntimeError("Deletion requires trusted develop manual dispatch")
    prefix = f"/repos/{OWNER}/{REPOSITORY}"
    branch = json.loads(command("--method", "GET", prefix + "/branches/develop"))
    if branch["commit"]["sha"] != os.environ.get("GITHUB_SHA"):
        raise RuntimeError("Workflow checkout is no longer current")
    # Old publisher revisions may not participate in the shared group.
    # Rescan has packages: read, not write; it cannot publish registry objects.
    # It remains serialized with cleanup by workflow-level concurrency.
    for status in ("in_progress", "waiting"):
        endpoint = f"{prefix}/actions/workflows/build.yml/runs?status={status}"
        result = json.loads(command("--method", "GET", endpoint))
        if result["total_count"]:
            raise RuntimeError("Active or waiting build.yml; retry later")


def deletion_order(versions, manifests, refs, records):
    """Order actual references, not reciprocal policy-only protection edges."""
    eligible = {row["digest"] for row in records if row["status"] == "eligible"}
    incoming = {key: set() for key in versions}
    outgoing = {key: set() for key in versions}
    for key, doc in manifests.items():
        targets = []
        if doc["mediaType"] in INDEX_TYPES:
            targets.extend(descriptor(item) for item in doc["manifests"])
        else:
            for field in ("layers", "blobs"):
                targets.extend(descriptor(item) for item in doc.get(field, []))
            if "config" in doc:
                targets.append(descriptor(doc["config"]))
        if "subject" in doc:
            targets.append(descriptor(doc["subject"]))
        for tag in versions[key]["tags"]:
            match = ASSOCIATED.fullmatch(tag)
            if match:
                targets.append("sha256:" + match.group(1))
        for target in set(targets).intersection(versions):
            outgoing[key].add(target)
            incoming[target].add(key)
        for ref in refs[key]:
            outgoing[ref].add(key)
            incoming[key].add(ref)
    result = []
    # Oldest first among objects with no remaining incoming references.
    # A cyclic component or retained parent blocks the entire dependent chain.
    ready = {key for key in eligible if not incoming[key]}
    while ready:
        key = min(ready, key=lambda item: (versions[item]["updated_at"], item))
        ready.remove(key)
        result.append(key)
        for target in outgoing[key]:
            incoming[target].discard(key)
            if target in eligible and not incoming[target]:
                ready.add(target)
    return result


def snapshot(package, versions, registry):
    """Collect verified live manifests, tags and fresh referrer information."""
    tags = {tag for row in versions.values() for tag in row["tags"]}
    if registry.tags() != tags:
        raise ValueError(f"Registry inventory mismatch: {package}")
    manifests = {}
    refs = {}
    for count, key in enumerate(sorted(versions), 1):
        manifests[key] = registry.manifest(key)
        refs[key] = registry.referrers(key) or set()
        if count % 100 == 0:
            print(f"{package}: {count}/{len(versions)} manifests", flush=True)
    verify(package, versions, registry, full=False)
    return manifests, refs


def verify_rows(package, rows, full, worker):
    """Verify a disjoint slice using a private, uncached registry client."""
    registry = Registry(package)
    try:
        for count, (key, row) in enumerate(rows, 1):
            for tag in row["tags"]:
                registry.verify_tag(tag, key)
            if full:
                registry.manifest(key, live=True)
            if count % 100 == 0 or count == len(rows):
                print(
                    f"{package}: verification worker {worker}: "
                    f"{count}/{len(rows)} versions",
                    flush=True,
                )
    finally:
        registry.close()
    return len(rows)


def verify(package, expected, registry, full=True):
    """Verify live identities and tags with bounded parallel read-only checks."""
    started = time.monotonic()
    kind = "full live" if full else "tag"
    print(f"{package}: starting {kind} verification", flush=True)
    if package_versions(package) != expected:
        raise RuntimeError(f"Unexpected inventory change: {package}")
    tags = {tag for row in expected.values() for tag in row["tags"]}
    if registry.tags() != tags:
        raise RuntimeError(f"Unexpected registry tag change: {package}")

    # Each worker has its own TLS connection and pull token. No cache is
    # consulted for verification, and no mutation is submitted to this pool.
    # Wait for every future; any worker failure prevents further deletion.
    rows = sorted(expected.items())
    workers = min(VERIFY_WORKERS, max(1, len(rows)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(verify_rows, package, rows[i::workers], full, i + 1)
            for i in range(workers)
        ]
        if sum(future.result() for future in futures) != len(rows):
            raise RuntimeError(f"Incomplete live verification: {package}")

    # Recheck both views after all workers have completed.
    if registry.tags() != tags or package_versions(package) != expected:
        raise RuntimeError(f"Inventory changed during verification: {package}")
    elapsed = time.monotonic() - started
    print(
        f"{package}: {kind} verification passed for {len(rows)} versions "
        f"in {elapsed:.1f}s",
        flush=True,
    )


def verify_all(expected, registries, phase):
    """Complete a full live sweep of every package with phase-level logging."""
    started = time.monotonic()
    print(f"Starting {phase} verification", flush=True)
    for package, versions in expected.items():
        verify(package, versions, registries[package], full=True)
    print(
        f"{phase} verification passed in {time.monotonic() - started:.1f}s",
        flush=True,
    )


def journal(stream, event, **fields):
    """Durably record every attempted mutation and verification outcome."""
    entry = {"time": datetime.now(timezone.utc).isoformat(), "event": event}
    stream.write(json.dumps({**entry, **fields}, sort_keys=True) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def budget():
    """Stop before exhausting the authenticated REST API allowance."""
    result = json.loads(command("--method", "GET", "/rate_limit"))
    return result["resources"]["core"]["remaining"]


def delete_version(package, version_id):
    """Delete exactly one allowlisted package version; never retry a write."""
    if package not in PACKAGES or type(version_id) is not int or version_id <= 0:
        raise ValueError("Invalid deletion target")
    command(
        "--method",
        "DELETE",
        f"/users/{OWNER}/packages/container/{package}/versions/{version_id}",
    )


def recover(expected, registries, pending, deleted, stream, error):
    """Reconcile only the attempted identity and verify all expected survivors."""
    journal(stream, "interrupted", deleted=deleted, error=str(error))
    if isinstance(error, ApiError) and error.rate_limited:
        delay = max(RECOVERY_WAIT, error.retry_after or 0)
        if error.remaining == 0 and error.rate_reset is not None:
            delay = max(delay, error.rate_reset - int(time.time()) + 1)
        # Do not send more API requests before a known reset. If the required
        # delay exceeds the bounded recovery window, defer to a new audit.
        if delay > 600:
            journal(stream, "recovery-deferred", wait_seconds=delay, deleted=deleted)
            return
        print(f"Rate limit indicated; recovery reads after {delay}s", flush=True)
        time.sleep(delay)
    try:
        if pending is not None:
            package, key, row = pending
            live = package_versions(package)
            unchanged = expected[package]
            removed = {item: value for item, value in unchanged.items() if item != key}
            if live == removed:
                del unchanged[key]
                deleted += 1
                journal(
                    stream,
                    "reconciled-deleted",
                    package=package,
                    digest=key,
                    id=row["id"],
                )
            elif live == unchanged:
                journal(
                    stream,
                    "reconciled-present",
                    package=package,
                    digest=key,
                    id=row["id"],
                )
            else:
                raise RuntimeError("Unexpected inventory drift during reconciliation")
        verify_all(expected, registries, "interrupted-run")
        journal(stream, "recovery-verified", deleted=deleted)
        print(f"Recovery verification passed; confirmed deleted: {deleted}", flush=True)
    except Exception as exc:
        journal(stream, "recovery-blocked", deleted=deleted, error=str(exc))
        print(f"Recovery verification blocked: {exc}", flush=True)


def execute(settings, mode, maximum, stream, cache=None):
    """Audit fresh state, plan safely, delete bounded batches and verify."""
    if mode not in {*LIMITS, "dry-run"}:
        raise ValueError("Invalid cleanup mode")
    if type(maximum) is not int or not 1 <= maximum <= LIMITS.get(mode, 2000):
        raise ValueError("Invalid cleanup limit")
    apply = mode != "dry-run"
    if apply:
        guard()
    print(f"Starting fresh retention plan: {mode}, maximum {maximum}", flush=True)
    prs = pull_requests()
    initial = {package: package_versions(package) for package in PACKAGES}
    plans = {}
    evidence = {}
    deleted = 0
    pending = None
    mutation_started = False
    registries = {package: Registry(package, cache=cache) for package in PACKAGES}
    try:
        for package, versions in initial.items():
            manifests, refs = snapshot(package, versions, registries[package])
            records = evaluate(
                package,
                versions,
                manifests,
                refs,
                prs,
                settings,
                datetime.now(timezone.utc),
            )
            plan = deletion_order(versions, manifests, refs, records)
            print(f"{package}: {len(plan)} ordered deletion candidates", flush=True)
            plans[package] = plan
            evidence[package] = (manifests, refs)
            journal(
                stream,
                "plan",
                package=package,
                eligible=sum(row["status"] == "eligible" for row in records),
                ordered=[{"digest": key, "id": versions[key]["id"]} for key in plan],
            )
        # Recheck the whole inventory after collecting all three graphs.
        for package, versions in initial.items():
            if package_versions(package) != versions:
                raise RuntimeError(f"Inventory drift: {package}")
        if pull_requests() != prs:
            raise RuntimeError("PR state changed during planning")
        if not apply:
            journal(stream, "complete", deleted=0)
            return 0
        verify_all(initial, registries, "pre-deletion")
        for package, plan in plans.items():
            expected = initial[package]
            registry = registries[package]
            manifests, refs = evidence[package]
            while plan and deleted < maximum:
                batch = plan[: min(100, maximum - deleted)]
                guard()
                # Budget includes inventory pagination and final verification.
                remaining = budget()
                print(
                    f"{package}: batch of {len(batch)}; deleted {deleted}/{maximum}; "
                    f"REST budget {remaining}",
                    flush=True,
                )
                if remaining < 2 * len(batch) + 350:
                    journal(stream, "budget-stop", deleted=deleted)
                    verify_all(initial, registries, "budget-stop final")
                    return deleted
                if pull_requests() != prs:
                    raise RuntimeError("PR state changed before deletion")
                for name, versions in initial.items():
                    if package_versions(name) != versions:
                        raise RuntimeError(f"Inventory drift before deletion: {name}")
                verify(package, expected, registry, full=False)
                for key in batch:
                    row = expected[key]
                    # Validate exact ID, digest, timestamps and tags at the
                    # API immediately before the irreversible operation.
                    endpoint = (
                        f"/users/{OWNER}/packages/container/{package}/versions/"
                        f"{row['id']}"
                    )
                    live = json.loads(command("--method", "GET", endpoint))
                    if inventory([live]) != {key: row}:
                        raise RuntimeError("Deletion target changed")
                    registry.manifest(key, live=True)
                    journal(
                        stream, "attempt", package=package, digest=key, id=row["id"]
                    )
                    pending = (package, key, row)
                    mutation_started = True
                    delete_version(package, row["id"])
                    del expected[key]
                    deleted += 1
                    pending = None
                    journal(
                        stream, "deleted", package=package, digest=key, id=row["id"]
                    )
                    # Pace successful mutations; never automatically retry DELETE.
                    time.sleep(DELETE_INTERVAL)
                    print(
                        f"{package}: deleted {deleted}/{maximum} (ID {row['id']})",
                        flush=True,
                    )
                # The last authorized batch is followed immediately by a full
                # global sweep. Do not repeat its package verification twice.
                final_batch = deleted == maximum
                if final_batch:
                    verify_all(initial, registries, "final")
                else:
                    verify(package, expected, registry, full=True)
                # Re-evaluate the remaining graph. A removed subject may leave
                # a fallback attachment unresolved; never continue through it.
                for key in batch:
                    del manifests[key]
                    del refs[key]
                for children in refs.values():
                    children.difference_update(batch)
                records = evaluate(
                    package,
                    expected,
                    manifests,
                    refs,
                    prs,
                    settings,
                    datetime.now(timezone.utc),
                )
                plan = deletion_order(expected, manifests, refs, records)
                journal(stream, "verified", package=package, deleted=deleted)
                if final_batch:
                    journal(stream, "complete", deleted=deleted)
                    return deleted
        verify_all(initial, registries, "final")
        journal(stream, "complete", deleted=deleted)
        return deleted
    except Exception as exc:
        if mutation_started:
            recover(initial, registries, pending, deleted, stream, exc)
        raise
    finally:
        for registry in registries.values():
            registry.close()
