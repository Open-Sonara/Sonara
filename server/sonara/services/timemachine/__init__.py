"""Sonara Time Machine (Phase 41, spec §56): personal listening history explored over time.

Nothing is imported here, so importing one module doesn't pull in the rest. Listening history stays in
``listening_events`` and ``imported_play_statistics``; Time Machine reads it only through :mod:`history` (rollups for
aggregated months, bounded raw ranges otherwise) and keeps derived tables (``models/timemachine.py``). The pieces:

* ``registry`` — vocabularies: evidence kinds, coverage and bucket states, warnings, strategies, entry and milestone
  kinds, era signals, job kinds, share subjects, substitution modes, events, realtime types, algorithm versions.
* ``keys`` — recording keys (``t:``/``x:``/``s:``) and source keys (``native``, a source id, ``imported``).
* ``preferences`` / ``config`` — a person's Time Machine preferences; the ``timemachine`` settings group (cached).
* ``periods`` — period specs (``year:2017``, ``season:2017-summer``, ``ago:5y``, ``era:<id>``…) to day ranges.
* ``history`` / ``items`` — the only way to read listening history; mapping rows to tracks or references.
* ``aggregates`` / ``coverage`` — rollups, invalidation, rebuilds; coverage summaries, history pauses.
* ``jobs`` — durable Time Machine jobs (queue ``timemachine``); ``stats`` — period statistics and the timeline;
  ``overview`` — the overview's blocks; ``events`` — hook events, realtime, the notification category.

The builders' modules (``mixes``, ``on_this_day``, ``sessions``, ``identity``, ``forgotten``, ``milestones``,
``missing``, ``artists``, ``recommend``, ``eras``, ``compare``, ``chapters``, ``shares``, ``exclusions``, ``rewind``,
``notify``) start as documented stubs. Every module of this package is imported before a job runs
(``jobs.load_modules``), so a module registers its job handlers, overview blocks, timeline markers, period resolvers
and after-rebuild follow-ups at import time.
"""
