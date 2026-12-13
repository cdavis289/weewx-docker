"""Compare quantization hypotheses from a preserved indexed comparison report."""

# Standard Python Libraries
import argparse
import json
from pathlib import Path

# Third-Party Libraries
from rtldavis_quantization_analysis import analyze_quantization


def main():
    """Print descriptive paired metrics and optionally save a new JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("comparison", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    try:
        with args.comparison.open(encoding="utf-8") as stream:
            indexed = json.load(stream)["indexed_gust"]
        if not indexed["available"]:
            raise ValueError("Indexed shadow evidence unavailable")
        result = analyze_quantization(indexed["rows"])
        result["source_quality"] = indexed["log_quality"]
        result["type9_consistent"] = indexed["type9"]["consistent"]
        output = json.dumps(result, indent=2, allow_nan=False)
        if args.json:
            with args.json.open("x", encoding="utf-8") as stream:
                stream.write(output + "\n")
        print(output)
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        parser.exit(2, f"Quantization analysis failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
