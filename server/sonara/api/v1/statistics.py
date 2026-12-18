"""Personal listening statistics and Sonara Wrapped."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query

from sonara.api.deps import DB, require
from sonara.api.v1._tracks import track_outs
from sonara.core.sql import in_values
from sonara.models import Album, Artist, Track, User
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.schemas.library import GenreRef, TrackOut, artwork_url
from sonara.services import statistics as stats

router = APIRouter(prefix="/statistics", tags=["statistics"])
Listener = Annotated[User, Depends(require("library.stream"))]
Range = Literal["7d", "30d", "90d", "365d", "all"]
RangeQ = Annotated[Range, Query(alias="range")]
Year = Annotated[int | None, Query(ge=1970, le=2100)]
Month = Annotated[int | None, Query(ge=1, le=12)]
Tz = Annotated[str | None, Query(max_length=64)]
Limit = Annotated[int, Query(ge=1, le=100)]


class PeriodOut(Schema):
    key: str
    start: UTCDateTime | None
    end: UTCDateTime
    first_day: str
    last_day: str
    days: int
    tz: str


class StreakOut(Schema):
    days: int
    start: str | None
    end: str | None


class ImportedAggregatesOut(Schema):
    plays: int
    tracks: int
    sources: int
    counted: bool


class CoverageOut(Schema):
    """What a period's numbers are made of (Phase 38): native and imported plays, what the ``history.imported``
    preference leaves out, plays without a known duration (no listening time; ``estimated_listening_ms`` adds the
    tracks' lengths, labelled as an estimate), plays known only to the day, unmatched plays, imported play counts
    (no dates: never in a period's numbers) and whether the period is incomplete, with reasons."""

    native_events: int
    imported_events: int
    excluded_events: int
    unknown_duration_events: int
    unknown_duration_plays: int
    day_precision_events: int
    unmatched_events: int
    estimated_listening_ms: int | None
    imported_aggregates: ImportedAggregatesOut | None
    history_starts_at: UTCDateTime | None
    imported_included: bool
    incomplete: bool
    notes: list[str]


class OverviewOut(Schema):
    period: PeriodOut
    listening_ms: int
    plays: int
    completed: int
    skips: int
    tracks: int
    unmatched_tracks: int  # of them, recordings that aren't in the library
    artists: int
    albums: int
    active_days: int
    daily_average_ms: int
    current_streak: StreakOut
    longest_streak: StreakOut
    top_hour: int | None
    genre_count: int
    genre_diversity: float | None
    new_artists: int
    first_played_at: UTCDateTime | None
    history_enabled: bool
    coverage: CoverageOut


class TrackStatOut(Schema):
    track: TrackOut
    plays: int
    listening_ms: int
    skips: int
    last_played_at: UTCDateTime | None


class ArtistCard(Schema):
    id: uuid.UUID
    name: str
    artwork_url: str | None

    @classmethod
    def from_artist(cls, a: Artist) -> ArtistCard:
        return cls(id=a.id, name=a.name, artwork_url=artwork_url(a.artwork_id))


class AlbumCard(Schema):
    id: uuid.UUID
    title: str
    artist: str
    year: int | None
    artwork_url: str | None

    @classmethod
    def from_album(cls, a: Album) -> AlbumCard:
        return cls(id=a.id, title=a.title, artist=a.album_artist.name, year=a.release_year,
                   artwork_url=artwork_url(a.artwork_id))  # fmt: skip


class ArtistStatOut(Schema):
    artist: ArtistCard
    plays: int
    listening_ms: int
    tracks: int


class AlbumStatOut(Schema):
    album: AlbumCard
    plays: int
    listening_ms: int


class GenreStatOut(Schema):
    genre: GenreRef
    plays: int
    listening_ms: int
    share: float


class GenresOut(Schema):
    period: PeriodOut
    items: list[GenreStatOut]
    genre_count: int
    diversity: float | None


class BucketOut(Schema):
    key: str
    plays: int
    listening_ms: int


class HistoryOut(Schema):
    period: PeriodOut
    bucket: str
    items: list[BucketOut]


class DiscoveryOut(Schema):
    artist: ArtistCard
    first_played_at: UTCDateTime
    plays: int


class FirstPlayOut(Schema):
    track: TrackOut | None
    played_at: UTCDateTime


class WrappedOut(Schema):
    period: PeriodOut
    available: bool
    listening_ms: int
    minutes: int
    plays: int
    completed: int
    skips: int
    tracks: int
    unmatched_tracks: int
    artists: int
    albums: int
    active_days: int
    new_artists: int
    top_tracks: list[TrackStatOut]
    top_artists: list[ArtistStatOut]
    top_albums: list[AlbumStatOut]
    top_genres: list[GenreStatOut]
    genre_count: int
    genre_diversity: float | None
    top_hour: int | None
    top_weekday: int | None
    busiest_day: BucketOut | None
    longest_streak: StreakOut
    first_play: FirstPlayOut | None
    months: list[BucketOut]
    previous_listening_ms: int | None
    coverage: CoverageOut


class MonthPlays(Schema):
    month: int
    plays: int


class YearPlays(Schema):
    year: int
    plays: int
    months: list[MonthPlays]


def _period(
    db: DB, user: User, range_: Range, year: int | None, month: int | None, tz: str | None
) -> stats.Period:
    return stats.period(db, user, range_=range_, year=year, month=month, tz=tz)


def _track_stats(db: DB, user: User, items: list[stats.TrackStat]) -> list[TrackStatOut]:
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    ids = [s.track_id for s in items]
    tracks = {t.id: t for t in db.scalars(
        select(Track).where(in_values(Track.id, ids)).options(selectinload(Track.artist_links))).unique()}  # fmt: skip
    present = [s for s in items if s.track_id in tracks]
    outs = track_outs(db, user, [tracks[s.track_id] for s in present])
    return [TrackStatOut(track=o, plays=s.plays, listening_ms=s.listening_ms, skips=s.skips,
                         last_played_at=s.last_played_at) for s, o in zip(present, outs, strict=True)]  # fmt: skip


def _genre(g: Any) -> GenreStatOut:
    return GenreStatOut(genre=GenreRef(id=g["genre"].id, name=g["genre"].name, slug=g["genre"].slug),
                        plays=g["plays"], listening_ms=g["listening_ms"], share=g["share"])  # fmt: skip


@router.get("/overview", response_model=OverviewOut)
def overview(db: DB, user: Listener, range_: RangeQ = "30d", year: Year = None, month: Month = None,
             tz: Tz = None) -> OverviewOut:  # fmt: skip
    return OverviewOut.model_validate(stats.overview(db, user, _period(db, user, range_, year, month, tz)))


@router.get("/tracks", response_model=Items[TrackStatOut])
def top_tracks(db: DB, user: Listener, range_: RangeQ = "30d", year: Year = None, month: Month = None, tz: Tz = None,
               order: Literal["plays", "time", "skips"] = "plays", limit: Limit = 50) -> Items[TrackStatOut]:  # fmt: skip
    p = _period(db, user, range_, year, month, tz)
    return Items(items=_track_stats(db, user, stats.top_tracks(db, user, p, order=order, limit=limit)))


@router.get("/artists", response_model=Items[ArtistStatOut])
def top_artists(db: DB, user: Listener, range_: RangeQ = "30d", year: Year = None, month: Month = None,
                tz: Tz = None, limit: Limit = 50) -> Items[ArtistStatOut]:  # fmt: skip
    p = _period(db, user, range_, year, month, tz)
    return Items(items=[ArtistStatOut(artist=ArtistCard.from_artist(r["artist"]), plays=r["plays"],
                                      listening_ms=r["listening_ms"], tracks=r["tracks"])
                        for r in stats.top_artists(db, user, p, limit=limit)])  # fmt: skip


@router.get("/albums", response_model=Items[AlbumStatOut])
def top_albums(db: DB, user: Listener, range_: RangeQ = "30d", year: Year = None, month: Month = None,
               tz: Tz = None, limit: Limit = 50) -> Items[AlbumStatOut]:  # fmt: skip
    p = _period(db, user, range_, year, month, tz)
    return Items(items=[AlbumStatOut(album=AlbumCard.from_album(r["album"]), plays=r["plays"],
                                     listening_ms=r["listening_ms"])
                        for r in stats.top_albums(db, user, p, limit=limit)])  # fmt: skip


@router.get("/compositions", response_model=Items[dict[str, Any]])
def top_compositions(db: DB, user: Listener, range_: RangeQ = "30d", year: Year = None, month: Month = None,
                     tz: Tz = None, limit: Limit = 50) -> Items[dict[str, Any]]:  # fmt: skip
    """Songs across all their versions: plays of every recording of a composition added up, with the split."""
    from sonara.schemas.versions import CompositionRef
    from sonara.services.versions import views

    p = _period(db, user, range_, year, month, tz)
    played = stats.Reading(db, user, p).visible.tracks
    rows = views.top_compositions(db, {t: (r.plays, r.listened_ms) for t, r in played.items()}, limit=limit)
    ids = [t for r in rows for t, _ in r["recordings"]]
    tracks = {t.id: t for t in db.scalars(select_tracks(ids))} if ids else {}
    outs = {o.id: o for o in track_outs(db, user, list(tracks.values()))}
    return Items(items=[{
        "composition": CompositionRef.from_row(r["composition"]).model_dump(mode="json"), "plays": r["plays"],
        "recordings": [{"track": outs[t].model_dump(mode="json"), "plays": n} for t, n in r["recordings"] if t in outs],
    } for r in rows])  # fmt: skip


def select_tracks(ids: list[uuid.UUID]) -> Any:
    from sqlalchemy import select

    return select(Track).where(in_values(Track.id, ids))


@router.get("/genres", response_model=GenresOut)
def top_genres(db: DB, user: Listener, range_: RangeQ = "30d", year: Year = None, month: Month = None,
               tz: Tz = None, limit: Limit = 50) -> GenresOut:  # fmt: skip
    p = _period(db, user, range_, year, month, tz)
    g = stats.genres(db, user, p, limit=limit)
    return GenresOut(period=PeriodOut.model_validate(p.out()), items=[_genre(x) for x in g["items"]],
                     genre_count=g["genre_count"], diversity=g["diversity"])  # fmt: skip


@router.get("/history", response_model=HistoryOut)
def history(db: DB, user: Listener, bucket: Literal["hour", "weekday", "day", "month", "year"] = "day",
            range_: RangeQ = "30d", year: Year = None, month: Month = None, tz: Tz = None) -> HistoryOut:  # fmt: skip
    p = _period(db, user, range_, year, month, tz)
    return HistoryOut(period=PeriodOut.model_validate(p.out()), bucket=bucket,
                      items=[BucketOut.model_validate(b) for b in stats.history(db, user, p, bucket)])  # fmt: skip


@router.get("/discoveries", response_model=Items[DiscoveryOut])
def discoveries(db: DB, user: Listener, range_: RangeQ = "30d", year: Year = None, month: Month = None,
                tz: Tz = None, limit: Limit = 50) -> Items[DiscoveryOut]:  # fmt: skip
    p = _period(db, user, range_, year, month, tz)
    return Items(items=[DiscoveryOut(artist=ArtistCard.from_artist(r["artist"]), first_played_at=r["first_played_at"],
                                     plays=r["plays"]) for r in stats.discoveries(db, user, p, limit=limit)])  # fmt: skip


@router.get("/wrapped", response_model=WrappedOut)
def wrapped(db: DB, user: Listener, year: Annotated[int, Query(ge=1970, le=2100)], month: Month = None,
            tz: Tz = None) -> WrappedOut:  # fmt: skip
    """A year (or month) in review. Everything comes from your own listening history on this server."""
    p = stats.period(db, user, year=year, month=month, tz=tz)
    w = stats.wrapped(db, user, p)
    first = w["first_play"]
    first_track = None
    if first is not None:
        found = _track_stats(db, user, [stats.TrackStat(first["track_id"], 0, 0, 0, None)])
        first_track = found[0].track if found else None
    return WrappedOut(
        **{k: w[k] for k in ("available", "listening_ms", "minutes", "plays", "completed", "skips", "tracks",
                             "unmatched_tracks", "artists", "albums", "active_days", "new_artists", "genre_count", "genre_diversity",
                             "top_hour", "top_weekday", "previous_listening_ms")},
        period=PeriodOut.model_validate(p.out()),
        top_tracks=_track_stats(db, user, w["top_tracks"]),
        top_artists=[ArtistStatOut(artist=ArtistCard.from_artist(r["artist"]), plays=r["plays"],
                                   listening_ms=r["listening_ms"], tracks=r["tracks"]) for r in w["top_artists"]],
        top_albums=[AlbumStatOut(album=AlbumCard.from_album(r["album"]), plays=r["plays"],
                                 listening_ms=r["listening_ms"]) for r in w["top_albums"]],
        top_genres=[_genre(g) for g in w["top_genres"]],
        busiest_day=BucketOut.model_validate(w["busiest_day"]) if w["busiest_day"] else None,
        longest_streak=StreakOut.model_validate(w["longest_streak"]),
        first_play=FirstPlayOut(track=first_track, played_at=first["played_at"]) if first else None,
        months=[BucketOut.model_validate(b) for b in w["months"]],
        coverage=CoverageOut.model_validate(w["coverage"]),
    )  # fmt: skip


@router.get("/wrapped/periods", response_model=Items[YearPlays])
def wrapped_periods(db: DB, user: Listener, tz: Tz = None) -> Items[YearPlays]:
    return Items(items=[YearPlays.model_validate(y) for y in stats.wrapped_periods(db, user, tz)])
