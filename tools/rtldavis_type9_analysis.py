"""Reconcile optional Type 9 evidence without inferring physical gust identity."""

# Standard Python Libraries
import ast
from collections import Counter, defaultdict
import math
from pathlib import Path

RAW = "Wind Type 9 report "
ATTR = "Wind indexed gust report "
CLASSES = ("eligible", "historical", "ambiguous", "invalid")


def number(value):
    """Validate a finite nonnegative number."""
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def read_records(path, start, end, step):
    """Read embedded timestamps rather than Docker delivery timestamps."""
    raw = {}
    attrs = {}
    quality = Counter()
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            marker = RAW if RAW in line else ATTR if ATTR in line else None
            if marker is None:
                continue
            try:
                row = ast.literal_eval(line.split(marker, 1)[1].strip())
                stamp = row["timestamp_utc"]
                if not number(stamp):
                    raise ValueError("Invalid timestamp")
                if marker == RAW:
                    if not start < stamp <= end:
                        continue
                    if (
                        type(row["shadow_input_present"]) is not bool
                        or type(row["gust_raw_mph"]) is not int
                        or not 0 <= row["gust_raw_mph"] <= 255
                        or type(row["index"]) is not int
                        or not 0 <= row["index"] <= 15
                    ):
                        raise ValueError("Invalid raw report")
                    payload = bytes.fromhex(row["payload"])
                    if (
                        len(payload) != 8
                        or payload[3] != row["gust_raw_mph"]
                        or payload[5] >> 4 != row["index"]
                    ):
                        raise ValueError("Payload mismatch")
                    key, target = stamp, raw
                else:
                    boundary = row["archive_end"]
                    if not number(boundary):
                        raise ValueError("Invalid archive end")
                    if not start < boundary <= end:
                        continue
                    if (
                        boundary % step
                        or row["interval_seconds"] != step
                        or not boundary - step < stamp <= boundary
                        or row["classification"] not in CLASSES
                        or not number(row["gust_mph"])
                        or type(row["index"]) is not int
                    ):
                        raise ValueError("Invalid attribution")
                    key, target = (boundary, stamp), attrs
                if key in target:
                    quality["duplicates" if target[key] == row else "conflicts"] += 1
                else:
                    target[key] = row
            except (ValueError, SyntaxError, TypeError, KeyError, OverflowError):
                quality["malformed"] += 1
    return raw, attrs, quality


def expected_class(row, step):
    """Recompute the experimental occurrence-window classification."""
    stamp, index, gust = row["timestamp_utc"], row["index"], row["gust_mph"]
    end = row["archive_end"]
    if not 0 <= index <= 9 or not 0 <= gust < 255:
        return "invalid", None, None
    lower, upper = stamp - (index + 1) * 60, stamp - index * 60
    if upper <= end - step:
        label = "historical"
    elif lower < end - step or upper > end:
        label = "ambiguous"
    else:
        label = "eligible"
    return label, lower, upper


def analyze_type9(path, start, end, step, shadows):
    """Audit exact joins, counts, inferred windows and advisory uplift rounding."""
    raw, attrs, quality = read_records(path, start, end, step)
    by_end = defaultdict(list)
    matched = set()
    for (boundary, stamp), row in attrs.items():
        by_end[boundary].append(row)
        source = raw.get(stamp)
        if source is None:
            quality["missing_raw"] += 1
        else:
            matched.add(stamp)
            if (
                not source["shadow_input_present"]
                or source["index"] != row["index"]
                or source.get("decoded_gust_mph") != row["gust_mph"]
            ):
                quality["join_mismatches"] += 1
        label, lower, upper = expected_class(row, step)
        if (label, lower, upper) != (
            row["classification"],
            row.get("occurrence_lower_utc"),
            row.get("occurrence_upper_utc"),
        ):
            quality["window_mismatches"] += 1
        if boundary not in shadows:
            quality["missing_shadow"] += 1
    for stamp, row in raw.items():
        if row["shadow_input_present"] and stamp not in matched:
            quality["unmatched_shadow_input"] += 1

    uplifts = []
    for boundary, shadow in sorted(shadows.items()):
        rows = by_end[boundary]
        counts = Counter(row["classification"] for row in rows)
        if any(counts[key] != shadow[key] for key in CLASSES):
            quality["archive_count_mismatches"] += 1
        eligible = max(
            (row["gust_mph"] for row in rows if row["classification"] == "eligible"),
            default=None,
        )
        if eligible != shadow["eligible_iss_mph"]:
            quality["eligible_max_mismatches"] += 1
        if shadow["recovered"]:
            receiver = shadow["receiver_mph"]
            iss = shadow["eligible_iss_mph"]
            uplifts.append(
                {
                    "archive_end": boundary,
                    "receiver_mph": receiver,
                    "eligible_iss_mph": iss,
                    "uplift_mph": iss - receiver,
                    "nearest_integer_compatible": math.floor(receiver + 0.5) == iss,
                    "reports": rows,
                }
            )

    resets = []
    previous = None
    for stamp, row in sorted(raw.items()):
        if not row["shadow_input_present"] or not 0 <= row["index"] <= 9:
            previous = None
            continue
        upper = stamp - row["index"] * 60
        if previous is not None:
            old_stamp, old_row, old_upper = previous
            if (
                row["gust_raw_mph"] == old_row["gust_raw_mph"]
                and row["index"] < old_row["index"]
                and upper - old_upper > 30
            ):
                resets.append(
                    {
                        "previous_timestamp": old_stamp,
                        "timestamp": stamp,
                        "gust_mph": row["gust_raw_mph"],
                        "previous_index": old_row["index"],
                        "index": row["index"],
                    }
                )
        previous = stamp, row, upper

    available = bool(raw or attrs)
    keys = (
        "malformed",
        "duplicates",
        "conflicts",
        "missing_raw",
        "join_mismatches",
        "window_mismatches",
        "missing_shadow",
        "unmatched_shadow_input",
        "archive_count_mismatches",
        "eligible_max_mismatches",
    )
    return {
        "available": available,
        "consistent": available and not any(quality.values()),
        "raw_reports": len(raw),
        "zero_zero_sentinels": sum(
            row["gust_raw_mph"] == 0 and row["index"] == 0 for row in raw.values()
        ),
        "shadow_inputs": sum(row["shadow_input_present"] for row in raw.values()),
        "matched_raw_reports": len(matched),
        "attributions": len(attrs),
        "archives_checked": len(shadows) if available else 0,
        "quality": {key: quality[key] for key in keys} if available else {},
        "equal_magnitude_index_resets": resets,
        "uplifts": uplifts if available else [],
        "interpretation": (
            "Occurrence windows and nearest-integer rounding are hypotheses; "
            "index resets do not prove distinct physical gusts. "
            "Consistency does not establish complete RF reception."
        ),
    }
