# Backup and Restore Operator Runbook

**Status:** Operational procedure for owner review; this document does not claim a completed host recovery drill.

## Purpose and boundaries

The Factory backup is a full-instance encrypted archive containing a consistent SQLite snapshot and the content-addressed artifact store. The archive uses AES-256-GCM. The recovery key is a separate 32-byte owner-managed file.

- Backups do not include the recovery key.
- Keep the recovery key outside the database, artifact store, backup directory, project workspaces, and source control.
- Workers must never receive the key.
- A restore always targets a new directory. It must not overwrite the active Factory.
- Do not upload backups or provision cloud storage as part of this procedure.
- A successful automated drill is not proof of an independently stored recovery copy or a measured disaster-recovery RPO/RTO.

## One-time key setup

1. Choose a private directory owned by the Factory operator, outside all Factory data directories.
2. Create a new key file with `sf backup keygen --key-file /private/path/factory-backup.key`.
3. Verify that the file is 32 bytes and has owner-only permissions (POSIX mode `0600`). The CLI enforces these requirements when loading the key.
4. Make a separate offline recovery copy using an operator-controlled, physically protected medium. Do not place both copies on the same host or storage device.
5. Record the key's custody location in the operator's private recovery record, never in the Factory database or repository.
6. Do not regenerate or replace a key while existing backups depend on it. Loss of every copy makes those backups unrecoverable.

## Create an encrypted backup

Run from the Factory environment with the optional security dependency installed:

```sh
sf backup create \
  --db /path/to/factory.sqlite3 \
  --artifact-store /path/to/artifacts \
  --key-file /private/path/factory-backup.key \
  --output /private/backup-destination/factory-YYYYMMDD-HHMM.sfb
```

Use a new output filename for every backup. Store the archive separately from the live database and artifact store. Confirm the command reports encryption enabled and retain the resulting archive digest in the operator's private backup inventory.

## Verify an existing backup

Use the separately held recovery key:

```sh
sf backup verify \
  --input /private/backup-destination/factory-YYYYMMDD-HHMM.sfb \
  --key-file /private/path/factory-backup.key
```

Verification decrypts and restores into a disposable temporary directory, checks database integrity and artifact hashes, then removes the temporary restore. It does not overwrite the active Factory. A successful verification does not prove that an offline key copy can be retrieved.

## Non-destructive local restore drill

Run the built-in round-trip drill against the intended host:

```sh
sf backup drill \
  --db /path/to/factory.sqlite3 \
  --artifact-store /path/to/artifacts \
  --key-file /private/path/factory-backup.key
```

The drill creates a temporary encrypted backup, restores it into a temporary fresh directory, compares the database digest and schema version, verifies the artifact store, and removes temporary data. It does not replace the active database.

Record the host/OS version, Factory commit, drill date, backup duration, restore duration, database schema version, artifact count/bytes, and pass/fail result in an operator-controlled record. Do not include key bytes, tokens, database contents, or customer/project payloads.

## Manual restore to a fresh destination

Only restore when an operator has selected a new destination with enough free disk space:

```sh
sf backup restore \
  --input /private/backup-destination/factory-YYYYMMDD-HHMM.sfb \
  --key-file /private/path/factory-backup.key \
  --destination /new/restore/location/factory-recovery
```

The destination must not exist. After restore, verify the reported database and artifact paths, inspect the restored database with read-only integrity checks, and confirm required artifacts are present before considering any activation. Activation, schema migration, and switching the active Factory are separate operator decisions and are not automated by this restore command.

## RPO and RTO evidence

- **RPO:** Record the timestamp of the latest independently verified backup and the maximum acceptable data-loss window. A single drill does not establish an ongoing RPO; measure it across the actual backup schedule once scheduling is separately approved and implemented.
- **RTO:** Measure elapsed time from recovery decision to a verified, usable fresh restore on the intended host. Include key retrieval and prerequisite installation in the operational measurement; report raw backup/restore timings separately.
- Repeat the drill after changes to the host, Python/runtime dependencies, backup format, key custody process, or artifact storage layout.

## Key rotation and loss

The current local format uses one owner-managed key file per backup set and does not implement a key registry, key identifiers, automated rotation, KMS/HSM integration, or rewrapping. Do not rotate by overwriting the current key file. Before changing keys, preserve and verify every recovery key needed for retained archives, create a separately stored new key, and document which archive set each key opens. A formal multi-key rotation and retention workflow remains future design work.

If a key is lost, do not attempt to bypass authentication. Recover the offline copy. If no valid copy exists, affected backups cannot be restored.

## Readiness evidence and stop conditions

Keep backup/restore readiness marked **not proven** until all of the following are recorded:

- A host-specific drill completed successfully against disposable or approved local state.
- A separately stored offline recovery-key copy was retrieved and used successfully to verify a backup.
- RPO and RTO were measured against explicit targets.
- Retention and secure-deletion policy was approved.
- Recovery was demonstrated without overwriting the active Factory.

Stop and investigate if authentication fails, any digest or schema check fails, the restore destination already exists, a key has unsafe permissions, or any required artifact is missing. Never weaken validation to make a restore pass.
