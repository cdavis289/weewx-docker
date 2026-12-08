#!/usr/bin/env bash
set -euo pipefail

IMAGE="${1:?Usage: $0 IMAGE}"

VOLUME="$(docker volume create)"

cleanup() {
  docker volume rm "$VOLUME" > /dev/null
}

trap cleanup EXIT

run_test() {
  docker run --rm \
    --network none \
    --mount source="$VOLUME",target=/data \
    "$IMAGE" "$@"
}

run_python() {
  docker run --rm -i \
    --network none \
    --mount source="$VOLUME",target=/data \
    --entrypoint python \
    "$IMAGE" -
}

expect_failure() {
  local expected="$1"
  shift

  local output

  if output="$(run_test "$@" 2>&1)"; then
    echo "$output"
    echo "FAIL: Unexpected successful startup"
    exit 1
  fi

  echo "$output"

  if ! grep -Fq "$expected" <<< "$output"; then
    echo "FAIL: Expected error not found: $expected"
    exit 1
  fi

  echo "PASS: $expected"
}

echo "=== IMAGE CONTENTS AND RUNTIME ==="

docker run --rm \
  --network none \
  --entrypoint /bin/bash \
  "$IMAGE" -ec '
    test "$(id -u)" -ne 0

    python --version

    python -c "
import ctypes.util
import numpy
import weewx
print(\"WeeWX:\", weewx.__version__)
print(\"NumPy:\", numpy.__version__)
assert ctypes.util.find_library(\"rtlsdr\")
"

    command -v rtl_test
    command -v rtl_fm

    test -x /usr/local/bin/start-weewx-rtldavis-test

    for path in \
        /usr/local/bin/rtldavis \
        /opt/weewx-extensions/MQTTSubscribe \
        /opt/weewx-extensions/weewx-mqtt \
        /opt/weewx-extensions/weewx-belchertown-new \
        /usr/local/bin/start-weewx-rtldavis-overlay
    do
        test ! -e "$path"
        echo "PASS: $path absent"
    done
'

echo
echo "=== MQTT DEPENDENCY ISOLATION ==="

run_python << 'PYTHON'
import importlib.util
from importlib.metadata import PackageNotFoundError, version

for package in ("paho-mqtt", "weewx-home-assistant"):
    try:
        installed = version(package)
    except PackageNotFoundError:
        print(f"PASS: {package} not installed")
    else:
        raise AssertionError(
            f"Unexpected testing dependency: {package} {installed}"
        )

assert importlib.util.find_spec("paho") is None
assert importlib.util.find_spec("weewx_ha") is None

print("PASS: MQTT runtime dependencies excluded")
PYTHON

echo
echo "=== DATABASE INITIALIZATION ==="

run_test --init-only

echo
echo "=== INSTALLED DRIVER IMPORTS ==="

run_python << 'PY'
import importlib
import sys
from pathlib import Path

sys.path.insert(0, "/data/bin")

expected = {
    path.name
    for path in Path(
        "/opt/weewx-extensions/weewx-rtldavis"
    ).glob("rtldavis*.py")
}

installed = {
    path.name
    for path in Path("/data/bin/user").glob("rtldavis*.py")
    if path.name != "rtldavis_test_schema.py"
}

legacy = {
    "rtldavis.py", "rtldavis_receiver.py", "rtldavis_dsp.py",
    "rtldavis_diagnostic_storage.py", "rtldavis_frame_diagnostics.py",
    "rtldavis_gust_diagnostics.py", "rtldavis_receiver_diagnostics.py",
    "rtldavis_wind_validation.py",
}
standard = {
    "rtldavis.py", "rtldavis_receiver.py", "rtldavis_dsp.py",
    "rtldavis_driver_support.py", "rtldavis_variant.py",
}
full = legacy | standard | {"rtldavis_diagnostic_controller.py"}
assert expected in (legacy, standard, full), expected
assert installed == expected, {
    "missing": sorted(expected - installed),
    "unexpected": sorted(installed - expected),
}

for name in sorted(expected):
    module = Path(name).stem
    importlib.import_module(f"user.{module}")
    print(f"PASS: Imported user.{module}")

importlib.import_module("user.rtldavis_test_schema")
print("PASS: Imported user.rtldavis_test_schema")

from user import rtldavis
from user import rtldavis_receiver
from configobj import ConfigObj

variant = getattr(rtldavis, "DRIVER_VARIANT", "diagnostics")
assert variant == ("standard" if expected == standard else "diagnostics")
rtldavis_receiver.Radio.start = lambda self: None
config = ConfigObj("/data/weewx.conf", file_error=True)
station = rtldavis.RtldavisDriver(None, config)
assert station._radio.receiver.receiver_diagnostics is None or variant == "diagnostics"
if variant == "standard":
    assert "user.rtldavis_diagnostic_controller" not in sys.modules
    assert not station._radio.receiver.detailed_diagnostics
print(f"All {len(expected)} driver modules and testing schema verified: {variant}")
PY

echo
echo "=== ARCHIVE STORAGE ==="

run_python << 'PY'
import sqlite3
import sys
import time

from configobj import ConfigObj

import weewx
import weewx.manager

sys.path.insert(0, "/data/bin")

from user.rtldavis_test_schema import WIND_VALIDATION_FIELDS

config = ConfigObj("/data/weewx.conf", file_error=True)

timestamp = int(time.time()) // 300 * 300

record = {
    "dateTime": timestamp,
    "usUnits": weewx.US,
    "interval": 5,
    "outTemp": 60.0,
    "outHumidity": 65.0,
    "windSpeed": 5.0,
    "windGust": 12.0,
    "windDir": 180.0,
    "rxCheckPercent": 99.5,
    "windGust10": 14.0,
    "windGust10Raw": 14.0,
    "windGust5Rx": 12.0,
    "windGust10Rx": 14.0,
    "windGust10RxAtIss": 14.0,
    "windGust10Age": 30.0,
    "windGust10Timestamp": timestamp - 30,
    "windGust5RxSamples": 117.0,
    "windGust10RxSamples": 234.0,
    "windGust10RxSpan": 598.0,
    "windGust10RxSamplesAtIss": 234.0,
    "windGust10RxSpanAtIss": 598.0,
}

with weewx.manager.open_manager_with_config(
    config,
    "wx_binding",
    initialize=False,
) as manager:
    manager.addRecord(record)

with sqlite3.connect(
    "/data/archive/weewx-test.sdb"
) as connection:

    connection.row_factory = sqlite3.Row

    stored = connection.execute(
        "SELECT * FROM archive WHERE dateTime = ?",
        (timestamp,),
    ).fetchone()

    assert stored is not None

    for name, expected in record.items():
        assert stored[name] == expected, name
        print(f"PASS: Archive observation {name}")

    for name in WIND_VALIDATION_FIELDS:
        count = connection.execute(
            f'SELECT COUNT(*) FROM "archive_day_{name}"'
        ).fetchone()[0]

        assert count > 0, name
        print(f"PASS: Daily summary {name}")
PY

echo
echo "=== DATABASE PERSISTENCE ==="

run_test --init-only

run_python << 'PY'
import sqlite3

with sqlite3.connect(
    "file:/data/archive/weewx-test.sdb?mode=ro",
    uri=True,
) as connection:

    count = connection.execute(
        "SELECT COUNT(*) FROM archive"
    ).fetchone()[0]

    assert count == 1, count

    record = connection.execute("""
        SELECT rxCheckPercent, windGust10, windGust10RxSamples
        FROM archive
    """).fetchone()

    assert record == (99.5, 14.0, 234.0), record

    print("PASS: Existing archive record preserved")
PY

echo
echo "=== UNCONFIGURED SDR REJECTION ==="

expect_failure \
  "Configure the dedicated testing SDR serial."

echo
echo "=== EXTERNAL SERVICE REJECTION ==="

run_python << 'PY'
from configobj import ConfigObj

config = ConfigObj("/data/weewx.conf", file_error=True)

config["Rtldavis"]["device"] = "99999999"

config["Engine"]["Services"]["restful_services"] = [
    "user.mqtt.MQTT"
]

config.write()
PY

expect_failure \
  "Unsupported testing services in restful_services"

echo
echo "=== MISSING DAILY SUMMARY REJECTION ==="

run_python << 'PY'
import sqlite3

with sqlite3.connect(
    "/data/archive/weewx-test.sdb"
) as connection:

    connection.execute(
        "DROP TABLE archive_day_windGust10Raw"
    )
PY

expect_failure \
  "Missing daily summary tables: archive_day_windGust10Raw" \
  --init-only

echo
echo "=== INCOMPATIBLE COLUMN TYPE REJECTION ==="

run_python << 'PY'
import sqlite3

with sqlite3.connect(
    "/data/archive/weewx-test.sdb"
) as connection:

    connection.execute(
        "ALTER TABLE archive DROP COLUMN windGust10Raw"
    )

    connection.execute(
        "ALTER TABLE archive ADD COLUMN windGust10Raw TEXT"
    )
PY

expect_failure \
  "Incompatible archive column types: windGust10Raw: expected REAL, found TEXT" \
  --init-only

echo
echo "=== MISSING ARCHIVE COLUMN REJECTION ==="

run_python << 'PY'
import sqlite3

with sqlite3.connect(
    "/data/archive/weewx-test.sdb"
) as connection:

    connection.execute(
        "ALTER TABLE archive DROP COLUMN windGust10Raw"
    )
PY

expect_failure \
  "Missing archive columns: windGust10Raw" \
  --init-only

echo
echo "Complete RTL-Davis testing image smoke test passed."
