"""What people found through each other (decisions §10.2, §57.18; builder BX): job kind ``influence``.

Two kinds of certainty, never mixed:

* **confirmed**: something that happened in the Blend. ``first_play``: the person's first known play of a recording was
  one from the Blend, which had it from somebody else's taste. ``liked``: they liked it there and didn't know it before.
  ``personal_favorite``: one of those became a favorite of theirs later.
* **inferred**, always worded "may have". ``later_play``: they first played it somewhere else within 30 days after the Blend
  showed it. ``artist_growth`` and ``genre_growth``: they play more of an introducer's main artist or genre than before,
  and played it from the Blend.

Nobody's "first" is claimed without their whole history: for people who share only a part of it (``historical`` off, or a
start day) there are no ``first_play`` and ``later_play`` rows, and imported play counts without dates count as "known
before".

The listener must allow ``statistics``, the introducer ``attribution``, and both the kind of thing it is about (tracks,
artists, genres). That's checked when a row is made and again whenever one is read.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendFeedback,
    BlendInfluence,
    BlendJob,
    BlendMember,
    Favorite,
    ImportedPlayStatistic,
    ListeningEvent,
    User,
)
from sonara.schemas.library import artwork_url
from sonara.services import imported_history, private_sessions
from sonara.services.blend import config, feedback, items, jobs, naming, numbers, plays, taste, tick
from sonara.services.blend.appearances import Shown, shown
from sonara.services.blend.naming import People, Person, join_names
from sonara.services.blend.period import day_of
from sonara.services.blend.taste.document import MemberTaste
from sonara.services.timemachine import keys, sealing

__all__ = [
    "KINDS",
    "Cursor",
    "about_listener",
    "contributions",
    "found_by",
    "found_through",
    "job_key",
    "listing",
    "run",
    "start",
    "successes",
]

WITHIN = timedelta(days=30)  # a first play elsewhere this soon after the Blend showed it may come from it
GROWTH_AFTER = timedelta(days=30)  # how long someone is in the Blend before growth may come from it
MAIN_ARTISTS, MAIN_GENRES = 5, 3  # an introducer's main ones
MAIN_SHARE = {"artists": 0.03, "genres": 0.10}
GROWN_BY = {"artists": 0.03, "genres": 0.05}  # and at least twice as much as before
MIN_PLAYS_NOW, MIN_PLAYS_BEFORE, MIN_BLEND_PLAYS = 20, 50, 3

KINDS: dict[str, tuple[str, ...]] = {  # what the listener must allow for each kind (``statistics`` always)
    "first_play": ("history", "historical", "tracks"),
    "liked": ("tracks",),
    "personal_favorite": ("tracks",),
    "later_play": ("history", "historical", "tracks"),
    "artist_growth": ("history", "artists"),
    "genre_growth": ("history", "genres"),
}
INTRODUCER: dict[str, str] = {  # and what the introducer must (``attribution`` always)
    "first_play": "tracks", "liked": "tracks", "personal_favorite": "tracks", "later_play": "tracks",
    "artist_growth": "artists", "genre_growth": "genres",
}  # fmt: skip

Cursor = tuple[date, uuid.UUID]


# --- finding it -----------------------------------------------------------------------------------------------------


@dataclass
class _Listens:
    """What is known about one person's plays of a track: the first one ever, and how many since they joined."""

    first_at: datetime | None = None
    plays: int = 0


@dataclass
class _Row:
    kind: str
    certainty: str
    subject_key: str
    introducers: frozenset[uuid.UUID]
    day: date
    shown: Shown | None = None
    artist_id: uuid.UUID | None = None
    genre_id: uuid.UUID | None = None
    evidence: dict[str, Any] = field(default_factory=dict)


def job_key(blend_id: uuid.UUID) -> str:
    return f"influence:{blend_id}"


def start(db: Session, blend: Blend, **kwargs: Any) -> tuple[BlendJob, bool]:
    return jobs.create_or_get(db, "influence", blend_id=blend.id, job_key=job_key(blend.id), **kwargs)


@jobs.handler("influence")
def run(ctx: jobs.JobContext) -> dict[str, Any]:
    """Look at every participant who allows it, one after the other, and bring their rows up to date. Once a day is also
    when modules are asked for their statistics: before the first person, while nothing is open."""
    from sonara.services.blend import evolution, module_cards

    db, blend = ctx.db, ctx.blend
    now = utcnow()
    evolution.note_shared(db, blend, now=now)
    ctx.step("influence")
    module_cards.refresh(ctx)
    blend = ctx.blend
    listeners = taste.allowing(db, blend, "statistics", "tracks")
    listeners += [
        m for m in taste.allowing(db, blend, "statistics", "history") if m.id not in {x.id for x in listeners}
    ]
    ids = [m.id for m in listeners]
    done = 0
    for n, member_id in enumerate(ids, start=1):
        blend = ctx.lock_blend()
        # read again under the lock: whoever withdrew in the meantime isn't looked at
        member = next((m for m in taste.allowing(db, blend, "statistics") if m.id == member_id), None)
        if member is not None and member.user_id is not None:
            _look_at(db, blend, member, now=now)
            done += 1
        ctx.checkpoint(percent=round(100 * n / len(ids)))
    return {"participants": done}


def _introducers(db: Session, blend: Blend, switch: str) -> set[uuid.UUID]:
    """Who may be named as the one something came from."""
    return {m.id for m in taste.allowing(db, blend, "attribution", switch) if not m.anonymous}


def _look_at(db: Session, blend: Blend, member: BlendMember, *, now: datetime) -> None:
    user = db.get(User, member.user_id)
    assert user is not None
    sharing = config.Sharing.read(member.sharing)
    rows: list[_Row] = []
    checked: set[str] = set()
    played = [p for p in plays.of_member(db, blend, member.id, blend.created_at, now) if p.plays]
    if sharing.on("tracks"):
        found = _candidates(db, blend, member)
        checked = set(found)
        rows += _recordings(db, blend, member, user, found, {p.key: p.first_at for p in played}, now=now)
    if sharing.on("history"):
        rows += _growth(db, blend, member, Counter({p.key: p.plays for p in played}), now=now)
    _store(db, blend, member, rows, checked)


def _candidates(db: Session, blend: Blend, member: BlendMember) -> dict[str, Shown]:
    """Library tracks the Blend showed this person that came from somebody else who may be named."""
    others = _introducers(db, blend, "tracks") - {member.id}
    return {
        key: s
        for key, s in shown(db, blend).items()
        if s.track_id is not None and member.id not in s.member_ids and s.member_ids & others
        and any(end is None or end > member.joined_at for _, end in s.spans)
    }  # fmt: skip


def _shown_since(s: Shown, member: BlendMember) -> datetime:
    """When this person could first see it in the Blend."""
    return min(max(a, member.joined_at) for a, b in s.spans if b is None or b > member.joined_at)


def _recordings(
    db: Session, blend: Blend, member: BlendMember, user: User, found: Mapping[str, Shown],
    from_blend: Mapping[str, datetime], *, now: datetime,
) -> list[_Row]:  # fmt: skip
    if not found:
        return []
    others = _introducers(db, blend, "tracks") - {member.id}
    sharing = config.Sharing.read(member.sharing)
    ids = {s.track_id for s in found.values() if s.track_id is not None}
    # "first" can only be said by someone whose whole history may be read
    whole = sharing.on("history", "historical") and member.history_from is None
    listens, undated = _listens(db, member, user, ids) if sharing.on("history") else ({}, set())
    favorites = {
        row[0]: row[1] if row[2] else None  # None: an import brought it without saying since when
        for row in db.execute(
            select(Favorite.entity_id, Favorite.created_at, Favorite.date_known).where(
                Favorite.user_id == user.id,
                Favorite.entity_type == "track",
                in_values(Favorite.entity_id, list(ids)),
            )
        )
    }
    liked = {
        row[0]: row[1]
        for row in db.execute(
            select(BlendFeedback.recording_key, BlendFeedback.updated_at).where(
                feedback.counting(blend.id, "reaction", named=True), BlendFeedback.member_id == member.id,
                BlendFeedback.value.in_(("like", "love")),
            )
        )
    }  # fmt: skip
    rows: list[_Row] = []
    for s in found.values():
        assert s.track_id is not None
        own = f"t:{s.track_id}"
        seen_at = _shown_since(s, member)
        listen = listens.get(s.track_id, _Listens())
        first, here = listen.first_at, from_blend.get(own)
        favorite_at = favorites.get(s.track_id)
        known = (
            s.track_id in undated
            or (first is not None and first < seen_at)
            or (s.track_id in favorites and (favorite_at is None or favorite_at < seen_at))
        )
        if known:
            continue
        evidence = {"plays": listen.plays} if sharing.on("history") else {}

        def add(
            kind: str, certainty: str, at: datetime, s: Shown = s, evidence: dict[str, Any] = evidence,
            **more: Any,
        ) -> None:  # fmt: skip
            rows.append(
                _Row(kind, certainty, s.key, s.member_ids & others, day_of(blend, at), s, None, None,
                     {**evidence, **more})
            )  # fmt: skip

        certainty = None
        if whole and here is not None and first is not None and here <= first:
            certainty = "confirmed"
            add("first_play", certainty, here)
        elif whole and first is not None and _recently_shown(s, member, first):
            certainty = "inferred"
            add("later_play", certainty, first,
                days_after=max(0, (day_of(blend, first) - day_of(blend, s.before(first) or seen_at)).days))  # fmt: skip
        like_at = liked.get(s.key) or liked.get(own)
        if like_at is not None:
            certainty = "confirmed"
            add("liked", certainty, like_at)
        if certainty is not None and favorite_at is not None:
            add("personal_favorite", certainty, favorite_at)
    return rows


def _recently_shown(s: Shown, member: BlendMember, at: datetime) -> bool:
    """Whether the Blend had it in the 30 days before ``at`` (and the person was in it)."""
    return any(
        max(a, member.joined_at) <= at and (b is None or (b > member.joined_at and b >= at - WITHIN))
        for a, b in s.spans
    )


def _listens(
    db: Session, member: BlendMember, user: User, ids: set[uuid.UUID]
) -> tuple[dict[uuid.UUID, _Listens], set[uuid.UUID]]:
    """``(per track, tracks with an imported play count)``: this person's counted plays of these tracks (index lookups,
    not their history), within what they let recommendations use of imported listening."""
    sharing = config.Sharing.read(member.sharing)
    e = ListeningEvent
    with jobs.as_person(db, user):
        where = [
            e.user_id == user.id,
            in_values(e.track_id, list(ids)),
            e.counted.is_(True),
            e.started_at >= plays.since(db, member, joined=False),
            *imported_history.conditions(db, user, "recommendations"),
        ]
        if not sharing.on("private_sessions"):
            where.append(private_sessions.exclude())
        rows = db.execute(
            select(e.track_id, func.min(e.started_at), func.count().filter(e.started_at >= member.joined_at))
            .where(*where)
            .group_by(e.track_id)
        ).all()
        listens = {t: _Listens(first, int(n)) for t, first, n in rows if t is not None}
        start = plays.since(db, member, joined=False)
        for row in sealing.recordings(db, user, tracks=ids, imported="recommendations", since=start.date(),
                                      private=sharing.on("private_sessions")):  # fmt: skip
            if row.track_id is None or row.first_at is None:
                continue
            one = listens.setdefault(row.track_id, _Listens())
            one.first_at = min(one.first_at or row.first_at, row.first_at)
            one.plays += row.plays if row.first_at >= member.joined_at else 0
        prefs = imported_history.get(db, user)
        undated: set[uuid.UUID] = set()
        if prefs.includes("recommendations"):
            imported = select(ImportedPlayStatistic.track_id).where(
                ImportedPlayStatistic.user_id == user.id,
                in_values(ImportedPlayStatistic.track_id, list(ids)),
                ImportedPlayStatistic.play_count > 0,
            )
            if prefs.excluded_source_ids:
                imported = imported.where(ImportedPlayStatistic.source_id.notin_(prefs.excluded_source_ids))
            undated = {t for t in db.scalars(imported) if t is not None}
    return listens, undated


def _growth(
    db: Session, blend: Blend, member: BlendMember, from_blend: Counter[str], *, now: datetime
) -> list[_Row]:
    """More of an introducer's main artist or genre than before, when the Blend's plays of it say where it may come
    from."""
    if not from_blend or member.joined_at > now - GROWTH_AFTER:
        return []
    tastes = taste.for_blend(db, blend, purpose="analysis", today=now.date())
    mine = tastes.get(member.id)
    if mine is None or mine.missing:
        return []
    window, before = mine.profile.window("now"), mine.profile.window("year")
    if (window.plays or 0) < MIN_PLAYS_NOW or (before.plays or 0) < MIN_PLAYS_BEFORE:
        return []
    known = {s.track_id: s for s in shown(db, blend).values() if s.track_id is not None}
    catalog = numbers.facts(db, numbers.track_ids(from_blend))
    rows = []
    for dimension, kind, top in (
        ("artists", "artist_growth", MAIN_ARTISTS),
        ("genres", "genre_growth", MAIN_GENRES),
    ):
        introducers = _introducers(db, blend, dimension) - {member.id}
        roots: dict[uuid.UUID, uuid.UUID] = _roots(db) if dimension == "genres" else {}
        grown = _grown(mine, dimension)
        for thing in grown:
            by: set[uuid.UUID] = set()
            played = 0
            for key, n in from_blend.items():
                track = keys.track_id(key)
                if track is None or track not in catalog or track not in known:
                    continue
                has = catalog[track].artists if dimension == "artists" else catalog[track].genres
                if thing in has or any(roots.get(g) == thing for g in has):
                    played += n
                    by |= known[track].member_ids
            main = {i for i in by & introducers if thing in _main(tastes.get(i), dimension, top)}
            if played < MIN_BLEND_PLAYS or not main:
                continue
            old, new = grown[thing]
            rows.append(
                _Row(kind, "inferred", f"{dimension[:-1]}:{thing}", frozenset(main), day_of(blend, now),
                     artist_id=thing if dimension == "artists" else None,
                     genre_id=thing if dimension == "genres" else None,
                     evidence={"before": round(old, 3), "after": round(new, 3), "plays": played})
            )  # fmt: skip
    return rows


def _grown(mine: MemberTaste, dimension: str) -> dict[uuid.UUID, tuple[float, float]]:
    """``{id: (share before, share now)}`` of what this person plays clearly more of than in the year before."""
    before, now = mine.profile.window("year").of(dimension), mine.profile.window("now").of(dimension)
    out = {}
    for raw, share in now.items():
        old = before.get(raw, 0.0)
        if share - old >= GROWN_BY[dimension] and share >= 2 * old:
            try:
                out[uuid.UUID(raw)] = (old, share)
            except ValueError:
                continue
    return out


def _main(other: MemberTaste | None, dimension: str, top: int) -> set[uuid.UUID]:
    """An introducer's main artists or genres."""
    if other is None:
        return set()
    dist = other.profile.blended(dimension)
    best = sorted(dist.items(), key=lambda row: (-row[1], row[0]))[:top]
    return {uuid.UUID(raw) for raw, share in best if share >= MAIN_SHARE[dimension]}


def _roots(db: Session) -> dict[uuid.UUID, uuid.UUID]:
    """Each genre's top-level genre."""
    from sonara.models import Genre

    parents = {g[0]: g[1] for g in db.execute(select(Genre.id, Genre.parent_id))}
    out = {}
    for genre in parents:
        at, steps = genre, 0
        while (parent := parents.get(at)) is not None and steps < 20:
            at, steps = parent, steps + 1
        out[genre] = at
    return out


def _store(db: Session, blend: Blend, member: BlendMember, rows: Iterable[_Row], checked: set[str]) -> None:
    """Bring one person's rows up to date. What was looked at and isn't true anymore goes (an import showed they knew it
    before); a recording that can't be looked at now and earlier growth stay as they were found."""
    kept = {
        (r.kind, r.subject_key): r
        for r in db.scalars(
            select(BlendInfluence).where(
                BlendInfluence.blend_id == blend.id, BlendInfluence.listener_id == member.id
            )
        )
    }
    for row in rows:
        if not row.introducers:
            continue
        now_there = kept.pop((row.kind, row.subject_key), None)
        s = row.shown
        target = now_there or BlendInfluence(
            blend_id=blend.id, listener_id=member.id, kind=row.kind, subject_key=row.subject_key,
            recording_key=s.key if s else None, track_id=s.track_id if s else None,
            external_recording_id=s.external_recording_id if s else None, title=s.title if s else None,
            artist=s.artist if s else None, album=s.album if s else None,
            duration_ms=s.duration_ms if s else None, artist_id=row.artist_id, genre_id=row.genre_id,
            occurred_on=row.day,
        )  # fmt: skip
        target.certainty, target.evidence = row.certainty, row.evidence
        target.introducer_ids = sorted(row.introducers, key=str)
        if s is not None:
            target.occurred_on = row.day  # (growth keeps the day it was first noticed)
        db.add(target)
    for (_, subject), old in kept.items():
        if subject in checked:
            db.delete(old)
    db.flush()


# --- when ------------------------------------------------------------------------------------------------------------


@tick.step("influence.due", every=timedelta(hours=1), order=310)
def _due(db: Session, now: datetime) -> int:
    """Look again once a day at Blends with a playlist and at least two people."""
    lately = (
        select(BlendJob.id)
        .where(BlendJob.blend_id == Blend.id, BlendJob.kind == "influence",
               BlendJob.created_at > now - timedelta(hours=22))
        .exists()
    )  # fmt: skip
    blends = db.scalars(
        select(Blend)
        .where(Blend.status.in_(("active", "paused")), Blend.current_snapshot_id.is_not(None), ~lately,
               numbers.several())
        .order_by(Blend.id)
        .limit(tick.PER_STEP)
        .with_for_update(skip_locked=True)
    ).all()  # fmt: skip
    return sum(start(db, blend, priority=-20)[1] for blend in blends)


# --- reading it -------------------------------------------------------------------------------------------------------


def _readable(db: Session, blend: Blend, people: People) -> list[ColumnElement[bool]]:
    """SQL: the rows everyone in them still allows, one condition per kind (all of them joined with or)."""
    out: list[ColumnElement[bool]] = []
    for kind, switches in KINDS.items():
        listeners = [m.id for m in taste.allowing(db, blend, "statistics", *switches)]
        if people.guarded:  # leaving out the one name would give it away
            named = {p.member_id for p in people.named(listeners)}
            listeners = [i for i in listeners if i in named]
        introducers = list(_introducers(db, blend, INTRODUCER[kind]))
        if listeners and introducers:
            out.append(
                and_(
                    BlendInfluence.kind == kind,
                    BlendInfluence.listener_id.in_(listeners),
                    BlendInfluence.introducer_ids.overlap(introducers),
                )
            )
    return out


def listing(
    db: Session, blend: Blend, viewer: User, certainty: str, *, people: People | None = None, limit: int = 50,
    after: Cursor | None = None,
) -> tuple[list[dict[str, Any]], int, Cursor | None]:  # fmt: skip
    """``(items, hidden, next)``: the latest rows of one certainty this viewer may see."""
    people = people or naming.people(db, blend, viewer)
    readable = _readable(db, blend, people)
    if not readable:
        return [], 0, None
    query = (
        select(BlendInfluence)
        .where(BlendInfluence.blend_id == blend.id, BlendInfluence.certainty == certainty, or_(*readable))
        .order_by(BlendInfluence.occurred_on.desc(), BlendInfluence.id.desc())
        .limit(limit + 1)
    )
    if after is not None:
        query = query.where(tuple_(BlendInfluence.occurred_on, BlendInfluence.id) < after)
    rows = list(db.scalars(query))
    more = len(rows) > limit
    rows = rows[:limit]
    out, hidden = _told(db, blend, viewer, people, rows)
    return out, hidden, (rows[-1].occurred_on, rows[-1].id) if more else None


def _told(
    db: Session, blend: Blend, viewer: User, people: People, rows: list[BlendInfluence]
) -> tuple[list[dict[str, Any]], int]:
    of_recordings = [r for r in rows if r.recording_key is not None]
    entries = [
        items.EntryRow(str(r.recording_key), r.title, r.artist, r.album, r.duration_ms, data={"row": r.id})
        for r in of_recordings
    ]
    resolved = items.resolve(db, viewer, blend, entries, people=people)
    recordings = {item.data["row"]: item for item in resolved.items}
    artists = numbers.artist_cards(db, viewer, {r.artist_id for r in rows if r.artist_id is not None})
    genres = numbers.genre_names(db, {r.genre_id for r in rows if r.genre_id is not None})
    named = {switch: _introducers(db, blend, switch) for switch in set(INTRODUCER.values())}
    out: list[dict[str, Any]] = []
    hidden = 0
    for r in rows:
        subject: dict[str, Any] | None = None
        what = ""
        if r.id in recordings:
            item = recordings[r.id]
            subject = {"type": "recording", "recording": item.out()}
        elif r.artist_id is not None and r.artist_id in artists:
            card = artists[r.artist_id]
            picture = uuid.UUID(card["artwork_id"]) if card["artwork_id"] else None
            what = card["name"]
            subject = {"type": "artist", "artist": {"id": card["id"], "name": what,
                                                    "artwork_url": artwork_url(picture)}}  # fmt: skip
        elif r.genre_id is not None and r.genre_id in genres:
            what = genres[r.genre_id]
            subject = {"type": "genre", "genre": {"id": str(r.genre_id), "name": what}}
        if subject is None:
            hidden += 1
            continue
        by = people.named(i for i in r.introducer_ids if i in named[INTRODUCER[r.kind]])
        out.append({
            "id": str(r.id), "kind": r.kind, "certainty": r.certainty, "day": r.occurred_on.isoformat(),
            "listener": naming.attribution(people, r.listener_id),
            "introducers": [naming.attribution(people, p.member_id) for p in by],
            "subject": subject, "evidence": _evidence(people, r),
            "text": _sentence(r, people.present[r.listener_id], by, what),
        })  # fmt: skip
    return out, hidden


def _evidence(people: People, row: BlendInfluence) -> dict[str, Any]:
    """The numbers behind a row. How often someone has played it is listening: only while they share ``history``."""
    out = dict(row.evidence or {})
    if "history" not in people.present[row.listener_id].sharing:
        out.pop("plays", None)
    return out


def _sentence(row: BlendInfluence, listener: Person, by: list[Person], what: str) -> str:
    """One sentence about it. Inferred ones say "may have"."""
    you = listener.you
    who = "you" if you else listener.name or naming.A_PARTICIPANT
    someone = who[0].upper() + who[1:]
    their = "your" if you else "their"
    sources = join_names(["you" if p.you else str(p.name) for p in by])
    if row.kind == "first_play":
        return f"{someone} first played this from the Blend. It came from {sources}."
    if row.kind == "liked":
        return f"{someone} liked this in the Blend. It came from {sources}."
    if row.kind == "personal_favorite":
        found = "found this in the Blend" if row.certainty == "confirmed" else "may have found this"
        return f"{someone} {found} through {sources}. Now it's one of {their} favorites."
    if row.kind == "later_play":
        return f"{someone} may have found this through {sources}: the Blend had it shortly before {their} first play."
    return (
        f"{someone} may have got into {what} through {sources}: "
        f"it's a bigger part of what {'you play' if you else 'they play'} than before."
    )


def about_listener(db: Session, blend: Blend, member_id: uuid.UUID, people: People) -> list[BlendInfluence]:
    """The rows about what this person found that the Blend shows (their own export: ``people`` is for them), oldest
    first."""
    readable = _readable(db, blend, people)
    if not readable:
        return []
    return list(
        db.scalars(
            select(BlendInfluence)
            .where(
                BlendInfluence.blend_id == blend.id, BlendInfluence.listener_id == member_id, or_(*readable)
            )
            .order_by(BlendInfluence.occurred_on, BlendInfluence.id)
        )
    )


def found_through(
    db: Session, blend: Blend, viewer: User, people: People, *, start: date | None = None, end: date | None = None
) -> dict[uuid.UUID, dict[str, int]]:  # fmt: skip
    """``{member id: {"confirmed", "inferred"}}``: how much the others found through each person (who must allow
    ``statistics`` too) between two days, counting only what this viewer may see."""
    readable = _readable(db, blend, people)
    if not readable:
        return {}
    query = select(
        BlendInfluence.kind, BlendInfluence.certainty, BlendInfluence.subject_key, BlendInfluence.track_id,
        BlendInfluence.introducer_ids, BlendInfluence.listener_id,
    ).where(BlendInfluence.blend_id == blend.id, or_(*readable))  # fmt: skip
    if start is not None:
        query = query.where(BlendInfluence.occurred_on >= start)
    if end is not None:
        query = query.where(BlendInfluence.occurred_on <= end)
    rows = db.execute(query).all()
    visible = numbers.visible_tracks(db, viewer, {r.track_id for r in rows if r.track_id is not None})
    counts = {m.id for m in taste.allowing(db, blend, "statistics")}
    named = {switch: _introducers(db, blend, switch) & counts for switch in set(INTRODUCER.values())}
    found: dict[uuid.UUID, dict[str, set[tuple[uuid.UUID, str]]]] = defaultdict(lambda: defaultdict(set))
    for r in rows:
        if r.track_id is not None and r.track_id not in visible:
            continue
        for introducer in set(r.introducer_ids) & named[INTRODUCER[r.kind]]:
            found[introducer][r.certainty].add((r.listener_id, r.subject_key))
    return {
        i: {
            "confirmed": len(kinds["confirmed"]),
            "inferred": len(kinds["inferred"] - kinds["confirmed"]),
        }
        for i, kinds in found.items()
    }


def contributions(db: Session, blend: Blend, viewer: User, *, people: People | None = None) -> dict[str, Any]:
    """``{people, others}``: :func:`found_through` for the API."""
    people = people or naming.people(db, blend, viewer)
    rows, others = numbers.by_person(people, found_through(db, blend, viewer, people))
    return {"people": rows, "others": others}


def successes(
    db: Session, blend: Blend, viewer: User, *, people: People | None = None, limit: int = 10
) -> dict[str, Any]:
    """``{items, hidden}``: the recordings people found through each other that went down best: liked in the Blend or made a
    favorite, or at least played again. Each with ``liked`` and ``listeners`` (how many people) and their ``plays``."""
    people = people or naming.people(db, blend, viewer)
    readable = _readable(db, blend, people)
    if not readable:
        return {"items": [], "hidden": 0}
    rows = db.scalars(
        select(BlendInfluence).where(
            BlendInfluence.blend_id == blend.id, BlendInfluence.recording_key.is_not(None), or_(*readable)
        )
    ).all()
    by_key: dict[str, list[BlendInfluence]] = defaultdict(list)
    for r in rows:
        by_key[r.subject_key].append(r)
    ranked = []
    for key, found in by_key.items():
        liked = {r.listener_id for r in found if r.kind in ("liked", "personal_favorite")}
        plays_of = {r.listener_id: int(_evidence(people, r).get("plays") or 0) for r in found}
        total = sum(plays_of.values())
        if liked or any(n >= 2 for n in plays_of.values()):
            ranked.append((-len(liked), -len(plays_of), -total, key))
    ranked.sort()
    entries = []
    for liked_n, listeners, total, key in ranked[:limit]:
        first = by_key[key][0]
        entries.append(
            items.EntryRow(key, first.title, first.artist, first.album, first.duration_ms,
                           data={"liked": -liked_n, "listeners": -listeners, "plays": -total})
        )  # fmt: skip
    resolved = items.resolve(db, viewer, blend, entries, people=people)
    return {"items": [{**i.out(), **i.data} for i in resolved.items], "hidden": resolved.hidden}


def found_by(db: Session, blend: Blend, start: date, end: date) -> list[BlendInfluence]:
    """What people found in the Blend between these days: their first plays of something that came from somebody else, and
    the likes of such things whenever they were given. Only rows everyone in them allows now; for numbers about the group
    (``group_statistics``), so nobody is named and no row may be shown."""
    listeners = [m.id for m in taste.allowing(db, blend, "statistics", *KINDS["first_play"])]
    introducers = list(_introducers(db, blend, INTRODUCER["first_play"]))
    if not listeners or not introducers:
        return []
    r = BlendInfluence
    rows = db.scalars(select(r).where(r.blend_id == blend.id, r.listener_id.in_(listeners),
                                      r.introducer_ids.overlap(introducers), r.certainty == "confirmed",
                                      r.kind.in_(("first_play", "liked", "personal_favorite"))))  # fmt: skip
    return [row for row in rows if row.kind != "first_play" or start <= row.occurred_on <= end]


def forget_listener(db: Session, blend_id: uuid.UUID, member_id: uuid.UUID, *kinds: str) -> None:
    """Delete what is stored about a listener (``kinds``: only these)."""
    where = [BlendInfluence.blend_id == blend_id, BlendInfluence.listener_id == member_id]
    if kinds:
        where.append(BlendInfluence.kind.in_(kinds))
    db.execute(delete(BlendInfluence).where(*where))
