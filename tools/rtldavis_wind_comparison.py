"""Extended wind validation statistics for archived RTL-Davis observations."""

# Standard Python Libraries
import math
import statistics

WIND_FIELDS = {
    "windGust10": "mph",
    "windGust10Raw": "mph",
    "windGust5Rx": "mph",
    "windGust10Rx": "mph",
    "windGust10RxAtIss": "mph",
    "windGust10Age": "s",
    "windGust10Timestamp": "unix seconds",
    "windGust5RxSamples": "count",
    "windGust10RxSamples": "count",
    "windGust10RxSpan": "s",
    "windGust10RxSamplesAtIss": "count",
    "windGust10RxSpanAtIss": "s",
}
TOLERANCE = 1e-6


def errors(values):
    """Summarize signed errors relative to the aligned receiver."""
    return {
        "count": len(values),
        "bias": statistics.fmean(values) if values else None,
        "mae": statistics.fmean(map(abs, values)) if values else None,
        "rmse": math.sqrt(statistics.fmean(x * x for x in values)) if values else None,
        "max_abs": max(map(abs, values)) if values else None,
    }


def calibration(rows):
    """Compare raw and corrected gusts on exactly the same observations."""
    raw = [row["windGust10Raw"] - row["windGust10RxAtIss"] for row in rows]
    corrected = [row["windGust10"] - row["windGust10RxAtIss"] for row in rows]
    changes = [abs(a) - abs(b) for a, b in zip(raw, corrected)]
    return {
        "raw": errors(raw),
        "corrected": errors(corrected),
        "improved": sum(x > TOLERANCE for x in changes),
        "degraded": sum(x < -TOLERANCE for x in changes),
        "equal": sum(abs(x) <= TOLERANCE for x in changes),
    }


def corroborated_wind(rows, baseline, normalize):
    """Screen aligned peaks against independent receiver archive gusts.

    Match the ten-minute window ending at the ISS report, including the
    archive interval containing that report. This is corroboration, not
    calibrated ground truth. Missing reference evidence remains missing.
    """
    qualified = []
    excluded = 0
    missing = 0
    for row in rows:
        stamp = row["windGust10Timestamp"]
        references = [
            normalize("windGust", record.get("windGust"), record["usUnits"])
            for end, record in baseline.items()
            if stamp - 600 < end <= row["dateTime"]
        ]
        references = [
            value
            for value in references
            if value is not None and math.isfinite(value) and value >= 0
        ]
        if not references:
            missing += 1
            continue
        reference = max(references)
        peak = row["windGust10RxAtIss"]
        # Conservative screen: agreement within 5 mph or 25% of reference.
        if abs(peak - reference) > max(5.0, 0.25 * reference):
            excluded += 1
            continue
        qualified.append(row)
    return {
        "pairs": calibration(qualified),
        "aligned_peak_mph": max(
            (row["windGust10RxAtIss"] for row in qualified), default=None
        ),
        "excluded_disagreement": excluded,
        "missing_reference": missing,
        "interpretation": "Independent receiver agreement, not absolute accuracy.",
    }


def analyze(
    fields,
    records,
    normalize,
    describe,
    min_span=590,
    max_age=120,
    min_samples=180,
    baseline=None,
):
    """Summarize archived gust data and advisory quality-filtered pairs."""
    if (
        not math.isfinite(min_span)
        or not math.isfinite(max_age)
        or not 0 <= min_span <= 600
        or max_age < 0
        or min_samples < 0
    ):
        raise ValueError("Invalid wind validation thresholds")
    available = set(fields) & WIND_FIELDS.keys()
    rows = [
        {
            "dateTime": timestamp,
            **{
                field: normalize(field, record.get(field), record["usUnits"])
                for field in available
            },
        }
        for timestamp, record in sorted(records.items())
    ]
    summaries = {}
    for field, unit in WIND_FIELDS.items():
        values = [row[field] for row in rows if row.get(field) is not None]
        summaries[field] = {
            "unit": unit,
            "supported": field in available,
            "null": len(rows) - len(values) if field in available else None,
            **describe(values),
        }
    required = ("windGust10", "windGust10Raw", "windGust10RxAtIss")
    pairs = [
        row
        for row in rows
        if all(row.get(field) is not None for field in required)
        and all(row[field] >= 0 for field in required)
    ]
    quality = {
        "missing_metadata": 0,
        "short_history": 0,
        "low_sample_count": 0,
        "stale_or_negative_age": 0,
        "invalid_timestamp": 0,
    }
    filtered = []
    metadata = (
        "windGust10Age",
        "windGust10Timestamp",
        "windGust10RxSpanAtIss",
        "windGust10RxSamplesAtIss",
    )
    for row in pairs:
        if any(row.get(field) is None for field in metadata):
            quality["missing_metadata"] += 1
            continue
        failures = {
            "short_history": not min_span <= row["windGust10RxSpanAtIss"] <= 600,
            "low_sample_count": row["windGust10RxSamplesAtIss"] < min_samples,
            "stale_or_negative_age": not 0 <= row["windGust10Age"] <= max_age,
            "invalid_timestamp": not 0 < row["windGust10Timestamp"] <= row["dateTime"],
        }
        for reason, failed in failures.items():
            quality[reason] += int(failed)
        if not any(failures.values()):
            filtered.append(row)
    # A repeated ISS report is not a new independent calibration observation.
    unique = {}
    for row in filtered:
        unique.setdefault(row["windGust10Timestamp"], row)
    alignment = [
        row["windGust10Rx"] - row["windGust10RxAtIss"]
        for row in rows
        if row.get("windGust10Rx") is not None
        and row.get("windGust10RxAtIss") is not None
    ]
    age_residuals = [
        row["dateTime"] - row["windGust10Timestamp"] - row["windGust10Age"]
        for row in rows
        if row.get("windGust10Timestamp") is not None
        and row.get("windGust10Age") is not None
    ]
    return {
        "available": bool(available),
        "archive_records": len(rows),
        "fields": summaries,
        "thresholds": {
            "min_history_span_seconds": min_span,
            "max_iss_age_seconds": max_age,
            "min_iss_aligned_samples": min_samples,
        },
        "all_pairs": calibration(pairs),
        "quality_filtered": calibration(filtered),
        "unique_qualified_iss_reports": calibration(list(unique.values())),
        "unique_qualified_aligned_peak_mph": max(
            (row["windGust10RxAtIss"] for row in unique.values()), default=None
        ),
        "corroborated": (
            corroborated_wind(list(unique.values()), baseline, normalize)
            if baseline is not None
            else None
        ),
        "repeated_qualified_reports": len(filtered) - len(unique),
        "excluded_pairs": len(pairs) - len(filtered),
        "quality_flags": quality,
        "current_minus_aligned_receiver": errors(alignment),
        "archive_end_minus_iss_timestamp_minus_age_seconds": describe(age_residuals),
    }
