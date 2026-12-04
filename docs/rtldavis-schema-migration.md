# RTL-Davis production wind schema migration #

The RTL-Davis wind schema migration utility adds extended wind
observations to an existing WeeWX SQLite archive without rebuilding
the database or recalculating historical daily summaries.

The migration is independent of the installed RTL-Davis driver.
Existing drivers can continue writing standard archive records while
the additional observations remain NULL.

## Supported database format ##

- Existing WeeWX SQLite archive.
- Archive table named `archive`.
- Daily summary metadata version 4.0.
- Standard WeeWX scalar daily summary tables.
- Existing regular database file, not a symbolic link.

The utility does not support MySQL databases.

## Migration scope ##

The migration adds twelve nullable REAL archive observations:

| Observation | Purpose |
| --- | --- |
| `windGust10` | Selected ten-minute gust |
| `windGust10Raw` | Raw ISS ten-minute gust |
| `windGust5Rx` | Receiver-derived five-minute gust |
| `windGust10Rx` | Receiver-derived ten-minute gust |
| `windGust10RxAtIss` | Receiver gust aligned with ISS observation |
| `windGust10Age` | ISS gust observation age |
| `windGust10Timestamp` | ISS gust observation timestamp |
| `windGust5RxSamples` | Five-minute receiver sample count |
| `windGust10RxSamples` | Ten-minute receiver sample count |
| `windGust10RxSpan` | Ten-minute receiver sample coverage span |
| `windGust10RxSamplesAtIss` | Aligned receiver sample count |
| `windGust10RxSpanAtIss` | Aligned receiver sample coverage span |

Each observation receives a corresponding scalar daily summary table.

The migration does not add unrelated observations such as illuminance.

Existing archive values, daily summaries, metadata, indexes and
triggers are preserved.

New historical archive values remain NULL. Newly created daily
summary tables are initially empty.

## Dry run ##

The default execution mode opens the database read-only:

```console
python3 tools/migrate-rtldavis-wind-schema.py \
  --database /path/to/weewx.sdb
```

The dry run reports missing wind observations and validates the
supported schema without applying changes.

## Prepare for production migration ##

Before applying the migration:

1. Record the running WeeWX image identity and configuration.
1. Stop WeeWX and any other database writers.
1. Create a fresh, verified SQLite backup.
1. Preserve the current WeeWX configuration.
1. Verify available disk space.
1. Run the migration dry run.

Do not apply the migration to a database in active use by WeeWX.
Database locking alone does not protect a running WeeWX process
from using cached schema information.

The migration utility does not automatically create a backup.

## Apply the migration ##

With all database writers stopped and the backup verified:

```console
python3 tools/migrate-rtldavis-wind-schema.py \
  --database /path/to/weewx.sdb \
  --apply
```

All schema additions occur within one SQLite transaction.

Before committing, the utility verifies:

- Database integrity.
- Required archive and daily summary schema.
- Preservation of existing archive column definitions.
- Preservation of existing schema objects other than the expanded
  archive table.
- Historical table fingerprints and row counts.
- NULL historical values for newly added observations.
- Empty newly created daily summary tables.

A validation failure rolls back the transaction.

The utility rejects incompatible or incomplete observation pairs.
Compatible existing observation pairs are preserved.

## Post-migration verification ##

Run the utility again without `--apply`.

No missing wind fields should be reported.

Restart WeeWX using the original production image and configuration.

Verify:

- Successful database initialization.
- Receiver acquisition and synchronization.
- New archive records.
- Normal receiver diagnostics.
- MQTT publication.
- Website and report generation.
- Database integrity.

Adding database columns does not enable wind validation observations.
A compatible driver and appropriate configuration are required to
populate the new fields.

## Recovery ##

If the migration fails before committing, the transaction is rolled
back automatically.

If compatibility problems occur after a successful migration, stop
all database writers before restoring the verified backup.

Restoring a pre-migration backup discards archive records written
after that backup. Preserve the current database separately and
evaluate recovery of any newer records before restoring.

Never restore a database while WeeWX is running.

## Validation ##

Run the automated regression suite:

```console
python3 -W error::ResourceWarning \
  tools/test-rtldavis-wind-schema-migration.py
```

The tests cover migration success, historical data preservation,
dry-run immutability, idempotency, existing observation preservation,
incompatible schema rejection, transaction rollback, database
locking, missing files, symbolic links and migration scope.

The utility was also validated against a historical production
database containing 58,325 archive records.

All 114 original tables were independently verified after migration.
The archive expanded from 114 to 126 columns.

A separate compatibility test using WeeWX 5.6.0 successfully inserted
standard and extended archive records and verified all twelve
extended daily summaries.

These database tests do not replace live receiver, MQTT and report
generation verification following production deployment.
