"""Conservative, read-only GHCR retention policy and dependency graph."""

# Standard Python Libraries
from collections import deque
from datetime import datetime, timedelta, timezone
import re

OWNER = "cdavis289"
REPOSITORY = "weewx-docker"
PACKAGES = ("weewx", "weewx-rtldavis", "weewx-rtldavis-test")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
ASSOCIATED = re.compile(r"sha256-([0-9a-f]{64})(?:[.-][\w.-]+)?")
KNOWN_ASSOCIATED = re.compile(r"sha256-[0-9a-f]{64}(?:\.(?:sig|att|sbom))?")
PR_TAG = re.compile(r"pr-([1-9][0-9]*)")
SHA_TAG = re.compile(r"sha-[0-9a-f]{7,64}")
VERSION = re.compile(r"v?\d+(?:\.\d+){0,2}(?:[-+][\w.-]+)?")
ROLLING = {"latest", "develop", "edge", "release"}
INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
MANIFEST_TYPES = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.artifact.manifest.v1+json",
}
MEDIA_TYPES = INDEX_TYPES | MANIFEST_TYPES
LIMITS = {
    "closed_pr_retention_days": 14,
    "development_retention_days": 30,
    "orphan_retention_days": 30,
    "minimum_recent_development_builds": 5,
}


def digest(value):
    """Reject malformed or unsupported registry digests."""
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError("Expected a full SHA-256 digest")
    return value


def timestamp(value):
    """Require an offset-aware registry or pull request timestamp."""
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamp is missing a timezone")
    return result.astimezone(timezone.utc)


def config(value):
    """Validate policy settings and disallow unsafe short retention periods."""
    if set(value) != {*LIMITS, "protected_digests"}:
        raise ValueError("Unexpected retention configuration keys")
    for key, minimum in LIMITS.items():
        if type(value[key]) is not int or value[key] < minimum:
            raise ValueError(f"{key} must be at least {minimum}")
    pins = value["protected_digests"]
    if not isinstance(pins, dict) or set(pins) != set(PACKAGES):
        raise ValueError("Protected digests must cover the known packages")
    for entries in pins.values():
        if not isinstance(entries, dict):
            raise ValueError("Expected digest-to-reason mapping")
        for key, reason in entries.items():
            digest(key)
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Protected digest needs a reason")
    return value


def inventory(rows):
    """Normalize a complete package inventory, rejecting ambiguous identities."""
    versions = {}
    identifiers = set()
    tags = set()
    for row in rows:
        key = digest(row["name"])
        version_id = row["id"]
        labels = row["metadata"]["container"]["tags"]
        if (
            type(version_id) is not int
            or version_id <= 0
            or key in versions
            or version_id in identifiers
            or not isinstance(labels, list)
            or any(not isinstance(tag, str) or not tag for tag in labels)
            or len(set(labels)) != len(labels)
            or tags.intersection(labels)
        ):
            raise ValueError("Duplicate or invalid package version identity")
        created = timestamp(row["created_at"])
        updated = timestamp(row["updated_at"])
        if updated < created:
            raise ValueError("Package update precedes creation")
        versions[key] = {
            "id": version_id,
            "tags": sorted(labels),
            "created_at": created.isoformat(),
            "updated_at": updated.isoformat(),
        }
        identifiers.add(version_id)
        tags.update(labels)
    if not versions:
        raise ValueError("Unexpected empty package inventory")
    return versions


def descriptor(value):
    """Read the digest from a registry descriptor."""
    if not isinstance(value, dict):
        raise ValueError("Invalid registry descriptor")
    return digest(value.get("digest"))


def graph(versions, manifests, referrers):
    """Build retention edges from indexes, subjects, tags and referrers."""
    if set(versions) != set(manifests) or set(versions) != set(referrers):
        raise ValueError("Incomplete manifest or referrer inventory")
    edges = {key: set() for key in versions}
    unresolved = {}

    def link(parent, child, reciprocal=False):
        if parent not in edges or child not in edges:
            raise ValueError(f"Missing manifest dependency: {parent} -> {child}")
        edges[parent].add(child)
        if reciprocal:
            edges[child].add(parent)

    for key, manifest in manifests.items():
        kind = manifest.get("mediaType")
        if kind not in MEDIA_TYPES:
            raise ValueError(f"Unsupported manifest media type: {kind}")
        if kind in INDEX_TYPES:
            if not isinstance(manifest.get("manifests"), list):
                raise ValueError("Index lacks manifest descriptors")
            for child in manifest["manifests"]:
                link(key, descriptor(child))
        elif kind == "application/vnd.oci.artifact.manifest.v1+json":
            if not isinstance(manifest.get("blobs"), list):
                raise ValueError("Artifact lacks blob descriptors")
            for item in manifest["blobs"]:
                child = descriptor(item)
                if child in versions:
                    link(key, child)
        else:
            child = descriptor(manifest.get("config"))
            if child in versions:
                link(key, child)
            if not isinstance(manifest.get("layers"), list):
                raise ValueError("Image lacks layer descriptors")
            for item in manifest["layers"]:
                child = descriptor(item)
                if child in versions:
                    link(key, child)
        if "subject" in manifest:
            link(key, descriptor(manifest["subject"]), reciprocal=True)
        for child in referrers[key]:
            link(key, digest(child), reciprocal=True)
        for tag in versions[key]["tags"]:
            match = ASSOCIATED.fullmatch(tag)
            if match:
                subject = "sha256:" + match.group(1)
                if subject in versions:
                    link(key, subject, reciprocal=True)
                else:
                    # A historical attachment may outlive its subject.
                    # Retain it and all its dependencies for manual review.
                    unresolved[key] = "digest-associated tag has no known subject"
    return edges, unresolved


def tag_reasons(tag, prs, settings, now, age):
    """Return retention reasons for one tag; an empty list means expired."""
    if tag in ROLLING or VERSION.fullmatch(tag):
        return [f"protected release or rolling tag: {tag}"]
    match = PR_TAG.fullmatch(tag)
    if match:
        pr = prs.get(int(match.group(1)))
        if pr is None or pr["state"] != "closed" or not pr.get("closed_at"):
            return [f"active or unresolved pull request: {tag}"]
        closed = timestamp(pr["closed_at"])
        minimum = timedelta(days=settings["closed_pr_retention_days"])
        if now - closed < minimum or age < minimum:
            return [f"recently closed or updated pull request: {tag}"]
        return []
    if SHA_TAG.fullmatch(tag):
        if age < timedelta(days=settings["development_retention_days"]):
            return [f"recent development commit: {tag}"]
        return []
    if KNOWN_ASSOCIATED.fullmatch(tag):
        if age < timedelta(days=settings["orphan_retention_days"]):
            return [f"recent digest-associated object: {tag}"]
        return []
    return [f"unclassified tag: {tag}"]


def evaluate(package, versions, manifests, referrers, prs, settings, now):
    """Classify every object and protect dependencies of every retained root."""
    edges, unresolved = graph(versions, manifests, referrers)
    roots = {}
    pins = settings["protected_digests"][package]
    if not set(pins).issubset(versions):
        raise ValueError(f"Missing protected digest in {package}")
    development = []
    for key, row in versions.items():
        tags = row["tags"]
        age = now - timestamp(row["updated_at"])
        reasons = []
        if key in pins:
            reasons.append(f"explicit pin: {pins[key]}")
        if not tags and age < timedelta(days=settings["orphan_retention_days"]):
            reasons.append("recently created or updated untagged object")
        for tag in tags:
            reasons.extend(tag_reasons(tag, prs, settings, now, age))
        if any(SHA_TAG.fullmatch(tag) for tag in tags) and not any(
            tag in {"latest", "release"} or VERSION.fullmatch(tag) for tag in tags
        ):
            development.append(key)
        if key in unresolved:
            reasons.append(unresolved[key])
        if reasons:
            roots[key] = reasons

    # Retain the latest N development-tagged indexes/images independently
    # of the age cutoff, including their dependency graph.
    development.sort(
        key=lambda key: (timestamp(versions[key]["updated_at"]), key), reverse=True
    )
    for key in development[: settings["minimum_recent_development_builds"]]:
        roots.setdefault(key, []).append("minimum recent development builds")

    queue = deque(sorted(roots))
    while queue:
        parent = queue.popleft()
        for child in sorted(edges[parent]):
            if child not in roots:
                roots[child] = [f"dependency of retained {parent}"]
                queue.append(child)
    records = []
    for key, row in sorted(versions.items()):
        if key in unresolved:
            status = "unresolved"
        elif key in roots:
            status = "protected"
        else:
            status = "eligible"
        records.append(
            {
                **row,
                "digest": key,
                "status": status,
                "reasons": roots.get(
                    key, ["expired and unreferenced by retained roots"]
                ),
                "dependencies": sorted(edges[key]),
            }
        )
    return records
