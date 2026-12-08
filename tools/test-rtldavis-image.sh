#!/usr/bin/env bash
set -Eeuo pipefail

IMAGE="${1:?Usage: test-rtldavis-image.sh IMAGE}"

ROOT="$(pwd)"
VARIANT="$(docker image inspect "$IMAGE" --format '{{index .Config.Labels "io.github.rtldavis.driver.variant"}}')"
if [[ "$VARIANT" != standard && "$VARIANT" != diagnostics ]]; then
  echo "Invalid or missing driver variant: $VARIANT" >&2
  exit 1
fi
TEST_ROOT="$(mktemp -d)"
TEST_DATA="${TEST_ROOT}/data"
mkdir -m 0755 "${TEST_DATA}"
CONTAINER=""

# Keep the host-owned logs separate from the container-owned data mount.

cleanup() {
  if [[ -n "${CONTAINER}" ]]; then
    docker rm -f "${CONTAINER}" > /dev/null 2>&1 || true
  fi

  docker run --rm \
    --user 0 \
    --entrypoint /bin/sh \
    -v "${TEST_DATA}:/cleanup" \
    "${IMAGE}" \
    -c 'find /cleanup -mindepth 1 -delete' || true

  rmdir "${TEST_DATA}" || true
  rm -f "${TEST_ROOT}/labels.json" "${TEST_ROOT}/startup.log" "${TEST_ROOT}/readonly.log"
  rmdir "${TEST_ROOT}" || true
}

trap cleanup EXIT

echo "=== SOURCE INTEGRITY ==="
python3 tools/validate-rtldavis.py \
  --dockerfile Dockerfile.rtldavis

echo "=== IMAGE PROVENANCE ==="
docker image inspect "${IMAGE}" \
  --format '{{json .Config.Labels}}' \
  > "${TEST_ROOT}/labels.json"

python3 - "${TEST_ROOT}/labels.json" << 'PYTHON'
import json
import sys
from pathlib import Path

labels = json.loads(Path(sys.argv[1]).read_text())
manifest = json.loads(
    Path("test-assets/rtldavis/source-manifest.json").read_text()
)

expected = {
    "repository": manifest["repository"],
    "revision": manifest["commit"],
    "version": "v" + manifest["driver_version"],
    "release": manifest["release"],
}

for key, value in expected.items():
    assert labels["io.github.rtldavis." + key] == value, key

print("Image provenance verified.")
PYTHON

echo "=== IMAGE MODULE CHECKSUMS ==="

docker run --rm \
  --entrypoint /opt/venv/bin/python \
  -v "${ROOT}/tools/validate-rtldavis.py:/tmp/validate.py:ro" \
  -v "${ROOT}/test-assets/rtldavis/source-manifest.json:/tmp/manifest.json:ro" \
  "${IMAGE}" \
  /tmp/validate.py \
  --manifest /tmp/manifest.json \
  --variant "$VARIANT" \
  --directory /opt/weewx-extensions/weewx-rtldavis

echo "=== NON-ROOT RUNTIME ==="
docker run --rm --entrypoint /bin/sh "${IMAGE}" -ec '
  test "$(id -u)" -eq 1000
  test "$(id -g)" -eq 1000
  test ! -w /opt/weewx-extensions/weewx-rtldavis/rtldavis.py
'

echo "=== STARTUP OVERLAY ==="

mkdir -p "${TEST_DATA}/skins/new-belchertown"

# Simulate an existing installation with a retired driver module
# and an unrelated custom extension.
mkdir -p "${TEST_DATA}/bin/user"

printf '%s\n' '# Legacy Phase C module' \
  > "${TEST_DATA}/bin/user/rtldavis_phase_c_diagnostics.py"

printf '%s\n' '# Custom extension must survive' \
  > "${TEST_DATA}/bin/user/custom_extension.py"

printf '%s\n' \
  '# CUSTOM TEST CHARTS FILE' \
  '[test_marker]' \
  '    value = preserve_me' \
  > "${TEST_DATA}/skins/new-belchertown/charts.conf"

# Give the runtime user ownership of the test mount, not the host's real data.
docker run --rm --user 0 --entrypoint /bin/sh \
  -v "${TEST_DATA}:/data" "${IMAGE}" -ec 'chown -R 1000:1000 /data'

CONTAINER="$(docker create \
  --entrypoint /usr/local/bin/start-weewx-rtldavis-overlay \
  -v "${TEST_DATA}:/data" \
  "${IMAGE}")"

timeout 60s docker start -a "${CONTAINER}" \
  > "${TEST_ROOT}/startup.log" 2>&1 || true

docker rm -f "${CONTAINER}" > /dev/null
CONTAINER=""

grep -q "Installing/updating Belchertown New Python extension" \
  "${TEST_ROOT}/startup.log"

grep -q "preserve_me" \
  "${TEST_DATA}/skins/new-belchertown/charts.conf"

echo "=== RETIRED MODULE CLEANUP ==="

test ! -e "${TEST_DATA}/bin/user/rtldavis_phase_c_diagnostics.py"
if [[ "$VARIANT" == standard ]]; then
  test ! -e "${TEST_DATA}/bin/user/rtldavis_receiver_diagnostics.py"
  test -f "${TEST_DATA}/bin/user/rtldavis_variant.py"
else
  test -f "${TEST_DATA}/bin/user/rtldavis_receiver_diagnostics.py"
fi

grep -q "Custom extension must survive" \
  "${TEST_DATA}/bin/user/custom_extension.py"

echo "Retired module cleanup verified."

echo "=== PERSISTENT BELCHERTOWN OVERRIDES ==="

# Create overrides using the container runtime user.
docker run --rm \
  --entrypoint /bin/sh \
  -v "${TEST_DATA}:/data" "${IMAGE}" -ec '
    root=/data/skin-overrides/new-belchertown
    mkdir -p "$root/js"

    printf "%s\n" "CUSTOM ABOUT PAGE" > "$root/about.inc"
    printf "%s\n" "CUSTOM JAVASCRIPT" > "$root/js/custom-test.js"
    printf "%s\n" "DO NOT REPLACE EXISTING CHARTS" > "$root/charts.conf"
  '

for attempt in 1 2; do
  echo "Testing override startup ${attempt}"

  CONTAINER="$(docker create \
    --entrypoint /usr/local/bin/start-weewx-rtldavis-overlay \
    -v "${TEST_DATA}:/data" \
    "${IMAGE}")"

  timeout 60s docker start -a "${CONTAINER}" \
    > "${TEST_ROOT}/startup.log" 2>&1 || true

  docker rm -f "${CONTAINER}" > /dev/null
  CONTAINER=""

  grep -q "Applying persistent Belchertown skin overrides" \
    "${TEST_ROOT}/startup.log"

  grep -q "Installing/updating Belchertown New Python extension" \
    "${TEST_ROOT}/startup.log"

  grep -qx "CUSTOM ABOUT PAGE" \
    "${TEST_DATA}/skins/new-belchertown/about.inc"

  grep -qx "CUSTOM JAVASCRIPT" \
    "${TEST_DATA}/skins/new-belchertown/js/custom-test.js"

  grep -q "preserve_me" \
    "${TEST_DATA}/skins/new-belchertown/charts.conf"

  test -f "${TEST_DATA}/skins/new-belchertown/skin.conf"
  test -f "${TEST_DATA}/skins/new-belchertown/style.css"
  test -f "${TEST_DATA}/skins/new-belchertown/about/index.html.tmpl"

  cmp "${TEST_DATA}/skin-overrides/new-belchertown/about.inc" \
    "${TEST_DATA}/skins/new-belchertown/about.inc"

done

echo "Persistent skin overrides verified."

echo "=== UNSAFE OVERRIDE REJECTION ==="

docker run --rm \
  --entrypoint /bin/sh \
  -v "${TEST_DATA}:/data" "${IMAGE}" -ec '
    ln -s /etc/passwd \
      /data/skin-overrides/new-belchertown/unsafe-link
  '

if docker run --rm \
  -v "${TEST_DATA}:/data" "${IMAGE}" \
  > "${TEST_ROOT}/startup.log" 2>&1; then
  echo "Expected unsafe override rejection" >&2
  exit 1
fi

grep -q "overrides must contain only regular files and directories" \
  "${TEST_ROOT}/startup.log"

grep -qx "CUSTOM ABOUT PAGE" \
  "${TEST_DATA}/skins/new-belchertown/about.inc"

docker run --rm \
  --entrypoint /bin/sh \
  -v "${TEST_DATA}:/data" "${IMAGE}" -ec '
    rm /data/skin-overrides/new-belchertown/unsafe-link
  '

echo "Unsafe override rejection verified."

echo "=== BELCHERTOWN CHART CONFIGURATION RECOVERY ==="

run_chart_startup() {
  CONTAINER="$(docker create \
    --network none \
    --entrypoint /usr/local/bin/start-weewx-rtldavis-overlay \
    -v "${TEST_DATA}:/data" \
    "${IMAGE}")"

  timeout 60s docker start -a "${CONTAINER}" \
    > "${TEST_ROOT}/startup.log" 2>&1 || true

  docker rm -f "${CONTAINER}" > /dev/null
  CONTAINER=""

  grep -q "Installing/updating Belchertown New Python extension" \
    "${TEST_ROOT}/startup.log"
}

# Remove the chart override used by the precedence test.
# Retain the unrelated About page and JavaScript overrides.
docker run --rm \
  --entrypoint /bin/sh \
  -v "${TEST_DATA}:/data" "${IMAGE}" -ec '
    rm /data/skin-overrides/new-belchertown/charts.conf
    rm /data/skins/new-belchertown/charts.conf
  '

echo "Testing missing charts.conf"

run_chart_startup

cmp "${TEST_DATA}/skins/new-belchertown/charts.conf.example" \
  "${TEST_DATA}/skins/new-belchertown/charts.conf"

echo "Missing configuration recovery verified."

for scenario in empty whitespace; do
  echo "Testing ${scenario} charts.conf"

  docker run --rm \
    --entrypoint /bin/sh \
    -e SCENARIO="${scenario}" \
    -v "${TEST_DATA}:/data" "${IMAGE}" -ec '
      active=/data/skins/new-belchertown/charts.conf

      if [ "$SCENARIO" = empty ]; then
        : > "$active"
      else
        printf " \n\t\n" > "$active"
      fi
    '

  run_chart_startup

  grep -q "Empty Belchertown charts.conf backed up" \
    "${TEST_ROOT}/startup.log"

  cmp "${TEST_DATA}/skins/new-belchertown/charts.conf.example" \
    "${TEST_DATA}/skins/new-belchertown/charts.conf"

  grep -qx "CUSTOM ABOUT PAGE" \
    "${TEST_DATA}/skins/new-belchertown/about.inc"

  echo "${scenario} configuration recovery verified."
done

echo "=== RECOVERY BACKUP VALIDATION ==="

docker run --rm \
  --entrypoint /opt/venv/bin/python \
  -v "${TEST_DATA}:/data" "${IMAGE}" -c '
from pathlib import Path

root = Path("/data/skin-backups/new-belchertown")
backups = sorted(root.glob("charts.conf.empty.*"))
contents = [path.read_bytes() for path in backups]

assert len(backups) == 2
assert b"" in contents
assert b" \n\t\n" in contents

print("Both original configurations preserved.")
'

echo "=== INVALID CHART CONFIGURATION REJECTION ==="

for scenario in malformed no_groups; do
  echo "Testing ${scenario} charts.conf"

  docker run --rm \
    --entrypoint /bin/sh \
    -e SCENARIO="${scenario}" \
    -v "${TEST_DATA}:/data" "${IMAGE}" -ec '
      root=/data/skins/new-belchertown

      if [ "$SCENARIO" = malformed ]; then
        printf "[broken\n" > "$root/charts.conf"
      else
        printf "time_length = 90000\n" > "$root/charts.conf"
      fi

      printf "%s\n" "INSTALLED SKIN MUST SURVIVE" \
        > "$root/validation-marker.txt"
    '

  if docker run --rm \
    --network none \
    -v "${TEST_DATA}:/data" "${IMAGE}" \
    > "${TEST_ROOT}/startup.log" 2>&1; then
    echo "Expected invalid chart configuration rejection" >&2
    exit 1
  fi

  grep -q "Invalid Belchertown chart configuration" \
    "${TEST_ROOT}/startup.log"

  if grep -q "Installing/updating weewx-rtldavis driver" \
    "${TEST_ROOT}/startup.log"; then
    echo "Driver modified before chart validation" >&2
    exit 1
  fi

  grep -qx "INSTALLED SKIN MUST SURVIVE" \
    "${TEST_DATA}/skins/new-belchertown/validation-marker.txt"

  grep -qx "CUSTOM ABOUT PAGE" \
    "${TEST_DATA}/skins/new-belchertown/about.inc"

  echo "${scenario} configuration rejection verified."
done

echo "=== CHART OVERRIDE FALLBACK ==="

docker run --rm \
  --entrypoint /bin/sh \
  -v "${TEST_DATA}:/data" "${IMAGE}" -ec '
    rm /data/skins/new-belchertown/charts.conf

    printf "%s\n" \
      "[homepage]" \
      "    title = Custom Homepage" \
      "    [[temperature]]" \
      "        [[[outTemp]]]" \
      > /data/skin-overrides/new-belchertown/charts.conf
  '

run_chart_startup

cmp "${TEST_DATA}/skin-overrides/new-belchertown/charts.conf" \
  "${TEST_DATA}/skins/new-belchertown/charts.conf"

grep -qx "CUSTOM ABOUT PAGE" \
  "${TEST_DATA}/skins/new-belchertown/about.inc"

echo "Chart override fallback verified."

echo "=== INVALID REPLACEMENT CONFIGURATION REJECTION ==="

for scenario in invalid_override invalid_bundled; do
  echo "Testing ${scenario}"

  docker run --rm \
    --entrypoint /bin/sh \
    -e SCENARIO="${scenario}" \
    -v "${TEST_DATA}:/data" "${IMAGE}" -ec '
      active=/data/skins/new-belchertown
      override=/data/skin-overrides/new-belchertown

      : > "$active/charts.conf"

      printf "%s\n" "INSTALLED SKIN MUST SURVIVE" \
        > "$active/validation-marker.txt"

      if [ "$SCENARIO" = invalid_override ]; then
        printf "[broken\n" > "$override/charts.conf"
      else
        rm -f "$override/charts.conf"
      fi
    '

  if [[ "${scenario}" == invalid_override ]]; then
    if docker run --rm \
      --network none \
      -v "${TEST_DATA}:/data" "${IMAGE}" \
      > "${TEST_ROOT}/startup.log" 2>&1; then
      echo "Expected invalid override rejection" >&2
      exit 1
    fi
  else
    if docker run --rm \
      --network none \
      --user 0 \
      --entrypoint /bin/sh \
      -v "${TEST_DATA}:/data" "${IMAGE}" -ec '
        bundled=/opt/weewx-extensions/weewx-belchertown-new/new-belchertown

        rm -f "$bundled/charts.conf"
        printf "[broken\n" > "$bundled/charts.conf.example"

        exec /usr/local/bin/start-weewx-rtldavis-overlay
      ' > "${TEST_ROOT}/startup.log" 2>&1; then
      echo "Expected invalid bundled configuration rejection" >&2
      exit 1
    fi
  fi

  grep -q "Invalid Belchertown chart configuration" \
    "${TEST_ROOT}/startup.log"

  if grep -q "Installing/updating weewx-rtldavis driver" \
    "${TEST_ROOT}/startup.log"; then
    echo "Driver modified before replacement validation" >&2
    exit 1
  fi

  test ! -s "${TEST_DATA}/skins/new-belchertown/charts.conf"

  grep -qx "INSTALLED SKIN MUST SURVIVE" \
    "${TEST_DATA}/skins/new-belchertown/validation-marker.txt"

  echo "${scenario} rejection verified."
done

# Restore a valid configuration for the remaining smoke tests.
run_chart_startup

cmp "${TEST_DATA}/skins/new-belchertown/charts.conf.example" \
  "${TEST_DATA}/skins/new-belchertown/charts.conf"

echo "=== READ-ONLY DATA REJECTION ==="
if docker run --rm -v "${TEST_DATA}:/data:ro" "${IMAGE}" \
  > "${TEST_ROOT}/readonly.log" 2>&1; then
  echo "Expected read-only startup failure" >&2
  exit 1
fi
grep -q "must be writable by uid:gid" "${TEST_ROOT}/readonly.log"

echo "=== INSTALLED MODULES AND IMPORTS ==="

docker run --rm \
  --entrypoint /opt/venv/bin/python \
  -v "${TEST_DATA}:/data" \
  -v "${ROOT}/tools/validate-rtldavis.py:/tmp/validate.py:ro" \
  -v "${ROOT}/test-assets/rtldavis/source-manifest.json:/tmp/manifest.json:ro" \
  "${IMAGE}" \
  /tmp/validate.py \
  --manifest /tmp/manifest.json \
  --variant "$VARIANT" \
  --directory /data/bin/user \
  --imports

echo "=== SELF-CONTAINED MQTT DEPENDENCIES ==="

docker run --rm -i \
  --network none \
  --entrypoint /opt/venv/bin/python \
  "${IMAGE}" - << 'PYTHON'
import importlib
import importlib.util
import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path

persistent = Path("/data/lib/python/site-packages")

assert not persistent.exists() or not any(persistent.iterdir()), (
    "Expected an empty persistent Python package directory"
)

dist = distribution("paho-mqtt")
location = Path(dist.locate_file("")).resolve()

assert dist.version == "2.1.0", dist.version
assert location.is_relative_to(Path("/opt/venv")), location

print(f"PASS: Paho MQTT {dist.version} installed in {location}")

module = importlib.import_module("paho.mqtt.client")

assert Path(module.__file__).resolve().is_relative_to(
    Path("/opt/venv")
)

print("PASS: Paho MQTT imported from image virtual environment")

extensions = Path("/opt/weewx-extensions")

for name, path in (
    ("MQTTSubscribe", extensions / "MQTTSubscribe/MQTTSubscribe.py"),
    ("mqtt", extensions / "weewx-mqtt/mqtt.py"),
):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

    print(f"PASS: Bundled MQTT extension imported: {name}")

subprocess.run(
    [sys.executable, "-m", "pip", "check"],
    check=True,
)

print("PASS: No persistent Python packages required")
PYTHON

echo "=== RUNTIME DEPENDENCIES ==="

docker run --rm \
  --entrypoint /bin/sh \
  -v "${TEST_DATA}:/data" \
  "${IMAGE}" \
  -ec '
        command -v rtl_test
        command -v rtl_fm
        test ! -e /usr/local/bin/rtldavis
        test -f /data/bin/user/MQTTSubscribe.py
        test -f /data/bin/user/mqtt.py
        /opt/venv/bin/python -c "
import numpy
import ctypes.util
assert ctypes.util.find_library(\"rtlsdr\")
print(\"NumPy:\", numpy.__version__)
"
    '

echo "Complete RTL-Davis image smoke test passed."
