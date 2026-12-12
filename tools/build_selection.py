"""Select full container builds unless all changes are known non-image inputs."""

# Standard Python Libraries
import json
import os
from pathlib import Path
import re
import shutil
import subprocess  # nosec B404

SHA = re.compile(r"[0-9a-f]{40}")
SAFE_FILES = {
    "config/ghcr-retention.json",
    "tools/ghcr-retention.py",
    "tools/ghcr-cleanup.py",
    "tools/ghcr_retention_executor.py",
    "tools/test-ghcr-cleanup.py",
    "tools/ghcr_retention_audit.py",
    "tools/ghcr_retention_policy.py",
    "tools/ghcr_retention_registry.py",
    "tools/test-ghcr-retention.py",
    "tools/build-rtldavis-candidate.py",
    "tools/collect-rtldavis-experiment.py",
    "tools/compare-rtldavis-progress.py",
    "tools/compare-rtldavis.py",
    "tools/evaluate-rtldavis-crossover.py",
    "tools/evaluate-rtldavis-experiment.py",
    "tools/evaluate-rtldavis-gust-attribution.py",
    "tools/test-rtldavis-gust-attribution.py",
    "tools/evaluate-rtldavis-package.py",
    "tools/migrate-rtldavis-wind-schema.py",
    "tools/rtldavis_experiment_archive.py",
    "tools/rtldavis_experiment_config.py",
    "tools/rtldavis_experiment_discovery.py",
    "tools/rtldavis_experiment_evaluation.py",
    "tools/rtldavis_experiment_logs.py",
    "tools/rtldavis_experiment_manifest.py",
    "tools/rtldavis_experiment_package.py",
    "tools/rtldavis_experiment_recovery.py",
    "tools/rtldavis_experiment_snapshot.py",
    "tools/rtldavis_experiment_source.py",
    "tools/rtldavis_rf_comparison.py",
    "tools/rtldavis_wind_comparison.py",
    "tools/rtldavis_indexed_comparison.py",
    "tools/test-rtldavis-indexed-comparison.py",
    "tools/run-rtldavis-experiment.py",
    "tools/test-rtldavis-candidate.py",
    "tools/test-rtldavis-comparison.py",
    "tools/test-rtldavis-diagnostics-comparison.py",
    "tools/test-rtldavis-experiment-collection.py",
    "tools/test-rtldavis-experiment-evidence.py",
    "tools/test-rtldavis-experiment-orchestration.py",
    "tools/test-rtldavis-experiment.py",
    "tools/test-rtldavis-wind-schema-migration.py",
}


def safe_path(path):
    """Allow only reviewed tooling paths and documentation under docs."""
    if not path or any(part in {"", ".", ".."} for part in path.split("/")):
        return False
    return path in SAFE_FILES or (path.startswith("docs/") and path.endswith(".md"))


def select_paths(paths):
    """Require a nonempty, entirely allowlisted change set to skip builds."""
    return not paths or any(not safe_path(path) for path in paths)


def sha(value):
    """Require an immutable nonzero commit identifier."""
    if not isinstance(value, str) or not SHA.fullmatch(value) or int(value, 16) == 0:
        raise ValueError("Missing or invalid commit SHA")
    return value


def git(*args):
    """Run git without a shell and return exact stdout bytes."""
    executable = shutil.which("git")
    if not executable:
        raise RuntimeError("git unavailable")
    return subprocess.run(  # nosec B603
        [executable, *args],
        capture_output=True,
        check=True,
        timeout=120,
    ).stdout


def previous_push_passed(before, ref, repository):
    """Require a successful Build push on the immediately preceding commit."""
    if not ref.startswith("refs/heads/") or repository != "cdavis289/weewx-docker":
        return False
    executable = shutil.which("gh")
    if not executable:
        return False
    endpoint = (
        f"/repos/{repository}/actions/workflows/build.yml/runs"
        f"?event=push&head_sha={sha(before)}&per_page=100"
    )
    result = subprocess.run(  # nosec B603
        [executable, "api", "--method", "GET", endpoint],
        capture_output=True,
        check=True,
        timeout=60,
    )
    runs = json.loads(result.stdout)["workflow_runs"]
    matches = [
        run
        for run in runs
        if run["head_sha"] == before and run["head_branch"] == ref[11:]
    ]
    # A superseded, failed or unfinished previous push is not a safe baseline.
    if not matches:
        return False
    newest = max(matches, key=lambda run: (run["run_number"], run["run_attempt"]))
    return newest["status"] == "completed" and newest["conclusion"] == "success"


def changed_paths(before, after):
    """Compare full trees, disabling rename detection to include both paths."""
    before, after = sha(before), sha(after)
    raw = git("diff", "--no-renames", "--name-only", "-z", before, after, "--")
    if not raw:
        return []
    if not raw.endswith(b"\0"):
        raise ValueError("Incomplete git path list")
    return raw[:-1].decode("utf-8", errors="strict").split("\0")


def decide(event, payload, head, ref, repository):
    """Use exact checked-out commit ranges; fall back to full builds on errors."""
    try:
        if event not in {"pull_request", "push", "merge_group"}:
            return True, "mandatory full-build event"
        head = sha(head)
        if git("rev-parse", "HEAD").decode().strip() != head:
            return True, "checkout does not match event"
        if event == "pull_request":
            before = sha(payload["pull_request"]["base"]["sha"])
            source = sha(payload["pull_request"]["head"]["sha"])
            parents = git("rev-list", "--parents", "-n", "1", head).decode().split()
            if parents != [head, before, source]:
                return True, "unexpected PR merge commit parents"
        elif event == "merge_group":
            before = sha(payload["merge_group"]["base_sha"])
            if sha(payload["merge_group"]["head_sha"]) != head:
                return True, "merge group head mismatch"
            git("merge-base", "--is-ancestor", before, head)
        else:
            before = sha(payload["before"])
            if payload.get("forced") or sha(payload["after"]) != head:
                return True, "forced or inconsistent push"
            git("merge-base", "--is-ancestor", before, head)
            if not previous_push_passed(before, ref, repository):
                return True, "previous push not verified successful"
        paths = changed_paths(before, head)
        required = select_paths(paths)
        return required, (
            "container input or unknown path changed"
            if required
            else "only reviewed non-container paths changed"
        )
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ):
        return True, "change detection incomplete; full build required"


def main():
    """Emit a strictly validated build decision into GitHub Actions outputs."""
    try:
        payload = json.loads(
            Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")
        )
        required, reason = decide(
            os.environ["GITHUB_EVENT_NAME"],
            payload,
            os.environ["GITHUB_SHA"],
            os.environ["GITHUB_REF"],
            os.environ["GITHUB_REPOSITORY"],
        )
    except (OSError, ValueError, KeyError):
        required, reason = True, "event metadata unavailable"
    print(f"Container builds required: {required}; {reason}")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"required={str(required).lower()}\n")


if __name__ == "__main__":
    main()
