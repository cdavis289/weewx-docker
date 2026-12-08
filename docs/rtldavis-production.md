# RTL-Davis production maintenance #

The Docker image uses the standalone Python driver maintained at
cdavis289/weewx-rtldavis-py.

## Source provenance ##

Dockerfile.rtldavis records the driver version, custom production
release, repository and exact source commit.

The source manifest records SHA-256 checksums for all eight driver
modules, before and after Docker-specific customizations.

## Automated updates ##

Only published stable vX.Y.Z-prod.N releases from the maintained
Python fork are eligible for automated updates.

The updater rejects downgrades, moved installed release tags,
unexpected module sets and inconsistent driver versions.

Upstream releases are monitored separately through a read-only
GitHub Actions workflow. Upstream releases are not directly vendored.

Automated updates create pull requests. They do not deploy containers.

## Local validation ##

Run from the Docker repository root:

```bash
python3 tools/test-rtldavis-updater.py
python3 tools/validate-rtldavis.py --dockerfile Dockerfile.rtldavis
```

Build a candidate:

```bash
docker build -f Dockerfile.rtldavis -t weewx-rtldavis:candidate .
```

Validate the candidate:

```bash
bash tools/test-rtldavis-image.sh weewx-rtldavis:candidate
```

The smoke test uses disposable containers and temporary data.
It does not access the production database or USB receiver.

## Non-root runtime migration ##

The RTL-Davis image defaults to the base image's `weewx` user
(uid/gid 1000). The host must grant that user write access to the
mounted data, diagnostics, database and report directories, and
read/write access to the RTL-SDR USB device. Check numeric ownership
with `stat` and `ls -ln` before changing permissions.

Use a host udev rule restricted to the actual dongle's vendor/product
IDs (and serial if needed), with a dedicated group and mode 0660.
Pass that group's numeric GID through Compose `group_add`. For USB
re-enumeration, bind /dev/bus/usb and allow USB character devices
(major 189) using `device_cgroup_rules: ["c 189:* rw"]` on a
rootful Linux Docker host. Host device permissions still apply.
Do not use privileged mode or world-writable USB permissions.

For an existing installation, back up the configuration, database and
diagnostic files before migrating ownership. Verify the actual host
paths and intended owner; do not recursively chown unrelated mounts.
The overlay no longer changes ownership on non-root startup.
An explicit Compose `user: "0:0"` remains a temporary compatibility
override, but forfeits non-root isolation.

CI verifies default UID/GID, extension integrity, writable temporary
volume startup, charts preservation and read-only volume rejection.
It cannot establish physical USB reception. Test a candidate on a
spare receiver or after the current production comparison ends, without
sharing the live database or USB dongle with another receiver.

## MQTT runtime dependencies ##

The RTL-Davis production image includes Paho MQTT in its application
virtual environment under `/opt/venv`. MQTTSubscribe and the bundled
MQTT publishing extension do not require a manually installed Paho MQTT
package in the persistent data directory.

The testing image excludes Paho MQTT and the production MQTT extensions.
The general-purpose WeeWX base image remains unchanged.

### Existing persistent installations ###

Earlier installations may contain manually installed packages under
`/data/lib/python/site-packages`. This directory is included in
`PYTHONPATH`, so persistent packages can take precedence over packages
provided by the image.

The production entrypoint does not automatically uninstall or delete
persistent packages. Other installed extensions may depend on them.

Before removing redundant or unused packages:

1. Inventory installed packages, their locations and reverse dependencies.
1. Inspect the active WeeWX services and report configuration.
1. Back up the persistent Python package directory outside the active
   data mount, preserving ownership and permissions.
1. Test the proposed cleanup using a disposable data directory and the
   intended production image.
1. Verify dependency consistency, required module imports and package
   installation locations.
1. Stop the production container before changing persistent packages.
1. Quarantine only the packages verified to be redundant or unused.
1. Recreate the container using the validated production image.
1. Verify weather acquisition, archive records, MQTT publishing,
   MQTT subscriptions and report generation.

A persistent Paho MQTT installation may be removed after confirming that
the replacement image provides a compatible version.

Unused Home Assistant integration packages and their dependencies may
also be removed if no active extension requires them. Do not remove
packages solely because they have no declared reverse dependencies;
manually installed WeeWX extensions may import them directly.

### Legacy skin cleanup ###

Inactive third-party skins, user modules, installer registrations and
obsolete backup files may be archived after verifying that no active
report or service references them.

Preserve custom chart configurations and other user modifications.
Avoid using an extension uninstaller when legacy and active extensions
may share files or configuration entries.

### Rollback ###

Retain the previous image and the original persistent package directory.
If cleanup causes a runtime regression, stop the container, restore the
quarantined files and recreate the container using the previous image.

Persistent dependency cleanup does not require an archive schema change.
Do not restore an older weather database solely to reverse a package
cleanup, as this could discard newly collected records.

## Deployment ##

Complete live receiver validation before publishing the first
production release or replacing the production receiver.

Retain the previous working image, configuration and database
backup for rollback.

## Driver variants ##

The default production and testing image remains diagnostic. The release
updater vendors the full source from an approved immutable release tag and
requires all three published ZIP names for variant-aware source. Existing
legacy releases retain their eight-module layout. No driver pin changes
are made by the variant integration itself.

After a variant-aware release is vendored, build a standard image using
the following command:

```bash
docker build -f Dockerfile.rtldavis \
  --build-arg RTL_DAVIS_VARIANT=standard \
  -t weewx-rtldavis:standard .
```

This is opt-in; the normal production build remains diagnostic. Standard
removes research modules from the final runtime filesystem (the Docker build
layers still contain the full vendored source) and rejects enabled research
options. Disable them explicitly in existing station configurations
before switching. Keep the database and capture directories unchanged. The
standard driver supports basic RF health summaries, but not the complete
research telemetry consumed by existing monitoring and comparison tools.
