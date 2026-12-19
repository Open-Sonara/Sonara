"""The first known plays of a person in a period: of recordings, of their artists and of their albums, with what each was
started from (spec §58.14).

"First" is among everything that is known, imported plays included, so importing an older history moves discoveries to
where they belong. What a play was started from is only known for plays in Sonara's apps since 1.15: ``source`` is None for
all others, never guessed. An artist, or an album, is discovered with the first play of any of its recordings.

**New music** was released within the 12 months before the first play (or after it); everything else that is new was only
new to this person. Where the release date leaves both open (only a year is known), it isn't known (None).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import PreferenceChange, Track
from sonara.services import statistics
from sonara.services.analytics.catalog import FullCatalog, TrackFacts
from sonara.services.timemachine import counting, history
from sonara.services.timemachine.history import HistoryScope, RecordingRow

__all__ = ["AGAIN", "First", "Firsts", "artists_before", "days", "is_new_music", "name", "read"]

AGAIN = timedelta(days=30)  # how long after the first play another one, or a like, still belongs to it
YEAR = timedelta(days=365)
NOWHERE: tuple[str | None, str | None, bool] = (None, None, False)  # not known; imported plays don't say

_SOURCES = text(f"""
SELECT DISTINCT ON (le.track_id) le.track_id, le.source_kind, le.source_ref, le.origin IS NULL AS native
FROM unnest(CAST(:tracks AS uuid[]), CAST(:starts AS timestamptz[])) AS f(track_id, at)
JOIN listening_events le ON le.user_id = :user_id AND le.track_id = f.track_id AND le.started_at = f.at
WHERE {counting.PLAY_SQL}{{sources}}
ORDER BY le.track_id, le.origin NULLS FIRST, le.id
""")  # noqa: S608 - fixed SQL, values are bound (``sources``: the fragment of the person's imported-history choice)
# Of plays that aren't kept one by one (``timemachine/sealing.py``) only whether it was in Sonara is known
_SUMMARIZED = text("""
SELECT f.track_id, bool_or(m.source_key = 'native') AS native
FROM unnest(CAST(:tracks AS uuid[]), CAST(:starts AS timestamptz[])) AS f(track_id, at)
JOIN timemachine_months m ON m.user_id = :user_id AND m.track_id = f.track_id AND m.first_at = f.at AND m.sealed
WHERE m.plays > 0{sources} GROUP BY f.track_id
""")


@dataclass(slots=True)
class First:
    """One discovery. ``what``: ``track``, ``artist`` or ``album``; ``id``: a recording key, or the artist's or album's id.
    ``track_id``: the library track of that first play. ``native``: it happened in Sonara. ``new_music``: see the module."""

    what: str
    id: str
    track_id: uuid.UUID | None
    at: datetime
    day: date
    source: str | None = None
    source_ref: str | None = None
    native: bool = False
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    new_music: bool | None = None
    again: bool = False  # played on a later day within AGAIN
    liked: bool = False  # liked within AGAIN


@dataclass(slots=True)
class Firsts:
    found: list[First]
    plays: int = 0  # all plays of the period
    recordings: int = 0  # different recordings played in it
    hidden: int = 0


def is_new_music(facts: TrackFacts | None, first_play: date) -> bool | None:
    """Whether it came out within the 12 months before ``first_play``. None: the release date doesn't say."""
    if facts is None:
        return None
    earliest, latest = facts.released_from(), facts.released_by()
    if earliest is None or latest is None:
        return None
    since = first_play - YEAR
    if earliest >= since:
        return True
    return False if latest < since else None


def read(db: Session, sc: HistoryScope, first: date, last: date, *, entities: Sequence[str] = ("track", "artist", "album"),
         catalog: FullCatalog | None = None) -> Firsts:  # fmt: skip
    """What was played for the first time between these local days. ``catalog``: look the release dates up with it
    (None: ``new_music`` stays unknown). Call it inside ``scope.as_person``."""
    rows = history.recordings(db, sc, first, last, brief=True)
    split = history.visible_rows(db, sc, rows)
    out = Firsts([], sum(r.plays for r in rows), len(rows), split.hidden)
    shown = [
        r for r in rows if r.track_id is None or r.track_id in split.tracks or not sc.restrictions.active
    ]
    bounds = history.first_last(db, sc)
    if not shown or bounds is None:
        return out
    earlier = history.played_before(db, sc, [r.key for r in shown], first) if bounds[0] < first else set()
    new = [r for r in shown if r.key not in earlier and r.first_at is not None]
    found = _told(db, sc, new, last)
    if catalog is not None:
        facts = catalog.base.releases([f.track_id for f in found if f.track_id is not None])
        for f in found:
            f.new_music = is_new_music(facts.get(f.track_id), f.day) if f.track_id is not None else None
    if "track" in entities:
        out.found += found
    # Of the artists and albums of what is new, those with anything older aren't
    of_new = [f for f in found if f.track_id in split.tracks]
    new_tracks = [f.track_id for f in of_new if f.track_id is not None]
    if "artist" in entities:
        pairs = history.credited(db, new_tracks)
        out.found += _of(of_new, pairs, artists_before(db, sc, {a for _, a in pairs}, first), "artist")
    if "album" in entities:
        pairs = _albums(db, Track.__table__.c.id, new_tracks)
        others = _albums(db, Track.__table__.c.album_id, {a for _, a in pairs})
        out.found += _of(of_new, pairs, _before(db, sc, others, first), "album")
    return out


def days(db: Session, sc: HistoryScope, played: Iterable[str], first: date, last: date) -> dict[str, date]:
    """Which of these recordings (keys), all played between these days, were played then for the first time, and on which
    day: the tracks of :func:`read` without what it says of each."""
    found = history.first_days(db, sc, list(played), since=first)
    return {key: day for key, day in found.items() if first <= day <= min(last, sc.today)}


def artists_before(
    db: Session, sc: HistoryScope, artists: Collection[uuid.UUID], first: date
) -> set[uuid.UUID]:
    """Those of these artists with a play before ``first``, of any of their recordings."""
    return _before(db, sc, statistics.tracks_of_artists(db, artists), first)


def _before(
    db: Session, sc: HistoryScope, pairs: Iterable[tuple[uuid.UUID, uuid.UUID]], first: date
) -> set[uuid.UUID]:
    """The artists or albums of ``(track, artist or album)`` with a track that was played before ``first``."""
    pairs = list(pairs)
    of = {f"t:{track_id}": track_id for track_id, _ in pairs}
    heard = {of[key] for key in history.played_before(db, sc, list(of), first)}
    return {entity for track_id, entity in pairs if track_id in heard}


def name(db: Session, sc: HistoryScope, found: Sequence[First], first: date, last: date) -> None:
    """Give these discoveries the title, artist and album they were played with (``read`` leaves them empty)."""
    named = (
        {r.key: r for r in history.recordings(db, sc, first, last, keys=[f.id for f in found])}
        if found
        else {}
    )
    for f in found:
        if (row := named.get(f.id)) is not None:
            f.title, f.artist, f.album = row.title, row.artist, row.album


def _told(db: Session, sc: HistoryScope, rows: list[RecordingRow], last: date) -> list[First]:
    """Each first play with its day, what it was started from, and whether another play on a later day or a like
    followed within a month."""
    if not rows:
        return []
    begin = min(r.first_at for r in rows if r.first_at is not None)
    margin = timedelta(days=1)  # the local day can be another one than the moment's in UTC
    near = {r.key: (r.first_at.date() - margin, r.first_at.date() + margin + AGAIN) for r in rows if r.first_at is not None}  # fmt: skip
    played_on = history.unique_days(db, sc, begin.date() - margin, min(last + AGAIN, sc.today),
                                    keys=[r.key for r in rows], near=near)  # fmt: skip
    said = _sources(db, sc, rows)
    likes: dict[uuid.UUID, list[datetime]] = defaultdict(list)
    c = PreferenceChange
    tracks = [r.track_id for r in rows if r.track_id is not None]
    for track_id, at in db.execute(select(c.entity_id, c.occurred_at).where(
        c.user_id == sc.user_id, c.kind == "liked", c.entity_type == "track", c.date_known, c.occurred_at >= begin,
        in_values(c.entity_id, tracks))):  # fmt: skip
        likes[track_id].append(at)
    out = []
    for r in rows:
        played = history.days_in([played_on[r.key]]) if r.key in played_on else []
        if r.first_at is None or not played:
            continue
        kind, ref, native = said.get(r.track_id, NOWHERE) if r.track_id is not None else NOWHERE
        out.append(First(
            "track", r.key, r.track_id, r.first_at, played[0], kind, ref, native, r.title, r.artist, r.album,
            again=any(played[0] < d <= played[0] + AGAIN for d in played[1:]),
            liked=r.track_id is not None and any(r.first_at <= at <= r.first_at + AGAIN for at in likes.get(r.track_id, ())),
        ))  # fmt: skip
    return out


def _sources(
    db: Session, sc: HistoryScope, rows: Iterable[RecordingRow]
) -> dict[uuid.UUID, tuple[str | None, str | None, bool]]:
    """What the first play of each track was started from, and whether it happened in Sonara."""
    wanted = [(r.track_id, r.first_at) for r in rows if r.track_id is not None and r.first_at is not None]
    if not wanted:
        return {}
    fragment, params = sc.sources.raw_sql()
    stmt = text(str(_SOURCES).replace("{sources}", fragment))
    asked = {"user_id": sc.user_id, "tracks": [t for t, _ in wanted], "starts": [a for _, a in wanted]}
    said: dict[uuid.UUID, tuple[str | None, str | None, bool]] = {}
    if sc.sealed_before is not None:
        fragment, more = sc.sources.rollup_sql("m.source_key")
        stmt_ = text(str(_SUMMARIZED).replace("{sources}", fragment))
        said = {r.track_id: (None, None, bool(r.native)) for r in db.execute(stmt_, {**asked, **more})}
    found = db.execute(stmt, {**asked, **params})
    return said | {r.track_id: (r.source_kind, r.source_ref, bool(r.native)) for r in found}


def _albums(db: Session, column: Any, ids: Collection[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(track, album) of the tracks with one of these ids in ``column``: their own, or the album's."""
    if not ids:
        return []
    table = Track.__table__
    stmt = select(table.c.id, table.c.album_id).where(
        in_values(column, list(ids)), table.c.album_id.is_not(None)
    )
    return [(t, a) for t, a in db.execute(stmt)]


def _of(found: list[First], pairs: Iterable[tuple[uuid.UUID, uuid.UUID]], known: set[uuid.UUID], what: str
        ) -> list[First]:  # fmt: skip
    """The first play of each artist or album that has none before: the earliest of its recordings."""
    by_track = {f.track_id: f for f in found}
    best: dict[uuid.UUID, First] = {}
    for track_id, entity in pairs:
        f = by_track[track_id]
        if entity not in known and (entity not in best or (f.at, f.id) < (best[entity].at, best[entity].id)):
            best[entity] = f
    return [First(what, str(entity), f.track_id, f.at, f.day, f.source, f.source_ref, f.native, f.title, f.artist, f.album,
                  f.new_music, f.again, f.liked) for entity, f in best.items()]  # fmt: skip
