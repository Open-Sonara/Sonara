"""Sonara Blend (Phase 42, spec §57): shared playlists from the music taste of several people, with their consent.

Nothing is imported here, so importing one module doesn't pull in the rest. The pieces every other module stands on:

* ``registry`` — vocabularies, labels, warnings, algorithm versions, job kinds, signals, events.
* ``config`` — the ``blend`` settings group (cached) and the validated settings of one Blend, with defaults per type;
  ``preferences`` — a person's Blend preferences.
* ``access`` — who may do what in a Blend (the only place that decides it); ``service`` — create, change, archive,
  delete, and the state a generation leaves behind.
* ``taste`` — people's musical taste. ``taste.for_blend`` is the **only** way to read it outside that package: it
  applies every participant's own switches each time it's read.
* ``items`` / ``reasons`` — stored recordings and why they were picked, as one viewer may see them.
* ``jobs`` / ``tick`` — durable jobs (queue ``blend``) and the periodic steps; ``ledger`` — things that happen once.
* ``signals`` / ``events`` — what happened, said in one place; realtime and hook events, notifications and follow-ups
  listen. Nothing else calls events or notifications directly.

Three rules: nothing about a person is read before they joined nor beyond their switches; people are stored as member
ids and named only when read, for that viewer; a worker session is unrestricted, so each person's scope is entered
separately (``jobs.as_person``), never one around everybody.

Every module of this package (``taste`` included) is imported before a job runs or a signal is delivered
(``jobs.load_modules``), so a module registers its job handlers, tick steps and signal handlers at import time.
"""
