# Local Backup and Restore

The first implementation backs up the **entire local Factory instance**: a consistent SQLite online snapshot plus the complete verified content-addressed artifact store. It is not a project-level export and does not back up source workspaces, cloud resources, provider credentials, or external side effects.

## Install the optional cryptography dependency

```bash
pip install '.[security]'
```

## Create and protect the recovery key

Create a dedicated key file outside the artifact store and backup directory:

```bash
sf backup keygen --key-file ~/.software-factory/backup-key.bin
```

The key contains 32 random bytes and is created without overwriting an existing file. On POSIX systems its mode is 0600. The key directory must exist, be owned by the current user, and must not be group- or world-writable; the Factory validates the directory both when creating and when reading the key. The key file itself must be owned by the current user, have exactly one hard link, and remain owner-only. Use a private directory such as `~/.software-factory/` (mode 0700) rather than a shared temporary directory. Copy it to a separate offline location controlled by the Factory owner. Never put the key in the project workspace, repository, backup archive, or the same storage device as the only backup copy. If all key copies are lost, the backup cannot be recovered.

## Create an encrypted backup

```bash
sf --db ~/.software-factory/factory.sqlite3 backup create \
  --artifact-store ~/.software-factory/artifacts \
  --key-file ~/.software-factory/backup-key.bin \
  --output /path/to/offline-backups/factory-2026-12-03.sfb
```

The command creates a new file and refuses to overwrite. The output uses AES-256-GCM with a fresh random nonce. The encrypted payload contains a versioned manifest binding the database schema version and every database/artifact path, size, and SHA-256 digest.

## Restore to a fresh directory

```bash
sf backup restore \
  --input /path/to/offline-backups/factory-2026-12-03.sfb \
  --key-file ~/.software-factory/backup-key.bin \
  --destination /path/to/recovery/factory-restore
```

Restore refuses an existing destination. It authenticates the ciphertext before parsing the archive, validates every path and digest, checks SQLite integrity and foreign keys, and atomically activates a new directory containing `database.sqlite3` and `artifacts/`. It never overwrites the active Factory database. Review schema compatibility before manually switching the application to the restored database.

## Current limits and required operational drill

- Maximum encrypted/plain archive size: 256 MiB; maximum database snapshot: 64 MiB; maximum artifact size: 25 MiB; maximum artifact count: 20,000.
- Full-instance only; no project-scoped restore, remote upload, scheduling, retention automation, or deletion.
- Key storage is an owner-managed local file, not an OS keychain, HSM, or cloud KMS.
- A successful unit test is not an operational recovery drill. Before relying on backups, create a disposable backup on the intended host, restore it to a fresh directory, verify application-level reads and artifact access, measure backup/restore time, and record RPO/RTO.
- Readiness must remain unproven until the owner has separately verified the offline recovery-key copy and the host-specific drill.


## Format hardening

New backups use uncompressed tar payloads inside the AES-256-GCM envelope (format v2), so the configured archive-size limit applies to the actual payload and cannot be bypassed with a gzip expansion bomb. Restore remains backward-compatible with existing authenticated v1 gzip backups. The format version is recorded in the backup command result.


## Verify a recovery copy without changing the active Factory

After copying a backup and its recovery key from their separate storage locations, verify the copied pair before relying on it:

```bash
sf backup verify \
  --input /path/to/recovered-media/factory-2026-12-03.sfb \
  --key-file /path/to/recovered-media/backup-key.bin
```

This authenticates the AES-GCM envelope, restores into a disposable temporary directory, verifies SQLite integrity and foreign keys, rechecks each artifact's content-addressed digest, and removes the temporary restore. It does not overwrite the active database or leave a persistent restore directory.

The result deliberately reports `offline_media_attested: false` and `offline_recovery_key_verified: false`. The command proves only that the supplied key decrypts this supplied backup on the machine where the command ran; it cannot prove the key was stored offline, that the media is physically separate, or that recovery works on a different host. Those remain operator-controlled operational checks and must not be inferred from a passing local test.
