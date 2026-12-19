"""Sonara Insights (Phase 43, builder IA): the overview, tracks, artists, albums and genres, when somebody listens, their sessions
and history, and one track, artist or album in detail. Who may call and what answers look like: ``api/insights_common.py``."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import Depends, Path, Query
from sqlalchemy import select

from sonara.api.insights_common import Asking, insights_router
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Track
from sonara.schemas.common import Storable
from sonara.schemas.insights_listening import (
    AlbumPageOut,
    ArtistPageOut,
    ArtistsComparedOut,
    HeatmapOut,
    HistoryOut,
    OverviewOut,
    RankingOut,
    SessionDetailOut,
    SessionListOut,
    SessionsComparedOut,
    TrackPageOut,
    UnfinishedAlbumsOut,
    UnplayedFavoritesOut,
)
from sonara.services.insights.listening import (
    albums,
    artists,
    heatmaps,
    overview,
    plays,
    rankings,
    session_pages,
    tracks,
)
from sonara.services.insights.listening.asking import SESSIONS, Asked, period_of
from sonara.services.insights.query.schema import MAX_OFFSET, Key

router = insights_router()

PeriodQuery = Annotated[str | None, Query(
    max_length=100, description="A preset (last_30) or a Time Machine period (year:2015); default: the one your pages open with, "
                                "for one artist, album or track all the time")]  # fmt: skip
FromQuery = Annotated[date | None, Query(alias="from", description="First day, with `to`")]
ToQuery = Annotated[date | None, Query(alias="to", description="Last day, included")]
CompareQuery = Annotated[Literal["previous", "year_before", "none"] | None, Query(
    description="What to compare with; default: the period before, where the page compares at all")]  # fmt: skip
FilterQuery = Annotated[str | None, Query(
    alias="filter", max_length=4000, description="A filter tree of the data `listening`, as JSON")]  # fmt: skip
SessionFilterQuery = Annotated[str | None, Query(
    alias="filter", max_length=4000, description="A filter tree of the data `sessions`, as JSON")]  # fmt: skip
MetricsQuery = Annotated[list[Key] | None, Query(
    alias="metric", max_length=6, description="What each row says besides what decides the order")]  # fmt: skip
OrderQuery = Annotated[str, Query(max_length=40, description=", ".join(rankings.ORDERS))]
LimitQuery = Annotated[int, Query(ge=1, le=200)]
OffsetQuery = Annotated[int, Query(ge=0, le=MAX_OFFSET)]
CursorQuery = Annotated[str | None, Query(max_length=200)]


def _tree(text: str | None) -> dict[str, Any] | None:
    if text is None:
        return None
    try:
        found = json.loads(text)
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        raise ValidationFailed(
            {"filter": ['needs a filter as JSON: {"field", "op", "value"}, or "all", "any" and "not"']}
        )
    return found


def _asked(ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None,
           compare: CompareQuery = None, tree: FilterQuery = None) -> Asked:  # fmt: skip
    """A page that compares unless it is told not to."""
    earlier = None if compare == "none" else compare or "previous"
    return Asked(period_of(ctx, period, first, last), earlier, _tree(tree), optional=compare is None)


def _about_one(ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None,
               compare: CompareQuery = None, tree: FilterQuery = None) -> Asked:  # fmt: skip
    """A page about one thing: all the time that is known unless a period is chosen, and it compares when it is asked to."""
    earlier = None if compare is None or compare == "none" else compare
    return Asked(period_of(ctx, period, first, last, "lifetime"), earlier, _tree(tree))


def _plain(ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None,
           tree: FilterQuery = None) -> Asked:  # fmt: skip
    """A list that compares with nothing."""
    return Asked(period_of(ctx, period, first, last), None, _tree(tree))


AskedQuery = Annotated[Asked, Depends(_asked)]
AboutOne = Annotated[Asked, Depends(_about_one)]
PlainQuery = Annotated[Asked, Depends(_plain)]


def _playable(ctx: Asking, found: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The library's tracks among these plays, ready to be played."""
    ids = {uuid.UUID(p["track_id"]) for p in found if p["track_id"] is not None}
    if not ids:
        return {}
    rows = list(ctx.db.scalars(select(Track).where(in_values(Track.id, list(ids)))))
    return {str(out.id): out for out in track_outs(ctx.db, ctx.user, rows)}


# --- the period as a whole --------------------------------------------------------------------------------------------


@router.get("/overview", response_model=OverviewOut)
def insights_overview(ctx: Asking, asked: AskedQuery) -> Any:
    """Your listening in numbers, each with the earlier period, what it rests on and the question behind it."""
    return overview.overview(ctx, asked)


@router.get("/rankings/{kind}", response_model=RankingOut)
def insights_ranking(
    ctx: Asking,
    asked: AskedQuery,
    kind: Annotated[str, Path(max_length=40, description=", ".join(rankings.KINDS))],
    order: OrderQuery = "plays",
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
    metrics: MetricsQuery = None,
) -> Any:
    """What you played most: tracks, artists, albums, genres, playlists, producers, decades, languages, recording versions and
    more, in nine orders, with the change of rank since the earlier period."""
    return rankings.ranking(
        ctx, asked, kind, order=order, limit=limit, offset=offset, metrics=tuple(metrics or ())
    )


@router.get("/tracks", response_model=RankingOut)
def insights_tracks(ctx: Asking, asked: AskedQuery, order: OrderQuery = "plays", limit: LimitQuery = 50,
                    offset: OffsetQuery = 0, metrics: MetricsQuery = None) -> Any:  # fmt: skip
    """The tracks you played most, also those that aren't in the library."""
    return insights_ranking(ctx, asked, "tracks", order, limit, offset, metrics)


@router.get("/artists", response_model=RankingOut)
def insights_artists(ctx: Asking, asked: AskedQuery, order: OrderQuery = "plays", limit: LimitQuery = 50,
                     offset: OffsetQuery = 0, metrics: MetricsQuery = None) -> Any:  # fmt: skip
    """The artists you played most. A play counts for everybody who is credited."""
    return insights_ranking(ctx, asked, "artists", order, limit, offset, metrics)


@router.get("/albums", response_model=RankingOut)
def insights_albums(ctx: Asking, asked: AskedQuery, order: OrderQuery = "plays", limit: LimitQuery = 50,
                    offset: OffsetQuery = 0, metrics: MetricsQuery = None) -> Any:  # fmt: skip
    """The albums you played most, each edition on its own."""
    return insights_ranking(ctx, asked, "albums", order, limit, offset, metrics)


@router.get("/genres", response_model=RankingOut)
def insights_genres(ctx: Asking, asked: AskedQuery, order: OrderQuery = "plays", limit: LimitQuery = 50,
                    offset: OffsetQuery = 0, metrics: MetricsQuery = None) -> Any:  # fmt: skip
    """The genres you played most (`/insights/rankings/subgenres` has the finer ones)."""
    return insights_ranking(ctx, asked, "genres", order, limit, offset, metrics)


@router.get("/heatmap", response_model=HeatmapOut)
def insights_heatmap(
    ctx: Asking,
    period: PeriodQuery = None,
    first: FromQuery = None,
    last: ToQuery = None,
    tree: FilterQuery = None,
    kind: Annotated[str, Query(max_length=40, description=", ".join(heatmaps.KINDS))] = "hour_weekday",
    metric: Annotated[str, Query(max_length=40, description=", ".join(heatmaps.MEASURES))] = "listened_ms",
) -> Any:
    """When you listen: by hour and weekday, day of the month, month of the year, as a calendar or month by month over the
    years. The calendar shows the last 365 days and the years all the time there is, unless you choose a period."""
    chosen = period_of(ctx, period, first, last, heatmaps.DEFAULT_PERIOD.get(kind))
    return heatmaps.heatmap(ctx, Asked(chosen, None, _tree(tree)), kind, metric=metric)


# --- play by play -------------------------------------------------------------------------------------------------------


@router.get("/history", response_model=HistoryOut)
def insights_history(
    ctx: Asking,
    asked: PlainQuery,
    q: Annotated[
        Storable | None, Query(max_length=200, description="Words in the title, artist or album; all of them")
    ] = None,
    cursor: CursorQuery = None,
    limit: LimitQuery = 50,
) -> Any:
    """What you played, newest first, with what was recorded about each play. The filter is the one of every page: an artist, a
    weekday with an hour, a device, how it ended."""
    found = plays.history_page(ctx, asked, q=q, cursor=cursor, limit=limit)
    return {**found, "tracks": _playable(ctx, found["items"])}


@router.get("/sessions", response_model=SessionListOut)
def insights_sessions(
    ctx: Asking,
    period: PeriodQuery = None,
    first: FromQuery = None,
    last: ToQuery = None,
    tree: SessionFilterQuery = None,
    order: Annotated[str, Query(max_length=40, description=", ".join(session_pages.ORDERS))] = "newest",
    cursor: CursorQuery = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> Any:
    """Your listening sessions: plays on one device with no longer break between them than you chose."""
    asked = Asked(period_of(ctx, period, first, last), None, _tree(tree), dataset=SESSIONS)
    return session_pages.session_list(ctx, asked, order=order, cursor=cursor, limit=limit)


@router.get("/sessions/compare", response_model=SessionsComparedOut)
def insights_sessions_compared(
    ctx: Asking, ids: Annotated[list[uuid.UUID], Query(min_length=2, max_length=session_pages.MAX_COMPARED)]
) -> Any:
    """Two to four sessions beside each other, and the music they have in common."""
    return session_pages.compare(ctx, ids)


@router.get("/sessions/{session_id}", response_model=SessionDetailOut)
def insights_session(ctx: Asking, session_id: uuid.UUID) -> Any:
    """One session play by play: what was in it, its energy, what was repeated, how the plays ended."""
    found = session_pages.session(ctx, session_id)
    return {**found, "tracks": _playable(ctx, found["plays"])}


# --- one artist, album or track ---------------------------------------------------------------------------------------------


@router.get("/artists/compare", response_model=ArtistsComparedOut)
def insights_artists_compared(
    ctx: Asking,
    asked: AboutOne,
    ids: Annotated[list[uuid.UUID], Query(min_length=2, max_length=artists.MAX_COMPARED)],
) -> Any:
    """Two to five artists beside each other, as you listened to them."""
    return artists.compare(ctx, asked, ids)


@router.get("/artists/{artist_id}", response_model=ArtistPageOut)
def insights_artist(ctx: Asking, asked: AboutOne, artist_id: uuid.UUID) -> Any:
    """One artist in your listening: first and last listen, the best time, their part of it, what you played, how much of what
    the library has of them you heard, and who you found after them."""
    return artists.artist(ctx, asked, artist_id)


@router.get("/albums/unfinished", response_model=UnfinishedAlbumsOut)
def insights_unfinished_albums(
    ctx: Asking,
    order: Annotated[str, Query(max_length=40, description=", ".join(albums.ORDERS))] = "closest",
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> Any:
    """Albums you played and never heard in full."""
    return albums.unfinished(ctx, order=order, limit=limit, offset=offset)


@router.get("/albums/{album_id}", response_model=AlbumPageOut)
def insights_album(ctx: Asking, asked: AboutOne, album_id: uuid.UUID) -> Any:
    """One album in your listening: track by track, what you skip and repeat, what you never played, what is missing, and
    whether you play it in order."""
    return albums.album(ctx, asked, album_id)


@router.get("/tracks/unplayed-favorites", response_model=UnplayedFavoritesOut)
def insights_unplayed_favorites(
    ctx: Asking,
    days: Annotated[
        int | None, Query(ge=1, le=3650, description="Default: the time your Forgotten Favorites use")
    ] = None,
    order: Annotated[str, Query(max_length=40, description=", ".join(tracks.ORDERS))] = "most_plays",
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> Any:
    """Tracks you like, or rated 4 or 5, that you haven't played lately."""
    return tracks.unplayed_favorites(ctx, days=days, order=order, limit=limit, offset=offset)


@router.get("/tracks/{track}", response_model=TrackPageOut)
def insights_track(
    ctx: Asking,
    asked: AboutOne,
    track: Annotated[
        str, Path(max_length=100, description="A track's id, or the key of a recording as rows have it")
    ],
) -> Any:
    """One track in your listening: its numbers, its story from the first listen on, and the other versions of the song."""
    return tracks.track(ctx, asked, track)
