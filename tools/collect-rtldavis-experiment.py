"""Collect read-only receiver metadata and generate an experiment configuration."""

# Standard Python Libraries
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import subprocess  # nosec B404 - used for exception handling
import sys

# Third-Party Libraries
from rtldavis_experiment_archive import (
    archive_latest,
    evaluation_boundary,
    resolve_archive,
)
from rtldavis_experiment_config import timestamp, validate_experiment
from rtldavis_experiment_discovery import (
    inspect_receiver,
    verify_distinct,
    verify_unchanged,
)
from rtldavis_experiment_manifest import create_manifest, verify_manifest
from rtldavis_experiment_recovery import collect_logs, coverage, private_open
from rtldavis_experiment_snapshot import snapshot_archive
from rtldavis_experiment_source import (
    collect_source,
    receiver_settings,
    verify_receiver_settings,
)
from rtldavis_rf_comparison import capture_inventory


def discover(name, archive_override=None):
    """Read current container, source, configuration and archive metadata."""
    identity = inspect_receiver(name)
    root = identity["data_dir"]
    settings = receiver_settings(root)
    source = collect_source(root)
    archive = resolve_archive(root, archive_override)
    if receiver_settings(root) != settings:
        raise ValueError("Configuration changed during discovery")
    label = identity["image_labels"].get("io.github.rtldavis.version")
    if label and label.removeprefix("v") != source["installed_driver_version"]:
        raise ValueError("Installed driver version disagrees with image label")
    return {
        **identity,
        **settings,
        **source,
        "archive": str(archive),
        "archive_latest_epoch": archive_latest(archive, settings["interval_minutes"]),
        "archive_override": archive_override is not None,
    }


def receiver_config(info, log=None):
    """Translate observed metadata into the existing evaluator schema."""
    result = {
        "sdr_serial": info["sdr_serial"],
        "driver_revision": info["driver_revision"],
        "image_digest": info["image_id"],
        "archive": info["archive"],
        "data_dir": info["data_dir"],
    }
    if log is not None:
        path = Path(log).expanduser().resolve(strict=True)
        if not path.is_file():
            raise ValueError("Supplied log must be a regular file")
        result["log"] = str(path)
    return result


def build_configuration(args):
    """Generate a single parallel phase without shifting its start silently."""
    receivers = {
        role: discover(getattr(args, role), getattr(args, f"{role}_archive"))
        for role in ("baseline", "candidate")
    }
    baseline, candidate = receivers["baseline"], receivers["candidate"]
    verify_distinct(baseline, candidate)
    verify_receiver_settings(baseline, candidate)
    if Path(baseline["archive"]).samefile(candidate["archive"]):
        raise ValueError("Receivers must use different archive files")
    selected_start = args.start
    if selected_start == "auto":
        selected_start = max(
            (info["started_at"] for info in receivers.values()),
            key=timestamp,
        )
    start = timestamp(selected_start)
    for role, info in receivers.items():
        if start < timestamp(info["started_at"]):
            raise ValueError(
                f"Experiment start predates current {role} container startup"
            )
    interval = baseline["interval_minutes"]
    end = evaluation_boundary(
        selected_start,
        baseline["archive_latest_epoch"],
        candidate["archive_latest_epoch"],
        interval,
        args.end,
    )
    if args.end is not None and timestamp(end) < timestamp(args.end):
        # Preserve the requested end in provenance and report any capping.
        end_capped = True
    else:
        end_capped = False
    phase = {
        "id": args.phase_id,
        "start": selected_start,
        "end": end,
        "interval_minutes": interval,
        **{
            role: receiver_config(info, getattr(args, f"{role}_log"))
            for role, info in receivers.items()
        },
    }
    config = {
        "schema_version": 1,
        "experiment_id": args.experiment_id,
        "mode": "parallel",
        "thresholds": {},
        "phases": [phase],
    }
    if getattr(args, "indexed_gust", False):
        config["indexed_gust"] = True
        if getattr(args, "preserve_evidence", False):
            config["phases"][0]["candidate"].setdefault("log", "candidate.log")
    validate_experiment(config)
    verify_receivers(args, receivers)
    provenance = {
        "schema_version": 1,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "requested_start": args.start,
        "selected_start": selected_start,
        "requested_end": args.end,
        "selected_end": end,
        "requested_end_capped_or_aligned": end_capped,
        "receivers": receivers,
        "limitations": [
            "Image ID is used as image_digest; registry digests are separate.",
            "Driver revisions are image-label declarations.",
            "Installed file hashes do not attest loaded process code.",
            "Current configuration does not prove historical settings.",
            "Archives and supplied logs are live references, not snapshots.",
            "Supplied log coverage is not validated by this collector.",
        ],
    }
    return config, provenance


def verify_receivers(args, receivers):
    """Recheck observed provenance after potentially lengthy collection."""
    for role, before in receivers.items():
        after = discover(getattr(args, role), getattr(args, f"{role}_archive"))
        verify_unchanged(before, after)
        for key in (
            "archive",
            "configuration_sha256",
            "installed_module_sha256",
            "installed_driver_version",
        ):
            if before[key] != after[key]:
                raise ValueError(f"{role} changed during collection: {key}")


def preserve_evidence(args, config, provenance, output):
    """Freeze archive and log inputs and record capture inventory observations."""
    phase = config["phases"][0]
    start, end = phase["start"], phase["end"]
    interval = phase["interval_minutes"]
    receivers = provenance["receivers"]
    collection = {
        "schema_version": 1,
        "start": start,
        "end": end,
        "receivers": {},
    }
    # The archive window is fixed before backup; never extend it during collection.
    aligned_start = math.ceil(timestamp(start) / (interval * 60)) * (interval * 60)
    for role, info in receivers.items():
        archive_name = f"{role}.sdb"
        log_name = f"{role}.log"
        snapshot = snapshot_archive(info["archive"], output / archive_name, interval)
        if snapshot["archive_latest_epoch"] < timestamp(end):
            raise ValueError(f"{role} snapshot does not reach fixed end")
        snapshot["snapshot"] = archive_name
        logs = collect_logs(
            info["container_id"],
            start,
            end,
            output / log_name,
            historical=getattr(args, f"{role}_log"),
            **(
                {"delivery_grace": 60}
                if role == "candidate" and config.get("indexed_gust")
                else {}
            ),
        )
        logs["path"] = log_name
        # Evaluate collection coverage over the same aligned window as the evaluator.
        logs["aligned_window"] = coverage(
            output / log_name, aligned_start, timestamp(end), logs["target_percent"]
        )
        collection["receivers"][role] = {
            "archive": snapshot,
            "logs": logs,
            "capture_inventory": capture_inventory(
                info["data_dir"], aligned_start, timestamp(end)
            ),
        }
        phase[role]["archive"] = archive_name
        phase[role]["log"] = log_name
        # Retained inventory is saved separately; do not query live directories
        # when evaluating the portable package.
        phase[role].pop("data_dir", None)
    verify_receivers(args, receivers)
    validate_experiment(config)
    provenance["limitations"] = provenance["limitations"][:4] + [
        "Archive snapshots are independently consistent, not simultaneous.",
        "Historical logs are operator-supplied and not authenticated.",
        "Capture inventories are point-in-time observations in collection.json;",
        "the evaluator does not consume those inventories directly.",
        "Collection coverage is advisory and does not imply candidate acceptance.",
    ]
    collection["coverage_target_met"] = all(
        item["logs"]["aligned_window"]["target_met"]
        for item in collection["receivers"].values()
    )
    return collection


def main():
    """Write new metadata files without overwriting existing evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    for role in ("baseline", "candidate"):
        parser.add_argument(f"--{role}", required=True)
        parser.add_argument(f"--{role}-archive")
        parser.add_argument(f"--{role}-log")
    parser.add_argument("--experiment-id", required=True)
    parser.add_argument("--phase-id", default="parallel")
    parser.add_argument(
        "--start",
        default="auto",
        help="Explicit offset-bearing timestamp or auto (default)",
    )
    parser.add_argument("--end")
    parser.add_argument("--indexed-gust", action="store_true")
    parser.add_argument(
        "--preserve-evidence",
        action="store_true",
        help="Save consistent archive snapshots, collected logs and a manifest",
    )
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        config, provenance = build_configuration(args)
        output = args.output.expanduser().absolute()
        output.mkdir(mode=0o700)
        payloads = {
            "experiment.json": config,
            "provenance.json": provenance,
        }
        if args.preserve_evidence:
            payloads["collection.json"] = preserve_evidence(
                args, config, provenance, output
            )
        encoded = {
            name: json.dumps(value, indent=2, allow_nan=False) + "\n"
            for name, value in payloads.items()
        }
        for name, content in encoded.items():
            with private_open(output / name) as stream:
                stream.write(content)
        if args.preserve_evidence:
            create_manifest(output)
            if not verify_manifest(output)["valid"]:
                raise ValueError("Saved evidence manifest verification failed")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        SyntaxError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        print(f"Collection failed: {exc}", file=sys.stderr)
        return 1
    print(f"Experiment configuration: {output / 'experiment.json'}")
    print(f"Observed provenance: {output / 'provenance.json'}")
    print(f"Selected start: {provenance['selected_start']}")
    print(f"Selected end: {provenance['selected_end']}")
    if args.preserve_evidence:
        print(f"Evidence manifest: {output / 'manifest.json'}")
        print("Manifest verification: PASS")
        print(
            "RF collection target met:",
            payloads["collection.json"]["coverage_target_met"],
        )
        if not payloads["collection.json"]["coverage_target_met"]:
            print("WARNING: incomplete or anomalous RF evidence")
    else:
        print("Metadata only; no archive snapshots or log collection performed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
