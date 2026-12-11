"""Sonara Vault (Phase 40): backup, versioning and recovery.

Nothing is imported here, so importing one module doesn't pull in the rest. The pieces:

* ``registry`` — vocabularies, backup categories, protected operation kinds, alert kinds, events.
* ``config`` — the ``vault`` settings group and the recovery-mode state (cached reads).
* ``paths`` — the Vault areas under the backup folder (repo, work, cache, drills, staging).
* ``crypto`` / ``keys`` — age encryption, key files, recovery kits; Vault keys and their recovery paths.
* ``store`` — where objects go (this server's folder, storage locations, S3) behind one interface.
* ``repository`` — repository format v1: header, objects, point manifests, deletion records, sync from a destination.
* ``rowgraph`` — snapshots of database rows with everything their deletion cascades to, and restoring them.
* ``jobs`` / ``maintenance`` / ``bootstrap`` — durable jobs, daily maintenance steps, start-up checks.
* ``events`` / ``alerts`` — hook events, realtime messages, notifications; open/resolved alerts.

Wave-2 modules (``engine``, ``destinations``, ``budgets``, ``retention``, ``verification``, ``restore_tests``,
``objectives``, ``recovery_mode``, ``restores``, ``recycle``, ``deletions``, ``revisions``, ``protection``) start as
documented stubs; their owners fill them in. Every module of this package is imported before a job runs
(``jobs.load_modules``), so a module registers its job handlers, maintenance steps and bootstrap steps at import time.
"""
