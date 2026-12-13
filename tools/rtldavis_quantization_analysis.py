"""Compare advisory ISS quantization hypotheses on identical archive pairs."""

# Standard Python Libraries
from collections import Counter
import math

# Third-Party Libraries
from rtldavis_type9_analysis import number, rounding_compatible
from rtldavis_wind_comparison import errors

POLICIES = ("nearest_half_up", "ceiling", "floor")
BANDS = ((0, 2), (2, 5), (5, 10), (10, 15), (15, 25), (25, None))


def predictions(receiver):
    """Return hypothesized whole-mph values from the same receiver peak."""
    return {
        "nearest_half_up": math.floor(receiver + 0.5),
        "ceiling": math.ceil(receiver),
        "floor": math.floor(receiver),
    }


def summarize(rows):
    """Report paired counts, compatibility and signed residuals."""
    result = {"pairs": len(rows), "relations": dict(Counter(r["relation"] for r in rows))}
    for policy in POLICIES:
        residuals = [r["predictions"][policy] - r["iss_mph"] for r in rows]
        compatible = sum(r["compatible"][policy] for r in rows)
        result[policy] = {
            "compatible": compatible,
            "compatible_percent": 100 * compatible / len(rows) if rows else None,
            "predicted_below_iss": sum(v < -1e-9 for v in residuals),
            "predicted_above_iss": sum(v > 1e-9 for v in residuals),
            **errors(residuals),
        }
    return result


def analyze_quantization(rows):
    """Use every qualified eligible pair, including equal and lower ISS values."""
    exclusions = Counter()
    paired = []
    seen = set()
    for row in rows:
        end = row["archive_end"]
        if not number(end) or end in seen:
            raise ValueError("Invalid or duplicate archive boundary")
        seen.add(end)
        if row["qualified"] is not True:
            exclusions["unqualified"] += 1
            continue
        receiver, iss = row.get("receiver_mph"), row.get("eligible_iss_mph")
        if not number(receiver):
            exclusions["invalid_receiver"] += 1
            continue
        if iss is None:
            exclusions["no_eligible_iss"] += 1
            continue
        if not number(iss) or iss >= 255:
            exclusions["invalid_iss"] += 1
            continue
        predicted = predictions(receiver)
        compatible = {
            key: math.isclose(value, iss, rel_tol=0, abs_tol=1e-9)
            for key, value in predicted.items()
        }
        compatible["nearest_half_up"] = rounding_compatible(receiver, iss)
        relation = (
            "equal"
            if math.isclose(receiver, iss, rel_tol=0, abs_tol=1e-9)
            else "iss_above" if iss > receiver else "iss_below"
        )
        paired.append(
            {
                "archive_end": end,
                "receiver_mph": receiver,
                "iss_mph": iss,
                "relation": relation,
                "predictions": predicted,
                "compatible": compatible,
            }
        )
    groups = {
        f"{low}-{high}" if high is not None else f"{low}+": summarize(
            [
                row
                for row in paired
                if row["receiver_mph"] >= low
                and (high is None or row["receiver_mph"] < high)
            ]
        )
        for low, high in BANDS
    }
    return {
        "input_archives": len(rows),
        "excluded": dict(exclusions),
        "all_pairs": summarize(paired),
        "by_relation": {
            label: summarize([row for row in paired if row["relation"] == label])
            for label in ("iss_above", "equal", "iss_below")
        },
        "by_receiver_speed_mph": groups,
        "compatibility_patterns": dict(
            Counter(
                "+".join(key for key in POLICIES if row["compatible"][key]) or "none"
                for row in paired
            )
        ),
        "rows": paired,
        "interpretation": (
            "Archive maxima are not matched physical gust events. Eligible ISS "
            "reports need not describe the receiver maximum, and repeated reports "
            "may be dependent. Compatibility is descriptive, not proof of ISS "
            "quantization or absolute accuracy. No-report archives are excluded "
            "from paired metrics and counted separately."
        ),
    }
