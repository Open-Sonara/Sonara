"""External discovery, the wishlist, followed artists, original recordings and acquisition rules (Phase 21), plus
discovery sources, external-reference playlist entries and music videos of external recordings (Phase 27)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import Field, model_validator
from sqlalchemy import select

from sonara.api.deps import DB, CurrentUser, no_demo, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import NotFound
from sonara.models import DiscoveryCandidate, ExternalRecording, FollowedArtist, Track, User, WishlistItem
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.schemas.library import TrackOut
from sonara.services.external_discovery import engine, following, originals, references, wishlist

router = APIRouter(tags=["discovery"])
Listener = Annotated[User, Depends(require("library.stream"))]
RuleAdmin = Annotated[User, Depends(require("acquisition.manage"))]


class LinkOut(Schema):
    provider: str
    name: str
    url: str


class RecordingOut(Schema):
    id: uuid.UUID
    title: str
    artists: list[str]
    album: str | None
    duration_ms: int | None
    release_year: int | None
    explicit: bool | None
    artwork_url: str | None
    preview_url: str | None
    genres: list[str]
    links: list[LinkOut]
    local_track_id: uuid.UUID | None
    can_find_video: bool = Field(default=False, description="MusicBrainz can be asked for its music video.")


class CandidateOut(Schema):
    id: uuid.UUID
    section: str
    seed: str | None
    score: float
    confidence: float | None
    reasons: list[dict[str, str]]
    providers: list[str]
    status: str
    recording: RecordingOut
    related_track_id: uuid.UUID | None
    local_track: TrackOut | None = None
    wishlisted: bool = False


def _recordings(db: DB, ids: list[uuid.UUID]) -> dict[uuid.UUID, RecordingOut]:
    from sonara.services.providers import disabled

    rows = (
        {r.id: r for r in db.scalars(select(ExternalRecording).where(ExternalRecording.id.in_(ids)))}
        if ids
        else {}
    )
    found = engine.links(db, list(rows))
    mb_off = "musicbrainz" in disabled(db)
    return {i: RecordingOut(id=r.id, title=r.title, artists=r.artists, album=r.album, duration_ms=r.duration_ms,
                            release_year=r.release_year, explicit=r.explicit, artwork_url=r.artwork_url,
                            preview_url=r.preview_url, genres=r.genres or [],
                            links=[LinkOut(**link) for link in found.get(r.id, []) if link["url"]],
                            local_track_id=r.local_track_id,
                            can_find_video=r.local_track_id is None and references.can_find_video(db, r, mb_off))
            for i, r in rows.items()}  # fmt: skip


def _local(tracks: dict[uuid.UUID, TrackOut], track_id: uuid.UUID | None) -> TrackOut | None:
    return tracks.get(track_id) if track_id is not None else None


def _candidates(db: DB, user: User, rows: list[DiscoveryCandidate]) -> list[CandidateOut]:
    recs = _recordings(db, [r.recording_id for r in rows])
    local_ids = [rec.local_track_id for rec in recs.values() if rec.local_track_id]
    tracks = (
        {
            o.id: o
            for o in track_outs(db, user, list(db.scalars(select(Track).where(Track.id.in_(local_ids)))))
        }
        if local_ids
        else {}
    )
    wished = set(db.scalars(select(WishlistItem.recording_id).where(WishlistItem.user_id == user.id, WishlistItem.status != "dismissed",
                                                                   WishlistItem.recording_id.in_([r.recording_id for r in rows])))) if rows else set()  # fmt: skip
    return [CandidateOut(id=r.id, section=r.section, seed=r.seed, score=round(r.score, 3), confidence=r.confidence,
                         reasons=r.reasons or [], providers=r.providers or [], status=r.status,
                         recording=recs[r.recording_id], related_track_id=r.related_track_id,
                         local_track=_local(tracks, recs[r.recording_id].local_track_id),
                         wishlisted=r.recording_id in wished)
            for r in rows if r.recording_id in recs]  # fmt: skip


# --- Discover -------------------------------------------------------------------------------------------------


class SectionOut(Schema):
    id: str
    section: str
    seed: str | None
    title: str
    subtitle: str
    items: list[CandidateOut]


class DiscoverOut(Schema):
    generated_at: str | None
    sections: list[SectionOut]
    sources: list[dict[str, str]]
    enabled: bool


@router.get("/discover/external", response_model=DiscoverOut)
def discover(db: DB, user: Listener) -> DiscoverOut:
    """New music from enabled providers, in sections with reasons and sources. Generated in the background."""
    from sonara.services.external_discovery import sources as src

    prefs = engine.preferences(db, user)
    groups = engine.sections(db, user)
    return DiscoverOut(generated_at=engine.generated_at(user), enabled=engine.config(db).enabled and prefs.enabled,
                       sources=[{"id": s.id, "name": s.name} for s in src.available(db, prefs.providers or None)
                                if src.discovery_capable(s)],
                       sections=[SectionOut(id=g["id"], section=g["section"], seed=g["seed"], title=g["title"],
                                            subtitle=g["subtitle"], items=_candidates(db, user, g["items"]))
                                 for g in groups])  # fmt: skip


class SourceInfo(Schema):
    id: str
    name: str
    discovery: bool = Field(description="It can suggest music for Discover.")
    enabled: bool
    offers: list[str]
    reason: str | None = Field(description="Why it can't suggest music, or why it is off.")


class SignalsOut(Schema):
    languages: bool = Field(description="An enabled source can find music by language (Last.fm tags).")
    eras: bool = Field(description="An enabled source has decade charts (Last.fm tags).")
    similar_songs: bool = Field(description="An enabled source finds tracks similar to a track (Last.fm).")
    moods: bool = Field(description="An enabled source has mood charts (Last.fm tags).")
    periods: bool = Field(description="Release years are known for ranking by period (Deezer).")


class SourcesOut(Schema):
    items: list[SourceInfo]
    signals: SignalsOut


@router.get("/discover/external/sources", response_model=SourcesOut)
def discovery_sources(db: DB, _: Listener) -> SourcesOut:
    """Every music service and whether it can feed Discover: what it offers, or why it can't."""
    from sonara.services.external_discovery import sources as src

    items = [SourceInfo(**row) for row in src.catalog(db)]
    on = {i.id for i in items if i.discovery and i.enabled}
    tags = "lastfm" in on
    return SourcesOut(items=items, signals=SignalsOut(languages=tags, eras=tags, similar_songs=tags, moods=tags,
                                                      periods="deezer" in on))  # fmt: skip


class VideoOut(Schema):
    source: str
    video_id: str
    url: str
    embed_url: str


class VideosOut(Schema):
    items: list[VideoOut]
    reason: str | None


@router.get("/discover/external/recordings/{recording_id}/videos", response_model=VideosOut)
def recording_videos(recording_id: uuid.UUID, db: DB, _: Listener) -> VideosOut:
    """Music videos MusicBrainz links to a recording found outside the library (YouTube, played embedded)."""
    rec = db.get(ExternalRecording, recording_id)
    if rec is None:
        raise NotFound("Recording not found.")
    found, reason = references.videos(db, rec)
    return VideosOut(items=[VideoOut(**v) for v in found], reason=reason)


class ExternalEntryIn(Schema):
    recording_id: uuid.UUID
    before_entry_id: uuid.UUID | None = None
    after_entry_id: uuid.UUID | None = None


class ExternalEntryAdded(Schema):
    entry_id: uuid.UUID
    in_library: bool
    playlist_id: uuid.UUID


@router.post("/playlists/{playlist_id}/external-entries", response_model=ExternalEntryAdded,
             status_code=status.HTTP_201_CREATED)  # fmt: skip
def add_external_entry(
    playlist_id: uuid.UUID, body: ExternalEntryIn, db: DB, user: Listener
) -> ExternalEntryAdded:
    """Add a recording found outside the library to a playlist. It shows as not in your library and fills in when
    matching music is imported."""
    from sonara.services import playlists as playlist_service

    playlist, _ = playlist_service.get_for_entries(db, playlist_id, user, "add")
    entry = references.add(db, playlist, user, body.recording_id, before_entry_id=body.before_entry_id,
                           after_entry_id=body.after_entry_id)  # fmt: skip
    return ExternalEntryAdded(
        entry_id=entry.id, in_library=entry.track_id is not None, playlist_id=playlist.id
    )


@router.post("/discover/external/refresh", status_code=status.HTTP_202_ACCEPTED)
def refresh(db: DB, user: Listener) -> dict[str, bool]:
    """Rebuild your suggestions in the background (at most once every ten minutes)."""
    return {"queued": engine.request(db, user)}


class FeedbackIn(Schema):
    subject: Literal["recording", "artist", "genre"]
    key: str = Field(min_length=1, max_length=300, description="Recording id, artist name or genre name.")
    action: Literal["like", "dislike", "heard", "own", "not_interested", "hide", "more", "less"]
    label: str | None = Field(default=None, max_length=300)


class FeedbackOut(Schema):
    id: uuid.UUID
    subject: str
    subject_key: str
    label: str | None
    action: str
    created_at: UTCDateTime


@router.post("/discover/external/feedback", status_code=status.HTTP_204_NO_CONTENT)
def give_feedback(body: FeedbackIn, db: DB, user: Listener) -> Response:
    """Tune your suggestions (kept in Sonara; nothing is sent to providers)."""
    if body.subject == "recording":
        try:
            uuid.UUID(body.key)
        except ValueError as exc:
            raise NotFound("Recording not found.") from exc
    engine.feedback(db, user, subject=body.subject, key=body.key, action=body.action, label=body.label)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/discover/external/feedback", response_model=Items[FeedbackOut])
def list_feedback(db: DB, user: Listener) -> Items[FeedbackOut]:
    return Items(items=[FeedbackOut(id=f.id, subject=f.subject, subject_key=f.subject_key, label=f.label, action=f.action,
                                    created_at=f.created_at) for f in engine.list_feedback(db, user)])  # fmt: skip


@router.delete("/discover/external/feedback/{feedback_id}", status_code=status.HTTP_204_NO_CONTENT)
def undo_feedback(feedback_id: uuid.UUID, db: DB, user: Listener) -> Response:
    engine.undo_feedback(db, user, feedback_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class DiscoveryPrefs(Schema):
    enabled: bool = True
    interests: dict[str, list[str]] = Field(
        default_factory=dict, description="genres, artists, languages, periods"
    )
    providers: list[str] = Field(
        default_factory=list, max_length=30, description="Empty: every enabled source."
    )
    exclude_owned: bool = True
    auto_acquire: bool = False
    original_mode: Literal["disabled", "suggest", "ask", "wishlist", "auto"] = "suggest"
    original_overrides: dict[str, Literal["disabled", "suggest", "ask", "wishlist", "auto"]] = Field(
        default_factory=dict
    )
    reverse_enabled: bool = False
    reverse_types: list[str] = Field(default_factory=list, max_length=20)
    reverse_max_per_composition: int = Field(default=3, ge=1, le=20)
    auto_per_day: int = Field(default=5, ge=0, le=50)
    min_confidence: float = Field(default=0.8, ge=0.5, le=1.0)

    @model_validator(mode="after")
    def _interests(self) -> DiscoveryPrefs:
        for key, values in self.interests.items():
            if key not in ("genres", "artists", "languages", "periods") or len(values) > 50:
                raise ValueError("interests: genres, artists, languages and periods, up to 50 each")
        return self


def _prefs_out(row: Any) -> DiscoveryPrefs:
    return DiscoveryPrefs(enabled=row.enabled, interests=row.interests or {}, providers=list(row.providers or []),
                          exclude_owned=row.exclude_owned, auto_acquire=row.auto_acquire, original_mode=row.original_mode,
                          original_overrides=row.original_overrides or {}, reverse_enabled=row.reverse_enabled,
                          reverse_types=list(row.reverse_types or []), reverse_max_per_composition=row.reverse_max_per_composition,
                          auto_per_day=row.auto_per_day, min_confidence=row.min_confidence)  # fmt: skip


@router.get("/me/discovery-preferences", response_model=DiscoveryPrefs)
def get_prefs(db: DB, user: CurrentUser) -> DiscoveryPrefs:
    return _prefs_out(engine.preferences(db, user))


@router.put("/me/discovery-preferences", response_model=DiscoveryPrefs)
def set_prefs(body: DiscoveryPrefs, db: DB, user: CurrentUser) -> DiscoveryPrefs:
    from sonara.core.errors import ValidationFailed
    from sonara.models import UserDiscoveryPreferences
    from sonara.services.versions.service import types_map

    known = types_map(db)
    bad = [s for s in [*body.reverse_types, *body.original_overrides] if s not in known]
    if bad:
        raise ValidationFailed({"reverse_types": [f"unknown version types: {', '.join(sorted(set(bad)))}"]})
    row = db.get(UserDiscoveryPreferences, user.id)
    before = _prefs_out(row).model_dump() if row is not None else {}
    if row is None:
        row = UserDiscoveryPreferences(user_id=user.id)
        db.add(row)
    for key, value in body.model_dump().items():
        setattr(row, key, value)
    db.flush()
    from sonara.services import hooks

    hooks.preference_changed(db, user.id, "discovery", before, _prefs_out(row).model_dump())
    return _prefs_out(row)


# --- wishlist -------------------------------------------------------------------------------------------------


class SourceCandidateOut(Schema):
    url: str
    provider: str
    provider_name: str
    title: str
    artist: str | None
    channel: str | None
    duration_s: int | None
    score: int
    authorized: bool = Field(
        description="Acquiring it would be allowed (a grant covers it and the service allows it)."
    )
    note: str | None


class WishlistOut(Schema):
    id: uuid.UUID
    title: str
    artists: list[str]
    album: str | None
    duration_ms: int | None
    status: str
    origin: str
    source_url: str | None
    message: str | None
    note: str | None
    download_job_id: uuid.UUID | None
    recording: RecordingOut | None
    track: TrackOut | None
    related_track_id: uuid.UUID | None
    created_at: UTCDateTime
    resolved_at: UTCDateTime | None
    source_candidates: list[SourceCandidateOut] = Field(default_factory=list)
    searched_at: UTCDateTime | None = None
    automatic: bool = False


def _wishlist(db: DB, user: User, items: list[WishlistItem]) -> list[WishlistOut]:
    recs = _recordings(db, [i.recording_id for i in items if i.recording_id])
    track_ids = [i.track_id for i in items if i.track_id]
    tracks = (
        {
            o.id: o
            for o in track_outs(db, user, list(db.scalars(select(Track).where(Track.id.in_(track_ids)))))
        }
        if track_ids
        else {}
    )
    return [WishlistOut(id=i.id, title=i.title, artists=i.artists, album=i.album, duration_ms=i.duration_ms, status=i.status,
                        origin=i.origin, source_url=i.source_url, message=i.message, note=i.note,
                        download_job_id=i.download_job_id, recording=recs.get(i.recording_id) if i.recording_id else None,
                        track=tracks.get(i.track_id) if i.track_id else None, related_track_id=i.related_track_id,
                        created_at=i.created_at, resolved_at=i.resolved_at,
                        source_candidates=[SourceCandidateOut(**c) for c in i.source_candidates or [] if isinstance(c, dict)],
                        searched_at=i.searched_at, automatic=i.automatic) for i in items]  # fmt: skip


class WishlistIn(Schema):
    recording_id: uuid.UUID | None = None
    title: str | None = Field(default=None, max_length=500)
    artists: list[str] = Field(default_factory=list, max_length=10)
    album: str | None = Field(default=None, max_length=500)
    note: str | None = Field(default=None, max_length=2000)


@router.get("/me/wishlist", response_model=Items[WishlistOut])
def list_wishlist(
    db: DB, user: Listener, status_: Annotated[str | None, Query(alias="status", max_length=20)] = None
) -> Items[WishlistOut]:
    for item in wishlist.list_items(db, user):
        if item.download_job_id is not None and item.status not in ("added", "dismissed", "unavailable"):
            wishlist.follow(db, item)
    return Items(items=_wishlist(db, user, wishlist.list_items(db, user, status_)))


@router.post("/me/wishlist", response_model=WishlistOut, status_code=status.HTTP_201_CREATED)
def add_to_wishlist(body: WishlistIn, db: DB, user: Listener) -> WishlistOut:
    item = wishlist.add(db, user, recording_id=body.recording_id, title=body.title, artists=body.artists,
                        album=body.album, note=body.note)  # fmt: skip
    return _wishlist(db, user, [item])[0]


class WishlistUpdate(Schema):
    note: str | None = Field(default=None, max_length=2000)
    status: Literal["interested", "dismissed"] | None = None


@router.patch("/me/wishlist/{item_id}", response_model=WishlistOut)
def update_wishlist(item_id: uuid.UUID, body: WishlistUpdate, db: DB, user: Listener) -> WishlistOut:
    item = wishlist.update(db, wishlist.get(db, user, item_id), body.model_dump(exclude_unset=True))
    return _wishlist(db, user, [item])[0]


@router.delete("/me/wishlist/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_wishlist(item_id: uuid.UUID, db: DB, user: Listener) -> Response:
    wishlist.remove(db, wishlist.get(db, user, item_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/me/wishlist/{item_id}/find-source",
    response_model=WishlistOut,
    dependencies=[Depends(no_demo("acquisition"))],
)
def find_source(item_id: uuid.UUID, db: DB, user: Listener) -> WishlistOut:
    """Start looking for it among the acquisition providers, in the background (no download yet). The entry is
    ``searching`` until the result is in: ``source_available`` when an authorized source has it, else ``unavailable``,
    with every close hit in ``source_candidates``."""
    return _wishlist(db, user, [wishlist.find_source(db, user, wishlist.get(db, user, item_id))])[0]


class AcquireIn(Schema):
    url: str | None = Field(default=None, max_length=2000)


@router.post("/me/wishlist/{item_id}/acquire", response_model=WishlistOut)
def acquire(item_id: uuid.UUID, body: AcquireIn, db: DB, user: Listener) -> WishlistOut:
    """Request it from an authorized source (approvals and limits apply). Needs ``acquisition.request``."""
    return _wishlist(db, user, [wishlist.acquire(db, user, wishlist.get(db, user, item_id), body.url)])[0]


# --- following ------------------------------------------------------------------------------------------------


class FollowIn(Schema):
    name: str | None = Field(default=None, max_length=300)
    artist_id: uuid.UUID | None = None
    provider: str | None = Field(default=None, max_length=24)
    external_id: str | None = Field(default=None, max_length=200)
    artwork_url: str | None = Field(default=None, max_length=2000)


class FollowOut(Schema):
    id: uuid.UUID
    name: str
    artist_id: uuid.UUID | None
    provider: str | None
    external_id: str | None
    artwork_url: str | None
    created_at: UTCDateTime

    @classmethod
    def from_row(cls, f: FollowedArtist) -> FollowOut:
        return cls(id=f.id, name=f.name, artist_id=f.artist_id, provider=f.provider, external_id=f.external_id,
                   artwork_url=f.artwork_url, created_at=f.created_at)  # fmt: skip


@router.get("/me/following", response_model=Items[FollowOut])
def list_following(db: DB, user: Listener) -> Items[FollowOut]:
    return Items(items=[FollowOut.from_row(f) for f in following.following(db, user)])


@router.post("/me/following", response_model=FollowOut, status_code=status.HTTP_201_CREATED)
def follow(body: FollowIn, db: DB, user: Listener) -> FollowOut:
    """Follow an artist (in the library or on a service) for new releases."""
    return FollowOut.from_row(following.follow(db, user, name=body.name, artist_id=body.artist_id, provider=body.provider,
                                               external_id=body.external_id, artwork_url=body.artwork_url))  # fmt: skip


@router.delete("/me/following/{followed_id}", status_code=status.HTTP_204_NO_CONTENT)
def unfollow(followed_id: uuid.UUID, db: DB, user: Listener) -> Response:
    following.unfollow(db, user, followed_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- original recordings --------------------------------------------------------------------------------------


class OriginalOut(Schema):
    status: Literal["in_library", "missing", "not_a_version"]
    title: str | None
    artist: str | None
    original_track: TrackOut | None
    mode: str
    candidates: list[CandidateOut]
    wishlist: WishlistOut | None


def _original(db: DB, user: User, track: Track) -> OriginalOut:
    info = originals.original_info(db, track)
    state = (
        "not_a_version"
        if not info["is_version"]
        else ("missing" if info["missing"] or info["original"] is None else "in_library")
    )
    out_track = track_outs(db, user, [info["original"]])[0] if info["original"] is not None else None
    found = originals.candidates(db, track) if state == "missing" else []
    item = db.scalar(select(WishlistItem).where(WishlistItem.user_id == user.id, WishlistItem.related_track_id == track.id)
                     .order_by(WishlistItem.created_at.desc()).limit(1))  # fmt: skip
    return OriginalOut(status=state, title=info["title"], artist=info["artist"], original_track=out_track,
                       mode=originals.effective_mode(engine.preferences(db, user), info["slugs"]),
                       candidates=_candidates(db, user, found), wishlist=_wishlist(db, user, [item])[0] if item else None)  # fmt: skip


def _track(db: DB, track_id: uuid.UUID) -> Track:
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    return track


@router.get("/tracks/{track_id}/original", response_model=OriginalOut)
def get_original(track_id: uuid.UUID, db: DB, user: Listener) -> OriginalOut:
    """The original recording of an alternative version: in the library, or candidates found on providers."""
    return _original(db, user, _track(db, track_id))


@router.post(
    "/tracks/{track_id}/original/search",
    response_model=OriginalOut,
    dependencies=[Depends(no_demo("shared_changes"))],
)
def search_original(track_id: uuid.UUID, db: DB, user: Listener) -> OriginalOut:
    track = _track(db, track_id)
    originals.search(db, track)
    return _original(db, user, track)


class OriginalAction(Schema):
    action: Literal["wishlist", "acquire", "dismiss", "always"]
    candidate_id: uuid.UUID | None = None


@router.post("/tracks/{track_id}/original/action", response_model=OriginalOut)
def original_action(track_id: uuid.UUID, body: OriginalAction, db: DB, user: Listener) -> OriginalOut:
    """``wishlist`` or ``acquire`` a candidate, ``dismiss`` it, or ``always`` acquire originals of this version type."""
    from sonara.core.errors import ValidationFailed
    from sonara.models import UserDiscoveryPreferences

    track = _track(db, track_id)
    if body.action in ("always", "acquire") and not user.has_permission("acquisition.request"):
        from sonara.core.errors import Forbidden

        raise Forbidden("You do not have permission to request downloads.")
    if body.action == "always":
        info = originals.original_info(db, track)
        from sonara.services.versions import detect

        main = detect.main_type(info["slugs"])
        if main is None:
            raise ValidationFailed({"action": ["this track has no version type"]})
        row = db.get(UserDiscoveryPreferences, user.id) or UserDiscoveryPreferences(user_id=user.id)
        db.add(row)
        row.original_overrides = {**(row.original_overrides or {}), main: "auto"}
        db.flush()
        return _original(db, user, track)
    candidate = db.get(DiscoveryCandidate, body.candidate_id) if body.candidate_id else None
    if candidate is None or candidate.related_track_id != track.id:
        raise NotFound("Candidate not found.")
    if body.action == "dismiss":
        engine.feedback(
            db, user, subject="recording", key=str(candidate.recording_id), action="not_interested"
        )
    else:
        item = wishlist.add(
            db, user, recording_id=candidate.recording_id, origin="original", related_track_id=track.id
        )
        if body.action == "acquire":
            wishlist.acquire(db, user, item)
    return _original(db, user, track)


@router.get("/tracks/{track_id}/versions/external", response_model=Items[CandidateOut])
def external_versions(track_id: uuid.UUID, db: DB, user: Listener) -> Items[CandidateOut]:
    """Versions of this song found on providers (reverse discovery, from your preferred version types)."""
    rows = list(db.scalars(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id == user.id,
                                                            DiscoveryCandidate.section == "alternative_versions",
                                                            DiscoveryCandidate.related_track_id == track_id)
                           .order_by(DiscoveryCandidate.score.desc())))  # fmt: skip
    return Items(items=_candidates(db, user, rows))


# --- acquisition rules ----------------------------------------------------------------------------------------


class RuleIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["recommendations", "followed_releases", "genres", "originals", "creator_catalogs"]
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class RuleUpdate(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    config: dict[str, Any] | None = None
    enabled: bool | None = None


class RuleOut(Schema):
    id: uuid.UUID
    name: str
    kind: str
    config: dict[str, Any]
    enabled: bool
    last_run_at: UTCDateTime | None
    last_result: dict[str, Any]


def _rule(r: Any) -> RuleOut:
    return RuleOut(id=r.id, name=r.name, kind=r.kind, config=r.config, enabled=r.enabled, last_run_at=r.last_run_at,
                   last_result=r.last_result or {})  # fmt: skip


@router.get("/discover/acquisition-rules", response_model=Items[RuleOut])
def list_rules(db: DB, _: RuleAdmin) -> Items[RuleOut]:
    return Items(items=[_rule(r) for r in following.rules(db)])


@router.post("/discover/acquisition-rules", response_model=RuleOut, status_code=status.HTTP_201_CREATED)
def create_rule(body: RuleIn, db: DB, user: RuleAdmin) -> RuleOut:
    """Automatic acquisition of discovered music, for people who allow it, within a weekly limit and the storage quota,
    from authorized sources only. ``creator_catalogs`` takes ``config.catalogs`` (authorized Jamendo artists, Internet
    Archive items, SoundCloud users) and acquires for the administrator who made the rule."""
    return _rule(
        following.create_rule(
            db, user, name=body.name, kind=body.kind, config=body.config, enabled=body.enabled
        )
    )


@router.patch("/discover/acquisition-rules/{rule_id}", response_model=RuleOut)
def update_rule(rule_id: uuid.UUID, body: RuleUpdate, db: DB, _: RuleAdmin) -> RuleOut:
    return _rule(
        following.update_rule(db, following.get_rule(db, rule_id), body.model_dump(exclude_unset=True))
    )


@router.delete("/discover/acquisition-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rule(rule_id: uuid.UUID, db: DB, _: RuleAdmin) -> Response:
    db.delete(following.get_rule(db, rule_id))
    db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/discover/acquisition-rules/{rule_id}/run")
def run_rule(rule_id: uuid.UUID, db: DB, _: RuleAdmin) -> dict[str, int]:
    return following.run_rule(db, following.get_rule(db, rule_id))
