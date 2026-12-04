#!/usr/bin/env python3
"""Build and smoke-test an isolated RTL-Davis candidate from local Git source."""

# Standard Python Libraries
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess  # nosec B404
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "cdavis289/weewx-rtldavis-py"
BASE_PATTERN = r"ghcr\.io/cdavis289/weewx-rtldavis-test@sha256:[0-9a-f]{64}"
MODULES = {
    "rtldavis.py",
    "rtldavis_receiver.py",
    "rtldavis_dsp.py",
    "rtldavis_gust_diagnostics.py",
    "rtldavis_frame_diagnostics.py",
    "rtldavis_receiver_diagnostics.py",
    "rtldavis_diagnostic_storage.py",
    "rtldavis_wind_validation.py",
}


def output(command):
    """Return command output without invoking a shell."""
    return subprocess.check_output(command)  # nosec B603


def run(command):
    """Run a command and stop on failure."""
    subprocess.run(command, check=True)  # nosec B603


def git(source, *args):
    """Read data from a local Git repository."""
    return output(["git", "-C", str(source), *args])


def sha256(data):
    """Return the SHA-256 digest of bytes."""
    return hashlib.sha256(data).hexdigest()


def resolve_commit(source, ref):
    """Resolve a branch, tag or SHA to a full immutable commit."""
    commit = git(
        source, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"
    ).decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Invalid resolved commit")
    return commit


def verify_names(names):
    """Reject missing, additional or obsolete driver modules."""
    if names != MODULES:
        raise ValueError(
            f"Unexpected module set: missing={sorted(MODULES - names)}, "
            f"extra={sorted(names - MODULES)}"
        )


def committed_modules(source, commit):
    """Read regular Git blobs, never the mutable working tree."""
    entries = git(source, "ls-tree", "-z", commit + ":bin/user").split(b"\0")
    blobs = {}
    for entry in entries:
        if not entry:
            continue
        metadata, name_bytes = entry.split(b"\t", 1)
        name = name_bytes.decode()
        if not (name.startswith("rtldavis") and name.endswith(".py")):
            continue
        mode, kind, blob = metadata.decode().split()
        if mode not in {"100644", "100755"} or kind != "blob":
            raise ValueError(f"Not a regular Git file: {name}")
        blobs[name] = blob
    verify_names(set(blobs))
    return {
        name: git(source, "cat-file", "blob", blob)
        for name, blob in blobs.items()
    }


def working_modules(source):
    """Snapshot the explicitly requested working tree, including local edits."""
    directory = source / "bin" / "user"
    if directory.resolve() != directory or not directory.is_dir():
        raise ValueError("Driver source directory must not be a symlink")
    paths = {path.name: path for path in directory.glob("rtldavis*.py")}
    verify_names(set(paths))
    modules = {}
    for name, path in paths.items():
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Not a regular source file: {name}")
        modules[name] = path.read_bytes()
    return modules


def driver_version(modules):
    """Check syntax and extract the literal driver version without importing."""
    verify_names(set(modules))
    for name, data in modules.items():
        compile(data, name, "exec")
    tree = ast.parse(modules["rtldavis.py"])
    versions = [
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "DRIVER_VERSION"
            for target in node.targets
        )
    ]
    if (
        len(versions) != 1
        or not isinstance(versions[0], str)
        or not re.fullmatch(r"[0-9][0-9A-Za-z.+_-]{0,63}", versions[0])
    ):
        raise ValueError("Expected one valid literal DRIVER_VERSION")
    return versions[0]


def prepare_context(context, modules, commit, mode, base):
    """Write the isolated Docker context and return its manifest."""
    version = driver_version(modules)
    manifest = {
        "repository": REPOSITORY,
        "commit": commit,
        "source_mode": mode,
        "driver_version": version,
        "base_image": base,
        "customizations": [],
        "modules": {
            name: {"sha256": sha256(data)}
            for name, data in sorted(modules.items())
        },
    }
    module_dir = context / "modules"
    module_dir.mkdir()
    for name, data in modules.items():
        (module_dir / name).write_bytes(data)
    (context / "SHA256SUMS").write_text(
        "".join(
            f"{entry['sha256']}  {name}\n"
            for name, entry in manifest["modules"].items()
        ),
        encoding="utf-8",
    )
    (context / "source-manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    shutil.copyfile(ROOT / "Dockerfile.rtldavis-candidate", context / "Dockerfile")
    return manifest


def validate_base(base):
    """Require the official testing image pinned by digest and verify its type."""
    if not re.fullmatch(BASE_PATTERN, base):
        raise ValueError("Use the official testing image with a full SHA-256 digest")


def inspect_base(base):
    """Check that the pinned base is the unmodified testing runtime variant."""
    run(["docker", "pull", base])
    config = json.loads(
        output(["docker", "image", "inspect", "--format", "{{json .Config}}", base])
    )
    if (
        config.get("Labels", {}).get("io.github.rtldavis.image.variant") != "testing"
        or config.get("User") != "weewx"
        or config.get("Entrypoint") != ["/usr/local/bin/start-weewx-rtldavis-test"]
    ):
        raise ValueError("Base is not the expected non-root RTL-Davis testing image")


def build(source, ref, working_tree, base):
    """Build a local candidate and run the existing offline smoke suite."""
    validate_base(base)
    source = Path(git(source, "rev-parse", "--show-toplevel").decode().strip())
    commit = resolve_commit(source, "HEAD" if working_tree else ref)
    mode = "working-tree" if working_tree else "commit"
    modules = (
        working_modules(source) if working_tree else committed_modules(source, commit)
    )
    with tempfile.TemporaryDirectory(prefix="rtldavis-candidate-") as directory:
        context = Path(directory)
        manifest = prepare_context(context, modules, commit, mode, base)
        manifest_hash = sha256((context / "source-manifest.json").read_bytes())
        image = f"weewx-rtldavis-candidate:{commit[:12]}-{manifest_hash[:16]}"
        print(json.dumps(manifest, indent=2, sort_keys=True), flush=True)
        print(f"Candidate image: {image}", flush=True)
        inspect_base(base)
        run(
            [
                "docker",
                "build",
                "--network",
                "none",
                "--build-arg",
                f"TESTING_BASE_IMAGE={base}",
                "--build-arg",
                f"DRIVER_COMMIT={commit}",
                "--build-arg",
                f"DRIVER_VERSION={manifest['driver_version']}",
                "--build-arg",
                f"SOURCE_MODE={mode}",
                "--build-arg",
                f"SOURCE_MANIFEST_SHA256={manifest_hash}",
                "--tag",
                image,
                str(context),
            ]
        )
        run(["bash", str(ROOT / "tools/test-rtldavis-testing-image.sh"), image])
        print(f"Validated local candidate: {image}", flush=True)


def main():
    """Parse candidate source and base-image selection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--ref", default="HEAD")
    selection.add_argument("--working-tree", action="store_true")
    parser.add_argument("--base", required=True)
    args = parser.parse_args()
    try:
        build(args.source, args.ref, args.working_tree, args.base)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Candidate build failed: {error}\n")


if __name__ == "__main__":
    main()
