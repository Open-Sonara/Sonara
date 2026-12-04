"""B5 (experience): missing music videos (§51.16), read from the existing video system (``track_video_links``,
``music_videos``, ``video_files``), never a second one.

* A recording **misses a video** when it has no confirmed link to a video of the kinds asked for (official, lyric,
  live, acoustic, visualizer, user, alternate; any kind when none are asked for). Suggestions waiting for review are
  counted apart (``suggested``): a person confirms them in Music video review.
* A confirmed YouTube video **has no local copy** when no present video file carries its source key
  (``youtube:video:<id>``), as the video system's own ``_downloaded_copy`` reads it.
* Video completeness is its own measure: it never changes a collection's audio completeness unless the collection
  asks for videos (a ``video_set`` collection, whose requirements are videos).
* Keeping local copies goes through the video system's ``request_download`` (authorized sources only), with the video
  storage quota (settings ``videos.quota_gb``) and Collections' own cap for downloaded video copies
  (``collections.max_video_storage_gb``, 0 = no extra cap) checked first. Bandwidth allowances for video
  (Phase 34) apply in the acquisition engine as for any video download.

Everything is scoped to what the person may see: tracks are read through the ORM, so content restrictions apply.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sqlalchemy import Select, and_, exists, func, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    Album,
    Collection,
    CollectionRequirement,
    MusicVideo,
    Track,
    TrackArtist,
    TrackVideoLink,
    User,
    VideoFile,
)
from sonara.services.collections import access
from sonara.services.collections.definitions import VIDEO_KINDS

GB = 1024**3
State = Literal["missing", "suggested", "no_copy", "all"]
STATES = ("missing", "suggested", "no_copy", "all")
KIND_LABELS = {"official": "Official music video", "lyric": "Lyric video", "live": "Live performance",
               "acoustic": "Acoustic video", "visualizer": "Visualizer", "user": "User-selected video",
               "alternate": "Alternate music video"}  # fmt: skip


def _kinds(kinds: list[str] | None) -> list[str]:
    wanted = [k for k in (kinds or []) if k]
    unknown = [k for k in wanted if k not in VIDEO_KINDS]
    if unknown:
        raise ValidationFailed({"kind": [f"one of {', '.join(VIDEO_KINDS)}"]})
    return sorted(set(wanted))


def _confirmed(kinds: list[str]) -> Any:
    stmt = (select(TrackVideoLink.track_id).join(MusicVideo, MusicVideo.id == TrackVideoLink.video_id)
            .where(TrackVideoLink.track_id == Track.id, TrackVideoLink.status == "confirmed"))  # fmt: skip
    if kinds:
        stmt = stmt.where(MusicVideo.kind.in_(kinds))
    return exists(stmt)


def _suggested(kinds: list[str]) -> Any:
    stmt = (select(TrackVideoLink.track_id).join(MusicVideo, MusicVideo.id == TrackVideoLink.video_id)
            .where(TrackVideoLink.track_id == Track.id, TrackVideoLink.status == "suggested"))  # fmt: skip
    if kinds:
        stmt = stmt.where(MusicVideo.kind.in_(kinds))
    return exists(stmt)


def _local_copy() -> Any:
    return exists(select(VideoFile.id).where(VideoFile.source_key == func.concat("youtube:video:", MusicVideo.source_ref),
                                             VideoFile.status == "present"))  # fmt: skip


def _no_copy(kinds: list[str]) -> Any:
    stmt = (select(TrackVideoLink.track_id).join(MusicVideo, MusicVideo.id == TrackVideoLink.video_id)
            .where(TrackVideoLink.track_id == Track.id, TrackVideoLink.status == "confirmed",
                   MusicVideo.source_kind == "youtube", ~_local_copy()))  # fmt: skip
    if kinds:
        stmt = stmt.where(MusicVideo.kind.in_(kinds))
    return exists(stmt)


def _scope(
    db: Session, user: User, *, collection_id: uuid.UUID | None, artist_id: uuid.UUID | None
) -> list[Any]:
    """WHERE clauses for the owned recordings looked at: a collection's (its owned recordings), an artist's, or the
    library's."""
    clauses: list[Any] = []
    if collection_id is not None:
        collection, _ = access.get_collection(db, user, collection_id)
        owned = select(CollectionRequirement.satisfied_track_id).where(
            CollectionRequirement.collection_id == collection.id, CollectionRequirement.state == "eligible",
            CollectionRequirement.satisfaction.in_(("owned", "owned_quality_fail")))  # fmt: skip
        if collection.kind == "video_set":
            # a video collection names its recordings by artist or album (or every owned recording)
            if collection.artist_id:
                clauses.append(exists(select(TrackArtist.track_id).where(TrackArtist.track_id == Track.id,
                                                                         TrackArtist.artist_id == collection.artist_id)))  # fmt: skip
            elif collection.album_id:
                clauses.append(Track.album_id == collection.album_id)
        else:
            clauses.append(Track.id.in_(owned))
    if artist_id is not None:
        clauses.append(exists(select(TrackArtist.track_id).where(TrackArtist.track_id == Track.id,
                                                                 TrackArtist.artist_id == artist_id)))  # fmt: skip
    return clauses


def _video_kinds(db: Session, user: User, collection_id: uuid.UUID | None, kinds: list[str]) -> list[str]:
    """A video collection's own kinds when none were asked for."""
    if kinds or collection_id is None:
        return kinds
    collection = db.get(Collection, collection_id)
    if collection is not None and collection.kind == "video_set":
        wanted = (collection.definition or {}).get("video_kinds")
        if isinstance(wanted, list):
            return _kinds([str(k) for k in wanted])
    return kinds


def _state_clause(state: str, kinds: list[str]) -> Any:
    if state == "missing":
        return ~_confirmed(kinds)
    if state == "suggested":
        return and_(~_confirmed(kinds), _suggested(kinds))
    if state == "no_copy":
        return _no_copy(kinds)
    return None


def page(db: Session, user: User, *, state: str = "missing", kinds: list[str] | None = None,
         collection_id: uuid.UUID | None = None, artist_id: uuid.UUID | None = None, q: str | None = None,
         limit: int = 50, cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /collections/videos``: owned recordings and their videos, filtered by ``state`` (``missing``: no
    confirmed video of the kinds; ``suggested``: only suggestions so far; ``no_copy``: a confirmed YouTube video
    without a local copy; ``all``). Sorted by title; cursor pagination."""
    if state not in STATES:
        raise ValidationFailed({"state": [f"one of {', '.join(STATES)}"]})
    wanted = _video_kinds(db, user, collection_id, _kinds(kinds))
    stmt: Select[Any] = select(Track).where(
        *_scope(db, user, collection_id=collection_id, artist_id=artist_id)
    )
    clause = _state_clause(state, wanted)
    if clause is not None:
        stmt = stmt.where(clause)
    if q and q.strip():
        needle = q.strip().replace("\\", "").replace("%", "").replace("_", " ")[:100].lower()
        stmt = stmt.where(Track.search_text.ilike(f"%{needle}%"))
    if cursor:
        title, ident = decode_cursor(cursor, 2)
        try:
            stmt = stmt.where(
                tuple_(Track.title_normalized, Track.id) > tuple_(str(title), uuid.UUID(str(ident)))
            )
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = list(db.scalars(stmt.order_by(Track.title_normalized, Track.id).limit(limit + 1)))
    nxt = (
        encode_cursor([rows[limit - 1].title_normalized, str(rows[limit - 1].id)])
        if len(rows) > limit
        else None
    )
    rows = rows[:limit]
    return _items(db, rows, wanted), nxt


def _items(db: Session, tracks: list[Track], kinds: list[str]) -> list[dict[str, Any]]:
    from sonara.services.videos import service as videos

    ids = [t.id for t in tracks]
    links: dict[uuid.UUID, list[dict[str, Any]]] = {t: [] for t in ids}
    if ids:
        for link, video, copy in db.execute(
            select(TrackVideoLink, MusicVideo, _local_copy().label("copy"))
            .join(MusicVideo, MusicVideo.id == TrackVideoLink.video_id)
            .where(TrackVideoLink.track_id.in_(ids), TrackVideoLink.status.in_(("confirmed", "suggested")))
            .order_by(TrackVideoLink.status, TrackVideoLink.confidence.desc())).all():  # fmt: skip
            links[link.track_id].append({"video_id": str(video.id), "title": video.title, "kind": video.kind,
                                         "kind_label": KIND_LABELS.get(video.kind, video.kind), "status": link.status,
                                         "source_kind": video.source_kind, "official": video.official,
                                         "local_copy": bool(copy) if video.source_kind == "youtube" else
                                         video.source_kind in videos.FILE_SOURCES})  # fmt: skip
    artists: dict[uuid.UUID, str] = {}
    if ids:
        from sonara.models import Artist

        for tid, name in db.execute(select(TrackArtist.track_id, Artist.name).join(Artist, Artist.id == TrackArtist.artist_id)
                                    .where(TrackArtist.track_id.in_(ids), TrackArtist.role == "primary")
                                    .order_by(TrackArtist.track_id, TrackArtist.position)).all():  # fmt: skip
            artists.setdefault(tid, name)
    out = []
    for track in tracks:
        found = links[track.id]
        confirmed = [v for v in found if v["status"] == "confirmed" and (not kinds or v["kind"] in kinds)]
        suggested = [v for v in found if v["status"] == "suggested" and (not kinds or v["kind"] in kinds)]
        if confirmed:
            state = (
                "no_copy"
                if any(v["source_kind"] == "youtube" and not v["local_copy"] for v in confirmed)
                else "complete"
            )
        else:
            state = "suggested" if suggested else "missing"
        album: Album | None = track.album
        out.append({"track_id": str(track.id), "title": track.title, "artist": artists.get(track.id),
                    "album": album.title if album else None, "album_id": str(album.id) if album else None,
                    "state": state, "confirmed": confirmed, "suggested": len(suggested)})  # fmt: skip
    return out


def _counts(db: Session, base: list[Any], kinds: list[str]) -> dict[str, int]:
    def count(*extra: Any) -> int:
        return int(db.scalar(select(func.count()).select_from(Track).where(*base, *extra)) or 0)

    total = count()
    with_video = count(_confirmed(kinds))
    return {
        "recordings": total,
        "with_video": with_video,
        "missing": total - with_video,
        "suggested": count(~_confirmed(kinds), _suggested(kinds)),
        "no_local_copy": count(_no_copy(kinds)),
    }


def limits(db: Session) -> dict[str, Any]:
    """The video limits that apply to keeping local copies: the video quota, Collections' cap for downloaded video
    copies, and how much each uses."""
    from sonara.services.collections.base import settings as collection_settings
    from sonara.services.videos import service as videos

    cfg = videos.settings(db)
    used = videos.used_bytes(db)
    acquired = int(db.scalar(select(func.coalesce(func.sum(VideoFile.size_bytes), 0)).where(
        VideoFile.status == "present", VideoFile.source_key.like("youtube:video:%"))) or 0)  # fmt: skip
    cap = collection_settings(db).max_video_storage_gb
    return {"enabled": cfg.enabled, "quota_bytes": cfg.quota_gb * GB, "used_bytes": used,
            "downloaded_bytes": acquired, "collections_cap_bytes": cap * GB if cap else None}  # fmt: skip


def summary(db: Session, user: User, *, kinds: list[str] | None = None, collection_id: uuid.UUID | None = None,
            artist_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET /collections/videos/summary``: video completeness (separate from audio completeness), the person's
    automatic video downloads choice, and the limits."""
    from sonara.services.videos import service as videos

    wanted = _video_kinds(db, user, collection_id, _kinds(kinds))
    counts = _counts(db, _scope(db, user, collection_id=collection_id, artist_id=artist_id), wanted)
    prefs = videos.preferences(db, user)
    percent = round(counts["with_video"] * 100.0 / counts["recordings"], 2) if counts["recordings"] else None
    return {"kinds": wanted, "all_kinds": [{"kind": k, "label": KIND_LABELS[k]} for k in VIDEO_KINDS],
            "counts": counts, "percent": percent, "auto_acquire": prefs.auto_acquire, "limits": limits(db),
            "can_download": user.has_permission("acquisition.request")}  # fmt: skip


def download(db: Session, user: User, video_id: uuid.UUID) -> dict[str, Any]:
    """``POST /collections/videos/{video_id}/download``: keep a local copy of a confirmed YouTube video, within the
    video quota and Collections' cap for downloaded video copies (``409 video_limit_reached`` otherwise)."""
    from sonara.services.videos import service as videos

    video = db.get(MusicVideo, video_id)
    if video is None:
        raise NotFound("Video not found.")
    linked = db.scalar(select(TrackVideoLink.track_id).join(Track, Track.id == TrackVideoLink.track_id).where(
        TrackVideoLink.video_id == video.id, TrackVideoLink.status == "confirmed").limit(1))  # fmt: skip
    if linked is None:
        raise Conflict("Only videos confirmed for one of your recordings can be kept from here.",
                       details={"reason": "not_confirmed"})  # fmt: skip
    room = limits(db)
    if room["used_bytes"] >= room["quota_bytes"]:
        raise Conflict("The video storage quota is used up.", details={"reason": "video_limit_reached",
                                                                       "limit": "videos.quota_gb"})  # fmt: skip
    cap = room["collections_cap_bytes"]
    if cap is not None and room["downloaded_bytes"] >= cap:
        raise Conflict("Downloaded music videos reached the limit an administrator set for Collections.",
                       details={"reason": "video_limit_reached", "limit": "collections.max_video_storage_gb"})  # fmt: skip
    result = videos.request_download(db, user, video)
    return {"job_id": str(result.job.id), "state": result.job.state, "created": bool(result.created)}
