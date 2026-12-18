"""What a Blend's plays say about the group (Phase 43, spec §58.32): how many genres it goes through month by month, which
kinds of recordings it plays, what its playlist and its discoveries lead to, how evenly everybody is in it, and milestones.

**Small groups.** A number about a group of two tells each of them about the other: they only have to take their own plays
away. So everything here needs :data:`NEEDS` people who each have a part in it, for every month and every kind of recording
on its own as well; otherwise it is missing with the reason (``too_few_people``) and how many there are. Nothing here names
anybody, or a recording, artist or genre somebody played.

It reads what ``statistics`` reads, with the same switches: only plays from the Blend (``plays``) of people who allow
``history`` and ``statistics`` now, for genres also ``genres``, for recordings also ``tracks``.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Blend
from sonara.services.analytics.catalog import FullCatalog
from sonara.services.blend import evolution, influence, numbers, plays
from sonara.services.blend.appearances import shown
from sonara.services.blend.naming import People
from sonara.services.blend.period import Period
from sonara.services.blend.plays import BlendPlay
from sonara.services.timemachine import keys

__all__ = ["NEEDS", "NEEDS_FOUND", "of_group"]

NEEDS = 3  # people, for any number about the group
BALANCE = ((0.85, "even"), (0.5, "mostly_even"), (0.0, "uneven"))
NEEDS_FOUND = 20  # recordings, for a rate: the same as for recommendations in Insights


def of_group(db: Session, blend: Blend, people: People, period: Period, found: Iterable[BlendPlay],
             share: Mapping[uuid.UUID, float]) -> dict[str, Any]:  # fmt: skip
    """The ``group`` of ``GET /blends/{id}/statistics``. ``found``: the period's plays; ``share``: each person's part of the
    playlist as it stands (``statistics.shares``)."""
    rows = [p for p in found if p.plays]
    allowed = set(numbers.sharing(people, {p.member_id for p in rows}, "tracks"))
    with_tracks = [p for p in rows if p.member_id in allowed]
    return {
        "needs": NEEDS,
        "genre_exploration": _exploration(db, blend, period),
        "recording_preferences": _enough(with_tracks, lambda _: _versions(db, with_tracks)),
        "playlist": _enough(with_tracks, lambda who: _playlist(db, blend, period, with_tracks, who)),
        "discoveries": _discoveries(db, blend, period),
        "representation": _representation(people, share),
        "milestones": [m for m in evolution.milestones(db, blend, limit=200)
                       if period.first_day.isoformat() <= m["day"] <= period.last_day.isoformat()],
    }  # fmt: skip


def _answer(people: int, data: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """``{people, reason, …}``: the numbers when enough people are behind them, else why there are none."""
    if people < NEEDS:
        return {"people": people, "reason": "too_few_people"}
    return {"people": people, "reason": None, **data()}


def _enough(rows: list[BlendPlay], data: Callable[[int], dict[str, Any]]) -> dict[str, Any]:
    who = len({p.member_id for p in rows})
    return _answer(who, lambda: data(who))


# --- genres, month by month -------------------------------------------------------------------------------------------------


def _exploration(db: Session, blend: Blend, period: Period) -> dict[str, Any]:
    """How many genres the group played from the Blend in each month, and how many of them for the first time."""
    # from the Blend's first day: whether a genre is new depends on what was played before the period
    rows = plays.by_month(db, blend, blend.created_at, period.end, "genres")
    known = numbers.facts(db, numbers.track_ids(r.key for r in rows))
    first, last = period.first_day.isoformat()[:7], period.last_day.isoformat()[:7]
    genres: dict[str, set[uuid.UUID]] = defaultdict(set)
    who: dict[str, set[uuid.UUID]] = defaultdict(set)
    total: Counter[str] = Counter()
    with_genre: Counter[str] = Counter()
    for r in rows:
        track = keys.track_id(r.key)
        of = known[track].genres if track in known else ()
        genres[r.month].update(of)
        who[r.month].add(r.member_id)
        total[r.month] += r.plays
        with_genre[r.month] += r.plays if of else 0
    inside = [m for m in sorted(total) if first <= m <= last]
    everyone = {i for m in inside for i in who[m]}

    def data() -> dict[str, Any]:
        seen: set[uuid.UUID] = set()
        months = []
        for month in sorted(total):
            new = genres[month] - seen
            if month in inside:
                enough = len(who[month]) >= NEEDS
                months.append({
                    "month": month, "people": len(who[month]), "genres": len(genres[month]) if enough else None,
                    # in the first month everything is new: that says nothing
                    "new_genres": len(new) if enough and seen else None,
                })  # fmt: skip
            seen |= genres[month]
        plays_ = sum(total[m] for m in inside)
        return {
            "genres": len({g for m in inside for g in genres[m]}),
            "months": months,
            "known": round(sum(with_genre[m] for m in inside) / plays_, 4),
        }

    return _answer(len(everyone), data)


# --- recordings -------------------------------------------------------------------------------------------------------------


def _versions(db: Session, rows: list[BlendPlay]) -> dict[str, Any]:
    """Kinds of recordings (covers, remixes, live…) by plays. What fewer than three people played is only added up."""
    catalog = FullCatalog(db)
    facts = catalog.facts(numbers.track_ids(p.key for p in rows))
    count: Counter[str] = Counter()
    who: dict[str, set[uuid.UUID]] = defaultdict(set)
    total = known = 0
    for p in rows:
        track = keys.track_id(p.key)
        types = facts[track].version_types if track in facts else ()
        total += p.plays
        known += p.plays if types else 0
        for kind in types:
            count[kind] += p.plays
            who[kind].add(p.member_id)
    told = [k for k in sorted(count, key=lambda k: (-count[k], k)) if len(who[k]) >= NEEDS]
    names = catalog.labels("version_types", told)
    rest = sum(n for k, n in count.items() if k not in told)
    return {
        "kinds": [{"id": k, "name": names.get(k) or k, "plays": count[k], "share": round(count[k] / known, 4)} for k in told],
        "others": {"plays": rest, "share": round(rest / known, 4)} if rest else None,
        "known": round(known / total, 4),
    }  # fmt: skip


# --- what its recommendations lead to ----------------------------------------------------------------------------------------


def _playlist(
    db: Session, blend: Blend, period: Period, rows: list[BlendPlay], people: int
) -> dict[str, Any]:
    """How much of what was in the playlist got played: by anybody, by several, and by each person on average."""
    playable = {
        s.track_id for s in shown(db, blend, period.start, period.end).values() if s.track_id is not None
    }
    who: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for p in rows:
        track = keys.track_id(p.key)
        if track in playable:
            who[track].add(p.member_id)
    shown_n = len(playable)
    return {
        "recordings": shown_n,
        "played": len(who),
        "played_by_several": sum(1 for ids in who.values() if len(ids) > 1),
        "average_share": round(sum(len(ids) for ids in who.values()) / people / shown_n, 4)
        if shown_n
        else None,
    }


def _discoveries(db: Session, blend: Blend, period: Period) -> dict[str, Any]:
    """What people played for the first time because the Blend had it from somebody else, and how much of it they kept:
    liked it, or came back to it."""
    rows = influence.found_by(db, blend, period.first_day, period.last_day)
    found = {(r.listener_id, r.subject_key): int((r.evidence or {}).get("plays") or 0)
             for r in rows if r.kind == "first_play"}  # fmt: skip
    liked = {(r.listener_id, r.subject_key) for r in rows if r.kind != "first_play"}
    kept = {pair for pair, n in found.items() if n >= 2 or pair in liked}
    listeners: Counter[str] = Counter(key for _, key in found)

    def data() -> dict[str, Any]:
        return {
            "found": len(found),
            "kept": len(kept),
            "success_rate": round(len(kept) / len(found), 4) if len(found) >= NEEDS_FOUND else None,
            "needs_found": NEEDS_FOUND,
            "recordings": len(listeners),
            "found_by_several": sum(1 for n in listeners.values() if n > 1),
        }

    return _answer(len({i for i, _ in found}), data)


# --- how evenly everybody is in it --------------------------------------------------------------------------------------------


def _representation(people: People, share: Mapping[uuid.UUID, float]) -> dict[str, Any]:
    """How evenly the playlist as it stands comes from the people in it, as a word. Never as a number: of three people, each
    could work out the other two's parts from it, also when they aren't named."""
    of = numbers.sharing(people, people.present, "statistics")
    parts = [share.get(i, 0.0) for i in of]
    whole = sum(parts)

    def data() -> dict[str, Any]:
        n = len(parts)
        if not whole:
            return {"balance": None, "equal_share": round(1 / n, 4), "yours": None}
        # the inverse of Simpson's index: n when everybody has the same part, 1 when it all comes from one
        even = (1 / sum((p / whole) ** 2 for p in parts) - 1) / (n - 1)
        yours = next((share.get(i, 0.0) / whole for i in of if people.present[i].you), None)
        return {
            "balance": next(word for least, word in BALANCE if even >= least),
            "equal_share": round(1 / n, 4),
            "yours": round(yours, 4) if yours is not None else None,
        }

    return _answer(len(of), data)
