"""One track in somebody's listening: its numbers, its story and the other versions of the song; and the favorites they haven't
played for a long time (spec 58.13).

The story (``timeline``) is put together from the plays, from what the person did with the track (likes, ratings, playlists, "not
for me") and from the other recordings of the same song. Playing something less is told as that: nobody knows whether somebody
stopped liking it. Unlikes, earlier ratings and what was taken out of a playlist are known since Sonara 1.15 recorded them; before
that the library only knew the present. A date that came from an import which had none is marked (``date_known``).

A recording that isn't in the library has a page too, under its recording key: it has plays, and no file, likes or versions.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from itertools import pairwise
from typing import Any, Literal, cast

from sqlalchemy import ColumnElement, func, select

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso
from sonara.models import Favorite, Playlist, PlaylistEntry, PreferenceChange, Track, UserRating
from sonara.services.insights.listening import artists, asking, lives
from sonara.services.insights.listening.asking import Asked, Page, grain_for, is_
from sonara.services.insights.listening.facets import FACETS, recording
from sonara.services.insights.listening.lives import Life
from sonara.services.insights.listening.plays import name_of, named
from sonara.services.insights.listening.reading import Reading
from sonara.services.insights.query.context import Context
from sonara.services.insights.registry import Definition, define
from sonara.services.insights.scope import as_person
from sonara.services.timemachine import forgotten, history, keys, spread
from sonara.services.timemachine.history import EventRow
from sonara.services.versions import service

__all__ = ["ORDERS", "track", "unplayed_favorites"]

define(
    Definition("on_repeat", "On repeat", "count",
               "Months in a row with ten plays of it or more in each.", group="time"),
    Definition("came_back", "Came back to it", "days",
               "Played again after half a year or longer without a play, when you had played it at least three times before.",
               group="time"),
    Definition("less_often", "Less often lately", "count",
               "Fewer than half as many plays in the last 90 days as in the 90 days before, which had six or more. It says "
               "nothing about whether you still like it.", group="time"),
    Definition("version_switch", "Another version", "count",
               "The year from which you played another recording of the same song most. Years with fewer than five plays of the "
               "song don't count.", group="taste"),
    Definition("unplayed_favorites", "Favorites you haven't played lately", "count",
               "Tracks you like, or rated 4 or 5, without a play in the time you choose. The time your Forgotten Favorites use is "
               "where it starts.", group="time"),
)  # fmt: skip

REPEAT_PLAYS = 10  # plays a month needs to be "on repeat"
BREAK_DAYS = 183
BREAK_PLAYS = 3
LATELY_DAYS = 90
LATELY_PLAYS = 6
YEAR_PLAYS = 5
TRACK_IDS = 500  # so many of a list can become a playlist at once
CHANGES = 200  # the most changes a story tells (the newest)
VERSIONS = 50
LIKED_RATING = 4

Kind = Literal["added", "first_listen", "first_completed", "liked", "unliked", "rated", "unrated", "playlist_added",
               "playlist_removed", "hidden", "unhidden", "peak", "on_repeat", "came_back", "less_often", "version_switch"]  # fmt: skip
LABELS: dict[str, str] = {
    "added": "Added to the library",
    "first_listen": "First listen",
    "first_completed": "First heard to the end",
    "liked": "Liked",
    "unliked": "Like removed",
    "rated": "Rated",
    "unrated": "Rating removed",
    "playlist_added": "Added to a playlist",
    "playlist_removed": "Removed from a playlist",
    "hidden": "Marked “Not for me”",
    "unhidden": "“Not for me” removed",
    "peak": "Best time",
    "on_repeat": "On repeat",
    "came_back": "Came back to it",
    "less_often": "Less often lately",
    "version_switch": "Another version",
}
_ORDER = {kind: n for n, kind in enumerate(LABELS)}  # of what happened on one day

ORDERS = {"most_plays": "Most plays", "longest_ago": "Longest ago"}


# --- the page -----------------------------------------------------------------------------------------------------------------------


def track(ctx: Context, asked: Asked, key: str) -> dict[str, Any]:
    """The page about one recording: a track's id, or the key of a recording as rows have it. NotFound when the person can't
    see the track, or never played a recording that isn't in the library."""
    ident = _ident(key)
    with as_person(ctx.db, ctx.user):
        found = named(ctx, [str(ident)]) if ident is not None else asking.reading(ctx).titles([key])
        if not found:
            raise NotFound("Track not found.")
    about = is_("track", str(ident) if ident is not None else key)
    return asking.answer(ctx, "track", replace(asked, about=about), lambda page: _page(page, key, ident))


def _ident(key: str) -> uuid.UUID | None:
    try:
        known = recording(key)
    except ValueError:
        raise NotFound("Track not found.") from None
    return None if known[:2] in ("x:", "s:") else uuid.UUID(known)


def _page(page: Page, key: str, ident: uuid.UUID | None) -> Mapping[str, Any]:
    read, step = page.read, grain_for(page.span)
    recordings = [f"t:{ident}" if ident is not None else key]
    life = lives.of(read, recordings)
    first, last = lives.edges(read, life, recordings)
    lately = _lately(page, recordings)
    versions = _versions(page, ident) if ident is not None else []
    story = [*_told_by_plays(page, life, recordings, first, lately), *_switches(versions, recordings[0])]
    since: date | None = None
    if ident is not None:
        told, since = _told_by_changes(page, ident)
        story += told
    best = (
        history.most_in_a_day(read.db, read.sc, life.days[0], read.sc.today, keys=recordings)
        if life.days
        else []
    )
    figures = page.figures({
        "plays": page.behind(["plays", "listened_ms"], [step]),
        "listened_ms": page.behind(["listened_ms", "plays"], [step]),
        "completion_rate": page.behind(["plays", "starts"], ["outcome"]),
        "skip_rate": page.behind(["plays", "starts"], ["outcome"]),
        "active_days": page.behind(["plays", "listened_ms"], ["day"] if page.span.days <= 366 else [step]),
        "replay_rate": page.behind(["plays", "listened_ms"], ["hour"]),
    })  # fmt: skip
    return {
        "track": _about(page, key, ident), "figures": [*figures, *artists.share(page)],
        "first_listen": lives.moment(page.ctx, first), "last_listen": lives.moment(page.ctx, last), "peak": life.peak_out(),
        "streak": life.streak_out(), "plays_ever": life.plays,
        "best_day": {"day": best[0].day.isoformat(), "plays": best[0].plays} if best else None, "lately": lately,
        "activity": page.ask(page.question(["plays", "listened_ms"], [step])), "steps": step,
        "timeline": sorted(story, key=lambda e: (e["day"], _ORDER[e["kind"]], e["at"] or "")),
        "changes_since": since.isoformat() if since is not None else None, "versions": [_version(v) for v in versions],
        "request": page.request(),
    }  # fmt: skip


def _about(page: Page, key: str, ident: uuid.UUID | None) -> dict[str, Any]:
    """What the track is, as the library has it today."""
    if ident is None:
        label = page.read.titles([key])[key]
        return {**name_of(key, None, {}, label.label, label.detail), "album": None, "artists": [], "duration_ms": None,
                "in_library": False, "added_at": None}  # fmt: skip
    table = Track.__table__
    album, length, available, added = page.read.db.execute(
        select(table.c.album_id, table.c.duration_ms, table.c.available, table.c.added_at).where(
            table.c.id == ident
        )
    ).one()
    who = page.read.values(FACETS["artist"], [ident])[ident]
    names = page.names("artist", who)
    of = page.names("album", [str(album)]) if album is not None else {}
    return {
        **name_of(f"t:{ident}", ident, named(page.ctx, [str(ident)]), None, None),
        "album": asking.key_of(str(album), of.get(str(album))), "artists": [asking.key_of(i, names[i]) for i in who if i in names],
        "duration_ms": length, "in_library": available, "added_at": utc_iso(added),
    }  # fmt: skip


# --- its story ------------------------------------------------------------------------------------------------------------------------


def _event(kind: Kind, day: date, **more: Any) -> dict[str, Any]:
    """One thing that happened. ``to``: the last day of something that went on for a while."""
    return {
        "kind": kind, "label": LABELS[kind], "day": day.isoformat(), "to": None, "at": None, "date_known": True, "imported": False,
        "plays": None, "days": None, "old": None, "new": None, "playlist": None, "versions": None, **more,
    }  # fmt: skip


def _lately(page: Page, recordings: Sequence[str]) -> dict[str, Any]:
    """Plays in the last 90 days and in the 90 before. ``less`` None: it can't be told, because plays may be missing, or
    Sonara knows too little of the time before."""
    read, today = page.read, page.read.sc.today
    start = today - timedelta(days=LATELY_DAYS - 1)
    earlier = start - timedelta(days=LATELY_DAYS)

    def plays(first: date, last: date) -> int:
        only = history.Only(keys=recordings)
        return history.totals(read.db, read.sc, first, last, only=only).plays

    now, before = plays(start, today), plays(earlier, start - timedelta(days=1))
    unsure = read.first_day is None or read.first_day > earlier
    if not unsure and before >= LATELY_PLAYS:
        unsure = forgotten.uncertainty(read.db, page.ctx.user, read.sc, 2 * LATELY_DAYS) is not None
    less = None if unsure else before >= LATELY_PLAYS and 2 * now < before
    return {"days": LATELY_DAYS, "from": start.isoformat(), "plays": now, "before": before, "less": less}


def _told_by_plays(page: Page, life: Life, recordings: Sequence[str], first: EventRow | None,
                   lately: Mapping[str, Any]) -> list[dict[str, Any]]:  # fmt: skip
    if not life.days:
        return []
    read, out = page.read, []
    if first is not None:
        out.append(_played("first_listen", first))
    ended = _first_completed(read, life, recordings)
    if ended is not None:
        out.append(_played("first_completed", ended))
    if life.peak is not None and life.peak[2] >= BREAK_PLAYS:
        start, end, plays, _ = life.peak
        out.append(_event("peak", start, to=min(end, read.sc.today).isoformat(), plays=plays))
    for start, end, plays in _repeated(life):
        out.append(_event("on_repeat", start, to=min(end, read.sc.today).isoformat(), plays=plays))
    out += [_event("came_back", day, days=gap) for day, gap in _returns(read, life)]
    if lately["less"]:
        out.append(_event("less_often", date.fromisoformat(lately["from"]), to=read.sc.today.isoformat(), plays=lately["plays"],
                          days=LATELY_DAYS))  # fmt: skip
    return out


def _played(kind: Kind, e: EventRow) -> dict[str, Any]:
    at = utc_iso(e.started_at) if e.time_precision != "day" else None
    return _event(kind, e.local_day, at=at, imported=e.source_key != keys.NATIVE)


def _first_completed(read: Reading, life: Life, recordings: Sequence[str]) -> EventRow | None:
    """The first play that is known to have reached the end."""
    ident = keys.track_id(recordings[0])
    whole = read.narrow(life.days[0], read.sc.today, None)
    own = read.limited(whole, [ident] if ident is not None else [], [] if ident is not None else recordings)
    months = read.counts(own, [spread.time_axis("month")], ("completed",))
    with_one = [spread.day_of(month) for (month,), row in months.items() if row["completed"]]
    if not with_one:
        return None
    first = min(with_one)
    days = read.counts(
        read.within(own, first, history.month_end(first)), [spread.time_axis("day")], ("completed",)
    )
    day = min(spread.day_of(number) for (number,), row in days.items() if row["completed"])
    plays = lives.plays_of(read, day, recordings)
    found = next((e for e in plays if e.completed), None)
    if found is None and plays:  # summarized: one of that day's, and which one isn't known
        found = replace(plays[0], time_precision="day")
    return found


def _repeated(life: Life) -> list[tuple[date, date, int]]:
    """Months in a row with many plays each: ``(first day, last day, plays)``."""
    out: list[tuple[date, date, int]] = []
    for month, (plays, _) in life.months.items():
        if plays < REPEAT_PLAYS:
            continue
        if out and out[-1][1] + timedelta(days=1) == month:
            out[-1] = (out[-1][0], history.month_end(month), out[-1][2] + plays)
        else:
            out.append((month, history.month_end(month), plays))
    return out


def _returns(read: Reading, life: Life) -> list[tuple[date, int]]:
    """``(the day, how many days without it)`` of every return after a long time. Plays are known per month, so the ones before
    are counted by month."""
    out = []
    for before, day in pairwise(life.days):
        gap = (day - before).days
        if (
            gap >= BREAK_DAYS
            and sum(n for month, (n, _) in life.months.items() if month <= before) >= BREAK_PLAYS
        ):
            out.append((day, gap))
    return out


def _told_by_changes(page: Page, ident: uuid.UUID) -> tuple[list[dict[str, Any]], date | None]:
    """What the person did with it, and the day from which every such change was written down."""
    db, user, tz = page.read.db, page.ctx.user, page.read.sc.tz

    def day(at: datetime) -> date:
        return history.local_day(at, None, tz)

    changes = list(db.scalars(
        select(PreferenceChange).where(PreferenceChange.user_id == user.id, PreferenceChange.track_id == ident)
        .order_by(PreferenceChange.occurred_at.desc(), PreferenceChange.id.desc()).limit(CHANGES)
    ))  # fmt: skip
    since = db.scalar(select(func.min(PreferenceChange.occurred_at)).where(
        PreferenceChange.user_id == user.id, PreferenceChange.source == "native"))  # fmt: skip
    names = page.names("playlist", {str(c.playlist_id) for c in changes if c.playlist_id is not None})
    kinds = {c.kind for c in changes}
    into = {c.playlist_id for c in changes if c.kind == "playlist_added"}
    out = [
        _event(cast(Kind, c.kind), day(c.occurred_at), at=utc_iso(c.occurred_at) if c.date_known else None, date_known=c.date_known,
               imported=c.source in ("import", "migration"), old=c.old, new=c.new,
               playlist=asking.key_of(str(c.playlist_id), names.get(str(c.playlist_id))))
        for c in changes
    ]  # fmt: skip
    # What is there today, and began before changes were written down.
    added = db.scalar(select(Track.added_at).where(Track.id == ident))
    if added is not None:
        out.append(_event("added", day(added), at=utc_iso(added)))
    liked = db.execute(select(Favorite.created_at, Favorite.date_known).where(
        Favorite.user_id == user.id, Favorite.entity_type == "track", Favorite.entity_id == ident)).first()  # fmt: skip
    if liked is not None and not kinds & {"liked", "unliked"}:
        out.append(_event("liked", day(liked[0]), at=utc_iso(liked[0]) if liked[1] else None, date_known=liked[1],
                          imported=not liked[1]))  # fmt: skip
    rated = db.execute(select(UserRating.rating, UserRating.updated_at).where(
        UserRating.user_id == user.id, UserRating.track_id == ident)).first()  # fmt: skip
    if rated is not None and not kinds & {"rated", "unrated"}:
        out.append(_event("rated", day(rated[1]), at=utc_iso(rated[1]), new=rated[0]))
    entries = db.execute(
        select(Playlist.id, Playlist.name, Playlist.kind, func.min(PlaylistEntry.added_at))
        .join(PlaylistEntry, PlaylistEntry.playlist_id == Playlist.id)
        .where(PlaylistEntry.track_id == ident, Playlist.kind.in_(("custom", "imported")), _put_by(user.id))
        .group_by(Playlist.id)
    )  # fmt: skip
    for playlist, name, kind, at in entries:
        if playlist not in into:
            known = kind != "imported"  # an imported playlist has the day of the import
            out.append(_event("playlist_added", day(at), at=utc_iso(at) if known else None, date_known=known, imported=not known,
                              playlist={"id": str(playlist), "label": name, "image": None, "detail": None}))  # fmt: skip
    return out, day(since) if since is not None else None


def _put_by(user: uuid.UUID) -> ColumnElement[bool]:
    """Entries the person made, or, where nobody wrote down who did, the ones in their own playlists."""
    mine = (PlaylistEntry.added_by_id.is_(None)) & (Playlist.owner_id == user)
    return (PlaylistEntry.added_by_id == user) | mine


# --- the other recordings of the song ----------------------------------------------------------------------------------------------------


@dataclass
class Version:
    """One recording of a song and what was played of it, in the page's period and ever."""

    track: uuid.UUID
    name: dict[str, Any]
    types: list[dict[str, str]]
    plays: int
    listened_ms: int
    life: Life
    this: bool


def _versions(page: Page, ident: uuid.UUID) -> list[Version]:
    """Every recording of the same song the person may see (confirmed links only), the most played first. Empty: none but this
    one is known."""
    read = page.read
    works = read.values(FACETS["work"], [ident])[ident]
    if not works:
        return []
    members = service.composition_members(read.db, [uuid.UUID(w) for w in works])
    linked = {r.track_id for rows in members.values() for r in rows if r.status == "confirmed"}
    tracks = read.visible({ident, *linked})
    if len(tracks) < 2:
        return []
    played = lives.several(read, {str(t): [f"t:{t}"] for t in tracks})
    whole = read.narrow(page.span.first, page.span.last, page.without, library=True)
    rows = read.recordings(read.limited(whole, tracks), ("plays", "listened_ms"))
    names = named(page.ctx, (str(t) for t in tracks))
    types, known = service.active_types(read.db, list(tracks)), service.types_map(read.db)
    out = []
    for t in tracks:
        row = rows.get(f"t:{t}", {"plays": 0, "listened_ms": 0})
        kinds = [{"id": slug, "label": known[slug].name} for slug in types.get(t, ()) if slug in known]
        out.append(Version(t, name_of(f"t:{t}", t, names, None, None), kinds, row["plays"], row["listened_ms"],
                           played[str(t)], t == ident))  # fmt: skip
    return sorted(out, key=lambda v: (-v.plays, -v.life.plays, v.name["title"].casefold(), str(v.track)))[
        :VERSIONS
    ]


def _version(v: Version) -> dict[str, Any]:
    days = v.life.days
    return {**v.name, "types": v.types, "this": v.this, "plays": v.plays, "listened_ms": v.listened_ms, "plays_ever": v.life.plays,
            "first_day": days[0].isoformat() if days else None, "last_day": days[-1].isoformat() if days else None}  # fmt: skip


def _switches(versions: Sequence[Version], key: str) -> list[dict[str, Any]]:
    """The years from which another recording was the one played most, where this one is either of the two."""
    years: dict[int, Counter[uuid.UUID]] = defaultdict(Counter)
    for v in versions:
        for month, (plays, _) in v.life.months.items():
            years[month.year][v.track] += plays
    names = {v.track: v for v in versions}
    out: list[dict[str, Any]] = []
    leading: uuid.UUID | None = None
    for year in sorted(years):
        played = years[year]
        (best, most), *others = played.most_common()
        if played.total() < YEAR_PLAYS or (others and others[0][1] == most):
            continue  # too little, or a draw: nobody can say
        if leading is not None and best != leading and (names[best].this or names[leading].this):
            out.append(_event("version_switch", date(year, 1, 1), plays=most, versions={
                "from": names[leading].name, "to": names[best].name}))  # fmt: skip
        leading = best
    return out


# --- favorites without a play --------------------------------------------------------------------------------------------------------------


def unplayed_favorites(ctx: Context, *, days: int | None = None, order: str = "most_plays", limit: int = 50,
                       offset: int = 0) -> dict[str, Any]:  # fmt: skip
    """Tracks the person likes, or rated 4 or 5, without a play in the last ``days`` days (default: the time their Forgotten
    Favorites use). ``never_played``: those of them without any known play, which come last."""
    if order not in ORDERS:
        raise ValidationFailed({"order": [f"there are {', '.join(ORDERS)}"]})
    days = days or int(forgotten.thresholds(ctx.db, ctx.user)["min_days_since"])
    asked = Asked(asking.period_of(ctx, "lifetime", None, None))

    def build(page: Page) -> Mapping[str, Any]:
        read, user = page.read, page.ctx.user
        today = read.sc.today
        liked = {i: (at, known) for i, at, known in read.db.execute(select(
            Favorite.entity_id, Favorite.created_at, Favorite.date_known).where(
            Favorite.user_id == user.id, Favorite.entity_type == "track"))}  # fmt: skip
        rated = {r.track_id: r.rating for r in read.db.execute(select(UserRating.track_id, UserRating.rating).where(
            UserRating.user_id == user.id, UserRating.rating >= LIKED_RATING))}  # fmt: skip
        mine = read.visible({*liked, *rated})
        recent = read.recordings(read.narrow(today - timedelta(days=days - 1), today, None), ("plays",))
        left = [t for t in mine if not recent.get(f"t:{t}", {}).get("plays")]
        rows = history.recording_totals(read.db, read.sc, [f"t:{t}" for t in left])
        never = [t for t in left if f"t:{t}" not in rows or not rows[f"t:{t}"].plays]

        def place(t: uuid.UUID) -> tuple[Any, ...]:
            row = rows.get(f"t:{t}")
            if row is None or not row.plays or row.last_at is None:
                return (1, 0, 0, str(t))
            by = -row.plays if order == "most_plays" else row.last_at.timestamp()
            return (0, by, -row.plays, str(t))

        ranked = sorted(left, key=place)
        shown = ranked[offset : offset + limit]
        names = named(page.ctx, (str(t) for t in shown))
        items = []
        for t in shown:
            row = rows.get(f"t:{t}")
            at = row.last_at if row is not None and row.plays else None
            last = history.local_day(at, None, read.sc.tz) if at is not None else None
            since = liked.get(t)
            items.append({
                **name_of(f"t:{t}", t, names, None, None), "plays": row.plays if row is not None else 0,
                "listened_ms": row.listened_ms if row is not None else 0, "last_day": last.isoformat() if last else None,
                "days_ago": (today - last).days if last else None, "liked": since is not None,
                "liked_at": utc_iso(since[0]) if since is not None and since[1] else None, "rating": rated.get(t),
            })  # fmt: skip
        reason = forgotten.uncertainty(read.db, user, read.sc, days) if left else None
        return {
            "days": days, "order": order, "orders": [{"id": key, "label": label} for key, label in ORDERS.items()],
            "items": items, "total": len(left), "never_played": len(never), "favorites": len(mine),
            "next_offset": offset + limit if offset + limit < len(left) else None,
            "track_ids": [str(t) for t in ranked[:TRACK_IDS]],
            "uncertain": {"reason": reason, "message": forgotten.UNCERTAIN[reason]} if reason else None,
        }  # fmt: skip

    return asking.answer(ctx, "unplayed_favorites", asked, build, also=(days, order, limit, offset))
