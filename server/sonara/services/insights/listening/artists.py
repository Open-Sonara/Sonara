"""One artist in somebody's listening, and up to five beside each other (spec 58.11).

An artist's plays are those credited to them (``statistics.credited_artists``): a duet counts for both, a nightcore edit for who
sings on it. The numbers are about the page's period; when it began, the best time and the longest run of days are about everything
that is known. How much of their music was heard is about what the library has: Sonara doesn't know all of it.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from datetime import date
from typing import Any

from sqlalchemy import func, select

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Album, Track
from sonara.services import statistics
from sonara.services.insights.listening import asking, lives
from sonara.services.insights.listening.albums import Heard, heard_of
from sonara.services.insights.listening.asking import Asked, Page, change, figure, grain_for, is_
from sonara.services.insights.listening.facets import FACETS
from sonara.services.insights.listening.lives import Life
from sonara.services.insights.listening.measures import percent
from sonara.services.insights.listening.reading import Reading
from sonara.services.insights.query import refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Label
from sonara.services.insights.registry import Definition, define
from sonara.services.insights.scope import as_person
from sonara.services.timemachine import history

__all__ = ["MAX_COMPARED", "artist", "compare", "share"]

define(
    Definition("listening_share", "Part of your listening", "percent",
               "Its plays divided by all your plays in the period, those of music that isn't in the library included.",
               group="taste"),
)  # fmt: skip

MAX_COMPARED = 5
TOP = 10
ALBUMS = 100  # the most albums the coverage lists
CLOSE = 0.5  # how alike the genres of two artists have to be
FOUND = 8  # artists found after this one
LOOKED_AT = 24  # of the most alike, so many are looked up

FIGURES = ("plays", "listened_ms", "unique_tracks", "unique_albums", "completion_rate", "skip_rate", "replay_rate", "active_days",
           "rating")  # fmt: skip


def artist(ctx: Context, asked: Asked, ident: uuid.UUID) -> dict[str, Any]:
    """The page about one artist. NotFound when the person can't see them."""
    _names(ctx, [ident])
    return asking.answer(
        ctx, "artist", replace(asked, about=is_("artist", str(ident))), lambda page: _page(page, ident)
    )


def compare(ctx: Context, asked: Asked, idents: Sequence[uuid.UUID]) -> dict[str, Any]:
    """Two to five artists beside each other, over the same days."""
    wanted = list(dict.fromkeys(idents))
    if not 2 <= len(wanted) <= MAX_COMPARED:
        raise ValidationFailed({"ids": [f"give 2 to {MAX_COMPARED} different artists"]})
    _names(ctx, wanted)

    def build(page: Page) -> Mapping[str, Any]:
        tracks = _tracks_of(page.read, wanted)
        known = lives.several(page.read, {str(i): lives.keys_of(tracks[i]) for i in wanted})
        shared = set.intersection(*(set(tracks[i]) for i in wanted)) if len(wanted) > 1 else set()
        items = []
        for ident in wanted:
            own = page.part(is_("artist", str(ident)))
            life = known[str(ident)]
            items.append({
                "artist": _key(page.ctx, ident), "figures": [*own.figures(_behind(own)), *share(own)],
                **_life(own, life, lives.keys_of(tracks[ident])), "activity": _activity(own),
                "library": _library(page.read, tracks[ident], ident, albums=False),
            })  # fmt: skip
        return {"items": items, "tracks_together": len(shared), "steps": grain_for(page.span)}

    return asking.answer(ctx, "artists", asked, build, also=[str(i) for i in wanted])


def _names(ctx: Context, idents: Sequence[uuid.UUID]) -> dict[str, Label]:
    with as_person(ctx.db, ctx.user):
        found = refs.describe(ctx, "artist", (str(i) for i in idents))
    if len(found) < len(set(idents)):
        raise NotFound("Artist not found.")
    return found


def _key(ctx: Context, ident: uuid.UUID) -> dict[str, Any]:
    label = refs.describe(ctx, "artist", [str(ident)])[str(ident)]
    return {"id": str(ident), "label": label.label, "image": label.image, "detail": label.detail}


def _tracks_of(read: Reading, idents: Sequence[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    """The artists' tracks in the library that the person may see."""
    pairs = statistics.tracks_of_artists(read.db, idents)
    seen = read.visible({track for track, _ in pairs})
    out: dict[uuid.UUID, list[uuid.UUID]] = {i: [] for i in idents}
    for track, who in sorted(pairs):
        if track in seen:
            out[who].append(track)
    return out


# --- the page ----------------------------------------------------------------------------------------------------------------


def _behind(page: Page) -> dict[str, dict[str, Any]]:
    step = grain_for(page.span)
    return {
        "plays": page.behind(["plays", "listened_ms"], [step]),
        "listened_ms": page.behind(["listened_ms", "plays"], [step]),
        "unique_tracks": page.behind(["plays", "listened_ms"], ["track"], limit=20),
        "unique_albums": page.behind(["plays", "listened_ms"], ["album"], limit=20),
        "completion_rate": page.behind(["completion_rate", "plays"], ["track"], sort=(("plays", "desc"),), limit=20),
        "skip_rate": page.behind(["skip_rate", "skips", "starts"], ["track"], sort=(("skips", "desc"),), limit=20),
        "replay_rate": page.behind(["plays", "active_days"], ["track"], limit=20),
        "active_days": page.behind(["plays", "listened_ms"], ["day"] if page.span.days <= 366 else [step]),
        "rating": page.behind(["rating", "plays"], ["track"], sort=(("rating", "desc"),), limit=20),
    }  # fmt: skip


def _page(page: Page, ident: uuid.UUID) -> Mapping[str, Any]:
    read = page.read
    tracks = _tracks_of(read, [ident])[ident]
    recordings = lives.keys_of(tracks)
    life = lives.of(read, recordings)
    return {
        "artist": _key(page.ctx, ident), "figures": [*page.figures(_behind(page)), *share(page)],
        **_life(page, life, recordings), "activity": _activity(page),
        "tracks": page.ask(page.question(["plays", "listened_ms", "completion_rate"], ["track"], limit=TOP)),
        "albums": page.ask(page.question(["plays", "listened_ms", "unique_tracks"], ["album"], limit=TOP)),
        "library": _library(read, tracks, ident), "found_after": _found_after(page, ident, life), "steps": grain_for(page.span),
        "request": page.request(),
    }  # fmt: skip


def _life(page: Page, life: Life, recordings: Sequence[str]) -> dict[str, Any]:
    first, last = lives.edges(page.read, life, recordings)
    return {"first_listen": lives.moment(page.ctx, first), "last_listen": lives.moment(page.ctx, last),
            "peak": life.peak_out(), "streak": life.streak_out(), "plays_ever": life.plays}  # fmt: skip


def _activity(page: Page) -> dict[str, Any]:
    return page.ask(page.question(["plays", "listened_ms"], [grain_for(page.span)]))


def share(page: Page) -> list[dict[str, Any]]:
    """The part of everything that was listened to, by plays and by time."""
    mine = page.ask(page.question(["plays", "listened_ms"]))["totals"]
    whole = page.ask(page.question(["plays", "listened_ms"], everything=True))
    out = []
    for metric, label in (("plays", "Part of your plays"), ("listened_ms", "Part of your listening time")):
        now = percent(mine[metric]["value"] or 0, whole["totals"][metric]["value"] or 0)
        values: dict[str, Any] = {"value": now}
        if page.earlier is not None:
            then = percent(mine[metric].get("previous") or 0, whole["totals"][metric].get("previous") or 0)
            values = change(now, then, unit="percent", enough=page.enough)
        out.append(figure(f"share_{metric}", label, "percent", values, definition="listening_share"))
    return out


# --- how much of their music -----------------------------------------------------------------------------------------------------


def _library(
    read: Reading, tracks: Collection[uuid.UUID], ident: uuid.UUID, *, albums: bool = True
) -> dict[str, Any]:
    """How much of what the library has of them was ever played, and heard to the end. An album is heard in full when each
    of its tracks was, whoever performs it."""
    table = Track.__table__
    of: dict[uuid.UUID, uuid.UUID] = {
        t: a for t, a in read.db.execute(select(table.c.id, table.c.album_id).where(in_values(table.c.id, list(tracks))))
        if a is not None
    }  # fmt: skip
    heard = heard_of(read, set(of.values()))
    ended = [track for found in heard.values() for track in found.heard]
    alone = [t for t in tracks if t not in of]
    if alone:
        rows = lives.of(read, lives.keys_of(alone)).by_recording
        played = len([t for t in alone if rows.get(f"t:{t}")])
    else:
        played = 0
    mine = set(tracks)
    played += sum(len(mine & found.played) for found in heard.values())
    states = Counter(found.state for found in heard.values())
    out: dict[str, Any] = {
        "tracks": len(tracks), "tracks_played": played, "tracks_heard": len(mine.intersection(ended)),
        "albums": len(heard), "albums_heard": states["full"], "albums_started": states["partly"] + states["unknown"],
        "albums_untouched": states["untouched"],
    }  # fmt: skip
    if albums:
        out["albums_list"] = _albums(read, heard)
    return out


def _albums(read: Reading, heard: Mapping[uuid.UUID, Heard]) -> list[dict[str, Any]]:
    from sonara.schemas.library import artwork_url

    year = func.coalesce(Album.original_year, Album.release_year)
    rows = read.db.execute(
        select(Album.id, Album.title, Album.artwork_id, year).where(in_values(Album.id, list(heard)))
    )

    out = [{"id": str(i), "label": title, "image": artwork_url(art), "detail": str(released) if released else None,
            **heard[i].out()} for i, title, art, released in rows]  # fmt: skip
    return sorted(
        out, key=lambda a: (a["detail"] is None, a["detail"] or "", a["label"].casefold(), a["id"])
    )[:ALBUMS]


# --- who was found after them ---------------------------------------------------------------------------------------------------


def _found_after(page: Page, ident: uuid.UUID, life: Life) -> list[dict[str, Any]]:
    """Artists like this one that were first heard after them: the same kinds of music, or on the same recordings. It says what
    came after, not that one led to the other."""
    read = page.read
    if not life.days or read.first_day is None:
        return []
    whole = read.narrow(read.first_day, read.sc.today, None, library=True)
    plays = {track: row["plays"] for key, row in read.recordings(whole, ("plays", "listened_ms")).items()
             if row["plays"] > 0 and (track := read.track(key)) is not None}  # fmt: skip
    seen = read.visible(plays)
    who, what = read.values(FACETS["artist"], seen), read.values(FACETS["genre"], seen)
    finer = read.values(FACETS["subgenre"], seen)
    sound: dict[str, Counter[str]] = defaultdict(Counter)
    of: dict[str, set[uuid.UUID]] = defaultdict(set)
    together: set[str] = set()
    for track in seen:
        kinds = {*what[track], *finer[track]}
        for other in who[track]:
            of[other].add(track)
            sound[other].update(kinds)
        if str(ident) in who[track]:
            together.update(who[track])
    mine = sound.pop(str(ident), Counter())
    alike = {other: _cosine(mine, theirs) for other, theirs in sound.items()}
    close = sorted((o for o in sound if alike[o] >= CLOSE or o in together),
                   key=lambda o: (o not in together, -alike[o], -len(of[o]), o))[:LOOKED_AT]  # fmt: skip
    first = _first_days(read, {other: of[other] for other in close})
    after = [other for other in close if other in first and first[other] > life.days[0]]
    names = refs.describe(page.ctx, "artist", after)
    return [
        {"id": other, "label": names[other].label, "image": names[other].image, "detail": None,
         "first_day": first[other].isoformat(), "plays": sum(plays[t] for t in of[other]),
         "reasons": [*(["same_recordings"] if other in together else []), *(["same_genres"] if alike[other] >= CLOSE else [])]}
        for other in after if other in names
    ][:FOUND]  # fmt: skip


def _cosine(a: Counter[str], b: Counter[str]) -> float:
    dot = sum(n * b[k] for k, n in a.items())
    norm = (sum(n * n for n in a.values()) * sum(n * n for n in b.values())) ** 0.5
    return dot / norm if norm else 0.0


def _first_days(read: Reading, of: Mapping[str, Collection[uuid.UUID]]) -> dict[str, date]:
    found = history.first_days(read.db, read.sc, [f"t:{t}" for tracks in of.values() for t in tracks])
    return {
        name: min(days)
        for name, tracks in of.items()
        if (days := [found[k] for t in tracks if (k := f"t:{t}") in found])
    }
