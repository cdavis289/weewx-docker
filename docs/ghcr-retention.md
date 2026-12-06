# GHCR retention audit #

The retention auditor is **read-only**. It does not delete package versions,
remove tags, modify releases, pull image layers, or change running containers.
It is scoped to the three public WeeWX GHCR packages owned by cdavis289.

## Run the audit ##

Use an authenticated GitHub CLI with package read access and Python 3.11 or
newer. Run from a trusted checkout on a host that can reach GitHub and GHCR.
The registry client requests anonymous, pull-scoped tokens for public
packages; private registry access is not implemented.

```bash
gh auth status
mkdir -p "$HOME/ghcr-audit"
python3 tools/ghcr-retention.py \
  --output "$HOME/ghcr-audit/retention-$(date -u +%Y%m%dT%H%M%SZ).json"
```

The audit scans every package version, including untagged objects. Large
inventories can generate many HTTP requests. Run while image publishing is
idle; changes during inspection invalidate the report. The script creates
a new report with mode 0600 and never overwrites a prior report.

## Retention policy ##

The configuration is in `config/ghcr-retention.json`. Defaults:

- Stable release/version tags, rolling tags and unknown tags are retained.
- Active or unresolved PRs are retained. Closed PR tags expire after 14 days.
- Development SHA tags expire after 30 days, with at least five recent builds
  retained per package.
- Untagged and digest-associated objects are retained for at least 30 days
  after their last update. Closed PR objects must also be at least 14 days
  past their last update. Multiple tags apply the most conservative rule.
- Every explicitly pinned deployment, candidate base and rollback digest is
  retained, along with its manifest dependencies and attached artifacts.
- Old untagged objects are eligible only when unreferenced by retained roots.
- Legacy digest-associated tags with missing subjects are unresolved and
  retained for manual review.

The policy cannot discover arbitrary remote digest-pinned deployments.
Operators must update the explicit protection list before planning cleanup.
Historical rollback pins are for preservation, not proof of security.
Retention defaults are lower bounds, not requirements to delete.

## Graph and failure handling ##

The GitHub API supplies package-version IDs, digests, tags and timestamps.
All pages are collected and duplicate identities are rejected. GHCR tag
enumeration is cross-checked against the GitHub inventory. Manifest bytes are
fetched by digest and their SHA-256 hashes verified. Every live tag is also
checked against its inventoried digest. Index children, OCI
subjects, OCI referrers and legacy digest-associated tags form the retention
graph. The OCI referrers tag fallback is represented by the complete tag
inventory and its fetched index manifests when the native endpoint returns
404 or 405. Any other referrer error blocks the audit.

The graph protects dependencies of all retained objects, not just current
release tags. Missing manifest children, unknown manifest formats, missing
deployment pins, incomplete API data, and changed package inventories or PR
state invalidate the report. Blob contents are not fetched; package-version
deletion is not a layer garbage collector.

Classification is relative to the configured policy and observed registry:

- Protected: retained with one or more reasons.
- Eligible: expired, classified, and not referenced by any retained object.
- Unresolved: retained pending further evidence.

A complete report is an advisory snapshot, not authorization to delete. A
blocked report has no eligible rows and exits nonzero. The audit cannot
guarantee the absence of concurrent writes or registry changes between
observations. A future executor must independently revalidate and coordinate
with publishers before any deletion, and verify retained images afterwards.

## Offline regression tests ##

```bash
python3 -W error::ResourceWarning tools/test-ghcr-retention.py
```

Tests cover shared platform manifests, subjects, referrers, legacy tags, PR
state, retention boundaries, explicit pins, unknown objects, incomplete
graphs, manifest hashes, and registry pagination. No network calls or package
mutations are made by the tests.
