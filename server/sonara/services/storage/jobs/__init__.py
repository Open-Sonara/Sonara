"""Sonara Storage jobs (contract §9): migrations, replication, integrity checks, tiering and archive restores.

Modules
-------
* :mod:`.common`: the durable job machinery both job kinds share (claim with heartbeat, pause, resume, cancel, the
  per-item retry loop, finishing with events and notifications, the reconciler);
* :mod:`.selection`: selection JSON (``{"kind", "ids", "filters", "all_files"}``) resolved to audio files;
* :mod:`.migration`: moves files to another location (copy → verify → switch the reference in one transaction →
  record the old copy → confirm playback → delete the source only when asked), and rollback;
* :mod:`.replication`: extra copies (``media_asset_locations``) with no switch; preferred streaming copy; deleting
  a copy; on-import batching;
* :mod:`.integrity`: verifying copies (provider SHA-256, read-back SHA-256 or size) into
  ``storage_integrity_checks``; the daily sample;
* :mod:`.tiering`: scheduled ``migrate`` and ``replicate`` rules, rule previews and "run now";
* :mod:`.restore`: archive restores of copies and primaries, and polling their state;
* :mod:`.archive`: archived files (the duplicates backup folder, compilation originals) sent to the ``archived``
  location.

Entry points other code calls (Flow actions, routing, tasks)::

    migration.create(db, selection=..., destination=location, actor=user, trigger="flow") -> StorageMigrationJob
    replication.create(db, selection=..., destination=location, role="replica", actor=user, trigger="flow")
    integrity.queue_verify(db, selection=... | location=..., sample=None, actor=user) -> int
    restore.restore_track(db, track, days=7, actor=user) / restore.restore_copy(db, copy, days=7, actor=user)

Jobs are durable rows; Celery tasks get ids only. ``storage.jobs`` (every minute) starts due scheduled jobs, runs
scheduled rules, polls restores and reconciles stale workers (the scheduler loop reconciles too).

Never: delete a source before its destination is verified; delete a read-only source; delete a primary; mark files
missing or delete rows because a provider is unavailable.
"""
