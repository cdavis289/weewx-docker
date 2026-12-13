"""Audit triggered wind sample captures without claiming physical gust accuracy."""

# Standard Python Libraries
from collections import Counter, defaultdict
import math

# Third-Party Libraries
from rtldavis_type9_analysis import CLASSES, expected_class, number, rounding_compatible


def sequence_quality(rows):
    """Count duplicate and missing sequence identifiers in a retained timeline."""
    ids = [row["sequence"] for row in rows]
    return {
        "duplicates": len(ids) - len(set(ids)),
        "internal_gaps": sum(
            max(0, right - left - 1)
            for left, right in zip(sorted(set(ids)), sorted(set(ids))[1:])
        ),
    }


def quantization(receiver, iss):
    """Compare alternative whole-mph hypotheses, not established ISS behavior."""
    return {
        "nearest_half_up": rounding_compatible(receiver, iss),
        "ceiling": math.isclose(math.ceil(receiver), iss, rel_tol=0, abs_tol=1e-9),
        "floor": math.isclose(math.floor(receiver), iss, rel_tol=0, abs_tol=1e-9),
    }


def analyze_capture(capture):
    """Reconstruct the target archive and correlate captured RF decisions."""
    if capture["schema_version"] != 2:
        raise ValueError("Expected wind sample capture schema version 2")
    target = capture["trigger"]
    end = target["archive_end"]
    interval = target["interval_seconds"]
    receiver = target["receiver_mph"]
    iss = target["eligible_iss_mph"]
    if (
        not all(number(v) for v in (end, interval, receiver, iss))
        or not 0 < interval <= 3600
        or iss <= receiver
    ):
        raise ValueError("Invalid uplift archive")
    start = end - interval
    transmitter = capture["wind_transmitter"]
    if type(transmitter) is not int or not 0 <= transmitter <= 7:
        raise ValueError("Invalid wind transmitter")
    frames = capture["pre"] + capture["post"]
    slots = capture["rf_slots"]
    for row in frames + slots:
        if (
            type(row["sequence"]) is not int
            or row["sequence"] < 1
            or not number(row["monotonic"])
        ):
            raise ValueError("Invalid timeline record")
    for row in frames:
        if not number(row["timestamp_utc"]):
            raise ValueError("Invalid frame timestamp")
        if row["sample_disposition"] == "accepted" and not number(row["wind_speed_mph"]):
            raise ValueError("Invalid accepted wind sample")
    for row in slots:
        if row["outcome"] not in (
            "accepted",
            "missed",
            "timing_rejected",
            "synchronization_reset",
        ):
            raise ValueError("Unknown RF slot outcome")
        expected = row.get("expected_visit_monotonic")
        if expected is not None and not number(expected):
            raise ValueError("Invalid predicted visit")
    quality = {
        "frames": sequence_quality(frames),
        "rf_slots": sequence_quality(slots),
        "pre_full_span": capture["pre_full_span"],
        "post_truncated": capture["post_truncated"],
        "completion_reason": capture["completion_reason"],
        "history_evictions": capture["history_evictions"],
        "rf_evictions_at_trigger": capture["rf_slot_evictions_at_trigger"],
        "rf_evictions_at_completion": capture["rf_slot_evictions_at_completion"],
    }
    archive = [row for row in frames if start < row["timestamp_utc"] <= end]
    samples = [row for row in archive if row["sample_disposition"] == "accepted"]
    samples.sort(key=lambda row: row["timestamp_utc"])
    peak = max((row["wind_speed_mph"] for row in samples), default=None)
    stamps = [start] + [row["timestamp_utc"] for row in samples] + [end]
    gaps = [
        {"lower_utc": left, "upper_utc": right, "seconds": right - left}
        for left, right in zip(stamps, stamps[1:])
        if right - left > 4
    ]
    max_gap = max(right - left for left, right in zip(stamps, stamps[1:]))
    # The same projected reception timestamp is used by the driver shadow.
    # Do not replace it with log delivery time or an inferred packet period.
    by_key = defaultdict(list)
    for row in frames:
        by_key[(row["transmitter"], row["monotonic"])].append(row)
    offsets = [row["timestamp_utc"] - row["monotonic"] for row in frames]
    offset = offsets[-1] if offsets else None
    clock_span = max(offsets) - min(offsets) if offsets else None
    clock_usable = clock_span is not None and clock_span <= 1
    rf = []
    unmatched = []
    for row in slots:
        if (
            row["transmitter"] != transmitter
            and row["outcome"] != "synchronization_reset"
        ):
            continue
        matches = by_key[(row["transmitter"], row["monotonic"])]
        basis = (
            row.get("expected_visit_monotonic")
            if row["outcome"] == "missed"
            else row["monotonic"]
        )
        if basis is None:
            continue
        utc = (
            matches[0]["timestamp_utc"]
            if row["outcome"] == "accepted" and len(matches) == 1
            else basis + offset if clock_usable else None
        )
        item = {
            **row,
            "estimated_utc": utc,
            "decoded_matches": len(matches),
            "sample_disposition": (
                matches[0]["sample_disposition"] if len(matches) == 1 else None
            ),
        }
        if utc is not None and start < utc <= end:
            rf.append(item)
            if row["outcome"] == "accepted" and len(matches) != 1:
                unmatched.append(item)
    reports = capture["reports"]
    classes = Counter()
    window_errors = 0
    windows = []
    for row in reports:
        label, lower, upper = expected_class(row, interval)
        classes[label] += 1
        if (
            row["archive_end"] != end
            or row["interval_seconds"] != interval
            or not start < row["timestamp_utc"] <= end
            or (label, lower, upper)
            != (
                row["classification"],
                row["occurrence_lower_utc"],
                row["occurrence_upper_utc"],
            )
        ):
            window_errors += 1
        if label != "eligible" or row["gust_mph"] != iss:
            continue
        windows.append(
            {
                "report_timestamp_utc": row["timestamp_utc"],
                "lower_utc": lower,
                "upper_utc": upper,
                "sample_count": sum(
                    lower < sample["timestamp_utc"] <= upper for sample in samples
                ),
                "overlapping_sample_gaps": [
                    gap
                    for gap in gaps
                    if gap["lower_utc"] < upper and gap["upper_utc"] > lower
                ],
                "missed_slots": [
                    event
                    for event in rf
                    if event["outcome"] == "missed"
                    and lower < event["estimated_utc"] <= upper
                ],
            }
        )
    eligible_max = max(
        (row["gust_mph"] for row in reports if row["classification"] == "eligible"),
        default=None,
    )
    checks = {
        "sample_count_matches": len(samples) == target["samples"],
        "receiver_max_matches": peak == receiver,
        "maximum_gap_matches": math.isclose(
            max_gap, target["max_gap_seconds"], rel_tol=0, abs_tol=1e-6
        ),
        "report_counts_match": all(classes[key] == target[key] for key in CLASSES),
        "report_windows_match": window_errors == 0,
        "eligible_max_matches": eligible_max == iss,
        "indexed_max_matches": target["indexed_mph"] == max(receiver, iss),
    }
    warnings = []
    if not quality["pre_full_span"] or quality["post_truncated"]:
        warnings.append("Incomplete frame history")
    if quality["completion_reason"] != "post_window_complete":
        warnings.append("Capture ended before normal post-window completion")
    if any(quality["frames"].values()) or any(quality["rf_slots"].values()):
        warnings.append("Sequence discontinuity or duplicate")
    if quality["rf_evictions_at_completion"] > quality["rf_evictions_at_trigger"]:
        warnings.append("RF timeline evicted records during capture")
    if not clock_usable:
        warnings.append("RF-to-UTC projection unavailable or unstable")
    if not slots:
        warnings.append("No RF slot evidence")
    if any(row["outcome"] == "synchronization_reset" for row in rf):
        warnings.append("Synchronization reset in target archive")
    if unmatched:
        warnings.append("Accepted RF events lack a unique decoded frame")
    if not all(checks.values()):
        warnings.append("Archive reconstruction mismatch")
    return {
        "archive_end": end,
        "interval_seconds": interval,
        "wind_transmitter": transmitter,
        "receiver_mph": receiver,
        "reconstructed_receiver_mph": peak,
        "eligible_iss_mph": iss,
        "indexed_mph": target["indexed_mph"],
        "precision_mph": (
            receiver if rounding_compatible(receiver, iss) else max(receiver, iss)
        ),
        "quantization_hypotheses": quantization(receiver, iss),
        "archive_frame_count": len(archive),
        "sample_count": len(samples),
        "sample_dispositions": dict(
            Counter(row["sample_disposition"] for row in archive)
        ),
        "max_gap_seconds": max_gap,
        "sample_gaps": gaps,
        "rf_outcomes": dict(Counter(row["outcome"] for row in rf)),
        "rf_events": rf,
        "unmatched_accepted_rf": unmatched,
        "clock_offset_span_seconds": clock_span,
        "occurrence_windows": windows,
        "quality": quality,
        "checks": checks,
        "warnings": warnings,
        "reconciled": all(checks.values()),
        "interpretation": (
            "RF timestamps projected from the captured frame clock are estimates. "
            "Occurrence windows and quantization are hypotheses; missing-slot "
            "overlap does not establish a missed physical gust. Absence of a "
            "recorded miss does not establish complete RF reception."
        ),
    }
