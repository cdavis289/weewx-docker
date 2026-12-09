# RTL-Davis terminal comparison output #

The archive comparison command defaults to readable terminal tables.
Existing commands need no changes. Use `--format detailed` for the
summary plus all scalar report fields, or `--format legacy` for the
previous console format. JSON and CSV exports are unchanged.

To save the readable report as well as viewing it, append
`| tee "$REPORT/comparison.txt"` to the existing comparison command.
In Bash, enable `set -o pipefail` so a comparison failure is not masked
by a successful tee command.

The table distinguishes unavailable values (N/A) from measured zeros.
RF counters describe complete nominal log intervals, which can cover
less time than the archive window. Gust error reductions are derived
from the reported matched statistics and are undefined if raw error
is zero. The selected gust may be raw if correction is disabled.
Local timestamps default to the executing host's timezone. Override
with `--timezone America/Los_Angeles`, and customize table headings
with `--baseline-label Production --candidate-label 'Candidate 7D'`.
These options affect presentation only; legacy output remains unchanged.
ANSI heading styling is used only for interactive terminals.

The summary uses matched reception differences in percentage points.
Wind history and sample statistics describe all available archive values,
not just unique qualified pairs. Timestamp residuals display six decimal
places. Empty wind observations are summarized rather than printed as
empty tables.

The detailed output includes all report fields, including data paths.
Review it before sharing externally.
