"""How a Blend changes over time (decisions §10.1, §57.17; builder BX): ``GET /blends/{id}/history`` and milestones.

It begins with the Blend. Nothing from before is put in here: looking further back is a reconstruction, labelled as one
(``reconstruct``). Everything rests on what was noted while it happened:

* **compatibility**: the stored points of every pair (``blend_compatibility``, never recomputed). The Blend's score on a day
  is the mean of the pairs whose two people allow ``compatibility`` *now*, so someone who turns it off is out of the past
  too.
* **shared artists and genres**: the daily ``influence`` job notes in the ledger when an artist or genre becomes one
  that two or more people like (``shared_artist``, ``shared_genre``). What people already had in common when they were first
  looked at is marked ``baseline`` and isn't told as new.
* **taste changes**: the same job notes once a month what someone plays more or less of than in the year before
  (``taste_shift``). A number about a person: ``statistics``.
* **milestones**: 100 and 1,000 plays, the 10th shared favorite, a month, every year (ledger ``milestone``), and the
  first score above 50 and 75 (``events`` notes that).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendCompatibility,
    BlendLedgerEntry,
    BlendMember,
    ListeningEvent,
    User,
)
from sonara.schemas.library import artwork_url
from sonara.services.blend import influence, ledger, naming, numbers, plays, registry, signals, taste, tick
from sonara.services.blend.naming import People
from sonara.services.blend.period import day_of, month_key
from sonara.services.blend.taste.document import MemberTaste
from sonara.services.timemachine.analytics import jensen_shannon

__all__ = ["NOTE", "compatibility", "history", "milestones", "note_shared"]

NOTE = "This begins with the Blend. Nothing from before is guessed."
PLAYS = (100, 1000)
SHARED_FAVORITES = 10
TREND_DAYS = 28  # a trend compares the latest score with the one four weeks earlier
TREND_POINTS = 3  # smaller changes are none

# What counts as liking an artist or genre, as a part of someone's taste
LIKES = {"artists": 0.02, "genres": 0.08}
MOST = {"artists": 40, "genres": 8}
SHARED = {"artists": "shared_artist", "genres": "shared_genre"}
CHANGES_SHOWN = 3
CHANGED_BY = {"artists": 0.03, "genres": 0.05}

# The switches a category of compatibility rests on
CATEGORY_SWITCHES: dict[str, str] = {
    "artists": "artists", "tracks": "tracks", "recordings": "tracks", "genres": "genres", "subgenres": "genres",
    "eras": "genres", "sound": "genres", "languages": "genres", "habits": "history", "discovery": "history",
}  # fmt: skip
assert set(CATEGORY_SWITCHES) == set(registry.COMPATIBILITY_CATEGORIES)


# --- noting it (in the influence job) ---------------------------------------------------------------------------------


def note_shared(db: Session, blend: Blend, *, now: datetime | None = None) -> int:
    """Note which artists and genres have become shared since the last time and what each person plays more or less of.
    Reads stored profiles only. Returns how many artists and genres are new."""
    now = now or utcnow()
    tastes = {i: t for i, t in taste.for_blend(db, blend, purpose="analysis").items() if not t.missing}
    found = 0
    for dimension in SHARED:
        found += _note_dimension(db, blend, dimension, tastes, day_of(blend, now))
    for member_id, theirs in tastes.items():
        if {"statistics", "history"} <= theirs.sharing:
            shift = _shift(theirs)
            if shift:
                _put(db, blend.id, "taste_shift", str(member_id), month_key(day_of(blend, now)), shift)
    db.flush()
    return found


def _liked(theirs: MemberTaste, dimension: str) -> set[uuid.UUID]:
    """The artists or genres this person likes: a clear part of what they play, or they said so."""
    dist = theirs.profile.blended(dimension)
    best = sorted(dist.items(), key=lambda row: (-row[1], row[0]))[: MOST[dimension]]
    raw = {key for key, share in best if share >= LIKES[dimension]}
    raw |= set(getattr(theirs.profile.likes, dimension))
    out = set()
    for value in raw:
        try:
            out.add(uuid.UUID(value.rpartition(":")[2]))
        except ValueError:
            continue
    return out


def _note_dimension(
    db: Session, blend: Blend, dimension: str, tastes: Mapping[uuid.UUID, MemberTaste], day: date
) -> int:
    kind = SHARED[dimension]
    who: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    seen_before = set()
    for member_id, theirs in tastes.items():
        if dimension not in theirs.sharing:
            continue
        # the first look at someone only says what they came with
        if not ledger.once(db, blend.id, f"{kind}_seen", str(member_id)):
            seen_before.add(member_id)
        for thing in _liked(theirs, dimension):
            who[thing].add(member_id)
    shared = {thing: members for thing, members in who.items() if len(members) >= 2}
    known = {
        row.subject_key: row
        for row in db.scalars(
            select(BlendLedgerEntry).where(
                BlendLedgerEntry.blend_id == blend.id, BlendLedgerEntry.kind == kind
            )
        )
    }
    new = 0
    for thing, members in shared.items():
        row = known.get(str(thing))
        ids = sorted(str(m) for m in members)
        if row is not None:
            row.data = {**row.data, "members": ids}
            continue
        together = len(members & seen_before) >= 2
        ledger.once(
            db, blend.id, kind, str(thing),
            data={"members": ids, "day": day.isoformat(), "baseline": not together},
        )  # fmt: skip
        new += together
    return new


def _shift(theirs: MemberTaste) -> dict[str, Any]:
    """What they play clearly more or less of now than in the year before: ``{dimension: {"distance", "changes":
    [[id, before, now]]}}``."""
    now, before = theirs.profile.window("now"), theirs.profile.window("year")
    if (now.plays or 0) < influence.MIN_PLAYS_NOW or (before.plays or 0) < influence.MIN_PLAYS_BEFORE:
        return {}
    out: dict[str, Any] = {}
    for dimension, least in CHANGED_BY.items():
        a, b = before.of(dimension), now.of(dimension)
        if dimension not in theirs.sharing or not a or not b:
            continue
        moved = sorted(
            ((key, a.get(key, 0.0), b.get(key, 0.0)) for key in {*a, *b}), key=lambda m: (-abs(m[2] - m[1]), m[0])
        )  # fmt: skip
        changes = [[key, round(x, 3), round(y, 3)] for key, x, y in moved if abs(y - x) >= least][:10]
        out[dimension] = {"distance": round(jensen_shannon(a, b), 3), "changes": changes}
    return out


def _put(db: Session, blend_id: uuid.UUID, kind: str, subject: str, period: str, data: dict[str, Any]) -> None:  # fmt: skip
    """Write a ledger row whose facts may still change (the current month's)."""
    stmt = insert(BlendLedgerEntry).values(
        id=uuid.uuid4(), blend_id=blend_id, kind=kind, subject_key=subject, period_key=period, data=data
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["blend_id", "kind", "subject_key", "period_key"],
            set_={"data": stmt.excluded.data},
        )
    )


# --- milestones ------------------------------------------------------------------------------------------------------


def _after(created: date, *, months: int = 0, years: int = 0) -> date:
    """The same day so many months or years later (the last day of a shorter month)."""
    total = created.year * 12 + created.month - 1 + months + 12 * years
    year, month = divmod(total, 12)
    for day in (created.day, 30, 29, 28):
        try:
            return date(year, month + 1, day)
        except ValueError:
            continue
    raise AssertionError("every month has 28 days")


def _upper_bound(db: Session, blend: Blend) -> int:
    """How many plays the Blend can have at most: counted without looking at what was in the playlist."""
    e = ListeningEvent
    kept = select(BlendMember.playlist_id).where(
        BlendMember.blend_id == blend.id, BlendMember.playlist_id.is_not(None)
    )
    rows = union_all(
        select(e.id).where(e.context_type == "blend", e.context_id == blend.id, e.counted.is_(True)),
        select(e.id).where(e.context_type == "playlist", e.context_id.in_(kept), e.counted.is_(True)),
    ).subquery()
    return int(db.scalar(select(func.count()).select_from(rows)) or 0)


def _reached(db: Session, blend: Blend, now: datetime) -> list[tuple[str, int, date]]:
    """Every milestone the Blend has reached: ``(kind, value, day)``, smaller ones first."""
    today, created = day_of(blend, now), day_of(blend, blend.created_at)
    out: list[tuple[str, int, date]] = []
    waiting = [n for n in PLAYS if not ledger.seen(db, blend.id, "milestone", f"plays:{n}")]
    if waiting and _upper_bound(db, blend) >= waiting[0]:
        total = sum(p.plays for p in plays.for_blend(db, blend, blend.created_at, now))
        out += [("plays", n, today) for n in waiting if total >= n]
    favorites = db.scalar(
        select(func.count()).where(
            BlendLedgerEntry.blend_id == blend.id, BlendLedgerEntry.kind == "shared_favorite"
        )
    )
    if (favorites or 0) >= SHARED_FAVORITES:
        out.append(("shared_favorites", SHARED_FAVORITES, today))
    if (month := _after(created, months=1)) <= today:
        out.append(("months", 1, month))
    years = 1
    while (day := _after(created, years=years)) <= today:
        out.append(("years", years, day))
        years += 1
    return out


@tick.step("milestones", every=timedelta(hours=1), order=320)
def _milestones(db: Session, now: datetime) -> int:
    """Note milestones and tell about new ones (of each kind only the highest)."""
    blends = db.scalars(
        select(Blend)
        .where(Blend.status.in_(("active", "paused")), numbers.several())
        .order_by(func.random())  # with more Blends than one tick handles, everyone gets their turn
        .limit(tick.PER_STEP)
        .with_for_update(skip_locked=True)
    ).all()
    told = 0
    for blend in blends:
        new = {
            kind: (value, day)
            for kind, value, day in _reached(db, blend, now)
            if ledger.once(
                db, blend.id, "milestone", f"{kind}:{value}", data={"value": value, "day": day.isoformat()}
            )
        }
        for kind, (value, day) in new.items():
            signals.send(db, blend, "milestone", kind=kind, value=value, day=day)
            told += 1
    return told


def _milestone_text(kind: str, value: int) -> str:
    if kind == "plays":
        return f"{value:,} plays from this Blend"
    if kind == "shared_favorites":
        return f"{value} tracks everyone likes"
    if kind == "compatibility":
        return f"Musical compatibility reached {value}"
    unit = "month" if kind == "months" else "year"
    return f"{'One' if value == 1 else value} {unit}{'' if value == 1 else 's'} of this Blend"


def milestones(db: Session, blend: Blend, *, limit: int = 50) -> list[dict[str, Any]]:
    """``{kind, value, day, text}``, the latest first."""
    rows = db.scalars(
        select(BlendLedgerEntry).where(
            BlendLedgerEntry.blend_id == blend.id,
            BlendLedgerEntry.kind.in_(("milestone", "compatibility_reached")),
        )
    )
    out = []
    for row in rows:
        kind, _, value = row.subject_key.rpartition(":")
        kind = kind if row.kind == "milestone" else "compatibility"
        if not value.isdigit():
            continue
        day = row.data.get("day") or day_of(blend, row.created_at).isoformat()
        out.append({"kind": kind, "value": int(value), "day": day, "text": _milestone_text(kind, int(value))})
    out.sort(key=lambda m: (m["day"], m["kind"], m["value"]), reverse=True)
    return out[:limit]


# --- compatibility over time --------------------------------------------------------------------------------------------


def _pairs(db: Session, blend: Blend) -> list[BlendCompatibility]:
    """The stored points of every pair whose two people allow a score now, the earliest first."""
    allowed = [m.id for m in taste.allowing(db, blend, "compatibility")]
    if len(allowed) < 2:
        return []
    return list(
        db.scalars(
            select(BlendCompatibility)
            .where(
                BlendCompatibility.blend_id == blend.id,
                BlendCompatibility.member_a.in_(allowed),
                BlendCompatibility.member_b.in_(allowed),
            )
            .order_by(BlendCompatibility.day, BlendCompatibility.id)
        )
    )


Pair = tuple[uuid.UUID, uuid.UUID]


def _pair(point: BlendCompatibility) -> Pair:
    assert point.member_a is not None
    assert point.member_b is not None
    return point.member_a, point.member_b


def _mean(values: Iterable[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return round(sum(known) / len(known), 1) if known else None


def compatibility(db: Session, blend: Blend, people: People) -> dict[str, Any]:
    """``{points, yours, trend, categories}``: the Blend's score over time from the pairs that allow it now, the viewer's
    own pairs with people who are named, and how it has changed in the last four weeks of it."""
    pairs = _pairs(db, blend)
    notes = {
        row[0]: row[1]
        for row in db.execute(
            select(BlendCompatibility.day, BlendCompatibility.note).where(
                BlendCompatibility.blend_id == blend.id, BlendCompatibility.member_a.is_(None),
                BlendCompatibility.note.is_not(None),
            )
        )
    }  # fmt: skip
    latest: dict[Pair, BlendCompatibility] = {}
    by_day: dict[date, dict[Pair, BlendCompatibility]] = {}
    for point in pairs:
        latest[_pair(point)] = point
        by_day[point.day] = dict(latest)  # a pair without a new point keeps its last one
    points: list[dict[str, Any]] = []
    for day, then in by_day.items():
        score = _mean(p.score for p in then.values())
        if score is not None:
            points.append({"day": day.isoformat(), "score": round(score), "pairs": len(then), "note": notes.get(day)})  # fmt: skip
    return {
        "points": points,
        "yours": _yours(people, pairs),
        **_trend(people, by_day),
    }


def _yours(people: People, pairs: list[BlendCompatibility]) -> list[dict[str, Any]]:
    me = next((i for i, p in people.present.items() if p.you), None)
    lines: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    for point in pairs:
        pair = _pair(point)
        if me in pair and point.score is not None:
            other = pair[1] if pair[0] == me else pair[0]
            lines[other].append({"day": point.day.isoformat(), "score": round(point.score)})
    told = [] if people.guarded else [p for p in people.named(lines) if not p.you]
    return [{"person": naming.attribution(people, p.member_id), "points": lines[p.member_id]} for p in told]


def _trend(people: People, by_day: Mapping[date, Mapping[Pair, BlendCompatibility]]) -> dict[str, Any]:
    """``trend``: ``growing``, ``shrinking``, ``steady`` or None (too little to say), over pairs that are in both."""
    nothing: dict[str, Any] = {"trend": None, "change": None, "since": None, "categories": []}
    if not by_day:
        return nothing
    last_day = max(by_day)
    earlier = [d for d in by_day if d <= last_day - timedelta(days=TREND_DAYS)]
    if not earlier:
        return nothing
    first_day = max(earlier)
    now, then = by_day[last_day], by_day[first_day]
    both = [p for p in now if p in then and now[p].score is not None and then[p].score is not None]
    a, b = _mean(then[p].score for p in both), _mean(now[p].score for p in both)
    if a is None or b is None:
        return nothing
    change = round(b - a)
    categories = []
    for code, label in registry.COMPATIBILITY_CATEGORIES.items():
        allowed = set(numbers.sharing(people, {i for p in both for i in p}, CATEGORY_SWITCHES[code]))
        sharing = [p for p in both if allowed.issuperset(p)]
        scores = [(_category(then[p], code), _category(now[p], code)) for p in sharing]
        known = [(x, y) for x, y in scores if x is not None and y is not None]
        if known:
            before, after = _mean(x for x, _ in known), _mean(y for _, y in known)
            assert before is not None
            assert after is not None
            categories.append({"id": code, "label": label.label, "before": round(before), "after": round(after)})  # fmt: skip
    return {
        "trend": "growing"
        if change >= TREND_POINTS
        else "shrinking"
        if change <= -TREND_POINTS
        else "steady",
        "change": change,
        "since": first_day.isoformat(),
        "categories": categories,
    }


def _category(point: BlendCompatibility, code: str) -> float | None:
    found = (point.categories or {}).get(code)
    value = found.get("score") if isinstance(found, Mapping) else None
    return float(value) if isinstance(value, int | float) else None


# --- reading it -------------------------------------------------------------------------------------------------------


def _ledger(db: Session, blend: Blend, kind: str) -> list[BlendLedgerEntry]:
    return list(
        db.scalars(
            select(BlendLedgerEntry).where(
                BlendLedgerEntry.blend_id == blend.id, BlendLedgerEntry.kind == kind
            )
        )
    )


def newly_shared(
    db: Session, blend: Blend, viewer: User, people: People, dimension: str, *, start: date | None = None,
    end: date | None = None, limit: int = 20,
) -> list[dict[str, Any]]:  # fmt: skip
    """Artists or genres that became shared in the Blend, the latest first, between people who still share them."""
    found: list[tuple[str, uuid.UUID, list[uuid.UUID]]] = []
    for row in _ledger(db, blend, SHARED[dimension]):
        day = str(row.data.get("day") or "")
        if row.data.get("baseline") or not day:
            continue
        if (start is not None and day < start.isoformat()) or (end is not None and day > end.isoformat()):
            continue
        members = numbers.sharing(people, [uuid.UUID(m) for m in row.data.get("members") or []], dimension)
        if len(members) >= 2:
            found.append((day, uuid.UUID(row.subject_key), members))
    found.sort(key=lambda f: (f[0], str(f[1])), reverse=True)
    ids = {f[1] for f in found}
    artists = numbers.artist_cards(db, viewer, ids) if dimension == "artists" else {}
    genres = numbers.genre_names(db, ids) if dimension == "genres" else {}
    out: list[dict[str, Any]] = []
    for day, thing, members in found:
        told = [p for p in people.named(members) if p.you or not people.guarded]
        row_out: dict[str, Any]
        if thing in artists:
            card = artists[thing]
            picture = uuid.UUID(card["artwork_id"]) if card["artwork_id"] else None
            row_out = {"id": card["id"], "name": card["name"], "artwork_url": artwork_url(picture)}
        elif thing in genres:
            row_out = {"id": str(thing), "name": genres[thing]}
        else:
            continue
        out.append({**row_out, "day": day, "participants": len(members),
                    "people": [naming.attribution(people, p.member_id) for p in told]})  # fmt: skip
        if len(out) == limit:
            break
    return out


def changes(db: Session, blend: Blend, viewer: User, people: People) -> list[dict[str, Any]]:
    """What each person plays more or less of than in the year before, as last noted: ``{person, month, artists, genres}``
    with ``{id, name, before, now}`` (parts of what they play). The viewer, and people who are named and allow
    ``statistics``."""
    rows: dict[uuid.UUID, BlendLedgerEntry] = {}
    for row in sorted(_ledger(db, blend, "taste_shift"), key=lambda r: r.period_key):
        rows[uuid.UUID(row.subject_key)] = row
    allowed = numbers.sharing(people, rows, "statistics", "history")
    told = [p for p in people.named(allowed) if p.you or not people.guarded]
    things: dict[str, set[uuid.UUID]] = {"artists": set(), "genres": set()}
    for p in told:
        for dimension in things:
            things[dimension] |= {uuid.UUID(c[0]) for c in _changes(rows[p.member_id], dimension)}
    names: dict[str, dict[uuid.UUID, str]] = {
        "artists": {i: c["name"] for i, c in numbers.artist_cards(db, viewer, things["artists"]).items()},
        "genres": numbers.genre_names(db, things["genres"]),
    }
    out = []
    for p in told:
        found: dict[str, list[dict[str, Any]]] = {}
        for dimension in things:
            known = names[dimension]
            found[dimension] = [
                {"id": raw, "name": known[uuid.UUID(raw)], "before": before, "now": now}
                for raw, before, now in (_changes(rows[p.member_id], dimension) if dimension in p.sharing else [])
                if uuid.UUID(raw) in known
            ][:CHANGES_SHOWN]  # fmt: skip
        if any(found.values()):
            out.append({"person": naming.attribution(people, p.member_id), "month": rows[p.member_id].period_key,
                        **found})  # fmt: skip
    return out


def _changes(row: BlendLedgerEntry, dimension: str) -> list[tuple[str, float, float]]:
    found = (row.data.get(dimension) or {}).get("changes") or []
    return [(str(c[0]), float(c[1]), float(c[2])) for c in found]


def history(db: Session, blend: Blend, viewer: User) -> dict[str, Any]:
    """``GET /blends/{id}/history`` for one viewer."""
    people = naming.people(db, blend, viewer)
    return {
        "since": day_of(blend, blend.created_at).isoformat(),
        "compatibility": compatibility(db, blend, people),
        "shared_artists": newly_shared(db, blend, viewer, people, "artists"),
        "shared_genres": newly_shared(db, blend, viewer, people, "genres"),
        "changes": changes(db, blend, viewer, people),
        "recommendations": influence.successes(db, blend, viewer, people=people),
        "milestones": milestones(db, blend),
        "note": NOTE,
    }
