"""Validate versioned RTL-Davis experiment configurations."""

# Standard Python Libraries
from datetime import datetime
import math
import re

DEFAULT_THRESHOLDS = {
    "min_matched_intervals": 288,
    "min_archive_coverage_percent": 99.0,
    "min_candidate_rx_percent": 99.0,
    "max_rx_regression_pp": 0.5,
    "min_rf_coverage_percent": 95.0,
    "max_sync_losses": 0,
    "max_usb_errors": 0,
    "max_capture_write_failures": 0,
    "max_dropped_captures": 0,
    "min_timing_candidates": 0,
    "min_unique_iss_reports": 100,
    "min_aligned_receiver_peak_mph": 25.0,
    "min_calibration_mae_improvement_percent": 0.0,
}
COUNT_THRESHOLDS = {
    "min_matched_intervals",
    "max_sync_losses",
    "max_usb_errors",
    "max_capture_write_failures",
    "max_dropped_captures",
    "min_unique_iss_reports",
    "min_timing_candidates",
}
PERCENT_THRESHOLDS = {
    "min_archive_coverage_percent",
    "min_candidate_rx_percent",
    "max_rx_regression_pp",
    "min_rf_coverage_percent",
    "min_calibration_mae_improvement_percent",
}
DRIVER_ROLES = ("baseline", "candidate")


def object_keys(value, required, optional=()):
    """Reject unknown or missing configuration keys."""
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    missing = set(required) - value.keys()
    unknown = value.keys() - set(required) - set(optional)
    if missing or unknown:
        raise ValueError(
            f"Missing keys: {sorted(missing)}; unknown keys: {sorted(unknown)}"
        )


def nonempty(value, label):
    """Require a nonempty string."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a nonempty string")
    return value


def timestamp(value):
    """Parse an explicit-offset ISO timestamp."""
    parsed = datetime.fromisoformat(nonempty(value, "timestamp").replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("Experiment timestamps require explicit UTC offsets")
    return parsed.timestamp()


def thresholds(overrides):
    """Apply explicit overrides to the advisory policy defaults."""
    object_keys(overrides, (), DEFAULT_THRESHOLDS)
    result = {**DEFAULT_THRESHOLDS, **overrides}
    for name, value in result.items():
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"Invalid threshold: {name}")
        if name in COUNT_THRESHOLDS and type(value) is not int:
            raise ValueError(f"{name} must be an integer")
        if name in PERCENT_THRESHOLDS and value > 100:
            raise ValueError(f"{name} must not exceed 100")
    if not result["min_matched_intervals"] or not result["min_unique_iss_reports"]:
        raise ValueError("Minimum observation counts must be positive")
    return result


def validate_receiver(receiver):
    """Require declared immutable source and image identities."""
    object_keys(
        receiver,
        ("sdr_serial", "driver_revision", "image_digest", "archive"),
        ("log", "data_dir"),
    )
    for key, value in receiver.items():
        nonempty(value, key)
    if not re.fullmatch(r"[0-9a-f]{40}", receiver["driver_revision"]):
        raise ValueError("Driver revision must be a full Git commit SHA")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", receiver["image_digest"]):
        raise ValueError("Image digest must be a full SHA-256 digest")


def validate_experiment(config):
    """Validate experiment identity, non-overlapping phases and assignments.

    Metadata is operator-declared, not an attestation of runtime provenance.
    Crossover phases exchange SDRs while holding each role's software fixed.
    """
    object_keys(
        config,
        ("schema_version", "experiment_id", "mode", "phases"),
        ("thresholds", "indexed_gust"),
    )
    if type(config["schema_version"]) is not int or config["schema_version"] != 1:
        raise ValueError("Unsupported experiment schema version")
    nonempty(config["experiment_id"], "experiment_id")
    if config["mode"] not in ("parallel", "crossover"):
        raise ValueError("Experiment mode must be parallel or crossover")
    if type(config.get("indexed_gust", False)) is not bool:
        raise ValueError("indexed_gust must be boolean")
    policy = thresholds(config.get("thresholds", {}))
    phases = config["phases"]
    if not isinstance(phases, list) or not phases:
        raise ValueError("At least one experiment phase is required")
    if config["mode"] == "crossover" and len(phases) != 2:
        raise ValueError("A crossover requires exactly two phases")
    names = set()
    previous_end = None
    first = None
    for phase in phases:
        object_keys(
            phase,
            ("id", "start", "end", "interval_minutes", "baseline", "candidate"),
        )
        name = nonempty(phase["id"], "phase id")
        if name in names:
            raise ValueError("Duplicate phase id")
        names.add(name)
        start, end = timestamp(phase["start"]), timestamp(phase["end"])
        interval = phase["interval_minutes"]
        if type(interval) is not int or interval <= 0:
            raise ValueError("Archive interval must be a positive integer")
        step = interval * 60
        if math.floor(end / step) <= math.ceil(start / step):
            raise ValueError("Phase has no complete archive intervals")
        if previous_end is not None and start < previous_end:
            raise ValueError("Phases must be ordered and non-overlapping")
        previous_end = end
        for role in DRIVER_ROLES:
            validate_receiver(phase[role])
        if config.get("indexed_gust") and not phase["candidate"].get("log"):
            raise ValueError("Indexed evaluation requires candidate log evidence")
        if phase["baseline"]["sdr_serial"] == phase["candidate"]["sdr_serial"]:
            raise ValueError("Receivers must use different SDR serial numbers")
        if phase["baseline"]["archive"] == phase["candidate"]["archive"]:
            raise ValueError("Receivers must use different archives")
        if first is None:
            first = phase
        elif config["mode"] == "crossover":
            if interval != first["interval_minutes"]:
                raise ValueError("Crossover archive intervals must match")
            for role, other in (("baseline", "candidate"), ("candidate", "baseline")):
                if phase[role]["sdr_serial"] != first[other]["sdr_serial"]:
                    raise ValueError("Crossover phases must exchange SDR assignments")
                for key in ("driver_revision", "image_digest"):
                    if phase[role][key] != first[role][key]:
                        raise ValueError(
                            "Crossover software identities must remain fixed"
                        )
    return policy
