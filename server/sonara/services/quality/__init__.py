"""Sonara Quality (Phase 36, spec §52): a decision and lifecycle layer on the existing catalog. ``tracks`` is the
recording, ``audio_files`` are its media assets (several per track; a replaced one stays a row with status
``retired``), ``audio_variants`` are encodings, ``media_asset_locations`` are copies (backups included) and Sonara
Storage stays the only storage layer. Quality never owns media: nothing here deletes, overwrites, normalizes or
"repairs" audio because of an analysis, and everything that acts on its own is off by default.

Modules and who owns them (the foundation built the shared parts; ``contracts.md`` in the Phase 36 notes has every
signature and seam):

* shared, implemented: :mod:`.base` (errors, settings, guards), :mod:`.types` (the dataclasses everyone passes
  around), :mod:`.facts` (file facts with measured/claimed/estimated provenance, ``verified_lossless``), :mod:`.jobs`
  (durable quality jobs), :mod:`.history` (``record``), :mod:`.events` (hook and real-time wrappers), :mod:`.merges`
  (re-keying on track, album and artist merges), :mod:`.status` helpers (``ensure``, ``mark_dirty``, ``get``);
* QA analysis: :mod:`.probe`, :mod:`.analysis`, :mod:`.diagnostics`, :mod:`.spectrogram`, :mod:`.integrity`,
  :mod:`.authenticity`;
* QP profiles: :mod:`.profiles`, :mod:`.tiers`, :mod:`.assign`, :mod:`.status`, :mod:`.improve`;
* QU upgrades: :mod:`.watch`, :mod:`.candidates`, :mod:`.claims`, :mod:`.verify`, :mod:`.review`, :mod:`.monitor`,
  :mod:`.policy`;
* QL lifecycle: :mod:`.assets`, :mod:`.backups`, :mod:`.upgrade`, :mod:`.rollback`;
* QS streaming and storage: :mod:`.playback`, :mod:`.variants`, :mod:`.optimize`;
* QC collections and automation: :mod:`.collections`, :mod:`.flow`, :mod:`.digest`, :mod:`.insights`;
* QX experience: :mod:`.overview`, :mod:`.compare`, :mod:`.exports`.

Functions not built yet raise :class:`.base.NotSupported` (API code ``not_supported``); callers in other areas handle
that honestly (the route, node or page says the part is unavailable). Scheduled passes skip a part that isn't built.
"""
