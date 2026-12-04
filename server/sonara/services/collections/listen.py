"""B5 (experience): listening modes (§51.29). Server-side ordered lists of owned, available track ids (album
marathon, discography journey, evolution, original and cover, version explorer, newly completed, rediscover) played
through the normal queue (context type ``collection``), streaming, routing and allowances. External requirements
never enter a queue.

Every mode starts from the collection's eligible requirements that an owned recording satisfies (``owned`` or
``owned_quality_fail``; unverified matches and excluded requirements are left out), keeps what the listener may see
(content restrictions apply to the track query) and what can play now (``tracks.available`` and, with remote storage,
``storage.media.availability_map``: archived or unreachable files are counted in ``skipped_unavailable``). Covers and
versions found for "Original and cover" and "Version explorer" come from the library the same way.
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Collection,
    CollectionHistory,
    CollectionRequirement,
    Composition,
    RecordingRelationship,
    ReleaseEdition,
    ReleaseEditionStats,
    Track,
    User,
    UserTrackStatistics,
)

MODES = ("in_order", "album_marathon", "discography_journey", "evolution", "original_and_cover", "version_explorer",
         "newly_completed", "rediscover")  # fmt: skip
LABELS = {
    "in_order": ("In order", "The collection's recordings in its own order."),
    "album_marathon": ("Album marathon", "Complete albums of the collection, one after another, in release order."),
    "discography_journey": ("Discography journey", "Everything you own of the collection, oldest release first."),
    "evolution": ("Evolution", "A few recordings from each release, from the earliest to the latest."),
    "original_and_cover": ("Original and cover", "Each original recording followed by covers of it from your library."),
    "version_explorer": ("Version explorer", "The versions of each song next to each other, the original first."),
    "newly_completed": ("Newly completed", "Recordings that joined the collection in the last 30 days, newest first."),
    "rediscover": ("Rediscover", "Recordings you have rarely or never played."),
}  # fmt: skip
OWNED = ("owned", "owned_quality_fail")
UNPLAYABLE = ("unavailable", "missing", "archived")
RECENT = timedelta(days=30)
PER_RELEASE = 3
COVERS_PER_ORIGINAL = 3
VERSIONS_PER_SONG = 8


@dataclass(slots=True)
class _Owned:
    track_id: uuid.UUID
    sort_key: int
    edition_id: uuid.UUID | None
    disc: int | None
    position: int | None
    satisfied_at: Any


def _owned(db: Session, collection: Collection) -> list[_Owned]:
    rows = db.execute(select(CollectionRequirement.satisfied_track_id, CollectionRequirement.sort_key,
                             CollectionRequirement.edition_id, CollectionRequirement.disc_number,
                             CollectionRequirement.position, CollectionRequirement.satisfied_at)
                      .where(CollectionRequirement.collection_id == collection.id,
                             CollectionRequirement.state == "eligible", CollectionRequirement.satisfaction.in_(OWNED),
                             CollectionRequirement.satisfied_track_id.isnot(None))
                      .order_by(CollectionRequirement.sort_key, CollectionRequirement.id)).all()  # fmt: skip
    seen: set[uuid.UUID] = set()
    out = []
    for track_id, sort_key, edition_id, disc, position, at in rows:
        if track_id is None or track_id in seen:
            continue
        seen.add(track_id)
        out.append(_Owned(track_id, sort_key, edition_id, disc, position, at))
    return out


def _playable(db: Session, ids: list[uuid.UUID]) -> tuple[dict[uuid.UUID, Track], int]:
    """The tracks the listener may see and that can play now, and how many were left out as unplayable."""
    if not ids:
        return {}, 0
    from sonara.services.storage import media

    tracks: dict[uuid.UUID, Track] = {}
    for start in range(0, len(ids), 1000):
        tracks.update(
            {t.id: t for t in db.scalars(select(Track).where(in_values(Track.id, ids[start : start + 1000])))}
        )
    availability = media.availability_map(
        db, [t.primary_audio_file_id for t in tracks.values() if t.primary_audio_file_id]
    )
    out: dict[uuid.UUID, Track] = {}
    skipped = 0
    for tid, track in tracks.items():
        state = availability.get(track.primary_audio_file_id) if track.primary_audio_file_id else None
        if not track.available or state in UNPLAYABLE:
            skipped += 1
            continue
        out[tid] = track
    return out, skipped


def _date_key(track: Track, edition_dates: dict[uuid.UUID, str | None], edition_id: uuid.UUID | None) -> str:
    """A sortable release date ("YYYY-MM-DD", partial dates padded), unknown dates last."""
    text = edition_dates.get(edition_id) if edition_id else None
    if not text and track.album is not None:
        if track.album.release_date:
            text = track.album.release_date.isoformat()
        elif track.album.original_year or track.album.release_year:
            text = f"{track.album.original_year or track.album.release_year:04d}"
    if not text and track.release_year:
        text = f"{track.release_year:04d}"
    if not text:
        return "9999-99-99"
    parts = [*text.split("-"), "00", "00"][:3]
    return "-".join(p.zfill(2) if i else p.zfill(4) for i, p in enumerate(parts))


def _release_order(db: Session, owned: list[_Owned], tracks: dict[uuid.UUID, Track]) -> list[tuple[Any, ...]]:
    """(date, release, disc, position, sort key, track id) per playable owned recording."""
    editions = {e for e in (o.edition_id for o in owned) if e}
    dates = dict(db.execute(select(ReleaseEdition.id, ReleaseEdition.release_date)
                            .where(ReleaseEdition.id.in_(editions))).all()) if editions else {}  # fmt: skip
    rows = []
    for o in owned:
        track = tracks.get(o.track_id)
        if track is None:
            continue
        release = str(o.edition_id or track.album_id or o.track_id)
        rows.append((_date_key(track, dates, o.edition_id), release, o.disc or track.disc_number or 1,
                     o.position or track.track_number or 0, o.sort_key, o.track_id))  # fmt: skip
    rows.sort()
    return rows


def _complete_releases(db: Session, collection: Collection, owned: list[_Owned],
                       tracks: dict[uuid.UUID, Track]) -> set[str]:  # fmt: skip
    """Releases of the collection that are complete: an edition whose eligible requirements are all satisfied by
    owned recordings, or (requirements without an edition) an album the library-wide statistics call complete."""
    complete: set[str] = set()
    counts: dict[uuid.UUID, list[int]] = defaultdict(lambda: [0, 0])
    for edition_id, satisfaction in db.execute(select(CollectionRequirement.edition_id, CollectionRequirement.satisfaction)
                                               .where(CollectionRequirement.collection_id == collection.id,
                                                      CollectionRequirement.state == "eligible",
                                                      CollectionRequirement.edition_id.isnot(None))).all():  # fmt: skip
        if edition_id is None:
            continue
        counts[edition_id][0] += 1
        counts[edition_id][1] += satisfaction in OWNED
    complete |= {str(e) for e, (eligible, satisfied) in counts.items() if eligible and satisfied >= eligible}
    albums = {tracks[o.track_id].album_id for o in owned if o.edition_id is None and o.track_id in tracks}
    albums.discard(None)
    if albums:
        for album_id, expected, have, provisional in db.execute(
            select(ReleaseEditionStats.album_id, ReleaseEditionStats.expected, ReleaseEditionStats.owned,
                   ReleaseEditionStats.provisional).where(ReleaseEditionStats.album_id.in_(albums))).all():  # fmt: skip
            if expected and have >= expected and not provisional:
                complete.add(str(album_id))
    return complete


def _seeded(track_id: uuid.UUID, seed: str) -> str:
    return hashlib.sha1(f"{seed}:{track_id}".encode(), usedforsecurity=False).hexdigest()


def _library_versions(db: Session, composition_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Library recordings of each composition (links not rejected), most confident first."""
    out: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    if not composition_ids:
        return out
    for comp_id, track_id in db.execute(select(RecordingRelationship.composition_id, RecordingRelationship.track_id)
                                        .where(in_values(RecordingRelationship.composition_id, composition_ids),
                                               RecordingRelationship.kind == "recording_of",
                                               RecordingRelationship.status != "rejected")
                                        .order_by(RecordingRelationship.composition_id,
                                                  RecordingRelationship.status != "confirmed",
                                                  RecordingRelationship.confidence.desc())).all():  # fmt: skip
        if comp_id is not None and track_id not in out[comp_id]:
            out[comp_id].append(track_id)
    return out


def _versions(
    db: Session, owned_order: list[uuid.UUID], playable: dict[uuid.UUID, Track], *, covers_only: bool
) -> tuple[list[uuid.UUID], int]:
    """Original first, then other versions (or covers only) for each song the collection holds, in collection order,
    among the recordings that can play now (``playable`` grows with the library recordings brought in). Returns the
    order and how many recordings were left out as unplayable."""
    from sonara.services.versions import detect
    from sonara.services.versions import service as versions

    works = versions.primary_compositions(db, owned_order)
    comp_order = list(dict.fromkeys(works[t] for t in owned_order if t in works))
    members = _library_versions(db, comp_order)
    originals = dict(db.execute(select(Composition.id, Composition.original_track_id)
                                .where(Composition.id.in_(comp_order))).all()) if comp_order else {}  # fmt: skip
    every = list(dict.fromkeys(t for c in comp_order for t in members.get(c, [])))
    more, skipped = _playable(db, [t for t in every if t not in playable])
    playable.update(more)
    kinds = versions.active_types(db, every)
    order: list[uuid.UUID] = []
    for comp_id in comp_order:
        tracks = [t for t in members.get(comp_id, []) if t in playable]
        original = originals.get(comp_id)
        if original is None or original not in tracks:
            original = next((t for t in tracks if detect.main_type(kinds.get(t, [])) is None), None)
        others = [t for t in tracks if t != original]
        if covers_only:
            if original is None:
                continue
            others = [t for t in others if "cover" in kinds.get(t, [])][:COVERS_PER_ORIGINAL]
            if not others:
                continue
        else:
            others = others[: VERSIONS_PER_SONG - 1]
            if original is None and len(others) < 2:
                continue
        group = ([original] if original is not None else []) + others
        order.extend(t for t in group if t not in order)
    return order, skipped


def tracks(db: Session, user: User, collection: Collection, *, mode: str = "in_order",
           limit: int = 500) -> dict[str, Any]:  # fmt: skip
    """``GET /collections/{id}/listen?mode=``: ``{mode, tracks: [TrackOut], skipped_unavailable}``."""
    from sonara.api.v1._tracks import track_outs

    if mode not in MODES:
        raise ValidationFailed({"mode": [f"one of {', '.join(MODES)}"]})
    limit = max(1, min(2000, int(limit)))
    owned = _owned(db, collection)
    playable, skipped = _playable(db, [o.track_id for o in owned])
    message: str | None = None
    order: list[uuid.UUID]
    if mode == "in_order":
        order = [o.track_id for o in owned if o.track_id in playable]
    elif mode in ("discography_journey", "album_marathon", "evolution"):
        rows = _release_order(db, owned, playable)
        if mode == "album_marathon":
            complete = _complete_releases(db, collection, owned, playable)
            rows = [r for r in rows if r[1] in complete]
            if not rows:
                message = "No album in this collection is complete yet."
        elif mode == "evolution":
            plays = dict(db.execute(select(UserTrackStatistics.track_id, UserTrackStatistics.play_count).where(
                UserTrackStatistics.user_id == user.id,
                in_values(UserTrackStatistics.track_id, [r[5] for r in rows]))).all()) if rows else {}  # fmt: skip
            by_release: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
            for r in rows:
                by_release[r[1]].append(r)
            picked: set[uuid.UUID] = set()
            for members in by_release.values():
                best = sorted(members, key=lambda r: (-int(plays.get(r[5], 0) or 0), r[2], r[3]))[
                    :PER_RELEASE
                ]
                picked |= {r[5] for r in best}
            rows = [r for r in rows if r[5] in picked]
        order = [r[5] for r in rows]
    elif mode in ("original_and_cover", "version_explorer"):
        base = [o.track_id for o in owned if o.track_id in playable]
        order, more_skipped = _versions(db, base, playable, covers_only=mode == "original_and_cover")
        skipped += more_skipped
        if not order:
            message = ("No original in this collection has a cover in your library yet." if mode == "original_and_cover"
                       else "No song in this collection has other versions in your library yet.")  # fmt: skip
    elif mode == "newly_completed":
        since = utcnow() - RECENT
        completed = db.scalar(select(CollectionHistory.updated_at).where(
            CollectionHistory.collection_id == collection.id, CollectionHistory.action == "completed",
            CollectionHistory.verified.is_(True), CollectionHistory.updated_at >= since)
            .order_by(CollectionHistory.updated_at.desc()).limit(1))  # fmt: skip
        if completed is not None:
            order = [o.track_id for o in owned if o.track_id in playable]
            message = f"Completed on {completed.date().isoformat()}."
        else:
            recent = [
                o
                for o in owned
                if o.satisfied_at is not None and o.satisfied_at >= since and o.track_id in playable
            ]
            recent.sort(key=lambda o: o.satisfied_at, reverse=True)
            order = [o.track_id for o in recent]
            if not order:
                message = "Nothing joined this collection in the last 30 days."
    else:  # rediscover
        ids = [o.track_id for o in owned if o.track_id in playable]
        stats = {tid: (count, last) for tid, count, last in db.execute(
            select(UserTrackStatistics.track_id, UserTrackStatistics.play_count, UserTrackStatistics.last_played_at)
            .where(UserTrackStatistics.user_id == user.id, in_values(UserTrackStatistics.track_id, ids))).all()} if ids else {}  # fmt: skip
        seed = f"{user.id}:{date.today().isoformat()}"
        order = sorted(ids, key=lambda t: (int((stats.get(t) or (0, None))[0] or 0),
                                           (stats.get(t) or (0, None))[1] is not None,
                                           (stats.get(t) or (0, None))[1] or utcnow(), _seeded(t, seed)))  # fmt: skip
    order = list(dict.fromkeys(order))
    total = len(order)
    chosen = [playable[t] for t in order[:limit]]
    label, description = LABELS[mode]
    return {"mode": mode, "label": label, "description": description,
            "tracks": [o.model_dump(mode="json") for o in track_outs(db, user, chosen)],
            "total": total, "truncated": total > limit, "skipped_unavailable": skipped, "message": message,
            "context": {"type": "collection", "id": str(collection.id), "name": collection.name}}  # fmt: skip


def modes() -> list[dict[str, str]]:
    """The listening modes with their names and what each plays (for clients)."""
    return [{"mode": m, "label": LABELS[m][0], "description": LABELS[m][1]} for m in MODES]
