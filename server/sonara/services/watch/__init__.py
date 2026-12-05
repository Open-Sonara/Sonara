"""Sonara Watch (Phase 37, spec §53): music monitoring, release intelligence and discovery automation, built as a
center and a set of extensions over Sonara Collections (never a second engine; decisions.md).

Modules and their owners (contracts.md has every signature):

* foundation (implemented): ``base`` (NotSupported, settings, Page), ``clock`` (the one time seam), ``types`` (shared
  dataclasses), ``events`` (hook and real-time events), ``history`` (activity log actions), ``preferences``
  (``preferences.watch``), ``cleanup`` (retention), ``jobs`` (durable job handlers);
* WE engine: ``monitors``, ``schedule``, ``detect``, ``usage``, ``providers``;
* WR release intelligence: ``lifecycle``, ``changes``, ``availability``, ``releases``;
* WS sources and targets: ``targets``, ``labels``, ``compositions``, ``collaborations``, ``searches``, ``feeds``,
  ``module_targets``;
* WM media and playlists: ``videos``, ``playlists``;
* WN notifications, reminders and calendar: ``notify``, ``reminders``, ``calendar``, ``calendar_feeds``;
* WD Radar, playlists and Discovery Inbox: ``radar``, ``generated``, ``inbox``, ``relevance``;
* WP profiles and automation: ``profiles``, ``insights``, ``privacy``;
* WX the Watch center: ``overview``, ``activity``.

A function another builder hasn't built raises :class:`~sonara.services.watch.base.NotSupported` (HTTP 501
``not_supported``); callers handle it honestly. Import modules, not functions (``from sonara.services.watch import
clock`` then ``clock.now()``), so the clock seam and test stand-ins reach every caller.
"""
