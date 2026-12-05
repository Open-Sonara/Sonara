"""B3 (acquisition): missing recordings (§51.14). One ``missing_recordings`` row per expected recording identity,
shared by every collection and person, so acquisition is requested once; people's wishlist entries point at it
(``discovery_wishlist.missing_recording_id``). Statuses (16): missing, searching, candidate_found, review,
awaiting_approval, wishlisted, queued, acquiring, processing, verifying, completed, unavailable,
temporarily_unavailable, failed, ignored, excluded. A provider error means ``temporarily_unavailable`` with backoff,
never ``unavailable`` (that needs repeated successful searches finding nothing). Resolution is verified against the
requirement (identifier or verified match), never assumed from a finished download. ``missing_original_records``
stays the store of missing originals. Owns job kind ``reconcile`` (a large batch of imported tracks, off the import's
own transaction).

How a missing recording resolves (``completed``, ``resolved_track_id``):

* a track with the same MusicBrainz recording id or ISRC (an identifier names the recording; availability doesn't
  matter: a recording on an unreachable disk is still owned);
* a ``verified`` recording match for its identity (B1's ``recording_matches``, confirmed by a person or by
  identifiers);
* the result of its own download, checked against it: identifiers, else Sonara's matching score with the version
  veto (a cover, remix, nightcore or other version never stands in for an original; a wanted version must be that
  version). Below the automatic threshold it waits for a person (``review``); a failed or cancelled download never
  resolves anything.

Resolution runs right after a download or an Inbox import (:func:`on_tracks_imported`), and in the ten-minute pass
over tracks whose identity is new or changed (``tracks.collections_checked_at`` null; :func:`run_reconcile`). The
requirements that wanted the recording become satisfied (``owned``) in every collection at once.
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Collection,
    CollectionJob,
    CollectionRequirement,
    DownloadJob,
    MissingOriginalRecord,
    MissingRecording,
    RecordingMatch,
    ReleaseEditionTrack,
    Track,
    User,
    WishlistItem,
)
from sonara.models.collections import MISSING_OPEN, MISSING_STATUSES
from sonara.services.collections import access, events, history, jobs, keys
from sonara.services.collections.base import NotSupported, require_enabled, settings

logger = logging.getLogger("sonara.collections.missing")

ACTIONS = ("search", "acquire", "approve", "reject", "ignore", "restore", "wishlist")
CLOSED = ("completed", "ignored", "excluded")
# a download is on its way for these
ON_ITS_WAY = ("awaiting_approval", "queued", "acquiring", "processing", "verifying")
JOB_STATUS = {"queued": "queued", "awaiting_approval": "awaiting_approval", "paused": "queued",
              "resolving": "acquiring", "downloading": "acquiring", "verifying": "processing",
              "importing": "processing"}  # fmt: skip
PLAIN = ("original", "remastered", "explicit", "clean", "radio_edit")  # the same recording (Phase 33)
RECONCILE_BATCH = 2000
LINK_BATCH = 2000
FOLLOW_BATCH = 500
CHUNK = 500
IMPORT_INLINE = 50  # more tracks than this from one import: resolved by a reconcile job instead
_CLOSED_WISHLIST = ("added", "dismissed")


@dataclass(slots=True)
class Verdict:
    """Whether a track is the expected recording: ``verified``, ``review`` (a person decides) or ``rejected``."""

    state: str
    method: str
    score: int | None = None
    reason: str | None = None


# --- creating and linking ------------------------------------------------------------------------------------------


def _identifiers(identity_key: str, isrc: object, mbid: object) -> tuple[str | None, uuid.UUID | None]:
    """The ISRC and MusicBrainz recording id, also read from the identity key itself."""
    code = keys.norm_isrc(isrc)
    rec = keys.norm_uuid(mbid)
    kind = keys.kind_of(identity_key)
    if kind == "isrc" and code is None:
        code = keys.norm_isrc(identity_key.split(":", 1)[1])
    if kind == "mbrec" and rec is None:
        rec = keys.norm_uuid(identity_key.split(":", 1)[1])
    return code, uuid.UUID(rec) if rec else None


def _version_of(identity_key: str, required_version: str | None) -> str | None:
    """The wanted version: given, or the only version of a composition identity (``comp:<id>:v=<slug>``)."""
    if required_version:
        return required_version[:32]
    if keys.kind_of(identity_key) == "comp" and ":v=" in identity_key:
        slugs = identity_key.rsplit(":v=", 1)[1].split("+")
        return slugs[0][:32] if len(slugs) == 1 and slugs[0] else None
    return None


def _find_existing(db: Session, identity_key: str, isrc: str | None,
                   mbid: uuid.UUID | None) -> MissingRecording | None:  # fmt: skip
    row = db.scalar(select(MissingRecording).where(MissingRecording.identity_key == identity_key))
    if row is not None:
        return row
    if mbid is not None:
        row = db.scalar(select(MissingRecording).where(MissingRecording.musicbrainz_recording_id == mbid)
                        .order_by(MissingRecording.created_at).limit(1))  # fmt: skip
        if row is not None:
            return row
    if isrc is not None:
        return db.scalar(select(MissingRecording).where(MissingRecording.isrc == isrc)
                         .order_by(MissingRecording.created_at).limit(1))  # fmt: skip
    return None


def _fill(row: MissingRecording, values: dict[str, Any]) -> None:
    """Fill what the row doesn't know yet (never overwrites)."""
    for key, value in values.items():
        if value is not None and getattr(row, key) in (None, ""):
            setattr(row, key, value)


def ensure(db: Session, *, identity_key: str, title: str, artist_name: str | None = None,
           release_title: str | None = None, length_ms: int | None = None, isrc: str | None = None,
           musicbrainz_recording_id: uuid.UUID | None = None, external_recording_id: uuid.UUID | None = None,
           composition_id: uuid.UUID | None = None, artist_id: uuid.UUID | None = None,
           edition_id: uuid.UUID | None = None, edition_track_id: uuid.UUID | None = None,
           required_version: str | None = None, source: str = "catalog") -> MissingRecording:  # fmt: skip
    """The missing recording for this identity, created when there's none (also found by ``isrc`` /
    ``musicbrainz_recording_id`` when the identity key differs). Concurrency-safe (unique ``identity_key``)."""
    if not identity_key or keys.kind_of(identity_key) not in keys.PREFIXES:
        raise ValidationFailed({"identity_key": ["a stable identity (keys.identity_key)"]})
    code, mbid = _identifiers(identity_key, isrc, musicbrainz_recording_id)
    values = {"title": (title or "").strip()[:500] or "Untitled", "artist_name": (artist_name or None) and artist_name[:500],
              "release_title": (release_title or None) and release_title[:500], "length_ms": length_ms, "isrc": code,
              "musicbrainz_recording_id": mbid, "external_recording_id": external_recording_id,
              "composition_id": composition_id, "artist_id": artist_id, "edition_id": edition_id,
              "edition_track_id": edition_track_id,
              "required_version": _version_of(identity_key, required_version)}  # fmt: skip
    row = _find_existing(db, identity_key, code, mbid)
    if row is None:
        new_id = db.execute(insert(MissingRecording).values(
            id=uuid.uuid4(), identity_key=identity_key, discovery_source=source[:24], **values)
            .on_conflict_do_nothing(index_elements=[MissingRecording.identity_key])
            .returning(MissingRecording.id)).scalar()  # fmt: skip
        row = (
            db.get(MissingRecording, new_id)
            if new_id is not None
            else _find_existing(db, identity_key, code, mbid)
        )
        assert row is not None
        return row
    _fill(row, {k: v for k, v in values.items() if k != "title"})
    db.flush()
    return row


def _spec(req: CollectionRequirement, et: tuple[str | None, uuid.UUID | None] | None) -> dict[str, Any]:
    constraint = req.version_constraint or {}
    wanted = constraint.get("version") or constraint.get("required")
    return {"identity_key": req.identity_key, "title": req.title or "Untitled", "artist_name": req.artist_name,
            "release_title": req.release_title, "length_ms": req.length_ms,
            "isrc": et[0] if et else None, "musicbrainz_recording_id": et[1] if et else None,
            "external_recording_id": req.external_recording_id, "composition_id": req.composition_id,
            "artist_id": req.artist_id, "edition_id": req.edition_id, "edition_track_id": req.edition_track_id,
            "required_version": wanted if isinstance(wanted, str) else None,
            "source": {"catalog": "catalog", "rule": "catalog"}.get(req.source, req.source)}  # fmt: skip


def _link(db: Session, reqs: list[CollectionRequirement]) -> list[uuid.UUID]:
    """Missing recordings for these requirements (created when needed), linked to them; returns the ids touched."""
    if not reqs:
        return []
    track_ids = [r.edition_track_id for r in reqs if r.edition_track_id is not None]
    known: dict[uuid.UUID, tuple[str | None, uuid.UUID | None]] = {}
    if track_ids:
        for tid, isrc, mbid in db.execute(select(ReleaseEditionTrack.id, ReleaseEditionTrack.isrc,
                                                 ReleaseEditionTrack.musicbrainz_recording_id)
                                          .where(in_values(ReleaseEditionTrack.id, track_ids))):  # fmt: skip
            known[tid] = (isrc, mbid)
    touched: list[uuid.UUID] = []
    by_key: dict[str, uuid.UUID] = {}
    for req in reqs:
        if req.identity_key not in by_key:
            spec = _spec(req, known.get(req.edition_track_id) if req.edition_track_id else None)
            by_key[req.identity_key] = ensure(db, **spec).id
        mid = by_key[req.identity_key]
        if req.missing_recording_id != mid:
            req.missing_recording_id = mid
        touched.append(mid)
    db.flush()
    return list(dict.fromkeys(touched))


def _wanted(db: Session, missing_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Which of these are still wanted: an eligible requirement that isn't satisfied, or an open wishlist entry."""
    if not missing_ids:
        return set()
    by_req = set(db.scalars(select(CollectionRequirement.missing_recording_id).where(
        in_values(CollectionRequirement.missing_recording_id, missing_ids), CollectionRequirement.state == "eligible",
        CollectionRequirement.satisfaction.in_(("missing", "unverified")))))  # fmt: skip
    by_wish = set(db.scalars(select(WishlistItem.missing_recording_id).where(
        in_values(WishlistItem.missing_recording_id, missing_ids), WishlistItem.status.not_in(_CLOSED_WISHLIST))))  # fmt: skip
    return {m for m in by_req | by_wish if m is not None}


def _settle(db: Session, missing_ids: list[uuid.UUID]) -> None:
    """Wanted again: ``excluded`` rows open again, and ``completed`` rows whose track is gone from the library (not
    merely unavailable) are missing again. No longer wanted by anyone (every requirement excluded or ignored by a
    person): open rows without a download on its way become ``excluded``."""
    if not missing_ids:
        return
    if len(missing_ids) > CHUNK:
        for start in range(0, len(missing_ids), CHUNK):
            _settle(db, missing_ids[start : start + CHUNK])
        return
    wanted = _wanted(db, missing_ids)
    rows = list(db.scalars(select(MissingRecording).where(in_values(MissingRecording.id, missing_ids))))
    for row in rows:
        if row.id in wanted:
            if row.status == "excluded" or (row.status == "completed" and row.resolved_track_id is None):
                row.status, row.resolved_at = "missing", None
        elif row.status in MISSING_OPEN and row.status not in ON_ITS_WAY:
            excluded = db.scalar(select(exists().where(
                CollectionRequirement.missing_recording_id == row.id,
                CollectionRequirement.state.in_(("excluded", "ignored")))))  # fmt: skip
            if excluded:
                row.status = "excluded"
    db.flush()


def for_collection(db: Session, collection: Collection) -> int:
    """Create or link missing recordings for a collection's unsatisfied eligible requirements; returns how many."""
    linked = 0
    last: uuid.UUID | None = None
    touched: list[uuid.UUID] = []
    while True:
        stmt = select(CollectionRequirement).where(
            CollectionRequirement.collection_id == collection.id, CollectionRequirement.state == "eligible",
            CollectionRequirement.satisfaction == "missing", CollectionRequirement.kind != "video",
        ).order_by(CollectionRequirement.id).limit(CHUNK)  # fmt: skip
        if last is not None:
            stmt = stmt.where(CollectionRequirement.id > last)
        reqs = list(db.scalars(stmt))
        if not reqs:
            break
        touched += _link(db, reqs)
        linked += len(reqs)
        last = reqs[-1].id
    # requirements a person excluded or ignored keep their link (the Ignored page shows where they came from)
    others = list(db.scalars(select(CollectionRequirement.missing_recording_id).where(
        CollectionRequirement.collection_id == collection.id, CollectionRequirement.missing_recording_id.is_not(None),
        CollectionRequirement.state != "eligible")))  # fmt: skip
    _settle(db, list(dict.fromkeys([*touched, *[m for m in others if m is not None]])))
    from sonara.services.collections import priority

    if touched:
        priority.recompute(db, touched[:CHUNK])
    return linked


def _link_unlinked(db: Session, limit: int = LINK_BATCH) -> int:
    """The scheduled pass's safety net: eligible missing requirements no missing recording is linked to yet. Found per
    collection through the (collection, state, satisfaction) index, so owned requirements (never linked) cost
    nothing."""
    unlinked = and_(CollectionRequirement.state == "eligible", CollectionRequirement.satisfaction == "missing",
                    CollectionRequirement.missing_recording_id.is_(None), CollectionRequirement.kind != "video")  # fmt: skip
    collection_ids = list(db.scalars(select(Collection.id).where(exists().where(
        CollectionRequirement.collection_id == Collection.id, unlinked)).limit(50)))  # fmt: skip
    reqs: list[CollectionRequirement] = []
    for collection_id in collection_ids:
        reqs += list(db.scalars(select(CollectionRequirement).where(
            CollectionRequirement.collection_id == collection_id, unlinked).limit(limit - len(reqs))))  # fmt: skip
        if len(reqs) >= limit:
            break
    if not reqs:
        return 0
    touched = _link(db, reqs)
    _settle(db, touched)
    from sonara.services.collections import priority

    priority.recompute(db, touched)
    return len(reqs)


# --- who sees and decides ------------------------------------------------------------------------------------------


def _visible(user: User, collection_id: uuid.UUID | None = None) -> Any:
    """Missing recordings the user may see: wanted by a collection they can see (or by ``collection_id``), or on their
    own wishlist."""
    wanted = (
        select(CollectionRequirement.missing_recording_id)
        .join(Collection, Collection.id == CollectionRequirement.collection_id)
        .where(CollectionRequirement.missing_recording_id.is_not(None), access.visible(user))
    )
    if collection_id is not None:
        return MissingRecording.id.in_(wanted.where(Collection.id == collection_id))
    mine = select(WishlistItem.missing_recording_id).where(WishlistItem.user_id == user.id,
                                                           WishlistItem.missing_recording_id.is_not(None))  # fmt: skip
    return or_(MissingRecording.id.in_(wanted), MissingRecording.id.in_(mine))


def get_row(db: Session, user: User, missing_id: uuid.UUID, *, lock: bool = False) -> MissingRecording:
    """A missing recording the user may see (404 otherwise)."""
    stmt = select(MissingRecording).where(MissingRecording.id == missing_id, _visible(user))
    if lock:
        stmt = stmt.with_for_update(of=MissingRecording)
    row = db.scalar(stmt)
    if row is None:
        raise NotFound("Missing recording not found.")
    return row


def wanting_collections(
    db: Session, missing_id: uuid.UUID, *, eligible_only: bool = True
) -> list[Collection]:
    stmt = (
        select(Collection)
        .join(CollectionRequirement, CollectionRequirement.collection_id == Collection.id)
        .where(CollectionRequirement.missing_recording_id == missing_id)
    )
    if eligible_only:
        stmt = stmt.where(CollectionRequirement.state == "eligible")
    return list(db.scalars(stmt.distinct()))


def can_decide(db: Session, user: User, missing: MissingRecording) -> bool:
    """Whether the user may decide for everyone who wants this recording (ignore, restore, priority, accept or reject
    a result): a collection or acquisition manager, or someone who can edit every collection that wants it and
    isn't overruling another person's wishlist."""
    if user.has_permission("collections.manage") or user.has_permission("acquisition.manage"):
        return True
    wishers = set(db.scalars(select(WishlistItem.user_id).where(
        WishlistItem.missing_recording_id == missing.id, WishlistItem.status.not_in(_CLOSED_WISHLIST))))  # fmt: skip
    if wishers - {user.id}:
        return False
    collections = wanting_collections(db, missing.id)
    if not collections and not wishers:
        return False
    return all(access.can_edit(access.access(db, user, c)) for c in collections)


def require_decide(db: Session, user: User, missing: MissingRecording) -> None:
    if not can_decide(db, user, missing):
        raise Forbidden("Other people's collections want this recording too; a collection manager decides for "
                        "everyone.", details={"reason": "shared"})  # fmt: skip


# --- listing ---------------------------------------------------------------------------------------------------------


def _statuses(status: str | None) -> tuple[str, ...] | None:
    if status in (None, "", "open"):
        return MISSING_OPEN
    if status == "all":
        return None
    parts = tuple(dict.fromkeys(s.strip() for s in status.split(",") if s.strip()))
    unknown = [p for p in parts if p not in MISSING_STATUSES]
    if unknown or not parts:
        raise ValidationFailed({"status": [f"open, all or among {', '.join(MISSING_STATUSES)}"]})
    return parts


def _effective_sql() -> Any:
    return func.coalesce(MissingRecording.priority_override, MissingRecording.priority_score)


def _collections_of(db: Session, user: User, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict[str, Any]]]:
    out: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    if not ids:
        return out
    for mid, cid, name in db.execute(
        select(CollectionRequirement.missing_recording_id, Collection.id, Collection.name)
        .join(Collection, Collection.id == CollectionRequirement.collection_id)
        .where(in_values(CollectionRequirement.missing_recording_id, ids), access.visible(user))
        .distinct().order_by(Collection.name)
    ):  # fmt: skip
        if mid is not None:
            out[mid].append({"id": str(cid), "name": name})
    return out


def _jobs_of(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, DownloadJob]:
    if not ids:
        return {}
    return {j.id: j for j in db.scalars(select(DownloadJob).where(in_values(DownloadJob.id, ids)))}


def _job_out(job: DownloadJob | None) -> dict[str, Any] | None:
    if job is None:
        return None
    return {"id": str(job.id), "state": job.state, "message": job.message, "progress": job.progress,
            "failure_kind": job.failure_kind, "created_at": job.created_at.isoformat() if job.created_at else None,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None}  # fmt: skip


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def item_out(
    m: MissingRecording, *, collections: list[dict[str, Any]], job: DownloadJob | None
) -> dict[str, Any]:
    candidates = [c for c in (m.source_candidates or []) if isinstance(c, dict)]
    authorized = [c for c in candidates if c.get("authorized") and not c.get("rejected")]
    return {"id": str(m.id), "identity_key": m.identity_key, "title": m.title, "artist_name": m.artist_name,
            "release_title": m.release_title, "length_ms": m.length_ms, "isrc": m.isrc,
            "musicbrainz_recording_id": str(m.musicbrainz_recording_id) if m.musicbrainz_recording_id else None,
            "required_version": m.required_version, "quality_constraint": m.quality_constraint or {},
            "status": m.status, "priority": m.priority_override if m.priority_override is not None else m.priority_score,
            "priority_score": m.priority_score, "priority_override": m.priority_override,
            "candidate_confidence": m.candidate_confidence, "candidates": len(candidates),
            "authorized_candidates": len(authorized), "discovered_at": _iso(m.discovered_at),
            "discovery_source": m.discovery_source, "last_searched_at": _iso(m.last_searched_at),
            "search_count": m.search_count, "next_retry_at": _iso(m.next_retry_at),
            "deferred_reason": m.deferred_reason, "failure": m.failure, "decision": m.decision,
            "decided_at": _iso(m.decided_at), "download_job": _job_out(job),
            "resolved_track_id": str(m.resolved_track_id) if m.resolved_track_id else None,
            "resolved_at": _iso(m.resolved_at), "collections": collections[:5],
            "collections_count": len(collections)}  # fmt: skip


def page(db: Session, user: User, *, status: str | None = "open", collection_id: uuid.UUID | None = None,
         q: str | None = None, sort: str = "priority", limit: int = 50,
         cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /library/missing-recordings`` (and ``GET /collections/{id}/missing`` with ``collection_id``): missing
    recordings of collections the user can see. ``status``: ``open`` (default), ``all`` or one status; ``sort``
    ``priority``, ``discovered``, ``title``. Cursor pagination."""
    if sort not in ("priority", "discovered", "title"):
        raise ValidationFailed({"sort": ["priority, discovered or title"]})
    statuses = _statuses(status)
    stmt = select(MissingRecording).where(_visible(user, collection_id))
    if statuses is not None:
        stmt = stmt.where(MissingRecording.status.in_(statuses))
    if q and q.strip():
        like = f"%{q.strip().replace('%', '').replace('_', ' ')}%"
        stmt = stmt.where(or_(MissingRecording.title.ilike(like), MissingRecording.artist_name.ilike(like),
                              MissingRecording.release_title.ilike(like)))  # fmt: skip
    eff = _effective_sql()
    if sort == "priority":
        if cursor:
            value, when, last = decode_cursor(cursor, 3)
            moment = datetime.fromisoformat(str(when))
            stmt = stmt.where(or_(eff < int(value), and_(eff == int(value), or_(
                MissingRecording.discovered_at > moment,
                and_(MissingRecording.discovered_at == moment, MissingRecording.id > uuid.UUID(str(last)))))))  # fmt: skip
        stmt = stmt.order_by(eff.desc(), MissingRecording.discovered_at, MissingRecording.id)
    elif sort == "discovered":
        if cursor:
            when, last = decode_cursor(cursor, 2)
            moment = datetime.fromisoformat(str(when))
            stmt = stmt.where(or_(MissingRecording.discovered_at < moment, and_(
                MissingRecording.discovered_at == moment, MissingRecording.id < uuid.UUID(str(last)))))  # fmt: skip
        stmt = stmt.order_by(MissingRecording.discovered_at.desc(), MissingRecording.id.desc())
    else:
        if cursor:
            title, last = decode_cursor(cursor, 2)
            stmt = stmt.where(or_(MissingRecording.title > str(title), and_(
                MissingRecording.title == str(title), MissingRecording.id > uuid.UUID(str(last)))))  # fmt: skip
        stmt = stmt.order_by(MissingRecording.title, MissingRecording.id)
    try:
        rows = list(db.scalars(stmt.limit(limit + 1)))
    except (ValueError, TypeError) as exc:  # a cursor that decodes to the wrong types
        raise ValidationFailed({"cursor": ["invalid"]}) from exc
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = None
    if more and rows:
        last_row = rows[-1]
        if sort == "priority":
            value = (
                last_row.priority_override
                if last_row.priority_override is not None
                else last_row.priority_score
            )
            nxt = encode_cursor([value, last_row.discovered_at.isoformat(), str(last_row.id)])
        elif sort == "discovered":
            nxt = encode_cursor([last_row.discovered_at.isoformat(), str(last_row.id)])
        else:
            nxt = encode_cursor([last_row.title, str(last_row.id)])
    ids = [r.id for r in rows]
    names = _collections_of(db, user, ids)
    found = _jobs_of(db, [r.download_job_id for r in rows if r.download_job_id])
    return [item_out(r, collections=names.get(r.id, []),
                     job=found.get(r.download_job_id) if r.download_job_id else None) for r in rows], nxt  # fmt: skip


def counts(db: Session, user: User, *, collection_id: uuid.UUID | None = None) -> dict[str, int]:
    """``GET /library/missing-recordings/counts``: how many in each status."""
    out = dict.fromkeys(MISSING_STATUSES, 0)
    for status, n in db.execute(select(MissingRecording.status, func.count()).where(_visible(user, collection_id))
                                .group_by(MissingRecording.status)):  # fmt: skip
        out[status] = int(n)
    out["open"] = sum(out[s] for s in MISSING_OPEN)
    out["total"] = sum(out[s] for s in MISSING_STATUSES)
    out["deferred"] = int(db.scalar(select(func.count()).select_from(MissingRecording).where(
        _visible(user, collection_id), MissingRecording.deferred_reason.is_not(None),
        MissingRecording.status.in_(MISSING_OPEN))) or 0)  # fmt: skip
    return out


def get(db: Session, user: User, missing_id: uuid.UUID) -> dict[str, Any]:
    """``GET /library/missing-recordings/{id}``: the record with its candidate sources, candidate library matches,
    collections that want it, the download job and the decision trail."""
    from sonara.services.collections import acquire, priority

    m = get_row(db, user, missing_id)
    names = _collections_of(db, user, [m.id]).get(m.id, [])
    job = db.get(DownloadJob, m.download_job_id) if m.download_job_id else None
    out = item_out(m, collections=names, job=job)
    out["collections"] = names
    out["source_candidates"] = [c for c in (m.source_candidates or []) if isinstance(c, dict)]
    matches = []
    for rm, title in db.execute(select(RecordingMatch, Track.title).join(Track, Track.id == RecordingMatch.track_id)
                                .where(RecordingMatch.identity_key == m.identity_key)
                                .order_by(RecordingMatch.confidence.desc().nulls_last()).limit(20)):  # fmt: skip
        matches.append({"id": str(rm.id), "track_id": str(rm.track_id), "title": title, "state": rm.state,
                        "confidence": rm.confidence, "method": rm.method})  # fmt: skip
    out["matches"] = matches
    out["wishlist"] = [{"id": str(w.id), "status": w.status, "message": w.message} for w in db.scalars(
        select(WishlistItem).where(WishlistItem.missing_recording_id == m.id, WishlistItem.user_id == user.id))]  # fmt: skip
    out["missing_originals"] = [{"track_id": str(r.track_id), "status": r.status, "title": t} for r, t in db.execute(
        select(MissingOriginalRecord, Track.title).join(Track, Track.id == MissingOriginalRecord.track_id)
        .where(originals_clause(m)).limit(10))] if originals_clause(m) is not None else []  # fmt: skip
    decided_by = db.get(User, m.decided_by_id) if m.decided_by_id else None
    out["decided_by"] = (decided_by.display_name or decided_by.username) if decided_by else None
    out["priority_factors"] = priority.describe(priority.factors(db, m, viewer_id=user.id))
    policies = []
    for collection in wanting_collections(db, m.id):
        if access.access(db, user, collection) is None:
            continue
        mode, source = acquire.effective_mode(db, collection, m)
        policies.append(
            {"collection_id": str(collection.id), "name": collection.name, "mode": mode, "source": source}
        )
    out["policies"] = policies
    out["can"] = {"acquire": user.has_permission("acquisition.request"),
                  "approve": user.has_permission("acquisition.approve"), "decide": can_decide(db, user, m)}  # fmt: skip
    return out


def originals_clause(m: MissingRecording) -> Any:
    """Missing-original records (Phase 33) that are about this recording (linked, never duplicated)."""
    conditions = []
    if m.musicbrainz_recording_id is not None:
        conditions.append(MissingOriginalRecord.musicbrainz_recording_id == m.musicbrainz_recording_id)
    if m.external_recording_id is not None:
        conditions.append(MissingOriginalRecord.candidate_recording_id == m.external_recording_id)
    if m.composition_id is not None and m.required_version is None:
        conditions.append(MissingOriginalRecord.composition_id == m.composition_id)
    return or_(*conditions) if conditions else None


# --- actions ---------------------------------------------------------------------------------------------------------


def _answer(m: MissingRecording, message: str | None = None) -> dict[str, Any]:
    return {"id": str(m.id), "status": m.status, "message": message,
            "job_id": str(m.download_job_id) if m.download_job_id else None}  # fmt: skip


def act(db: Session, user: User, missing_id: uuid.UUID, action: str, **options: Any) -> dict[str, Any]:
    """``POST /library/missing-recordings/{id}/{action}`` (``ACTIONS``). ``acquire`` needs ``acquisition.request``
    (without it the person gets a wishlist entry), ``approve`` ``acquisition.approve``; ``search`` is budgeted.
    Returns ``{id, status, message, job_id}``."""
    from sonara.services.collections import acquire

    if action not in ACTIONS:
        raise ValidationFailed({"action": [f"one of {', '.join(ACTIONS)}"]})
    if action in ("search", "acquire", "approve", "wishlist"):
        require_enabled(db)
    m = get_row(db, user, missing_id, lock=True)
    if action == "search":
        return acquire.search_action(db, user, m)
    if action == "acquire":
        return acquire.request(db, user, m, automatic=False,
                               collection=options.get("collection") or acquire.context_collection(db, user, m))  # fmt: skip
    if action == "wishlist":
        return acquire.to_wishlist(db, user, m)
    if action == "approve":
        return acquire.approve(db, user, m)
    if action == "reject":
        return acquire.reject(db, user, m)
    if action == "ignore":
        require_decide(db, user, m)
        if m.status == "completed":
            return _answer(m, "It's already in the library.")
        was_review = m.status in ("review", "awaiting_approval")
        m.status, m.decision, m.decided_by_id, m.decided_at = "ignored", "ignored", user.id, utcnow()
        m.next_retry_at, m.deferred_reason = None, None
        db.flush()
        if was_review:
            review_changed(db, m)
        return _answer(m, "Ignored: nothing will look for it until it's restored.")
    # restore
    require_decide(db, user, m)
    if m.status not in ("ignored", "excluded", "unavailable", "temporarily_unavailable", "failed", "review"):
        return _answer(m, "Nothing to restore.")
    m.status, m.decision, m.decided_by_id, m.decided_at = "missing", "restored", user.id, utcnow()
    m.failure, m.next_retry_at, m.deferred_reason, m.empty_searches = None, None, None, 0
    db.flush()
    _settle(db, [m.id])
    return _answer(m, "Restored: it's missing again." if m.status == "missing" else None)


def bulk(db: Session, user: User, missing_ids: list[uuid.UUID], action: str) -> dict[str, Any]:
    """``POST /library/missing-recordings/actions``: ``{items: [{id, ok, status, message}]}`` (each on its own)."""
    from sonara.core.errors import SonaraError

    if action not in ACTIONS:
        raise ValidationFailed({"action": [f"one of {', '.join(ACTIONS)}"]})
    if action == "search" and len(missing_ids) > 20:
        raise ValidationFailed({"ids": ["search at most 20 at a time"]})
    items = []
    for mid in list(dict.fromkeys(missing_ids)):
        try:
            with db.begin_nested():
                result = act(db, user, mid, action)
            items.append(
                {"id": str(mid), "ok": True, "status": result.get("status"), "message": result.get("message")}
            )
        except SonaraError as exc:
            items.append({"id": str(mid), "ok": False, "status": None, "message": exc.message})
    return {"items": items}


def set_priority(db: Session, user: User, missing_id: uuid.UUID, value: int | None) -> dict[str, Any]:
    """``PATCH /library/missing-recordings/{id}``: a manual priority override (-100..100, null clears)."""
    m = get_row(db, user, missing_id, lock=True)
    if value is not None and not -100 <= value <= 100:
        raise ValidationFailed({"priority_override": ["between -100 and 100"]})
    if can_decide(db, user, m):
        m.priority_override = value
    else:
        # someone else wants it too: the override orders their own collections' requests only
        editable = [
            c.id for c in wanting_collections(db, m.id) if access.can_edit(access.access(db, user, c))
        ]
        if not editable:
            raise Forbidden("You can't change this recording's priority.", details={"reason": "shared"})
        db.execute(update(CollectionRequirement).where(CollectionRequirement.missing_recording_id == m.id,
                                                       CollectionRequirement.collection_id.in_(editable))
                   .values(priority_override=value))  # fmt: skip
    db.flush()
    return get(db, user, m.id)


# --- acquisition history -------------------------------------------------------------------------------------------

HISTORY_ACTIONS = ("acquisition_requested", "recording_acquired", "acquisition_failed", "duplicate_avoided")


def history_page(db: Session, user: User, *, collection_id: uuid.UUID | None = None, limit: int = 50,
                 cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /library/missing-recordings/history``: acquisitions for collections the user can see (requested,
    acquired and verified, failed, duplicates avoided), newest first. Kept in ``collection_history``, so it outlives
    the downloads list being cleared."""
    from sonara.models import CollectionHistory

    visible = select(Collection.id).where(access.visible(user))
    if collection_id is not None:
        visible = visible.where(Collection.id == collection_id)
    stmt = select(CollectionHistory).where(CollectionHistory.action.in_(HISTORY_ACTIONS))
    if collection_id is not None:
        stmt = stmt.where(CollectionHistory.collection_id.in_(visible))
    else:
        stmt = stmt.where(or_(CollectionHistory.collection_id.in_(visible),
                              and_(CollectionHistory.collection_id.is_(None), CollectionHistory.user_id == user.id)))  # fmt: skip
    if cursor:
        when, last = decode_cursor(cursor, 2)
        try:
            moment, last_id = datetime.fromisoformat(str(when)), uuid.UUID(str(last))
        except ValueError as exc:
            raise ValidationFailed({"cursor": ["invalid"]}) from exc
        stmt = stmt.where(or_(CollectionHistory.created_at < moment,
                              and_(CollectionHistory.created_at == moment, CollectionHistory.id < last_id)))  # fmt: skip
    rows = list(db.scalars(stmt.order_by(CollectionHistory.created_at.desc(), CollectionHistory.id.desc())
                           .limit(limit + 1)))  # fmt: skip
    nxt = None
    if len(rows) > limit:
        rows = rows[:limit]
        nxt = encode_cursor([rows[-1].created_at.isoformat(), str(rows[-1].id)])
    actors = {u.id: (u.display_name or u.username) for u in db.scalars(
        select(User).where(User.id.in_({r.actor_id for r in rows if r.actor_id})))} if rows else {}  # fmt: skip
    out = []
    for r in rows:
        d = r.details or {}
        out.append({"id": str(r.id), "action": r.action, "collection_id": str(r.collection_id) if r.collection_id else None,
                    "collection_name": d.get("name"), "title": d.get("title"), "artist": d.get("artist"),
                    "missing_recording_id": d.get("missing_recording_id"), "job_id": d.get("job_id"),
                    "track_id": d.get("track_id"), "reason": d.get("reason"), "automatic": d.get("automatic"),
                    "verified": r.verified, "count": r.count, "actor": actors.get(r.actor_id) if r.actor_id else None,
                    "at": r.created_at.isoformat(), "updated_at": r.updated_at.isoformat()})  # fmt: skip
    return out, nxt


# --- verification and resolution -----------------------------------------------------------------------------------


def _other_versions(db: Session, track: Track) -> set[str]:
    """The track's version types that make it something other than the original recording."""
    from sonara.services.versions import service as versions_service

    slugs = set(versions_service.known_types(db, [track]).get(track.id, []))
    types = versions_service.types_map(db)
    return {
        s for s in slugs - set(PLAIN) if s not in types or types[s].category not in ("original", "release")
    }


def _rejected_tracks(m: MissingRecording) -> set[str]:
    failure = m.failure or {}
    return {str(t) for t in failure.get("rejected_track_ids") or []}


def verify(db: Session, missing: MissingRecording, track: Track) -> Verdict:
    """Is ``track`` the recording ``missing`` expects? Identifiers verify; a person's verified match verifies; else
    Sonara's matching score (artist, title, duration) with the version veto: at the automatic threshold it verifies,
    near it a person decides, below it it's another recording. Title similarity alone never verifies."""
    from sonara.services import matching
    from sonara.services.settings import MatchingSettings, get_group

    if (
        missing.musicbrainz_recording_id is not None
        and track.musicbrainz_recording_id == missing.musicbrainz_recording_id
    ):
        return Verdict("verified", "musicbrainz", 100)
    if missing.isrc and track.isrc and track.isrc.upper() == missing.isrc.upper():
        return Verdict("verified", "isrc", 100)
    if str(track.id) in _rejected_tracks(missing):
        return Verdict("rejected", "person", reason="A person said this recording isn't the one wanted.")
    rm = db.scalar(select(RecordingMatch).where(RecordingMatch.identity_key == missing.identity_key,
                                                RecordingMatch.track_id == track.id))  # fmt: skip
    if rm is not None and rm.state == "verified":
        return Verdict("verified", "match", round((rm.confidence or 1.0) * 100))
    if rm is not None and rm.state == "rejected":
        return Verdict("rejected", "match", reason="This recording was rejected for it before.")
    other = _other_versions(db, track)
    wanted = missing.required_version
    if wanted:
        from sonara.services.versions import service as versions_service

        slugs = set(versions_service.known_types(db, [track]).get(track.id, []))
        if wanted not in slugs:
            return Verdict(
                "rejected", "version", reason=f"It isn't the {wanted.replace('_', ' ')} version wanted."
            )
    elif other:
        names = ", ".join(sorted(s.replace("_", " ") for s in other))
        return Verdict(
            "rejected", "version", reason=f"It's another version ({names}), not the original recording."
        )
    if not missing.artist_name:
        return Verdict("review", "score", reason="Without an artist it can't be checked automatically.")
    title = matching.core_title(missing.title) if wanted else missing.title
    candidate = matching._candidate(track)
    if wanted:
        candidate.title, candidate.version_tags = matching.core_title(track.title), []
    ref = matching.TrackRef(title=title, artists=(missing.artist_name,), album=missing.release_title,
                            duration_ms=missing.length_ms)  # fmt: skip
    scored = matching.score(ref, candidate)
    cfg = get_group(db, "matching", MatchingSettings)
    automatic = max(cfg.auto_threshold, round(settings(db).min_match_confidence * 100))
    if scored.score >= automatic and not scored.factors.get("fuzzy_title"):
        return Verdict("verified", "score", scored.score)
    if scored.score >= cfg.review_threshold:
        return Verdict("review", "score", scored.score, "It looks close, but not close enough to be sure.")
    return Verdict("rejected", "score", scored.score, "It doesn't look like the recording wanted.")


def _owned_by_identifier(db: Session, m: MissingRecording) -> uuid.UUID | None:
    """An owned track with the recording's MusicBrainz id or ISRC (availability doesn't matter), or a verified
    match."""
    if m.musicbrainz_recording_id is not None:
        found = db.scalar(select(Track.id).where(Track.musicbrainz_recording_id == m.musicbrainz_recording_id)
                          .order_by(Track.created_at).limit(1))  # fmt: skip
        if found is not None:
            return found
    if m.isrc:
        found = db.scalar(select(Track.id).where(Track.isrc == m.isrc).order_by(Track.created_at).limit(1))
        if found is not None:
            return found
    return db.scalar(select(RecordingMatch.track_id).where(RecordingMatch.identity_key == m.identity_key,
                                                           RecordingMatch.state == "verified").limit(1))  # fmt: skip


@dataclass(slots=True)
class _Satisfied:
    requirement_id: uuid.UUID
    track_id: uuid.UUID
    missing_id: uuid.UUID
    job_id: uuid.UUID | None
    title: str | None = None
    artist: str | None = None
    recorded: bool = False  # satisfied by the matching pass that ran first (its history entry is written)


def resolve(db: Session, m: MissingRecording, track_id: uuid.UUID, *, job_id: uuid.UUID | None = None,
            method: str = "identifier", decided_by: User | None = None, score: int | None = None,
            done: dict[uuid.UUID, list[_Satisfied]] | None = None) -> int:  # fmt: skip
    """Mark the recording found (``completed``) and the requirements that wanted it satisfied in every collection;
    returns how many requirements. ``done`` collects them per collection for one batch of events (see
    :func:`announce`); without it they're announced now. A result verified by the matching score or by a person is
    kept as a verified recording match too, so later catalog rebuilds see the same verdict."""
    now = utcnow()
    m.status, m.resolved_track_id, m.resolved_at = "completed", track_id, now
    m.failure = None
    m.next_retry_at, m.deferred_reason = None, None
    if decided_by is not None:
        m.decision, m.decided_by_id, m.decided_at = "approved", decided_by.id, now
    satisfied: dict[uuid.UUID, list[_Satisfied]] = done if done is not None else defaultdict(list)
    if method in ("score", "person"):
        _verified_match(db, m, track_id, method=method, score=score, job_id=job_id, person=decided_by)
    match_id = db.scalar(select(RecordingMatch.id).where(RecordingMatch.identity_key == m.identity_key,
                                                         RecordingMatch.track_id == track_id))  # fmt: skip
    reqs = list(db.scalars(select(CollectionRequirement).where(
        or_(CollectionRequirement.missing_recording_id == m.id, CollectionRequirement.identity_key == m.identity_key),
        CollectionRequirement.state == "eligible",
        CollectionRequirement.satisfaction.in_(("missing", "unverified")),
        CollectionRequirement.kind != "video")))  # fmt: skip
    for req in reqs:
        req.satisfaction, req.satisfied_track_id, req.satisfied_at = "owned", track_id, now
        req.missing_recording_id = m.id
        if match_id is not None:
            req.match_id = match_id
        satisfied[req.collection_id].append(
            _Satisfied(req.id, track_id, m.id, job_id, m.title, m.artist_name)
        )
    # requirements of this recording that the matching pass (``matching.match_tracks``, run first on the same tracks)
    # already satisfied with this track: still announced once, as nothing said so while the recording was open
    for req in db.scalars(select(CollectionRequirement).where(
            CollectionRequirement.missing_recording_id == m.id, CollectionRequirement.state == "eligible",
            CollectionRequirement.satisfaction.in_(("owned", "owned_quality_fail")),
            CollectionRequirement.satisfied_track_id == track_id, CollectionRequirement.kind != "video")):  # fmt: skip
        satisfied[req.collection_id].append(
            _Satisfied(req.id, track_id, m.id, job_id, m.title, m.artist_name, recorded=True)
        )
    for item in db.scalars(select(WishlistItem).where(WishlistItem.missing_recording_id == m.id,
                                                      WishlistItem.status.not_in(_CLOSED_WISHLIST))):  # fmt: skip
        item.track_id, item.status, item.resolved_at, item.message = track_id, "added", now, None
    clause = originals_clause(m)
    if clause is not None:
        from sonara.services.external_discovery import missing as missing_originals

        for version_id in db.scalars(select(MissingOriginalRecord.track_id).where(clause).limit(20)):
            missing_originals.touch(db, version_id)
    db.flush()
    if done is None:
        announce(db, satisfied, acquired=job_id is not None)
    return len(reqs)


def _verified_match(db: Session, m: MissingRecording, track_id: uuid.UUID, *, method: str, score: int | None,
                    job_id: uuid.UUID | None, person: User | None) -> None:  # fmt: skip
    """Record the verdict in ``recording_matches`` (one per expected recording and track): a person's acceptance as a
    reviewed match, Sonara's verification of a download as an automatic one. A reviewed row is never overwritten."""
    now = utcnow()
    evidence = {
        "source": "collections_acquisition",
        "score": score,
        "job_id": str(job_id) if job_id else None,
    }
    values: dict[str, Any] = {"state": "verified", "confidence": round((score or 100) / 100, 3),
                              "method": "person" if method == "person" else "acquisition_verified",
                              "evidence": evidence, "origin": "user" if person is not None else "auto",
                              "edition_track_id": m.edition_track_id,
                              "external_recording_id": m.external_recording_id}  # fmt: skip
    if person is not None:
        values.update(reviewed_by_id=person.id, reviewed_at=now)
    existing = db.scalar(select(RecordingMatch).where(RecordingMatch.identity_key == m.identity_key,
                                                      RecordingMatch.track_id == track_id))  # fmt: skip
    if existing is None:
        db.execute(insert(RecordingMatch).values(id=uuid.uuid4(), identity_key=m.identity_key, track_id=track_id,
                                                 **values).on_conflict_do_nothing())  # fmt: skip
    elif existing.reviewed_at is None or person is not None:
        for key, value in values.items():
            setattr(existing, key, value)
    db.flush()


def announce(db: Session, satisfied: dict[uuid.UUID, list[_Satisfied]], *, acquired: bool) -> None:
    """One event, one history entry and one statistics update per collection for a batch of resolutions."""
    from sonara.services.collections import completeness

    for collection_id, items in satisfied.items():
        collection = db.get(Collection, collection_id)
        if collection is None or not items:
            continue
        one = items[0] if len(items) == 1 else None
        events.emit(db, "collection.requirement_satisfied", collection, {
            "requirement_id": str(one.requirement_id) if one else None, "track_id": str(one.track_id) if one else None,
            "job_id": str(one.job_id) if one and one.job_id else None,
            "missing_recording_id": str(one.missing_id) if one else None, "count": len(items)})  # fmt: skip
        for item in items:
            if item.job_id is not None:
                history.record(db, collection, "recording_acquired", verified=True, details={
                    "missing_recording_id": str(item.missing_id), "track_id": str(item.track_id),
                    "job_id": str(item.job_id), "requirement_id": str(item.requirement_id), "title": item.title,
                    "artist": item.artist})  # fmt: skip
        matched = [i for i in items if i.job_id is None and not i.recorded]
        if matched:
            history.record(db, collection, "requirement_matched", verified=True, merge=True,
                           details={"count": len(matched)})  # fmt: skip
        _quality_of(db, collection, items)
        try:
            with db.begin_nested():
                completeness.recompute(db, collection)
        except NotSupported:
            pass
        events.publish(db, collection, "collection.updated", {"change": "stats"})


def _quality_of(db: Session, collection: Collection, items: list[_Satisfied]) -> None:
    """Phase 36: what arrived is judged against this collection's own quality profile (QD7: one missing recording
    serves every collection, each with its own profile); below the quality wanted it stays owned. Recordings that
    arrived as a temporary fallback (chosen as one, or measured as one under a profile that settles for it) go on
    Sonara Quality's watchlist."""
    from sonara.services.quality import collections as quality_collections

    reqs = [r for r in (db.get(CollectionRequirement, i.requirement_id) for i in items)
            if r is not None and r.satisfied_track_id is not None and r.satisfaction in ("owned", "owned_quality_fail")]  # fmt: skip
    states = quality_collections.requirement_states(
        db, collection, [(r.id, r.satisfied_track_id, r.quality_constraint) for r in reqs])  # type: ignore[misc]  # fmt: skip
    for r in reqs:
        r.quality_state = states.get(r.id)
        r.satisfaction = "owned_quality_fail" if r.quality_state == "below_quality" else "owned"
    db.flush()
    arrived = [i for i in items if i.job_id is not None]
    if arrived:
        fallbacks: dict[uuid.UUID, dict[str, Any] | None] = {}
        for i in arrived:  # the acquisition took it as a temporary fallback (acquire.select_source)
            job = db.get(DownloadJob, i.job_id)
            if job is not None and (job.origin or {}).get("quality_fallback"):
                fallbacks[i.track_id] = dict(job.origin or {})
        quality_collections.after_acquired(db, collection, [i.track_id for i in arrived], fallbacks=fallbacks)


_REVIEW_BATCH = "collections_review_batch"


def review_changed(db: Session, m: MissingRecording, *, kind: str | None = None) -> None:
    """Tell the people whose collections want it that the review queue changed (and Flow, when ``kind``). Inside
    :func:`review_batch` it's said once per collection at the end."""
    batch: dict[uuid.UUID, str | None] | None = db.info.get(_REVIEW_BATCH)
    if batch is not None:
        batch[m.id] = kind or batch.get(m.id)
        return
    _announce_review(db, {m.id: kind})


def _announce_review(db: Session, items: dict[uuid.UUID, str | None]) -> None:
    per: dict[uuid.UUID, Counter[str]] = defaultdict(Counter)
    people: set[uuid.UUID] = set()
    found: dict[uuid.UUID, Collection] = {}
    for mid, kind in items.items():
        for collection in wanting_collections(db, mid):
            found[collection.id] = collection
            if kind is not None:
                per[collection.id][kind] += 1
    for cid, collection in found.items():
        people.update(access.visible_user_ids(db, collection))
        for kind, n in per[cid].items():
            events.emit(db, "collection.review_required", collection, {"count": n, "kind": kind})
    if people:
        events.publish_to(db, sorted(people), "collection.review_changed", {"count": len(items)})


@contextlib.contextmanager
def review_batch(db: Session) -> Iterator[None]:
    """Collect review changes made inside and announce them once per collection at the end."""
    outer = db.info.get(_REVIEW_BATCH)
    if outer is not None:
        yield
        return
    db.info[_REVIEW_BATCH] = {}
    try:
        yield
    finally:
        items = db.info.pop(_REVIEW_BATCH, None) or {}
        if items:
            _announce_review(db, items)


def verify_result(db: Session, m: MissingRecording, track_id: uuid.UUID, *, job_id: uuid.UUID | None,
                  done: dict[uuid.UUID, list[_Satisfied]] | None = None) -> str:  # fmt: skip
    """Check what a download (or a wishlist entry) brought in against the recording: resolved when verified, a person
    decides otherwise (``review``, the source not offered again). Returns the verdict's state."""
    if m.status == "completed":
        return "verified"
    track = db.get(Track, track_id)
    if track is None:
        return "rejected"
    m.status = "verifying"
    verdict = verify(db, m, track)
    if verdict.state == "verified":
        resolve(db, m, track.id, job_id=job_id, method=verdict.method, score=verdict.score, done=done)
        return "verified"
    job = db.get(DownloadJob, job_id) if job_id else None
    url = job.source_url if job is not None else None
    m.status = "review"
    m.failure = {**{k: v for k, v in (m.failure or {}).items() if k == "rejected_track_ids"},
                 "kind": "verification", "message": verdict.reason, "track_id": str(track.id), "score": verdict.score,
                 "method": verdict.method, "url": url, "at": utcnow().isoformat()}  # fmt: skip
    if url:
        mark_candidate(m, url, rejected=True)
    db.flush()
    review_changed(db, m, kind="acquisition")
    return verdict.state


def mark_candidate(m: MissingRecording, url: str, *, rejected: bool) -> None:
    """Mark a source candidate rejected (never requested again for this recording)."""
    found = False
    out = []
    for c in m.source_candidates or []:
        if isinstance(c, dict) and c.get("url") == url:
            c = {**c, "rejected": rejected}
            found = True
        out.append(c)
    if not found and rejected:
        out.append({"url": url, "rejected": True, "authorized": False, "score": 0, "title": None,
                    "provider": None, "provider_name": None})  # fmt: skip
    m.source_candidates = out


def _resolve_tracks(db: Session, track_ids: list[uuid.UUID], done: dict[uuid.UUID, list[_Satisfied]]) -> int:
    """Open missing recordings these tracks verifiably are (identifier joins and verified matches, indexed)."""
    if not track_ids:
        return 0
    not_done = MissingRecording.status != "completed"
    queries = [
        select(MissingRecording.id, Track.id).join(Track, Track.isrc == MissingRecording.isrc).where(
            in_values(Track.id, track_ids), not_done, MissingRecording.isrc.is_not(None)),
        select(MissingRecording.id, Track.id).join(
            Track, Track.musicbrainz_recording_id == MissingRecording.musicbrainz_recording_id).where(
            in_values(Track.id, track_ids), not_done, MissingRecording.musicbrainz_recording_id.is_not(None)),
        select(MissingRecording.id, RecordingMatch.track_id).join(
            RecordingMatch, RecordingMatch.identity_key == MissingRecording.identity_key).where(
            in_values(RecordingMatch.track_id, track_ids), RecordingMatch.state == "verified", not_done),
    ]  # fmt: skip
    pairs: list[tuple[uuid.UUID, uuid.UUID]] = [
        (row[0], row[1]) for query in queries for row in db.execute(query)
    ]
    resolved = 0
    seen: set[uuid.UUID] = set()
    for mid, tid in pairs:
        if mid in seen:
            continue
        seen.add(mid)
        m = db.get(MissingRecording, mid)
        if m is None or m.status == "completed":
            continue
        job_id = m.download_job_id if m.status in ON_ITS_WAY else None
        resolve(db, m, tid, job_id=job_id, done=done)
        resolved += 1
    return resolved


def _any_missing(db: Session) -> bool:
    return bool(db.scalar(select(exists().where(MissingRecording.status != "completed"))))


def on_tracks_imported(db: Session, track_ids: list[uuid.UUID], *, job_id: uuid.UUID | None = None) -> int:
    """Hook from the acquisition engine and the Inbox (next to ``wishlist.on_track_imported``): mark these tracks due
    and resolve what they verifiably satisfy now. Indexed lookups only (trap T11)."""
    ids = list(dict.fromkeys(t for t in track_ids if t is not None))
    if not ids:
        return 0
    try:
        with db.begin_nested():
            if not _any_missing(db):
                return 0
            if len(ids) > IMPORT_INLINE:
                jobs.create(
                    db, "reconcile", collection=None, user=None, params={"track_ids": [str(t) for t in ids]}
                )
                return 0
            done: dict[uuid.UUID, list[_Satisfied]] = defaultdict(list)
            resolved = 0
            if job_id is not None:
                for m in list(db.scalars(select(MissingRecording).where(MissingRecording.download_job_id == job_id,
                                                                         MissingRecording.status != "completed"))):  # fmt: skip
                    if verify_result(db, m, ids[0], job_id=job_id, done=done) == "verified":
                        resolved += 1
            resolved += _resolve_tracks(db, ids, done)
            announce(db, done, acquired=job_id is not None)
            return resolved
    except Exception:
        logger.warning("could not resolve missing recordings", extra={"track_ids": [str(t) for t in ids[:5]]},
                       exc_info=True)  # fmt: skip
        return 0


def _backoff(attempts: int) -> timedelta:
    return [timedelta(hours=6), timedelta(days=1), timedelta(days=3)][min(max(attempts, 1), 3) - 1]


def _follow_jobs(db: Session, done: dict[uuid.UUID, list[_Satisfied]]) -> dict[str, int]:
    """Bring missing recordings in line with their download jobs: progress, a verified result, or a failure (which
    never resolves anything and keeps the collections as they were)."""
    out = {"followed": 0, "failed": 0, "verified": 0, "review": 0}
    rows = list(db.scalars(select(MissingRecording).where(MissingRecording.status.in_(ON_ITS_WAY))
                           .order_by(MissingRecording.updated_at).limit(FOLLOW_BATCH)))  # fmt: skip
    found = _jobs_of(db, [r.download_job_id for r in rows if r.download_job_id])
    for m in rows:
        job = found.get(m.download_job_id) if m.download_job_id else None
        if job is None:  # the download was removed from the list
            m.status, m.download_job_id = "missing", None
            out["followed"] += 1
            continue
        if job.state in ("completed", "skipped") and job.result_track_id is not None:
            state = verify_result(db, m, job.result_track_id, job_id=job.id, done=done)
            out["verified" if state == "verified" else "review"] += 1
        elif job.state in ("failed", "cancelled", "skipped"):
            m.status = "failed"
            m.failure = {**{k: v for k, v in (m.failure or {}).items() if k == "rejected_track_ids"},
                         "kind": job.failure_kind or job.state, "message": job.message, "job_id": str(job.id),
                         "at": utcnow().isoformat()}  # fmt: skip
            if job.failure_kind in ("unavailable", "policy", "invalid"):
                mark_candidate(m, job.source_url, rejected=True)
            m.next_retry_at = utcnow() + _backoff(m.search_count)
            for collection in wanting_collections(db, m.id):
                history.record(db, collection, "acquisition_failed", details={
                    "missing_recording_id": str(m.id), "title": m.title, "job_id": str(job.id),
                    "reason": job.failure_kind or job.state})  # fmt: skip
            out["failed"] += 1
        else:
            status = JOB_STATUS.get(job.state, m.status)
            if status != m.status:
                m.status = status
                out["followed"] += 1
    db.flush()
    return out


def run_reconcile(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.reconcile``): tracks with ``collections_checked_at`` null are matched
    (``matching.match_tracks``), missing recordings they satisfy are resolved after verification, statistics are
    recomputed (``completeness.recompute``), dirty edition statistics refreshed. Batched; a no-op without
    collections."""
    from sonara.services.collections import completeness

    out: dict[str, Any] = {}
    ids = list(db.scalars(select(Track.id).where(Track.collections_checked_at.is_(None)).order_by(Track.id)
                          .limit(RECONCILE_BATCH).with_for_update(skip_locked=True)))  # fmt: skip
    done: dict[uuid.UUID, list[_Satisfied]] = defaultdict(list)
    out["tracks"] = len(ids)
    out.update(check_tracks(db, ids, done))
    out["linked"] = _link_unlinked(db)
    out.update(_follow_jobs(db, done))
    announce(db, done, acquired=False)
    try:
        with db.begin_nested():
            out["edition_stats"] = completeness.refresh_edition_stats(db)
    except NotSupported:
        out["edition_stats"] = "not_built"
    from sonara.services.quality import collections as quality_collections

    out["quality"] = quality_collections.refresh_stale(db)  # Phase 36: quality states of changed recordings
    return out


def check_tracks(
    db: Session, ids: list[uuid.UUID], done: dict[uuid.UUID, list[_Satisfied]]
) -> dict[str, Any]:
    """Match tracks against expected recordings (B1), resolve what they verifiably are, and mark them checked."""
    from sonara.services.collections import matching

    out: dict[str, Any] = {"matched": 0, "resolved": 0}
    if not ids:
        return out
    try:
        with db.begin_nested():
            out["matched"] = matching.match_tracks(db, ids)
    except NotSupported:
        out["matched"] = "not_built"
    out["resolved"] = _resolve_tracks(db, ids, done)
    db.execute(update(Track).where(in_values(Track.id, ids)).values(collections_checked_at=utcnow()))
    return out


@jobs.handler("reconcile")
def _reconcile_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """A large import's tracks, checked off the import's own transaction."""
    ids = [uuid.UUID(t) for t in (job.params or {}).get("track_ids") or []]
    done: dict[uuid.UUID, list[_Satisfied]] = defaultdict(list)
    total = {"tracks": len(ids), "resolved": 0}
    for start in range(0, len(ids), RECONCILE_BATCH):
        part = check_tracks(db, ids[start : start + RECONCILE_BATCH], done)
        total["resolved"] += int(part.get("resolved") or 0)
        if not jobs.heartbeat(db, job):
            return total
    announce(db, done, acquired=False)
    return total
