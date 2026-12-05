"""The durable quality audit record (``quality_history``, §52.33). Every builder writes through :func:`record`; QX
lists, filters and exports it (``exports.py``).

Rows survive deletions and storage changes: ``track_id`` is set null when the track goes (its title and artist are
kept in ``track_title``/``artist_name``), ``audio_file_id`` carries no foreign key, and nothing stores a path or a
URL. ``before``/``after`` hold quality characteristics (``FileFacts.summary()`` plus tier and profile);
``details`` ids, names and counts only. Who did it: ``actor_id`` (null: Sonara), ``origin`` (the Flow step, the
schedule or the module). ``verified`` marks entries backed by verification (a promoted upgrade whose integrity and
identity checks passed), which Rewind's "verified quality improvements" counts.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import QualityHistory, Track, User
from sonara.models.quality import HISTORY_OUTCOMES

# §52.33's records, as action names. Adding one is a contract change: add it here and to contracts.md.
ACTIONS = (
    "analysis_completed",  # QA: an analysis pass of a file
    "analysis_failed",
    "classified",  # QP: the recording's tier or compliance changed
    "integrity_verified",  # QA: a verification (ok or warnings)
    "integrity_failed",
    "authenticity_overridden",  # QA: a manager's authenticity verdict
    "fallback_accepted",  # QP/QU: an acceptable or temporary fallback was accepted (permanently or temporarily)
    "fallback_approved",
    "upgrade_requested",  # QU: a person, Collections or Flow asked for a better asset
    "upgrade_discovered",  # QU: a candidate was found
    "upgrade_approved",
    "upgrade_rejected",
    "upgrade_started",  # QL
    "upgrade_failed",
    "upgrade_cancelled",
    "asset_attached",  # QL: a new asset of the track (keep both)
    "asset_replaced",  # QL: the preferred asset changed through an upgrade
    "asset_retired",
    "asset_restored",
    "backup_created",  # QL
    "backup_verified",
    "backup_failed",
    "backup_expired",
    "backup_deleted",
    "rollback_completed",  # QL
    "rollback_failed",
    "preference_changed",  # QL: someone chose the preferred asset
    "mastering_pinned",  # QU
    "monitoring_changed",  # QU
    "profile_created",  # QP
    "profile_changed",
    "profile_deleted",
    "profile_assigned",
    "variant_regenerated",  # QS: playback variants of a promoted asset
)


def record(db: Session, action: str, *, track: Track | uuid.UUID | None = None,
           audio_file_id: uuid.UUID | None = None, actor: User | uuid.UUID | None = None,
           origin: dict[str, Any] | None = None, before: dict[str, Any] | None = None,
           after: dict[str, Any] | None = None, outcome: str = "ok", verified: bool = False,
           details: dict[str, Any] | None = None, count: int = 1) -> QualityHistory:  # fmt: skip
    """Add one history entry (flushed, committed with the caller's transaction). ``track`` may be the row or its id
    (its title and first primary artist are copied so the entry reads well after deletion). ``origin`` defaults to
    the current Sonara Flow step's. ``count`` > 1 for one entry summarizing a bulk run (no track; ids in
    ``details``). Raises ``ValueError`` for an unknown action or outcome, or a payload carrying a path or URL."""
    if action not in ACTIONS:
        raise ValueError(f"unknown quality history action {action!r}")
    if outcome not in HISTORY_OUTCOMES:
        raise ValueError(f"unknown quality history outcome {outcome!r}")
    for part in (before, after, details):
        _no_paths(part)
    row_track = db.get(Track, track) if isinstance(track, uuid.UUID) else track
    if origin is None:
        from sonara.services.collections.jobs import flow_origin

        origin = flow_origin()
    entry = QualityHistory(
        track_id=row_track.id if row_track is not None else None,
        audio_file_id=audio_file_id,
        track_title=row_track.title[:500] if row_track is not None else None,
        artist_name=_artist(row_track),
        action=action,
        actor_id=actor.id if isinstance(actor, User) else actor,
        origin=origin,
        before=_jsonable(before),
        after=_jsonable(after),
        outcome=outcome,
        verified=verified,
        count=max(1, count),
        details=_jsonable(details) or {},
    )
    db.add(entry)
    db.flush()
    return entry


def cleanup(db: Session, *, keep_days: int) -> int:
    """Delete entries older than ``keep_days`` (0: keep everything). Returns how many went."""
    if keep_days <= 0:
        return 0
    result = db.execute(
        delete(QualityHistory).where(QualityHistory.created_at < utcnow() - timedelta(days=keep_days))
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def _artist(track: Track | None) -> str | None:
    if track is None:
        return None
    try:
        artists = track.primary_artists
    except Exception:  # detached or not loaded: the title is enough
        return None
    return ", ".join(a.name for a in artists)[:500] or None


def _no_paths(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = str(key).lower()
            if lowered in ("path", "relative_path", "url", "signed_url") or lowered.endswith(
                ("_path", "_url")
            ):
                raise ValueError(f"quality history never stores {key!r}")
            _no_paths(item)
    elif isinstance(value, list | tuple):
        for item in value:
            _no_paths(item)


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


__all__ = ["ACTIONS", "cleanup", "record"]
