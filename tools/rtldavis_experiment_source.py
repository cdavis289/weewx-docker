"""Read installed RTL-Davis source and selected configuration without imports."""

# Standard Python Libraries
import ast
import hashlib
from pathlib import Path
import re

MODULES = (
    "rtldavis.py",
    "rtldavis_diagnostic_storage.py",
    "rtldavis_dsp.py",
    "rtldavis_frame_diagnostics.py",
    "rtldavis_gust_diagnostics.py",
    "rtldavis_receiver.py",
    "rtldavis_receiver_diagnostics.py",
    "rtldavis_wind_validation.py",
)
STANDARD_MODULES = {
    "rtldavis.py",
    "rtldavis_receiver.py",
    "rtldavis_dsp.py",
    "rtldavis_driver_support.py",
    "rtldavis_variant.py",
}
FULL_MODULES = set(MODULES) | STANDARD_MODULES | {"rtldavis_diagnostic_controller.py"}
RECEIVER_KEYS = {"device", "driver", "transceiver_frequency", "iss_channel"}


def read_regular(root, relative):
    """Read a regular file below the resolved data root, rejecting symlinks."""
    root = Path(root).resolve(strict=True)
    path = root / relative
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(f"Expected regular nonsymlink file: {relative}")
    if not path.is_relative_to(root):
        raise ValueError("File must be inside the data root")
    return path.read_bytes()


def driver_version(source):
    """Extract a literal driver version without executing source code."""
    tree = ast.parse(source)
    values = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "DRIVER_VERSION"
            for target in node.targets
        ):
            if not isinstance(node.value, ast.Constant):
                raise ValueError("Driver version must be literal")
            values.append(node.value.value)
    if len(values) != 1 or not isinstance(values[0], str):
        raise ValueError("Expected one literal driver version")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+(?:[-+][A-Za-z0-9.]+)?", values[0]):
        raise ValueError("Invalid driver version")
    return values[0]


def collect_source(data_dir):
    """Hash the exact supported installed layout, not the running process."""
    root = Path(data_dir).resolve(strict=True)
    directory = root / "bin/user"
    names = {path.name for path in directory.glob("rtldavis*.py")}
    names.discard("rtldavis_test_schema.py")
    layouts = (set(MODULES), STANDARD_MODULES, FULL_MODULES)
    if names not in layouts:
        if any(names < layout for layout in layouts):
            raise FileNotFoundError(f"Incomplete driver module set: {sorted(names)}")
        raise ValueError(f"Unexpected installed driver module set: {sorted(names)}")
    hashes = {}
    version = None
    for name in sorted(names):
        source = read_regular(data_dir, Path("bin/user") / name)
        hashes[name] = hashlib.sha256(source).hexdigest()
        if name == "rtldavis.py":
            version = driver_version(source)
    if "rtldavis_variant.py" in names:
        marker = read_regular(data_dir, Path("bin/user/rtldavis_variant.py"))
        tree = ast.parse(marker)
        values = [
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "DRIVER_VARIANT"
                for target in node.targets
            )
        ]
        expected = "standard" if names == STANDARD_MODULES else "diagnostics"
        if values != [expected]:
            raise ValueError("Installed driver variant disagrees with module set")
    return {"installed_driver_version": version, "installed_module_sha256": hashes}


def scalar(value):
    """Parse simple scalar settings; reject unsupported quoted expressions."""
    value = value.split("#", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    if not value or any(char in value for char in ("'", '"', ",")):
        raise ValueError("Unsupported configuration scalar")
    return value


def receiver_settings(data_dir):
    """Read explicit receiver and archive interval settings from disk."""
    source = read_regular(data_dir, Path("weewx.conf"))
    settings = {}
    section = None
    seen = set()
    for line in source.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            match = re.fullmatch(r"\[([^\[\]]+)\]\s*(?:#.*)?", line)
            section = match.group(1) if match else None
            if section in ("Rtldavis", "StdArchive"):
                if section in seen:
                    raise ValueError("Duplicate receiver or archive section")
                seen.add(section)
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator:
            continue
        if (section == "Rtldavis" and key in RECEIVER_KEYS) or (
            section == "StdArchive" and key == "archive_interval"
        ):
            if key in settings:
                raise ValueError(f"Duplicate configuration setting: {key}")
            settings[key] = scalar(value)
    if set(settings) != RECEIVER_KEYS | {"archive_interval"}:
        raise ValueError("Missing explicit receiver or archive interval settings")
    if settings["driver"] != "user.rtldavis":
        raise ValueError("Expected user.rtldavis driver")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", settings["device"]):
        raise ValueError("Invalid configured SDR serial")
    if settings["device"] == "REPLACE_WITH_SDR_SERIAL":
        raise ValueError("Unconfigured SDR serial")
    channel = int(settings["iss_channel"])
    interval = int(settings["archive_interval"])
    if not 1 <= channel <= 8 or interval <= 0 or interval % 60:
        raise ValueError("Invalid ISS channel or archive interval")
    frequency = settings["transceiver_frequency"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", frequency):
        raise ValueError("Invalid frequency plan")
    return {
        "sdr_serial": settings["device"],
        "frequency_plan": frequency,
        "iss_channel": channel,
        "interval_minutes": interval // 60,
        "configuration_sha256": hashlib.sha256(source).hexdigest(),
    }


def verify_receiver_settings(baseline, candidate):
    """Require distinct configured SDRs and matching experiment settings."""
    if baseline["sdr_serial"] == candidate["sdr_serial"]:
        raise ValueError("Receivers must use different configured SDR serials")
    for key in ("frequency_plan", "iss_channel", "interval_minutes"):
        if baseline[key] != candidate[key]:
            raise ValueError(f"Receiver settings differ: {key}")
