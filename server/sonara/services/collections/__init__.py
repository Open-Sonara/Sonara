"""Sonara Collections (Phase 35, spec §51): one orchestration layer over the library, the catalog providers, the
wishlist and acquisition engine, Sonara Storage, Sonara Flow and the notification system. It never owns media and
never builds a second catalog: ``artists``, ``albums``, ``tracks`` and ``audio_files`` stay the owned library.

Modules and who owns them (the foundation built the shared parts; ``contracts.md`` has the seams):

* shared, implemented: :mod:`.base` (errors, settings), :mod:`.keys` (identity and requirement keys), :mod:`.access`
  (who may view, edit or manage a collection), :mod:`.definitions` (definitions per kind), :mod:`.service` (create,
  list, get, update, pause, archive, delete), :mod:`.jobs` (durable collection jobs), :mod:`.events` (hook and
  real-time wrappers), :mod:`.merges` (re-keying on track, album and artist merges), :mod:`.history` (``record``);
* identity (B1): :mod:`.catalog`, :mod:`.requirements`, :mod:`.completeness`, :mod:`.matching`;
* monitoring (B2): :mod:`.monitoring`, :mod:`.exclusions`, :mod:`.profiles`, :mod:`.refresh`, :mod:`.enroll`,
  :mod:`.digest`;
* acquisition (B3): :mod:`.acquire`, :mod:`.priority`, :mod:`.limits`, :mod:`.preview`, :mod:`.review`,
  :mod:`.missing`;
* automation and cloud (B4): :mod:`.flow`, :mod:`.storage`;
* experience (B5): :mod:`.sharing`, :mod:`.history` (listing), :mod:`.milestones`, :mod:`.listen`, :mod:`.portable`,
  :mod:`.lifecycle`, :mod:`.overview`.

Functions not built yet raise :class:`.base.NotSupported` (API code ``not_supported``). Seams the working core calls
(``on_*`` hooks, scheduled ``run_*`` passes) are documented no-ops until their owner fills them in.
"""
