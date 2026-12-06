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

Registry metadata verification is not a full image pull or cryptographic
signature verification. Preserve the explicit deployment pins, and run
the existing independent container rescan after the pilot.
