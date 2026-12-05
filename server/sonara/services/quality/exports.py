"""QX: quality history listing and exports (§52.33) over ``quality_history`` (written by everyone through
``history.record``). Filtered by permission (``quality.use`` sees history of recordings they can see; actor names only
for ``quality.manage``), streamed, no paths or signed URLs (``history.record`` refuses them at write time).

Who sees what:

* Content restrictions apply: a restricted person sees entries about recordings they can see, and their own.
* Without ``quality.manage``: other people's profile changes are left out (personal profiles are private), people
  are "you", "someone" or "Sonara" (never a name or an id), a Sonara Flow origin is just "a workflow", and other
  people's entries keep only plain details (counts, reasons, levels), not names.
* ``quality.manage`` sees everything, with names.

History survives storage changes and deletions: entries hold ids, names and quality characteristics, never where the
bytes are, and keep the recording's title and artist after the recording is gone.
"""

from __future__ import annotations

import csv
import io
import json
import uuid
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.models import QualityHistory, Track
from sonara.models.quality import HISTORY_OUTCOMES
from sonara.services.quality.history import ACTIONS

if TYPE_CHECKING:
    from sonara.models import User

# Filters of GET /quality/history and its exports.
FILTERS = ("track_id", "action", "actor_id", "outcome", "verified", "since", "until")
PROFILE_ACTIONS = ("profile_created", "profile_changed", "profile_deleted", "profile_assigned")
# Details other people's entries keep for people who don't manage Quality (plain values, never names).
PUBLIC_DETAILS = frozenset({"reason", "step", "strategy", "level", "failure", "trigger", "tier_key", "tier_kind",
                            "compliance", "previous_compliance", "verdict", "source", "provider", "mode", "permanent",
                            "decision", "state", "result", "count", "automatic"})  # fmt: skip
SUMMARY_COLUMNS = ("codec", "bitrate_kbps", "sample_rate_hz", "bit_depth", "lossless", "tier")
CSV_COLUMNS = ("created_at", "action", "outcome", "verified", "count", "track_id", "track_title", "artist_name",
               "audio_file_id", "actor", "origin", *(f"before_{c}" for c in SUMMARY_COLUMNS),
               *(f"after_{c}" for c in SUMMARY_COLUMNS), "details")  # fmt: skip
BATCH = 500
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _uuid(value: Any, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise ValidationFailed({name: ["not an id"]}) from exc


def _when(value: Any, name: str) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValidationFailed({name: ["not a date and time"]}) from exc
    if not isinstance(value, datetime):
        raise ValidationFailed({name: ["not a date and time"]})
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def clean_filters(db: Session, user: User, filters: dict[str, Any] | None) -> dict[str, Any]:
    """Validated filters: ``action`` one or several of ``history.ACTIONS``, ``outcome`` of ``HISTORY_OUTCOMES``,
    ``actor_id`` (only yourself without ``quality.manage``: 403), ``verified``, ``since``/``until``. Raised before
    anything streams, so an export never starts with a bad filter."""
    del db
    out: dict[str, Any] = {}
    for key, value in (filters or {}).items():
        if key not in FILTERS or value is None or value == "" or value == []:
            continue
        if key == "action":
            actions = [value] if isinstance(value, str) else list(value)
            unknown = [a for a in actions if a not in ACTIONS]
            if unknown:
                raise ValidationFailed({"action": [f"unknown action {unknown[0]!r}"]})
            out[key] = list(dict.fromkeys(actions))
        elif key == "outcome":
            if value not in HISTORY_OUTCOMES:
                raise ValidationFailed({"outcome": [f"one of {', '.join(HISTORY_OUTCOMES)}"]})
            out[key] = value
        elif key == "verified":
            out[key] = bool(value)
        elif key in ("since", "until"):
            out[key] = _when(value, key)
        else:
            out[key] = _uuid(value, key)
    actor = out.get("actor_id")
    if actor is not None and actor != user.id and not user.has_permission("quality.manage"):
        raise Forbidden(
            "Only people who manage Quality can see what others did.", details={"missing": ["quality.manage"]}
        )
    return out


def _query(db: Session, user: User, filters: dict[str, Any]) -> Select[Any]:
    from sonara.services import restrictions

    # The outer join reads ``tracks``, so content restrictions (services/restrictions.py) hide recordings the
    # person can't see: their join finds nothing.
    query = select(QualityHistory).outerjoin(Track, Track.id == QualityHistory.track_id)
    restricted = restrictions.current(db)
    if restricted is not None and restricted.active:
        query = query.where(or_(QualityHistory.actor_id == user.id, Track.id.isnot(None)))
    if not user.has_permission("quality.manage"):
        query = query.where(or_(QualityHistory.actor_id == user.id, QualityHistory.actor_id.is_(None),
                                QualityHistory.action.notin_(PROFILE_ACTIONS)))  # fmt: skip
    if "track_id" in filters:
        query = query.where(QualityHistory.track_id == filters["track_id"])
    if "action" in filters:
        query = query.where(QualityHistory.action.in_(filters["action"]))
    if "actor_id" in filters:
        query = query.where(QualityHistory.actor_id == filters["actor_id"])
    if "outcome" in filters:
        query = query.where(QualityHistory.outcome == filters["outcome"])
    if "verified" in filters:
        query = query.where(QualityHistory.verified.is_(filters["verified"]))
    if "since" in filters:
        query = query.where(QualityHistory.created_at >= filters["since"])
    if "until" in filters:
        query = query.where(QualityHistory.created_at < filters["until"])
    return query.order_by(QualityHistory.created_at.desc(), QualityHistory.id.desc())


def history_page(db: Session, user: User, *, filters: dict[str, Any] | None = None,
                 before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50) -> list[QualityHistory]:  # fmt: skip
    """History entries, newest first (keyset on ``(created_at, id)``)."""
    query = _query(db, user, clean_filters(db, user, filters))
    if before is not None:
        created, entry_id = before
        query = query.where(or_(QualityHistory.created_at < created,
                                and_(QualityHistory.created_at == created, QualityHistory.id < entry_id)))  # fmt: skip
    return list(db.scalars(query.limit(max(1, limit))))


def _origin(origin: dict[str, Any] | None, *, full: bool) -> dict[str, Any] | None:
    if not origin:
        return None
    kind = "flow" if origin.get("workflow_id") else str(origin.get("kind") or "other")
    if not full:
        return {"kind": kind}
    keep = {k: v for k, v in origin.items() if k in ("workflow_id", "execution_id", "schedule", "module_id", "collection_id",
                                                      "name")}  # fmt: skip
    return {"kind": kind, **keep}


def _names(db: Session, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    from sonara.models import User as UserModel

    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = db.execute(
        select(UserModel.id, UserModel.display_name, UserModel.username).where(UserModel.id.in_(wanted))
    )
    return {i: (display or username) for i, display, username in rows}


def serialize(db: Session, user: User, rows: list[QualityHistory]) -> list[dict[str, Any]]:
    """Entries as people see them (the API's and the JSON export's shape)."""
    manager = user.has_permission("quality.manage")
    names = _names(db, (r.actor_id for r in rows)) if manager else {}
    out: list[dict[str, Any]] = []
    for r in rows:
        if r.actor_id is None:
            actor: dict[str, Any] = {"kind": "sonara"}
        elif r.actor_id == user.id:
            actor = {"kind": "you"}
        else:
            actor = {"kind": "person"}
        if manager and r.actor_id is not None:
            actor.update(id=str(r.actor_id), name=names.get(r.actor_id))
        mine = manager or r.actor_id is None or r.actor_id == user.id
        details = dict(r.details or {})
        if not mine:
            details = {k: v for k, v in details.items()
                       if k in PUBLIC_DETAILS and (v is None or isinstance(v, bool | int | float | str))}  # fmt: skip
        out.append({
            "id": str(r.id),
            "created_at": r.created_at.isoformat(),
            "action": r.action,
            "outcome": r.outcome,
            "verified": r.verified,
            "count": r.count,
            "track_id": str(r.track_id) if r.track_id else None,
            "track_title": r.track_title,
            "artist_name": r.artist_name,
            "audio_file_id": str(r.audio_file_id) if r.audio_file_id else None,
            "actor": actor,
            "origin": _origin(r.origin, full=manager),
            "before": r.before,
            "after": r.after,
            "details": details,
        })  # fmt: skip
    return out


def _batches(db: Session, user: User, filters: dict[str, Any]) -> Iterator[list[dict[str, Any]]]:
    """Every matching entry, newest first, a batch at a time (keyset, so memory stays flat)."""
    clean = clean_filters(db, user, filters)
    before: tuple[datetime, uuid.UUID] | None = None
    while True:
        rows = history_page(db, user, filters=clean, before=before, limit=BATCH)
        if not rows:
            return
        yield serialize(db, user, rows)
        if len(rows) < BATCH:
            return
        before = (rows[-1].created_at, rows[-1].id)


def safe_cell(value: Any) -> str:
    """A CSV cell that a spreadsheet won't run as a formula: text starting with ``=``, ``+``, ``-``, ``@``, a tab or a
    carriage return (or spaces and then one of the first four) gets a leading apostrophe; numbers stay numbers."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, dict | list):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    text = str(value)
    if text.startswith(_FORMULA) or text.lstrip(" ").startswith(_FORMULA[:4]):
        return f"'{text}"
    return text


def _tier(summary: dict[str, Any] | None) -> Any:
    if not summary:
        return None
    tier = summary.get("tier_key", summary.get("tier"))
    if isinstance(tier, dict):
        return tier.get("label") or tier.get("key")
    return tier


def _actor_text(actor: dict[str, Any]) -> str:
    if actor["kind"] == "sonara":
        return "Sonara"
    if actor["kind"] == "you":
        return "You"
    return str(actor.get("name") or "Someone")


def _row(entry: dict[str, Any]) -> list[str]:
    cells: list[Any] = [entry["created_at"], entry["action"], entry["outcome"], entry["verified"], entry["count"],
                        entry["track_id"], entry["track_title"], entry["artist_name"], entry["audio_file_id"],
                        _actor_text(entry["actor"]), (entry["origin"] or {}).get("kind")]  # fmt: skip
    for side in ("before", "after"):
        summary = entry[side] if isinstance(entry[side], dict) else {}
        cells += [_tier(summary) if c == "tier" else summary.get(c) for c in SUMMARY_COLUMNS]
    cells.append(entry["details"] or None)
    return [safe_cell(c) for c in cells]


def _line(cells: Iterable[str]) -> str:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\r\n").writerow(list(cells))
    return buffer.getvalue()


def export_csv(db: Session, user: User, *, filters: dict[str, Any] | None = None) -> Iterator[str]:
    """CSV lines (header first), formula-safe escaping."""
    yield _line(CSV_COLUMNS)
    for batch in _batches(db, user, filters or {}):
        for entry in batch:
            yield _line(_row(entry))


def export_json(db: Session, user: User, *, filters: dict[str, Any] | None = None) -> Iterator[str]:
    """A JSON array, streamed in chunks."""
    yield "["
    first = True
    for batch in _batches(db, user, filters or {}):
        chunk = ",".join(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) for entry in batch)
        yield chunk if first else "," + chunk
        first = False
    yield "]"


def stream(user_id: uuid.UUID, *, format: str, filters: dict[str, Any]) -> Iterator[bytes]:
    """The export as bytes for a streamed response. It runs after the request's own session has closed, so it opens
    its own (read-only) one with the person's content restrictions, like ``/me/export``."""
    from sonara.db.session import get_sessionmaker
    from sonara.models import User as UserModel
    from sonara.services import restrictions

    with get_sessionmaker()() as db:
        owner = db.get(UserModel, user_id)
        if owner is None:
            return
        restrictions.apply(db, owner)
        body = (
            export_json(db, owner, filters=filters)
            if format == "json"
            else export_csv(db, owner, filters=filters)
        )
        for chunk in body:
            yield chunk.encode("utf-8")


__all__ = ["CSV_COLUMNS", "FILTERS", "clean_filters", "export_csv", "export_json", "history_page", "safe_cell",
           "serialize", "stream"]  # fmt: skip
