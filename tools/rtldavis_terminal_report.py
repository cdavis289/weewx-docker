"""Human-readable terminal presentation for RTL-Davis comparison reports."""

# Standard Python Libraries
from datetime import datetime
import math
import sys
from zoneinfo import ZoneInfo


def cell(value, precision=4):
    """Format scalar values without confusing missing values and zero."""
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float):
        return f"{value:.{precision}f}" if math.isfinite(value) else "N/A"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def table(headers, rows):
    """Print an aligned table without external dependencies."""
    rows = [tuple(str(value) for value in row) for row in rows]
    widths = [
        max(len(header), *(len(row[i]) for row in rows)) if rows else len(header)
        for i, header in enumerate(headers)
    ]
    for row in [headers, *rows]:
        print(
            "  ".join(
                value.ljust(width) if i == 0 else value.rjust(width)
                for i, (value, width) in enumerate(zip(row, widths))
            )
        )
        if row is headers:
            print("  ".join("-" * width for width in widths))


def heading(title, color=False):
    """Print a section heading, optionally using ANSI terminal styling."""
    print()
    print(f"\033[1m{title}\033[0m" if color else title)


def percent(value, precision=2):
    """Format an existing percentage."""
    return "N/A" if value is None else f"{value:.{precision}f}%"


def reduction(raw, corrected):
    """Calculate a display-only relative error reduction."""
    if raw is None or corrected is None or raw <= 0:
        return None
    return 100 * (1 - corrected / raw)


def pair_table(rows, labels=("Baseline", "Candidate")):
    """Print baseline and candidate values in adjacent columns."""
    table(
        ("Metric", *labels),
        [(label, cell(a), cell(b)) for label, a, b in rows],
    )


def wind_errors(result, key, color):
    """Print one paired error summary with matched sample counts."""
    pairs = result.get(key) or {}
    raw = pairs.get("raw", {})
    corrected = pairs.get("corrected", {})
    heading(key.replace("_", " ").capitalize().replace("iss", "ISS"), color)
    if not raw.get("count"):
        print("No comparable gust observations.")
        return
    table(
        ("Metric (mph unless noted)", "Raw ISS", "Selected ISS"),
        [
            (label, cell(raw.get(field)), cell(corrected.get(field)))
            for label, field in (
                ("Samples", "count"),
                ("MAE", "mae"),
                ("RMSE", "rmse"),
                ("Signed bias", "bias"),
                ("Maximum absolute error", "max_abs"),
            )
        ],
    )
    for field in ("mae", "rmse"):
        value = reduction(raw.get(field), corrected.get(field))
        print(f"{field.upper()} reduction: {percent(value)}")
    print(
        f"Improved: {cell(pairs.get('improved'))}  "
        f"Degraded: {cell(pairs.get('degraded'))}  "
        f"Unchanged: {cell(pairs.get('equal'))}"
    )


def wind_report(report, color, labels):
    """Print wind comparison and timestamp evidence for each archive."""
    for label, name in zip(("baseline", "candidate"), labels):
        result = report.get(label, {})
        heading(f"{name.upper()} WIND VALIDATION", color)
        if not result.get("available"):
            print("Extended archive fields unavailable.")
            continue
        fields = result.get("fields", {})
        raw_count = result.get("all_pairs", {}).get("raw", {}).get("count")
        if raw_count == 0 and not any(field.get("count") for field in fields.values()):
            print("No wind validation observations in this window.")
            continue
        wind_errors(result, "unique_qualified_iss_reports", color)
        corroborated = result.get("corroborated")
        if corroborated is not None:
            pairs = corroborated.get("pairs", {})
            print(f"Corroborated reports: {cell(pairs.get('raw', {}).get('count'))}")
            print(
                "Corroboration is independent receiver agreement, "
                "not absolute accuracy."
            )
        print(f"Excluded pairs: {cell(result.get('excluded_pairs'))}")
        print(f"Repeated reports: {cell(result.get('repeated_qualified_reports'))}")
        heading("Timestamp and qualification quality", color)
        table(
            ("Quality flag (can overlap)", "Count"),
            [
                (key.replace("_", " "), cell(value if raw_count else None))
                for key, value in result.get("quality_flags", {}).items()
            ],
        )
        age = fields.get("windGust10Age", {})
        residual = result.get("archive_end_minus_iss_timestamp_minus_age_seconds", {})
        table(
            ("Seconds", "Count", "Minimum", "Median", "Mean", "Maximum"),
            [
                (name, *(cell(data.get(key), precision) for key in keys))
                for name, data, precision in (
                    ("ISS report age", age, 3),
                    ("Age residual", residual, 6),
                )
                for keys in [("count", "min", "median", "mean", "max")]
            ],
        )
        heading("Wind history and sample coverage", color)
        table(
            ("Archive field", "Count", "Minimum", "Median", "Mean", "Maximum"),
            [
                (
                    name,
                    *(cell(fields.get(field, {}).get(key), 3) for key in keys),
                )
                for name, field in (
                    ("Aligned history (s)", "windGust10RxSpanAtIss"),
                    ("Aligned samples", "windGust10RxSamplesAtIss"),
                    ("Current history (s)", "windGust10RxSpan"),
                    ("Current samples", "windGust10RxSamples"),
                )
                for keys in [("count", "min", "median", "mean", "max")]
            ],
        )
        print("History statistics include all available archive values.")
        print("Gust errors are relative to aligned receiver peaks, not ground truth.")


def counter(log, group, key):
    """Return a counter only when present in every valid summary."""
    summary = log.get("groups", {}).get(group, {})
    observations = summary.get("counter_observations", {}).get(key)
    if not observations or observations != summary.get("summaries"):
        return None
    if summary.get("invalid_negative_deltas", {}).get(key):
        return None
    return summary.get("counter_totals", {}).get(key)


def rf_report(report, color, names):
    """Print receiver counters with explicit nominal diagnostic coverage."""
    logs = [report.get(label, {}).get("log", {}) for label in ("baseline", "candidate")]

    def group_value(log, group, key):
        return log.get("groups", {}).get(group, {}).get(key)

    heading("RF RECEIVER PERFORMANCE", color)
    rows = [
        (
            "Nominal summary coverage",
            *(
                percent(group_value(log, "receiver", "nominal_coverage_percent"))
                for log in logs
            ),
        ),
        (
            "Receiver summaries",
            *(group_value(log, "receiver", "summaries") for log in logs),
        ),
        (
            "Prediction success",
            *(percent(log.get("accepted_frame_ratio_percent"), 3) for log in logs),
        ),
    ]
    rows.extend(
        (label, *(counter(log, "receiver", key) for log in logs))
        for label, key in (
            ("Accepted packets", "accepted"),
            ("Missed predictions", "missed_predictions"),
            ("Synchronization losses", "sync_losses"),
            ("Synchronization acquisitions", "sync_acquired"),
            ("Burst suppressions", "burst_suppressed"),
            ("Early rejections", "timing_early_suppressed"),
            ("Late rejections", "timing_late_suppressed"),
            ("Recovered rejected slots", "timing_rejection_recovered"),
            ("Missed rejected slots", "timing_rejection_missed"),
            ("Unresolved rejected slots", "timing_rejection_unresolved"),
        )
    )
    pair_table(rows, names)
    print(
        "Counts cover valid nominal log intervals, "
        "not necessarily the entire archive window."
    )
    heading("USB AND LOG QUALITY", color)
    rows = [
        (
            "Maximum reported queue depth",
            *(log.get("max_reported_queue_depth") for log in logs),
        ),
        (
            "Largest receiver gap (s)",
            *(
                group_value(log, "receiver", "largest_summary_gap_seconds")
                for log in logs
            ),
        ),
    ]
    rows.extend(
        (label, *(counter(log, "radio", key) for log in logs))
        for label, key in (
            ("Dropped USB blocks", "usb_dropped_blocks"),
            ("Zero USB blocks", "usb_zero_blocks"),
            ("USB stream restarts", "usb_stream_restarts"),
            ("USB reconnections", "usb_reconnections"),
            ("USB tuning errors", "usb_tune_errors"),
        )
    )
    rows.extend(
        (
            key.replace("_", " ").capitalize(),
            *(log.get(key) if log.get("available") else None for log in logs),
        )
        for key in (
            "malformed_lines",
            "duplicate_summaries",
            "overlapping_summaries",
            "excluded_boundary_summaries",
            "negative_counter_deltas",
        )
    )
    pair_table(rows, names)
    for label, log in zip(names, logs):
        heading(f"{label.upper()} PACKET ARRIVAL TIMING", color)
        timing = log.get("timing", {})
        if not timing.get("available"):
            print("Detailed timing observations unavailable.")
            continue
        hist = timing.get("histogram_disjoint_ms", {})
        buckets = ("25", "50", "100", "150", "250", "300", "over300")
        labels = (
            "0-25",
            ">25-50",
            ">50-100",
            ">100-150",
            ">150-250",
            ">250-300",
            ">300",
        )
        table(
            ("Absolute error (ms)", "Accepted", "Rejected"),
            [
                (
                    name,
                    cell(hist.get("accepted", {}).get(key)),
                    cell(hist.get("rejected", {}).get(key)),
                )
                for key, name in zip(buckets, labels)
            ],
        )
        print(f"Timing observations: {cell(timing.get('candidate_count'))}")
        accepted = timing.get("counts", {}).get("accepted")
        within = hist.get("accepted", {}).get("25")
        if accepted and within is not None:
            print(f"Accepted within 25 ms: {percent(100 * within / accepted)}")
        for key, value in timing.get("accepted_percentile_upper_bin_ms", {}).items():
            print(f"{key.upper()} upper timing bin (ms): {cell(value)}")
        consistent = timing.get("counter_consistent")
        status = "N/A"
        if consistent is not None:
            status = "PASS" if consistent else "FAIL"
        print(f"Timing counter consistency: {status}")
    heading("CAPTURE STORAGE", color)
    pair_table(
        [
            (
                f"Retained {kind} captures",
                *(
                    report.get(label, {})
                    .get("captures", {})
                    .get(kind, {})
                    .get("retained")
                    for label in ("baseline", "candidate")
                ),
            )
            for kind in ("receiver", "gust")
        ]
        + [
            (
                f"{kind} {key.replace('_', ' ')}",
                *(counter(log, kind + "_storage", key) for log in logs),
            )
            for kind in ("receiver", "gust")
            for key in ("write_failures", "dropped_captures")
        ],
        names,
    )


def flatten(value, prefix=""):
    """Yield every scalar report field for the expanded terminal view."""
    if isinstance(value, dict):
        if not value:
            yield prefix, "(empty)"
        for key, item in value.items():
            yield from flatten(item, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, list):
        if not value:
            yield prefix, "(empty)"
        for index, item in enumerate(value):
            yield from flatten(item, f"{prefix}[{index}]")
    else:
        yield prefix, cell(value)


OBSERVATION_NAMES = {
    "rxCheckPercent": "Reception",
    "outTemp": "Temperature",
    "outHumidity": "Humidity",
    "barometer": "Barometer",
    "pressure": "Pressure",
    "windSpeed": "Wind speed",
    "windGust": "Wind gust",
    "windDir": "Wind direction",
    "windGustDir": "Gust direction",
    "rain": "Rain",
    "rainRate": "Rain rate",
    "radiation": "Solar radiation",
    "UV": "UV index",
}


def print_window(window, timezone_name, labels):
    """Show requested and aligned windows in compact, explicit timezones."""
    zone = ZoneInfo(timezone_name) if timezone_name else None
    start = datetime.fromisoformat(window["requested_start"])
    end = datetime.fromisoformat(window["requested_end"])
    print(f"Baseline: {labels[0]}")
    print(f"Candidate: {labels[1]}")
    print(f"Start: {start.astimezone(zone).strftime('%Y-%m-%d %H:%M:%S %Z %z')}")
    print(f"End:   {end.astimezone(zone).strftime('%Y-%m-%d %H:%M:%S %Z %z')}")
    print(f"UTC window: {start.isoformat()} to {end.isoformat()}")
    print(f"Duration: {(end - start).total_seconds() / 60:g} minutes")
    first = window["first_archive_end"]
    last = window["last_archive_end"]
    print(f"Archive ends (UTC): {first} to {last}")
    print(f"Archive interval: {window['interval_minutes']} minutes")


def print_summary(report, color, labels):
    """Highlight matched reception and available diagnostic evidence."""
    heading("COMPARISON SUMMARY", color)
    coverage = report["coverage"]
    print(f"Matched archive records: {coverage['matched']} / {coverage['expected']}")
    rx = report["observations"]["rxCheckPercent"]["matched"]
    bias = rx.get("bias")
    delta = "N/A" if bias is None else f"{bias:+.3f} percentage points"
    print(f"Matched reception difference: {delta} (n={rx['count']})")
    if "rf_diagnostics" in report:
        rf = report["rf_diagnostics"]
        logs = [rf.get(key, {}).get("log", {}) for key in ("baseline", "candidate")]
        pair_table(
            [
                (
                    label,
                    *(counter(log, "receiver", key) for log in logs),
                )
                for label, key in (
                    ("Missed predictions", "missed_predictions"),
                    ("Synchronization losses", "sync_losses"),
                )
            ],
            labels,
        )
        timing = logs[1].get("timing", {})
        consistent = timing.get("counter_consistent")
        status = "N/A"
        if timing.get("available") and consistent is not None:
            status = "PASS" if consistent else "FAIL"
        print(f"Candidate timing counter consistency: {status}")
        print("RF counts cover valid nominal summary intervals only.")
    if "wind_validation" in report:
        wind = report["wind_validation"].get("candidate", {})
        pairs = wind.get("unique_qualified_iss_reports") or {}
        raw = pairs.get("raw", {})
        selected = pairs.get("corrected", {})
        print(f"Candidate qualified ISS reports: {cell(raw.get('count'))}")
        value = reduction(raw.get("mae"), selected.get("mae"))
        print(f"Candidate wind MAE reduction: {percent(value)}")
        flags = wind.get("quality_flags", {})
        count = wind.get("all_pairs", {}).get("raw", {}).get("count")
        invalid = flags.get("invalid_timestamp") if count else None
        print(f"Candidate invalid timestamp flags: {cell(invalid)}")

    if "indexed_gust" in report:
        indexed = report["indexed_gust"]
        summary = indexed["qualified_matched"]
        agreement = indexed["agreement"]["qualified"]["versus_candidate_receiver"]
        reduction_value = agreement["reduction_vs"]["production_gust_mph"]["mae"]
        print(f"Indexed qualified archives: {cell(summary['archives'])}")
        print(
            f"Indexed historical reports: {cell(summary['report_counts']['historical'])}"
        )
        print(f"Indexed uplift archives: {cell(summary['uplift_archives'])}")
        print(
            f"Indexed MAE agreement reduction vs production: {percent(reduction_value)}"
        )


def type9_report(report, color):
    """Print advisory evidence checks and offline precision comparison."""
    detail = report.get("type9", {})
    heading("TYPE 9 EVIDENCE", color)
    if not detail.get("available"):
        print("Detailed Type 9 evidence unavailable.")
    else:
        print(f"Reconciliation: {'PASS' if detail['consistent'] else 'FAIL'}")
        table(
            ("Metric", "Count"),
            [
                (key.replace("_", " "), cell(detail.get(key)))
                for key in (
                    "raw_reports",
                    "zero_zero_sentinels",
                    "shadow_inputs",
                    "matched_raw_reports",
                    "attributions",
                    "archives_checked",
                    "occurrence_group_count",
                    "cross_archive_groups",
                    "multi_eligible_archive_groups",
                )
            ],
        )
        print(
            f"Equal-magnitude index resets: {len(detail['equal_magnitude_index_resets'])}"
        )
        if not detail.get("grouping_available"):
            print(
                "Occurrence grouping unavailable: incomplete or inconsistent evidence."
            )
        for key, value in detail["quality"].items():
            if value:
                print(f"Quality issue: {key} = {value}")
        print(detail["interpretation"])
    precision = report.get("precision_comparison")
    if precision is None:
        return
    heading("OFFLINE PRECISION-PRESERVING HYPOTHESIS", color)
    print(f"Qualified paired archives: {precision['count']}")
    print(f"Changed archives: {precision['changed_archives']}")
    print(f"Retained uplifts: {precision['retained_uplifts']}")
    table(
        ("Reference", "Indexed MAE", "Precision MAE"),
        [
            (
                reference,
                cell(metrics["indexed_mph"]["mae"]),
                cell(metrics["precision_mph"]["mae"]),
            )
            for reference, metrics in precision["comparisons"].items()
        ],
    )
    print(precision["interpretation"])


def indexed_report(report, color):
    """Present indexed attribution and paired agreement in existing table style."""
    heading("INDEXED GUST ATTRIBUTION", color)
    all_rows = report["all_shadow"]
    qualified = report["qualified_matched"]
    rows = [
        ("Expected archives", report["expected_archives"], None),
        ("Available shadow archives", all_rows["archives"], qualified["archives"]),
        ("Missing shadow for matched", report["missing_shadow_for_matched"], None),
        (
            "Shadow without matched archive",
            report["shadow_without_matched_archive"],
            None,
        ),
    ]
    rows.extend(
        (
            name.title() + " reports",
            all_rows["report_counts"][name],
            qualified["report_counts"][name],
        )
        for name in ("eligible", "historical", "ambiguous", "invalid")
    )
    rows.extend(
        (name.replace("_", " ").capitalize(), all_rows[name], qualified[name])
        for name in (
            "historical_only_archives",
            "receiver_fallback_archives",
            "uplift_archives",
            "max_uplift_mph",
        )
    )
    pair_table(rows, ("All shadow", "Qualified matched"))
    table(
        ("Log quality", "Count"),
        [
            (key.replace("_", " "), cell(value))
            for key, value in report["log_quality"].items()
        ],
    )
    names = {
        "production_gust_mph": "Production archive",
        "candidate_gust_mph": "Candidate archive",
        "receiver_mph": "Candidate receiver",
        "indexed_mph": "Indexed hybrid",
    }
    for cohort, comparisons in report["agreement"].items():
        for comparison in comparisons.values():
            reference = comparison["reference"]
            heading(f"{cohort.upper()} — REFERENCE: {names[reference]}", color)
            print(
                f"Reference mean/peak (mph): {cell(comparison['reference_mean_mph'])}"
                f" / {cell(comparison['peak_reference_mph'])}"
            )
            table(
                ("Algorithm", "N", "Mean", "Peak", "MAE", "RMSE", "Bias", "Max abs"),
                [
                    (
                        names[key],
                        *(
                            cell(metrics[field])
                            for field in (
                                "count",
                                "mean_mph",
                                "peak_mph",
                                "mae",
                                "rmse",
                                "bias",
                                "max_abs",
                            )
                        ),
                    )
                    for key, metrics in comparison["algorithms"].items()
                ],
            )
            for key, reductions in comparison["reduction_vs"].items():
                print(
                    f"Indexed vs {names[key]}: MAE reduction {percent(reductions['mae'])}"
                    f"; RMSE reduction {percent(reductions['rmse'])}"
                )
    heading("QUALIFIED GUST AGREEMENT BY WIND STRENGTH", color)
    print(report["wind_strength_basis"])
    table(
        (
            "Band (mph)",
            "N",
            "Peak",
            "Prod MAE",
            "Indexed MAE",
            "Indexed RMSE",
            "MAE reduction",
        ),
        [
            (
                label,
                cell(item["agreement"]["count"]),
                cell(item["agreement"]["peak_reference_mph"]),
                cell(item["agreement"]["algorithms"]["production_gust_mph"]["mae"]),
                cell(item["agreement"]["algorithms"]["indexed_mph"]["mae"]),
                cell(item["agreement"]["algorithms"]["indexed_mph"]["rmse"]),
                percent(
                    item["agreement"]["reduction_vs"]["production_gust_mph"]["mae"]
                ),
            )
            for label, item in report["wind_strength"].items()
        ],
    )
    print(report["interpretation"])
    type9_report(report, color)


def print_table_report(
    report,
    detailed=False,
    color=None,
    timezone_name=None,
    labels=("Baseline", "Candidate"),
):
    """Render report data without changing the report or the source archives."""
    if color is None:
        color = sys.stdout.isatty()
    heading("RTL-DAVIS COMPARISON REPORT", color)
    print_window(report["window"], timezone_name, labels)
    print_summary(report, color, labels)
    coverage = report["coverage"]
    expected = coverage["expected"]
    heading("ARCHIVE COVERAGE", color)
    pair_table(
        [
            ("Expected records", expected, expected),
            (
                "Actual records",
                coverage["baseline_records"],
                coverage["candidate_records"],
            ),
            (
                "Missing records",
                coverage["baseline_missing"],
                coverage["candidate_missing"],
            ),
            (
                "Archive coverage",
                *(
                    (
                        percent(100 * coverage[label + "_records"] / expected)
                        if expected
                        else "N/A"
                    )
                    for label in ("baseline", "candidate")
                ),
            ),
        ],
        labels,
    )
    print(f"Matched records: {coverage['matched']} / {expected}")
    print(f"Both missing: {coverage['both_missing']}")
    print(
        f"Baseline only: {coverage['baseline_only']}  "
        f"Candidate only: {coverage['candidate_only']}"
    )
    rx = report["observations"]["rxCheckPercent"]
    heading("ARCHIVE RECEPTION", color)
    pair_table(
        [
            (
                key.capitalize() + " reception",
                *(
                    percent(rx[label].get(key), 3)
                    for label in ("baseline", "candidate")
                ),
            )
            for key in ("mean", "min", "max")
        ],
        labels,
    )
    matched = rx["matched"]
    print(
        f"Candidate better: {matched['candidate_better']}  "
        f"Baseline better: {matched['baseline_better']}  Equal: {matched['equal']}"
    )
    heading("WEATHER MEASUREMENT AGREEMENT (candidate minus baseline)", color)
    table(
        ("Observation", "Unit", "Count", "Bias", "MAE", "Max abs"),
        [
            (
                OBSERVATION_NAMES.get(field, field),
                item["unit"],
                cell(item["matched"]["count"]),
                *(
                    cell(item["matched"].get(key))
                    for key in ("bias", "mae", "max_abs_difference")
                ),
            )
            for field, item in report["observations"].items()
        ],
    )
    if "rf_diagnostics" in report:
        rf_report(report["rf_diagnostics"], color, labels)
    if "wind_validation" in report:
        wind_report(report["wind_validation"], color, labels)
    if "indexed_gust" in report:
        indexed_report(report["indexed_gust"], color)
    if detailed:
        for key, value in report.items():
            if key == "indexed_gust":
                continue  # Per-archive details are available in JSON and CSV.
            heading(f"DETAIL: {key.upper().replace('_', ' ')}", color)
            table(("Field", "Value"), flatten(value))
