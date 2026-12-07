"""Read timestamped RF summary logs and retained capture inventories."""

# Standard Python Libraries
import ast
from datetime import datetime, timezone
from pathlib import Path
import re

SUMMARY = re.compile(r"RF diagnostics (\w+) interval=(\d+)s counters=(\{.*\})\s*$")
QUEUE = re.compile(r"RF diagnostics radio max_queue_depth=(\d+)\s*$")
HEALTH = re.compile(r"RF health (.*)$")
CAPTURES = {
    "receiver": re.compile(r"receiver-(\d{8}T\d{6}Z)-[0-9a-f]{12,32}\.json"),
    "phase_c": re.compile(r"phase-c-(\d{8}T\d{6}Z)-[0-9a-f]{12,32}\.json"),
    "gust": re.compile(r"gust-(\d{8}T\d{12}Z)-(?:\d{6,}|[0-9a-f]{32})\.json"),
}


TIMING_BUCKETS = ("25", "50", "100", "150", "250", "300", "over300")
TIMING_OUTCOMES = ("recovered", "missed", "unresolved")
TIMING_THRESHOLDS = (50, 100, 150, 300)


def complete_counter(group, key):
    """Return a counter only if every included summary supplied a valid delta."""
    total = group.get("counter_totals", {}).get(key)
    if (
        group.get("summaries", 0) > 0
        and group.get("counter_observations", {}).get(key) == group["summaries"]
        and not group.get("invalid_negative_deltas", {}).get(key)
        and type(total) is int
        and total >= 0
    ):
        return total
    return None


def timing_summary(report):
    """Describe disjoint timing bins without treating missing counters as zero."""
    receiver = report["groups"].get("receiver", {})
    gust = report["groups"].get("gust_storage", {})
    bins = {
        disposition: {
            bucket: complete_counter(
                receiver, f"timing_{disposition}_le_{bucket}_ms"
            )
            for bucket in TIMING_BUCKETS
        }
        for disposition in ("accepted", "rejected")
    }
    counts = {
        disposition: (
            sum(values.values()) if all(v is not None for v in values.values())
            else None
        )
        for disposition, values in bins.items()
    }
    total = (
        sum(counts.values()) if all(v is not None for v in counts.values())
        else None
    )
    shadow = {
        str(ms): complete_counter(receiver, f"timing_shadow_over_{ms}_ms")
        for ms in TIMING_THRESHOLDS
    }
    outcomes = {
        outcome: complete_counter(receiver, f"timing_rejection_{outcome}")
        for outcome in TIMING_OUTCOMES
    }
    early = complete_counter(receiver, "timing_early_suppressed")
    late = complete_counter(receiver, "timing_late_suppressed")
    consistent = None
    if total is not None and early is not None and late is not None:
        consistent = counts["rejected"] == early + late
        for threshold in TIMING_THRESHOLDS:
            expected = sum(
                values[bucket]
                for values in bins.values()
                for bucket in TIMING_BUCKETS
                if bucket == "over300" or int(bucket) > threshold
            )
            if shadow[str(threshold)] is None:
                consistent = None
                break
            if shadow[str(threshold)] != expected:
                consistent = False
                break
    percentiles = {}
    for name, fraction in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99)):
        upper = None
        if counts["accepted"]:
            cumulative = 0
            for bucket in TIMING_BUCKETS:
                cumulative += bins["accepted"][bucket]
                if cumulative >= counts["accepted"] * fraction:
                    upper = bucket
                    break
        percentiles[name] = upper
    return {
        "available": total is not None,
        "candidate_count": total,
        "histogram_disjoint_ms": bins,
        "counts": counts,
        "accepted_percentile_upper_bin_ms": percentiles,
        "shadow_over_ms": shadow,
        "early_rejections": early,
        "late_rejections": late,
        "slot_outcomes": outcomes,
        "counter_consistent": consistent,
        "duplicate_receiver_gust_triggers": complete_counter(
            gust, "duplicate_receiver_triggers"
        ),
        "interpretation": (
            "Timing candidates exclude acquisition and burst-suppressed frames. "
            "Slot outcomes can cross report boundaries; not a rejection accuracy rate. "
            "Shadow counts are descriptive, not a counterfactual replay."
        ),
    }


def log_timestamp(line):
    """Require an explicit timestamp, such as docker logs --timestamps."""
    value = line.split(maxsplit=1)[0]
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("Log timestamps require an explicit UTC offset")
    return parsed.timestamp()


def analyze_log(path, start, end):
    """Aggregate valid non-overlapping nominal RF summary windows.

    Driver counters are already deltas. The reported interval is nominal;
    actual monotonic elapsed time and completeness cannot be proven from logs.
    """
    report = {
        "path": str(path) if path is not None else None,
        "available": False,
        "groups": {},
        "malformed_lines": 0,
        "duplicate_summaries": 0,
        "overlapping_summaries": 0,
        "excluded_boundary_summaries": 0,
        "negative_counter_deltas": 0,
        "max_reported_queue_depth": None,
        "queue_reports": 0,
        "health_reports": 0,
        "health_states": {},
        "window_seconds": end - start,
        "missing_standard_groups": [
            "receiver",
            "radio",
            "demodulator",
            "frame",
            "receiver_storage",
            "gust_storage",
        ],
        "accepted_frame_ratio_percent": None,
        "paired_receiver_summaries": 0,
    }
    if path is None:
        report["timing"] = timing_summary(report)
        return report
    summaries = {}
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            match = SUMMARY.search(line)
            queue = QUEUE.search(line)
            health = HEALTH.search(line)
            if not (match or queue or health):
                if "RF diagnostics" in line or "RF health" in line:
                    report["malformed_lines"] += 1
                continue
            try:
                timestamp = log_timestamp(line)
                if not start < timestamp <= end:
                    continue
                if match:
                    group, interval_text, payload = match.groups()
                    interval = int(interval_text)
                    counters = ast.literal_eval(payload)
                    if (
                        interval <= 0
                        or not isinstance(counters, dict)
                        or any(
                            not isinstance(key, str) or type(value) is not int
                            for key, value in counters.items()
                        )
                    ):
                        raise ValueError("Invalid diagnostic counters")
                    if timestamp - interval < start:
                        report["excluded_boundary_summaries"] += 1
                        continue
                    # Docker timestamps may differ slightly between messages.
                    key = (group, timestamp)
                    if key in summaries:
                        report["duplicate_summaries"] += 1
                        continue
                    summaries[key] = (interval, counters)
                elif queue:
                    depth = int(queue.group(1))
                    previous = report["max_reported_queue_depth"]
                    report["max_reported_queue_depth"] = (
                        depth if previous is None else max(previous, depth)
                    )
                    report["queue_reports"] += 1
                elif health:
                    report["health_reports"] += 1
                    for key, value in re.findall(r"(\w+)=([^\s]+)", health.group(1)):
                        if key not in {"usb_mode", "connected", "syncing", "locked"}:
                            continue
                        states = report["health_states"].setdefault(key, {})
                        states[value] = states.get(value, 0) + 1
            except (ValueError, SyntaxError, IndexError, OverflowError):
                report["malformed_lines"] += 1
    previous_end = {}
    paired_accepted = 0
    paired_missed = 0
    for (group, timestamp), (interval, counters) in sorted(summaries.items()):
        # A small timing tolerance avoids dropping adjacent nominal summaries
        # due to scheduling and log delivery jitter.
        if timestamp - interval < previous_end.get(group, start) - 2:
            report["overlapping_summaries"] += 1
            continue
        prior = previous_end.get(group)
        previous_end[group] = timestamp
        item = report["groups"].setdefault(
            group,
            {
                "summaries": 0,
                "nominal_seconds": 0,
                "nominal_coverage_percent": None,
                "largest_summary_gap_seconds": None,
                "first_end_utc": None,
                "last_end_utc": None,
                "counter_totals": {},
                "counter_observations": {},
                "invalid_negative_deltas": {},
            },
        )
        time_text = datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
        if item["first_end_utc"] is None:
            item["first_end_utc"] = time_text
        item["last_end_utc"] = time_text
        item["summaries"] += 1
        item["nominal_seconds"] += interval
        if prior is not None:
            gap = timestamp - prior
            old = item["largest_summary_gap_seconds"]
            item["largest_summary_gap_seconds"] = gap if old is None else max(old, gap)
        if group == "receiver":
            accepted = counters.get("accepted")
            missed = counters.get("missed_predictions")
            if (
                accepted is not None
                and missed is not None
                and accepted >= 0
                and missed >= 0
            ):
                paired_accepted += accepted
                paired_missed += missed
                report["paired_receiver_summaries"] += 1
        for key, value in counters.items():
            if value < 0:
                report["negative_counter_deltas"] += 1
                invalid = item["invalid_negative_deltas"]
                invalid[key] = invalid.get(key, 0) + 1
                continue
            totals = item["counter_totals"]
            totals[key] = totals.get(key, 0) + value
            counts = item["counter_observations"]
            counts[key] = counts.get(key, 0) + 1
    for item in report["groups"].values():
        if end > start:
            item["nominal_coverage_percent"] = (
                100 * item["nominal_seconds"] / (end - start)
            )
    report["missing_standard_groups"] = [
        group
        for group in report["missing_standard_groups"]
        if group not in report["groups"]
    ]
    denominator = paired_accepted + paired_missed
    if denominator:
        report["accepted_frame_ratio_percent"] = 100 * paired_accepted / denominator
    report["available"] = bool(
        report["groups"] or report["queue_reports"] or report["health_reports"]
    )
    report["timing"] = timing_summary(report)
    return report


def capture_inventory(data_dir, start, end):
    """Count recognized retained files by filename UTC timestamp."""
    results = {}
    for kind, pattern in CAPTURES.items():
        result = {"directory": None, "status": "not_supplied", "retained": None}
        results[kind] = result
        if data_dir is None:
            continue
        folder = Path(data_dir) / (
            "gust-diagnostics" if kind == "gust" else "receiver-diagnostics"
        )
        result["directory"] = str(folder)
        if not folder.is_dir():
            result["status"] = "directory_missing"
            continue
        result["status"] = "present"
        result["retained"] = 0
        result["retained_bytes"] = 0
        for path in folder.iterdir():
            match = pattern.fullmatch(path.name)
            if not match or path.is_symlink() or not path.is_file():
                continue
            date_format = "%Y%m%dT%H%M%S%fZ" if kind == "gust" else "%Y%m%dT%H%M%SZ"
            try:
                timestamp = (
                    datetime.strptime(match.group(1), date_format)
                    .replace(tzinfo=timezone.utc)
                    .timestamp()
                )
            except ValueError:
                continue
            if start < timestamp <= end:
                try:
                    size = path.stat().st_size
                except FileNotFoundError:
                    # Retention can remove a capture while inventory is running.
                    continue
                result["retained"] += 1
                result["retained_bytes"] += size
    return results
