"""Analyze a diagnostic wind sample capture without modifying source evidence."""

# Standard Python Libraries
import argparse
import json
from pathlib import Path

# Third-Party Libraries
from rtldavis_wind_sample_analysis import analyze_capture


def main():
    """Print an audit and optionally save a new JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    try:
        with args.capture.open(encoding="utf-8") as stream:
            result = analyze_capture(json.load(stream))
        output = json.dumps(result, indent=2, allow_nan=False)
        if args.json:
            with args.json.open("x", encoding="utf-8") as stream:
                stream.write(output + "\n")
        print(output)
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        parser.exit(2, f"Capture analysis failed: {exc}\n")
    return 0 if result["reconciled"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
