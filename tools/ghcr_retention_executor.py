"""Plan and execute bounded GHCR cleanup from fresh registry evidence."""

# Standard Python Libraries
from datetime import datetime, timezone
import json
import os
import re
import shutil
import subprocess  # nosec B404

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


def parse_maximum(value):
    """Accept exact whole-number dispatch inputs without float rounding."""
    if not re.fullmatch(r"[0-9]{1,4}(?:\.0+)?", value):
        raise ValueError("Maximum must be a whole number")
    maximum = int(value.split(".", 1)[0])
    if not 1 <= maximum <= LIMITS["bulk"]:
        raise ValueError("Maximum must be between 1 and 2000")
    return maximum


def command(*args):
    """Run the authenticated CLI without a shell or printing credentials."""
    executable = shutil.which("gh")
    if not executable:
        raise RuntimeError("GitHub CLI unavailable")
    result = subprocess.run(  # nosec B603
        [executable, "api", "--hostname", "github.com", *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"GitHub API operation failed: exit {result.returncode}")
    return result.stdout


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
    # Old workflow revisions do not participate in the new concurrency group.
    # Queued runs may start only after this workflow releases the shared group.
    for status in ("in_progress", "waiting"):
        for workflow in ("build.yml", "_rescan.yml"):
            endpoint = f"{prefix}/actions/workflows/{workflow}/runs?status={status}"
            result = json.loads(command("--method", "GET", endpoint))
            if result["total_count"]:
                raise RuntimeError(f"Active or waiting {workflow}; retry later")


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


def verify(package, expected, registry, full=True):
    """Check every remaining identity and live tag, and optionally manifests."""
    if package_versions(package) != expected:
        raise RuntimeError(f"Unexpected inventory change: {package}")
    tags = {tag for row in expected.values() for tag in row["tags"]}
    if registry.tags() != tags:
        raise RuntimeError(f"Unexpected registry tag change: {package}")
    for key, row in expected.items():
        for tag in row["tags"]:
            registry.verify_tag(tag, key)
        if full:
            # Force a live request even if immutable bytes are cached.
            registry.manifest(key, live=True)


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


def execute(settings, mode, maximum, stream, cache=None):
    """Audit fresh state, plan safely, delete bounded batches and verify."""
    if mode not in {*LIMITS, "dry-run"}:
        raise ValueError("Invalid cleanup mode")
    if type(maximum) is not int or not 1 <= maximum <= LIMITS.get(mode, 2000):
        raise ValueError("Invalid cleanup limit")
    apply = mode != "dry-run"
    if apply:
        guard()
    prs = pull_requests()
    initial = {package: package_versions(package) for package in PACKAGES}
    plans = {}
    evidence = {}
    deleted = 0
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
        for package, versions in initial.items():
            verify(package, versions, registries[package], full=True)
        for package, plan in plans.items():
            expected = initial[package]
            registry = registries[package]
            manifests, refs = evidence[package]
            while plan and deleted < maximum:
                batch = plan[: min(100, maximum - deleted)]
                guard()
                # Budget includes inventory pagination and final verification.
                if budget() < 2 * len(batch) + 250:
                    journal(stream, "budget-stop", deleted=deleted)
                    for name, versions in initial.items():
                        verify(name, versions, registries[name], full=True)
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
                    delete_version(package, row["id"])
                    journal(
                        stream, "deleted", package=package, digest=key, id=row["id"]
                    )
                    del expected[key]
                    deleted += 1
                # Fail closed on unexpected cascading deletions or tag changes.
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
        for package, versions in initial.items():
            verify(package, versions, registries[package], full=True)
        journal(stream, "complete", deleted=deleted)
        return deleted
    finally:
        for registry in registries.values():
            registry.close()
