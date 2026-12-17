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
from sonara.core.errors import Conflict, NotFound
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
    auto_per_week: int = Field(default=20, ge=0, le=350)
    reverse_acquire: bool = Field(
        default=False, description="Acquire the best versions reverse discovery finds."
    )
    original_defaults: bool = Field(
        default=False,
        description="The administrator's default original modes apply (you never chose your own). Send true "
        "with the modes unchanged to go back to them.",
    )
    limits: dict[str, float] = Field(
        default_factory=dict,
        description="Read-only: the administrator's floor and "
        "caps (min_confidence_floor, max_auto_per_day, max_auto_per_week).",
    )

    @model_validator(mode="after")
    def _interests(self) -> DiscoveryPrefs:
        for key, values in self.interests.items():
            if key not in ("genres", "artists", "languages", "periods") or len(values) > 50:
                raise ValueError("interests: genres, artists, languages and periods, up to 50 each")
        return self


def _prefs_out(row: Any, db: Any = None) -> DiscoveryPrefs:
    chosen = bool(row.original_chosen)
    mode, overrides, limits = row.original_mode, dict(row.original_overrides or {}), {}
    if db is not None:
        cfg = engine.config(db)
        if not chosen:
            mode, overrides = cfg.default_original_mode, dict(cfg.default_original_overrides or {})
        limits = {
            "min_confidence_floor": cfg.min_confidence_floor,
            "max_auto_per_day": cfg.max_auto_per_day,
            "max_auto_per_week": cfg.max_auto_per_week,
        }
    return DiscoveryPrefs(enabled=row.enabled, interests=row.interests or {}, providers=list(row.providers or []),
                          exclude_owned=row.exclude_owned, auto_acquire=row.auto_acquire, original_mode=mode,
                          original_overrides=overrides, reverse_enabled=row.reverse_enabled,
                          reverse_types=list(row.reverse_types or []), reverse_max_per_composition=row.reverse_max_per_composition,
                          auto_per_day=row.auto_per_day, min_confidence=row.min_confidence, auto_per_week=row.auto_per_week,
                          reverse_acquire=row.reverse_acquire, original_defaults=not chosen, limits=limits)  # fmt: skip


@router.get("/me/discovery-preferences", response_model=DiscoveryPrefs)
def get_prefs(db: DB, user: CurrentUser) -> DiscoveryPrefs:
    """Your discovery preferences. Until you choose your own original modes, the administrator's defaults are
    returned (``original_defaults``)."""
    return _prefs_out(engine.preferences(db, user), db)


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
    current = _prefs_out(row if row is not None else engine.preferences(db, user), db)
    before = current.model_dump(exclude={"original_defaults", "limits"}) if row is not None else {}
    if row is None:
        row = UserDiscoveryPreferences(user_id=user.id)
        db.add(row)
    # Original modes become your own once you change them; until then the administrator's defaults keep applying.
    # Sending them unchanged with original_defaults: true goes back to the defaults.
    changed = (body.original_mode, body.original_overrides) != (
        current.original_mode,
        current.original_overrides,
    )
    chosen = True if changed else (False if body.original_defaults else bool(row.original_chosen))
    for key, value in body.model_dump(exclude={"original_defaults", "limits"}).items():
        setattr(row, key, value)
    row.original_chosen = chosen
    db.flush()
    from sonara.services.blend import taste

    taste.mark_stale(db, user.id)  # Phase 42: interests are part of taste profiles for Blends
    from sonara.services import hooks

    hooks.preference_changed(db, user.id, "discovery", before,
                             _prefs_out(row).model_dump(exclude={"original_defaults", "limits"}))  # fmt: skip
    return _prefs_out(row, db)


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
    claims: dict[str, Any] = Field(
        default_factory=dict,
        description="What the source claims about the file it would deliver (Sonara Quality's normalized claims: "
        "codec, bitrate, lossless …; labelled claimed until a download is measured). Older entries have none.",
    )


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


class RecordingRef(Schema):
    recording_id: str | None = None
    title: str
    artists: list[str]
    release_year: int | None = None
    provider: str | None = None
    external_id: str | None = None
    why: str | None = None


class OriginalOut(Schema):
    status: Literal["in_library", "missing", "not_a_version"]
    title: str | None
    artist: str | None
    original_track: TrackOut | None
    mode: str
    candidates: list[CandidateOut]
    wishlist: WishlistOut | None
    record_status: str | None = Field(default=None, description="The missing-original record's status.")
    identity: str | None = Field(
        default=None,
        description="Where the original's identity comes from: musicbrainz, "
        "cover_artist, credit, performer, person (someone confirmed or chose the original when only the title "
        "was known), or none (only the title: not established).",
    )
    established: bool = False
    confirmed: bool = Field(
        default=False, description="Someone confirmed the best candidate is the original."
    )
    earliest: RecordingRef | None = None
    best_known: RecordingRef | None = None
    direct_source: RecordingRef | None = None
    last_searched_at: UTCDateTime | None = None


def _ref_out(value: dict[str, Any] | None) -> RecordingRef | None:
    if not isinstance(value, dict) or not value.get("title"):
        return None
    return RecordingRef(recording_id=value.get("recording_id"), title=str(value["title"]), artists=list(value.get("artists") or []),
                        release_year=value.get("release_year"), provider=value.get("provider"),
                        external_id=value.get("external_id"), why=value.get("why"))  # fmt: skip


def _original(db: DB, user: User, track: Track) -> OriginalOut:
    from sonara.models import MissingOriginalRecord
    from sonara.services.external_discovery.policy import policy

    info = originals.original_info(db, track)
    state = "not_a_version" if not info["is_version"] else ("missing" if info["missing"] else "in_library")
    out_track = track_outs(db, user, [info["original"]])[0] if info["original"] is not None else None
    found = originals.candidates(db, track, user=user) if state == "missing" else []
    item = db.scalar(select(WishlistItem).where(WishlistItem.user_id == user.id, WishlistItem.related_track_id == track.id)
                     .order_by(WishlistItem.created_at.desc()).limit(1))  # fmt: skip
    record = db.get(MissingOriginalRecord, track.id) if info["is_version"] else None
    return OriginalOut(status=state, title=(record.original_title if record and record.original_title else info["title"]),
                       artist=(record.original_artist if record and record.identity_source else info["artist"]),
                       original_track=out_track, mode=policy(db, user).mode_for(info["slugs"]),
                       candidates=_candidates(db, user, found), wishlist=_wishlist(db, user, [item])[0] if item else None,
                       record_status=record.status if record else None,
                       identity=record.identity_source if record else None,
                       established=bool(record and record.identity_source not in (None, "none")),
                       confirmed=bool(record and record.confirmed_by_id),
                       earliest=_ref_out(record.earliest) if record else None,
                       best_known=_ref_out(record.best_known) if record else None,
                       direct_source=_ref_out(record.direct_source) if record else None,
                       last_searched_at=record.last_searched_at if record else None)  # fmt: skip


def _track(db: DB, track_id: uuid.UUID) -> Track:
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    return track


@router.get("/tracks/{track_id}/original", response_model=OriginalOut)
def get_original(track_id: uuid.UUID, db: DB, user: Listener) -> OriginalOut:
    """The original recording of an alternative version: in the library, or candidates found on providers (without
    the ones rejected for everyone or dismissed by you)."""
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
    action: Literal["wishlist", "acquire", "dismiss", "always", "confirm", "reject", "ignore", "unignore"]
    candidate_id: uuid.UUID | None = None


@router.post("/tracks/{track_id}/original/action", response_model=OriginalOut)
def original_action(track_id: uuid.UUID, body: OriginalAction, db: DB, user: Listener) -> OriginalOut:
    """``wishlist`` or ``acquire`` a candidate, ``dismiss`` it (for you), or ``always`` acquire originals of this
    version type. People who review versions (``metadata.edit``) may also ``confirm`` or ``reject`` the best
    candidate for everyone, and ``ignore`` (or ``unignore``) the missing original."""
    from sonara.core.errors import Forbidden
    from sonara.services.external_discovery import missing

    track = _track(db, track_id)
    perm = missing.required_permission(body.action)
    if not user.has_permission(perm):
        raise Forbidden(f"You need the {perm} permission for this.", details={"missing": [perm]})
    if body.action == "always":
        missing.always(db, user, originals.original_info(db, track)["slugs"])
        return _original(db, user, track)
    if body.action in ("confirm", "reject", "ignore", "unignore"):
        missing.sync_record(db, track)
        if body.action == "confirm":
            chosen = db.get(DiscoveryCandidate, body.candidate_id) if body.candidate_id else None
            if body.candidate_id and (chosen is None or chosen.related_track_id != track.id):
                raise NotFound("Candidate not found.")
            missing.confirm(db, user, track.id, chosen.recording_id if chosen is not None else None)
        elif body.action == "reject":
            candidate = db.get(DiscoveryCandidate, body.candidate_id) if body.candidate_id else None
            missing.reject(db, user, track.id, candidate.recording_id if candidate is not None else None)
        else:
            missing.ignore(db, user, track.id, body.action == "ignore")
        return _original(db, user, track)
    candidate = db.get(DiscoveryCandidate, body.candidate_id) if body.candidate_id else None
    if candidate is None or candidate.related_track_id != track.id:
        raise NotFound("Candidate not found.")
    if body.action == "dismiss":
        missing.dismiss(db, user, track.id, candidate.recording_id)
    else:
        item = wishlist.add(
            db, user, recording_id=candidate.recording_id, origin="original", related_track_id=track.id
        )
        if body.action == "acquire":
            wishlist.acquire(db, user, item)
            missing.touch(db, track.id)
    return _original(db, user, track)


Reviewer = Annotated[User, Depends(require("metadata.edit"))]


class OriginalLookupIn(Schema):
    q: str = Field(min_length=1, max_length=200, description="Your own words, such as “artist title”.")
    limit: int = Field(default=10, ge=1, le=25, description="Results asked of each service.")


@router.post(
    "/tracks/{track_id}/original/lookup",
    response_model=Items[RecordingOut],
    dependencies=[Depends(no_demo("shared_changes"))],
)
def lookup_original(
    track_id: uuid.UUID, body: OriginalLookupIn, db: DB, user: Reviewer
) -> Items[RecordingOut]:
    """Search the enabled services with your own words to choose the original by hand: every result is offered (the
    automatic checks don't filter them), except the version itself. Nothing becomes a candidate until it's chosen."""
    found = originals.lookup(db, _track(db, track_id), body.q.strip(), limit=body.limit)
    recs = _recordings(db, [r.id for r in found])
    return Items(items=[recs[r.id] for r in found if r.id in recs])


class OriginalChoiceIn(Schema):
    track_id: uuid.UUID | None = Field(default=None, description="A track in the library.")
    recording_id: uuid.UUID | None = Field(
        default=None, description="A recording from a lookup or a candidate."
    )
    url: str | None = Field(
        default=None, max_length=500, description="A link to a track on an enabled service."
    )

    @model_validator(mode="after")
    def _one(self) -> OriginalChoiceIn:
        if sum(v is not None for v in (self.track_id, self.recording_id, self.url)) != 1:
            raise ValueError("send one of track_id, recording_id or url")
        return self


@router.post("/tracks/{track_id}/original/choose", response_model=OriginalOut)
def choose_original(track_id: uuid.UUID, body: OriginalChoiceIn, db: DB, user: Reviewer) -> OriginalOut:
    """Choose this version's original by hand (people who review versions): a library track links the version to it
    now (confirmed, in your name); a recording on a service (from a lookup or a pasted link) becomes the confirmed
    candidate, kept before the others, which searches no longer replace."""
    from sonara.services.external_discovery import missing

    track = _track(db, track_id)
    if not originals.original_info(db, track)["is_version"]:
        raise Conflict("This recording isn't an alternative version.")
    if body.track_id is not None:
        originals.choose_track(db, user, track, _track(db, body.track_id))
        missing.sync_record(db, track)
    else:
        rec = (
            originals.resolve_link(db, body.url)
            if body.url is not None
            else db.get(ExternalRecording, body.recording_id)
        )
        if rec is None:
            raise NotFound("Recording not found.")
        missing.choose(db, user, track, rec.id)
    return _original(db, user, track)


@router.get("/tracks/{track_id}/versions/external", response_model=Items[CandidateOut])
def external_versions(track_id: uuid.UUID, db: DB, user: Listener) -> Items[CandidateOut]:
    """Versions of this song found on providers for you (reverse discovery, or "Find versions on services")."""
    rows = list(db.scalars(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id == user.id,
                                                            DiscoveryCandidate.section == "alternative_versions",
                                                            DiscoveryCandidate.related_track_id == track_id,
                                                            DiscoveryCandidate.status != "dismissed")
                           .order_by(DiscoveryCandidate.score.desc())))  # fmt: skip
    return Items(items=_candidates(db, user, rows))


class VersionSearchIn(Schema):
    version_types: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Empty: your reverse discovery types, else common ones (at most 8 are searched).",
    )
    limit: int = Field(default=20, ge=1, le=50)


@router.post(
    "/tracks/{track_id}/versions/search",
    response_model=Items[CandidateOut],
    dependencies=[Depends(no_demo("shared_changes"))],
)
def search_versions(
    track_id: uuid.UUID, body: VersionSearchIn, db: DB, user: Listener
) -> Items[CandidateOut]:
    """Search the enabled services now for other versions of this song (covers, nightcore, remixes…), for you.
    Only versions that name the original artist count; types you excluded are never searched."""
    from sonara.services.external_discovery import reverse

    rows = reverse.find_versions(
        db, _track(db, track_id), user=user, limit=body.limit, types=body.version_types or None
    )
    return Items(items=_candidates(db, user, rows))


# --- missing originals ----------------------------------------------------------------------------------------

Viewer = Annotated[User, Depends(require("library.view"))]
MissingStatus = Literal[
    "open", "all", "missing", "candidate", "wishlisted", "acquiring", "resolved", "ignored", "rejected"
]


class MissingOriginalOut(Schema):
    track: TrackOut
    version_types: list[str]
    relationship: Literal["derived_from", "recording_of"] = Field(
        description="derived_from: made from the original "
        "(an edit, a remix); recording_of: another performance"
    )
    status: str
    original_title: str | None
    original_artist: str | None
    identity: str | None
    established: bool
    candidate: CandidateOut | None
    confidence: float | None
    confirmed: bool
    availability: Literal["available", "unavailable", "unknown"] | None = Field(
        description="Whether an authorized source is known for the candidate (from wishlist searches)."
    )
    wishlist: WishlistOut | None = Field(description="Your wishlist entry for this original.")
    earliest: RecordingRef | None
    best_known: RecordingRef | None
    direct_source: RecordingRef | None
    evidence: dict[str, Any]
    last_searched_at: UTCDateTime | None
    updated_at: UTCDateTime


class MissingOriginalsOut(Schema):
    items: list[MissingOriginalOut]
    total: int
    counts: dict[str, int]
    limit: int
    offset: int


@router.get("/library/missing-originals", response_model=MissingOriginalsOut)
def missing_originals(
    db: DB,
    user: Viewer,
    status_: Annotated[MissingStatus, Query(alias="status")] = "open",
    version_type: Annotated[str | None, Query(max_length=32)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MissingOriginalsOut:
    """Alternative versions whose original isn't in the library, with the best candidate, its confidence, whether an
    authorized source is known and your wishlist entry. ``status``: ``open`` (default: not resolved or ignored),
    ``all`` or one status."""
    from sonara.services.external_discovery import missing
    from sonara.services.versions import detect
    from sonara.services.versions.service import DERIVED_CATEGORIES, active_types, types_map

    if offset == 0:  # the first page brings the records up to date (a few set-based statements)
        missing.reconcile(db)
    page = missing.listing(db, status=status_, version_type=version_type, q=q, limit=limit, offset=offset)
    ids = [t.id for _, t in page.rows]
    tracks = {o.id: o for o in track_outs(db, user, [t for _, t in page.rows])}
    kinds = active_types(db, ids)
    types = types_map(db)
    rejected = missing.user_rejections(db, user, ids)
    by_track: dict[uuid.UUID, DiscoveryCandidate] = {}
    rows = list(db.scalars(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id.is_(None),
                                                            DiscoveryCandidate.section == "original_recordings",
                                                            DiscoveryCandidate.related_track_id.in_(ids))
                           .order_by(DiscoveryCandidate.confidence.desc()))) if ids else []  # fmt: skip
    for row in rows:
        key = row.related_track_id
        if key is not None and key not in by_track and (key, row.recording_id) not in rejected:
            by_track[key] = row
    cands = {c.related_track_id: c for c in _candidates(db, user, list(by_track.values()))}
    available = missing.availability(db, [c.recording_id for c in by_track.values()])
    entries = missing.wishlist_entries(db, user, ids)
    wished = dict(zip(entries.keys(), _wishlist(db, user, list(entries.values())), strict=True))
    items = []
    for record, track in page.rows:
        if track.id not in tracks:
            continue
        slugs = kinds.get(track.id, [])
        cand = by_track.get(track.id)
        derived = any(
            s in types and types[s].category in DERIVED_CATEGORIES and types[s].category != "release"
            for s in slugs
        )
        items.append(MissingOriginalOut(
            track=tracks[track.id], version_types=slugs, relationship="derived_from" if derived else "recording_of",
            status=record.status, original_title=record.original_title or detect.parse(track.title).base_title,
            original_artist=record.original_artist, identity=record.identity_source,
            established=record.identity_source not in (None, "none"), candidate=cands.get(track.id),
            confidence=cand.confidence if cand is not None else None,
            confirmed=record.confirmed_by_id is not None and cand is not None and record.candidate_recording_id == cand.recording_id,
            availability=available.get(cand.recording_id, "unknown") if cand is not None else None,
            wishlist=wished.get(track.id), earliest=_ref_out(record.earliest), best_known=_ref_out(record.best_known),
            direct_source=_ref_out(record.direct_source),
            evidence={k: v for k, v in (record.evidence or {}).items() if k != "parent"},
            last_searched_at=record.last_searched_at, updated_at=record.updated_at,
        ))  # fmt: skip
    return MissingOriginalsOut(items=items, total=page.total, counts=page.counts, limit=limit, offset=offset)


class MissingActionIn(Schema):
    track_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    action: Literal[
        "wishlist",
        "acquire",
        "find_source",
        "search",
        "dismiss",
        "confirm",
        "reject",
        "ignore",
        "unignore",
        "always",
    ]


class MissingActionResult(Schema):
    track_id: uuid.UUID
    ok: bool
    status: str | None
    message: str | None


@router.post("/library/missing-originals/actions", response_model=Items[MissingActionResult])
def missing_originals_action(body: MissingActionIn, db: DB, user: Viewer) -> Items[MissingActionResult]:
    """One action on several missing originals; each succeeds or fails on its own. ``wishlist``, ``find_source``
    (look for an authorized source) and ``dismiss`` (for you) need ``library.stream``; ``acquire`` and ``always``
    ``acquisition.request``; ``confirm``, ``reject`` (for everyone), ``ignore`` and ``unignore`` ``metadata.edit``;
    ``search`` searches the services again (at most 20 at a time)."""
    from sonara.services.external_discovery import missing

    return Items(items=[MissingActionResult(**r) for r in missing.act(db, user, body.track_ids, body.action)])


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
