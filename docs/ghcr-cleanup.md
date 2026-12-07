# Controlled GHCR cleanup #

The Container Retention workflow runs weekly on Sunday at 10:00 UTC in
read-only mode. Manual dispatch on develop supports dry-run, pilot (25),
routine (100), and bulk (2000). Apply requires the exact confirmation
string DELETE. No scheduled deletion is enabled.

Start with a successful dry run, then pilot 25, then routine 100 before
bulk cleanup. A maximum is a ceiling, not a target. The executor builds
a fresh plan and stops on inconsistent data or insufficient API budget.
It checks incoming references and defers cycles rather than guessing.
It checks package identity immediately before each deletion and verifies
remaining package versions, tags and manifest bytes after each batch.
A JSON Lines journal records attempts and confirmed deletions.

Live verification uses up to four independent read-only registry clients.
Each expected digest and tag is checked, and the API inventory and registry
tag list are checked before and after each sweep. Deletion is sequential.
When the authorized maximum is reached, one full global verification also
serves as the last batch verification. Earlier batches still require a full
package sweep before another batch may begin. Progress logs identify the
current phase, worker counts, REST budget and confirmed deletion count.
Parallel request throughput depends on registry response time and throttling;
errors still block further deletion.

The Build, Container Rescan and Container Retention workflows share a
queued concurrency group. This deliberately serializes these workflows.
Before any apply, wait for older workflow revisions to finish, and do
not run any external registry writers or manually modify package versions.
The shared group cannot coordinate writers outside this repository or
older workflow revisions. Apply checks current develop and active builds
at batch boundaries as an additional safeguard. Rescan has read-only package
permissions and is not an additional publisher guard; it remains in the
shared concurrency group.

The cache contains immutable manifest bytes only; the digest is checked
on every read. Mutable inventory, tags and referrers are always fetched.
Apply also verifies live manifest existence before deleting. A native
referrer probe remains necessary for each digest; a 404 is not proof of
repository-wide lack of support.

The workflow uses its GitHub token. The packages must grant the repository
admin access for deletion. A permission error stops the run; do not
replace the token with a broad personal access token as a workaround.
Large runs may stop at a rate budget or workflow timeout. Inspect the
journal and generate a fresh plan on the next run. Do not replay an old
deletion list. Never enable automatic deletion before live pilot review.

Successful deletes are paced with a two-second pause. API errors report only
sanitized status and numeric rate-limit fields. A failed write is never
retried automatically. If a mutation was attempted, recovery compares the
current package inventory against the expected state and the state with only
the pending target removed. It records a confirmed removal or confirmed
presence, rejects unrelated drift, and attempts a full live survivor sweep.
Rate-limited recovery reads wait at least 60 seconds or the indicated reset
or retry delay, up to ten minutes; longer delays defer recovery. Recovery
verification does not change a failed run into a successful one. Review the
journal and perform a fresh read-only audit and rescan before resuming.

Registry metadata verification is not a full image pull or cryptographic
signature verification. Preserve the explicit deployment pins, and run
the existing independent container rescan after the pilot.
