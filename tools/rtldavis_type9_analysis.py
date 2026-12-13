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


def rounding_compatible(receiver, iss):
    """Allow only numerical noise in the hypothesized whole-mph ISS value."""
    return (
        number(receiver)
        and number(iss)
        and math.isclose(math.floor(receiver + 0.5), iss, rel_tol=0.0, abs_tol=1e-9)
    )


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


def occurrence_groups(raw, attrs):
    """Group consecutive same-magnitude reports with a common time intersection."""
    groups = []
    current = None
    for stamp, row in sorted(raw.items()):
        index, gust = row["index"], row["gust_raw_mph"]
        if not row["shadow_input_present"] or not 0 <= index <= 9 or gust >= 255:
            current = None
            continue
        lower, upper = stamp - (index + 1) * 60, stamp - index * 60
        transmitter = row.get("transmitter")
        if (
            current is None
            or current["gust_mph"] != gust
            or current["transmitter"] != transmitter
            or max(lower, current["lower_utc"]) >= min(upper, current["upper_utc"])
        ):
            current = {
                "gust_mph": gust,
                "transmitter": transmitter,
                "lower_utc": lower,
                "upper_utc": upper,
                "timestamps": [],
            }
            groups.append(current)
        else:
            current["lower_utc"] = max(lower, current["lower_utc"])
            current["upper_utc"] = min(upper, current["upper_utc"])
        current["timestamps"].append(stamp)

    by_stamp = defaultdict(list)
    for (_, stamp), row in attrs.items():
        by_stamp[stamp].append(row)
    for group in groups:
        reports = [row for stamp in group["timestamps"] for row in by_stamp[stamp]]
        group["report_count"] = len(group["timestamps"])
        group["archive_ends"] = sorted({row["archive_end"] for row in reports})
        group["eligible_archive_ends"] = sorted(
            {
                row["archive_end"]
                for row in reports
                if row["classification"] == "eligible"
            }
        )
    return groups


def precision_comparison(rows):
    """Compare an assumed nearest-integer policy on identical qualified rows."""
    # Third-Party Libraries
    from rtldavis_wind_comparison import errors

    paired = []
    for row in rows:
        if not row["qualified"] or not all(
            number(row.get(key))
            for key in ("receiver_mph", "indexed_mph", "production_gust_mph")
        ):
            continue
        receiver = row["receiver_mph"]
        indexed = row["indexed_mph"]
        iss = row["eligible_iss_mph"]
        compatible = indexed > receiver and rounding_compatible(receiver, iss)
        paired.append(
            {
                "archive_end": row["archive_end"],
                "receiver_mph": receiver,
                "production_gust_mph": row["production_gust_mph"],
                "indexed_mph": indexed,
                "precision_mph": receiver if compatible else indexed,
                "rounding_compatible_uplift": compatible,
            }
        )
    comparisons = {}
    for reference in ("receiver_mph", "production_gust_mph"):
        comparisons[reference] = {
            algorithm: errors([row[algorithm] - row[reference] for row in paired])
            for algorithm in ("indexed_mph", "precision_mph")
        }
    return {
        "count": len(paired),
        "changed_archives": sum(row["rounding_compatible_uplift"] for row in paired),
        "retained_uplifts": sum(
            row["precision_mph"] > row["receiver_mph"] for row in paired
        ),
        "comparisons": comparisons,
        "rows": paired,
        "interpretation": (
            "Offline hypothesis only: half-up nearest-whole-mph rounding "
            "is not established ISS behavior. Receiver agreement is not accuracy."
        ),
    }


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
                    "nearest_integer_compatible": rounding_compatible(receiver, iss),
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
    groups = occurrence_groups(raw, attrs) if not any(quality.values()) else []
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
        "occurrence_groups": groups,
        "occurrence_group_count": len(groups),
        "cross_archive_groups": sum(len(g["archive_ends"]) > 1 for g in groups),
        "multi_eligible_archive_groups": sum(
            len(g["eligible_archive_ends"]) > 1 for g in groups
        ),
        "grouping_available": available and not any(quality.values()),
        "uplifts": uplifts if available else [],
        "interpretation": (
            "Occurrence windows and nearest-integer rounding are hypotheses; "
            "index resets do not prove distinct physical gusts. "
            "Consistency does not establish complete RF reception."
        ),
    }
