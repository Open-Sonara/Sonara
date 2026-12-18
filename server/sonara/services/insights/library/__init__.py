"""Sonara Insights: the library (spec 58.21 to 58.24, decisions §12).

* ``checks.py``: what can be found in the library, one SQL condition on a track each: what is missing, what contradicts
  itself, what was never played, what is below the wanted quality. Everything else counts or lists through them.
* ``statistics.py``, ``health.py``, ``quality.py``, ``utilization.py``: the numbers of the pages. Each has a
  ``count(db)`` that reads with whatever restrictions the session has, so the daily job and a restricted person's live
  answer run the same code.
* ``twins.py``: artists and albums that may be in the library twice.
* ``snapshots.py``: the daily job that stores those numbers in ``library_snapshots``, and how pages read them.
* ``plays.py``: how often a person played each track of the library.
* ``items.py``: the tracks behind a check. ``datasets.py``, ``growth.py``: the same numbers for the query engine.
* ``presets.py``: ready-made widgets.

**Recordings and files are never mixed.** A recording is a row of ``tracks``, a file one of ``audio_files``: a recording
can have several files, and a part of a compilation has none. Every number says which of the two it counts.

**Stored numbers are about the whole library**, so people with library restrictions never get them: theirs are counted
while they wait, over what they may see, or left out.
"""
