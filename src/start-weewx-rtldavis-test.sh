#!/usr/bin/env bash
set -euo pipefail

echo "Starting WeeWX RTL-Davis testing image"

if [ ! -w /data ]; then
  echo "ERROR: /data must be writable by uid:gid $(id -u):$(id -g)." >&2
  exit 1
fi

if [ ! -f /data/weewx.conf ]; then
  echo "ERROR: Missing /data/weewx.conf." >&2
  exit 1
fi

mkdir -p /data/bin/user

if [ ! -w /data/bin/user ]; then
  echo "ERROR: /data/bin/user is not writable." >&2
  exit 1
fi

echo "Installing RTL-Davis testing driver modules"

cp /opt/weewx-extensions/weewx-rtldavis/rtldavis*.py \
  /data/bin/user/

if [ -f /opt/weewx-extensions/weewx-rtldavis/rtldavis_receiver_diagnostics.py ] \
  && [ ! -e /opt/weewx-extensions/weewx-rtldavis/rtldavis_phase_c_diagnostics.py ]; then
  rm -f /data/bin/user/rtldavis_phase_c_diagnostics.py
fi

echo "Starting WeeWX receiver testing"

exec weewxd --config /data/weewx.conf
