"""Sonara Migration (Phase 38, spec §54): bring libraries, playlists, likes, ratings, follows, listening history,
monitoring and media from other music platforms into Sonara, and take data out again.

The package is ``migrate`` (never ``migration``: Alembic, ``db/migrations.py`` and Sonara Storage's
``jobs/migration.py`` already use that word). Everything here reuses what Sonara has: library roots and the scanner
for media adoption, Sonara Storage jobs for copies, the existing matching, versions and recognition for identity,
the existing playlist, favorite, rating, follow, history and statistics tables, Collections, Quality and Watch for
monitoring and quality, and the existing jobs, events, Flow, notifications, templates and scheduler.

Modules (``contracts.md`` in the phase folder lists every signature and who builds what):

* ``base``: the "not available on this server" error, the other shared errors, settings, a page of results.
* ``categories``: the shared vocabulary (data categories, capability levels, report areas).
* ``records``: normalized records every adapter yields.
* ``adapters/``: the adapter protocol and registry, one module per source type.
* ``context``: the migration context restored in workers and the automation policy.
* ``credentials``, ``uploads``, ``archives``, ``parsing``, ``http``: untrusted input and secrets, safely.
* ``engine``: jobs, stages, checkpoints, preview, approval, the run loop and reconcile.
* ``journal``, ``mappings``, ``events``: the shared writers.
* ``sources``, ``plans``, ``instance``, ``merges``: sources, plans, the installation id, merge re-keying.
* builder areas: ``adoption``, ``paths``, ``media``, ``estimates`` (MA); ``identity``, ``duplicates``, ``metadata``,
  ``references`` (MI); ``playlists``, ``smart``, ``personal`` (ML); ``history``, ``aggregates``, ``dedupe`` (MH);
  ``users`` (MS); ``monitoring``, ``quality``, ``automation``, ``templates`` (MC); ``bundles``, ``exports``,
  ``rollback``, ``reports``, ``sync``, ``cutover`` (MP); ``overview``, ``reviews``, ``wizard``, ``accounts`` (MX).
"""
