"""People's musical taste for Blends (decisions §6).

Call everything through this package: ``from sonara.services.blend import taste``.

* :func:`for_blend` is the **only** way to read anyone's taste outside this package. It applies each participant's own
  switches every time (``gate.py``). :func:`allowing` answers who allows reading something that isn't in a profile.
* ``document``: the typed document (``TasteProfile``, ``MemberTaste``, what a guest enters).
* ``profile.py`` keeps the profiles, which ``profile`` jobs build: :func:`ensure`, :func:`drop_unused`, :func:`from_guest`,
  and what the rest of Sonara calls when something they rest on changed: :func:`mark_stale` (one person),
  :func:`touched` (several, or everyone), :func:`history_changed`, :func:`tracks_changed`, :func:`history_deleted`.
* ``exchange`` (the document people can take along), ``compatibility`` (how similar two people's music is) and
  ``analysis`` (what it has in common and where it meets).
"""

from __future__ import annotations

from sonara.services.blend.taste.document import MemberTaste, TasteProfile
from sonara.services.blend.taste.gate import allowing, for_blend, for_members, variants_in_use
from sonara.services.blend.taste.profile import (
    drop_unused,
    ensure,
    from_guest,
    history_changed,
    history_deleted,
    mark_stale,
    touched,
    tracks_changed,
)

__all__ = [
    "MemberTaste",
    "TasteProfile",
    "allowing",
    "drop_unused",
    "ensure",
    "for_blend",
    "for_members",
    "from_guest",
    "history_changed",
    "history_deleted",
    "mark_stale",
    "touched",
    "tracks_changed",
    "variants_in_use",
]
