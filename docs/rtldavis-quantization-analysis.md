# Cumulative ISS quantization analysis

Compare three whole-mph hypotheses using an existing indexed comparison
report, including qualified archives where the eligible ISS maximum is
above, equal to or below the receiver maximum.

```bash
python3 tools/analyze-rtldavis-quantization.py comparison.json --json quantization.json
```

The optional output is created exclusively; existing files are never
overwritten. The analysis includes the same eligible archive pairs for
nearest-half-up, ceiling and floor predictions, with compatibility counts,
percentages, signed residual metrics and direction counts. It stratifies
by ISS/receiver relation and receiver speed (0–2, 2–5, 5–10, 10–15,
15–25 and 25+ mph; lower inclusive). No-report, invalid and unqualified
archives are counted separately, not treated as zero gusts. Empty strata
have no compatibility percentage. Source log quality and Type 9
reconciliation status accompany the results.

Archive maxima need not represent the same physical gust. Repeated ISS
reports may be dependent, and the selected eligible maximum is not a
random sample of the transmitter's measurements. These descriptive
comparisons cannot establish the actual quantization method, even if one
hypothesis has a higher compatibility rate. No driver selection,
configuration, image or acceptance policy changes are made.
