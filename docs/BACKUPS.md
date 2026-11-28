# Backups and restores

Sonara keeps two kinds of data:

- **Your music** in the library folders. It's the source of truth, and Sonara never needs to back it up. Back it up the way you always have.
- **Everything Sonara knows about it**: accounts, playlists, listening history, favorites, ratings, metadata edits, imports, subscriptions and settings (all in PostgreSQL), plus the secret key in `/data/config` and the artwork in `/data/artwork`.

A Sonara backup covers the second kind in one file.

## What a backup contains

A backup is a `sonara-backup-<date>-<time>-<id>.tar.gz` file in the backup folder (`/data/backups`, or `SONARA_BACKUP_DIR`):

| Part | Notes |
|------|-------|
| `manifest.json` | Format version, Sonara version, database migration revision, and every table with its columns and row count. |
| `db/<table>.csv` | Every table, copied out of PostgreSQL inside one read-only snapshot. Sonara keeps running and the copy is consistent. |
| `config/secret.key` | The key that encrypts stored credentials (Spotify connections, webhook addresses, two-factor secrets). Included by default. Without it, those credentials can't be read after a restore. When the key comes from `SONARA_SECRET_KEY` instead, keep that value safe yourself. |
| `artwork/` | Downloaded and uploaded artwork and thumbnails. Included by default. |

Not included: music files, downloads in progress, the transcode cache (rebuilt on demand) and Redis (presence, rate limits and the job queue, which are rebuilt).

**Treat backups like passwords.** A backup with the secret key can decrypt the stored credentials, and every backup contains password hashes and listening history. Backup files are written with owner-only permissions, and only administrators (`system.manage`) can list or download them.

## Making backups

- **Automatically:** on by default, every day, keeping the newest 7 (Settings → Backups, the `backups` settings group: `enabled`, `interval` `daily`/`weekly`, `keep`, `include_secret_key`, `include_artwork`). Manual backups are never deleted automatically.
- **From the web app:** Settings → Backups → *Back up now*, then download the file.
- **From the command line:**
  ```bash
  docker compose exec api sonara backup                # into /data/backups
  docker compose exec api sonara backup --output /data/backups/before-upgrade.tar.gz --no-artwork
  ```

Administrators get a notification when a backup finishes or fails.

**Copy backups off the machine.** A backup on the same disk as the database doesn't survive that disk failing. Copy `/data/backups` elsewhere with your usual tools (rsync, a NAS snapshot or cloud sync).

## Restoring

A restore **replaces** everything in this installation's database with the backup. It works across PostgreSQL versions and from older Sonara versions (it migrates afterwards). It doesn't work from newer versions: upgrade Sonara first.

1. Stop everything except the database and Redis:
   ```bash
   docker compose stop gateway web api worker scheduler
   ```
2. Put the backup file under `/data` (for example `/data/backups/`), then run:
   ```bash
   docker compose run --rm -it api restore /data/backups/sonara-backup-20261128-030000-a1b2c3.tar.gz
   ```
   The command shows what the backup contains and asks you to type `RESTORE`. Add `--yes` to skip the question in scripts.
3. Start Sonara again:
   ```bash
   docker compose up -d
   ```

The restore:

1. drops the current schema;
2. recreates it at the backup's migration revision and loads every table, checking all foreign keys again;
3. puts the secret key back (the old one is kept as `secret.key.before-restore`) and copies the artwork in;
4. migrates to the current version.

The database user must own the database, which is the case with the provided Compose file. Library folders are restored as records only, so mount your music at the same container paths as before (or edit the library folders afterwards) and run a scan.

### Moving to a new server

Install Sonara on the new machine with the same `SONARA_LIBRARY_BASES` and mounts, start it once so the database exists, then follow the restore steps. If the old installation used `SONARA_SECRET_KEY`, set the same value on the new one.

## Testing your backups

A backup you've never restored is a hope, not a backup. Now and then, restore the latest one into a throwaway installation, for example a second Compose project with its own database and data folder, and sign in. The test suite does the same: it backs up a populated database, changes it, restores, and checks that playlists, entries, artwork and the secret key are back.
