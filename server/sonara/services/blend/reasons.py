"""Why a track is in a Blend, in words (decisions §5.2): written when it's read, for that viewer, from the stored code,
member ids, seed and year, under everyone's switches as they are now.

``blend_entries.sources`` (and ``blend_discoveries.sources``)::

    {"members": ["<member id>", …],            whose taste (or hand) it comes from
     "seed": {"kind": "artist|track|genre|module", "id": "<uuid>", "label": "<saved name>"},
     "year": 2016,                              nostalgia, forgotten favorites: when
     "hide_name": true,                         added by hand, without a name
     "pool": "…", "score": 0.73}                how it was picked (not shown)

A reason never says more than the switches allow: a former or hidden person isn't named (``naming``), a reason from
earlier years needs ``historical``, one from plays ``history``. What can't be told becomes "Picked from what this Blend
shares" (code ``shared``). Seeds the viewer may not see (their library restrictions) aren't named either.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Artist, Genre, Track, User
from sonara.services import restrictions
from sonara.services.blend import registry
from sonara.services.blend.naming import A_PARTICIPANT, FORMER, People, Person, join_names

__all__ = ["GENERIC", "NEEDS_SWITCHES", "Reason", "Seed", "explain", "seeds", "sentence"]

GENERIC = "Picked from what this Blend shares"
GENERIC_CODE = "shared"

# Reasons that rest on people's tastes, and what each of those people must still share for it to be told.
NEEDS_SWITCHES: dict[str, tuple[str, ...]] = {
    "shared_favorite": ("tracks",),
    "member_favorite": ("tracks",),
    "member_habits": ("history",),
    "recently_enjoyed": ("history", "tracks"),
    "forgotten_favorite": ("history", "historical", "tracks"),
    "nostalgia": ("history", "historical"),
    "similar_artist": ("artists",),
    "related_recording": ("tracks",),
    "bridge": (),
}
BY_HAND = {"curated": "Added", "pinned": "Pinned", "suggested": "Suggested"}


@dataclass(frozen=True)
class Reason:
    """``code``: a reason code of ``registry.REASONS``, or ``shared`` when it can't be told. ``people``: the ones the
    sentence names (``{member_id, name, color, you}``)."""

    code: str
    text: str
    people: tuple[Person, ...] = ()

    def out(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "text": self.text,
            "people": [{"member_id": str(p.member_id), "name": "You" if p.you else p.name, "color": p.color,
                        "you": p.you} for p in self.people],
        }  # fmt: skip


@dataclass(frozen=True)
class Seed:
    kind: str
    label: str


SeedKey = tuple[str, str]  # (kind, id or label)


def _ids(sources: Mapping[str, Any]) -> list[uuid.UUID]:
    out = []
    for value in sources.get("members") or []:
        try:
            out.append(uuid.UUID(str(value)))
        except ValueError:
            continue
    return out


def _seed_key(sources: Mapping[str, Any]) -> SeedKey | None:
    seed = sources.get("seed") or {}
    ref = seed.get("id") or seed.get("label")
    return (str(seed.get("kind") or ""), str(ref)) if ref else None


def seeds(db: Session, viewer: User, many: Iterable[Mapping[str, Any]]) -> dict[SeedKey, Seed]:
    """The seeds of several ``sources`` with the names the viewer may see, loaded in one go. Current names win; a seed
    that no longer exists keeps its saved name, unless the viewer's library is restricted (then it can't be checked)."""
    wanted: dict[SeedKey, str] = {}
    for sources in many:
        key = _seed_key(sources)
        if key is not None:
            wanted.setdefault(key, str((sources.get("seed") or {}).get("label") or ""))
    out: dict[SeedKey, Seed] = {}
    restricted = restrictions.of(viewer).active
    with restrictions.scoped(db, viewer):
        for kind, model, column in (("artist", Artist, Artist.name), ("track", Track, Track.title),
                                    ("genre", Genre, Genre.name)):  # fmt: skip
            ids: dict[uuid.UUID, SeedKey] = {}
            for key in wanted:
                if key[0] == kind:
                    try:
                        ids[uuid.UUID(key[1])] = key
                    except ValueError:
                        continue
            if ids:
                for row in db.execute(select(model.id, column).where(model.id.in_(list(ids)))):
                    out[ids[row[0]]] = Seed(kind, str(row[1]))
    for key, label in wanted.items():
        if key not in out and label and (key[0] in ("genre", "module") or not restricted):
            out[key] = Seed(key[0], label)
    return out


@dataclass(frozen=True)
class _Who:
    """The people a sentence mentions: ``text`` ("you, Ana and one participant"); ``many``: it takes a plural verb."""

    text: str
    many: bool
    people: tuple[Person, ...]

    def like(self) -> str:
        return f"{self.text} {'like' if self.many else 'likes'}"

    @property
    def one(self) -> Person | None:
        """The only one mentioned, when that's someone with a name (or the viewer)."""
        person = self.people[0] if len(self.people) == 1 else None
        return person if person is not None and self.text == ("you" if person.you else person.name) else None


def _who(people: People, member_ids: Sequence[uuid.UUID], needs: tuple[str, ...]) -> _Who | None:
    """Who can be mentioned as someone whose taste this is (None: nobody, so the reason isn't told)."""
    ids = list(dict.fromkeys(member_ids))
    telling = [
        p
        for i in ids
        if (p := people.present.get(i)) is not None and p.role != "viewer" and p.sharing.issuperset(needs)
    ]
    if people.guarded:
        telling = [p for p in telling if p.you]
    named = people.named(p.member_id for p in telling)
    words = ["you" if p.you else str(p.name) for p in named]
    unnamed = len(telling) - len(named)
    if unnamed:
        # Saying "some" when it's every one of them would tell on each; "one participant" is true all the same.
        words.append("one participant" if unnamed == 1 or unnamed >= people.unnamed else "some participants")
    if not people.guarded and any(i not in people.present and i not in people.unnamed_former for i in ids):
        words.append(FORMER)
    if not words:
        return None
    return _Who(join_names(words), len(words) > 1 or words[0] in ("you", "some participants"), tuple(named))


def sentence(code: str, sources: Mapping[str, Any], people: People, seed: Seed | None = None) -> Reason:
    """The reason for one entry. ``seed``: from :func:`seeds` (None: there is none, or the viewer may not see it)."""
    ids = _ids(sources)
    if code in BY_HAND:
        return _by_hand(code, ids, people, hide_name=bool(sources.get("hide_name")))
    if code == "module":
        return Reason(code, f"Picked by {seed.label}" if seed is not None else "Picked by an extension")
    if code == "exploration":
        return Reason(code, "Something different to try")
    if code == "discovery":
        who = _who(people, ids, ("artists",)) if ids else None
        tell = seed is not None and (who is not None or (not ids and not people.guarded))
        return Reason(
            code, f"A discovery, similar to {seed.label}" if seed and tell else "A discovery for this Blend"
        )
    if code == "bridge":
        who = _who(people, ids, NEEDS_SWITCHES[code])
        through = f" through {seed.label}" if seed is not None and not people.guarded else ""
        if who is not None and len(who.people) > 1:
            return Reason(code, f"Connects what {who.text} like{through}", who.people)
        return Reason(code, f"Connects different tastes in this Blend{through}")
    who = _who(people, ids, NEEDS_SWITCHES[code]) if code in NEEDS_SWITCHES else None
    if who is None:
        return Reason(GENERIC_CODE, GENERIC)
    if code == "shared_favorite" and (who.one is not None or not who.many):
        code = "member_favorite"  # the others can't be mentioned
    return Reason(code, _about_taste(code, who, seed, sources.get("year")), who.people)


def _about_taste(code: str, who: _Who, seed: Seed | None, year: Any) -> str:
    someone = who.text[0].upper() + who.text[1:]
    if code == "shared_favorite":
        return f"{someone} like this"
    if code == "member_favorite":
        if who.one is not None:
            return f"One of {'your' if who.one.you else _possessive(who.text)} favorites"
        return f"{someone} {'like' if who.many else 'likes'} this a lot"
    if code == "member_habits":
        return f"Fits what {who.text} {'listen' if who.many else 'listens'} to"
    if code == "recently_enjoyed":
        return f"{someone} played this a lot lately"
    if code == "forgotten_favorite":
        return f"{someone} used to play this a lot"
    if code == "nostalgia":
        return f"{someone} played this a lot {f'in {year}' if year else 'years ago'}"
    if code == "similar_artist":
        if seed is None:
            return f"Similar to music {who.like()}"
        return f"Similar to {seed.label}, which {who.like()}"
    if code == "related_recording":
        if seed is None:
            return f"Another version of a song {who.like()}"
        return f"Another version of {seed.label}, which {who.like()}"
    raise ValueError(f"no sentence for Blend reason {code!r}")


def _possessive(name: str) -> str:
    return f"{name}'" if name.endswith("s") else f"{name}'s"


def _by_hand(code: str, ids: list[uuid.UUID], people: People, *, hide_name: bool) -> Reason:
    verb = BY_HAND[code]
    person = people.present.get(ids[0]) if ids else None
    if person is None:
        return Reason(code, f"{verb} by {FORMER}" if ids else f"{verb} by hand")
    if person.you:
        return Reason(code, f"{verb} by you", (person,))
    if person.name is None or hide_name:
        return Reason(code, f"{verb} by {A_PARTICIPANT}")
    return Reason(code, f"{verb} by {person.name}", (person,))


def explain(
    db: Session, viewer: User, people: People, rows: Sequence[tuple[str, Mapping[str, Any]]]
) -> list[Reason]:
    """The reasons of many ``(code, sources)`` in order, with their seeds loaded once. ``viewer``: whose restrictions
    decide which seeds are named."""
    unknown = {code for code, _ in rows} - set(registry.REASONS)
    if unknown:
        raise ValueError(f"unknown Blend reasons {sorted(unknown)}")
    known = seeds(db, viewer, (sources for _, sources in rows))
    out = []
    for code, sources in rows:
        key = _seed_key(sources)
        out.append(sentence(code, sources, people, known.get(key) if key is not None else None))
    return out
