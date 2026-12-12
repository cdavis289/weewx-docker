# Experimental RTL-Davis gust attribution #

The offline evaluator compares captured receiver maxima, unrestricted ISS
gusts and index-aware ISS gusts. It does not modify databases, live services
or driver packaging.

## Usage ##

```sh
python3 tools/test-rtldavis-gust-attribution.py
python3 tools/evaluate-rtldavis-gust-attribution.py captures \
  --archive-csv controlled.csv --json results.json
python3 tools/evaluate-rtldavis-gust-attribution.py captures \
  --boundary-offset 41 --skip-simulations --json offset-041.json
```

## Attribution hypothesis ##

The Type 9 index is treated as an age bucket of one minute. An ISS report
is eligible only if its full inferred occurrence window falls inside the
archive interval and the report was received by the archive cutoff.
Invalid or ambiguous reports do not contribute. The raw ISS gust and the
receiver maximum are compared; the corrected ISS variant is diagnostic.

The instantaneous calibration is derived from Candidate 7D commit
`82651ac1c2cc117dcd1d7f16871f0c81e83bc135`. The calibration code retains
its GPL-3.0-or-later licensing.

## Evidence and limitations ##

The controlled prototype replay reproduced five receiver peaks, retained
the 76 mph ISS report in the peak interval and excluded it from subsequent
intervals. A 300-offset sweep exercised archive boundaries, including
sparse edge intervals. The hypothesis remains experimental: these are
overlapping simulations of one artificial event, not independent weather
observations.

Capture coverage is a proxy, not a measurement of RF delivery. Packet-loss
trials remove entire captured frames. Repeated arrivals are retained
independently. Random losses are seeded and do not represent all RF loss
patterns. The archived rolling receiver maximum is not guaranteed to
match an exact archive interval. The optional archive CSV is a comparison
reference, not independent ground truth. Natural-weather validation and
gust direction attribution remain outstanding.
