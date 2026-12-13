# Triggered wind sample capture analysis #

Candidate 9 diagnostic driver PR #19 emits schema v2 JSON captures for
coverage-qualified indexed uplifts incompatible with half-up rounding.

Run the offline analyzer against a saved capture:

```bash
python3 tools/analyze-wind-sample-capture.py capture.json --json analysis.json
```

The command prints JSON and optionally creates a new report without
overwriting existing evidence. Exit status 0 means archive reconstruction
checks passed, 1 means a reconstruction mismatch, and 2 means invalid
input or an I/O error. A successful reconciliation can still have warnings.

The analyzer reconstructs the target archive using the driver's
start-exclusive, end-inclusive timestamp boundaries. It compares sample
count, maximum, largest gap, attribution counts, occurrence windows and
eligible/indexed maxima against the original trigger. RF accepted events
join decoded frames by exact transmitter and monotonic timestamp.
Missed predictions use their expected visit time, not timeout delivery.
RF events without a decoded timestamp use an estimated UTC offset only
when the captured clock offsets span no more than one second.

Individual eligible ISS occurrence windows include overlapping sample
gaps and recorded missed predictions. Nearest-half-up, ceiling and floor
compatibility are advisory hypotheses. None establishes physical gust
identity or absolute wind accuracy.

Sequence gaps, incomplete capture history, clock discontinuity, RF
evictions and unmatched accepted events are reported explicitly. RF
coverage cannot be proven from absence of recorded misses. This tool
does not change the driver, archive database, image or experiment
acceptance policy.
