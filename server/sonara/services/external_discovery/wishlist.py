"""The discovery wishlist: music someone wants in their library, followed until it arrives.

States: ``interested`` → (``searching`` →) ``source_available`` → ``awaiting_approval`` / ``queued`` →
``processing`` → ``added``; or ``unavailable`` (no authorized source) or ``dismissed``.

Finding a source runs in the background (``searching`` is real: the worker searches, the list polls). It looks
among the acquisition providers (see :mod:`finding`), keeps every close hit as an alternative, and the entry becomes
``source_available`` only when one of them may really be acquired (an administrator's grant covers it and the
service allows the download). Acquiring goes through the acquisition engine, so authorized sources, approvals,
duplicate checks and, for automatic requests, the storage quota apply.

Entries resolve on their own when matching music reaches the library: right away when a download or the inbox
imports a track, after a scan that added tracks, and every ten minutes. Playlist slots that name an external
recording fill in the same way.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, String, Uuid, and_, bindparam, column, func, or_, select, tuple_, values
from sqlalchemy import update as sql_update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import DownloadJob, ExternalRecording, Playlist, PlaylistEntry, Track, User, WishlistItem
from sonara.services.library.text import search_key

logger = logging.getLogger(__name__)
OPEN = (
    "interested",
    "searching",
    "source_available",
    "awaiting_approval",
    "queued",
    "processing",
    "unavailable",
)
JOB_STATES = {"queued": "queued", "awaiting_approval": "awaiting_approval", "running": "processing",
              "downloading": "processing", "importing": "processing", "retrying": "queued",
              "resolving": "processing", "verifying": "processing"}  # fmt: skip
SEARCH_STALE = timedelta(minutes=15)


def get(db: Session, user: User, item_id: uuid.UUID) -> WishlistItem:
    item = db.get(WishlistItem, item_id)
    if item is None or item.user_id != user.id:
        raise NotFound("Wishlist entry not found.")
    return item


def list_items(db: Session, user: User, status: str | None = None) -> list[WishlistItem]:
    query = select(WishlistItem).where(WishlistItem.user_id == user.id)
    if status:
        query = query.where(WishlistItem.status == status)
    return list(db.scalars(query.order_by(WishlistItem.created_at.desc()).limit(1000)))


def add(db: Session, user: User, *, recording_id: uuid.UUID | None = None, title: str | None = None,
        artists: list[str] | None = None, album: str | None = None, origin: str = "discovery",
        related_track_id: uuid.UUID | None = None, note: str | None = None,
        missing_recording_id: uuid.UUID | None = None, duration_ms: int | None = None,
        isrc: str | None = None) -> WishlistItem:  # fmt: skip
    """Add a recording found by discovery, or something typed in by hand. Phase 35: ``origin="collection"`` entries
    point at the shared missing recording they ask for (``missing_recording_id``)."""
    from sonara.models import DiscoveryCandidate

    if recording_id is not None:
        rec = db.get(ExternalRecording, recording_id)
        if rec is None:
            raise NotFound("Recording not found.")
        existing = db.scalar(
            select(WishlistItem).where(WishlistItem.user_id == user.id, WishlistItem.recording_id == rec.id)
        )
        if existing is not None:
            if existing.status == "dismissed":
                existing.status = "interested"
                db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
                    DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.recording_id == rec.id,
                    DiscoveryCandidate.status == "new").values(status="wishlisted"))  # fmt: skip
            return existing
        item = WishlistItem(user_id=user.id, recording_id=rec.id, title=rec.title, artists=list(rec.artists),
                            album=rec.album, duration_ms=rec.duration_ms, isrc=rec.isrc, origin=origin,
                            related_track_id=related_track_id, note=note, title_key=_title_key(rec.title))  # fmt: skip
        db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
            DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.recording_id == rec.id).values(status="wishlisted"))  # fmt: skip
    else:
        if not title or not title.strip() or not artists or not any(a.strip() for a in artists):
            raise ValidationFailed({"title": ["a title and an artist"]})
        item = WishlistItem(user_id=user.id, title=title.strip()[:500], artists=[a.strip()[:300] for a in artists if a.strip()][:10],
                            album=(album or None) and album.strip()[:500], origin="manual" if origin == "discovery" else origin,
                            note=note, missing_recording_id=missing_recording_id, duration_ms=duration_ms,
                            isrc=isrc, title_key=_title_key(title))  # fmt: skip
    db.add(item)
    db.flush()
    resolve(db, item)
    _changed(db, item)
    return item


def update(db: Session, item: WishlistItem, fields: dict[str, Any]) -> WishlistItem:
    from sonara.models import DiscoveryCandidate

    if "note" in fields:
        item.note = (fields["note"] or None) and str(fields["note"])[:2000]
    if fields.get("status") in ("dismissed", "interested"):
        item.status = fields["status"]
        if item.recording_id is not None:
            # Discover's "On your wishlist" follows the entry.
            before, after = ("wishlisted", "new") if item.status == "dismissed" else ("new", "wishlisted")
            db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
                DiscoveryCandidate.user_id == item.user_id, DiscoveryCandidate.recording_id == item.recording_id,
                DiscoveryCandidate.status == before).values(status=after))  # fmt: skip
    db.flush()
    _changed(db, item)
    return item


def remove(db: Session, item: WishlistItem) -> None:
    from sonara.models import DiscoveryCandidate

    if item.recording_id is not None:
        db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
            DiscoveryCandidate.user_id == item.user_id, DiscoveryCandidate.recording_id == item.recording_id,
            DiscoveryCandidate.status == "wishlisted").values(status="new"))  # fmt: skip
    db.delete(item)
    db.flush()
    _changed(db, item)


def _ref(item: WishlistItem) -> Any:
    from sonara.services import matching

    return matching.TrackRef(title=item.title, artists=tuple(item.artists), album=item.album,
                             duration_ms=item.duration_ms, isrc=item.isrc)  # fmt: skip


def resolve(db: Session, item: WishlistItem) -> bool:
    """Mark the entry added when the library has it (ISRC or a confident match)."""
    from sonara.services import matching

    if item.status in ("added", "dismissed"):
        return item.status == "added"
    found = None
    if item.isrc:
        # the same ISRC on another version (a nightcore edit tagged with the original's code) is not this entry
        by_isrc = list(db.scalars(select(Track.id).where(Track.isrc == item.isrc, Track.available.is_(True))
                                  .order_by(Track.id).limit(10)))  # fmt: skip
        same = same_version(db, item.title, by_isrc) if by_isrc else {}
        found = next((track_id for track_id in by_isrc if same.get(track_id)), None)
    if found is None:
        result = matching.match(db, _ref(item), matching.Thresholds())
        best = result.best[0] if result.decision == "auto" and result.best is not None else None
        if best is not None and same_version(db, item.title, [best]).get(best, False):
            found = best
    if found is None:
        return False
    _mark_added(db, item, found)
    return True


def _mark_added(db: Session, item: WishlistItem, track_id: uuid.UUID) -> None:
    """The entry's music is in the library now (``track_id``)."""
    item.track_id, item.status, item.resolved_at, item.message = track_id, "added", utcnow(), None
    if item.recording_id is not None:
        rec = db.get(ExternalRecording, item.recording_id)
        if rec is not None:
            rec.local_track_id, rec.matched_at = track_id, utcnow()
    _arrived(db, item)
    _collection_arrived(db, item)
    db.flush()
    _changed(db, item)


# --- finding sources ------------------------------------------------------------------------------------------


def find_source(db: Session, user: User, item: WishlistItem) -> WishlistItem:
    """Start looking for the recording among the acquisition providers (in the background)."""
    from sonara.worker import dispatch

    if item.status in ("added", "dismissed"):
        raise Conflict("This entry is closed.")
    if item.status in ("awaiting_approval", "queued", "processing"):
        raise Conflict("It is already on its way.")
    if item.status != "searching":
        item.status, item.message = "searching", None
        dispatch.enqueue_after_commit(db, "wishlist.find_source", queue="default", item_id=str(item.id))
    db.flush()
    return item


def search_now(db: Session, item: WishlistItem, *, any_source: bool | None = None) -> WishlistItem:
    """Search the providers and record what was found (the worker's half of ``find_source``). ``any_source``
    None: as the entry's owner may (:func:`acquisition.admin_any_source`); False: only authorized sources count."""
    from sonara.services import acquisition
    from sonara.services.external_discovery import finding

    if any_source is None:
        any_source = acquisition.admin_any_source(db, db.get(User, item.user_id))
    try:
        candidates, problems = finding.find(db, title=item.title, artists=list(item.artists), album=item.album,
                                            duration_ms=item.duration_ms, any_source=any_source)  # fmt: skip
    except Exception as exc:  # a provider bug must not leave the entry "searching"
        logger.exception("wishlist source search failed", extra={"item": str(item.id)})
        item.status, item.message, item.searched_at = (
            "unavailable",
            f"Searching failed: {type(exc).__name__}",
            utcnow(),
        )
        db.flush()
        return item
    item.source_candidates, item.searched_at = candidates, utcnow()
    best = finding.best_authorized(candidates)
    if best is not None:
        previous = item.source_url
        item.status, item.source_url = "source_available", str(best["url"])
        item.message = f"{best.get('title')} ({best.get('channel') or best.get('provider_name')}, {best.get('provider_name')})"[
            :500
        ]
        if previous != item.source_url:
            from sonara.services import hooks

            hooks.emit(db, "source.discovered", {
                "wishlist_item_id": str(item.id), "title": item.title, "artists": list(item.artists or []),
                "provider": best.get("provider"), "source_title": best.get("title"), "channel": best.get("channel"),
                "url": item.source_url, "score": best.get("score"),
                "related_track_id": str(item.related_track_id) if item.related_track_id else None,
            }, user_id=item.user_id)  # fmt: skip
    else:
        item.status, item.source_url = "unavailable", None
        if candidates:
            names = ", ".join(dict.fromkeys(str(c["provider_name"]) for c in candidates))
            item.message = (f"Found on {names}, but no authorized source has it. An administrator can authorize "
                            "sources under Settings → Acquisition.")[:500]  # fmt: skip
        elif problems:
            item.message = (
                f"No source was found; some services couldn't be searched ({'; '.join(problems)})."[:500]
            )
        else:
            item.message = "No source was found."
    db.flush()
    return item


def run_find(item_id: uuid.UUID) -> str:
    """Worker: search for one entry that is still waiting for it."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        item = db.get(WishlistItem, item_id)
        if item is None or item.status != "searching":
            return "skipped"
        return search_now(db, item).status


def acquire(
    db: Session,
    user: User,
    item: WishlistItem,
    url: str | None = None,
    *,
    automatic: bool = False,
    strict_sources: bool = False,
    origin: dict[str, Any] | None = None,
    priority: int = 0,
    force_approval: bool = False,
) -> WishlistItem:
    """Request the recording from an authorized source (approvals and limits apply; for automatic requests also the
    storage quota). ``strict_sources``: an automation (Sonara Flow) asks, so the source is searched again among
    authorized sources only and the download never skips them (``acquisition.request(automatic=True)``).
    Phase 35: ``origin`` is kept on the download job (who asked: a collection, a workflow); ``priority`` orders it;
    ``force_approval`` makes it wait for approval (a collection's "request approval" mode). Automatic requests also
    count against Sonara Collections' shared limiter while its automatic acquisition is on."""
    from sonara.services import acquisition
    from sonara.services.external_discovery import finding, quota

    if not user.has_permission("acquisition.request"):
        raise Forbidden(
            "You do not have permission to request downloads.", details={"missing": ["acquisition.request"]}
        )
    if item.status in ("added", "dismissed"):
        raise Conflict("This entry is closed.")
    if automatic:
        problem = quota.problem(db)
        if problem:
            raise Conflict(problem, details={"reason": "quota"})
        from sonara.services.collections import limits as collection_limits

        problem = collection_limits.automatic_problem(db, user.id)
        if problem:
            raise Conflict(problem, details={"reason": "limit"})
    if url is None:
        if (
            strict_sources
            or item.source_url is None
            or finding.best_authorized(item.source_candidates or []) is None
        ):
            search_now(db, item, any_source=False if strict_sources else None)
        url = item.source_url
    if not url:
        raise Conflict(item.message or "No authorized source was found for it.")
    result = acquisition.request(
        db,
        user,
        url,
        title_hint=item.title,
        artist_hint=item.artists[0] if item.artists else None,
        automatic=strict_sources,
        origin=origin,
        priority=priority,
        force_approval=force_approval,
    )
    item.download_job_id, item.source_url = result.job.id, url
    item.automatic = item.automatic or automatic
    follow(db, item)
    return item


def follow(db: Session, item: WishlistItem) -> None:
    """Follow the download job behind an entry."""
    if item.download_job_id is None:
        return
    job = db.get(DownloadJob, item.download_job_id)
    if job is None:
        return
    if job.state in ("completed", "skipped") and job.result_track_id is not None:
        item.track_id, item.status, item.resolved_at, item.message = (
            job.result_track_id,
            "added",
            utcnow(),
            None,
        )
        _arrived(db, item)
        _collection_arrived(db, item)
    elif job.state in ("failed", "cancelled", "rejected"):
        item.status, item.message = (
            "unavailable",
            job.message or f"The download {job.state.replace('_', ' ')}.",
        )
    else:
        item.status = JOB_STATES.get(job.state, item.status)
    db.flush()
    _changed(db, item)


def _arrived(db: Session, item: WishlistItem) -> None:
    """The entry's recording reached the library: link it to the version it is the original of (or the original it
    is a version of), and look at the version's relationships again."""
    if item.related_track_id is None:
        return
    from sonara.services.external_discovery import originals
    from sonara.services.versions.service import request_detection

    originals.arrived(db, item)
    request_detection(db, [item.related_track_id])


def _collection_arrived(db: Session, item: WishlistItem) -> None:
    """Phase 35: an entry that asks for a collection's missing recording arrived: Sonara Collections checks the track
    against what the collection expects (it counts only when verified)."""
    if item.missing_recording_id is None or item.track_id is None:
        return
    from sonara.models import MissingRecording
    from sonara.services.collections import missing

    row = db.get(MissingRecording, item.missing_recording_id)
    if row is not None and row.status != "completed":
        try:
            with db.begin_nested():
                missing.verify_result(db, row, item.track_id, job_id=item.download_job_id)
        except Exception:
            logger.warning(
                "could not check a collection's wishlist entry", extra={"item": str(item.id)}, exc_info=True
            )


def _changed(db: Session, item: WishlistItem) -> None:
    """Follow an entry about a version's original on its missing-original record."""
    if item.related_track_id is not None and item.origin in ("original", "rule"):
        from sonara.services.external_discovery import missing

        missing.touch(db, item.related_track_id)


# --- resolving on import --------------------------------------------------------------------------------------
#
# Phase 38 (MD19): an indexed resolver. Newly arrived tracks are looked up from their side: the external recordings
# they could be (by ISRC, MusicBrainz recording id and title key + first artist key, through their indexes), checked
# version by version (a live, a cover or a nightcore edit never fills a slot or an entry for the song, whatever
# identifier it carries); then the playlist slots and wishlist entries naming those recordings, and entries without a
# recording by ISRC and by their stored title key. Nothing loads the backlog, so migrated backlogs of any size fill
# as their music arrives. Library scans don't call :func:`on_tracks_added`; the scheduled :func:`reconcile` picks up
# the tracks added since its last pass instead.

TRACK_CHUNK = 500
KEY_BATCH = 2000
WATERMARK_KEY = "wishlist_resolver"
WATERMARK_OVERLAP = timedelta(minutes=30)  # a scan's transaction commits tracks stamped when it began


def _title_key(title: str | None) -> str:
    """The key that finds a title's recordings whatever version they are (the external recordings' ``title_key``)."""
    from sonara.services.versions.detect import title_key

    return (title_key(title) or search_key(title))[:500]


def _version_slugs(title: str | None) -> frozenset[str]:
    from sonara.services.external_discovery.engine import version_key

    key = version_key(title)
    return frozenset(key.split("+")) if key else frozenset()


def _same_recording_slugs(db: Session) -> frozenset[str]:
    from sonara.models import RecordingVersionType
    from sonara.services.external_discovery.engine import SAME_RECORDING_VERSIONS

    rows = db.scalars(
        select(RecordingVersionType.slug).where(RecordingVersionType.category.in_(("original", "release")))
    )
    return SAME_RECORDING_VERSIONS | frozenset(rows)


def track_versions(db: Session, tracks: Iterable[Track]) -> dict[uuid.UUID, frozenset[str]]:
    """The versions that make each track another recording than the plain song: written in its title or assigned
    (§48 assignments that weren't rejected)."""
    from sonara.models import RecordingVersionAssignment

    rows = list(tracks)
    same = _same_recording_slugs(db)
    out: dict[uuid.UUID, set[str]] = {t.id: set(_version_slugs(t.title)) for t in rows}
    ids = list(out)
    for start in range(0, len(ids), 1000):
        for track_id, slug in db.execute(
            select(RecordingVersionAssignment.track_id, RecordingVersionAssignment.version_slug).where(
                in_values(RecordingVersionAssignment.track_id, ids[start : start + 1000]),
                RecordingVersionAssignment.status != "rejected")):  # fmt: skip
            if slug not in same:
                out[track_id].add(slug)
    return {k: frozenset(v) for k, v in out.items()}


def same_version(db: Session, title: str | None, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, bool]:
    """Whether each track is the version ``title`` names (the song, its live recording, its nightcore edit…)."""
    wanted = _version_slugs(title)
    ids = list(dict.fromkeys(track_ids))
    tracks = list(db.scalars(select(Track).where(in_values(Track.id, ids)))) if ids else []
    return {track_id: versions == wanted for track_id, versions in track_versions(db, tracks).items()}


@dataclass(slots=True)
class _Arrival:
    track: Track
    isrc: str | None
    mbid: uuid.UUID | None
    title_key: str
    artist_key: str
    versions: frozenset[str]


def _arrivals(db: Session, tracks: list[Track]) -> list[_Arrival]:
    versions = track_versions(db, tracks)
    out: list[_Arrival] = []
    for track in tracks:
        artists = track.primary_artists or track.display_artists
        out.append(_Arrival(track=track, isrc=track.isrc.upper() if track.isrc else None,
                            mbid=track.musicbrainz_recording_id,
                            title_key=_title_key(track.title),
                            artist_key=search_key(artists[0].name if artists else "")[:300],
                            versions=versions.get(track.id, frozenset())))  # fmt: skip
    return out


def _fills(rec: ExternalRecording, new: _Arrival, thresholds: Any) -> bool:
    """Whether the arrived track is this external recording: the same version, then the identifiers both sides know
    decide; with none in common the same base title and first artist and a confident score."""
    from sonara.services import matching

    if _version_slugs(rec.title) != new.versions:
        return False
    if rec.musicbrainz_recording_id and new.mbid:
        return rec.musicbrainz_recording_id == new.mbid
    if rec.isrc and new.isrc:
        return rec.isrc.upper() == new.isrc
    if not (rec.title_key == new.title_key and rec.artist_key == new.artist_key):
        return False
    track = new.track
    candidate = matching.Candidate(title=track.title, artists=[a.name for a in track.display_artists],
                                   album=track.album.title if track.album else None, duration_ms=track.duration_ms,
                                   isrc=track.isrc, explicit=track.explicit, version_tags=list(track.version_tags or []),
                                   track_id=track.id)  # fmt: skip
    ref = matching.TrackRef(title=rec.title, artists=tuple(rec.artists or ()), album=rec.album,
                            duration_ms=rec.duration_ms, explicit=rec.explicit)  # fmt: skip
    return bool(matching.score(ref, candidate).score >= thresholds.auto)


def _fill_title_keys(db: Session, *, batches: int = 10) -> int:
    """Store the title key of entries that don't have one yet (entries from before 1.10.0 and those created where
    the key isn't set), a bounded number of batches per call: the key is what finds entries without a recording by
    index."""
    done = 0
    for _ in range(batches):
        rows = db.execute(select(WishlistItem.id, WishlistItem.title).where(WishlistItem.title_key.is_(None))
                          .limit(KEY_BATCH)).all()  # fmt: skip
        if not rows:
            break
        data = values(column("id", Uuid()), column("key", String), name="keys").data(
            [(row.id, _title_key(row.title)) for row in rows]
        )
        db.execute(sql_update(WishlistItem).where(WishlistItem.id == data.c.id).values(title_key=data.c.key)
                   .execution_options(synchronize_session=False))  # fmt: skip
        done += len(rows)
        if len(rows) < KEY_BATCH:
            break
    return done


def _resolve_arrivals(db: Session, track_ids: Iterable[uuid.UUID]) -> tuple[int, int]:
    """Wishlist entries added and playlist slots filled by these newly arrived tracks (indexed lookups only)."""
    from sonara.services import matching
    from sonara.services import playlists as playlist_service

    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return 0, 0
    _fill_title_keys(db)
    thresholds = matching.Thresholds()
    added = filled = 0
    for start in range(0, len(ids), TRACK_CHUNK):
        tracks = list(db.scalars(select(Track).where(in_values(Track.id, ids[start : start + TRACK_CHUNK]),
                                                     Track.available.is_(True))).unique())  # fmt: skip
        if not tracks:
            continue
        arrived = _arrivals(db, tracks)
        isrcs = sorted({a.isrc for a in arrived if a.isrc})
        mbids = sorted({a.mbid for a in arrived if a.mbid}, key=str)
        pairs = sorted({(a.artist_key, a.title_key) for a in arrived if a.title_key and a.artist_key})
        conditions: list[Any] = []
        if isrcs:
            conditions.append(in_values(ExternalRecording.isrc, isrcs))
        if mbids:
            conditions.append(in_values(ExternalRecording.musicbrainz_recording_id, mbids))
        if pairs:
            conditions.append(tuple_(ExternalRecording.artist_key, ExternalRecording.title_key).in_(pairs))
        found: dict[uuid.UUID, uuid.UUID] = {}  # external recording -> the arrived track that is it
        recordings: dict[uuid.UUID, ExternalRecording] = {}
        if conditions:
            for rec in db.scalars(select(ExternalRecording).where(or_(*conditions))):
                for new in arrived:
                    related = ((rec.isrc and rec.isrc.upper() == new.isrc)
                               or (rec.musicbrainz_recording_id and rec.musicbrainz_recording_id == new.mbid)
                               or (rec.title_key == new.title_key and rec.artist_key == new.artist_key))  # fmt: skip
                    if related and _fills(rec, new, thresholds):
                        found[rec.id], recordings[rec.id] = new.track.id, rec
                        break
        if found:
            pairs_rows = values(column("rec", Uuid()), column("track", Uuid()),
                                name="arrived").data(list(found.items()))  # fmt: skip
            slots = list(db.scalars(
                sql_update(PlaylistEntry).where(PlaylistEntry.external_recording_id == pairs_rows.c.rec,
                                            PlaylistEntry.track_id.is_(None))
                .values(track_id=pairs_rows.c.track).returning(PlaylistEntry.playlist_id)
                .execution_options(synchronize_session=False)).all())  # fmt: skip
            filled += len(slots)
            touched = set(slots)
            now = utcnow()
            for rec_id, rec in recordings.items():
                if rec.local_track_id is None:
                    rec.local_track_id, rec.matched_at = found[rec_id], now
            for item in db.scalars(select(WishlistItem).where(in_values(WishlistItem.recording_id, list(found)),
                                                              WishlistItem.status.in_(OPEN))):  # fmt: skip
                assert item.recording_id is not None
                _mark_added(db, item, found[item.recording_id])
                added += 1
            for playlist_id in touched:
                playlist = db.get(Playlist, playlist_id)
                if playlist is not None:
                    playlist_service._touch(db, playlist)
        # entries without a recording (typed in, from collections or watched playlists): ISRC and title key
        keys = sorted({a.title_key for a in arrived if a.title_key})
        codes = sorted({c for a in arrived if a.track.isrc for c in (a.track.isrc, a.track.isrc.upper())})
        wanted: list[Any] = []
        if codes:
            wanted.append(in_values(WishlistItem.isrc, codes))
        if keys:
            wanted.append(and_(WishlistItem.recording_id.is_(None), in_values(WishlistItem.title_key, keys)))
        if wanted:
            for item in list(
                db.scalars(select(WishlistItem).where(or_(*wanted), WishlistItem.status.in_(OPEN)))
            ):
                if item.status in OPEN and resolve(db, item):
                    added += 1
    db.flush()
    return added, filled


def resolve_references(db: Session, entries: Iterable[PlaylistEntry] | None = None) -> int:
    """Fill playlist slots that name an external recording once the library has it (the same version only)."""
    from sonara.services import playlists as playlist_service
    from sonara.services.external_discovery import engine

    if entries is None:
        entries = db.scalars(select(PlaylistEntry).where(PlaylistEntry.external_recording_id.is_not(None),
                                                         PlaylistEntry.track_id.is_(None)).limit(2000))  # fmt: skip
    filled = 0
    touched: set[uuid.UUID] = set()
    for entry in list(entries):
        rec = db.get(ExternalRecording, entry.external_recording_id) if entry.external_recording_id else None
        if rec is None or entry.track_id is not None:
            continue
        found = engine.match_local(db, rec)  # the same version only
        if found is None:
            continue
        entry.track_id, rec.local_track_id, rec.matched_at = found, found, utcnow()
        touched.add(entry.playlist_id)
        filled += 1
    for playlist_id in touched:
        playlist = db.get(Playlist, playlist_id)
        if playlist is not None:
            playlist_service._touch(db, playlist)
    db.flush()
    return filled


def on_tracks_added(db: Session, track_ids: list[uuid.UUID]) -> int:
    """Right after tracks were imported: resolve the wishlist entries and fill the playlist slots they are (indexed,
    whatever the size of the backlog). Returns how many wishlist entries were resolved."""
    added, _ = _resolve_arrivals(db, track_ids)
    return added


def on_track_imported(db: Session, track_id: uuid.UUID) -> None:
    """Called where a track is imported (downloads, the inbox). Never fails the import: problems are logged."""
    try:
        with db.begin_nested():
            on_tracks_added(db, [track_id])
    except Exception:
        logger.warning("could not resolve wishlist entries", extra={"track_id": str(track_id)}, exc_info=True)


def resolve_recent(db: Session) -> tuple[int, int]:
    """The tracks added since the last pass (library scans, any import path), through the indexed resolver:
    ``(entries added, slots filled)``. Each pass looks back a little before the previous one began, for tracks a
    longer transaction stamped earlier and committed later. The very first pass only notes when it ran (what was in
    the library before is the catch-all's)."""
    from sonara.models import SystemSetting

    started: datetime = db.scalar(select(func.now())) or utcnow()
    row = db.get(SystemSetting, WATERMARK_KEY)
    if row is None:
        db.execute(insert(SystemSetting).values(key=WATERMARK_KEY, value={"checked_at": started.isoformat()})
                   .on_conflict_do_nothing())  # fmt: skip
        return 0, 0
    try:
        since = datetime.fromisoformat(str((row.value or {}).get("checked_at"))) - WATERMARK_OVERLAP
    except ValueError:
        since = started - WATERMARK_OVERLAP
    added = filled = 0
    last_at, last_id = since, uuid.UUID(int=0)
    while True:
        rows = db.execute(select(Track.id, Track.added_at)
                          .where(tuple_(Track.added_at, Track.id) > tuple_(bindparam("at", last_at, type_=DateTime(timezone=True)),
                                                                           bindparam("id", last_id, type_=Uuid())))
                          .order_by(Track.added_at, Track.id).limit(KEY_BATCH)).all()  # fmt: skip
        if not rows:
            break
        a, f = _resolve_arrivals(db, [r.id for r in rows])
        added, filled = added + a, filled + f
        last_at, last_id = rows[-1].added_at, rows[-1].id
        if len(rows) < KEY_BATCH:
            break
    row.value = {"checked_at": started.isoformat()}
    return added, filled


def reconcile() -> dict[str, int]:
    """Scheduled: follow downloads, resolve entries whose music arrived (the tracks added since the last pass through
    the indexed resolver, then a bounded catch-all), fill playlist slots, and search again for entries whose search
    was lost (a worker restarted)."""
    from sonara.db.session import session_scope

    counts = {"added": 0, "references": 0, "searched": 0, "migrated": 0}
    with session_scope() as db:
        counts["added"], counts["references"] = resolve_recent(db)
        for item in db.scalars(select(WishlistItem).where(WishlistItem.status.in_(OPEN)).limit(2000)):
            before = item.status
            if item.download_job_id is not None:
                follow(db, item)
            if item.status != "added":
                resolve(db, item)
            if item.status == "added" and before != "added":
                counts["added"] += 1
            elif (
                item.status == "searching"
                and item.updated_at < utcnow() - SEARCH_STALE
                and counts["searched"] < 20
            ):
                search_now(db, item)
                counts["searched"] += 1
        counts["references"] += resolve_references(db)
        # Phase 38: migrated history and track mappings that were waiting for these recordings
        try:
            from sonara.services.migrate.references import reconcile_migrated

            with db.begin_nested():
                counts["migrated"] = reconcile_migrated(db)
        except Exception:
            logger.warning("could not resolve migrated references", exc_info=True)
    return counts
