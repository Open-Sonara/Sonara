"""What happened to downloads (Phase 43, Sonara Insights): ``acquisition_log``, append-only.

``download_jobs`` is a work list: a source has one row that starts over with every request, and anyone who may
download can clear the finished ones. Success rates, retries and what arrived from where need a record that stays.

:func:`record` writes one row per step, in the transaction of the step itself, from ``services/acquisition.py`` (every
download goes through it, whoever asked: a person, an import, a followed playlist, a collection, Watch, Sonara Flow, a
quality upgrade) and from the Inbox for files a module delivered. A step is:

``requested``  asked for (also when it then waits for approval)
``started``    the download began (the source was there and allowed); ``attempt`` counts from 1
``retried``    an attempt failed for a reason that passes and another one was queued, or someone asked again for a
               download that had failed (no ``attempt``); ``failure_kind`` says why it had failed
``completed``  in the library, or handed to the quality upgrade that asked (``origin_kind`` ``quality_upgrade``)
``failed``     gave up; ``failure_kind`` says why
``skipped``    the library already had it
``cancelled``  someone stopped it, or what asked for it has ended

Rows hold codes, ids and numbers: no title, link, server path, error text or raw ``origin``. ``requester_id`` goes when
the account is deleted; the row stays. Rows written when the log began (``basis`` ``backfilled``) come from the
downloads that were still listed and from the files themselves, so rates over that time are too high: what failed and
was cleared is unknown. :func:`recorded_since` says from when everything is there.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session

from sonara.core.ids import uuid7
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import AcquisitionLog, AudioFile, DownloadJob

logger = logging.getLogger("sonara.acquisition_log")

# What asked for a download. ``unknown``: a file that came in before the log, whose download was cleared.
ORIGINS = ("person", "import", "subscription", "collection", "watch_playlist", "watch_video", "quality_upgrade",
           "flow", "module", "automatic", "other", "unknown")  # fmt: skip
_KINDS = ("collection", "watch_video", "watch_playlist", "quality_upgrade")
MODULE_PROVIDER = "module"
_MODULE_FILES = uuid.UUID(
    "6a0f9a5e-5d1e-4d1b-9b43-0d6b1f0c7a21"
)  # names a delivered file without storing its name


def origin_kind(job: DownloadJob) -> str:
    """What asked for a download, as one of :data:`ORIGINS` (migration 0105 has the same order in SQL)."""
    origin = job.origin or {}
    kind = origin.get("kind")
    if kind in _KINDS:
        return str(kind)
    if origin.get("workflow_id"):
        return "flow"
    if kind:
        return "other"
    if job.subscription_entry_id is not None:
        return "subscription"
    if job.import_entry_id is not None:
        return "import"
    return "automatic" if job.automatic else "person"


def quality_of(audio: Any) -> dict[str, Any] | None:
    """The quality of an audio file, or of a file's metadata (``tags.read_metadata``) before it's in the library."""
    if audio is None:
        return None
    values = {"codec": audio.codec, "lossless": audio.lossless, "bitrate_kbps": audio.bitrate_kbps,
              "sample_rate_hz": audio.sample_rate_hz, "bit_depth": audio.bit_depth}  # fmt: skip
    return {k: v for k, v in values.items() if v is not None}


def record(db: Session, job: DownloadJob, event: str, *, audio: AudioFile | None = None, size: int | None = None,
           quality: Mapping[str, Any] | None = None, by_hand: bool = False) -> None:  # fmt: skip
    """Note a step of a download, with the job as it is after the step (a retry by hand: as it was before). Doesn't
    commit. A log that can't be written never fails the download."""
    try:
        values = _values(job, event, by_hand=by_hand)
        if audio is not None:
            values |= {"bytes": audio.size_bytes, "quality": quality_of(audio)}
        if size is not None:
            values["bytes"] = size
        if quality is not None:
            values["quality"] = {k: v for k, v in quality.items() if v is not None}
    except Exception:
        logger.warning("download step not logged", extra={"event_kind": event}, exc_info=True)
        return
    _write(db, [values])


def record_many(db: Session, jobs: Iterable[DownloadJob], event: str) -> None:
    """The same step of several downloads (a list that's cancelled or cleared)."""
    _write(db, [_values(job, event) for job in jobs])


def _values(job: DownloadJob, event: str, *, by_hand: bool = False) -> dict[str, Any]:
    now = utcnow()
    timed = event in ("completed", "failed", "retried") and not by_hand and job.started_at is not None
    track_id = job.result_track_id if event in ("completed", "skipped") else None
    return {
        "at": now, "event": event, "job_id": job.id, "provider": job.provider, "module_id": None, "media": job.media,
        "failure_kind": job.failure_kind if event in ("failed", "retried") else None,
        "attempt": None if by_hand or event in ("requested", "skipped") else (job.attempts or None),
        "seconds": max(0, int((now - job.started_at).total_seconds())) if timed and job.started_at else None,
        "bytes": None, "origin_kind": origin_kind(job),
        "automatic": bool(job.automatic or (job.origin or {}).get("automatic")), "requester_id": job.requested_by_id,
        "track_id": track_id, "recording_key": f"t:{track_id}" if track_id else None, "quality": None,
    }  # fmt: skip


def _write(db: Session, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    db.flush()  # the caller's own changes first: a problem with them is the caller's
    try:
        with db.begin_nested():
            db.execute(insert(AcquisitionLog), [{"id": uuid7(), **row} for row in rows])
    except Exception:
        logger.warning("download step not logged", extra={"event_kind": rows[0].get("event")}, exc_info=True)


# --- files modules deliver through the Inbox ----------------------------------------------------------------------


def _file_key(source_path: str) -> uuid.UUID:
    return uuid.uuid5(_MODULE_FILES, source_path)


def module_delivered(db: Session, module_id: str, source_path: str, size: int) -> None:
    """A module handed a file to the Inbox (``inbox:upload``). ``source_path`` (inside the Inbox) isn't stored, only
    an id made from it, so :func:`module_imported` can tell which module a file came from."""
    _write(db, [{"event": "requested", "job_id": _file_key(source_path), "provider": MODULE_PROVIDER,
                 "module_id": module_id[:100], "media": "audio", "bytes": size, "origin_kind": "module",
                 "automatic": True}])  # fmt: skip


def module_imported(db: Session, source_path: str, audio: AudioFile | None, *, event: str = "completed",
                    failure_kind: str | None = None) -> None:  # fmt: skip
    """The Inbox finished with a file: logged when a module delivered it."""
    key = _file_key(source_path)
    asked = db.execute(
        select(AcquisitionLog.module_id, AcquisitionLog.at)
        .where(AcquisitionLog.job_id == key, AcquisitionLog.event == "requested")
        .order_by(AcquisitionLog.at.desc()).limit(1)
    ).first()  # fmt: skip
    if asked is None:
        return
    track_id = audio.track_id if audio is not None else None
    _write(db, [{"event": event, "job_id": key, "provider": MODULE_PROVIDER, "module_id": asked.module_id,
                 "media": "audio", "failure_kind": failure_kind, "bytes": audio.size_bytes if audio is not None else None,
                 "origin_kind": "module", "automatic": True, "track_id": track_id,
                 "recording_key": f"t:{track_id}" if track_id else None, "quality": quality_of(audio)}])  # fmt: skip


# --- upkeep ---------------------------------------------------------------------------------------------------------


def move_track(db: Session, old: uuid.UUID, new: uuid.UUID) -> None:
    """Two tracks were merged: what arrived as ``old`` is ``new`` now."""
    db.execute(update(AcquisitionLog).where(AcquisitionLog.track_id == old)
               .values(track_id=new, recording_key=f"t:{new}").execution_options(synchronize_session=False))  # fmt: skip


def purge(db: Session, *, keep_days: int) -> int:
    """Delete steps older than ``keep_days`` (``insights.retention.acquisition``)."""
    done = db.execute(
        delete(AcquisitionLog).where(AcquisitionLog.at < utcnow() - timedelta(days=max(1, keep_days)))
    )
    return int(getattr(done, "rowcount", 0) or 0)


def export(db: Session, user_id: uuid.UUID) -> Iterator[dict[str, Any]]:
    """The downloads a person asked for, for their data export."""
    from sonara.models import Track

    rows = db.execute(
        select(AcquisitionLog, Track.title).outerjoin(Track, Track.id == AcquisitionLog.track_id)
        .where(AcquisitionLog.requester_id == user_id).order_by(AcquisitionLog.at, AcquisitionLog.id)
        .execution_options(yield_per=1000)
    )  # fmt: skip
    for row, title in rows:
        yield {"at": utc_iso(row.at), "event": row.event, "provider": row.provider, "media": row.media, "track": title,
               "asked_by": row.origin_kind, "automatic": row.automatic, "failure": row.failure_kind, "bytes": row.bytes,
               "seconds": row.seconds}  # fmt: skip


# --- reading ----------------------------------------------------------------------------------------------------------

_GROUPS = {"day": func.date(func.timezone("UTC", AcquisitionLog.at)), "event": AcquisitionLog.event,
           "provider": AcquisitionLog.provider, "module": AcquisitionLog.module_id, "media": AcquisitionLog.media,
           "origin": AcquisitionLog.origin_kind, "failure": AcquisitionLog.failure_kind,
           "automatic": AcquisitionLog.automatic, "basis": AcquisitionLog.basis,
           "codec": AcquisitionLog.quality["codec"].astext}  # fmt: skip


def stats(db: Session, since: datetime, until: datetime, *, group_by: Sequence[str] = ("provider", "event"),
          where: Mapping[str, Any] | None = None, requester_id: uuid.UUID | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """Steps from ``since`` (inclusive) to ``until`` (exclusive), counted by any of ``day`` (UTC), ``event``,
    ``provider``, ``module``, ``media``, ``origin``, ``failure``, ``automatic``, ``basis`` and ``codec``. Each row has the
    grouped values, ``count``, ``bytes``, and ``seconds`` with ``timed`` (how many steps have a time): the average is
    ``seconds / timed``. ``requester_id``: one person's own downloads only."""
    unknown = [n for n in (*group_by, *(where or {})) if n not in _GROUPS]
    if unknown:
        raise ValueError(f"downloads can't be grouped by {unknown[0]!r}")
    columns = [_GROUPS[n] for n in group_by]
    stmt = select(*columns, func.count(), func.sum(AcquisitionLog.bytes), func.sum(AcquisitionLog.seconds),
                  func.count(AcquisitionLog.seconds)).where(AcquisitionLog.at >= since, AcquisitionLog.at < until)  # fmt: skip
    for name, value in (where or {}).items():
        column = _GROUPS[name]
        stmt = stmt.where(
            column.in_(list(value)) if isinstance(value, (list, tuple, set)) else column == value
        )
    if requester_id is not None:
        stmt = stmt.where(AcquisitionLog.requester_id == requester_id)
    if columns:
        stmt = stmt.group_by(*columns).order_by(*columns)
    return [{**dict(zip(group_by, row, strict=False)), "count": int(row[-4] or 0), "bytes": int(row[-3] or 0),
             "seconds": int(row[-2] or 0), "timed": int(row[-1] or 0)} for row in db.execute(stmt)]  # fmt: skip


def recorded_since(db: Session) -> date | None:
    """The day (UTC) the log began: earlier rows were put together from what was left (None: nothing recorded yet)."""
    at = db.scalar(select(func.min(AcquisitionLog.at)).where(AcquisitionLog.basis == "recorded"))
    return at.astimezone(UTC).date() if at is not None else None


__all__ = ["ORIGINS", "export", "module_delivered", "module_imported", "move_track", "origin_kind", "purge", "quality_of",
           "record", "record_many", "recorded_since", "stats"]  # fmt: skip
