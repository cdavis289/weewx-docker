#!/usr/bin/env bash
set -euo pipefail

echo "Starting WeeWX RTL-Davis testing image"

if [ ! -w /data ]; then
  echo "ERROR: /data must be writable by uid:gid $(id -u):$(id -g)." >&2
  exit 1
fi

mkdir -p \
  /data/bin/user \
  /data/archive \
  /data/receiver-diagnostics \
  /data/gust-diagnostics

for directory in \
  /data/bin/user \
  /data/archive \
  /data/receiver-diagnostics \
  /data/gust-diagnostics; do
  if [ ! -w "$directory" ] || [ ! -x "$directory" ]; then
    echo "ERROR: $directory must be writable/searchable." >&2
    exit 1
  fi
done

if [ ! -e /data/weewx.conf ]; then
  echo "Creating initial testing configuration"
  cp /opt/weewx-testing/weewx.conf.example /data/weewx.conf
fi

echo "Installing RTL-Davis testing driver modules"

cp /opt/weewx-extensions/weewx-rtldavis/rtldavis*.py \
  /data/bin/user/

if [ -f /opt/weewx-extensions/weewx-rtldavis/rtldavis_receiver_diagnostics.py ] \
  && [ ! -e /opt/weewx-extensions/weewx-rtldavis/rtldavis_phase_c_diagnostics.py ]; then
  rm -f /data/bin/user/rtldavis_phase_c_diagnostics.py
fi

# Remove only known superseded research modules when selecting standard.
# Never remove the test schema, user extensions, captures or archives.
if [ -f /opt/weewx-extensions/weewx-rtldavis/rtldavis_variant.py ] \
  && grep -Eq "^DRIVER_VARIANT = ['\"]standard['\"]$" /opt/weewx-extensions/weewx-rtldavis/rtldavis_variant.py; then
  for name in diagnostic_controller diagnostic_storage frame_diagnostics gust_diagnostics receiver_diagnostics phase_c_diagnostics wind_validation; do
    rm -f "/data/bin/user/rtldavis_${name}.py"
  done
fi

echo "Installing testing archive schema"

cp /opt/weewx-testing/rtldavis_test_schema.py \
  /data/bin/user/

if [ ! -e /data/bin/user/extensions.py ]; then
  cp /opt/weewx-testing/extensions.py /data/bin/user/
fi

echo "Initializing or validating testing database"

python /opt/weewx-testing/initialize_database.py

if [ "${1:-}" = "--init-only" ]; then
  echo "Testing environment initialized."
  exit 0
fi

if [ "$#" -ne 0 ]; then
  echo "ERROR: Unsupported startup arguments." >&2
  exit 1
fi

# Validate the testing configuration before accessing receiver hardware.
python - << 'PY'
from configobj import ConfigObj

config = ConfigObj("/data/weewx.conf", file_error=True)

device = str(config.get("Rtldavis", {}).get("device", "")).strip()

if not device or device == "REPLACE_WITH_SDR_SERIAL":
    raise SystemExit("ERROR: Configure the dedicated testing SDR serial.")

services = config.get("Engine", {}).get("Services", {})

allowed = {
    "prep_services": set(),
    "data_services": set(),
    "process_services": {
        "weewx.engine.StdConvert",
        "weewx.engine.StdCalibrate",
        "weewx.engine.StdQC",
        "weewx.wxservices.StdWXCalculate",
    },
    "xtype_services": {
        "weewx.wxxtypes.StdWXXTypes",
        "weewx.wxxtypes.StdPressureCooker",
        "weewx.wxxtypes.StdRainRater",
        "weewx.wxxtypes.StdDelta",
    },
    "archive_services": {
        "weewx.engine.StdArchive",
    },
    "restful_services": set(),
    "report_services": set(),
}

for key, approved in allowed.items():
    if key not in services:
        raise SystemExit(f"ERROR: Missing explicit service setting: {key}")

    values = services[key]
    if isinstance(values, str):
        values = values.split(",")

    configured = {str(value).strip() for value in values if str(value).strip()}

    if configured - approved:
        raise SystemExit(f"ERROR: Unsupported testing services in {key}")

    if key == "archive_services" and configured != approved:
        raise SystemExit("ERROR: StdArchive must be enabled.")

print("Testing configuration validation passed.")
PY

echo "Starting WeeWX receiver testing"

exec weewxd --config /data/weewx.conf
