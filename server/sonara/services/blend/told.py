"""What a module was told about people, kept beside what it answered (builder BI).

A module gets what people's switches allow at that moment (``extensions``), and its answer may rest on any of it. So whatever
of an answer is stored (``module_cards``, module questions in ``challenge_questions``) has who it was told about and which
switches they had on, and counts for a person only while they still allow all of that: :func:`now` whenever it's read,
:func:`kept` when somebody changes their choices or leaves and it's decided what is deleted.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from sonara.models import BlendMember
from sonara.services.blend import config, registry
from sonara.services.blend.naming import People

__all__ = ["About", "kept", "note", "now"]

About = Mapping[
    str, Mapping[str, Any]
]  # {"<member id>": {"on": ["artists", …], "from": "2026-01-01" | None}}
# The other two say who may be named and compared; whoever shows an answer looks at them where they matter.
_SAYS_WHAT = tuple(s for s in registry.SWITCHES if s not in ("attribution", "compatibility"))


def _start(member: BlendMember) -> str | None:
    return member.history_from.isoformat() if member.history_from is not None else None


def note(members: Iterable[BlendMember]) -> dict[str, dict[str, Any]]:
    """What these people allow now, to be stored."""
    out = {}
    for member in members:
        sharing = config.Sharing.read(member.sharing)
        out[str(member.id)] = {"on": [s for s in _SAYS_WHAT if sharing.on(s)], "from": _start(member)}
    return out


def now(about: About, people: People) -> set[str]:
    """Those of ``about`` who take part and still allow everything they allowed then. Someone whose account is turned off
    doesn't while it is."""
    out = set()
    for raw, was in about.items():
        person = people.present.get(uuid.UUID(raw))
        if person is not None and person.role != "viewer" and person.sharing.issuperset(was["on"]):
            out.add(raw)
    return out


def kept(about: About, members: Iterable[BlendMember]) -> set[str]:
    """:func:`now` by the memberships themselves (all of them, also of turned-off accounts, which keep theirs), and without
    those who since chose a later day for their history to start."""
    out = set()
    for member in members:
        was = about.get(str(member.id))
        if was is None or member.status != "active" or member.role == "viewer" or member.consented_at is None:
            continue
        start = _start(member)
        later = start is not None and (was["from"] is None or start > was["from"])
        if not later and config.Sharing.read(member.sharing).on(*was["on"]):
            out.add(str(member.id))
    return out
