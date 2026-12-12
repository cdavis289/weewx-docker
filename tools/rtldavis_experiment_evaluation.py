"""Evaluate experiment evidence against advisory acceptance thresholds."""

# Standard Python Libraries
import math

USB_COUNTERS = (
    "usb_dropped_blocks",
    "usb_zero_blocks",
    "usb_stream_restarts",
    "usb_reconnections",
    "usb_tune_errors",
)
STATUSES = ("PASS", "WARNING", "INSUFFICIENT DATA", "FAIL")


def number(value):
    """Distinguish finite numeric evidence from absent or invalid evidence."""
    return type(value) in (int, float) and math.isfinite(value)


def check(name, value, threshold, minimum=True, sufficient=True, evidence=False):
    """Evaluate one rule, preserving observed failures despite incomplete coverage."""
    if not number(value):
        status = "INSUFFICIENT DATA"
    else:
        meets = value >= threshold if minimum else value <= threshold
        if not meets:
            status = "INSUFFICIENT DATA" if evidence else "FAIL"
        else:
            status = "PASS" if sufficient else "INSUFFICIENT DATA"
    return {
        "name": name,
        "status": status,
        "value": value,
        "threshold": threshold,
        "operator": ">=" if minimum else "<=",
        "sufficient_evidence": sufficient,
    }


def verdict(checks):
    """Failures dominate missing evidence, then warnings and passes."""
    return max(
        (item["status"] for item in checks),
        key=STATUSES.index,
        default="INSUFFICIENT DATA",
    )


def section(checks):
    """Return a section with explicit individual rule results."""
    return {"status": verdict(checks), "checks": checks}


def percentage(count, total):
    """Compute coverage only when a valid denominator is available."""
    if number(count) and number(total) and 0 <= count <= total and total > 0:
        return 100 * count / total
    return None


def archive_checks(report, policy):
    """Evaluate matched archive coverage and receiver reception evidence."""
    coverage = report["coverage"]
    expected = coverage["expected"]
    matched = coverage["matched"]
    minimum = policy["min_matched_intervals"]
    completeness = policy["min_archive_coverage_percent"]
    rx = report["observations"]["rxCheckPercent"]
    paired = rx["matched"]
    rx_coverage = percentage(paired["count"], expected)
    matched_coverage = percentage(matched, expected)
    enough = (
        matched >= minimum
        and matched_coverage is not None
        and matched_coverage >= completeness
    )
    rx_enough = (
        enough
        and rx_coverage is not None
        and rx_coverage >= completeness
        and paired["count"] >= minimum
    )
    return section(
        [
            check("matched_archive_intervals", matched, minimum, evidence=True),
            check(
                "baseline_archive_coverage_percent",
                percentage(coverage["baseline_records"], expected),
                completeness,
                sufficient=matched >= minimum,
            ),
            check(
                "candidate_archive_coverage_percent",
                percentage(coverage["candidate_records"], expected),
                completeness,
                sufficient=matched >= minimum,
            ),
            check(
                "matched_archive_coverage_percent",
                matched_coverage,
                completeness,
                sufficient=matched >= minimum,
            ),
            check(
                "paired_rx_coverage_percent", rx_coverage, completeness, evidence=True
            ),
            check(
                "candidate_matched_mean_rx_percent",
                paired["candidate_mean"],
                policy["min_candidate_rx_percent"],
                sufficient=rx_enough,
            ),
            check(
                "matched_rx_regression_pp",
                -paired["bias"] if number(paired["bias"]) else None,
                policy["max_rx_regression_pp"],
                minimum=False,
                sufficient=rx_enough,
            ),
        ]
    )


def counter_evidence(log, group, counters, min_coverage):
    """Return observed totals and whether all relevant summaries are complete."""
    item = log.get("groups", {}).get(group, {})
    summaries = item.get("summaries", 0)
    coverage = item.get("nominal_coverage_percent")
    totals = item.get("counter_totals", {})
    observations = item.get("counter_observations", {})
    negatives = item.get("invalid_negative_deltas", {})
    values = [totals.get(key) for key in counters]
    observed = (
        sum(value for value in values if number(value))
        if any(number(value) for value in values)
        else None
    )
    complete = (
        summaries > 0
        and number(coverage)
        and coverage >= min_coverage
        and all(
            number(totals.get(key))
            and observations.get(key) == summaries
            and not negatives.get(key)
            for key in counters
        )
        and not log.get("malformed_lines")
        and not log.get("overlapping_summaries")
        and not log.get("negative_counter_deltas")
    )
    return observed, complete


def rf_checks(report, policy):
    """Require evidence from both receivers; candidate faults are acceptance rules."""
    checks = []
    minimum = policy["min_rf_coverage_percent"]
    rf = report.get("rf_diagnostics", {})
    rules = (
        ("sync_losses", "max_sync_losses", (("receiver", ("sync_losses",)),)),
        ("usb_errors", "max_usb_errors", (("radio", USB_COUNTERS),)),
        (
            "capture_write_failures",
            "max_capture_write_failures",
            (
                ("receiver_storage", ("write_failures",)),
                ("gust_storage", ("write_failures",)),
            ),
        ),
        (
            "dropped_captures",
            "max_dropped_captures",
            (
                ("receiver_storage", ("dropped_captures",)),
                ("gust_storage", ("dropped_captures",)),
            ),
        ),
    )
    for role in ("baseline", "candidate"):
        log = rf.get(role, {}).get("log", {})
        for group in ("receiver", "radio", "receiver_storage", "gust_storage"):
            coverage = (
                log.get("groups", {}).get(group, {}).get("nominal_coverage_percent")
            )
            checks.append(
                check(
                    f"{role}_{group}_nominal_coverage_percent",
                    coverage,
                    minimum,
                    evidence=True,
                )
            )
        for name, threshold, sources in rules:
            evidence = [
                counter_evidence(log, group, counters, minimum)
                for group, counters in sources
            ]
            values = [value for value, _ in evidence if value is not None]
            total = sum(values) if values else None
            complete = all(valid for _, valid in evidence)
            item = check(
                f"{role}_{name}",
                total,
                policy[threshold],
                minimum=False,
                sufficient=complete,
            )
            if role == "baseline" and item["status"] == "FAIL":
                item["status"] = "WARNING"
            checks.append(item)
    # Legacy experiments retain their original acceptance rules. New runs
    # can explicitly require complete candidate 5 timing evidence.
    timing_minimum = policy.get("min_timing_candidates", 0)
    if timing_minimum:
        log = rf.get("candidate", {}).get("log", {})
        timing = log.get("timing", {})
        coverage = (
            log.get("groups", {}).get("receiver", {}).get("nominal_coverage_percent")
        )
        _, outcome_complete = counter_evidence(
            log,
            "receiver",
            tuple(
                f"timing_rejection_{outcome}"
                for outcome in ("recovered", "missed", "unresolved")
            ),
            minimum,
        )
        _, gust_complete = counter_evidence(
            log, "gust_storage", ("duplicate_receiver_triggers",), minimum
        )
        complete = (
            number(coverage)
            and coverage >= minimum
            and outcome_complete
            and gust_complete
            and timing.get("counter_consistent") is True
        )
        checks.append(
            check(
                "candidate_timing_candidates",
                timing.get("candidate_count"),
                timing_minimum,
                sufficient=complete,
                evidence=True,
            )
        )
        consistency = timing.get("counter_consistent")
        checks.append(
            check(
                "candidate_timing_counter_consistency",
                int(consistency) if type(consistency) is bool else None,
                1,
                sufficient=complete,
            )
        )
    return section(checks)


def wind_checks(report, policy):
    """Require corroborated qualified observations and stronger-wind evidence."""
    wind = report.get("wind_validation", {}).get("candidate", {})
    corroborated = wind.get("corroborated") or {}
    pairs = corroborated.get("pairs", {})
    raw = pairs.get("raw", {})
    corrected = pairs.get("corrected", {})
    count = raw.get("count")
    peak = corroborated.get("aligned_peak_mph")
    count_check = check(
        "unique_qualified_iss_reports",
        count,
        policy["min_unique_iss_reports"],
        evidence=True,
    )
    peak_check = check(
        "qualified_aligned_receiver_peak_mph",
        peak,
        policy["min_aligned_receiver_peak_mph"],
        evidence=True,
    )
    a, b = raw.get("mae"), corrected.get("mae")
    improvement = (
        100 * (a - b) / a
        if number(a)
        and a > 0
        and number(b)
        and b >= 0
        and count == corrected.get("count")
        else None
    )
    sufficient = count_check["status"] == peak_check["status"] == "PASS"
    metric = check(
        "calibration_mae_improvement_percent",
        improvement,
        policy["min_calibration_mae_improvement_percent"],
        sufficient=sufficient,
    )
    if not sufficient:
        metric["status"] = "INSUFFICIENT DATA"
    return section([count_check, peak_check, metric])


def evaluate(report, policy):
    """Issue advisory verdicts only; no deployment or receiver control."""
    sections = {
        "archive": archive_checks(report, policy),
        "rf": rf_checks(report, policy),
        "wind": wind_checks(report, policy),
    }
    if "indexed_gust" in report:
        indexed = report["indexed_gust"]
        qualified = indexed["qualified_matched"]
        quality = indexed["log_quality"]
        matched = indexed["matched_archive_records"]
        coverage = percentage(
            matched - indexed["missing_shadow_for_matched"],
            indexed["expected_archives"],
        )
        enough = matched >= policy["min_matched_intervals"]
        sections["indexed_gust"] = section(
            [
                check(
                    "indexed_qualified_archives",
                    qualified["archives"],
                    policy["min_matched_intervals"],
                    evidence=True,
                ),
                check(
                    "indexed_shadow_coverage_percent",
                    coverage,
                    policy["min_archive_coverage_percent"],
                    sufficient=enough,
                ),
                check(
                    "indexed_log_malformed",
                    quality["malformed"],
                    0,
                    minimum=False,
                    sufficient=enough,
                ),
                check(
                    "indexed_log_conflicts",
                    quality["conflicting_archives"],
                    0,
                    minimum=False,
                    sufficient=enough,
                ),
            ]
        )
    return {"status": verdict(sections.values()), "sections": sections}
