"""Offline experimental Davis Type 9 gust attribution (GPL-3.0-or-later).

Wind calibration derived from rtldavis.py, copyright 2019 Matthew Wall,
Luc Heijst; copyright 2026 Manuel Hilgert; calibration thanks to kobuki.
Source: cdavis289/weewx-rtldavis-py, revision below.
No live services or archive writes.
"""

# Standard Python Libraries
import argparse
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import random

DECODER_REVISION = "82651ac1c2cc117dcd1d7f16871f0c81e83bc135"
TABLE = tuple(
    tuple(map(int, line.split()))
    for line in """0 1 4 8 12 16 20 24 28 32 36 40 44 48 52 56 60 64 68 72 76 80 84 88 92 96 100 104 108 112 116 120 124 127 128
1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
2 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
3 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 1 1 0 0 0
4 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 1 1 0 0 0
5 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 1 1 1 1 0 0 0 0 0 0 0 1 1 1 1 0 0
6 1 1 1 0 0 0 0 0 0 0 0 0 0 1 1 1 1 1 1 1 1 1 1 1 1 0 0 1 1 1 1 1 0 0
7 1 1 1 1 1 1 0 0 0 0 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 1 0 0
8 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 1 0 0
9 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 1 0 0
10 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 1 0 0
11 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 1 0 0
12 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 1 0 0
13 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 3 3 1 0 0
14 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 3 3 1 0 0
15 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 3 3 1 0 0
16 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 3 3 1 0 0
17 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 3 3 1 0 0
18 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 3 3 1 0 0
19 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 3 4 4 1 0 0
20 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 1 1 1 1 1 1 1 1 3 4 4 2 0 0
21 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 1 1 1 1 1 1 1 1 3 4 4 2 0 0
22 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 1 1 1 1 1 1 1 3 4 4 2 0 0
23 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 1 1 1 1 1 1 1 3 4 4 2 0 0
24 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 1 1 1 1 1 1 2 3 4 4 2 0 0
25 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 2 1 1 1 1 1 2 3 4 4 2 0 0
26 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 2 1 1 1 1 1 2 3 5 4 2 0 0
27 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 2 1 1 1 1 1 2 3 5 5 2 0 0
28 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 2 1 1 1 1 1 2 3 5 5 2 0 0
29 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 2 2 1 1 1 1 2 3 5 5 2 0 0
30 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 2 2 1 1 1 1 2 3 5 5 2 0 0
35 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 2 2 2 1 1 1 1 2 4 6 5 2 0 -1
40 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 2 2 2 1 1 1 1 2 4 6 6 2 0 -1
45 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 2 2 2 2 2 2 2 2 1 1 1 1 2 4 7 6 2 -1 -1
50 1 1 1 1 1 1 0 0 0 0 1 1 1 1 1 2 2 2 2 2 2 2 1 1 1 1 1 2 5 7 7 2 -1 -2
55 1 1 1 1 1 0 0 0 0 0 0 1 1 1 1 2 2 2 2 2 2 2 1 1 1 1 1 2 5 8 7 2 -1 -2
60 1 1 1 1 1 0 0 0 0 0 0 1 1 1 1 2 2 2 2 2 2 2 1 1 1 1 1 2 5 8 8 2 -1 -2
65 1 1 1 1 0 0 0 0 0 0 0 1 1 1 1 2 2 2 2 2 2 2 1 1 1 1 1 2 5 9 8 2 -2 -3
70 1 1 1 1 0 0 0 0 0 0 0 0 1 1 1 2 2 2 2 2 2 2 1 1 1 1 0 2 5 9 9 2 -2 -3
75 1 1 1 1 0 0 0 0 0 0 0 0 1 1 1 2 2 2 2 2 2 2 1 1 1 1 0 2 6 10 9 2 -2 -3
80 1 1 1 1 0 0 0 0 0 0 0 0 1 1 1 2 2 2 2 2 2 2 1 1 1 1 0 2 6 10 10 2 -2 -3
85 1 1 1 1 0 0 0 0 0 0 0 0 1 1 1 2 2 2 2 2 2 2 2 1 1 1 0 2 7 11 11 2 -3 -4
90 1 1 1 1 0 0 0 0 0 0 0 0 1 1 2 2 2 2 2 2 2 2 2 1 1 1 1 2 7 12 11 2 -3 -4
95 1 1 1 1 0 0 0 0 0 0 0 1 1 1 2 2 2 2 2 3 2 2 2 1 1 1 1 2 7 12 12 3 -3 -4
100 1 1 1 1 0 0 0 0 0 0 0 1 1 1 2 2 2 2 3 3 2 2 2 1 1 1 1 2 8 13 12 3 -3 -4
105 1 1 1 1 0 0 0 0 0 0 0 1 1 1 2 2 3 3 3 3 3 2 2 2 1 1 1 2 8 13 13 3 -3 -4
110 1 1 1 1 0 0 0 0 0 0 0 1 1 1 2 2 3 3 3 3 3 2 2 2 1 1 1 2 8 14 14 3 -3 -5
115 1 1 1 1 1 0 0 0 0 0 0 1 1 2 2 2 3 3 3 3 3 2 2 2 1 1 1 2 9 15 14 3 -3 -5
120 1 1 1 1 1 0 0 0 0 0 0 1 1 2 2 2 3 3 3 3 3 2 2 2 1 1 1 3 9 15 15 3 -4 -5
125 1 1 2 1 1 0 0 0 0 0 0 1 1 2 2 3 3 3 3 3 3 3 2 2 1 1 1 3 10 16 16 3 -4 -5
130 1 1 2 1 1 0 0 0 0 0 0 1 1 2 2 3 3 3 3 3 3 3 2 2 2 1 1 3 10 17 16 3 -4 -6
135 1 2 2 1 1 0 0 0 -1 0 0 1 1 2 2 3 3 3 3 4 3 3 2 2 2 1 1 3 10 17 17 4 -4 -6
140 1 2 2 1 1 0 0 0 -1 0 0 1 1 2 2 3 3 3 4 4 3 3 2 2 2 1 1 3 11 18 17 4 -4 -6
145 2 2 2 1 1 0 0 0 -1 0 0 1 1 2 2 3 3 4 4 4 3 3 3 2 2 1 1 3 11 19 18 4 -4 -6
150 2 2 2 1 1 0 0 -1 -1 0 0 1 1 2 3 3 4 4 4 4 4 3 3 2 2 1 1 3 12 19 19 4 -4 -6""".splitlines()
)


def calc_wind_speed_ec(raw_mph, raw_angle):
    """Interpolate the pinned driver calibration table."""
    if raw_mph < 3 or raw_mph > 150:
        return raw_mph
    angle = min(raw_angle, 256 - raw_angle)
    speeds = [row[0] for row in TABLE]
    angles = TABLE[0]
    s1 = next(i for i in range(1, len(speeds)) if speeds[i] >= raw_mph)
    a1 = next(i for i in range(1, len(angles)) if angles[i] >= angle)
    s0 = s1 if speeds[s1] == raw_mph else max(1, s1 - 1)
    a0 = a1 if angles[a1] == angle else max(1, a1 - 1)
    if a0 == a1 and angle != angles[a0]:
        a1 = a0 + 1
    if s0 == s1 and a0 == a1:
        return raw_mph + TABLE[s0][a0]
    if a0 == a1:
        return (
            raw_mph
            + TABLE[s0][a0]
            + (
                (raw_mph - speeds[s0])
                / float(speeds[s1] - speeds[s0])
                * (TABLE[s1][a0] - TABLE[s0][a0])
            )
        )
    if s0 == s1:
        return (
            raw_mph
            + TABLE[s1][a0]
            + (
                (angle - angles[a0])
                / float(angles[a1] - angles[a0])
                * (TABLE[s0][a1] - TABLE[s0][a0])
            )
        )
    dy0 = TABLE[s0][a0] + (
        (raw_mph - speeds[s0])
        / float(speeds[s1] - speeds[s0])
        * (TABLE[s1][a0] - TABLE[s0][a0])
    )
    dy1 = TABLE[s0][a1] + (
        (raw_mph - speeds[s0])
        / float(speeds[s1] - speeds[s0])
        * (TABLE[s1][a1] - TABLE[s0][a1])
    )
    return (
        raw_mph
        + dy0
        + ((angle - angles[a0]) / float(angles[a1] - angles[a0]) * (dy1 - dy0))
    )


def decode_speed(payload):
    """Decode instantaneous wind in fractional mph."""
    if len(payload) != 8 or payload[0] >> 4 not in (2, 4, 5, 6, 7, 8, 9, 10, 14):
        return None
    fraction = payload[4] >> 4 if payload[0] >> 4 == 9 else payload[5] & 15
    return round(calc_wind_speed_ec(payload[1], payload[2])) + fraction / 16


def interval_samples(frames, start, end):
    """Select decoded samples within an archive interval."""
    samples = []
    for frame in frames:
        timestamp = float(frame["timestamp"])
        if start < timestamp <= end:
            payload = bytes.fromhex(frame["payload_hex"])
            speed = decode_speed(payload)
            if speed is not None:
                samples.append((timestamp, speed, payload.hex()))
    return sorted(samples)


def coverage(samples, start, end):
    """Estimate capture coverage using the nominal three-second cadence."""
    times = [sample[0] for sample in samples]
    gaps = [b - a for a, b in zip([start] + times, times + [end])]
    return {
        "sample_count": len(times),
        "max_gap_seconds": max(gaps),
        "complete_proxy": (
            len(times) >= math.ceil((end - start) / 3 * 0.95) and max(gaps) <= 12
        ),
    }


def simulate(samples, valid, removed):
    """Drop entire RF arrivals, including associated Type 9 reports."""
    keys = {(samples[i][0], samples[i][2]) for i in removed}
    rx = max(
        (sample[1] for i, sample in enumerate(samples) if i not in removed),
        default=None,
    )
    iss = [
        report["gust"]
        for report in valid
        if (report["time"], report["payload"]) not in keys
    ]
    return {
        "receiver": rx,
        "indexed": max(([rx] if rx is not None else []) + iss, default=None),
    }


def summarize(results, reference):
    """Summarize simulated losses relative to the captured receiver maximum."""
    return {
        "trials": len(results),
        "receiver_below_reference": sum(
            r["receiver"] is None or r["receiver"] < reference for r in results
        ),
        "hybrid_below_reference": sum(
            r["indexed"] is None or r["indexed"] < reference for r in results
        ),
        "hybrid_above_receiver": sum(
            r["indexed"] is not None
            and (r["receiver"] is None or r["indexed"] > r["receiver"])
            for r in results
        ),
    }


def simulations(samples, valid, trials=2000):
    """Run targeted, consecutive and seeded random whole-frame losses."""
    if not samples:
        return {}
    rng = random.Random(729)  # nosec B311: reproducible experiment
    reference = max(s[1] for s in samples)
    ordered = sorted(range(len(samples)), key=lambda i: (-samples[i][1], samples[i][0]))
    targeted = [
        dict(drop=n, **simulate(samples, valid, set(ordered[:n])))
        for n in (0, 1, 2, 5, 10)
        if n <= len(samples)
    ]
    consecutive = [
        dict(
            drop=n,
            **summarize(
                [
                    simulate(samples, valid, set(range(i, i + n)))
                    for i in range(len(samples) - n + 1)
                ],
                reference,
            ),
        )
        for n in (1, 2, 5, 10)
    ]
    random_results = []
    for rate in (0.001, 0.005, 0.01, 0.02, 0.05):
        results = [
            simulate(
                samples,
                valid,
                {i for i in range(len(samples)) if rng.random() < rate},
            )
            for _ in range(trials)
        ]
        random_results.append(dict(rate=rate, **summarize(results, reference)))
    return {
        "reference_receiver": reference,
        "targeted": targeted,
        "consecutive": consecutive,
        "random": random_results,
    }


def load_frames(folder, channel):
    """Read captures and deduplicate overlapping copies, not RF arrivals."""
    frames = {}
    truncated = 0
    for path in sorted(folder.glob("*.json")):
        capture = json.loads(path.read_text(encoding="utf-8"))
        truncated += capture.get("truncated_frames", 0)
        for frame in capture["frames"]:
            payload = bytes.fromhex(frame["payload_hex"])
            if len(payload) != 8 or frame["channel"] != channel:
                continue
            if (payload[0] & 7) + 1 != channel:
                continue
            timestamp = float(frame["timestamp"])
            if not math.isfinite(timestamp):
                raise ValueError("Nonfinite frame timestamp")
            key = (timestamp, payload.hex())
            frames[key] = dict(frame, timestamp=timestamp, payload_hex=payload.hex())
    return sorted(frames.values(), key=lambda f: f["timestamp"]), truncated


def reports(frames):
    """Extract every distinct received Type 9 report."""
    result = []
    for frame in frames:
        payload = bytes.fromhex(frame["payload_hex"])
        if len(payload) != 8 or payload[0] >> 4 != 9:
            continue
        gust, index = payload[3], payload[5] >> 4
        if gust == index == 0:
            continue
        timestamp = float(frame["timestamp"])
        end = timestamp - index * 60
        result.append(
            dict(
                time=timestamp,
                gust=gust,
                index=index,
                corrected=round(calc_wind_speed_ec(gust, payload[2])),
                start=end - 60,
                end=end,
                payload=payload.hex(),
            )
        )
    return result


def eligible(report, start, end, available_until=None):
    """Require an entire inferred bucket and a report available by cutoff."""
    cutoff = end if available_until is None else min(end, available_until)
    return (
        0 <= report["index"] <= 9
        and report["time"] <= cutoff
        and report["start"] >= start
        and report["end"] <= end
        and 0 <= report["gust"] < 255
    )


def evaluate_interval(frames, rr, start, end, archive_rx=None):
    """Compare archive gust strategies without modifying the archive."""
    samples = interval_samples(frames, start, end)
    peak = max((sample[1] for sample in samples), default=None)
    rx = peak if archive_rx is None else archive_rx
    valid = [r for r in rr if eligible(r, start, end)]
    unrestricted = [
        r["gust"]
        for r in rr
        if start < r["time"] <= end and 0 <= r["index"] <= 9 and r["gust"] < 255
    ]

    def combine(values):
        return max(([rx] if rx is not None else []) + values, default=None)

    return dict(
        start=start,
        end=end,
        samples=len(samples),
        decoded_peak=peak,
        coverage=coverage(samples, start, end),
        receiver=rx,
        unrestricted=combine(unrestricted),
        indexed=combine([r["gust"] for r in valid]),
        indexed_corrected=combine([r["corrected"] for r in valid]),
        eligible_reports=len(valid),
        eligible_gust=max((r["gust"] for r in valid), default=None),
        boundary_ambiguous=sum(
            0 <= r["index"] <= 9
            and r["time"] <= end
            and r["start"] < end
            and r["end"] > start
            and not eligible(r, start, end)
            for r in rr
        ),
    )


def read_archive(path, interval):
    """Read exported US-unit archive rows."""
    archive = {}
    if path:
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                if int(row["usUnits"]) != 1 or int(row["interval"]) * 60 != interval:
                    raise ValueError("Archive units or interval mismatch")
                archive[int(row["dateTime"])] = row
    return archive


def archive_ends(frames, archive, interval, offset):
    """Return archive boundaries including the final partial interval."""
    if archive:
        return sorted(archive)
    first = math.floor((frames[0]["timestamp"] - offset) / interval) + 1
    last = math.ceil((frames[-1]["timestamp"] - offset) / interval)
    return range(first * interval + offset, (last + 1) * interval + offset, interval)


def optional_float(row, key):
    """Read a nullable CSV observation."""
    return float(row[key]) if row.get(key) else None


def replay(frames, rr, archive, interval, offset, truncated, skip_simulations):
    """Evaluate each archive interval and optional packet-loss scenarios."""
    output = []
    for end in archive_ends(frames, archive, interval, offset):
        start = end - interval
        row = archive.get(end, {})
        rx = optional_float(row, "windGust5Rx")
        result = evaluate_interval(frames, rr, start, end, rx)
        result["production"] = optional_float(row, "windGust")
        valid = [r for r in rr if eligible(r, start, end)]
        samples = interval_samples(frames, start, end)
        result["simulations"] = {} if skip_simulations else simulations(samples, valid)
        result["coverage"]["complete_proxy"] &= truncated == 0
        peak = result["decoded_peak"]
        result["archive_receiver_agreement"] = (
            None if rx is None else peak is not None and abs(rx - peak) < 1e-8
        )
        first = valid[0] if valid else None
        result["first_eligible_report_removed"] = evaluate_interval(
            frames, [r for r in rr if r is not first], start, end, rx
        )
        output.append(result)
    return output


def fmt(value):
    """Format nullable mph values."""
    return "-" if value is None else f"{value:.4f}"


def main():
    """Run the offline evaluator."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path)
    parser.add_argument("--archive-csv", type=Path)
    parser.add_argument("--channel", type=int, default=8)
    parser.add_argument("--interval", type=int, default=300)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--boundary-offset", type=int, default=0)
    parser.add_argument("--skip-simulations", action="store_true")
    args = parser.parse_args()
    if args.interval <= 0 or not 1 <= args.channel <= 8:
        parser.error("interval must be positive; channel must be 1–8")
    if args.archive_csv and args.boundary_offset:
        parser.error("boundary offset requires capture-only mode")
    frames, truncated = load_frames(args.captures, args.channel)
    if not frames:
        parser.error("no matching frames")
    rr = reports(frames)
    archive = read_archive(args.archive_csv, args.interval)
    output = replay(
        frames,
        rr,
        archive,
        args.interval,
        args.boundary_offset,
        truncated,
        args.skip_simulations,
    )
    print(f"Frames: {len(frames)}; Type 9 arrivals: {len(rr)}; truncated: {truncated}")
    print("Occurrence hypothesis: (report_time - (index+1)*60, report_time - index*60]")
    print(
        "Archive end UTC          samples  production   receiver  unrestricted    indexed"
    )
    for row in output:
        date = datetime.fromtimestamp(row["end"], timezone.utc)
        print(
            f"{date:%Y-%m-%d %H:%M:%S} {row['samples']:7} "
            f"{fmt(row['production']):>11} {fmt(row['receiver']):>10} "
            f"{fmt(row['unrestricted']):>13} {fmt(row['indexed']):>10}"
        )
        if not args.skip_simulations:
            print("  Loss sensitivity:", row["simulations"].get("targeted", []))
    if args.json:
        result = dict(
            decoder_revision=DECODER_REVISION,
            frames=len(frames),
            truncated_frames=truncated,
            reports=rr,
            intervals=output,
        )
        args.json.write_text(
            json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
