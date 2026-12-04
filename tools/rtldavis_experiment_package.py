"""Evaluate preserved experiment evidence without consulting live receiver files."""

# Standard Python Libraries
import hashlib
import json
from pathlib import Path
import runpy

# Third-Party Libraries
from rtldavis_experiment_config import validate_experiment
from rtldavis_experiment_manifest import verify_manifest
from rtldavis_experiment_snapshot import sha256_file

REQUIRED_FILES = {
    "experiment.json",
    "provenance.json",
    "collection.json",
    "baseline.sdb",
    "candidate.sdb",
    "baseline.log",
    "candidate.log",
}


def evaluate_package(directory):
    """Verify a single collected phase before and after offline evaluation."""
    root = Path(directory).resolve(strict=True)
    manifest = root / "manifest.json"
    before = verify_manifest(root)
    if not before["valid"]:
        raise ValueError(f"Evidence integrity check failed: {before}")
    manifest_hash = sha256_file(manifest)
    if any(not (root / name).is_file() for name in REQUIRED_FILES):
        raise ValueError("Incomplete preserved experiment package")
    runner = runpy.run_path(
        str(Path(__file__).with_name("evaluate-rtldavis-experiment.py"))
    )

    def load(name):
        return json.loads(
            (root / name).read_bytes(),
            object_pairs_hook=runner["unique_object"],
            parse_constant=runner["reject_constant"],
        )

    config = load("experiment.json")
    validate_experiment(config)
    if config["mode"] != "parallel" or len(config["phases"]) != 1:
        raise ValueError("Expected a single preserved parallel phase")
    phase = config["phases"][0]
    for role in ("baseline", "candidate"):
        receiver = phase[role]
        if (
            receiver["archive"] != f"{role}.sdb"
            or receiver.get("log") != f"{role}.log"
            or "data_dir" in receiver
        ):
            raise ValueError("Package configuration must reference saved evidence only")
    collection = load("collection.json")
    provenance = load("provenance.json")
    if (
        collection["schema_version"] != 1
        or provenance["schema_version"] != 1
        or collection["start"] != phase["start"]
        or collection["end"] != phase["end"]
        or provenance["selected_start"] != phase["start"]
        or provenance["selected_end"] != phase["end"]
    ):
        raise ValueError("Preserved evidence boundaries or schema disagree")
    for role in ("baseline", "candidate"):
        observed = provenance["receivers"][role]
        receiver = phase[role]
        for declared, key in (
            ("sdr_serial", "sdr_serial"),
            ("driver_revision", "driver_revision"),
            ("image_digest", "image_id"),
        ):
            if receiver[declared] != observed[key]:
                raise ValueError(f"Preserved {role} identity disagrees: {declared}")
    config_hash = hashlib.sha256((root / "experiment.json").read_bytes()).hexdigest()
    result = runner["run_experiment"](config, root)
    result["configuration_sha256"] = config_hash
    result["provenance"] = (
        "Observed collection metadata and verified file integrity; "
        "not runtime attestation or authenticated historical evidence."
    )
    result["preserved_evidence"] = {
        "manifest_sha256": manifest_hash,
        "verified_files": before["expected_files"],
        "collection_coverage_target_met": collection["coverage_target_met"],
        "capture_inventories": {
            role: collection["receivers"][role]["capture_inventory"]
            for role in ("baseline", "candidate")
        },
        "capture_inventory_note": "Retained inventory observations, not capture contents or acceptance rules.",
    }
    after = verify_manifest(root)
    if not after["valid"] or sha256_file(manifest) != manifest_hash:
        raise ValueError("Evidence changed during evaluation")
    return result
