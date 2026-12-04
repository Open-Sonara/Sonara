"""B3 (acquisition): the review queue (§51.25 "Review Queue"). One list of what waits for the user: recording matches
to review (B1's ``recording_matches``, with ``metadata.edit`` or ``collections.manage`` for shared collections),
acquisition candidates to confirm, missing recordings awaiting approval (``acquisition.approve``), imported
definitions and profiles to review. Downloads awaiting approval, version review and Flow approvals are linked, not
copied.

Kinds:

* ``match``: possible, conflicting or to-review recording matches for what collections the user can see expect
  (deciding needs ``metadata.edit``; B1's ``/recording-matches`` endpoints decide);
* ``candidate``: missing recordings in ``review`` — a source that wasn't close enough, or a download Sonara couldn't
  verify (accept or reject on the missing recording);
* ``approval``: downloads for collections that wait for approval (``acquisition.approve`` decides; everyone else sees
  their own waiting);
* ``import``: imported or template collections and profiles still marked for review (open them to review).

Items: ``{kind, id, collection_id, collection_name, title, detail, created_at, actions, link}``; newest first
(cursor on ``created_at`` and ``id`` per kind when ``kind`` is given, else one merged page of the newest).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    Collection,
    CollectionProfile,
    CollectionRequirement,
    MissingRecording,
    RecordingMatch,
    Track,
    User,
)
from sonara.services.collections import access
from sonara.services.collections import missing as missing_service

KINDS = ("match", "candidate", "approval", "import")
MATCH_STATES = ("review", "possible", "conflicting")


def _match_query(user: User) -> Any:
    wanted = select(CollectionRequirement.identity_key).join(
        Collection, Collection.id == CollectionRequirement.collection_id).where(access.visible(user))  # fmt: skip
    return (select(RecordingMatch, Track.title)
            .join(Track, Track.id == RecordingMatch.track_id)
            .where(RecordingMatch.state.in_(MATCH_STATES), RecordingMatch.identity_key.in_(wanted)))  # fmt: skip


def _missing_query(user: User, statuses: tuple[str, ...]) -> Any:
    return select(MissingRecording).where(
        MissingRecording.status.in_(statuses), missing_service._visible(user)
    )


def _import_collections(user: User) -> Any:
    clause: Any = Collection.owner_id == user.id
    if user.has_permission("collections.manage"):
        clause = or_(clause, Collection.scope != "personal")
    return select(Collection).where(Collection.needs_review.is_(True), access.visible(user), clause)


def _import_profiles(user: User) -> Any:
    clause: Any = CollectionProfile.owner_id == user.id
    if user.has_permission("collections.manage"):
        clause = or_(clause, CollectionProfile.scope == "system")
    return select(CollectionProfile).where(CollectionProfile.needs_review.is_(True), clause)


def _first_collection(db: Session, user: User, missing_id: uuid.UUID) -> Collection | None:
    return db.scalar(select(Collection).join(CollectionRequirement, CollectionRequirement.collection_id == Collection.id)
                     .where(CollectionRequirement.missing_recording_id == missing_id, access.visible(user))
                     .order_by(Collection.name).limit(1))  # fmt: skip


def _missing_item(db: Session, user: User, m: MissingRecording, kind: str) -> dict[str, Any]:
    collection = _first_collection(db, user, m.id)
    failure = m.failure or {}
    by = " — ".join(x for x in (m.artist_name, m.title) if x)
    if kind == "approval":
        detail = "A download for it waits for approval."
        actions = ["approve", "reject"] if user.has_permission("acquisition.approve") else []
    elif failure.get("kind") == "verification":
        detail = failure.get("message") or "Sonara couldn't verify the downloaded recording."
        actions = ["approve", "reject"] if missing_service.can_decide(db, user, m) else []
    else:
        detail = failure.get("message") or "The best source isn't close enough to request it by itself."
        actions = ["approve", "reject"] if missing_service.can_decide(db, user, m) else []
    return {"kind": kind, "id": str(m.id), "collection_id": str(collection.id) if collection else None,
            "collection_name": collection.name if collection else None, "title": by or m.title, "detail": detail,
            "created_at": m.updated_at.isoformat(), "actions": actions, "link": f"/collections/missing?focus={m.id}",
            "missing_recording_id": str(m.id), "confidence": m.candidate_confidence,
            "source_url": failure.get("url"), "track_id": failure.get("track_id")}  # fmt: skip


def _page(
    db: Session, user: User, kind: str, limit: int, cursor: str | None
) -> tuple[list[dict[str, Any]], str | None]:
    after: tuple[datetime, uuid.UUID] | None = None
    if cursor:
        when, last = decode_cursor(cursor, 2)
        try:
            after = (datetime.fromisoformat(str(when)), uuid.UUID(str(last)))
        except ValueError as exc:
            raise ValidationFailed({"cursor": ["invalid"]}) from exc
    items: list[dict[str, Any]] = []
    keys: list[tuple[datetime, uuid.UUID]] = []
    if kind == "match":
        stmt = _match_query(user)
        if after:
            stmt = stmt.where(or_(RecordingMatch.updated_at < after[0],
                                  and_(RecordingMatch.updated_at == after[0], RecordingMatch.id < after[1])))  # fmt: skip
        decide = user.has_permission("metadata.edit")
        for rm, title in db.execute(stmt.order_by(RecordingMatch.updated_at.desc(), RecordingMatch.id.desc())
                                    .limit(limit + 1)):  # fmt: skip
            collection = db.scalar(select(Collection).join(
                CollectionRequirement, CollectionRequirement.collection_id == Collection.id).where(
                CollectionRequirement.identity_key == rm.identity_key, access.visible(user)).limit(1))  # fmt: skip
            items.append({"kind": "match", "id": str(rm.id), "collection_id": str(collection.id) if collection else None,
                          "collection_name": collection.name if collection else None, "title": title,
                          "detail": f"A {rm.state} match"
                                    + (f" ({round((rm.confidence or 0) * 100)}% confidence)" if rm.confidence else ""),
                          "created_at": rm.updated_at.isoformat(), "actions": ["confirm", "reject"] if decide else [],
                          "link": f"/collections/{collection.id}" if collection else None, "track_id": str(rm.track_id),
                          "confidence": rm.confidence})  # fmt: skip
            keys.append((rm.updated_at, rm.id))
    elif kind in ("candidate", "approval"):
        status = ("review",) if kind == "candidate" else ("awaiting_approval",)
        stmt = _missing_query(user, status)
        if after:
            stmt = stmt.where(or_(MissingRecording.updated_at < after[0],
                                  and_(MissingRecording.updated_at == after[0], MissingRecording.id < after[1])))  # fmt: skip
        for m in db.scalars(stmt.order_by(MissingRecording.updated_at.desc(), MissingRecording.id.desc())
                            .limit(limit + 1)):  # fmt: skip
            items.append(_missing_item(db, user, m, kind))
            keys.append((m.updated_at, m.id))
    else:  # import
        rows: list[tuple[datetime, uuid.UUID, dict[str, Any]]] = []
        for c in db.scalars(_import_collections(user).order_by(Collection.updated_at.desc()).limit(200)):
            rows.append((c.updated_at, c.id, {"kind": "import", "id": str(c.id), "collection_id": str(c.id),
                                              "collection_name": c.name, "title": c.name,
                                              "detail": "An imported collection to review before it's turned on.",
                                              "created_at": c.updated_at.isoformat(), "actions": [],
                                              "link": f"/collections/{c.id}"}))  # fmt: skip
        for p in db.scalars(_import_profiles(user).order_by(CollectionProfile.updated_at.desc()).limit(200)):
            rows.append((p.updated_at, p.id, {"kind": "import", "id": str(p.id), "collection_id": None,
                                              "collection_name": None, "title": p.name,
                                              "detail": "An imported collection profile to review.",
                                              "created_at": p.updated_at.isoformat(), "actions": [],
                                              "link": "/collections/profiles"}))  # fmt: skip
        rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
        if after:
            rows = [r for r in rows if (r[0], r[1]) < after]
        for when, rid, item in rows[: limit + 1]:
            items.append(item)
            keys.append((when, rid))
    nxt = None
    if len(items) > limit:
        items, keys = items[:limit], keys[:limit]
        nxt = encode_cursor([keys[-1][0].isoformat(), str(keys[-1][1])])
    return items, nxt


def queue(db: Session, user: User, *, kind: str | None = None, limit: int = 50,
          cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /collections/review``: items ``{kind, id, collection_id, title, detail, created_at, actions}``."""
    if kind is not None and kind not in KINDS:
        raise ValidationFailed({"kind": [f"one of {', '.join(KINDS)}"]})
    if kind is not None:
        return _page(db, user, kind, limit, cursor)
    if cursor:
        raise ValidationFailed({"cursor": ["page through one kind at a time"]})
    merged: list[dict[str, Any]] = []
    for each in KINDS:
        merged += _page(db, user, each, limit, None)[0]
    merged.sort(key=lambda i: str(i["created_at"]), reverse=True)
    return merged[:limit], None


def counts(db: Session, user: User) -> dict[str, int]:
    """``GET /collections/review/counts``: per kind."""

    def count(stmt: Any) -> int:
        return int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)

    out = {"match": count(_match_query(user)),
           "candidate": count(_missing_query(user, ("review",))),
           "approval": count(_missing_query(user, ("awaiting_approval",))),
           "import": count(_import_collections(user)) + count(_import_profiles(user))}  # fmt: skip
    out["total"] = sum(out.values())
    return out
