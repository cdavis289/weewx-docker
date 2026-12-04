"""Collect allowlisted RTL-Davis container provenance without changing runtime."""

# Standard Python Libraries
import json
from pathlib import Path
import re
import shutil
import subprocess  # nosec B404 - required for Docker inspection

LABELS = (
    "io.github.rtldavis.repository",
    "io.github.rtldavis.release",
    "io.github.rtldavis.version",
    "io.github.rtldavis.revision",
    "io.github.rtldavis.image.variant",
    "org.opencontainers.image.revision",
    "org.opencontainers.image.version",
)


def docker_json(*args):
    """Read Docker JSON output without exposing raw inspection data."""
    docker = shutil.which("docker")
    if docker is None:
        raise ValueError("Docker executable not found")

    # Only fixed inspection commands and validated identifiers are accepted.
    if len(args) != 3 or args[:2] not in (
        ("container", "inspect"),
        ("image", "inspect"),
    ):
        raise ValueError("Unsupported Docker inspection command")

    if not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]*|sha256:[0-9a-f]{64}",
        args[2],
    ):
        raise ValueError("Invalid Docker inspection identifier")

    result = subprocess.run(  # nosec B603
        [str(Path(docker).resolve(strict=True)), *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def inspect_receiver(name):
    """Resolve a running receiver to its immutable container and image IDs."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("Invalid container name or ID")

    containers = docker_json("container", "inspect", name)
    if not isinstance(containers, list) or len(containers) != 1:
        raise ValueError("Expected exactly one container")
    container = containers[0]
    state = container["State"]
    if not state["Running"] or state.get("Restarting") or state.get("Paused"):
        raise ValueError(f"Receiver is not running normally: {name}")

    container_id = container["Id"]
    image_id = container["Image"]
    if not re.fullmatch(r"[0-9a-f]{64}", container_id):
        raise ValueError("Invalid immutable container ID")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ValueError("Invalid immutable image ID")

    images = docker_json("image", "inspect", image_id)
    if not isinstance(images, list) or len(images) != 1:
        raise ValueError("Expected exactly one image")
    image = images[0]
    if image["Id"] != image_id:
        raise ValueError("Image identity changed during discovery")

    labels = image["Config"].get("Labels") or {}
    approved_labels = {key: labels[key] for key in LABELS if key in labels}
    revision = approved_labels.get("io.github.rtldavis.revision", "")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError(f"Missing or invalid driver revision: {name}")

    mounts = [mount for mount in container["Mounts"] if mount["Destination"] == "/data"]
    if len(mounts) != 1 or mounts[0]["Type"] != "bind":
        raise ValueError(f"Expected one host bind mount at /data: {name}")
    mount = mounts[0]
    data_dir = Path(mount["Source"]).resolve(strict=True)
    if not data_dir.is_dir():
        raise ValueError(f"Invalid host data directory: {name}")

    return {
        "container_name": container["Name"].lstrip("/"),
        "container_id": container_id,
        "configured_image": container["Config"]["Image"],
        "image_id": image_id,
        "repo_digests": image.get("RepoDigests") or [],
        "image_labels": approved_labels,
        "driver_revision": revision,
        "started_at": state["StartedAt"],
        "restart_count": container["RestartCount"],
        "data_dir": str(data_dir),
        "logging_driver": container["HostConfig"]["LogConfig"]["Type"],
    }


def verify_unchanged(before, after):
    """Reject changed identities or runtime state during collection."""
    for key in (
        "container_id",
        "image_id",
        "driver_revision",
        "started_at",
        "restart_count",
        "data_dir",
    ):
        if before[key] != after[key]:
            raise ValueError(f"Receiver changed during collection: {key}")


def verify_distinct(baseline, candidate):
    """Reject shared containers or persistent data directories."""
    if baseline["container_id"] == candidate["container_id"]:
        raise ValueError("Receivers must use different containers")
    if Path(baseline["data_dir"]).samefile(candidate["data_dir"]):
        raise ValueError("Receivers must use different data directories")
