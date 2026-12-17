"""People's musical taste for Blends (decisions §6).

Call everything through this package: ``from sonara.services.blend import taste``.

* :func:`for_blend` is the **only** way to read anyone's taste outside this package. It applies each participant's own
  switches every time (``gate.py``). :func:`allowing` answers who allows reading something that isn't in a profile.
* ``document``: the typed document (``TasteProfile``, ``MemberTaste``, what a guest enters).
* :func:`ensure`, :func:`mark_stale`, :func:`drop_unused`, :func:`from_guest` (``profile.py``, builder BT): building
  profiles, in ``profile`` jobs.
* ``exchange`` (the document people can take along), ``compatibility``, ``analysis``: builder BT.
"""

from __future__ import annotations

from sonara.services.blend.taste.document import MemberTaste, TasteProfile
from sonara.services.blend.taste.gate import allowing, for_blend, for_members, variants_in_use
from sonara.services.blend.taste.profile import drop_unused, ensure, from_guest, mark_stale

__all__ = [
    "MemberTaste",
    "TasteProfile",
    "allowing",
    "drop_unused",
    "ensure",
    "for_blend",
    "for_members",
    "from_guest",
    "mark_stale",
    "variants_in_use",
]
