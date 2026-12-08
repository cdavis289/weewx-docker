#!/usr/bin/env python3
"""Validate standalone RTL-Davis source integrity."""

# Standard Python Libraries
import argparse
import ast
import hashlib
import importlib
import json
from pathlib import Path
import re
import sys

MODULES = {
    "rtldavis.py",
    "rtldavis_receiver.py",
    "rtldavis_dsp.py",
    "rtldavis_gust_diagnostics.py",
    "rtldavis_frame_diagnostics.py",
    "rtldavis_phase_c_diagnostics.py",
    "rtldavis_diagnostic_storage.py",
    "rtldavis_wind_validation.py",
}


VARIANT_MODULES = {
    "rtldavis_diagnostic_controller.py",
    "rtldavis_driver_support.py",
    "rtldavis_variant.py",
}


def modules_for_release(tag):
    """Return the exact approved module set for a release."""
    match = re.fullmatch(
        r"v([0-9]+)\.([0-9]+)\.([0-9]+)-prod\.([1-9][0-9]*)",
        tag,
    )

    if not match:
        if tag == "unreleased":
            return MODULES.copy()
        raise SystemExit("Invalid production release")

    if tuple(map(int, match.groups())) >= (0, 23, 0, 2):
        return MODULES - {"rtldavis_phase_c_diagnostics.py"} | {
            "rtldavis_receiver_diagnostics.py"
        }

    return MODULES.copy()


def main():
    """Validate driver integrity and optional imports."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--manifest",
        default="test-assets/rtldavis/source-manifest.json",
    )
    parser.add_argument(
        "--directory",
        default="test-assets/rtldavis",
    )
    parser.add_argument("--dockerfile")
    parser.add_argument("--imports", action="store_true")
    parser.add_argument(
        "--variant", choices=("diagnostics", "standard"), default="diagnostics"
    )
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text())
    root = Path(args.directory).resolve()
    expected_modules = modules_for_release(manifest["release"])
    if manifest.get("driver_variant") == "diagnostics":
        expected_modules |= VARIANT_MODULES
    elif "driver_variant" in manifest:
        raise SystemExit("Unsupported vendored driver variant")

    if not (manifest["repository"] == "cdavis289/weewx-rtldavis-py"):
        raise SystemExit(
            "Validation failed: manifest['repository'] == 'cdavis289/weewx-rtldavis-py'"
        )
    if not (re.fullmatch("[0-9a-f]{40}", manifest["commit"])):
        raise SystemExit(
            "Validation failed: re.fullmatch('[0-9a-f]{40}', manifest['commit'])"
        )
    if not (set(manifest["modules"]) == expected_modules):
        raise SystemExit("Validation failed: unexpected manifest module set")

    if args.variant == "standard":
        if not VARIANT_MODULES <= expected_modules:
            raise SystemExit("Standard requires variant-aware release")
        expected_modules = {
            "rtldavis.py",
            "rtldavis_receiver.py",
            "rtldavis_dsp.py",
            "rtldavis_driver_support.py",
            "rtldavis_variant.py",
        }

    actual = {p.name for p in root.glob("rtldavis*.py")}
    if not (actual == expected_modules):
        raise SystemExit(actual)

    for name in sorted(expected_modules):
        path = root / name
        content = path.read_bytes()
        hashes = manifest["modules"][name]

        if not (re.fullmatch("[0-9a-f]{64}", hashes["source_sha256"])):
            raise SystemExit(
                "Validation failed: re.fullmatch('[0-9a-f]{64}', hashes['source_sha256'])"
            )
        expected_hash = hashes["vendored_sha256"]
        if args.variant == "standard" and name == "rtldavis_variant.py":
            expected_hash = hashlib.sha256(b"DRIVER_VARIANT = 'standard'\n").hexdigest()
        if not (hashlib.sha256(content).hexdigest() == expected_hash):
            raise SystemExit(name)

        compile(content, name, "exec")
        print("Verified:", name)

    if "rtldavis_variant.py" in expected_modules:
        marker = ast.parse((root / "rtldavis_variant.py").read_bytes())
        identities = [
            ast.literal_eval(node.value)
            for node in marker.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "DRIVER_VARIANT"
                for target in node.targets
            )
        ]
        if identities != [args.variant]:
            raise SystemExit("Invalid vendored driver identity")

    driver = (root / "rtldavis.py").read_text()
    tree = ast.parse(driver)

    versions = [
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "DRIVER_VERSION" for t in node.targets
        )
    ]

    if not (versions == [manifest["driver_version"]]):
        raise SystemExit("Validation failed: versions == [manifest['driver_version']]")
    if not ("return self._hardware_name" in driver):
        raise SystemExit("Validation failed: 'return self._hardware_name' in driver")

    if args.dockerfile:
        docker = Path(args.dockerfile).read_text()
        expected = {
            "RTL_DAVIS_REF": "v" + manifest["driver_version"],
            "RTL_DAVIS_RELEASE": manifest["release"],
            "RTL_DAVIS_REPOSITORY": manifest["repository"],
            "RTL_DAVIS_COMMIT": manifest["commit"],
        }

        for name, value in expected.items():
            matches = re.findall(rf"^ARG {name}=(.*)$", docker, re.MULTILINE)
            if not (matches == [value]):
                raise SystemExit(name)

    if args.imports:
        if not (root.name == "user"):
            raise SystemExit(root)
        sys.path.insert(0, str(root.parent))

        for name in sorted(expected_modules):
            module = importlib.import_module("user." + Path(name).stem)
            if not (Path(module.__file__).resolve() == root / name):
                raise SystemExit(
                    "Validation failed: Path(module.__file__).resolve() == root / name"
                )
            print("Imported:", module.__name__)

    print("RTL-Davis integrity validation passed.")


if __name__ == "__main__":
    main()
