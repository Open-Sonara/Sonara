"""A Blend Rewind as one viewer sees it (builder BX): the stored facts of the people who allow them *now*, as cards in Sonara
Rewind's shape (``rewind/report.py``).

Card types Rewind already knows keep their name and fields (``listening_time``, ``variety``, ``top_track``, ``top_artist``,
``top_genre``), so its components draw them; the others begin with ``blend_``. Tracks and artists the viewer may not see are
left out and counted.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.timeutil import utc_iso
from sonara.models import Blend, BlendRecap, User
from sonara.services.blend import evolution, influence, naming, numbers, period, recaps, statistics
from sonara.services.blend.naming import People
from sonara.services.blend.period import Period

__all__ = ["report"]

TOP = 5

Card = dict[str, Any] | None
Who = Mapping[str, set[str]]


class _View:
    """One recap for one viewer."""

    def __init__(self, db: Session, blend: Blend, recap: BlendRecap, viewer: User, people: People) -> None:
        self.db, self.blend, self.viewer, self.people = db, blend, viewer, people
        self.data: dict[str, Any] = recap.data or {}
        self.facts: dict[str, dict[str, Any]] = self.data.get("members") or {}
        self.members = self.allowed(self.facts, "history", "statistics")
        self.seen: set[uuid.UUID] = set()
        self.missed: set[uuid.UUID] = set()

    def allowed(self, ids: Iterable[str], *switches: str) -> list[str]:
        """Those of these people who are still there and allow ``switches`` now."""
        return [str(i) for i in numbers.sharing(self.people, [uuid.UUID(i) for i in ids], *switches)]

    def total(self, number: str) -> int:
        return sum(int(self.facts[m][number]) for m in self.members)

    def played(self, *switches: str) -> tuple[Counter[str], dict[str, set[str]]]:
        """``(plays, who)`` per track, of the people who allow ``switches`` as well."""
        total: Counter[str] = Counter()
        who: dict[str, set[str]] = defaultdict(set)
        for member_id in self.allowed(self.members, *switches):
            for track, n in (self.facts[member_id].get("tracks") or {}).items():
                total[track] += n
                who[track].add(member_id)
        return total, who

    def per(self, what: str) -> tuple[Counter[str], dict[str, set[str]]]:
        """``(plays, who)`` per artist or genre (``artists``, ``genres``: also the switch people must allow)."""
        known = self.data.get("tracks") or {}
        total: Counter[str] = Counter()
        who: dict[str, set[str]] = defaultdict(set)
        for member_id in self.allowed(self.members, what):
            for track, n in (self.facts[member_id].get("tracks") or {}).items():
                for thing in (known.get(track) or {}).get(what) or ():
                    total[thing] += n
                    who[thing].add(member_id)
        return total, who

    def cards(self, tracks: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Track cards the viewer may see; the others are counted as hidden."""
        wanted = [uuid.UUID(t) for t in tracks]
        found = numbers.track_cards(self.db, self.viewer, wanted)
        self.seen |= set(found)
        self.missed |= {t for t in wanted if t not in found}
        return {str(t): card for t, card in found.items()}


def report(db: Session, blend: Blend, recap: BlendRecap, viewer: User, found: Period) -> dict[str, Any]:
    """A recap for one viewer: Rewind's shape with ``counted`` ("3 of 4 participants") and ``hidden`` (tracks that aren't
    available to them). ``available`` is false, with a ``reason``, when there is nothing to tell."""
    people = naming.people(db, blend, viewer)
    view = _View(db, blend, recap, viewer, people)
    tracks, who = view.played("tracks")
    made = (
        _listening_time(view, recap, found),
        _variety(view),
        _top_track(view, tracks, who),
        _shared_tracks(view, tracks, who),
        _top_artist(view),
        _top_genre(view),
        _discoveries(view, tracks, who),
        _unexpected(view),
        _genres_together(view, found),
        _compatibility(view, found),
        _contributions(view, found),
        _forgotten(view),
    )
    cards = [card for card in made if card is not None]
    return {
        "id": str(recap.id),
        "version": recaps.DATA_VERSION,
        "kind": recap.kind,
        "period": {
            "key": recap.period_key,
            "label": found.label,
            "start": utc_iso(found.start),
            "end": utc_iso(found.end),
            "first_day": found.first_day.isoformat(),
            "last_day": found.last_day.isoformat(),
            "days": (found.last_day - found.first_day).days + 1,
            "tz": found.tz,
        },
        "totals": {
            "listening_ms": view.total("listened_ms"),
            "plays": view.total("plays"),
            "tracks": len(view.played()[0]),
        },
        "counted": statistics.counted(db, blend, people),
        "available": bool(cards),
        "reason": None if cards else "There isn't enough listening from this Blend for a recap yet.",
        "cards": cards,
        "personality": None,
        "hidden": len(view.missed - view.seen),
        "finalized": recap.finalized,
        "generated_at": utc_iso(recap.generated_at),
        "note": statistics.NOTE,
    }


def _ranked(total: Counter[str], who: Who, *, people: int = 1, plays: int = 1) -> list[str]:
    """The most played ones, with at least so many people and plays."""
    ranked = sorted(total, key=lambda t: (-total[t], -len(who[t]), t))
    return [t for t in ranked if len(who[t]) >= people and total[t] >= plays]


def _listening_time(view: _View, recap: BlendRecap, found: Period) -> Card:
    ms = view.total("listened_ms")
    if ms < 60_000:
        return None
    return {
        "type": "listening_time",
        "minutes": ms // 60_000,
        "hours": round(ms / 3_600_000, 1),
        "previous_minutes": _previous(view, recap, found),
    }


def _previous(view: _View, recap: BlendRecap, found: Period) -> int | None:
    """The minutes of the month or year before, when its recap has the same people in it: another number of people can't
    be compared."""
    if recap.kind == "lifetime":
        return None
    before = found.first_day - timedelta(days=1)
    key = period.month_key(before) if recap.kind == "month" else f"{before.year:04d}"
    row = recaps.stored(view.db, view.blend, recap.kind, key)
    then = (row.data.get("members") or {}) if row is not None and row.finalized else {}
    if not then or set(view.allowed(then, "history", "statistics")) != set(view.members):
        return None
    return sum(int(then[m]["listened_ms"]) for m in view.members) // 60_000


def _variety(view: _View) -> Card:
    """How many different tracks, artists and albums: numbers, so ``statistics`` is enough."""
    total, _ = view.played()
    if not total:
        return None
    known = view.data.get("tracks") or {}
    artists = {a for t in total for a in (known.get(t) or {}).get("artists") or ()}
    albums = {a for t in total if (a := (known.get(t) or {}).get("album"))}
    return {"type": "variety", "tracks": len(total), "artists": len(artists), "albums": len(albums)}


def _top_track(view: _View, total: Counter[str], who: Who) -> Card:
    ranked = _ranked(total, who, plays=2)[: TOP * 4]
    cards = view.cards(ranked)
    top = [{"track": cards[t], "plays": total[t]} for t in ranked if t in cards][:TOP]
    return {"type": "top_track", **top[0], "runners_up": top[1:]} if top else None


def _shared_tracks(view: _View, total: Counter[str], who: Who) -> Card:
    """The tracks two or more people played from the Blend, the most played first."""
    ranked = _ranked(total, who, people=2)[: TOP * 4]
    cards = view.cards(ranked)
    rows = [{"track": cards[t], "plays": total[t], "listeners": len(who[t])} for t in ranked if t in cards]
    return {"type": "blend_shared_tracks", "tracks": rows[: TOP * 2]} if rows else None


def _top_artist(view: _View) -> Card:
    """The artists two or more people played from the Blend."""
    total, who = view.per("artists")
    ranked = _ranked(total, who, people=2)[: TOP * 4]
    cards = numbers.artist_cards(view.db, view.viewer, [uuid.UUID(a) for a in ranked])
    top = [
        {"artist": cards[uuid.UUID(a)], "plays": total[a], "listeners": len(who[a])}
        for a in ranked
        if uuid.UUID(a) in cards
    ][:TOP]
    return {"type": "top_artist", **top[0], "runners_up": top[1:]} if top else None


def _top_genre(view: _View) -> Card:
    """Each genre's part of the plays (a track counts for each of its genres)."""
    total, who = view.per("genres")
    of = sum(sum((view.facts[m].get("tracks") or {}).values()) for m in view.allowed(view.members, "genres"))
    ranked = _ranked(total, who, plays=3)[:TOP]
    names = numbers.genre_names(view.db, [uuid.UUID(g) for g in ranked])
    top = [
        {"genre": names[uuid.UUID(g)], "share": round(total[g] / of, 3)}
        for g in ranked
        if uuid.UUID(g) in names
    ]
    return {"type": "top_genre", **top[0], "others": top[1:]} if top else None


def _discoveries(view: _View, total: Counter[str], who: Who) -> Card:
    """Discoveries of this time that were liked, or played more than once."""
    likes_of = view.data.get("likes") or {}
    rows = []
    for track in view.data.get("discovered") or []:
        likes, n = len(view.allowed(likes_of.get(track) or [])), total[track]
        if likes or n >= 2:
            rows.append((-likes, -len(who.get(track, ())), -n, track))
    rows.sort()
    cards = view.cards(r[3] for r in rows[: TOP * 2])
    out = [
        {"track": cards[t], "likes": -likes, "listeners": -people, "plays": -n}
        for likes, people, n, t in rows
        if t in cards
    ]
    return {"type": "blend_discoveries", "tracks": out[:TOP]} if out else None


def _unexpected(view: _View) -> Card:
    """Tracks two or more people like although one person's taste at most brought them in. ``from``: 1, or 0 when the Blend
    found it."""
    brought = view.data.get("brought") or {}
    rows = []
    for track, likers in (view.data.get("likes") or {}).items():
        fans, source = len(view.allowed(likers)), int(brought.get(track, 2))
        if fans >= 2 and source <= 1:
            rows.append((-fans, source, track))
    rows.sort()
    cards = view.cards(r[2] for r in rows[: TOP * 2])
    out = [{"track": cards[t], "likes": -fans, "from": source} for fans, source, t in rows if t in cards]
    return {"type": "blend_unexpected", "tracks": out[:TOP]} if out else None


def _genres_together(view: _View, found: Period) -> Card:
    """Genres two or more people played from the Blend. ``new``: it became one they share in this time."""
    total, who = view.per("genres")
    ranked = _ranked(total, who, people=2)[:TOP]
    if not ranked:
        return None
    names = numbers.genre_names(view.db, [uuid.UUID(g) for g in ranked])
    shared = evolution.newly_shared(
        view.db, view.blend, view.viewer, view.people, "genres", start=found.first_day, end=found.last_day,
        limit=100,
    )  # fmt: skip
    new = {g["id"] for g in shared}
    rows = [
        {
            "genre": {"id": g, "name": names[uuid.UUID(g)]},
            "plays": total[g],
            "listeners": len(who[g]),
            "new": g in new,
        }
        for g in ranked
        if uuid.UUID(g) in names
    ]
    return {"type": "blend_genres_together", "genres": rows} if rows else None


def _compatibility(view: _View, found: Period) -> Card:
    """The score at the beginning and at the end (no card without two days to compare)."""
    points = evolution.compatibility(view.db, view.blend, view.people)["points"]
    until = [p for p in points if p["day"] <= found.last_day.isoformat()]
    if not until:
        return None
    before = next((p for p in reversed(until) if p["day"] <= found.first_day.isoformat()), until[0])
    after = until[-1]
    if before["day"] == after["day"]:
        return None
    return {
        "type": "blend_compatibility",
        "before": before["score"],
        "after": after["score"],
        "change": after["score"] - before["score"],
        "first_day": before["day"],
        "last_day": after["day"],
    }


def _contributions(view: _View, found: Period) -> Card:
    """What each person brought: tracks from their taste (``tracks``), tracks they added (``added``) and what the others
    found through them (``introduced``, confirmed only). Numbers about people: named ones, the rest added up."""
    stored = view.data.get("contributed") or {}
    through = influence.found_through(
        view.db, view.blend, view.viewer, view.people, start=found.first_day, end=found.last_day
    )
    values: dict[uuid.UUID, dict[str, int | float | None]] = {}
    for member_id in view.allowed(stored, "statistics"):
        i = uuid.UUID(member_id)
        values[i] = {**stored[member_id], "introduced": through.get(i, {}).get("confirmed", 0)}
    if not values:
        return None
    rows, others = numbers.by_person(view.people, values)
    return {"type": "blend_contributions", "people": rows, "others": others}


def _forgotten(view: _View) -> Card:
    """Shared favorites nobody has played from the Blend for two months."""
    rows = []
    for f in view.data.get("forgotten") or []:
        fans = view.allowed(f["members"], "history", "statistics", "tracks")
        if len(fans) >= 2:
            rows.append((f["track"], len(fans), f["last_on"]))
    cards = view.cards(r[0] for r in rows[: TOP * 2])
    out = [{"track": cards[t], "people": n, "last_on": day} for t, n, day in rows if t in cards]
    return {"type": "blend_forgotten", "tracks": out[:TOP]} if out else None
