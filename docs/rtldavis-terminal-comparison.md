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
Local timestamps use the executing host's timezone. ANSI heading
styling is used only for interactive terminals.

The detailed output includes all report fields, including data paths.
Review it before sharing externally.
