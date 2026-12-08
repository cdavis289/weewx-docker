# RTL-Davis testing container #

The RTL-Davis testing image provides an isolated WeeWX environment
for evaluating the Python RTL-Davis receiver, testing driver changes
and collecting receiver diagnostics.

It shares receiver dependencies and driver modules with the production
RTL-Davis image, but excludes MQTTSubscribe, MQTT publishing,
Belchertown New and the production startup overlay.

## Requirements ##

- Docker Engine and Docker Compose.
- An AMD64 or ARM64 Linux host.
- A compatible RTL-SDR USB receiver.
- A compatible Davis wireless weather station.
- A writable testing data directory.
- Permission to access the testing SDR.

When running production and testing receivers simultaneously, use
separate SDRs with distinct serial numbers and independent data
directories.

## Image selection ##

Pull the development image:

```console
docker pull ghcr.io/cdavis289/weewx-rtldavis-test:develop
```

For reproducible testing, use a commit-specific image tag or digest.
The develop tag is movable and should not be used to identify a
specific test candidate.

See the [testing image package][testing-package]
for available tags.

## Initialize the testing environment ##

Create a dedicated data directory:

```console
mkdir -p testing-data
sudo chown 1000:1000 testing-data
```

Initialize the configuration and archive without accessing receiver
hardware:

```console
docker run --rm \
  --network none \
  -v "$PWD/testing-data:/data" \
  ghcr.io/cdavis289/weewx-rtldavis-test:develop \
  --init-only
```

The initialization command exits after preparing the testing
environment. Existing configuration and compatible archive data
are preserved.

## Configure the weather station ##

Edit `testing-data/weewx.conf`.

Update the location, latitude, longitude and altitude in the
`[Station]` section.

Configure the dedicated receiver:

```ini
[Rtldavis]
    driver = user.rtldavis
    hardware_name = RTL-Davis Test Receiver
    device = REPLACE_WITH_SDR_SERIAL
    transceiver_frequency = US
    iss_channel = 8
```

Replace the device placeholder with the serial number of the
dedicated testing SDR.

Select the frequency plan appropriate for your region and configure
the ISS channel to match your weather station.

See the [Python RTL-Davis driver][python-driver]
for additional receiver configuration options.

## USB access ##

The container runs as a non-root user with uid/gid 1000 by default.

Use restricted host udev permissions and the appropriate supplemental
group to grant access to the testing SDR.

Inspect the USB devices on the host:

```console
lsusb
ls -l /dev/bus/usb/*/*
```

Identify the USB device corresponding to the dedicated testing SDR.

Avoid privileged containers. Prefer mapping only the required USB
device when possible.

USB bus and device numbers can change after unplugging a receiver
or rebooting the host. Verify the device mapping before starting
the container.

See [production USB permissions][usb-permissions]
for additional host permission guidance.

Do not run receiver discovery or hardware test utilities against an
SDR that is already in use.

## Starting the container ##

Use the supplied `docker-compose.testing.yml` deployment example.

Configure its image tag, testing data directory, USB device and
supplemental group before starting the service.

Do not share the production data directory with the testing
container.

After starting the container, inspect its logs for:

- Successful testing database validation.
- Successful configuration validation.
- Receiver acquisition.
- Incoming Davis transmitter packets.
- Periodic receiver diagnostic summaries.
- Archive record generation.

## Persistent storage ##

The container stores its configuration, archive and diagnostic
captures under `/data`.

| Path | Purpose |
| --- | --- |
| `/data/weewx.conf` | Persistent testing configuration |
| `/data/archive/weewx-test.sdb` | SQLite weather archive |
| `/data/bin/user` | Installed driver and schema modules |
| `/data/receiver-diagnostics` | Receiver diagnostic captures |
| `/data/gust-diagnostics` | Wind gust diagnostic captures |

Bundled driver modules and the testing schema are synchronized
at startup. Local modifications to these installed files may
be overwritten.

## Testing archive ##

The testing database extends the standard WeeWX extended archive
schema with twelve wind validation observations:

| Observation | Purpose |
| --- | --- |
| `windGust10` | Ten-minute wind gust observation |
| `windGust10Raw` | Raw ten-minute wind gust observation |
| `windGust5Rx` | Receiver-derived five-minute gust |
| `windGust10Rx` | Receiver-derived ten-minute gust |
| `windGust10RxAtIss` | Receiver-derived gust at the ISS observation |
| `windGust10Age` | Age of the ISS gust observation |
| `windGust10Timestamp` | Timestamp associated with the gust observation |
| `windGust5RxSamples` | Five-minute receiver sample count |
| `windGust10RxSamples` | Ten-minute receiver sample count |
| `windGust10RxSpan` | Ten-minute receiver sample coverage span |
| `windGust10RxSamplesAtIss` | Receiver sample count at the ISS observation |
| `windGust10RxSpanAtIss` | Receiver sample coverage span at the ISS observation |

These observations also have daily summary tables.

The default archive interval is 300 seconds.

The presence of these database columns does not guarantee that
the installed driver populates them. A compatible driver and
appropriate configuration are required.

The following options are disabled by default:

```ini
wind_gust10_enabled = False
wind_validation_archive_enabled = False
```

Enable these options only when testing a compatible driver.

## Database compatibility checks ##

The startup process creates a new archive when none exists.

Existing archives are checked for:

- SQLite database integrity.
- Required archive columns.
- Compatible column types.
- Required daily summary tables.

Incompatible databases are rejected rather than automatically
modified or replaced.

Back up the testing archive before performing any schema migration.
Do not use the production archive as the testing database.

## Receiver diagnostics ##

Receiver and frame diagnostics are enabled by default.

Relevant options in the Rtldavis section include:

```ini
frame_diagnostics_enabled = True
diagnostic_summary_enabled = True
diagnostic_summary_seconds = 300

receiver_diagnostics_enabled = True
receiver_diagnostics_path = /data/receiver-diagnostics
receiver_before_seconds = 180
receiver_after_seconds = 60
receiver_max_events = 20000
receiver_max_pending = 8
receiver_max_files = 100
```

Receiver diagnostic captures can be used to investigate reception
gaps, synchronization losses and other abnormal receiver behavior.

## Wind gust diagnostics ##

Wind validation and gust diagnostic capture are enabled by default.

```ini
wind_validation_enabled = True
wind_validation_summary_seconds = 60

gust_diagnostics_enabled = True
gust_diagnostics_path = /data/gust-diagnostics
gust_absolute_threshold_mph = 50
gust_ratio_threshold = 5
gust_ratio_minimum_mph = 25
gust_capture_before_seconds = 300
gust_capture_after_seconds = 60
gust_diagnostics_max_files = 100
```

Adjust the capture thresholds to suit the testing objectives
and expected weather conditions.

## Diagnostic storage limits ##

The default configuration includes diagnostic storage controls:

```ini
diagnostic_storage_max_bytes = 52428800
diagnostic_cleanup_seconds = 300
diagnostic_write_retry_seconds = 30
```

The configured storage limit is 50 MiB. Receiver and gust
diagnostics also have individual file and capture limits.

Review the diagnostic directories periodically during extended
testing. The archive database is not governed by these diagnostic
capture limits.

## External services ##

The testing image intentionally restricts WeeWX engine services.

MQTT publishing, REST publishing and report generation are not
enabled in the default testing configuration.

Unsupported services in the engine service lists cause startup
validation to fail.

Do not copy an entire production configuration into the testing
environment. Start with the supplied testing configuration and
transfer only the required station and receiver settings.

## Inspecting the archive ##

Use SQLite on the host to inspect the testing database without
modifying it.

Examples require the SQLite command-line utility.

Inspect the latest archive records:

```console
sqlite3 -readonly testing-data/archive/weewx-test.sdb \
  "SELECT datetime(dateTime,'unixepoch','localtime'),
          rxCheckPercent, windSpeed, windGust
   FROM archive ORDER BY dateTime DESC LIMIT 10;"
```

Calculate average and minimum receiver coverage:

```console
sqlite3 -readonly testing-data/archive/weewx-test.sdb \
  "SELECT COUNT(rxCheckPercent),
          AVG(rxCheckPercent),
          MIN(rxCheckPercent)
   FROM archive;"
```

Inspect recorded wind validation observations:

```console
sqlite3 -readonly testing-data/archive/weewx-test.sdb \
  "SELECT datetime(dateTime,'unixepoch','localtime'),
          windGust, windGust10, windGust10Raw, windGust10Rx
   FROM archive ORDER BY dateTime DESC LIMIT 10;"
```

NULL wind validation observations are expected when the installed
driver or configuration does not populate those fields.

## A/B receiver testing ##

The production and testing containers can receive transmissions
from the same Davis weather station using separate SDRs.

For meaningful comparisons:

- Use distinct SDR serial numbers.
- Use independent persistent data directories.
- Match frequency plans and transmitter channels.
- Match archive intervals and unit systems.
- Record the exact image digest and driver revision.
- Compare overlapping complete archive intervals.
- Exclude partial startup intervals.
- Avoid changing test conditions during an evaluation.

A second test phase with the SDR assignments exchanged can help
distinguish receiver hardware differences from driver behavior.

## Comparing receiver archives ##

Use the standard-library comparison utility on the host. It opens
existing SQLite archives in read-only mode and does not require
access to either SDR or a container restart.

From the repository root, substitute your archive paths:

```bash
python3 tools/compare-rtldavis.py \
  --baseline /path/to/production.sdb \
  --candidate testing-data/archive/weewx-test.sdb \
  --start "2026-12-03T13:05:18-08:00" \
  --end "2026-12-03T22:25:00-08:00" \
  --json comparison.json \
  --csv comparison.csv
```

Use explicit UTC offsets for fixed experiment boundaries. Select
the actual candidate startup time or a later stable test boundary.
Archive timestamps represent the end of each interval. The tool
includes only intervals fully contained in the requested window.
The default archive interval is five minutes; use the interval
option when both archives use a different fixed interval.

Alternatively, use a rolling window ending at the earlier of
the two latest archive timestamps:

```bash
python3 tools/compare-rtldavis.py \
  --baseline /path/to/production.sdb \
  --candidate testing-data/archive/weewx-test.sdb \
  --hours 24
```

A rolling window can include earlier driver runs or periods before
a receiver started. Use fixed boundaries for formal evaluations.

The console and JSON reports contain:

- Expected, present, matched and missing archive intervals.
- Receiver coverage count, mean, extrema, median and percentiles.
- Receiver comparison counts using a tolerance of 0.000001
  percentage points.
- Matched observation count, mean bias, mean absolute error
  and maximum absolute difference.
- Per-archive observation availability and NULL counts in JSON.

Supported weather observations are normalized to US units,
including conversions from WeeWX METRIC and METRICWX records.
Wind direction differences use the shortest signed angular
distance. Linear means and percentiles of absolute bearings
are omitted. Bias is always candidate minus baseline.
Receiver differences are percentage points, not relative percent.

Missing records, NULL observations and unsupported columns are
distinct. A missing value is never replaced with zero. The
individual archive statistics can include unmatched records;
paired statistics use only matched non-NULL observations.

JSON contains the comparison window, database paths, coverage
counts and observation statistics. CSV contains observation
summary rows, not individual archive records. Both optional
exports refuse to overwrite an existing file. Each archive
is read independently; the tool does not create a simultaneous
snapshot of two live databases. For exact repeatability, use
fixed boundaries and archives whose records are no longer changing.

The comparison tool does not infer which driver produced each
record. Record driver commits, SDR assignments, image digests
and any restarts separately. Standard wind gust agreement does
not establish the accuracy of extended ISS gust observations.
Optional extended wind and RF analysis is described below.

Run the offline regression tests with:

```bash
python3 -W error::ResourceWarning tools/test-rtldavis-comparison.py
```

## Extended wind and RF comparison ##

Add the wind-validation option to summarize the twelve extended
archive observations for each receiver independently.

```bash
python3 tools/compare-rtldavis.py \
  --baseline /path/to/production.sdb \
  --candidate testing-data/archive/weewx-test.sdb \
  --start "2026-12-03T13:05:18-08:00" \
  --wind-validation \
  --json wind-comparison.json
```

Calibration errors are ISS gust minus the receiver maximum aligned
to the ISS report timestamp. Raw and corrected errors use the same
paired observations. The report includes bias, mean absolute error,
root mean square error, maximum absolute error and counts of
improved, degraded and unchanged observations.

The quality-filtered analysis uses these advisory defaults:

| Option | Default |
| --- | --- |
| `--min-history-span` | 590 seconds |
| `--max-iss-age` | 120 seconds |
| `--min-iss-samples` | 180 samples |

The thresholds apply to the archived ISS-aligned history, not to
driver operation. Quality flags may overlap. The unique qualified
report analysis keeps the first qualifying record for each distinct
ISS timestamp. Distinct timestamps do not guarantee statistically
independent wind measurements.

The receiver is a comparison reference, not an independently
calibrated anemometer. Improved agreement does not establish
absolute wind accuracy. The timestamp residual is an internal
consistency check, not proof of physical timing accuracy.

For RF diagnostics, save timestamped logs from the relevant
containers. Use explicit UTC offsets and inspect the resulting
log time ranges. Docker rotation or retrieval limitations may
leave incomplete logs.

```bash
docker logs --timestamps weewx > baseline.log 2>&1
docker logs --timestamps weewx-rtldavis-test > candidate.log 2>&1

python3 tools/compare-rtldavis.py \
  --baseline /path/to/production.sdb \
  --candidate testing-data/archive/weewx-test.sdb \
  --start "2026-12-03T13:05:18-08:00" \
  --wind-validation \
  --baseline-log baseline.log \
  --candidate-log candidate.log \
  --baseline-data-dir /path/to/production-data \
  --candidate-data-dir testing-data \
  --json diagnostic-comparison.json
```

The RF parser expects an explicit offset-bearing timestamp at
the beginning of each relevant log line. Counter summaries are
already interval deltas and must not be differenced again.
The tool excludes nominal intervals crossing the start boundary,
duplicate timestamps within a group, and overlapping summaries
beyond a two-second tolerance. Negative counter deltas are
flagged and excluded from the affected totals.

Nominal coverage is the sum of accepted summary durations divided
by the complete archive window duration. It is an estimate, not
proof of continuous reception, and can be affected by timing
jitter. The largest summary gap measures time between summary
endpoints. Missing categories and counters are not zero errors.
The accepted-frame ratio uses only summaries containing both
valid accepted and missed-prediction counts. Demodulator CRC
attempts are not equivalent to lost ISS transmissions.

Queue maxima may reflect earlier activity during the driver's
lifetime. Health states describe sampled observations only.
The two receivers' diagnostic summaries need not end at the same
times, and their totals should not be compared without checking
coverage and time ranges.

Capture inventories inspect recognized regular filenames in
the default receiver-diagnostics and gust-diagnostics directories
under each supplied data directory. Legacy phase-C filenames in
the receiver directory are reported separately. A missing directory
is reported as unavailable. Retained counts are not historical
capture totals because retention may have deleted earlier files.
Custom capture directory layouts are not currently supported.

Extended wind and RF results are included in console and JSON
reports. The CSV export retains the standard archive comparison
format.

Run the additional offline regression suite with:

```bash
python3 -W error::ResourceWarning tools/test-rtldavis-diagnostics-comparison.py
```

## Experiment evaluation ##

Use the experiment runner to evaluate a fixed parallel test or a
two-phase SDR crossover against an explicit advisory policy.
Copy the supplied example and replace its placeholder identities,
paths and timestamps with the actual experiment metadata.

```bash
cp test-assets/rtldavis-testing/experiment.json.example experiment.json
python3 tools/evaluate-rtldavis-experiment.py \
  --config experiment.json --json experiment-report.json
```

The version-one JSON configuration requires an experiment ID,
a mode (parallel or crossover), and ordered, nonoverlapping
phases. Each phase declares an ID, start and end timestamps with
explicit UTC offsets, the archive interval in minutes, and baseline
and candidate receiver objects. Each receiver requires its SDR
serial, full driver commit SHA, SHA-256 image identity and archive
path. Optional log and data directory paths enable RF analysis
and retained capture inventories. Relative paths resolve against
the configuration file directory.

Record the immutable image digest or local image ID as appropriate,
and retain separate evidence of how the identity was obtained.
The runner treats these values as operator declarations; it does
not inspect containers or verify installed source bytes.
Crossover mode requires exactly two phases with exchanged SDR
serials, unchanged software identities for each role and the same
archive interval. The crossover summary reports equally weighted
phase RX biases and their difference, not a causal estimate of
hardware effects.

### Acceptance policy ###

Omitted thresholds use the following defaults. Override individual
values in the configuration thresholds object before collecting
evidence, rather than changing the policy to fit results.

| Threshold key | Default |
| --- | --- |
| `min_matched_intervals` | 288 |
| `min_archive_coverage_percent` | 99 |
| `min_candidate_rx_percent` | 99 |
| `max_rx_regression_pp` | 0.5 |
| `min_rf_coverage_percent` | 95 |
| `max_sync_losses` | 0 |
| `max_usb_errors` | 0 |
| `max_capture_write_failures` | 0 |
| `max_dropped_captures` | 0 |
| `min_unique_iss_reports` | 100 |
| `min_aligned_receiver_peak_mph` | 25 |
| `min_calibration_mae_improvement_percent` | 0 |

The minimum interval count corresponds to 24 hours at a five-minute
archive interval. RF checks require adequate nominal coverage and
complete valid counter observations for the relevant groups.
USB errors aggregate the reported USB fault counters. Observed
candidate faults can fail even when other evidence is missing;
baseline faults exceeding policy require review.

Wind evaluation uses the default quality filters described above,
deduplicated qualified ISS timestamps and the aligned receiver peak
among those qualified observations. Improvement is measured relative
to raw MAE; zero raw MAE cannot establish a percentage improvement.
A peak threshold alone does not establish accuracy throughout a
high-wind range.

### Interpreting results ###

The advisory verdict is the worst result across checks and phases:
FAIL, INSUFFICIENT DATA, WARNING, or PASS, in descending severity.
Favorable measurements can remain insufficient when the required
sample count or wind range has not been reached. Missing evidence
must not be interpreted as zero faults. An omitted optional log
leaves RF evidence unavailable; a supplied nonexistent log path
is an input error.

The JSON report includes the original configuration, configuration
SHA-256, effective policy, per-phase comparison data and rule
results. Output files are created exclusively and never overwritten.
The configuration hash does not freeze the input archives or logs.
Save timestamped logs, capture inventories and fixed archive
snapshots separately when exact reproducibility is required.
Check log time ranges and summary coverage; Docker can return
incomplete logs even when its command succeeds.

The runner reads archives without modifying them and does not
access SDR hardware or perform deployment actions. Exit status
zero means a report was produced, not that the candidate passed.
Processing errors return a nonzero status. Review all findings
before making a production release decision.

Run the offline experiment tests with:

```bash
python3 -W error::ResourceWarning tools/test-rtldavis-experiment.py
```

## Experiment discovery ##

The host-side collector generates a version-one parallel experiment
configuration and an observed provenance report. It requires Python
3.11 or later, access to the local Docker CLI and readable host bind
mounts at the containers' /data paths. No SDR access is required.

From the repository root, substitute the actual container names and
choose a new output directory whose parent already exists:

```bash
python3 tools/collect-rtldavis-experiment.py \
  --baseline weewx \
  --candidate weewx-rtldavis-test \
  --experiment-id receiver-comparison \
  --start auto \
  --output experiment-discovery
```

The default start is the later of the two current container startup
timestamps. For formal experiments, preserve the original exact
startup timestamp and supply it explicitly with an offset. A start
preceding either current startup is rejected. Automatic mode cannot
reconstruct the original experiment after a restart.

The optional end is capped at the earlier archive high-water mark
and aligned to the archive interval. Inspect the selected boundaries
in provenance.json. Missing records within the window are assessed
by the evaluator, not by discovery.

The collector records immutable local image IDs, registry digests,
allowlisted labels, current container startup and restart metadata,
configuration fingerprints and installed driver module fingerprints.
It requires distinct configured SDRs and matching frequency plans,
ISS channels and archive intervals. Image IDs are used in the
evaluator's image_digest field; registry digests are recorded
separately. Label-declared revisions and observed installed files
do not attest which bytes a running process loaded or establish
historical configuration.

Archive discovery supports the explicit SQLite archive binding
configuration and paths under the host /data bind mount, with
relative SQLite roots interpreted under /data. Unsupported syntax,
missing files and ambiguous settings are rejected. Use
--baseline-archive or --candidate-archive for explicit host paths
within the corresponding bind mount when necessary.

Supply existing timestamped logs using --baseline-log and
--candidate-log to include RF analysis. The collector does not
retrieve or verify log coverage, and the generated configuration
references live archives and optional external logs. Keep a fixed
snapshot separately for repeatable evaluation. Docker-managed
named volumes and remote Docker hosts are not supported.

Evaluate the generated configuration with:

```bash
python3 tools/evaluate-rtldavis-experiment.py \
  --config experiment-discovery/experiment.json \
  --json experiment-discovery/evaluation.json
```

The collector uses the default advisory thresholds and does not
deploy candidates or change running containers. The output directory
must not already exist. Protect provenance and any saved evidence
from unintended disclosure.

Run the offline collector regression tests with:

```bash
python3 -W error::ResourceWarning tools/test-rtldavis-experiment-collection.py
```

## Preserving experiment evidence ##

Add the preserve-evidence option to the collector to save independent
consistent SQLite backups, bounded timestamped diagnostic logs,
observed capture inventories and a SHA-256 evidence manifest.

```bash
python3 tools/collect-rtldavis-experiment.py \
  --baseline weewx \
  --candidate weewx-rtldavis-test \
  --experiment-id receiver-comparison \
  --start auto \
  --preserve-evidence \
  --output experiment-evidence
```

Use a new output directory with an existing parent. For repeat
collection of the same experiment, retain the exact original start
timestamp and choose a new output directory each time.

The common evaluation end is fixed before collection. Each archive
backup uses SQLite's online backup API with a read-only source.
Snapshots are independently consistent, not simultaneous, and can
contain rows outside the evaluation window. The evaluator restricts
its queries to the configured window.

The collector streams timestamped Docker logs for the requested range,
retaining only RF diagnostics and RF health messages (including malformed
RF messages). Non-RF lines are discarded before the retained-byte limit.
If provided, baseline-log and candidate-log are
merged as operator-supplied historical evidence. When the coverage
target is not met after applicable chunk retries, bounded tail requests
of 5000, 25000 and 100000
lines are attempted in order. Useful records from earlier attempts
are retained. Equivalent UTC fractional timestamp padding is
normalized without rounding nanosecond text; differing message
content is preserved. Each retrieval and the merged log have a
32 MiB retained-output limit.
Each retrieval also has a 512 MiB raw scan cap, 1 MiB maximum line size
and a timeout. A failed range due to timeout or size limits is retried
in up to 28 six-hour chunks before bounded tail fallback. Saved logs
are RF evidence, not complete application logs.

Nominal coverage is assessed across all six RF summary groups.
Collection reports include retrieval attempts, anomaly counts and
coverage over the evaluator's aligned window. A coverage warning
does not invalidate the saved files, but incomplete evidence must
not be treated as proof of zero receiver faults. Docker log
rotation, corruption or retrieval errors can limit recoverability.
Historical inputs are not authenticated container logs.

The package contains experiment.json, provenance.json,
collection.json, baseline.sdb, candidate.sdb, baseline.log,
candidate.log and manifest.json. The generated experiment config
uses relative paths to the saved archives and logs. Capture
inventories are point-in-time observations in collection.json,
not copies of the underlying captures; the evaluator does not
yet consume these saved inventories directly.

The output directory and files are created with owner-only
permissions. Failed collection may leave a partial directory.
Use only successfully completed packages with a valid manifest.
Do not add evaluation reports inside the manifested directory.

```bash
python3 tools/evaluate-rtldavis-experiment.py \
  --config experiment-evidence/experiment.json \
  --json experiment-evidence-evaluation.json
```

Verify the saved evidence after evaluation:

```bash
PYTHONPATH=tools python3 -c '
from rtldavis_experiment_manifest import verify_manifest
result = verify_manifest("experiment-evidence")
print(result)
raise SystemExit(0 if result["valid"] else 1)
'
```

The manifest detects changed, missing and unexpected regular files.
It is not a signed attestation or a guarantee of complete historical
evidence. Keep the manifest and evidence together in trusted storage.
The collector does not restart either receiver or access SDR hardware.

Run the additional offline evidence regression suite with:

```bash
python3 -W error::ResourceWarning tools/test-rtldavis-experiment-evidence.py
```

## Automated experiment evaluation ##

Use the orchestration command to collect and evaluate a parallel
experiment in one operation:

```bash
python3 tools/run-rtldavis-experiment.py \
  --baseline weewx \
  --candidate weewx-rtldavis-test \
  --experiment-id receiver-comparison \
  --start auto \
  --output experiment-run
```

The output must be a new directory with an existing parent. The
command preserves the evidence under evidence/ and writes a separate
report/ directory containing evaluation.json and summary.txt.
Both directories have their own SHA-256 manifests. A third manifest
at the run root covers the entire completed run, including the two
nested manifests. Do not add files to completed run directories.

The command accepts the collector's explicit start, end, phase ID,
archive overrides and optional historical logs. For cumulative
evaluation, retain the original experiment start and use a new
output directory for each run. Collection can fail if the requested
historical log window exceeds the retained evidence size limits.

A successful exit indicates that collection, evaluation and
integrity verification completed. It does not imply an acceptance
verdict of PASS. FAIL, WARNING and INSUFFICIENT DATA are advisory
results and do not cause deployment actions. Failed commands may
leave partial directories; use only successfully completed runs.

To evaluate an existing preserved package without collecting again:

```bash
python3 tools/evaluate-rtldavis-package.py \
  --evidence experiment-run/evidence \
  --output experiment-report
```

The evaluator verifies the evidence manifest before and after
evaluation, requires saved archive and log paths, and checks
configuration identities and boundaries against the collection
metadata. The report records the evidence manifest fingerprint
and the saved capture inventories. The inventories are descriptive
observations, not additional acceptance checks. Source declarations
and historical logs are not independently authenticated.

### Comparing cumulative progress ###

Generate multiple runs using the same original start, experiment
identity, physical SDR assignments and software identities. Supply
report directories in strictly increasing evaluation end order:

```bash
python3 tools/compare-rtldavis-progress.py \
  --report experiment-run-a/report \
  --report experiment-run-b/report \
  --json experiment-progress.json
```

The comparison checks report manifests and consistent acceptance
policies, start timestamps, archive intervals, SDR assignments,
driver revisions and image digests. Phase labels may differ between
cumulative evaluations. The saved comparison contains selected
archive, RF and wind metrics and the report and evidence manifest
fingerprints. These are overlapping cumulative windows, not
independent samples. Comparing report manifests does not re-evaluate
the underlying evidence or independently verify original receiver
configuration fingerprints.

Place comparison output outside all previously manifested
directories, including any enclosing run directory. The JSON
output is optional and is never overwritten.

### Evaluating SDR crossover phases ###

A crossover uses two separately collected, non-overlapping
parallel phases with the same experiment identity, policy and
archive interval. Between phases the operator exchanges physical
SDR assignments while keeping the software identity of each role
fixed. Review receiver configuration and control the hardware
transition separately; the tooling does not swap hardware,
restart containers or perform deployments.

After both phases have been preserved, combine their evidence:

```bash
python3 tools/evaluate-rtldavis-crossover.py \
  --phase-a crossover-run-a/evidence \
  --phase-b crossover-run-b/evidence \
  --output crossover-report
```

Each evidence package is independently verified and evaluated.
Duplicate packages, overlapping or reversed phase windows,
unchanged SDR assignments and changed driver or image identities
are rejected. The report includes each phase's original label
and manifest fingerprint, the combined advisory verdict and the
equal-weight phase RX bias summary. This summary is descriptive,
not a causal estimate of hardware effects. It does not require
equal phase durations or establish equivalent RF conditions.

The combined configuration uses descriptive phase-local paths;
it is not a standalone runnable configuration. Retain both
original evidence packages. Store the crossover report outside
all existing manifested directories.

### Offline orchestration tests ###

```bash
python3 -W error::ResourceWarning tools/test-rtldavis-experiment-orchestration.py
```

These tests use synthetic SQLite archives, manifested evidence
fixtures and a fixture collector. They do not access Docker or
receiver hardware. Physical crossover validation is separate.

## Upgrading ##

Stop only the testing container before upgrading.

Back up the complete testing data directory while the container
is stopped.

Pull the desired image and recreate the testing service using
the existing data directory.

The startup process preserves the existing configuration and
compatible archive database while refreshing the bundled driver
and schema files.

Review driver release notes before enabling new observations or
changing diagnostic settings.

For repeatable testing, record the image digest rather than
relying exclusively on a movable tag.

## Troubleshooting ##

| Symptom | Recommended action |
| --- | --- |
| Data directory is not writable | Check host ownership and permissions |
| SDR serial is not configured | Set the device option in weewx.conf |
| SDR cannot be opened | Verify USB mapping, group permissions and device availability |
| Receiver cannot find transmitter | Check frequency plan, ISS channel and antenna |
| Unsupported testing services | Restore the default testing service lists |
| Missing archive columns | Back up the database and perform an appropriate migration |
| Missing daily summary tables | Check archive compatibility |
| Wind validation fields are NULL | Check driver support and configuration |
| Diagnostic directory grows | Review capture thresholds and retention settings |

## Offline smoke testing ##

Repository contributors can validate a testing image without
receiver hardware:

```console
bash tools/test-rtldavis-testing-image.sh \
  ghcr.io/cdavis289/weewx-rtldavis-test:develop
```

The smoke test uses isolated disposable storage and checks driver
imports, database initialization, archive observations, daily
summaries, database persistence and startup rejection behavior.

Physical receiver operation requires separate hardware validation.

## Building driver candidates ##

The local candidate builder layers eight standalone driver modules
on an existing digest-pinned testing image. It does not modify the
production Dockerfile, vendored driver, or source checkout.

Run the following from the weewx-docker repository root. A local
checkout of the Python driver, Git, Python, Docker with BuildKit,
and jq are required for these examples.

```bash
DRIVER="$HOME/docker/weewx-rtldavis-py"
IMAGE=ghcr.io/cdavis289/weewx-rtldavis-test

git -C "$DRIVER" fetch origin main

BASE="$IMAGE@$(docker buildx imagetools inspect \
  "$IMAGE:develop" \
  --format '{{json .Manifest}}' | jq -er '.digest')"

python3 tools/build-rtldavis-candidate.py \
  --source "$DRIVER" --ref origin/main --base "$BASE"
```

The ref can be a locally available branch, tag or commit SHA.
The builder resolves it to an immutable Git commit and reads
the committed blobs, ignoring local modifications. Save the
full commit and base digest for subsequent comparisons.

For rapid local development, explicitly select working-tree mode:

```bash
python3 tools/build-rtldavis-candidate.py \
  --source "$DRIVER" --working-tree --base "$BASE"
```

Working-tree mode records HEAD and snapshots the exact module
bytes, including uncommitted changes. Do not edit the source
while the snapshot is being created. Preserve a commit or patch
containing those changes if the image must be rebuilt later.

The builder rejects missing, additional and symbolic-link modules,
invalid Python syntax, invalid versions, unpinned bases and bases
with incorrect runtime metadata. It does not apply the production
hardware-name patch or normalize source whitespace.

Each candidate has a local tag of the form
`weewx-rtldavis-candidate:<commit-prefix>-<manifest-hash-prefix>`.
Identical source bytes, source mode, revision and base digest
produce the same manifest and tag with this builder version.
This does not guarantee identical image or attestation digests.

The embedded manifest is available at
`/opt/weewx-testing/candidate-source-manifest.json`.
For example, set CANDIDATE to the tag printed by the builder:

```bash
docker run --rm --network none --entrypoint cat "$CANDIDATE" \
  /opt/weewx-testing/candidate-source-manifest.json
```

The builder automatically runs offline smoke tests using a
disposable volume and no USB devices. A failed smoke test
may leave a local image; use only successfully validated images.
Run the source regression suite independently with:

```bash
python3 tools/test-rtldavis-candidate.py
```

Candidates are local development images, not approved production
releases. They are not automatically published, scanned, or
covered by the published base image's security attestations.
Only build and run source that you trust.

To deploy a validated candidate, use its printed image tag as
RTL_DAVIS_TEST_IMAGE with the testing Compose configuration.
Use a separate testing project, data directory and available
SDR. Stop the intended testing service before replacing it.
Never reuse the production archive or an SDR assigned to another
running receiver. Review the candidate's configuration and
database requirements before enabling optional observations.

Offline smoke tests do not establish RF reception, gust accuracy
or the behavior of newly added driver options.

## Security ##

Published testing images are built for AMD64 and ARM64.

The build pipeline includes vulnerability scanning, software
bill of materials generation and security attestations.

Use the published image digest to identify the exact image
being evaluated.

[testing-package]:
  https://github.com/cdavis289/weewx-docker/pkgs/container/weewx-rtldavis-test
[python-driver]: https://github.com/cdavis289/weewx-rtldavis-py
[usb-permissions]: rtldavis-production.md#non-root-runtime-migration

## Graceful container shutdown ##

The testing Compose service enables Docker init using `init: true`.

WeeWX must run as a child process rather than directly as PID 1.
WeeWX 5.6.0 handles SIGTERM by shutting down its engine, restoring
the default SIGTERM disposition and signalling its process group.

When running directly as PID 1, WeeWX can survive that signal and
unexpectedly reinitialize its engine. Docker may subsequently
force termination after the configured shutdown grace period.

Docker init forwards termination signals and allows WeeWX to
terminate normally after engine shutdown.

The physical RTL-Davis testing container was validated with the
same image, receiver, configuration and archive database before
and after enabling Docker init.

| Shutdown metric | Without init | With init |
| --- | --- | --- |
| Command duration | 90.270 seconds | 0.343 seconds |
| Exit code | 137 | 143 |
| Engine reinitialization | Yes | No |
| Forced SIGKILL | Yes | No |
| Database integrity | Passed | Passed |

Exit code 143 is acceptable when the logs confirm orderly engine
shutdown followed by SIGTERM termination.

Retain the 90-second stop grace period to accommodate legitimate
shutdown work.

Do not remove Docker init when customizing the testing service.
Production WeeWX containers may also benefit from this setting,
but production configuration changes must be evaluated separately.

## Candidate 5 timing diagnostics ##

The existing comparison command automatically summarizes candidate 5 RF
counters when timestamped logs are supplied. The timing object in each
role's log metadata includes disjoint accepted/rejected error bins,
percentile upper bins (not exact quantiles), shadow threshold counts,
early/late rejections, per-slot recovery outcomes and suppressed duplicate
receiver gust triggers. Missing or partially observed counters remain null.
Acquisition and burst-suppressed frames are outside the timing population.
Slot outcomes may cross summary boundaries; do not equate candidate counts
with resolved slots or infer false rejection rates from these totals.

For a candidate 5 experiment, explicitly add the following policy override
to the experiment configuration's thresholds object:

```json
{
  "min_timing_candidates": 1000
}
```

This requires complete candidate timing and gust deduplication evidence,
consistent timing counters and the specified minimum number of timing
candidates. The default is zero (legacy acceptance policy unchanged).
A timing rejection or missed slot is not by itself proof of receiver fault;
review recovery outcomes with matched reception and retained captures.
The evaluator remains advisory and does not operate either receiver.

## Corroborated wind acceptance ##

Wind acceptance now uses qualified ISS-aligned receiver observations whose
peak agrees with the maximum baseline archive gust in the associated
window (within 5 mph or 25 percent of the baseline, whichever is larger).
Missing baseline evidence and disagreement are counted separately. The
original unfiltered and quality-filtered statistics remain in the report.
The minimum report count, peak and MAE improvement use the corroborated
subset. This conservative screen is not independent anemometer calibration;
shared transmitter faults and archive timing differences can still affect
agreement. Review raw anomalies and controlled-test evidence separately.
No archive observations are changed or deleted.

## Variant-aware local candidates ##

The candidate builder accepts `--variant diagnostics` (default) or
`--variant standard` for variant-aware driver revisions. Both use the same
pinned testing base digest and driver commit. The standard candidate includes
only five driver modules; diagnostic candidates include eleven. Older eight
module revisions remain supported in diagnostic mode. The manifest records
source and selected bytes, including the generated variant identity.

Use separate fresh data directories for each variant. Standard candidate
images disable research options in the bundled initial configuration only;
existing configurations are never silently changed. Disable research options
explicitly before starting a standard candidate with an existing configuration.
Basic RF summaries remain available. The extended testing archive is retained
for comparable archive storage; standard does not emit research fields.

Example (replace BASE with the digest-pinned testing image):

```bash
python3 tools/build-rtldavis-candidate.py \\
  --source ../weewx-rtldavis-py --ref 0e0627ab8b0af6a0b7313269838eb4a31112a1fb \\
  --base "$BASE" --variant standard
```

Run again with `--variant diagnostics` for the matching research candidate.
No running receiver is replaced by these build commands. Production release
vendoring remains pinned and is handled separately.
