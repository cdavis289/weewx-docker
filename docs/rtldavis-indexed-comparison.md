# Natural-weather indexed gust comparison #

Extend the existing read-only archive and RF comparison with `--indexed-gust`
and `--candidate-log`. Use full Docker timestamped logs, including archive
delivery after the requested end. The shadow is joined on its embedded
archive end, not the log delivery time. The window is start-exclusive and
end-inclusive for complete archive intervals.

Example:

```bash
python3 tools/compare-rtldavis.py \
    --baseline /path/to/production.sdb \
    --candidate /path/to/candidate.sdb \
    --start 2026-12-12T00:30:00Z \
    --baseline-log /path/to/production.log \
    --candidate-log /path/to/candidate.log \
    --wind-validation --indexed-gust \
    --timezone America/Los_Angeles --json /path/to/new-report.json
```

The existing archive, RF and ten-minute calibration reports are unchanged.
The indexed extension adds counts, coverage, exact matched rows, and MAE,
RMSE, bias and maximum absolute difference on common nonmissing samples.
Qualified comparisons require the observer coverage proxy and both archive
RX percentages at least 95% (configurable with `--indexed-min-rx`).
This threshold is advisory, not an acceptance rule. Missing logs are not
zero observations; conflicting duplicate archive ends are excluded and
reported. Malformed shadow lines are counted across the supplied log.

Candidate receiver maxima and production archive gusts are comparison
references, not independent calibrated truth. The indexed algorithm uses
the candidate receiver maximum itself; agreement with that reference
cannot alone establish superiority. Uplifts are potential recoveries;
historical report counts are not unique gust events. Existing ten-minute
raw/corrected magnitude metrics are separate from five-minute attribution.
The minute-based rolling shadow is not treated as an exact archive value.
No container control, database writes or automatic promotion is performed.

## Extended reports ##

Use `--indexed-csv /path/to/new-intervals.csv` for exact joined rows.
The terminal includes mean/peak gusts and paired errors, relative MAE/RMSE
reductions (undefined when reference error is effectively zero), and qualified
receiver-maximum bands: [0,10), [10,15), [15,20), [20,30), and 30+ mph.
Negative reduction means increased disagreement. Band counts and metric
sample counts may differ when archive values are missing.

For preserved evidence use `run-rtldavis-experiment.py --indexed-gust`
with the existing receiver and window arguments. The optional version-1
configuration key `indexed_gust: true` enables the indexed section in
the evaluator. Collection retains indexed messages and requests up to
60 seconds of additional candidate log delivery time; evaluation still
uses the original archive window. Run after the archive has been emitted.
Missing evidence remains visible. The existing wind acceptance section
continues to assess magnitude correction separately; indexed evidence
checks assess completeness and malformed/conflicting logs, not accuracy.
Use existing `compare-rtldavis-progress.py --report ... --report ...`
on the resulting manifested report directories for cumulative indexed
counts and agreement. Old reports remain supported.
