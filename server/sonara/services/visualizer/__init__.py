"""Sonara Visualizer on the server (Phase 44, spec §59). The pictures are made in the browser; the server keeps the
documents they are made from, checks them, and tells a person's screens about each other.

* ``registry``: names, permissions, events and limits in one place; ``load()`` imports everything that registers itself.
* ``config``, ``preferences``, ``devices``: the server's settings, a person's, and those of each device.
* ``catalog``: what the engine can draw (``catalog.json``) and the built-in presets (``builtin.json``). Both files are
  written by the web engine's export script; never edit them by hand.
* ``documents``, ``overrides``: checking a preset document, and somebody's changes to one.
* ``refs``, ``presets``: how a preset is named, and reading and changing presets.
* ``events``, ``tick``, ``merges``, ``templates``, ``accounts``: what other parts of Sonara connect to.
* ``portable``, ``changes``, ``images``: files of presets and copies, what an update or a person changed, pictures.
* ``collections``, ``collection_files``, ``rules``, ``picking``, ``theming``: presets taking turns, rules, and what
  shows now and why.
* ``packages``, ``usage``, ``vault``: what was installed from templates, numbers of use, recycle bin and restores.
"""
