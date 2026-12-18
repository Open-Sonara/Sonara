"""Personal recommendations: the home collections, mixes, radio, related artists and hidden items."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Response, status
from pydantic import Field
from sqlalchemy import select

from sonara.api.deps import DB, require
from sonara.api.v1._playlists import playlist_out
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Artist, RecommendationHide, Track, User
from sonara.schemas.common import Items, Schema
from sonara.schemas.library import TrackOut, artwork_url
from sonara.schemas.playlists import PlaylistOut
from sonara.services import playlists as playlist_service
from sonara.services.discovery import recommend

router = APIRouter(tags=["discovery"])
Listener = Annotated[User, Depends(require("library.stream"))]
TzOffset = Annotated[int, Query(ge=-14 * 60, le=14 * 60, description="Minutes east of UTC (e.g. 60 for CET)")]
HOME_TRACKS = 12


class MixCard(Schema):
    id: str
    kind: str
    title: str
    subtitle: str
    track_count: int
    artwork_urls: list[str]


class HomeSection(Schema):
    id: str
    title: str
    subtitle: str | None = None
    mixes: list[MixCard] = Field(default_factory=list)
    tracks: list[TrackOut] = Field(default_factory=list)


class HomeOut(Schema):
    cold_start: bool
    sections: list[HomeSection]


class MixOut(Schema):
    id: str
    kind: str
    title: str
    subtitle: str
    tracks: list[TrackOut]


class RadioOut(Schema):
    tracks: list[TrackOut]


class RelatedArtistOut(Schema):
    id: uuid.UUID
    name: str
    artwork_url: str | None
    score: float
    reasons: list[str]


class SaveMixIn(Schema):
    name: str | None = Field(default=None, max_length=200)


class HideIn(Schema):
    entity_type: Literal["track", "artist"]
    entity_id: uuid.UUID


class HiddenOut(Schema):
    entity_type: str
    entity_id: uuid.UUID
    name: str


def _tracks(db: DB, user: User, ids: list[uuid.UUID] | list[str]) -> list[TrackOut]:
    wanted = [uuid.UUID(str(i)) for i in ids]
    rows = {t.id: t for t in db.scalars(select(Track).where(Track.id.in_(wanted), Track.available.is_(True)))}
    return track_outs(db, user, [rows[i] for i in wanted if i in rows])


def _card(db: DB, mix: recommend.Mix) -> MixCard:
    covers: list[str] = []
    ids = [uuid.UUID(t) for t in mix.track_ids[:24]]
    seen: set[uuid.UUID] = set()
    for track in db.scalars(select(Track).where(in_values(Track.id, ids))):
        art = (track.primary_audio_file.artwork_id if track.primary_audio_file else None) or (
            track.album.artwork_id if track.album else None
        )
        if art and art not in seen:
            seen.add(art)
            url = artwork_url(art)
            if url:
                covers.append(url)
        if len(covers) >= 4:
            break
    return MixCard(id=mix.id, kind=mix.kind, title=mix.title, subtitle=mix.subtitle, track_count=len(mix.track_ids),
                   artwork_urls=covers)  # fmt: skip


@router.get("/recommendations/home", response_model=HomeOut)
def home(db: DB, user: Listener, tz_offset: TzOffset = 0, refresh: bool = False) -> HomeOut:
    cold, mixes = recommend.collections(db, user, tz_offset_minutes=tz_offset, refresh=refresh)
    by_kind: dict[str, list[recommend.Mix]] = {}
    for mix in mixes:
        by_kind.setdefault(mix.kind, []).append(mix)
    sections: list[HomeSection] = []
    made_for_you = by_kind.get("daily_mix", []) + by_kind.get("daypart", []) + by_kind.get("discover", [])
    if made_for_you:
        title = "Start here" if cold else "Made for you"
        sections.append(
            HomeSection(id="made-for-you", title=title, mixes=[_card(db, m) for m in made_for_you])
        )
    for kind, section_id, title in (("on_repeat", "on-repeat", "On Repeat"),
                                    ("new_in_library", "new", "New in your library")):  # fmt: skip
        for mix in by_kind.get(kind, []):
            sections.append(HomeSection(id=section_id, title=title, subtitle=mix.subtitle,
                                        mixes=[_card(db, mix)], tracks=_tracks(db, user, mix.track_ids[:HOME_TRACKS])))  # fmt: skip
    if by_kind.get("repeat_rewind"):
        sections.append(HomeSection(id="repeat-rewind", title="Repeat Rewind",
                                    mixes=[_card(db, m) for m in by_kind["repeat_rewind"]]))  # fmt: skip
    if by_kind.get("mood_mix"):
        sections.append(HomeSection(id="moods", title="Moods and moments",
                                    mixes=[_card(db, m) for m in by_kind["mood_mix"]]))  # fmt: skip
    return HomeOut(cold_start=cold, sections=sections)


@router.get("/mixes/{mix_id}", response_model=MixOut)
def get_mix(
    mix_id: Annotated[str, Path(max_length=80)], db: DB, user: Listener, tz_offset: TzOffset = 0
) -> MixOut:
    mix = recommend.get_mix(db, user, mix_id, tz_offset_minutes=tz_offset)
    return MixOut(id=mix.id, kind=mix.kind, title=mix.title, subtitle=mix.subtitle,
                  tracks=_tracks(db, user, mix.track_ids))  # fmt: skip


@router.post("/mixes/{mix_id}/save", response_model=PlaylistOut, status_code=status.HTTP_201_CREATED)
def save_mix(mix_id: str, body: SaveMixIn, db: DB, user: Annotated[User, Depends(require("playlists.create"))],
             tz_offset: TzOffset = 0) -> PlaylistOut:  # fmt: skip
    mix = recommend.get_mix(db, user, mix_id, tz_offset_minutes=tz_offset)
    if not mix.track_ids:
        raise ValidationFailed({"mix": ["this mix is empty"]})
    playlist = playlist_service.create_playlist(
        db, user, name=body.name or mix.title, description=mix.subtitle
    )
    playlist_service.add_tracks(db, playlist, user, track_ids=[uuid.UUID(t) for t in mix.track_ids])
    return playlist_out(db, user, playlist)


@router.post("/mixes/refresh", status_code=status.HTTP_204_NO_CONTENT)
def refresh_mixes(user: Listener) -> Response:
    recommend.forget(user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _exclude(raw: list[uuid.UUID] | None) -> set[uuid.UUID]:
    return set(raw or [])


def _offered(db: DB, user: User, surface: str, algorithm: str, found: list[str], name: str) -> None:
    """What was recommended, for Insights (Phase 43; never fails)."""
    from sonara.services.insights.discovery import offers

    offers.record(db, user, surface, [offers.Offer(key, algorithm, name) for key in found])


@router.get("/radio/track/{track_id}", response_model=RadioOut)
def track_radio(
    track_id: uuid.UUID,
    db: DB,
    user: Listener,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    exclude: Annotated[list[uuid.UUID] | None, Query(max_length=500)] = None,
    purpose: Literal["radio", "autoplay", "related"] = "radio",
) -> RadioOut:
    """A queue of tracks like this one. Pass what was already queued as ``exclude`` to continue it. ``purpose``:
    ``autoplay`` when it goes on after the last song of a queue, ``related`` for a list to look at (Insights tells them
    apart)."""
    ids = recommend.track_radio(db, user, track_id, limit=limit, exclude=_exclude(exclude))
    algorithm = {"radio": "track_radio", "autoplay": "autoplay", "related": "related_tracks"}[purpose]
    _offered(db, user, purpose, algorithm, [f"t:{i}" for i in ids if i != track_id], f"track:{track_id}")  # fmt: skip
    return RadioOut(tracks=_tracks(db, user, ids))


@router.get("/radio/artist/{artist_id}", response_model=RadioOut)
def artist_radio(
    artist_id: uuid.UUID,
    db: DB,
    user: Listener,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    exclude: Annotated[list[uuid.UUID] | None, Query(max_length=500)] = None,
) -> RadioOut:
    ids = recommend.artist_radio(db, user, artist_id, limit=limit, exclude=_exclude(exclude))
    _offered(db, user, "radio", "artist_radio", [f"t:{i}" for i in ids], f"artist:{artist_id}")
    return RadioOut(tracks=_tracks(db, user, ids))


@router.get("/artists/{artist_id}/related", response_model=Items[RelatedArtistOut])
def related(
    artist_id: uuid.UUID, db: DB, user: Annotated[User, Depends(require("library.view"))],
    limit: Annotated[int, Query(ge=1, le=50)] = 12,
) -> Items[RelatedArtistOut]:  # fmt: skip
    from sonara.services.library import browse

    found = recommend.related_artists(db, artist_id, limit=limit)
    artists = {a.id: a for a in db.scalars(select(Artist).where(Artist.id.in_([a for a, _, _ in found])))}
    _offered(db, user, "related", "related_artists", [f"a:{a}" for a in artists], f"artist:{artist_id}")
    art = browse.artist_artwork_ids(
        db, artists
    )  # the picture their pages show (an album cover when they have none)
    return Items(items=[RelatedArtistOut(id=a, name=artists[a].name, artwork_url=artwork_url(art.get(a)),
                                         score=s, reasons=r) for a, s, r in found if a in artists])  # fmt: skip


@router.get("/recommendations/hidden", response_model=Items[HiddenOut])
def hidden(db: DB, user: Listener) -> Items[HiddenOut]:
    rows = list(db.scalars(select(RecommendationHide).where(RecommendationHide.user_id == user.id)
                           .order_by(RecommendationHide.created_at.desc())))  # fmt: skip
    tracks = {t.id: t.title for t in db.scalars(select(Track).where(Track.id.in_(
        [r.entity_id for r in rows if r.entity_type == "track"])))}  # fmt: skip
    artists = {a.id: a.name for a in db.scalars(select(Artist).where(Artist.id.in_(
        [r.entity_id for r in rows if r.entity_type == "artist"])))}  # fmt: skip
    names = {**tracks, **artists}
    return Items(items=[HiddenOut(entity_type=r.entity_type, entity_id=r.entity_id, name=names.get(r.entity_id, ""))
                        for r in rows if r.entity_id in names])  # fmt: skip


@router.post("/recommendations/hidden", status_code=status.HTTP_204_NO_CONTENT)
def hide(body: HideIn, db: DB, user: Listener) -> Response:
    recommend.hide(db, user, body.entity_type, body.entity_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/recommendations/hidden/{entity_type}/{entity_id}", status_code=status.HTTP_204_NO_CONTENT)
def unhide(entity_type: Literal["track", "artist"], entity_id: uuid.UUID, db: DB, user: Listener) -> Response:
    recommend.unhide(db, user, entity_type, entity_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
