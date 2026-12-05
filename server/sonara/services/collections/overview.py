"""B5 (experience): the Collections dashboard (§51.25) and the matrix view (§51.27). Overview counts come from stored
statistics (per viewer where content restrictions apply), with widgets configured in ``user_panel_preferences``
(panel ``collections_dashboard``); library-wide numbers (missing originals) say so. The matrix pages releases as rows
and requirements as cells with accessible states, with list and table alternatives.

Counts and where they come from (each says its ``scope``: ``yours`` = collections you can see, ``library`` = the
whole library):

* collections, monitored releases (``release_group`` collections with monitoring on), pending acquisitions (download
  jobs a visible collection asked for), temporarily unavailable media (owned recordings of visible collections that
  can't play now), missing videos (video collections' cached counts) — yours;
* monitored artists — your follows with monitoring on;
* complete and incomplete albums (``release_edition_stats``) and missing originals — the library; the album numbers
  are left out for people with content restrictions (stored aggregates can't respect them: trap T9);
* missing recordings and the review queue — the acquisition builder's counts (``missing.counts``,
  ``review.counts``), or ``null`` while that part isn't available.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import String, and_, case, cast, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Collection,
    CollectionHistory,
    CollectionJob,
    CollectionRequirement,
    DownloadJob,
    FollowedArtist,
    MissingOriginalRecord,
    MissingRecording,
    ReleaseEdition,
    ReleaseEditionStats,
    ReleaseGroup,
    Track,
    User,
    UserPinnedCollection,
)
from sonara.models.acquisition import ACTIVE_JOB_STATES
from sonara.models.collections import JOB_ACTIVE, MISSING_OPEN
from sonara.services.collections import access
from sonara.services.collections.base import NotSupported

RECENT = timedelta(days=30)
OWNED = ("owned", "owned_quality_fail")
ORIGINALS_OPEN = ("missing", "candidate", "wishlisted", "acquiring")

# Matrix cell states (§51.27), each with words so the state never depends on colour alone.
CELL_STATES = {
    "owned": "Owned and available",
    "missing": "Missing",
    "awaiting_acquisition": "Awaiting acquisition",
    "review": "Requires review",
    "excluded": "Excluded",
    "temporarily_unavailable": "Temporarily unavailable",
    "below_quality": "Below the quality wanted",
    "upgrade_available": "Upgrade available",
    "not_available": "Not available to you",
}
AWAITING = ("searching", "wishlisted", "queued", "acquiring", "processing", "verifying", "awaiting_approval")
REVIEWING = ("candidate_found", "review")
ROW_STATUSES = ("complete", "incomplete")
MAX_CELLS = 400


def _current(user: User) -> Any:
    return and_(access.visible(user), Collection.state.in_(("active", "paused")))


def _optional(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """A count from a part of Collections another builder owns, or None while it isn't available."""
    try:
        return fn(*args, **kwargs)
    except NotSupported:
        return None


def _album_counts(db: Session, user: User) -> dict[str, Any]:
    from sonara.services import restrictions

    if restrictions.of(user).active:
        return {
            "complete_albums": None,
            "incomplete_albums": None,
            "provisional_albums": None,
            "restricted": True,
        }
    row = db.execute(select(
        func.count().filter(ReleaseEditionStats.expected > 0, ReleaseEditionStats.missing == 0,
                            ReleaseEditionStats.owned >= ReleaseEditionStats.expected,
                            ReleaseEditionStats.provisional.is_(False)),
        func.count().filter(ReleaseEditionStats.missing > 0),
        func.count().filter(ReleaseEditionStats.provisional.is_(True), ReleaseEditionStats.expected > 0),
    ).where(ReleaseEditionStats.album_id.isnot(None))).one()  # fmt: skip
    return {"complete_albums": int(row[0]), "incomplete_albums": int(row[1]), "provisional_albums": int(row[2]),
            "restricted": False}  # fmt: skip


def counts(db: Session, user: User) -> dict[str, Any]:
    """The dashboard's numbers (see the module docstring for where each comes from)."""
    from sonara.services.collections import missing, review

    visible = _current(user)
    total = db.scalar(select(func.count()).select_from(Collection).where(visible)) or 0
    monitored_releases = db.scalar(select(func.count()).select_from(Collection).where(
        visible, Collection.kind == "release_group", Collection.monitoring != "disabled")) or 0  # fmt: skip
    monitored_artists = db.scalar(select(func.count()).select_from(FollowedArtist).where(
        FollowedArtist.user_id == user.id, FollowedArtist.monitoring != "disabled")) or 0  # fmt: skip
    visible_ids = select(cast(Collection.id, String)).where(visible)
    pending = db.scalar(select(func.count()).select_from(DownloadJob).where(
        DownloadJob.state.in_(ACTIVE_JOB_STATES), DownloadJob.origin["kind"].astext == "collection",
        DownloadJob.origin["collection_id"].astext.in_(visible_ids))) or 0  # fmt: skip
    unavailable = db.scalar(select(func.count(func.distinct(CollectionRequirement.satisfied_track_id)))
                            .join(Collection, Collection.id == CollectionRequirement.collection_id)
                            .where(visible, CollectionRequirement.state == "eligible",
                                   CollectionRequirement.satisfaction.in_(OWNED),
                                   CollectionRequirement.playable.is_(False))) or 0  # fmt: skip
    videos = db.scalar(select(func.coalesce(func.sum(Collection.missing_count), 0)).where(
        visible, Collection.kind == "video_set")) or 0  # fmt: skip
    originals = db.scalar(select(func.count()).select_from(MissingOriginalRecord)
                          .join(Track, Track.id == MissingOriginalRecord.track_id)
                          .where(MissingOriginalRecord.status.in_(ORIGINALS_OPEN))) or 0  # fmt: skip
    missing_counts = _optional(missing.counts, db, user)
    review_counts = _optional(review.counts, db, user)
    jobs_running = db.scalar(select(func.count()).select_from(CollectionJob)
                             .join(Collection, Collection.id == CollectionJob.collection_id)
                             .where(visible, CollectionJob.state.in_(JOB_ACTIVE))) or 0  # fmt: skip
    return {
        "collections": int(total),
        "monitored_artists": int(monitored_artists),
        "monitored_releases": int(monitored_releases),
        **_album_counts(db, user),
        "missing_recordings": sum(int(v) for k, v in missing_counts.items() if k in MISSING_OPEN)
        if isinstance(missing_counts, dict) else None,
        "missing_originals": int(originals),
        "missing_videos": int(videos),
        "pending_acquisitions": int(pending),
        "awaiting_review": sum(int(v) for k, v in review_counts.items() if k in review.KINDS)
        if isinstance(review_counts, dict) else None,
        "temporarily_unavailable": int(unavailable),
        "temporarily_unavailable_sources": int(missing_counts.get("temporarily_unavailable", 0))
        if isinstance(missing_counts, dict) else None,
        "collection_jobs": int(jobs_running),
    }  # fmt: skip


def _recently_completed(db: Session, user: User) -> list[dict[str, Any]]:
    rows = db.execute(select(CollectionHistory.collection_id, func.max(CollectionHistory.updated_at))
                      .join(Collection, Collection.id == CollectionHistory.collection_id)
                      .where(_current(user), CollectionHistory.action == "completed",
                             CollectionHistory.verified.is_(True), CollectionHistory.updated_at >= utcnow() - RECENT)
                      .group_by(CollectionHistory.collection_id)
                      .order_by(func.max(CollectionHistory.updated_at).desc()).limit(6)).all()  # fmt: skip
    if not rows:
        return []
    collections = {
        c.id: c for c in db.scalars(select(Collection).where(Collection.id.in_([r[0] for r in rows])))
    }
    out = []
    for cid, at in rows:
        c = collections.get(cid) if cid is not None else None
        if c is not None:
            out.append({"id": str(c.id), "name": c.name, "kind": c.kind, "completed_at": at.isoformat(),
                        "eligible": c.eligible_count, "satisfied": c.satisfied_count})  # fmt: skip
    return out


def _recently_discovered(db: Session, user: User) -> list[dict[str, Any]]:
    follows = select(FollowedArtist.artist_id).where(
        FollowedArtist.user_id == user.id, FollowedArtist.artist_id.isnot(None)
    )
    mb_follows = select(FollowedArtist.musicbrainz_artist_id).where(
        FollowedArtist.user_id == user.id, FollowedArtist.musicbrainz_artist_id.isnot(None))  # fmt: skip
    rows = db.scalars(select(ReleaseGroup).where(
        ReleaseGroup.created_at >= utcnow() - RECENT,
        or_(ReleaseGroup.artist_id.in_(follows), ReleaseGroup.musicbrainz_artist_id.in_(mb_follows)))
        .order_by(ReleaseGroup.created_at.desc()).limit(8))  # fmt: skip
    today = date.today().isoformat()
    return [{"id": str(g.id), "title": g.title, "artist": g.artist_name, "artist_id": str(g.artist_id) if g.artist_id else None,
             "release_type": g.primary_type, "secondary_types": list(g.secondary_types or []),
             "release_date": g.first_release_date, "upcoming": bool(g.first_release_date and g.first_release_date > today),
             "discovered_at": g.created_at.isoformat()} for g in rows]  # fmt: skip


def _active_jobs(db: Session, user: User) -> list[dict[str, Any]]:
    rows = db.execute(select(CollectionJob, Collection.name).join(Collection, Collection.id == CollectionJob.collection_id)
                      .where(_current(user), CollectionJob.state.in_(JOB_ACTIVE))
                      .order_by(CollectionJob.created_at.desc()).limit(10)).all()  # fmt: skip
    return [{"id": str(j.id), "kind": j.kind, "state": j.state, "progress": j.progress,
             "collection_id": str(j.collection_id) if j.collection_id else None, "collection": name,
             "created_at": j.created_at.isoformat()} for j, name in rows]  # fmt: skip


def overview(db: Session, user: User) -> dict[str, Any]:
    """``GET /collections/overview``: totals, monitored artists and releases, complete and incomplete albums, missing
    recordings, missing originals and videos, pending jobs, review counts, temporarily unavailable media, recently
    completed collections and recently discovered releases."""
    from sonara.services import workspace
    from sonara.services.collections import milestones

    pinned = db.get(UserPinnedCollection, (user.id, "page:collections")) is not None
    return {
        "counts": counts(db, user),
        "scopes": {"collections": "yours", "monitored_artists": "yours", "monitored_releases": "yours",
                   "complete_albums": "library", "incomplete_albums": "library", "missing_recordings": "yours",
                   "missing_originals": "library", "missing_videos": "yours", "pending_acquisitions": "yours",
                   "awaiting_review": "yours", "temporarily_unavailable": "yours"},
        "recently_completed": _recently_completed(db, user),
        "recently_discovered": _recently_discovered(db, user),
        "active_jobs": _active_jobs(db, user),
        "milestones": milestones.list_for(db, user)[:6],
        "widgets": workspace.panels(db, user)["collections_dashboard"],
        "pinned": pinned,
        "generated_at": utcnow().isoformat(),
    }  # fmt: skip


# --- matrix -------------------------------------------------------------------------------------------------------


def _cell_state(state: str, satisfaction: str, playable: bool | None, missing_status: str | None,
                hidden: bool, *, quality_state: str | None = None, upgrade: bool = False) -> str:  # fmt: skip
    """A cell's state. Phase 36 (QD8): ``below_quality`` is an owned recording below the quality the collection
    wants; ``upgrade_available`` only when Sonara Quality found a real candidate (an owned recording stays owned
    either way)."""
    if state != "eligible":
        return "excluded"
    if satisfaction in OWNED:
        if hidden:
            return "not_available"
        if playable is False:
            return "temporarily_unavailable"
        if upgrade:
            return "upgrade_available"
        if satisfaction == "owned_quality_fail" or quality_state == "below_quality":
            return "below_quality"
        return "owned"
    if satisfaction == "unverified" or missing_status in REVIEWING:
        return "review"
    if missing_status in AWAITING:
        return "awaiting_acquisition"
    return "missing"


def _rows(db: Session, collection: Collection) -> list[dict[str, Any]]:
    """Every release row of the collection with its counts (one grouped query; rows are editions, or the release
    title for requirements without an edition)."""
    title_key = case((CollectionRequirement.edition_id.is_(None), func.coalesce(CollectionRequirement.release_title, "")),
                     else_="")  # fmt: skip
    eligible = CollectionRequirement.state == "eligible"
    stmt = (
        select(CollectionRequirement.edition_id, title_key.label("release"), func.min(CollectionRequirement.sort_key),
               func.count(), func.count().filter(eligible),
               func.count().filter(eligible, CollectionRequirement.satisfaction.in_(OWNED)),
               func.count().filter(CollectionRequirement.state != "eligible"))
        .where(CollectionRequirement.collection_id == collection.id)
        .group_by(CollectionRequirement.edition_id, title_key)
    )  # fmt: skip
    groups = db.execute(stmt).all()
    edition_ids = [g[0] for g in groups if g[0] is not None]
    editions: dict[uuid.UUID, tuple[ReleaseEdition, ReleaseGroup | None]] = {}
    if edition_ids:
        for found, found_group in db.execute(select(ReleaseEdition, ReleaseGroup)
                                             .outerjoin(ReleaseGroup, ReleaseGroup.id == ReleaseEdition.release_group_id)
                                             .where(ReleaseEdition.id.in_(edition_ids))).all():  # fmt: skip
            editions[found.id] = (found, found_group)
    album_types: dict[uuid.UUID, str] = {}
    album_ids = [e.album_id for e, _ in editions.values() if e.album_id]
    if album_ids:
        album_types = dict(
            db.execute(select(Album.id, Album.album_type).where(Album.id.in_(album_ids))).all()
        )
    rows = []
    for edition_id, release, first, total, eligible_n, owned_n, excluded_n in groups:
        if edition_id is not None and edition_id in editions:
            edition, group = editions[edition_id]
            types = [
                t
                for t in [group.primary_type if group else None, *(group.secondary_types if group else [])]
                if t
            ]
            if edition.album_id and album_types.get(edition.album_id):
                types.append(album_types[edition.album_id])
            rows.append({"id": f"edition:{edition_id}", "edition_id": str(edition_id), "title": edition.title,
                         "artist": edition.artist_name, "edition_label": edition.edition_label,
                         "release_date": edition.release_date or (group.first_release_date if group else None),
                         "release_types": sorted(set(types)), "album_id": str(edition.album_id) if edition.album_id else None,
                         "release_group_id": str(group.id) if group else None, "catalog_state": edition.catalog_state,
                         "_order": first})  # fmt: skip
        else:
            rows.append({"id": f"release:{release}" if release else "release:", "edition_id": None,
                         "title": release or "Other recordings", "artist": None, "edition_label": None,
                         "release_date": None, "release_types": [], "album_id": None, "release_group_id": None,
                         "catalog_state": None, "_order": first, "_release": release})  # fmt: skip
        row = rows[-1]
        row.update({"requirements": int(total), "eligible": int(eligible_n), "owned": int(owned_n),
                    "excluded": int(excluded_n), "complete": bool(eligible_n) and owned_n >= eligible_n,
                    "completion": round(owned_n * 100.0 / eligible_n, 2) if eligible_n else None})  # fmt: skip
    rows.sort(key=lambda r: (r["release_date"] or "9999", r["_order"], r["title"].casefold(), r["id"]))
    return rows


def matrix(db: Session, user: User, collection: Collection, *, release_type: str | None = None,
           status: str | None = None, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET /collections/{id}/matrix``: rows (releases) with their cells (requirements) and states (owned,
    missing, awaiting_acquisition, review, excluded, temporarily_unavailable, below_quality, upgrade_available,
    not_available)."""
    from sonara.services import restrictions

    if status is not None and status not in ROW_STATUSES:
        raise ValidationFailed({"status": [f"one of {', '.join(ROW_STATUSES)}"]})
    rows = _rows(db, collection)
    all_types = sorted({t for r in rows for t in r["release_types"]})
    if release_type:
        rows = [r for r in rows if release_type in r["release_types"]]
    if status == "complete":
        rows = [r for r in rows if r["complete"]]
    elif status == "incomplete":
        rows = [r for r in rows if not r["complete"] and r["eligible"]]
    start = 0
    if cursor:
        (value,) = decode_cursor(cursor, 1)
        if not isinstance(value, int) or value < 0:
            raise BadRequest("Invalid cursor.")
        start = value
    limit = max(1, min(100, int(limit)))
    page = rows[start : start + limit]
    nxt = encode_cursor([start + limit]) if start + limit < len(rows) else None
    by_row = _cells(db, user, collection, page, hidden_check=restrictions.of(user).active)
    columns = 0
    out_rows = []
    for row in page:
        cells = by_row.get(row["id"], [])
        columns = max(columns, len(cells))
        out_rows.append({**{k: v for k, v in row.items() if not k.startswith("_")}, "cells": cells,
                         "truncated": row["requirements"] > MAX_CELLS})  # fmt: skip
    return {"rows": out_rows, "next_cursor": nxt, "total_rows": len(rows), "columns": columns,
            "release_types": all_types, "states": CELL_STATES, "statuses": list(ROW_STATUSES)}  # fmt: skip


def _cells(db: Session, user: User, collection: Collection, page: list[dict[str, Any]], *,
           hidden_check: bool) -> dict[str, list[dict[str, Any]]]:  # fmt: skip
    del user
    editions = [uuid.UUID(r["edition_id"]) for r in page if r["edition_id"]]
    releases = [r["_release"] for r in page if r["edition_id"] is None]
    if not page:
        return {}
    clauses: list[Any] = []
    if editions:
        clauses.append(CollectionRequirement.edition_id.in_(editions))
    if releases:
        clauses.append(and_(CollectionRequirement.edition_id.is_(None),
                            func.coalesce(CollectionRequirement.release_title, "").in_(releases)))  # fmt: skip
    rows = db.execute(select(CollectionRequirement, MissingRecording.status)
                      .outerjoin(MissingRecording, MissingRecording.id == CollectionRequirement.missing_recording_id)
                      .where(CollectionRequirement.collection_id == collection.id, or_(*clauses))
                      .order_by(CollectionRequirement.edition_id, func.coalesce(CollectionRequirement.disc_number, 1),
                                func.coalesce(CollectionRequirement.position, 0), CollectionRequirement.sort_key,
                                CollectionRequirement.id)).all()  # fmt: skip
    visible: set[uuid.UUID] | None = None
    if hidden_check:
        owned_ids = [r.satisfied_track_id for r, _ in rows if r.satisfied_track_id]
        visible = (
            set(db.scalars(select(Track.id).where(in_values(Track.id, owned_ids)))) if owned_ids else set()
        )
    from sonara.services.quality import collections as quality_collections

    upgrades = quality_collections.upgrade_flags(
        db, [r.satisfied_track_id for r, _ in rows if r.satisfied_track_id]
    )
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for req, missing_status in rows:
        key = f"edition:{req.edition_id}" if req.edition_id else f"release:{req.release_title or ''}"
        if len(out[key]) >= MAX_CELLS:
            continue
        hidden = (
            visible is not None
            and req.satisfied_track_id is not None
            and req.satisfied_track_id not in visible
        )
        state = _cell_state(req.state, req.satisfaction, req.playable, missing_status, hidden,
                            quality_state=req.quality_state,
                            upgrade=bool(req.satisfied_track_id and req.satisfied_track_id in upgrades))  # fmt: skip
        label = (f"{req.disc_number}-{req.position}" if req.disc_number and req.disc_number > 1 and req.position
                 else str(req.position) if req.position else None)  # fmt: skip
        out[key].append({"requirement_id": str(req.id), "label": label, "disc": req.disc_number, "position": req.position,
                         "title": req.title, "artist": req.artist_name, "state": state, "state_label": CELL_STATES[state],
                         "satisfaction": req.satisfaction, "requirement_state": req.state,
                         "exclusion_reason": req.exclusion_reason, "playable": req.playable,
                         "track_id": str(req.satisfied_track_id) if req.satisfied_track_id and not hidden else None,
                         "missing_recording_id": str(req.missing_recording_id) if req.missing_recording_id else None,
                         "missing_status": missing_status, "length_ms": req.length_ms, "kind": req.kind,
                         "quality_state": req.quality_state if req.satisfaction in OWNED and not hidden else None})  # fmt: skip
    return out
