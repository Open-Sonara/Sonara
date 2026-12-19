"""What became of what Sonara recommended (spec §58.15), worked out from plays, likes, hides, playlists and the library
when somebody asks, so a deleted play takes its part of every number along and a late one still counts.

One **offer** is one recording in the lists of one algorithm within a month. What counts for it:

* **shown**: one of those lists was on the person's screen. Radio and autoplay have no list: not known there.
* **chosen** (``selected``): a play in Sonara was started from that list, or, for music that isn't in the library, it was put
  on the wishlist. **played**, **completed**, **skipped**: what those plays were (``timemachine/counting.py``). A skip is a skip:
  it never counts as a dislike. Music that came into the library counts as played from any play after that.
* **first listen**: that was the recording's first known play of all. **repeated**: it was played again on a later day, from
  anywhere.
* **liked**, **added** (to a playlist): after it had been on the screen or was chosen. **hidden**: "not for me", "not interested"
  or a dislike the person gave, after it was recommended. **acquired**: it came into the library afterwards.

All of it up to :data:`WINDOW` after the last time it was in such a list. Each play belongs to one offer: the latest one
before it. Imported plays never count: they weren't started here. Offers of tracks the person may not see are left out.
"""

from __future__ import annotations

import uuid
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    DiscoveryFeedback,
    ExternalRecording,
    PreferenceChange,
    RecommendationOffer,
    SmartPlaylist,
    Track,
    WishlistItem,
)
from sonara.models.recommendation_offers import OFFER_OUTCOMES
from sonara.services.insights.discovery import algorithms
from sonara.services.timemachine import counting, history, keys
from sonara.services.timemachine.history import HistoryScope

__all__ = ["FLAGS", "WINDOW", "Found", "Outcome", "read", "window_of"]

WINDOW = timedelta(days=30)
EARLY = timedelta(minutes=5)  # a player's clock may be a little behind the server's
FLAGS = OFFER_OUTCOMES[2:]  # selected … acquired
_COLUMNS = (
    "recording_key",
    "surface",
    "algorithm",
    "algorithm_version",
    "providers",
    "month",
    "first_at",
    "last_at",
    "shown_at",
)
NEGATIVE = ("dislike", "not_interested", "hide")


@dataclass(slots=True)
class Outcome:
    """One offer and what became of it. ``shown`` None: not known."""

    key: str
    surface: str
    algorithm: str
    version: int
    providers: tuple[str, ...]
    month: date
    first_day: date
    last_day: date
    first_at: datetime
    last_at: datetime
    shown_at: datetime | None
    track_id: uuid.UUID | None = None  # the library track it is now
    title: str | None = None  # of a recording that isn't in the library
    artist: str | None = None
    shown: bool | None = False
    selected: bool = False
    played: bool = False
    completed: bool = False
    skipped: bool = False
    first_listens: bool = False
    repeated: bool = False
    liked: bool = False
    hidden: bool = False
    added: bool = False
    acquired: bool = False


@dataclass(slots=True)
class Found:
    offers: list[Outcome] = field(default_factory=list)
    hidden: int = 0  # offers of music the person may not see


@dataclass(slots=True)
class _Play:
    at: datetime
    day: date
    kind: str | None
    algorithm: str | None
    play: bool
    done: bool
    skip: bool


_PLAYS = text(f"""
SELECT le.track_id, le.started_at, {counting.LOCAL_DAY_SQL} AS day, le.source_kind, le.source_ref,
  {counting.PLAY_SQL} AS play, {counting.COMPLETED_SQL} AS done, {counting.SKIP_SQL} AS skip
FROM listening_events le
WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi AND le.origin IS NULL
  AND le.track_id IS NOT NULL
  AND (le.track_id = ANY(CAST(:tracks AS uuid[])) OR le.source_kind = 'related')
ORDER BY le.started_at, le.id
""")  # noqa: S608 - fixed SQL, values are bound


def window_of(first: date, last: date, tz: str) -> tuple[datetime, datetime]:
    """The instants ``[lo, hi)`` of these local days."""
    zone = ZoneInfo(tz)
    return (datetime.combine(first, time.min, tzinfo=zone).astimezone(UTC),
            datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC))  # fmt: skip


def read(
    db: Session, sc: HistoryScope, first: date, last: date, *, offers: Sequence[RecommendationOffer] | None = None,
    tracks: Collection[uuid.UUID] | None = None,
) -> Found:  # fmt: skip
    """What was in a list between these local days, and what became of it from ``first`` on. ``offers``: exactly these
    (the clean-up reads old ones), whatever happened to them. ``tracks``: nothing but the offers of these library tracks
    (a play only ever belongs to an offer of its own recording). Call it inside ``scope.as_person``."""
    lo, hi = window_of(first, last, sc.tz)
    model = RecommendationOffer
    if offers is None:
        # those of the next month too: a play belongs to the latest offer before it
        # (their columns only: objects of the ORM take three times as long, and there can be tens of thousands)
        stmt = select(*(getattr(model, name) for name in _COLUMNS)).where(
            model.user_id == sc.user_id, model.last_at >= lo, model.first_at < hi + WINDOW + EARLY)  # fmt: skip
        if tracks is not None:  # (a recording from outside can have become one of them)
            stmt = stmt.where(or_(in_values(model.recording_key, [f"t:{t}" for t in tracks]),
                                  model.recording_key.startswith("x:")))  # fmt: skip
        rows: Sequence[Any] = db.execute(stmt).all()
        since: datetime | None = lo
    else:
        rows, since = offers, None
    if not rows:
        return Found()
    zone = ZoneInfo(sc.tz)
    # (a list is offered whole and a recording in many lists: what is worked out for one is the same for the next)
    day = cache(lambda at: at.astimezone(zone).date())
    track_of = cache(keys.track_id)
    made = [
        Outcome(
            r.recording_key, r.surface, r.algorithm, r.algorithm_version, tuple(r.providers), r.month,
            day(r.first_at), day(r.last_at), r.first_at, r.last_at, r.shown_at, track_of(r.recording_key),
        )
        for r in rows
    ]  # fmt: skip
    _outside(db, made)
    if tracks is not None:
        made = [o for o in made if o.track_id in tracks]
    kept, hidden = _visible(db, sc, made)
    _arrived(db, kept, since)
    _plays(db, sc, kept, since)
    _said(db, sc, kept, since)
    for o in kept:
        if o.surface in algorithms.NO_LIST:
            o.shown = None
        else:  # what was chosen from a list was on the screen, also when nothing said so
            o.shown = (o.selected and not o.acquired) or (o.shown_at is not None and o.shown_at < hi)
    if offers is None:
        inside = [o for o in kept if o.first_at < hi]
        # how many are hidden is said of the same days
        return Found(inside, sum(1 for o in hidden if o.first_at < hi))
    return Found(kept, len(hidden))


def _outside(db: Session, made: list[Outcome]) -> None:
    """Recordings from outside: their names, and the library track they have become."""
    named = {key: i for key in {o.key for o in made} if (i := keys.external_id(key)) is not None}
    if not named:
        return
    found = {r.id: r for r in db.execute(select(
        ExternalRecording.id, ExternalRecording.title, ExternalRecording.artists, ExternalRecording.local_track_id,
    ).where(in_values(ExternalRecording.id, list(named.values()))))}  # fmt: skip
    for o in made:
        outside = named.get(o.key)
        row = found.get(outside) if outside is not None else None
        if row is not None:
            o.title, o.artist, o.track_id = (
                row.title,
                ", ".join(row.artists or []) or None,
                row.local_track_id,
            )


def _visible(db: Session, sc: HistoryScope, made: list[Outcome]) -> tuple[list[Outcome], list[Outcome]]:
    if not sc.restrictions.active:
        return made, []
    seen = history.visible_tracks(db, sc, list({o.track_id for o in made if o.track_id is not None}))
    kept = [o for o in made if o.track_id is None or o.track_id in seen]
    return kept, [o for o in made if not (o.track_id is None or o.track_id in seen)]


def _radar_lists(db: Session, user_id: uuid.UUID) -> set[str]:
    """Release Radar is a playlist too: plays from its playlist page are plays from Radar."""
    from sonara.models import Playlist

    return {str(i) for i in db.scalars(select(SmartPlaylist.playlist_id).join(
        Playlist, Playlist.id == SmartPlaylist.playlist_id).where(
            Playlist.owner_id == user_id, SmartPlaylist.generator == "release_radar"))}  # fmt: skip


def _plays(db: Session, sc: HistoryScope, offers: list[Outcome], since: datetime | None) -> None:
    if not offers:
        return
    by_track: dict[uuid.UUID, list[Outcome]] = defaultdict(list)
    for o in offers:
        if o.track_id is not None:
            by_track[o.track_id].append(o)
    lo = max(min(o.first_at for o in offers) - EARLY, since or datetime.min.replace(tzinfo=UTC))
    hi = max(o.last_at for o in offers) + 2 * WINDOW + timedelta(days=1)  # and whether it was played again
    radar = _radar_lists(db, sc.user_id) if any(o.surface == "watch" for o in offers) else set()
    plays: dict[uuid.UUID, list[_Play]] = defaultdict(list)
    algorithm_of = cache(algorithms.algorithm_of)
    for track_id, at, day, kind, ref, play, done, skip in db.execute(
        _PLAYS, {"user_id": sc.user_id, "tz": sc.tz, "lo": lo, "hi": hi, "tracks": list(by_track)}
    ).all():
        if kind == "playlist" and ref in radar:
            kind, ref = "watch", "radar"
        plays[track_id].append(_Play(at, day, kind, algorithm_of(kind, ref), play, done, skip))
    started: dict[int, list[tuple[uuid.UUID, _Play]]] = defaultdict(list)
    _by_list(by_track, plays, started)
    _by_artist(db, offers, plays, started)
    first_days: dict[str, date] = {}
    chosen = [o for o in offers if started.get(id(o))]
    if chosen:
        wanted = {f"t:{t}" for o in chosen for t, p in started[id(o)] if p.play}
        # (one played before all of these can't have been listened to for the first time in them)
        first_days = history.first_days(db, sc, sorted(wanted), since=(lo - timedelta(days=1)).date())
    for o in chosen:
        _judge(o, started[id(o)], plays, first_days)


def _by_list(by_track: dict[uuid.UUID, list[Outcome]], plays: dict[uuid.UUID, list[_Play]],
             started: dict[int, list[tuple[uuid.UUID, _Play]]]) -> None:  # fmt: skip
    """The plays started from a list, each with the latest offer before it."""
    for track_id, offered in by_track.items():
        groups: dict[str, list[Outcome]] = defaultdict(list)
        for o in offered:
            groups[o.algorithm].append(o)
        for algorithm, same in groups.items():
            same.sort(key=lambda o: o.first_at)
            begins = [o.first_at - EARLY for o in same]
            for play in plays.get(track_id, ()):
                at = bisect_right(begins, play.at) - 1
                if at < 0 or play.at > same[at].last_at + WINDOW:
                    continue
                o = same[at]
                # music that arrived because of it can't have been played from the list: from anywhere then
                if o.acquired or (play.algorithm == algorithm and play.kind == o.surface):
                    started[id(o)].append((track_id, play))


def _by_artist(db: Session, offers: list[Outcome], plays: dict[uuid.UUID, list[_Play]],
               started: dict[int, list[tuple[uuid.UUID, _Play]]]) -> None:  # fmt: skip
    """Artists that were recommended: plays of their music from the page the recommendation led to."""
    artists: dict[str, list[Outcome]] = defaultdict(list)
    for o in offers:
        if o.key.startswith("a:"):
            artists[o.key[2:]].append(o)
    related = [t for t, found in plays.items() if any(p.algorithm == "related_artists" for p in found)]
    if not artists or not related:
        return
    for track_id, artist_id in history.credited(db, related):
        same = sorted(artists.get(str(artist_id), ()), key=lambda o: o.first_at)
        begins = [o.first_at - EARLY for o in same]
        for play in plays[track_id]:
            at = bisect_right(begins, play.at) - 1
            if play.algorithm == "related_artists" and at >= 0 and play.at <= same[at].last_at + WINDOW:
                started[id(same[at])].append((track_id, play))


def _judge(o: Outcome, started: list[tuple[uuid.UUID, _Play]], plays: dict[uuid.UUID, list[_Play]],
           first_days: dict[str, date]) -> None:  # fmt: skip
    heard = [(t, p) for t, p in started if p.play]
    o.selected = not o.acquired
    o.played = bool(heard)
    o.completed = any(p.done for _, p in heard)
    o.skipped = not heard and any(p.skip for _, p in started)
    for track_id, play in heard:
        of_day = first_days.get(f"t:{track_id}")
        earlier = any(p.play and p.at < play.at and p.day == play.day for p in plays[track_id])
        if of_day == play.day and not earlier:
            o.first_listens = True
        if any(p.play and play.day < p.day <= play.day + WINDOW for p in plays[track_id]):
            o.repeated = True


def _said(db: Session, sc: HistoryScope, offers: list[Outcome], since: datetime | None) -> None:
    """Likes, playlists, hides and what was said in Discover."""
    if not offers:
        return
    entities: set[uuid.UUID] = {o.track_id for o in offers if o.track_id is not None}
    entities |= {uuid.UUID(o.key[2:]) for o in offers if o.key.startswith("a:")}
    by_entity: dict[uuid.UUID, list[tuple[datetime, str]]] = defaultdict(list)
    lo = max(min(o.first_at for o in offers), since or datetime.min.replace(tzinfo=UTC))
    hi = max(o.last_at for o in offers) + WINDOW
    change = PreferenceChange
    for entity, kind, at in db.execute(select(change.entity_id, change.kind, change.occurred_at).where(
        change.user_id == sc.user_id, change.kind.in_(("liked", "hidden", "playlist_added")), change.date_known,
        change.entity_type.in_(("track", "artist")), change.occurred_at >= lo, change.occurred_at <= hi,
        in_values(change.entity_id, list(entities)))):  # fmt: skip
        by_entity[entity].append((at, kind))
    outside = {i for o in offers if (i := keys.external_id(o.key)) is not None}
    if outside:
        for subject, action, at in db.execute(select(
            DiscoveryFeedback.subject_key, DiscoveryFeedback.action, DiscoveryFeedback.created_at).where(
                DiscoveryFeedback.user_id == sc.user_id, DiscoveryFeedback.subject == "recording",
                DiscoveryFeedback.created_at >= lo, DiscoveryFeedback.created_at <= hi)):  # fmt: skip
            found = _uuid(subject)
            if found is not None and found in outside:
                by_entity[found].append(
                    (at, "hidden" if action in NEGATIVE else "liked" if action == "like" else "")
                )
        for recording_id, at in db.execute(select(WishlistItem.recording_id, WishlistItem.created_at).where(
            WishlistItem.user_id == sc.user_id, WishlistItem.origin == "discovery", WishlistItem.created_at >= lo,
            WishlistItem.created_at <= hi, in_values(WishlistItem.recording_id, list(outside)))):  # fmt: skip
            if recording_id is not None:
                by_entity[recording_id].append((at, "wished"))
    for o in offers:
        ids = [i for i in (o.track_id, keys.external_id(o.key)) if i is not None]
        if o.key.startswith("a:"):
            ids.append(uuid.UUID(o.key[2:]))
        if not any(i in by_entity for i in ids):
            continue
        said = [
            (at, kind)
            for i in ids
            for at, kind in by_entity.get(i, ())
            if o.first_at <= at <= o.last_at + WINDOW
        ]
        o.hidden = any(kind == "hidden" for _, kind in said)
        if any(kind == "wished" for _, kind in said):
            o.selected = True
        # what they like without having seen or chosen it here says nothing about the recommendation
        seen = o.shown_at if o.shown_at is not None else (o.first_at if o.selected or o.played else None)
        if seen is not None:
            o.liked = any(kind == "liked" and at >= seen for at, kind in said)
            o.added = any(kind == "playlist_added" and at >= seen for at, kind in said)


def _arrived(db: Session, offers: Iterable[Outcome], since: datetime | None) -> None:
    """Music that wasn't in the library when it was recommended, and is now."""
    waiting = [o for o in offers if o.key.startswith("x:") and o.track_id is not None]
    if not waiting:
        return
    table: Any = Track.__table__
    added: dict[uuid.UUID, datetime] = dict(db.execute(select(table.c.id, table.c.added_at).where(
        in_values(table.c.id, list({o.track_id for o in waiting})))).all())  # fmt: skip
    for o in waiting:
        at = added.get(o.track_id) if o.track_id is not None else None
        o.acquired = at is not None and max(o.first_at, since or o.first_at) <= at <= o.last_at + WINDOW


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None
