"""Compare WeeWX SQLite archives without modifying the source databases."""

# Standard Python Libraries
import argparse
from contextlib import closing
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import statistics
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

FIELDS = {
    "rxCheckPercent": "%",
    "outTemp": "degF",
    "outHumidity": "%",
    "barometer": "inHg",
    "pressure": "inHg",
    "windSpeed": "mph",
    "windGust": "mph",
    "windDir": "degrees",
    "windGustDir": "degrees",
    "rain": "in",
    "rainRate": "in/h",
    "radiation": "W/m2",
    "UV": "index",
}
REQUIRED = {"dateTime", "usUnits", "interval"}
DIRECTIONS = {"windDir", "windGustDir"}


def parse_time(value):
    """Parse an ISO timestamp with an explicit UTC offset."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("Timestamps must include a UTC offset")
    return parsed.timestamp()


def utc(timestamp):
    """Format a Unix timestamp in UTC."""
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def open_archive(path):
    """Open an existing archive in SQLite read-only mode."""
    connection = sqlite3.connect(
        Path(path).resolve(strict=True).as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def read_archive(connection, start, end, interval, extra_fields=()):
    """Read the requested window and validate its archive metadata."""
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(archive)")}
    if REQUIRED - columns:
        raise ValueError("Missing required archive metadata columns")
    fields = [field for field in (*FIELDS, *extra_fields) if field in columns]
    # All identifiers originate from the fixed internal allowlist.
    selection = ", ".join(["dateTime", "usUnits", "interval", *fields])
    records = {}
    for row in connection.execute(
        f"SELECT {selection} FROM archive WHERE dateTime > ? AND dateTime <= ? "  # nosec B608
        "ORDER BY dateTime",
        (start, end),
    ):
        timestamp = row["dateTime"]
        if (
            not isinstance(timestamp, int)
            or timestamp % (interval * 60)
            or row["interval"] != interval
        ):
            raise ValueError(f"Incompatible archive interval at {timestamp}")
        if row["usUnits"] not in (1, 16, 17):
            raise ValueError(f"Unsupported unit system at {timestamp}")
        if timestamp in records:
            raise ValueError(f"Duplicate archive timestamp: {timestamp}")
        records[timestamp] = dict(row)
    return fields, records


def normalize(field, value, units):
    """Convert supported observations into US units."""
    if value is None:
        return None
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Invalid numeric observation: {field}")
    if units == 1:
        return float(value)
    if field == "outTemp":
        return value * 9 / 5 + 32
    if field in {"barometer", "pressure"}:
        return value / 33.8638866667
    if field in {
        "windSpeed",
        "windGust",
        "windGust10",
        "windGust10Raw",
        "windGust5Rx",
        "windGust10Rx",
        "windGust10RxAtIss",
    }:
        return value * (0.621371192237 if units == 16 else 2.23693629205)
    if field in {"rain", "rainRate"}:
        return value / (2.54 if units == 16 else 25.4)
    return float(value)


def percentile(values, fraction):
    """Calculate a linearly interpolated sample percentile."""
    ordered = sorted(values)
    index = (len(ordered) - 1) * fraction
    lower = math.floor(index)
    upper = math.ceil(index)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)


def describe(values):
    """Summarize available numeric values without replacing NULL with zero."""
    result = {"count": len(values)}
    for key in ("mean", "min", "max", "median", "p05", "p95"):
        result[key] = None
    if values:
        result.update(
            mean=statistics.fmean(values),
            min=min(values),
            max=max(values),
            median=statistics.median(values),
            p05=percentile(values, 0.05),
            p95=percentile(values, 0.95),
        )
    return result


def field_values(fields, records, field):
    """Extract normalized values, retaining NULLs for present records."""
    if field not in fields:
        return None
    return {
        timestamp: normalize(field, row[field], row["usUnits"])
        for timestamp, row in records.items()
    }


def difference(field, baseline, candidate):
    """Calculate candidate minus baseline, wrapping circular directions."""
    delta = candidate - baseline
    if field in DIRECTIONS:
        return (delta + 180) % 360 - 180
    return delta


def compare_field(field, baseline, candidate):
    """Summarize individual observations and matched non-NULL pairs."""
    result = {"unit": FIELDS[field]}
    for label, values in (("baseline", baseline), ("candidate", candidate)):
        result[label] = {
            "supported": values is not None,
            "null": (
                None
                if values is None
                else sum(value is None for value in values.values())
            ),
            **describe(
                []
                if values is None
                else [value for value in values.values() if value is not None]
            ),
        }
    pairs = []
    if baseline is not None and candidate is not None:
        pairs = [
            (baseline[timestamp], candidate[timestamp])
            for timestamp in sorted(baseline.keys() & candidate.keys())
            if baseline[timestamp] is not None and candidate[timestamp] is not None
        ]
    deltas = [difference(field, a, b) for a, b in pairs]
    result["matched"] = {
        "count": len(pairs),
        "baseline_mean": statistics.fmean(a for a, _ in pairs) if pairs else None,
        "candidate_mean": statistics.fmean(b for _, b in pairs) if pairs else None,
        "bias": statistics.fmean(deltas) if deltas else None,
        "mae": statistics.fmean(map(abs, deltas)) if deltas else None,
        "max_abs_difference": max(map(abs, deltas)) if deltas else None,
    }
    if field in DIRECTIONS:
        # Linear means are not meaningful for absolute compass bearings.
        for label in ("baseline", "candidate"):
            for key in ("mean", "median", "p05", "p95"):
                result[label][key] = None
        for key in ("baseline_mean", "candidate_mean"):
            result["matched"][key] = None
    if field == "rxCheckPercent":
        tolerance = 1e-6
        result["matched"].update(
            candidate_better=sum(delta > tolerance for delta in deltas),
            baseline_better=sum(delta < -tolerance for delta in deltas),
            equal=sum(abs(delta) <= tolerance for delta in deltas),
            tolerance=tolerance,
        )
    return result


def compare(
    baseline_path,
    candidate_path,
    start,
    end,
    interval,
    *,
    wind_validation=False,
    min_history_span=590,
    max_iss_age=120,
    min_iss_samples=180,
    indexed_log=None,
    indexed_min_rx=95.0,
):
    """Compare complete archive intervals inside the requested time window."""
    if Path(baseline_path).samefile(candidate_path):
        raise ValueError("Baseline and candidate must be different databases")
    step = interval * 60
    if step <= 0 or end <= start:
        raise ValueError("Invalid time window or archive interval")
    # Archive timestamps represent the END of each interval.
    aligned_start = math.ceil(start / step) * step
    aligned_end = math.floor(end / step) * step
    expected = (aligned_end - aligned_start) // step
    if expected <= 0:
        raise ValueError("No complete intervals in the requested window")
    extra_fields = ()
    if wind_validation:
        # Third-Party Libraries
        from rtldavis_wind_comparison import WIND_FIELDS

        extra_fields = tuple(WIND_FIELDS)
    with (
        closing(open_archive(baseline_path)) as baseline_db,
        closing(open_archive(candidate_path)) as candidate_db,
    ):
        baseline_fields, baseline = read_archive(
            baseline_db, aligned_start, aligned_end, interval, extra_fields
        )
        candidate_fields, candidate = read_archive(
            candidate_db, aligned_start, aligned_end, interval, extra_fields
        )
    common = baseline.keys() & candidate.keys()
    report = {
        "window": {
            "requested_start": utc(start),
            "requested_end": utc(end),
            "first_archive_end": utc(aligned_start + step),
            "last_archive_end": utc(aligned_end),
            "interval_minutes": interval,
        },
        "archives": {
            "baseline": str(Path(baseline_path).resolve()),
            "candidate": str(Path(candidate_path).resolve()),
        },
        "coverage": {
            "expected": expected,
            "baseline_records": len(baseline),
            "candidate_records": len(candidate),
            "matched": len(common),
            "baseline_missing": expected - len(baseline),
            "candidate_missing": expected - len(candidate),
            "both_missing": expected - len(baseline.keys() | candidate.keys()),
            "baseline_only": len(baseline.keys() - candidate.keys()),
            "candidate_only": len(candidate.keys() - baseline.keys()),
        },
        "observations": {
            field: compare_field(
                field,
                field_values(baseline_fields, baseline, field),
                field_values(candidate_fields, candidate, field),
            )
            for field in FIELDS
        },
    }
    if wind_validation:
        # Third-Party Libraries
        from rtldavis_wind_comparison import analyze

        report["wind_validation"] = {
            label: analyze(
                fields,
                records,
                normalize,
                describe,
                min_span=min_history_span,
                max_age=max_iss_age,
                min_samples=min_iss_samples,
                baseline=baseline if label == "candidate" else None,
            )
            for label, fields, records in (
                ("baseline", baseline_fields, baseline),
                ("candidate", candidate_fields, candidate),
            )
        }
    if indexed_log is not None:
        # Third-Party Libraries
        from rtldavis_indexed_comparison import analyze as analyze_indexed

        report["indexed_gust"] = analyze_indexed(
            indexed_log,
            aligned_start,
            aligned_end,
            step,
            baseline,
            candidate,
            normalize,
            indexed_min_rx,
        )
    return report


def latest_common_end(baseline, candidate):
    """Use the earlier latest archive timestamp, not the wall clock."""
    latest = []
    for path in (baseline, candidate):
        with closing(open_archive(path)) as connection:
            value = connection.execute("SELECT MAX(dateTime) FROM archive").fetchone()[
                0
            ]
        if value is None:
            raise ValueError(f"Empty archive: {path}")
        latest.append(value)
    return min(latest)


def fmt(value):
    """Format a numeric value or missing-data marker."""
    return "n/a" if value is None else f"{value:.4f}"


def print_legacy_report(report):
    """Print a concise console summary."""
    print("=== RTL-Davis archive comparison ===")
    for key, value in report["window"].items():
        print(f"{key}: {value}")
    print("\n=== Archive coverage ===")
    for key, value in report["coverage"].items():
        print(f"{key}: {value}")
    print("\n=== Matched observations (candidate minus baseline) ===")
    for field, item in report["observations"].items():
        matched = item["matched"]
        print(
            f"{field} [{item['unit']}]: n={matched['count']} "
            f"bias={fmt(matched['bias'])} MAE={fmt(matched['mae'])} "
            f"max_abs={fmt(matched['max_abs_difference'])}"
        )
    rx = report["observations"]["rxCheckPercent"]
    print("\n=== Receiver coverage ===")
    for label in ("baseline", "candidate"):
        print(f"{label}: {json.dumps(rx[label])}")
    print(f"Matched: {json.dumps(rx['matched'])}")
    if "wind_validation" in report:
        print("\n=== Extended wind validation (mph) ===")
        for label, result in report["wind_validation"].items():
            print(f"{label}:")
            if not result["available"]:
                print("  Extended archive fields unavailable")
                continue
            for key in (
                "all_pairs",
                "quality_filtered",
                "unique_qualified_iss_reports",
                "repeated_qualified_reports",
                "excluded_pairs",
                "quality_flags",
                "corroborated",
                "current_minus_aligned_receiver",
                "archive_end_minus_iss_timestamp_minus_age_seconds",
            ):
                print(f"  {key}: {json.dumps(result[key])}")
            for field, summary in result["fields"].items():
                print(f"  {field}: {json.dumps(summary)}")

    if "rf_diagnostics" in report:
        print("\n=== RF diagnostic summaries ===")
        for label, result in report["rf_diagnostics"].items():
            print(f"{label}:")
            log = result["log"]
            if not log["available"]:
                print("  RF log observations unavailable")
            for group, summary in log["groups"].items():
                print(f"  {group}: {json.dumps(summary)}")
            metadata = {key: value for key, value in log.items() if key != "groups"}
            print(f"  log_metadata: {json.dumps(metadata)}")
            print(f"  retained_captures: {json.dumps(result['captures'])}")


def print_report(
    report, output_format="table", timezone_name=None, labels=("Baseline", "Candidate")
):
    """Select a console presentation without changing exported data."""
    if output_format == "legacy":
        print_legacy_report(report)
        if "indexed_gust" in report:
            # Third-Party Libraries
            from rtldavis_terminal_report import indexed_report

            indexed_report(report["indexed_gust"], False)
        return
    # Third-Party Libraries
    from rtldavis_terminal_report import print_table_report

    print_table_report(
        report,
        detailed=output_format == "detailed",
        timezone_name=timezone_name,
        labels=labels,
    )


def add_rf_report(
    report,
    baseline_log=None,
    candidate_log=None,
    baseline_data_dir=None,
    candidate_data_dir=None,
):
    """Attach optional RF summaries using the complete archive window."""
    # Third-Party Libraries
    from rtldavis_rf_comparison import analyze_log, capture_inventory

    window = report["window"]
    start = parse_time(window["first_archive_end"]) - window["interval_minutes"] * 60
    end = parse_time(window["last_archive_end"])
    report["rf_diagnostics"] = {
        label: {
            "log": analyze_log(log, start, end),
            "captures": capture_inventory(data_dir, start, end),
        }
        for label, log, data_dir in (
            ("baseline", baseline_log, baseline_data_dir),
            ("candidate", candidate_log, candidate_data_dir),
        )
    }


def write_csv(path, report):
    """Export observation summaries, refusing to overwrite existing files."""
    with Path(path).open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "field",
                "unit",
                "baseline_supported",
                "candidate_supported",
                "baseline_null",
                "candidate_null",
                "matched_count",
                "baseline_matched_mean",
                "candidate_matched_mean",
                "bias",
                "mae",
                "max_abs_difference",
            ]
        )
        for field, item in report["observations"].items():
            matched = item["matched"]
            writer.writerow(
                [
                    field,
                    item["unit"],
                    item["baseline"]["supported"],
                    item["candidate"]["supported"],
                    item["baseline"]["null"],
                    item["candidate"]["null"],
                    matched["count"],
                    matched["baseline_mean"],
                    matched["candidate_mean"],
                    matched["bias"],
                    matched["mae"],
                    matched["max_abs_difference"],
                ]
            )


def main():
    """Parse inputs and produce a read-only comparison report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--start", type=parse_time)
    group.add_argument("--hours", type=float)
    parser.add_argument("--end", type=parse_time)
    parser.add_argument("--interval", type=int, default=5)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--csv", type=Path)
    parser.add_argument(
        "--format",
        choices=("table", "detailed", "legacy"),
        default="table",
        help="Console output style (default: table; exports unchanged)",
    )
    parser.add_argument("--timezone", help="IANA timezone for display (default: host)")
    parser.add_argument("--baseline-label", default="Baseline")
    parser.add_argument("--candidate-label", default="Candidate")
    parser.add_argument("--wind-validation", action="store_true")
    parser.add_argument("--min-history-span", type=float, default=590)
    parser.add_argument("--max-iss-age", type=float, default=120)
    parser.add_argument("--min-iss-samples", type=int, default=180)
    parser.add_argument("--baseline-log", type=Path)
    parser.add_argument("--candidate-log", type=Path)
    parser.add_argument("--indexed-gust", action="store_true")
    parser.add_argument("--indexed-csv", type=Path)
    parser.add_argument("--indexed-min-rx", type=float, default=95.0)
    parser.add_argument("--baseline-data-dir", type=Path)
    parser.add_argument("--candidate-data-dir", type=Path)
    args = parser.parse_args()
    try:
        if args.indexed_csv and not args.indexed_gust:
            raise ValueError("--indexed-csv requires --indexed-gust")
        if args.indexed_gust and args.candidate_log is None:
            raise ValueError("--indexed-gust requires --candidate-log")
        if args.timezone:
            ZoneInfo(args.timezone)
        end = args.end
        if end is None:
            end = latest_common_end(args.baseline, args.candidate)
        start = args.start
        if args.hours is not None:
            if not math.isfinite(args.hours) or args.hours <= 0:
                raise ValueError("Hours must be positive and finite")
            start = end - args.hours * 3600
        report = compare(
            args.baseline,
            args.candidate,
            start,
            end,
            args.interval,
            wind_validation=args.wind_validation,
            min_history_span=args.min_history_span,
            max_iss_age=args.max_iss_age,
            min_iss_samples=args.min_iss_samples,
            indexed_log=args.candidate_log if args.indexed_gust else None,
            indexed_min_rx=args.indexed_min_rx,
        )
        if any(
            (
                args.baseline_log,
                args.candidate_log,
                args.baseline_data_dir,
                args.candidate_data_dir,
            )
        ):
            add_rf_report(
                report,
                args.baseline_log,
                args.candidate_log,
                args.baseline_data_dir,
                args.candidate_data_dir,
            )
        print_report(
            report,
            args.format,
            args.timezone,
            (args.baseline_label, args.candidate_label),
        )
        if args.indexed_csv:
            # Third-Party Libraries
            from rtldavis_indexed_comparison import write_interval_csv

            write_interval_csv(args.indexed_csv, report["indexed_gust"])
        if args.json:
            with args.json.open("x", encoding="utf-8") as stream:
                json.dump(report, stream, indent=2, allow_nan=False)
                stream.write("\n")
        if args.csv:
            write_csv(args.csv, report)
    except (
        OSError,
        ValueError,
        OverflowError,
        sqlite3.Error,
        ZoneInfoNotFoundError,
    ) as error:
        parser.exit(1, f"Comparison failed: {error}\n")


if __name__ == "__main__":
    main()
