# Path-aware container CI #

The Build workflow always runs diagnostics, configuration, lint, offline
regression tests and CI Gate. It may skip the three container build, test and
publish chains together when every changed path is explicitly allowlisted.

## Conservative selection ##

- Pull requests compare the checked-out merge commit with its verified base.
- Merge groups compare the full group tree with its base commit.
- Pushes compare before and after, and require the previous push's Build
  workflow to have completed successfully. A cancelled, missing or failed
  prior build forces a full build.
- Releases, scheduled refreshes and manual dispatches always build.
- Unknown paths, empty changes, invalid event metadata, incomplete Git
  history and failed API queries always build.
- Renames are treated as deletions and additions, so both paths are checked.

The allowlist covers reviewed GHCR audit utilities, offline receiver
experiment tools and Markdown under docs. Root README.md is copied by the
generic Dockerfile and therefore triggers full builds. All Dockerfiles,
runtime assets, dependency files, workflow changes and image test files
also trigger full builds.

Individual-image selection is intentionally deferred. All RTL-Davis images
continue to consume the generic image produced in the same run; no stale
base image is substituted.

CI Gate requires every expected image job to succeed when builds are needed,
or every image job to be skipped when the selector explicitly opts out.
Fork PRs retain the existing no-publish behavior. Independent security
workflows and scheduled container rescans are unchanged.

## Tests ##

```bash
python3 tools/test-build-selection.py
```

Validate the no-build path with a documentation-only PR after this workflow
is merged. A change to the workflow itself requires a full build.
