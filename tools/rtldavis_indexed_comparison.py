"""Compare archive-indexed gust shadow evidence with matched WeeWX archives."""

# Standard Python Libraries
import ast
import math
from pathlib import Path

# Third-Party Libraries
from rtldavis_wind_comparison import errors

MARKER = "Wind indexed gust shadow "
COUNTS = ("eligible", "historical", "ambiguous", "invalid")
SPEEDS = ("receiver_mph", "eligible_iss_mph", "indexed_mph")


def number(value):
    """Accept finite nonnegative numeric observations, not booleans."""
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def validate(row, step):
    """Check the current observer contract before using any evidence."""
    if not isinstance(row, dict):
        raise ValueError("Expected shadow dictionary")
    end = row["archive_end"]
    if not number(end) or end % step or row["interval_seconds"] != step:
        raise ValueError("Invalid archive boundary")
    for key in SPEEDS:
        if row[key] is not None and not number(row[key]):
            raise ValueError("Invalid gust magnitude")
    for key in (*COUNTS, "samples"):
        if type(row[key]) is not int or row[key] < 0:
            raise ValueError("Invalid count")
    for key in ("coverage_proxy", "recovered"):
        if type(row[key]) is not bool:
            raise ValueError("Invalid flag")
    if not number(row["max_gap_seconds"]):
        raise ValueError("Invalid coverage gap")
    receiver, iss, selected = (row[key] for key in SPEEDS)
    expected = (
        max(receiver, iss)
        if receiver is not None and iss is not None
        else receiver
    )
    if selected != expected or row["recovered"] != (
        receiver is not None and selected > receiver
    ):
        raise ValueError("Inconsistent hybrid selection")
    if bool(row["eligible"]) != (iss is not None):
        raise ValueError("Inconsistent eligible reports")
    if bool(row["samples"]) != (receiver is not None):
        raise ValueError("Inconsistent receiver samples")
    if row["coverage_proxy"] and receiver is None:
        raise ValueError("Missing qualified receiver")
    return int(end)


def read_shadow(path, start, end, step):
    """Join by embedded archive end, never by delayed Docker log time."""
    rows = {}
    conflicts = set()
    quality = {"malformed": 0, "duplicates": 0, "conflicting_archives": 0}
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            if MARKER not in line:
                continue
            try:
                row = ast.literal_eval(line.split(MARKER, 1)[1].strip())
                stamp = validate(row, step)
            except (ValueError, SyntaxError, TypeError, KeyError, OverflowError):
                quality["malformed"] += 1
                continue
            if not start < stamp <= end:
                continue
            if stamp in conflicts:
                continue
            if stamp in rows:
                if rows[stamp] == row:
                    quality["duplicates"] += 1
                else:
                    conflicts.add(stamp)
                    del rows[stamp]
                continue
            rows[stamp] = row
    quality["conflicting_archives"] = len(conflicts)
    return rows, quality


def summarize(rows):
    """Report attribution and uplift without asserting independent truth."""
    return {
        "archives": len(rows),
        "coverage_qualified": sum(row["coverage_proxy"] for row in rows),
        "report_counts": {key: sum(row[key] for row in rows) for key in COUNTS},
        "historical_only_archives": sum(
            row["historical"] > 0 and row["eligible"] == 0
            for row in rows
        ),
        "receiver_fallback_archives": sum(
            row["receiver_mph"] is not None and row["eligible_iss_mph"] is None
            for row in rows
        ),
        "uplift_archives": sum(row["recovered"] for row in rows),
        "uplift_qualified_archives": sum(
            row["recovered"] and row["coverage_proxy"] for row in rows
        ),
        "max_uplift_mph": max(
            (row["indexed_mph"] - row["receiver_mph"] for row in rows
             if row["receiver_mph"] is not None),
            default=None,
        ),
    }


def agreement(rows, reference, algorithms):
    """Use identical nonmissing samples for all algorithms in a comparison."""
    paired = [
        row for row in rows
        if all(number(row.get(key)) for key in (reference, *algorithms))
    ]
    return {
        "reference": reference,
        "count": len(paired),
        "peak_reference_mph": max((row[reference] for row in paired), default=None),
        "algorithms": {
            key: errors([row[key] - row[reference] for row in paired])
            for key in algorithms
        },
    }


def analyze(path, start, end, step, baseline, candidate, normalize, min_rx=95.0):
    """Attach exact archive comparisons and quality-stratified metrics."""
    if not number(min_rx) or min_rx > 100:
        raise ValueError("Invalid indexed minimum RX percent")
    shadows, quality = read_shadow(path, start, end, step)
    common = baseline.keys() & candidate.keys()
    rows = []
    for stamp in sorted(common & shadows.keys()):
        row = {"dateTime": stamp, **shadows[stamp]}
        for label, record in (("production", baseline[stamp]),
                              ("candidate", candidate[stamp])):
            row[label + "_gust_mph"] = normalize(
                "windGust", record.get("windGust"), record["usUnits"]
            )
            row[label + "_rx_percent"] = normalize(
                "rxCheckPercent", record.get("rxCheckPercent"), record["usUnits"]
            )
        row["qualified"] = row["coverage_proxy"] and all(
            number(row[key]) and min_rx <= row[key] <= 100
            for key in ("production_rx_percent", "candidate_rx_percent")
        )
        rows.append(row)
    qualified = [row for row in rows if row["qualified"]]
    metrics = {}
    for label, group in (("all_matched", rows), ("qualified", qualified)):
        metrics[label] = {
            "versus_candidate_receiver": agreement(
                group, "receiver_mph",
                ("production_gust_mph", "candidate_gust_mph", "indexed_mph"),
            ),
            "versus_production_archive": agreement(
                group, "production_gust_mph",
                ("receiver_mph", "candidate_gust_mph", "indexed_mph"),
            ),
        }
    return {
        "available": bool(shadows),
        "min_rx_percent": min_rx,
        "expected_archives": int((end - start) / step),
        "matched_archive_records": len(common),
        "missing_shadow_for_matched": len(common - shadows.keys()),
        "shadow_without_matched_archive": len(shadows.keys() - common),
        "log_quality": quality,
        "all_shadow": summarize(list(shadows.values())),
        "matched_shadow": summarize(rows),
        "qualified_matched": summarize(qualified),
        "agreement": metrics,
        "rows": rows,
        "interpretation": (
            "Agreement, not ground truth. Receiver reference is also an input "
            "to indexed selection; uplift is not proven missed-peak recovery. "
            "Historical counts are reports, not unique physical gust events."
        ),
    }


def print_summary(report):
    """Print the indexed extension after the existing comparison report."""
    print("\n=== INDEXED GUST SHADOW (mph) ===")
    for key in (
        "expected_archives", "matched_archive_records",
        "missing_shadow_for_matched", "shadow_without_matched_archive",
        "log_quality", "all_shadow", "qualified_matched",
    ):
        print(f"{key}: {report[key]}")
    for cohort, comparisons in report["agreement"].items():
        for name, comparison in comparisons.items():
            print(f"{cohort} / {name}: n={comparison['count']}")
            for algorithm, metrics in comparison["algorithms"].items():
                print(f"  {algorithm}: {metrics}")
    print(report["interpretation"])
