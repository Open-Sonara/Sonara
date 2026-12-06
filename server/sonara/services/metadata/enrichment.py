"""MusicBrainz enrichment and Cover Art Archive artwork.

For each track the worker finds the MusicBrainz recording:

1. by the recording id in the file's tags (``recording_id``, verified),
2. by ISRC (``isrc``, verified when the recording also fits title/artist/duration),
3. by searching title and artist (``search``): the best result is applied when it reaches the automatic
   threshold, kept for review when it lands in the review band, and otherwise recorded as not found.

The match is stored as the track's ``musicbrainz`` source; effective values follow the precedence rules
(verified matches rank as ``authoritative``, search matches as ``enrichment``) and locked fields never
change. The release is chosen to keep an album together: the album's existing release first, then a
release with the same title and track count, then a deterministic tie-break.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import Album, Artist, Artwork, Track, TrackEnrichment, TrackSource, User
from sonara.providers.metadata import lastfm
from sonara.providers.metadata import musicbrainz as mb
from sonara.services import matching, service_keys
from sonara.services.library import artwork as artwork_service
from sonara.services.library.catalog import CatalogCache, prune_entities, resolve_and_apply, role_ids
from sonara.services.library.text import fold
from sonara.services.metadata import editor, history, sources

logger = logging.getLogger(__name__)

PROVIDER = "musicbrainz"
LASTFM = "lastfm"
VARIOUS_ARTISTS_ID = "89ad4ac3-39f7-470e-963a-56509c546377"
_FEAT = ("feat", "ft.", "featuring", "with ")
_RUNNER_LOCK = "mb:runner"
_NO_COVER = "caa:none:"


@dataclass(slots=True)
class Config:
    musicbrainz: bool
    lastfm: bool
    lastfm_key: str | None
    cover_art: bool
    prefer_embedded_artwork: bool
    refresh_days: int
    thresholds: matching.Thresholds
    contact: str | None


def config(db: Session) -> Config:
    from sonara.services.imports.service import thresholds
    from sonara.services.settings import BackgroundSettings, LibrarySettings, get_group

    enrichment = get_group(db, "library", LibrarySettings).enrichment
    background = get_group(db, "background", BackgroundSettings)
    key = service_keys.get("lastfm_api_key")
    return Config(
        musicbrainz=enrichment.enabled and "musicbrainz" in enrichment.providers,
        lastfm=bool(key) and enrichment.enabled and "lastfm" in enrichment.providers,
        lastfm_key=key,
        cover_art=enrichment.enabled
        and enrichment.fetch_artwork
        and "coverartarchive" in enrichment.providers,
        prefer_embedded_artwork=enrichment.prefer_embedded_artwork,
        refresh_days=background.metadata_refresh_days,
        thresholds=thresholds(db),
        contact=service_keys.get("musicbrainz_contact"),
    )


# --- matching -------------------------------------------------------------------------------------------------


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _embedded(db: Session, track_id: uuid.UUID, source: str = "embedded") -> dict[str, Any]:
    row = db.get(TrackSource, (track_id, source))
    return dict(row.values or {}) if row else {}


def track_ref(db: Session, track: Track) -> matching.TrackRef:
    names = list(db.scalars(select(Artist.name).where(Artist.id.in_(role_ids(track, "primary"))))) or []
    album = db.get(Album, track.album_id) if track.album_id else None
    embedded = _embedded(db, track.id)
    return matching.TrackRef(
        title=track.title,
        artists=tuple(names),
        album=album.title if album else None,
        duration_ms=track.duration_ms,
        isrc=track.isrc,
        # A recording recognized by its fingerprint is as good as one named in the tags.
        musicbrainz_recording_id=embedded.get("mb_recording_id")
        or _embedded(db, track.id, "recognition").get("mb_recording_id"),
        explicit=track.explicit,
    )


def _split_credits(credits: list[mb.Credit]) -> tuple[list[mb.Credit], list[mb.Credit]]:
    """Primary credits, then those after a "feat." join phrase."""
    primary: list[mb.Credit] = []
    featured: list[mb.Credit] = []
    target = primary
    for credit in credits:
        target.append(credit)
        if any(marker in credit.joinphrase.lower() for marker in _FEAT):
            target = featured
    return primary or credits[:1], featured


def pick_release(rec: mb.Recording, album: str | None, *, prefer_id: str | None = None,
                 track_total: int | None = None) -> mb.ReleaseRef | None:  # fmt: skip
    if not rec.releases:
        return None
    if prefer_id:
        for release in rec.releases:
            if release.id == prefer_id:
                return release
    album_key = fold(matching.core_title(album)) if album else None

    def rank(r: mb.ReleaseRef) -> tuple[int, int, int, int, int, str, str]:
        same_title = bool(album_key) and fold(matching.core_title(r.title)) == album_key
        return (
            0 if same_title else 1,
            0 if track_total and r.track_count == track_total else 1,
            0 if (r.status or "").lower() == "official" else 1,
            0 if not r.secondary_types else 1,
            0 if (r.primary_type or "").lower() == "album" else 1,
            r.date or "9999",
            r.id,
        )

    return sorted(rec.releases, key=rank)[0]


def _candidate(rec: mb.Recording, release: mb.ReleaseRef | None, isrc: str | None) -> matching.Candidate:
    primary, _ = _split_credits(rec.credits)
    return matching.Candidate(
        title=rec.title,
        artists=[c.name for c in primary] + [c.name for c in rec.credits if c not in primary],
        album=release.title if release else None,
        duration_ms=rec.length_ms,
        isrc=isrc
        if isrc and isrc.upper() in {i.upper() for i in rec.isrcs}
        else (rec.isrcs[0] if rec.isrcs else None),
        musicbrainz_recording_id=rec.id,
    )


@dataclass(slots=True)
class Scored:
    recording: mb.Recording
    release: mb.ReleaseRef | None
    score: matching.MatchScore

    def summary(self) -> dict[str, Any]:
        r = self.release
        return {
            "recording_id": self.recording.id,
            "title": self.recording.title,
            "artist": "".join(c.name + c.joinphrase for c in self.recording.credits).strip(),
            "length_ms": self.recording.length_ms,
            "isrcs": self.recording.isrcs[:5],
            "release_id": r.id if r else None,
            "album": r.title if r else None,
            "date": r.date if r else None,
            "country": r.country if r else None,
            "track_number": r.track_number if r else None,
            "disc_number": r.disc_number if r else None,
            "release_type": " + ".join(filter(None, [r.primary_type, *r.secondary_types])) if r else None,
            "score": self.score.score,
            "factors": self.score.factors,
        }


def _score_all(ref: matching.TrackRef, recordings: list[mb.Recording], *, prefer_release: str | None,
               track_total: int | None) -> list[Scored]:  # fmt: skip
    out = []
    for rec in recordings:
        release = pick_release(rec, ref.album, prefer_id=prefer_release, track_total=track_total)
        out.append(Scored(rec, release, matching.score(ref, _candidate(rec, release, ref.isrc))))
    return sorted(out, key=lambda s: -s.score.score)


@dataclass(slots=True)
class Outcome:
    status: str  # matched | review | no_match
    method: str | None = None
    verified: bool = False
    best: Scored | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)


def find_match(db: Session, track: Track, cfg: Config) -> Outcome:
    ref = track_ref(db, track)
    album = db.get(Album, track.album_id) if track.album_id else None
    prefer = str(album.musicbrainz_release_id) if album and album.musicbrainz_release_id else None
    prefer = prefer or _embedded(db, track.id).get("mb_release_id")
    track_total = album.total_tracks if album else None

    mbid = _uuid(ref.musicbrainz_recording_id)
    if mbid is not None:
        rec = mb.lookup_recording(str(mbid), contact=cfg.contact)
        if rec is not None:
            scored = _score_all(ref, [rec], prefer_release=prefer, track_total=track_total)[0]
            scored.score = matching.MatchScore(100, {"identifier": "musicbrainz"})
            return Outcome("matched", "recording_id", True, scored)

    if ref.isrc:
        by_isrc = _score_all(ref, mb.lookup_isrc(ref.isrc, contact=cfg.contact), prefer_release=prefer,
                             track_total=track_total)  # fmt: skip
        if by_isrc and by_isrc[0].score.score >= cfg.thresholds.review:
            return Outcome("matched", "isrc", True, by_isrc[0])

    if not ref.title or not ref.artists:
        return Outcome("no_match")
    found = _score_all(ref, mb.search_recordings(matching.core_title(ref.title) or ref.title, ref.artists[0],
                                                 contact=cfg.contact), prefer_release=prefer, track_total=track_total)  # fmt: skip
    summaries = [s.summary() for s in found[:5]]
    if found and found[0].score.score >= cfg.thresholds.auto:
        return Outcome("matched", "search", False, found[0], summaries)
    if found and found[0].score.score >= cfg.thresholds.review:
        return Outcome("review", "search", False, found[0], summaries)
    return Outcome("no_match", "search", False, None, summaries[:3])


def _album_type(primary: str | None, secondary: list[str]) -> str | None:
    lowered = {s.lower() for s in secondary}
    for name in ("compilation", "soundtrack", "live", "remix"):
        if name in lowered:
            return name
    return {"album": "album", "single": "single", "ep": "ep"}.get(
        (primary or "").lower(), "other" if primary else None
    )


def _year(date: str | None) -> int | None:
    return int(date[:4]) if date and date[:4].isdigit() else None


def values_from(rec: mb.Recording, release: mb.ReleaseRef | None, info: mb.ReleaseInfo | None,
                isrc: str | None) -> dict[str, Any]:  # fmt: skip
    primary, featured = _split_credits(rec.credits)
    values: dict[str, Any] = {
        "title": rec.title,
        "artists": [c.name for c in primary],
        "mb_artist_ids": [c.artist_id for c in primary if c.artist_id],
        "featured_artists": [c.name for c in featured],
        "mb_recording_id": rec.id,
        "isrc": isrc
        if isrc and isrc.upper() in {i.upper() for i in rec.isrcs}
        else (rec.isrcs[0] if rec.isrcs else None),
        "original_year": _year(info.first_release_date if info else None) or _year(rec.first_release_date),
    }
    if len(values["mb_artist_ids"]) != len(values["artists"]):
        values["mb_artist_ids"] = []
    if release is not None:
        album_primary, _ = _split_credits(info.credits if info and info.credits else release.credits)
        various = any(c.artist_id == VARIOUS_ARTISTS_ID for c in album_primary)
        secondary = info.secondary_types if info else release.secondary_types
        values.update({
            "album": release.title,
            "album_artists": [c.name for c in album_primary] or [c.name for c in primary],
            "mb_release_id": release.id,
            "mb_release_group_id": (info.release_group_id if info else None) or release.release_group_id,
            "compilation": True if various or "Compilation" in secondary else None,
            "track_number": release.track_number,
            "disc_number": release.disc_number,
            "track_total": release.track_count,
            "disc_total": release.disc_count,
            "date": (info.date if info else None) or release.date,
            "year": _year((info.date if info else None) or release.date),
            "album_type": _album_type(info.primary_type if info else release.primary_type, secondary),
        })  # fmt: skip
        if info is not None:
            values["label"] = info.labels[0] if info.labels else None
            values["language"] = info.language
    values["tags"] = [name for name, count in rec.tags if count > 0][:15]  # folksonomy; may name moods
    genres = [name for name, count in rec.genres if count > 0]
    if info is not None:
        genres += [name for name, count in info.genres if count > 0 and name not in genres]
    values["genres"] = genres[:8]
    return {k: v for k, v in values.items() if v is not None and v != [] and v != ""}


# --- applying ---------------------------------------------------------------------------------------------------


def _state(db: Session, track_id: uuid.UUID, provider: str = PROVIDER) -> TrackEnrichment:
    db.execute(insert(TrackEnrichment).values(track_id=track_id, provider=provider).on_conflict_do_nothing())
    state = db.get(TrackEnrichment, (track_id, provider))
    assert state is not None
    return state


def _apply(db: Session, track: Track, scored: Scored, *, verified: bool, cfg: Config, actor: User | None,
           method: str) -> None:  # fmt: skip
    info = mb.lookup_release(scored.release.id, contact=cfg.contact) if scored.release else None
    rec = scored.recording
    if method in ("search", "isrc") and not rec.genres:
        rec = mb.lookup_recording(rec.id, contact=cfg.contact) or rec  # search/ISRC results carry no genres
        rec.releases = scored.recording.releases
    before = editor.track_snapshot(db, track)
    old_album, old_artists = (
        track.album_id,
        set(role_ids(track, "primary")) | set(role_ids(track, "featured")),
    )
    sources.save_source(
        db, track.id, PROVIDER, values_from(rec, scored.release, info, track.isrc), verified=verified
    )
    resolve_and_apply(db, track, cache=CatalogCache())
    db.flush()
    db.expire(track, ["album"])
    after = editor.track_snapshot(db, track)
    changed = [name for name in editor.TRACK_FIELDS if before[name] != after[name]]
    if changed:
        change_set = history.new_change_set(db, actor, action="enrich", entity_type="track", source=f"provider:{PROVIDER}",
                                            undoable=False, summary=f"MusicBrainz details for “{track.title}”")  # fmt: skip
        locks = history.locked_fields(db, "track", track.id)
        for name in changed:
            history.record(db, change_set, "track", track.id, name, before[name], after[name],
                           old_locked=name in locks, new_locked=name in locks)  # fmt: skip
        history.finish(db, change_set)
    current = set(role_ids(track, "primary")) | set(role_ids(track, "featured"))
    prune_entities(db, album_ids=[old_album] if old_album and old_album != track.album_id else [],
                   artist_ids=list(old_artists - current))  # fmt: skip
    if cfg.cover_art and info is not None:
        fetch_cover(db, track, info, cfg)
    from sonara.services import hooks

    hooks.emit(
        db, "track.metadata_updated", {"track_id": str(track.id), "source": "musicbrainz", "fields": changed}
    )


def fetch_cover(db: Session, track: Track, info: mb.ReleaseInfo, cfg: Config) -> bool:
    album = db.get(Album, track.album_id) if track.album_id else None
    if album is None or (info.has_front_cover is False and not info.release_group_id):
        return False
    if "artwork" in history.locked_fields(db, "album", album.id):
        return False
    current = db.get(Artwork, album.artwork_id) if album.artwork_id else None
    if (
        current is not None
        and current.source not in artwork_service.FALLBACK_SOURCES  # a video thumbnail standing in
        and (cfg.prefer_embedded_artwork or current.source in ("cover_art_archive", "user"))
    ):
        return False
    redis = get_redis()
    if redis.get(_NO_COVER + info.id):
        return False
    data = mb.front_cover(info.id, info.release_group_id, contact=cfg.contact)
    if not data:
        redis.set(_NO_COVER + info.id, "1", ex=7 * 86400)
        return False
    try:
        art = artwork_service.store_image(db, data, source="cover_art_archive")
    except artwork_service.InvalidImage:
        redis.set(_NO_COVER + info.id, "1", ex=7 * 86400)
        return False
    album.artwork_id = art.id
    db.flush()
    return True


def enrich_track(db: Session, track: Track, cfg: Config, *, actor: User | None = None) -> TrackEnrichment:
    """Find and apply the MusicBrainz match for one track (network calls happen here)."""
    state = _state(db, track.id)
    state.attempted_at = utcnow()
    state.attempts += 1
    try:
        outcome = find_match(db, track, cfg)
    except mb.Unavailable as exc:
        state.status, state.last_error = "error", str(exc)
        state.next_attempt_at = utcnow() + timedelta(hours=min(24, 2 ** min(state.attempts, 5)))
        raise
    except mb.MusicBrainzError as exc:
        state.status, state.last_error = "error", str(exc)
        state.next_attempt_at = utcnow() + timedelta(days=1)
        return state
    state.last_error = None
    state.method = outcome.method
    state.candidates = outcome.candidates
    best = outcome.best
    state.score = best.score.score if best else None
    if outcome.status == "matched" and best is not None:
        _apply(
            db,
            track,
            best,
            verified=outcome.verified,
            cfg=cfg,
            actor=actor,
            method=outcome.method or "search",
        )
        state.status = "matched"
        state.recording_id = _uuid(best.recording.id)
        state.release_id = _uuid(best.release.id) if best.release else None
        state.next_attempt_at = utcnow() + timedelta(days=cfg.refresh_days)
    elif outcome.status == "review":
        state.status = "review"
        state.next_attempt_at = None  # waits for a person
    else:
        state.status = "no_match"
        state.next_attempt_at = utcnow() + timedelta(days=cfg.refresh_days)
    state.attempts = 0
    db.flush()
    return state


def enrich_lastfm(db: Session, track: Track, cfg: Config) -> TrackEnrichment:
    """Fetch Last.fm tags for one track and re-classify its genres and moods."""
    from sonara.services.metadata import categories, genres

    state = _state(db, track.id, LASTFM)
    previous = (state.attempted_at, state.attempts)
    state.attempted_at = utcnow()
    state.attempts += 1
    artists = list(db.scalars(select(Artist.name).where(Artist.id.in_(role_ids(track, "primary")))))
    if not artists or not cfg.lastfm_key:
        state.status, state.next_attempt_at = "no_match", utcnow() + timedelta(days=cfg.refresh_days)
        return state
    try:
        tags, scope = lastfm.top_tags(
            artists[0], matching.core_title(track.title) or track.title, cfg.lastfm_key
        )
    except lastfm.ProRequired:
        # Nothing is wrong with this track: the key's owner needs Last.fm Pro (error 33). It stays due, untouched,
        # for when lookups work again; Settings → Integrations → API keys says why they stopped.
        state.attempted_at, state.attempts = previous
        raise
    except lastfm.Unavailable as exc:
        state.status, state.last_error = "error", str(exc)
        state.next_attempt_at = utcnow() + timedelta(hours=min(24, 2 ** min(state.attempts, 5)))
        raise
    strong = [t for t in tags if t.count >= 10][:30]
    if strong:
        sources.save_source(db, track.id, LASTFM, {
            "tags": [t.name for t in strong],
            "genres": [t.name for t in strong if t.count >= 25],
            "tag_weights": {t.name: t.count for t in strong},
            "tag_scope": scope,
        })  # fmt: skip
    else:
        db.execute(delete(TrackSource).where(TrackSource.track_id == track.id, TrackSource.source == LASTFM))
    genres.classify_tracks(db, [track.id])
    categories.classify_tracks(db, [track.id])
    state.status = "matched" if strong else "no_match"
    state.method, state.score, state.last_error, state.attempts = scope if strong else None, None, None, 0
    state.next_attempt_at = utcnow() + timedelta(days=cfg.refresh_days)
    db.flush()
    return state


# --- manual actions ---------------------------------------------------------------------------------------------


def get_state(db: Session, track_id: uuid.UUID) -> TrackEnrichment | None:
    return db.get(TrackEnrichment, (track_id, PROVIDER))


def search(db: Session, track: Track, *, title: str | None, artist: str | None) -> list[dict[str, Any]]:
    cfg = config(db)
    ref = track_ref(db, track)
    query_title = (title or matching.core_title(ref.title) or ref.title).strip()
    query_artist = (artist or (ref.artists[0] if ref.artists else "")).strip() or None
    if not query_title:
        raise ValidationFailed({"title": ["enter a title to search for"]})
    album = db.get(Album, track.album_id) if track.album_id else None
    found = _score_all(ref, mb.search_recordings(query_title, query_artist, contact=cfg.contact),
                       prefer_release=str(album.musicbrainz_release_id) if album and album.musicbrainz_release_id else None,
                       track_total=album.total_tracks if album else None)  # fmt: skip
    return [s.summary() for s in found[:10]]


def apply_choice(db: Session, user: User, track: Track, recording_id: uuid.UUID,
                 release_id: uuid.UUID | None) -> TrackEnrichment:  # fmt: skip
    """A person picked the recording (and optionally the release): apply it as verified."""
    cfg = config(db)
    rec = mb.lookup_recording(str(recording_id), contact=cfg.contact)
    if rec is None:
        raise NotFound("MusicBrainz has no recording with that id.")
    ref = track_ref(db, track)
    album = db.get(Album, track.album_id) if track.album_id else None
    release = None
    if release_id is not None:
        release = next((r for r in rec.releases if r.id == str(release_id)), None)
        if release is None:
            raise ValidationFailed({"release_id": ["that release does not contain this recording"]})
    else:
        prefer = str(album.musicbrainz_release_id) if album and album.musicbrainz_release_id else None
        release = pick_release(
            rec, ref.album, prefer_id=prefer, track_total=album.total_tracks if album else None
        )
    scored = Scored(rec, release, matching.MatchScore(100, {"identifier": "musicbrainz", "chosen": True}))
    state = _state(db, track.id)
    _apply(db, track, scored, verified=True, cfg=cfg, actor=user, method="manual")
    state.status, state.method, state.score = "matched", "manual", 100
    state.recording_id, state.release_id = _uuid(rec.id), _uuid(release.id) if release else None
    state.candidates, state.last_error, state.attempted_at = [], None, utcnow()
    state.next_attempt_at = utcnow() + timedelta(days=cfg.refresh_days)
    db.flush()
    return state


def reject(db: Session, track: Track) -> TrackEnrichment:
    """Forget the MusicBrainz match and don't look this track up automatically again."""
    db.execute(delete(TrackSource).where(TrackSource.track_id == track.id, TrackSource.source == PROVIDER))
    resolve_and_apply(db, track, cache=CatalogCache())
    state = _state(db, track.id)
    state.status, state.method, state.score = "rejected", None, None
    state.recording_id = state.release_id = None
    state.candidates, state.next_attempt_at = [], None
    db.flush()
    return state


def flag_for_review(db: Session, track: Track) -> TrackEnrichment:
    """Put a track in the metadata review queue (Metadata → Review → MusicBrainz matches) for a person to check:
    its earlier suggestions stay, and the reviewer can search MusicBrainz, choose a match or reject. Nothing about
    the track changes, and it isn't looked up automatically again until someone decides."""
    state = _state(db, track.id)
    state.status, state.next_attempt_at = "review", None
    db.flush()
    return state


def request_refresh(db: Session, track_ids: list[uuid.UUID]) -> int:
    """Queue tracks for a new lookup at the next run (also un-rejects them)."""
    for track_id in track_ids:
        _state(db, track_id)
    result = db.execute(
        update(TrackEnrichment)
        .where(in_values(TrackEnrichment.track_id, track_ids), TrackEnrichment.provider == PROVIDER)
        .values(next_attempt_at=utcnow(), status="pending")
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def mark_stale(db: Session, track_id: uuid.UUID) -> None:
    """The file's identifying tags changed: look it up again soon (unless a person chose the match)."""
    db.execute(
        update(TrackEnrichment)
        .where(
            TrackEnrichment.track_id == track_id,
            TrackEnrichment.provider == PROVIDER,
            or_(TrackEnrichment.method.is_(None), TrackEnrichment.method != "manual"),
        )
        .values(next_attempt_at=utcnow(), status="pending")
    )


def status_counts(db: Session, provider: str = PROVIDER) -> dict[str, int]:
    counts = {s: int(n) for s, n in db.execute(
        select(TrackEnrichment.status, func.count()).where(TrackEnrichment.provider == provider)
        .group_by(TrackEnrichment.status)
    )}  # fmt: skip
    never = db.scalar(
        select(func.count())
        .select_from(Track)
        .outerjoin(
            TrackEnrichment, and_(TrackEnrichment.track_id == Track.id, TrackEnrichment.provider == provider)
        )
        .where(Track.available.is_(True), TrackEnrichment.track_id.is_(None))
    )
    counts["pending"] = counts.get("pending", 0) + int(never or 0)
    return counts


def review_queue(db: Session, *, limit: int, offset: int) -> tuple[list[tuple[Track, TrackEnrichment]], int]:
    base = (
        select(Track, TrackEnrichment)
        .join(TrackEnrichment, TrackEnrichment.track_id == Track.id)
        .where(TrackEnrichment.provider == PROVIDER, TrackEnrichment.status == "review")
    )
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = db.execute(
        base.order_by(TrackEnrichment.score.desc().nulls_last(), Track.id).limit(limit).offset(offset)
    )
    return [(t, e) for t, e in rows.all()], int(total)


# --- the background runner -------------------------------------------------------------------------------------


def due_track_ids(db: Session, limit: int, provider: str = PROVIDER) -> list[uuid.UUID]:
    joined = and_(TrackEnrichment.track_id == Track.id, TrackEnrichment.provider == provider)
    return list(
        db.scalars(
            select(Track.id)
            .outerjoin(TrackEnrichment, joined)
            .where(
                Track.available.is_(True),
                or_(
                    TrackEnrichment.track_id.is_(None),
                    and_(TrackEnrichment.status != "rejected", TrackEnrichment.next_attempt_at <= utcnow()),
                ),
            )
            .order_by(TrackEnrichment.next_attempt_at.nulls_first(), Track.added_at.desc())
            .limit(limit)
        )
    )


def run_pending(*, max_tracks: int = 300, budget_s: float = 540.0) -> dict[str, int]:
    """Enrich due tracks one at a time (MusicBrainz allows ~1 request/second). One runner at a time."""
    redis = get_redis()
    if not redis.set(_RUNNER_LOCK, "1", nx=True, ex=int(budget_s) + 120):
        return {"skipped": 1}
    counts: dict[str, int] = {}
    started = time.monotonic()
    session_factory = get_sessionmaker()
    try:
        with session_factory() as db:
            cfg = config(db)
            if not cfg.musicbrainz and not cfg.lastfm:
                return {"disabled": 1}
            ids = due_track_ids(db, max_tracks) if cfg.musicbrainz else []
            # Error 33 (the key's owner needs Last.fm Pro): no Last.fm lookups for a day
            paused = cfg.lastfm and lastfm.pro_required()
            if paused:
                counts["lastfm_pro_required"] = 1
            lastfm_ids = due_track_ids(db, max_tracks, LASTFM) if cfg.lastfm and not paused else []
        for track_id in ids:
            if time.monotonic() - started > budget_s:
                break
            with session_factory() as db:
                track = db.get(Track, track_id)
                if track is None:
                    continue
                try:
                    state = enrich_track(db, track, cfg)
                    db.commit()
                    counts[state.status] = counts.get(state.status, 0) + 1
                except mb.Unavailable:
                    db.commit()  # keep the error state and back off; stop this run
                    counts["unavailable"] = counts.get("unavailable", 0) + 1
                    break
                except Exception:
                    logger.exception("enrichment failed", extra={"track_id": str(track_id)})
                    db.rollback()
                    with session_factory() as fresh:
                        state = _state(fresh, track_id)
                        state.status, state.last_error = "error", "unexpected error"
                        state.next_attempt_at = utcnow() + timedelta(days=1)
                        fresh.commit()
                    counts["error"] = counts.get("error", 0) + 1
        for track_id in lastfm_ids:
            if time.monotonic() - started > budget_s:
                break
            with session_factory() as db:
                track = db.get(Track, track_id)
                if track is None:
                    continue
                try:
                    state = enrich_lastfm(db, track, cfg)
                    db.commit()
                    key = f"lastfm_{state.status}"
                    counts[key] = counts.get(key, 0) + 1
                except lastfm.ProRequired:
                    db.rollback()  # the track stays due as it was
                    counts["lastfm_pro_required"] = 1
                    break
                except lastfm.Unavailable:
                    db.commit()
                    counts["lastfm_unavailable"] = counts.get("lastfm_unavailable", 0) + 1
                    break
                except lastfm.LastfmError as exc:
                    db.rollback()
                    logger.warning("Last.fm lookups stopped", extra={"reason": str(exc)})
                    counts["lastfm_error"] = counts.get("lastfm_error", 0) + 1
                    break
        if counts.get("matched") or counts.get("lastfm_matched"):
            from sonara.services.discovery.smart import mark_dirty

            with session_factory() as db:
                mark_dirty(db)
                db.commit()
    finally:
        redis.delete(_RUNNER_LOCK)
    if counts:
        logger.info("enrichment run finished", extra=counts)
    return counts
