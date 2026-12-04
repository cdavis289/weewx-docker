# weewx-docker 🌩🐳 #

[![GitHub Build Status](https://github.com/cdavis289/weewx-docker/workflows/Build/badge.svg)](https://github.com/cdavis289/weewx-docker/actions)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/cdavis289/weewx-docker/badge)](https://securityscorecards.dev/viewer/?uri=github.com/cdavis289/weewx-docker)
[![CII Best Practices](https://bestpractices.coreinfrastructure.org/projects/6003/badge)](https://bestpractices.coreinfrastructure.org/projects/6003)
[![CodeQL](https://github.com/cdavis289/weewx-docker/workflows/CodeQL/badge.svg)](https://github.com/cdavis289/weewx-docker/actions/workflows/codeql-analysis.yml)
[![WeeWX Version](https://img.shields.io/github/v/release/cdavis289/weewx-docker?color=brightgreen)](https://github.com/cdavis289/weewx-docker/releases)

[![GHCR](https://img.shields.io/badge/container-ghcr.io-blue)](https://github.com/cdavis289/weewx-docker/pkgs/container/weewx)
[![GitHub package](https://img.shields.io/badge/package-weewx-blue)](https://github.com/cdavis289/weewx-docker/pkgs/container/weewx)
[![Platforms](https://img.shields.io/badge/platforms-amd64%20%7C%20arm%2Fv6%20%7C%20arm%2Fv7%20%7C%20arm64%20%7C%20ppc64le%20%7C%20riscv64%20%7C%20s390x-blue)](https://github.com/cdavis289/weewx-docker/pkgs/container/weewx)

This docker container can be used to quickly get a
[WeeWX](http://weewx.com) instance up and running.

## Available images ##

This repository publishes three image families:

- [Base WeeWX](https://github.com/cdavis289/weewx-docker/pkgs/container/weewx):
  standard WeeWX with conventional station drivers.
- [Python RTL-Davis](/cdavis289/weewx-docker/pkgs/container/weewx-rtldavis):
  WeeWX with the maintained Python RTL-SDR receiver.

- [RTL-Davis testing][testing-package]:
  an isolated receiver testing environment with an extended archive schema
  and receiver diagnostics.

The production and testing RTL-Davis images share the maintained Python
receiver and its dependencies. See the
[driver releases](https://github.com/cdavis289/weewx-rtldavis-py/releases)
for driver release information.

No separate Go receiver is needed.

The production image also vendors MQTTSubscribe, a maintained WeeWX MQTT
extension and Belchertown New. The testing image excludes these extensions
and provides a minimal configuration intended for receiver evaluation,
diagnostics and driver development.

For reproducible deployments, use an explicit image version. The `latest`
tag is movable and may change after a release; existing running containers
do not change until recreated with a newly pulled image.

## Running Python RTL-Davis ##

This is an alternative to the base WeeWX example below. It requires an
RTL-SDR USB dongle, an appropriate Davis wireless station and host USB access.

```yaml
services:
  weewx:
    image: ghcr.io/cdavis289/weewx-rtldavis:5.6.0
    pull_policy: never
    restart: unless-stopped
    stop_grace_period: 90s
    group_add:
      - "${RTL_SDR_GID:?Set the host RTL-SDR group GID}"
    device_cgroup_rules:
      - "c 189:* rw"
    volumes:
      - /dev/bus/usb:/dev/bus/usb
      - ./data:/data
```

The RTL-Davis variant runs as uid/gid 1000 by default. Prepare the host
volume permissions and a restricted USB udev rule, then set
`RTL_SDR_GID` to the numeric host device group in your Compose environment.
See [non-root migration](docs/rtldavis-production.md#non-root-runtime-migration)
for existing installations, report directories and rollback considerations.

With `pull_policy: never`, pull the image explicitly before starting:

```console
docker pull ghcr.io/cdavis289/weewx-rtldavis:5.6.0
docker compose up -d --no-deps --pull never weewx
```

Configure `[Rtldavis]` in `data/weewx.conf`, setting
`driver = user.rtldavis`, your frequency plan and your ISS channel.
Use the dongle serial number for `device` if multiple SDRs are attached.
See the [Python driver](https://github.com/cdavis289/weewx-rtldavis-py)
for the complete configuration reference.

The image copies its vendored driver and MQTT extension files to
`/data/bin/user` at startup and installs the Belchertown New skin under
`/data/skins/new-belchertown`. Existing valid chart configurations are
preserved byte-for-byte. Missing chart configurations are initialized
from a persistent chart override, if present, or the bundled default.

Empty or whitespace-only chart configurations are backed up under
`/data/skin-backups/new-belchertown` and replaced with a valid
configuration. Malformed configurations or configurations without
chart groups are rejected before installed extension files are replaced.

A valid existing `charts.conf` takes precedence over a persistent
chart override. Validation checks configuration syntax and the presence
of chart groups, not every chart option or report setting.

Other files at these paths may be replaced. Back up `/data` before
upgrading. The bundled services still need configuration for your
broker, topics, credentials and reports. See
[RTL-Davis production maintenance](docs/rtldavis-production.md).

The RTL-Davis production image bundles Paho MQTT in its Python virtual
environment. A separate persistent Paho MQTT installation is not required
for the bundled MQTT extensions. Existing persistent packages are not
automatically removed; see the production maintenance guide for cleanup
and rollback procedures.

## Running the RTL-Davis testing container ##

The testing image provides an isolated WeeWX environment for evaluating
receiver performance, collecting diagnostics and validating driver changes.

| Feature | Production | Testing |
| --- | --- | --- |
| Python RTL-Davis receiver | Included | Included |
| Receiver and gust diagnostics | Included | Included |
| MQTT extensions | Included | Excluded |
| Belchertown New | Included | Excluded |
| External publishing services | Supported | Restricted |
| Automatic testing archive initialization | No | Yes |
| Extended wind validation archive | Requires configuration | Included |

Both RTL-Davis images are published for AMD64 and ARM64.

### Quick start ###

Pull the testing image:

```console
docker pull ghcr.io/cdavis289/weewx-rtldavis-test:develop
```

Create a dedicated testing data directory:

```console
mkdir -p testing-data
sudo chown 1000:1000 testing-data
```

Initialize the configuration and database without accessing an SDR:

```console
docker run --rm \\
  --network none \\
  -v "$PWD/testing-data:/data" \\
  ghcr.io/cdavis289/weewx-rtldavis-test:develop \\
  --init-only
```

Edit `testing-data/weewx.conf` and configure the station location,
latitude, longitude and altitude.

In the Rtldavis section, configure the dedicated testing receiver:

```ini
[Rtldavis]
    driver = user.rtldavis
    hardware_name = RTL-Davis Test Receiver
    device = REPLACE_WITH_SDR_SERIAL
    transceiver_frequency = US
    iss_channel = 8
```

Replace the SDR serial, frequency plan and ISS channel with the
appropriate values for your installation.

When running production and testing receivers simultaneously, use
separate SDRs and independent data directories.

### Docker Compose deployment ###

Use the supplied [testing Compose example](docker-compose.testing.yml).

Set the supplemental group to the numeric host group with permission
to access the SDR. The value below is an example only:

```console
export RTL_SDR_GID=46
export RTL_DAVIS_TEST_IMAGE=ghcr.io/cdavis289/weewx-rtldavis-test:develop
```

The Compose example runs without network access and without privileged
mode. It exposes the host USB bus, so correct SDR serial selection and
host USB permissions are important.

Start the testing service:

```console
docker compose -f docker-compose.testing.yml up -d
```

Monitor receiver acquisition and archive generation:

```console
docker compose -f docker-compose.testing.yml logs -f
```

Stop only the testing service:

```console
docker compose -f docker-compose.testing.yml stop
```

### Persistent testing data ###

| Path under testing-data | Purpose |
| --- | --- |
| `weewx.conf` | Testing configuration |
| `archive/weewx-test.sdb` | SQLite weather archive |
| `bin/user` | Driver and testing schema modules |
| `receiver-diagnostics` | Receiver diagnostic captures |
| `gust-diagnostics` | Gust diagnostic captures |

The archive includes twelve additional wind validation observations
and corresponding daily summary tables.

These fields require a compatible driver and appropriate configuration
before they will contain observations.

Receiver diagnostics and gust diagnostic captures are enabled by
default. Diagnostic storage controls are provided in the configuration.

Existing configuration and compatible database records are preserved
when the testing container is recreated. Bundled driver and schema
files are refreshed at startup.

### Image upgrades ###

For repeatable receiver testing, prefer a commit-specific tag or image
digest rather than a movable development tag.

Stop the testing service and back up its data directory before
changing the image version. Pull the new image explicitly and recreate
the service using the same data directory.

The testing entrypoint validates existing database compatibility
rather than automatically performing schema migrations.

See the complete [RTL-Davis testing guide](docs/rtldavis-testing.md)
for USB permissions, configuration, database queries, diagnostics,
A/B receiver testing and troubleshooting.

## Running ##

The easiest way to start the container is to create a
`docker-compose.yml` similar to the following.  If you use a
serial port to connect to your weather station, make sure the
container has permissions to access the port.

Modify any paths or devices as needed:

```yaml
---
name: "weewx"

services:
  weewx:
    image: ghcr.io/cdavis289/weewx:5
    volumes:
      - type: bind
        source: ./data
        target: /data
    devices:
      - "/dev/ttyUSB0:/dev/ttyUSB0"
```

1. Create a directory on the host to store the configuration and database files:

    ```console
    mkdir data
    chown 1000:1000 data
    ```

1. If this is the first time running weewx, use the following command to start
   the container and generate a configuration file:

    ```console
    docker compose run --rm weewx
    ```

1. The configuration file will be created in the `data` directory.  You should
   edit this file to match the setup of your weather station.

1. When you are satisfied with configuration the container can be started in the
   background with:

    ```console
    docker compose up --detach
    ```

## Running as a different user ##

By default the container runs as the non-root `weewx` user (uid/gid
`1000`), which is why the `data` directory is assigned to `1000:1000` in
the steps above.

The container also supports running under an **arbitrary `uid:gid`**.

```yaml
services:
  weewx:
    image: ghcr.io/cdavis289/weewx:5
    user: "1234:1234"
    volumes:
      - type: bind
        source: ./data
        target: /data
```

The only requirement is that the volume mounted at `/data` be writable
by the `uid` the container runs as.  For a bind mount, make the host
directory writable by that user:

```console
mkdir data
chown 1234:1234 data
```

## Upgrading ##

1. Stop the running container:

    ```console
    docker compose down
    ```

1. Pull the selected image from GHCR. If you use
   `pull_policy: never`, pull the image explicitly with
   `docker pull IMAGE:TAG` before recreating the service:

    ```console
    docker compose pull
    ```

1. Update your configuration file (a backup will be created):

    ```console
    docker compose run --rm weewx station upgrade
    ```

1. Read through the new configuration and verify.
   It is helpful to `diff` the new config with the backup.  Check the
   [WeeWX Upgrade Guide](http://weewx.com/docs/upgrading.htm#Instructions_for_specific_versions)
   for instructions for specific versions.

1. Start the container up with the new image version:

    ```console
    docker compose up --detach
    ```

## Migrating ##

If you are migrating a WeeWX installation, you need to configure the logger to
write to the console. Add the following to your `weewx.conf` file to see the log
output in the container logs:

```ini
[Logging]
    [[root]]
        level = INFO
        handlers = console,
```

## Installing WeeWX Extensions ##

If arguments are passed to the container, they are forwarded on to the
[`weectl`](https://weewx.com/docs/5.6/utilities/weectl-about/) command.  This
can be used to install extensions:

```console
docker compose run --rm weewx \
  extension install --yes \
  https://github.com/matthewwall/weewx-windy/archive/master.zip
```

```console
docker compose run --rm weewx \
  extension install --yes \
  https://github.com/matthewwall/weewx-mqtt/archive/master.zip
```

## Installing Python Packages ##

To install and persist Python packages, use the `pip` command. The libraries
will be installed into the `data` volume, ensuring they persist between
container restarts.

```console
docker compose run --rm --entrypoint pip weewx \
  install git+https://github.com/felddy/weewx-home-assistant@v1.0.0
```

## Image tags ##

| Image:tag | Description |
| --- | --- |
| `ghcr.io/cdavis289/weewx:5` | Latest image matching the major version. |
| `ghcr.io/cdavis289/weewx:5.6` | Latest image matching the major and minor version. |
| `ghcr.io/cdavis289/weewx:5.6.0` | Exact image version. |

See the
[GHCR package](https://github.com/cdavis289/weewx-docker/pkgs/container/weewx)
for all supported base image tags. The RTL-Davis variant is published at
`ghcr.io/cdavis289/weewx-rtldavis:5.6.0`, with the
latest full release also available as `:latest`.
See the [RTL-Davis package](/cdavis289/weewx-docker/pkgs/container/weewx-rtldavis)
for its supported tags.

The RTL-Davis testing image is published separately at
`ghcr.io/cdavis289/weewx-rtldavis-test`.

| Tag | Purpose |
| --- | --- |
| `develop` | Latest successful development branch build |
| `sha-*` | Commit-specific build |
| `pr-*` | Pull request build |

See the [testing image package][testing-package]
for available tags.

For formal receiver comparisons, record the exact image digest.

## Volumes ##

| Mount point | Purpose                                                                                           |
| ----------- | ------------------------------------------------------------------------------------------------- |
| `/data`     | [WeeWX root](https://weewx.com/docs/5.6/usersguide/where/#location-of-weewx-components) directory |

## Building from source ##

Build the image locally using this git repository as the [build context](https://docs.docker.com/engine/reference/commandline/build/#git-repositories):

```console
docker build \
  --tag ghcr.io/cdavis289/weewx:5.6.0 \
  https://github.com/cdavis289/weewx-docker.git#develop
```

## Cross-platform builds ##

To create images that are compatible with other platforms you can use the
[`buildx`](https://docs.docker.com/buildx/working-with-buildx/) feature of
Docker:

1. Copy the project to your machine using the `Clone` button above
   or the command line:

    ```console
    git clone https://github.com/cdavis289/weewx-docker.git
    cd weewx-docker
    ```

1. Build the image using `buildx`:

    ```console
    docker buildx build \
      --platform linux/amd64 \
      --output type=docker \
      --tag ghcr.io/cdavis289/weewx:5.6.0 .
    ```

## Contributing ##

We welcome contributions!  Please see [`CONTRIBUTING.md`](CONTRIBUTING.md) for
details.

## License ##

This project is released as open source under the [MIT license](LICENSE).

All contributions to this project will be released under the same MIT license.
By submitting a pull request, you are agreeing to comply with this waiver of
copyright interest.

[testing-package]:
  https://github.com/cdavis289/weewx-docker/pkgs/container/weewx-rtldavis-test
