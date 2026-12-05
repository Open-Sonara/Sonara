"""QC: quality notifications and digests (§52.40). Category ``quality`` (permission ``quality.use``, digest-capable;
its own frequency key ``quality.digest_frequency``, "off" by default so nothing is held before this is built, QD14).
Digests are built from ``quality_history`` so a digest never holds a notification it doesn't summarize; the weekly
quality report.

Job kind registered here: ``report`` (a quality report for a person or the server).

How notifications work (``services/notifications.py`` calls :func:`wanted` and :func:`summarizes` for the category):

* **Severities** (:data:`SEVERITY`): every quality event is ``info``, ``warning`` or ``error``. A notification whose
  ``data.severity`` (or ``data.event``'s severity) is below the person's threshold isn't sent: their choice
  (``GET/PUT /quality/notifications``), else the server's ``quality.notification_min_severity``. Notifications
  without a known severity always pass.
* **Digests**: while a person gets Quality as a daily or weekly digest, a notification is held only when it names an
  event the digest counts (``data.event`` in :data:`SUMMARIZED`); anything else is sent at once, so nothing is held
  that the digest wouldn't mention (QD14). Builders notify through :func:`notify` / :func:`notify_managers`, which set
  ``data.event`` and ``data.severity``. The digest pass (``quality.digest``, hourly while ``digest_frequency`` isn't
  "off") counts, per person and period, what the durable history says happened (plus what waits now: reviews and
  expiring backups), so a restarted worker loses nothing; an empty period sends nothing.
* **Reports** (:func:`report`): the same counts over a day, a week or 30 days, plus the library's compliance now; the
  Flow action "Generate quality report", ``GET /quality/report`` and ``report`` jobs (``POST /quality/reports``).
"""

from __future__ import annotations

import contextlib
import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.services.quality import jobs

if TYPE_CHECKING:
    from sonara.models import QualityJob, User

SEVERITIES = ("info", "warning", "error")
# hook event → severity (the notification's ``data.severity`` defaults to its event's)
SEVERITY: dict[str, str] = {
    "quality.analysis_completed": "info",
    "quality.analysis_failed": "warning",
    "quality.suspected_transcode": "warning",
    "quality.integrity_failed": "error",
    "quality.profile_violation": "warning",
    "quality.target_achieved": "info",
    "quality.fallback_accepted": "info",
    "quality.fallback_available": "info",
    "quality.upgrade_available": "info",
    "quality.approval_required": "warning",
    "quality.upgrade_started": "info",
    "quality.upgrade_completed": "info",
    "quality.upgrade_failed": "error",
    "quality.preferred_changed": "info",
    "quality.backup_created": "info",
    "quality.backup_failed": "error",
    "quality.backup_expiring": "warning",
    "quality.backup_expired": "info",
    "quality.backup_quota_reached": "error",
    "quality.rollback_completed": "info",
}
PERIODS = {"day": timedelta(days=1), "week": timedelta(days=7), "month": timedelta(days=30)}
FREQUENCY_PERIOD = {"daily": "day", "weekly": "week"}
SLACK = timedelta(minutes=10)  # the pass runs hourly: don't skip a period for a few minutes
MAX_PEOPLE = 500  # per run
PREFS_KEY = "quality_notifications"

# (count key, the history actions it counts (verified only for upgrades), one, many): the digest's and report's
# lines, in this order. "waiting" lines count what waits now, not history.
LINES: tuple[tuple[str, str, str], ...] = (
    ("upgrades_completed", "1 verified quality upgrade completed", "{n} verified quality upgrades completed"),
    ("upgrades_found", "1 better asset found", "{n} better assets found"),
    ("reviews_waiting", "1 upgrade waits for your review", "{n} upgrades wait for your review"),
    (
        "upgrades_failed",
        "1 upgrade failed (nothing was changed)",
        "{n} upgrades failed (nothing was changed)",
    ),
    ("integrity_failed", "1 damaged audio file found", "{n} damaged audio files found"),
    ("suspected_transcodes", "1 suspected transcode found", "{n} suspected transcodes found"),
    (
        "below_profile",
        "1 recording fell below its quality profile",
        "{n} recordings fell below their quality profile",
    ),
    ("analysis_failed", "1 file couldn't be analysed", "{n} files couldn't be analysed"),
    ("fallbacks_accepted", "1 quality fallback accepted", "{n} quality fallbacks accepted"),
    ("restored", "1 previous asset restored", "{n} previous assets restored"),
    (
        "preferred_changed",
        "The preferred file of 1 recording changed",
        "The preferred files of {n} recordings changed",
    ),
    ("backups_created", "1 backup of a replaced asset made", "{n} backups of replaced assets made"),
    ("backups_failed", "1 backup failed", "{n} backups failed"),
    ("backups_expiring", "1 backup expires soon", "{n} backups expire soon"),
    ("backups_expired", "1 backup expired", "{n} backups expired"),
    ("analysed", "1 file analysed", "{n} files analysed"),
)
# count key → the hook events whose notifications it summarizes
COVERS: dict[str, tuple[str, ...]] = {
    "upgrades_completed": ("quality.upgrade_completed",),
    "upgrades_found": ("quality.upgrade_available", "quality.fallback_available"),
    "reviews_waiting": ("quality.approval_required",),
    "upgrades_failed": ("quality.upgrade_failed",),
    "integrity_failed": ("quality.integrity_failed",),
    "suspected_transcodes": ("quality.suspected_transcode",),
    "below_profile": ("quality.profile_violation",),
    "analysis_failed": ("quality.analysis_failed",),
    "fallbacks_accepted": ("quality.fallback_accepted",),
    "restored": ("quality.rollback_completed",),
    "preferred_changed": ("quality.preferred_changed",),
    "backups_created": ("quality.backup_created",),
    "backups_failed": ("quality.backup_failed",),
    "backups_expiring": ("quality.backup_expiring",),
    "backups_expired": ("quality.backup_expired",),
    "analysed": ("quality.analysis_completed",),
}
# events a digest counts: only these are held for it (quota reached, target achieved and upgrades started are sent at
# once, as is anything without an event)
SUMMARIZED = frozenset(e for events in COVERS.values() for e in events)


# --- notifications ------------------------------------------------------------------------------------------------


def _prefs(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    from sonara.models import UserPreferences

    prefs = db.get(UserPreferences, user_id)
    value = (prefs.preferences or {}).get(PREFS_KEY) if prefs else None
    return dict(value) if isinstance(value, dict) else {}


def _save_prefs(db: Session, user_id: uuid.UUID, data: dict[str, Any]) -> None:
    from sonara.models import UserPreferences

    prefs = db.get(UserPreferences, user_id)
    if prefs is None:
        prefs = UserPreferences(user_id=user_id)
        db.add(prefs)
    prefs.preferences = {**(prefs.preferences or {}), PREFS_KEY: data}
    db.flush()


def min_severity(db: Session, user_id: uuid.UUID) -> str:
    """The person's threshold, else the server's ``quality.notification_min_severity``."""
    from sonara.services.quality.base import settings

    chosen = _prefs(db, user_id).get("min_severity")
    return chosen if chosen in SEVERITIES else settings(db).notification_min_severity


def severity_of(data: dict[str, Any] | None) -> str | None:
    if not data:
        return None
    value = data.get("severity")
    if value in SEVERITIES:
        return str(value)
    return SEVERITY.get(str(data.get("event") or ""))


def wanted(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether the person wants a quality notification of this severity (unknown severities always pass)."""
    severity = severity_of(data)
    if severity is None:
        return True
    return SEVERITIES.index(severity) >= SEVERITIES.index(min_severity(db, user_id))


def summarizes(data: dict[str, Any] | None) -> bool:
    """Whether the digest counts what this notification says (only then may it be held for the digest, QD14)."""
    return bool(data) and str((data or {}).get("event") or "") in SUMMARIZED


def _payload(event: str | None, data: dict[str, Any] | None, track_id: uuid.UUID | None,
             severity: str | None) -> dict[str, Any]:  # fmt: skip
    """A quality notification's ``data``: ``kind`` "quality", ``event`` (left out for a notification no hook event
    names: never held for a digest), ``severity`` (given, else the event's, else info) and ``track_id``."""
    payload: dict[str, Any] = {**(data or {}), "kind": "quality",
                               "severity": severity if severity in SEVERITIES
                               else SEVERITY.get(event or "", "info")}  # fmt: skip
    if event:
        payload["event"] = event
    if track_id is not None:
        payload["track_id"] = str(track_id)
    return payload


def notify(db: Session, user_id: uuid.UUID, event: str | None, title: str, body: str = "", *,
           track_id: uuid.UUID | None = None, data: dict[str, Any] | None = None, group_key: str | None = None,
           severity: str | None = None) -> bool:  # fmt: skip
    """A quality notification for one person (``data.kind`` "quality", ``data.event``, ``data.severity``,
    ``data.track_id``): not sent below the person's threshold, held for their digest only when the digest counts
    the event (``event`` None: a notification no hook event names, sent at once). True when it was sent now."""
    from sonara.services import notifications

    payload = _payload(event, data, track_id, severity)
    return (
        notifications.notify(db, user_id, "quality", title, body, data=payload, group_key=group_key)
        is not None
    )


def notify_managers(db: Session, event: str | None, title: str, body: str = "", *,
                    track_id: uuid.UUID | None = None, data: dict[str, Any] | None = None,
                    group_key: str | None = None, severity: str | None = None) -> int:  # fmt: skip
    """:func:`notify` for everyone with ``quality.manage``; returns how many got it now."""
    from sonara.services import notifications

    payload = _payload(event, data, track_id, severity)
    return notifications.notify_permission(db, "quality.manage", "quality", title, body, data=payload,
                                           group_key=group_key)  # fmt: skip


def settings_for(db: Session, user: User) -> dict[str, Any]:
    """``GET /quality/notifications``: the person's frequency and threshold, the server's defaults and the events
    with their severities (and whether the digest counts them)."""
    from sonara.services import notifications
    from sonara.services.quality.base import settings

    cfg = settings(db)
    return {
        "frequency": notifications.frequency(db, user.id, "quality"),
        "chosen_frequency": notifications.chosen_frequency(db, user.id, "quality"),
        "default_frequency": notifications.default_frequency(db, "quality"),
        "digests_available": cfg.digest_frequency != "off",
        "min_severity": min_severity(db, user.id),
        "chosen_min_severity": _prefs(db, user.id).get("min_severity") if _prefs(db, user.id).get("min_severity")
        in SEVERITIES else None,
        "default_min_severity": cfg.notification_min_severity,
        "muted": "quality" in notifications.muted(db, user.id),
        "events": [{"event": e, "severity": s, "in_digest": e in SUMMARIZED} for e, s in SEVERITY.items()],
        "last_digest_at": _prefs(db, user.id).get("digest_sent_at"),
    }  # fmt: skip


def update_settings(db: Session, user: User, values: dict[str, Any]) -> dict[str, Any]:
    """``PUT /quality/notifications``: ``frequency`` (instant, daily, weekly; null: the server's default) and
    ``min_severity`` (info, warning, error; null: the server's default). Only keys given change."""
    from sonara.core.errors import ValidationFailed
    from sonara.services import notifications

    if "frequency" in values:
        notifications.set_frequency(db, user, "quality", values["frequency"])
    if "min_severity" in values:
        value = values["min_severity"]
        if value is not None and value not in SEVERITIES:
            raise ValidationFailed({"min_severity": [f"one of {', '.join(SEVERITIES)}"]})
        data = _prefs(db, user.id)
        if value is None:
            data.pop("min_severity", None)
        else:
            data["min_severity"] = value
        _save_prefs(db, user.id, data)
    return settings_for(db, user)


# --- counting -----------------------------------------------------------------------------------------------------


def _restricted(db: Session) -> bool:
    from sonara.services import restrictions

    current = restrictions.current(db)
    return current is not None and current.active


def counts(db: Session, *, since: datetime, until: datetime | None = None) -> dict[str, int]:
    """What happened to quality between ``since`` and ``until`` (now) from the durable history and the analysis
    results, plus what waits now (reviews, backups expiring within ``backup_expiring_notice_days``). Zero counts are
    left out. Under content restrictions (the request's, or :func:`build`'s for the person) only what's about
    recordings the person can see counts: every query then joins ``tracks``, which the restrictions narrow (entries
    about no recording, such as a scan's summary, are left out)."""
    from sonara.models import (
        AudioAnalysisResult,
        AudioBackup,
        AudioFile,
        QualityHistory,
        QualityJob,
        QualityUpgradeCandidate,
        Track,
    )
    from sonara.services.quality.base import settings

    restricted = _restricted(db)

    def seen(query: Any, track_column: Any) -> Any:
        return query.join(Track, Track.id == track_column) if restricted else query

    until = until or utcnow()
    window = (QualityHistory.created_at >= since, QualityHistory.created_at < until)
    by_action: dict[str, int] = {}
    for action, verified, n in db.execute(seen(select(QualityHistory.action, QualityHistory.verified,
                                                      func.sum(QualityHistory.count)), QualityHistory.track_id)
                                          .where(*window)
                                          .group_by(QualityHistory.action, QualityHistory.verified)):  # fmt: skip
        key = f"{action}:verified" if verified else action
        by_action[key] = by_action.get(key, 0) + int(n or 0)
    below = db.scalar(seen(select(func.coalesce(func.sum(QualityHistory.count), 0)).select_from(QualityHistory),
                           QualityHistory.track_id).where(
        *window, QualityHistory.action == "classified",
        QualityHistory.after["compliance"].astext == "below_minimum")) or 0  # fmt: skip
    analysed = select(func.count()).select_from(AudioAnalysisResult)
    if restricted:
        analysed = analysed.join(AudioFile, AudioFile.id == AudioAnalysisResult.audio_file_id)
    suspected = db.scalar(seen(analysed, AudioFile.track_id).where(
        AudioAnalysisResult.analyzed_at >= since, AudioAnalysisResult.analyzed_at < until,
        func.coalesce(AudioAnalysisResult.authenticity_override, AudioAnalysisResult.authenticity)
        == "likely_lossy_origin")) or 0  # fmt: skip
    reviews = (db.scalar(seen(select(func.count()).select_from(QualityUpgradeCandidate),
                              QualityUpgradeCandidate.track_id)
                         .where(QualityUpgradeCandidate.state == "review")) or 0) + \
        (db.scalar(seen(select(func.count()).select_from(QualityJob), QualityJob.track_id)
                   .where(QualityJob.state == "waiting", QualityJob.waiting_for == "approval")) or 0)  # fmt: skip
    notice = settings(db).backup_expiring_notice_days
    expiring = db.scalar(seen(select(func.count()).select_from(AudioBackup), AudioBackup.track_id).where(
        AudioBackup.state == "verified", AudioBackup.retain_until.isnot(None),
        AudioBackup.retain_until < until + timedelta(days=notice))) or 0 if notice else 0  # fmt: skip
    out = {
        "upgrades_completed": by_action.get("asset_replaced:verified", 0) + by_action.get("asset_attached:verified", 0),
        "upgrades_found": by_action.get("upgrade_discovered", 0) + by_action.get("upgrade_discovered:verified", 0),
        "reviews_waiting": int(reviews),
        "upgrades_failed": by_action.get("upgrade_failed", 0) + by_action.get("upgrade_failed:verified", 0),
        "integrity_failed": by_action.get("integrity_failed", 0) + by_action.get("integrity_failed:verified", 0),
        "suspected_transcodes": int(suspected),
        "below_profile": int(below),
        "analysis_failed": by_action.get("analysis_failed", 0) + by_action.get("analysis_failed:verified", 0),
        "fallbacks_accepted": sum(by_action.get(a, 0) + by_action.get(f"{a}:verified", 0)
                                  for a in ("fallback_accepted", "fallback_approved")),
        "restored": by_action.get("rollback_completed", 0) + by_action.get("rollback_completed:verified", 0),
        "preferred_changed": by_action.get("preference_changed", 0) + by_action.get("preference_changed:verified", 0),
        "backups_created": by_action.get("backup_created", 0) + by_action.get("backup_created:verified", 0),
        "backups_failed": by_action.get("backup_failed", 0) + by_action.get("backup_failed:verified", 0),
        "backups_expiring": int(expiring),
        "backups_expired": by_action.get("backup_expired", 0) + by_action.get("backup_expired:verified", 0),
        "analysed": by_action.get("analysis_completed", 0) + by_action.get("analysis_completed:verified", 0),
    }  # fmt: skip
    return {k: v for k, v in out.items() if v}


def text(found: dict[str, int]) -> str:
    lines = []
    for key, one, many in LINES:
        n = found.get(key, 0)
        if n:
            lines.append(one if n == 1 else many.format(n=n))
    return "\n".join(lines)


def build(db: Session, user_id: uuid.UUID, *, since: datetime) -> dict[str, Any] | None:
    """One person's digest since ``since`` (None: nothing to say), counted with their content restrictions."""
    from sonara.models import User
    from sonara.services import restrictions

    user = db.get(User, user_id)
    if user is None or not user.is_active or not user.has_permission("quality.use"):
        return None
    with restrictions.scoped(db, user):
        found = counts(db, since=since)
    if not found:
        return None
    return {"since": since.isoformat(), "counts": found, "text": text(found)}


def run(db: Session) -> dict[str, Any]:
    """The ``quality.digest`` schedule (enabled when ``digest_frequency`` isn't "off"): send due digests."""
    from sonara.services import notifications
    from sonara.services.quality.base import settings
    from sonara.services.quality.events import quality_users

    if settings(db).digest_frequency == "off":
        return {"skipped": "digests_off"}
    now = utcnow()
    result = {"people": 0, "sent": 0, "empty": 0}
    for user_id in quality_users(db)[:MAX_PEOPLE]:
        frequency = notifications.frequency(db, user_id, "quality")
        if frequency not in FREQUENCY_PERIOD:
            continue
        if "quality" in notifications.muted(db, user_id):
            continue
        data = _prefs(db, user_id)
        last = _when(data.get("digest_sent_at"))
        period = PERIODS[FREQUENCY_PERIOD[frequency]]
        if last is not None and now - last < period - SLACK:
            continue
        result["people"] += 1
        since = last or now - period
        digest = build(db, user_id, since=since)
        data["digest_sent_at"] = now.isoformat()
        _save_prefs(db, user_id, data)
        if digest is None:
            result["empty"] += 1
            continue
        title = "Quality today" if frequency == "daily" else "Quality this week"
        notifications.notify(db, user_id, "quality", title, digest["text"],
                             data={"kind": "quality", "digest": True, "frequency": frequency,
                                   "counts": digest["counts"], "since": digest["since"]},
                             group_key=f"quality-digest:{now.date().isoformat()}", digest=True)  # fmt: skip
        result["sent"] += 1
    return result


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


# --- reports ------------------------------------------------------------------------------------------------------


def compliance_now(db: Session) -> dict[str, int]:
    """How many recordings are in each compliance state (QP's status rows; recordings never assessed are not
    counted; under content restrictions, only the recordings the person can see)."""
    from sonara.models import RecordingQualityStatus, Track

    query = select(RecordingQualityStatus.compliance, func.count())
    if _restricted(db):
        query = query.join(Track, Track.id == RecordingQualityStatus.track_id)
    rows = db.execute(query.group_by(RecordingQualityStatus.compliance)).all()
    return {str(c): int(n) for c, n in rows}


def report(db: Session, *, period: str = "week", now: datetime | None = None) -> dict[str, Any]:
    """A quality report over the last day, week or 30 days: the counts (as the digest), their text, and the library's
    compliance now (recordings Quality assessed)."""
    if period not in PERIODS:
        raise ValueError(f"unknown period {period!r}")
    until = now or utcnow()
    since = until - PERIODS[period]
    found = counts(db, since=since, until=until)
    return {"period": period, "since": since.isoformat(), "until": until.isoformat(), "counts": found,
            "text": text(found) or "Nothing changed in quality.", "compliance": compliance_now(db)}  # fmt: skip


def send_report(db: Session, data: dict[str, Any], *, user: User | None) -> int:
    """Send a report as a notification: to ``user``, or (``None``) to the quality managers. Sent at once (a report
    is never held for a digest); returns how many got it."""
    from sonara.services import notifications

    title = {"day": "Quality report: the last day", "week": "Weekly quality report",
             "month": "Quality report: the last 30 days"}.get(str(data.get("period")), "Quality report")  # fmt: skip
    payload = {
        "kind": "quality",
        "report": True,
        "period": data.get("period"),
        "counts": data.get("counts") or {},
    }
    group = f"quality-report:{data.get('period')}:{str(data.get('until') or '')[:10]}"
    if user is not None:
        sent = notifications.notify(db, user.id, "quality", title, str(data.get("text") or ""), data=payload,
                                    group_key=group, instant=True)  # fmt: skip
        return int(sent is not None)
    return notifications.notify_permission(db, "quality.manage", "quality", title, str(data.get("text") or ""),
                                           data=payload, group_key=group, instant=True)  # fmt: skip


def request_report(db: Session, user: User, *, period: str = "week", send: bool = False) -> QualityJob:
    """``POST /quality/reports``: a ``report`` job (``quality:report:<period>``) that builds the report and, with
    ``send``, notifies the person who asked."""
    from sonara.core.errors import ValidationFailed

    if period not in PERIODS:
        raise ValidationFailed({"period": [f"one of {', '.join(PERIODS)}"]})
    job, _ = jobs.create(db, "report", user=user, params={"period": period, "send": bool(send),
                                                          "user_id": str(user.id)},
                         job_key=f"quality:report:{period}:{user.id}")  # fmt: skip
    return job


@jobs.handler("report")
def _report_job(db: Session, job: QualityJob) -> dict[str, Any]:
    from sonara.models import User
    from sonara.services import restrictions

    period = str((job.params or {}).get("period") or "week")
    raw = (job.params or {}).get("user_id")
    person = db.get(User, uuid.UUID(str(raw))) if raw else None
    # counted as the person who asked sees the library (their content restrictions)
    with restrictions.scoped(db, person) if person is not None else contextlib.nullcontext():
        data = report(db, period=period if period in PERIODS else "week")
    sent = 0
    if (job.params or {}).get("send"):
        sent = send_report(db, data, user=person) if person is not None else 0
    return {"report": data, "sent": sent}


__all__ = ["LINES", "PERIODS", "SEVERITIES", "SEVERITY", "SUMMARIZED", "build", "compliance_now", "counts",
           "min_severity", "notify", "notify_managers", "report", "request_report", "run", "send_report",
           "settings_for", "summarizes", "text", "update_settings", "wanted"]  # fmt: skip
