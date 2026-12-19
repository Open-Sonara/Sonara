"""One album in somebody's listening, and the albums they never heard in full (spec 58.12).

**Heard in full**: each of the album's tracks in the library was heard to the end at least once, on whatever day. A track whose
plays don't say how they ended (some imports) is "not known", so the album isn't said to be unfinished because of it.

**In order**: tracks one after another as the album has them, each starting within :data:`PAUSE` of the end of the one before, on
the same device. Three in a row count as a run.

Every edition is an album of its own: a deluxe edition, a remaster and the original are shown beside each other, never added up. A
track that is on several albums of the library (merged duplicates) belongs to each of them here, and its plays are counted once, for
the album it is filed under.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select, union_all

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Album, Track, TrackRelease
from sonara.services.insights.listening import asking, lives
from sonara.services.insights.listening.asking import Asked, Page, both, grain_for, is_
from sonara.services.insights.listening.measures import percent
from sonara.services.insights.listening.plays import name_of, named
from sonara.services.insights.listening.reading import Reading
from sonara.services.insights.query import refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.registry import Definition, define
from sonara.services.insights.scope import as_person
from sonara.services.timemachine import history
from sonara.services.timemachine.history import EventRow

__all__ = ["ORDERS", "PAUSE", "Heard", "album", "heard_of", "unfinished"]

define(
    Definition("album_in_full", "Heard in full", "percent",
               "The album's tracks in your library that you heard to the end at least once, whenever that was. An album is heard "
               "in full when that is all of them.", "Plays whose length is known.", group="library"),
    Definition("album_in_order", "Played in order", "count",
               "Three or more tracks one after another as the album has them, on one device, with at most five minutes between two.",
               "Plays with a time of day.", group="time"),
)  # fmt: skip

PAUSE = timedelta(minutes=5)
RUN = 3  # tracks in order that count as a run (an album with two needs both)
LEADING = 5
State = Literal["full", "partly", "unknown", "untouched"]
ORDERS = {"closest": "Almost finished", "most_plays": "Most plays", "least_heard": "Least heard"}


# --- how much of an album was heard ---------------------------------------------------------------------------------------------


@dataclass
class Heard:
    """What a person heard of one album, of its tracks in the library (in the album's order)."""

    tracks: list[uuid.UUID] = field(default_factory=list)
    played: set[uuid.UUID] = field(default_factory=set)
    heard: set[uuid.UUID] = field(default_factory=set)  # to the end, at least once
    unknown: set[uuid.UUID] = field(default_factory=set)  # played, and no play says how it ended
    plays: int = 0

    @property
    def state(self) -> State:
        if not self.played:
            return "untouched"
        if len(self.heard) == len(self.tracks):
            return "full"
        return "unknown" if len(self.heard) + len(self.unknown) == len(self.tracks) else "partly"

    def out(self) -> dict[str, Any]:
        return {"tracks": len(self.tracks), "tracks_played": len(self.played), "tracks_heard": len(self.heard),
                "tracks_not_known": len(self.unknown), "share_heard": percent(len(self.heard), len(self.tracks)),
                "state": self.state, "plays": self.plays}  # fmt: skip


def placed(read: Reading, albums: Collection[uuid.UUID]) -> dict[uuid.UUID, list[tuple[int, int, uuid.UUID]]]:
    """The tracks the person may see of these albums: ``(disc, number, track)``, in order. A track whose file is gone counts
    when it was played."""
    if not albums:
        return {}
    t, r = Track.__table__, TrackRelease.__table__
    ids = list(albums)
    own = select(t.c.album_id, t.c.disc_number, t.c.track_number, t.c.id).where(in_values(t.c.album_id, ids))
    merged = select(r.c.album_id, r.c.disc_number, r.c.track_number, r.c.track_id).where(
        in_values(r.c.album_id, ids)
    )
    found = read.db.execute(union_all(own, merged)).all()
    seen = read.visible({row[3] for row in found})
    out: dict[uuid.UUID, dict[uuid.UUID, tuple[int, int, uuid.UUID]]] = defaultdict(dict)
    for album_id, disc, number, track in found:
        if track in seen:
            out[album_id].setdefault(track, (int(disc or 1), int(number or 0), track))
    return {album_id: sorted(tracks.values()) for album_id, tracks in out.items()}


def heard_of(read: Reading, albums: Collection[uuid.UUID]) -> dict[uuid.UUID, Heard]:
    """What was ever heard of these albums."""
    of = placed(read, albums)
    every = {track for tracks in of.values() for _, _, track in tracks}
    rows: Mapping[str, dict[str, int]] = {}
    if every and read.first_day is not None:
        whole = read.narrow(read.first_day, read.sc.today, None)
        rows = read.recordings(read.limited(whole, every), _ENDED)
    table = Track.__table__
    gone = [t for t in every if not rows.get(f"t:{t}", _NOTHING)["plays"]]
    missing = set(
        read.db.scalars(select(table.c.id).where(in_values(table.c.id, gone), table.c.available.is_(False)))
    )
    return {
        album_id: _heard([t for _, _, t in tracks if t not in missing], rows)
        for album_id, tracks in of.items()
    }


_ENDED = ("plays", "listened_ms", "completed", "known_plays")
_NOTHING = dict.fromkeys(_ENDED, 0)


def _heard(tracks: list[uuid.UUID], rows: Mapping[str, dict[str, int]]) -> Heard:
    out = Heard(tracks)
    for track in tracks:
        counts = rows.get(f"t:{track}", _NOTHING)
        if counts["plays"]:
            out.played.add(track)
            out.plays += counts["plays"]
            if counts["completed"]:
                out.heard.add(track)
            elif not counts["known_plays"]:
                out.unknown.add(track)
    return out


# --- the page -----------------------------------------------------------------------------------------------------------------------

_TRACK = ("plays", "events", "listened_ms", "completed", "skipped", "known_plays", "known_outcome")


def album(ctx: Context, asked: Asked, ident: uuid.UUID) -> dict[str, Any]:
    """The page about one album. NotFound when the person can't see it."""
    with as_person(ctx.db, ctx.user):
        if not refs.describe(ctx, "album", [str(ident)]):
            raise NotFound("Album not found.")
    return asking.answer(
        ctx, "album", replace(asked, about=is_("album", str(ident))), lambda page: _page(page, ident)
    )


def _page(page: Page, ident: uuid.UUID) -> Mapping[str, Any]:
    read, step = page.read, grain_for(page.span)
    heard = heard_of(read, [ident]).get(ident, Heard())
    order = {track: (disc, number) for disc, number, track in placed(read, [ident]).get(ident, [])}
    recordings = lives.keys_of(heard.tracks)
    life = lives.of(read, recordings)
    first, last = lives.edges(read, life, recordings)
    tracks = _tracks(page, heard, order)
    figures = page.figures({
        "listened_ms": page.behind(["listened_ms", "plays"], [step]),
        "plays": page.behind(["plays", "listened_ms"], ["track"]),
        "completion_rate": page.behind(["completion_rate", "plays"], ["track"], sort=(("plays", "desc"),)),
        "skip_rate": page.behind(["skip_rate", "skips", "starts"], ["track"], sort=(("skips", "desc"),)),
        "replay_rate": page.behind(["plays", "active_days"], ["track"]),
        "active_days": page.behind(["plays", "listened_ms"], ["day"] if page.span.days <= 366 else [step]),
    })  # fmt: skip
    (about,) = (refs.describe(page.ctx, "album", [str(ident)])).values()
    skipped = [t for t in tracks if t["skips"]]
    again = [t for t in tracks if t["plays"] > 1]
    return {
        "album": {"id": str(ident), "label": about.label, "image": about.image, "detail": about.detail},
        "figures": figures, "heard": heard.out(), "tracks": tracks,
        "first_listen": lives.moment(page.ctx, first), "last_listen": lives.moment(page.ctx, last), "peak": life.peak_out(),
        "in_order": _in_order(read, heard.tracks), "activity": page.ask(page.question(["plays", "listened_ms"], [step])),
        "most_skipped": [t["track_id"] for t in sorted(skipped, key=lambda t: (-t["skips"], -(t["skip_rate"] or 0)))[:LEADING]],
        "most_repeated": [t["track_id"] for t in sorted(again, key=lambda t: (-t["plays"], -t["listened_ms"]))[:LEADING]],
        "unplayed": [str(t) for t in heard.tracks if t not in heard.played],
        "unfinished": [str(t) for t in heard.tracks if t not in heard.heard and t not in heard.unknown],
        "missing": _missing(page.ctx, ident), "editions": _editions(read, ident), "steps": step,
        "requests": {
            "played": page.request(),
            "unplayed": {"dataset": "usage", "filters": both(is_("album", str(ident)), is_("play_count", 0)),
                         "period": {"preset": "lifetime"}},
            "skipped": page.request(is_("outcome", "skipped")),
        },
    }  # fmt: skip


def _tracks(page: Page, heard: Heard, order: Mapping[uuid.UUID, tuple[int, int]]) -> list[dict[str, Any]]:
    """The album's tracks in its order, with what was played of each in the page's period."""
    read = page.read
    whole = read.narrow(page.span.first, page.span.last, page.without, library=True)
    rows = read.recordings(read.limited(whole, heard.tracks), _TRACK)
    table = Track.__table__
    more = {i: (filed, ms) for i, filed, ms in read.db.execute(
        select(table.c.id, table.c.album_id, table.c.duration_ms).where(in_values(table.c.id, heard.tracks)))}  # fmt: skip
    names = named(page.ctx, (str(t) for t in heard.tracks))
    out = []
    for track in heard.tracks:
        counts = rows.get(f"t:{track}", dict.fromkeys(_TRACK, 0))
        disc, number = order[track]
        ever = True if track in heard.heard else None if track in heard.unknown else False
        out.append({
            **name_of(f"t:{track}", track, names, None, None), "disc": disc, "number": number or None,
            "duration_ms": more[track][1], "plays": counts["plays"], "starts": counts["events"],
            "listened_ms": counts["listened_ms"], "completed": counts["completed"], "skips": counts["skipped"],
            "completion_rate": percent(counts["completed"], counts["known_plays"]),
            "skip_rate": percent(counts["skipped"], counts["known_outcome"]), "heard": ever,
            "filed_elsewhere": str(more[track][0]) != str(_filed(page)) if more[track][0] is not None else False,
        })  # fmt: skip
    return out


def _filed(page: Page) -> str:
    assert page.asked.about is not None
    return str(page.asked.about["value"])


def _missing(ctx: Context, ident: uuid.UUID) -> dict[str, Any]:
    """What of the album the library doesn't have, as far as its tracklist is known (``services/collections``)."""
    from sonara.services.collections import completeness

    found = completeness.album_completeness(ctx.db, ctx.user, ident)
    known = found["expected"] is not None
    gone = [p for p in found["tracks"] if p["satisfaction"] in ("missing", "unverified")] if known else []
    return {
        "expected": found["expected"], "owned": found["owned"], "provisional": found["provisional"],
        "tracks": [{"disc": p["disc_number"], "number": p["position"], "title": p["title"], "duration_ms": p["length_ms"],
                    "bonus": p["is_bonus"], "unverified": p["satisfaction"] == "unverified"} for p in gone],
    }  # fmt: skip


def _editions(read: Reading, ident: uuid.UUID) -> list[dict[str, Any]]:
    """The other editions of the same release in the library, each with its own numbers."""
    from sonara.schemas.library import artwork_url

    group = read.db.scalar(select(Album.release_group_id).where(Album.id == ident))
    if group is None:
        return []
    rows = read.db.execute(
        select(Album.id, Album.title, Album.edition_label, Album.release_year, Album.artwork_id)
        .where(Album.release_group_id == group, Album.id != ident)
        .order_by(Album.release_year, Album.title, Album.id)
    ).all()
    heard = heard_of(read, [r[0] for r in rows])
    return [
        {"id": str(i), "label": title, "image": artwork_url(art),
         "detail": ", ".join(str(v) for v in (label, year) if v) or None, **heard[i].out()}
        for i, title, label, year, art in rows if i in heard
    ]  # fmt: skip


# --- in order -----------------------------------------------------------------------------------------------------------------------


def _in_order(read: Reading, tracks: Sequence[uuid.UUID]) -> dict[str, Any]:
    least = min(RUN, len(tracks))
    runs: list[tuple[int, int, date]] = []
    untimed = 0
    if len(tracks) >= 2 and read.first_day is not None:
        place = {track: n for n, track in enumerate(tracks)}
        lo, hi = history.event_bounds(read.first_day, read.sc.today)
        only = history.Only(keys=lives.keys_of(tracks))
        events = [
            e
            for e in history.events(read.db, read.sc, lo, hi, only=only)
            if e.counted and e.track_id in place
        ]
        untimed = sum(e.time_precision == "day" for e in events)
        # (the order of summarized plays isn't known either)
        untimed += sum(
            row.plays for row in history.summarized(read.db, read.sc, keys=lives.keys_of(tracks)).values()
        )
        runs = [
            run for run in _runs((e for e in events if e.time_precision != "day"), place) if run[1] >= least
        ]
    full = [run for run in runs if run[0] == 0 and run[1] == len(tracks)]
    longest = max(runs, key=lambda r: (r[1], r[2]), default=None)
    return {
        "runs": len(runs), "least": least, "full": len(full),
        "last_full": max(run[2] for run in full).isoformat() if full else None,
        "longest": {"tracks": longest[1], "day": longest[2].isoformat()} if longest else None, "untimed_plays": untimed,
    }  # fmt: skip


def _runs(events: Iterable[EventRow], place: Mapping[uuid.UUID, int]) -> list[tuple[int, int, date]]:
    """``(the place of its first track, how many tracks, the day)`` of every run."""
    out: list[tuple[int, int, date]] = []
    open_: dict[
        tuple[str, str], tuple[int, int, date, datetime]
    ] = {}  # per device: first, count, day, until when it goes on
    for e in events:
        assert e.track_id is not None
        stream, at = (e.source_key, e.client_key), place[e.track_id]
        run = open_.get(stream)
        if run is not None and at == run[0] + run[1] and e.started_at <= run[3]:
            open_[stream] = (run[0], run[1] + 1, run[2], _ends(e) + PAUSE)
            continue
        if run is not None:
            out.append(run[:3])
        open_[stream] = (at, 1, e.local_day, _ends(e) + PAUSE)
    return [*out, *(run[:3] for run in open_.values())]


def _ends(e: EventRow) -> datetime:
    if e.ended_at is not None and e.ended_at > e.started_at:
        return e.ended_at
    return e.started_at + timedelta(milliseconds=e.played_ms if e.duration_known else e.duration_ms or 0)


# --- never heard in full ---------------------------------------------------------------------------------------------------------------


def unfinished(ctx: Context, *, order: str = "closest", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """Albums the person played, and never heard all of. ``not_known``: albums that may be finished, because some plays don't say
    how they ended; they aren't in the list."""
    if order not in ORDERS:
        raise ValidationFailed({"order": [f"there are {', '.join(ORDERS)}"]})
    asked = Asked(asking.period_of(ctx, "lifetime", None, None))

    def build(page: Page) -> Mapping[str, Any]:
        read = page.read
        rows = read.recordings(page.plays(library=True), _ENDED)
        table = Track.__table__
        tracks = [t for key, row in rows.items() if row["plays"] and (t := read.track(key)) is not None]
        filed = (
            set(read.db.scalars(select(table.c.album_id).where(in_values(table.c.id, tracks)).distinct()))
            if tracks
            else set()
        )
        heard = heard_of(read, {a for a in filed if a is not None})
        left = [(i, h) for i, h in heard.items() if h.state == "partly"]

        def place(found: tuple[uuid.UUID, Heard]) -> tuple[Any, ...]:
            ident, h = found
            missing = len(h.tracks) - len(h.heard)
            if order == "most_plays":
                return -h.plays, missing, str(ident)
            if order == "least_heard":
                return len(h.heard) / len(h.tracks), -h.plays, str(ident)
            return missing / len(h.tracks), missing, -h.plays, str(ident)

        shown = sorted(left, key=place)[offset : offset + limit]
        names = refs.describe(ctx, "album", (str(i) for i, _ in shown))
        return {
            "order": order, "orders": [{"id": key, "label": label} for key, label in ORDERS.items()],
            "items": [
                {"id": str(i), "label": names[str(i)].label, "image": names[str(i)].image, "detail": names[str(i)].detail, **h.out(),
                 "unfinished": [str(t) for t in h.tracks if t not in h.heard and t not in h.unknown]}
                for i, h in shown if str(i) in names
            ],
            "total": len(left), "next_offset": offset + limit if offset + limit < len(left) else None,
            "heard_in_full": sum(h.state == "full" for h in heard.values()),
            "not_known": sum(h.state == "unknown" for h in heard.values()),
        }  # fmt: skip

    return asking.answer(ctx, "unfinished", asked, build, also=(order, limit, offset))
