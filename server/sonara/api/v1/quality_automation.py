"""Sonara Quality (Phase 36), QC: routes for the Collections, notification and report integration. Most of QC's work
extends existing routers (collections' requirements filter, statistics and matrix; Flow's catalogue; Rewind's
report); what is Quality's own lives here (``tags=["quality"]``, permission dependencies as in the other Quality
routers).

- ``GET /quality/notifications`` / ``PUT /quality/notifications`` (``quality.use``): the person's quality digest
  frequency and severity threshold.
- ``GET /quality/report`` (``quality.use``): a quality report over a day, a week or 30 days, now.
- ``POST /quality/reports`` (``quality.use``, 202): the same as a ``report`` job, optionally sent as a notification.
- ``POST /collections/{id}/quality/upgrade-requests`` (``quality.use`` + view access to the collection): ask Sonara
  Quality for better assets of the collection's owned recordings (its watchlist, ``reason="collection"``).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from sonara.api.deps import DB, require
from sonara.api.v1.quality import accepted
from sonara.models import CollectionRequirement, User
from sonara.schemas.quality import QualityJobAccepted
from sonara.schemas.quality_automation import (
    CollectionUpgradeRequestsIn,
    QualityNotificationsIn,
    QualityReportIn,
)
from sonara.services.quality import digest

router = APIRouter(tags=["quality"])
QualityUser = Annotated[User, Depends(require("quality.use"))]


@router.get("/quality/notifications")
def quality_notifications(db: DB, user: QualityUser) -> dict[str, Any]:
    """The person's quality notification settings (frequency, severity threshold, the events and their severities)."""
    return digest.settings_for(db, user)


@router.put("/quality/notifications")
def quality_notifications_update(body: QualityNotificationsIn, db: DB, user: QualityUser) -> dict[str, Any]:
    """Change the person's quality digest frequency and/or severity threshold (null: the server's default)."""
    return digest.update_settings(db, user, body.model_dump(exclude_unset=True))


@router.get("/quality/report")
def quality_report(db: DB, user: QualityUser,
                   period: Literal["day", "week", "month"] = Query(default="week")) -> dict[str, Any]:  # fmt: skip
    """A quality report now (from the durable history; nothing is sent)."""
    del user
    return digest.report(db, period=period)


@router.post("/quality/reports", status_code=202)
def quality_report_request(body: QualityReportIn, db: DB, user: QualityUser) -> QualityJobAccepted:
    """A ``report`` job; with ``send`` the person gets the report as a notification when it's done."""
    return accepted(digest.request_report(db, user, period=body.period, send=body.send))


@router.post("/collections/{collection_id}/quality/upgrade-requests")
def collection_upgrade_requests(collection_id: uuid.UUID, body: CollectionUpgradeRequestsIn, db: DB,
                                user: QualityUser) -> dict[str, Any]:  # fmt: skip
    """Ask Sonara Quality for better assets of a collection's owned recordings: each goes on the one upgrade
    watchlist (never a separate Collections queue). Without ``acquisition.request`` they stay requests."""
    from sonara.core.errors import NotFound
    from sonara.services.collections import access
    from sonara.services.quality import collections as quality_collections
    from sonara.services.quality.base import QualityConflict

    collection, _ = access.get_collection(db, user, collection_id)
    if not quality_collections.applicable(quality_collections.effective(db, collection)):
        raise QualityConflict("This collection has no quality profile, so there's nothing to upgrade towards.",
                              details={"reason": "no_profile"})  # fmt: skip
    track_ids: list[uuid.UUID]
    if body.track_ids:
        track_ids = list(dict.fromkeys(body.track_ids))[: body.limit]
    else:
        track_ids = [t for t in dict.fromkeys(db.scalars(
            select(CollectionRequirement.satisfied_track_id).where(
                CollectionRequirement.collection_id == collection.id, CollectionRequirement.state == "eligible",
                CollectionRequirement.satisfaction.in_(("owned", "owned_quality_fail")),
                CollectionRequirement.quality_state.in_(body.states),
                CollectionRequirement.satisfied_track_id.isnot(None))
            .order_by(CollectionRequirement.sort_key, CollectionRequirement.id).limit(body.limit * 2))) if t is not None][: body.limit]  # fmt: skip
    items: list[dict[str, Any]] = []
    for track_id in track_ids:
        try:
            with db.begin_nested():
                entry = quality_collections.request_upgrade(db, user, collection, track_id)
            items.append({"track_id": str(track_id), "ok": True, "watch_id": str(entry.id),
                          "request_only": bool(entry.request_only), "reason": None})  # fmt: skip
        except QualityConflict as exc:
            items.append({"track_id": str(track_id), "ok": False, "watch_id": None, "request_only": None,
                          "reason": (exc.details or {}).get("reason") or exc.code, "message": exc.message})  # fmt: skip
        except NotFound as exc:
            items.append({"track_id": str(track_id), "ok": False, "watch_id": None, "request_only": None,
                          "reason": "not_owned", "message": exc.message})  # fmt: skip
    return {"requested": sum(1 for i in items if i["ok"]), "items": items}
