"""Insights notifications (category ``insights``, decisions §16): the category's rules for ``notifications.notify``
(``notifications.CATEGORY_HOOKS``), the texts, and what is told when.

A notification's ``data`` is ``{"event": kind, …}`` with ids and codes (never ``kind``: the website routes that to Sonara
Flow). ``event`` is one of ``registry.NOTIFICATION_KINDS``, or ``digest``.

**Texts** name no music, no report and no number about listening: they can reach Discord, webhooks and modules. What it
is about is behind the link, where the person's permissions apply.

**Who gets one** (:func:`wanted`): Insights is on, for the server and for the person; achievements only for who turned
their notifications on.

**Once.** :func:`send` claims ``(kind, subject)`` in the ledger, so a job that runs twice tells people once.

**Digest.** Only achievements can wait for one (setting ``digest_frequency``, or the person's choice); reports and files
somebody waits for are told at once. What waits is a ledger row of kind ``held``; the step ``notify.digest`` tells
about all of it a day or a week after the first. During the person's quiet hours Sonara itself shows a notification
at once, webhooks and modules get it afterwards (``notify.quiet``).

**Every report of its own.** Each run is a notification of its own: one that is merged into an unread one isn't sent to
webhooks and modules again, so who reads them in Discord would hear of the first week only. In Sonara the newest one
takes the place of those about earlier runs of the same report, which count as read then.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import InsightsLedgerEntry, Notification
from sonara.services import notifications
from sonara.services.insights import config, events, ledger, preferences, registry, signals, tick
from sonara.services.timemachine import preferences as timemachine_preferences
from sonara.services.timemachine.notify import quiet_at

CATEGORY = "insights"
DIGEST = "digest"  # ``data.event`` of a digest
REPORTS = ("report_ready", "report_failed")
DIGEST_KINDS = frozenset({"achievement"})
PERIODS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
SLACK = timedelta(minutes=10)  # the step runs hourly: don't make a day 25 hours long for a few minutes
PER_STEP = 500
NOTICE, HELD = "notice:", "held"

TEXTS: dict[str, tuple[str, str]] = {
    "report_ready": ("Your report is ready", "Open it in Insights."),
    "report_shared": ("A report you get is ready", "Open it in Insights."),
    "report_incomplete": (
        "Your report is ready",
        "A part of it couldn't be made. Open it in Insights to see which.",
    ),
    "report_failed": ("A report couldn't be made", "Open Insights to see why and to make it again."),
    "export_ready": ("Your file is ready", "Download it in Insights. It is deleted after a few days."),
    "export_failed": ("Your file couldn't be made", "Open Insights to see why and to try again."),
    "card_ready": ("Your statistics card is ready", "Open it in Insights."),
    "achievement": ("You reached an achievement", "Open Insights to see which."),
}

__all__ = ["CATEGORY", "DIGEST_KINDS", "defer_outbound", "send", "summarizes", "wanted"]


# --- the category's rules (notifications.CATEGORY_HOOKS) ------------------------------------------------------------


def wanted(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether the person gets this notification (see the module)."""
    kind = str((data or {}).get("event") or "")
    if kind not in registry.NOTIFICATION_KINDS or not config.enabled(db):
        return False
    prefs = preferences.get(db, user_id)
    if kind == "achievement":
        return prefs.enabled and prefs.achievements and prefs.achievement_notifications
    return prefs.enabled


def summarizes(data: dict[str, Any] | None) -> bool:
    """Whether the digest counts it (only then may it wait for the digest)."""
    return str((data or {}).get("event") or "") in DIGEST_KINDS


def defer_outbound(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether webhooks and modules wait: during the person's quiet hours for Insights."""
    local = utcnow().astimezone(timemachine_preferences.zone(db, user_id)).time()
    return quiet_at(preferences.get(db, user_id).quiet_hours, local)


# --- telling ----------------------------------------------------------------------------------------------------------


def send(
    db: Session,
    user_id: uuid.UUID,
    kind: str,
    *,
    subject: object,
    text: str | None = None,
    group: str | None = None,
    **data: Any,
) -> bool:
    """Tell somebody once about ``subject`` (an id). ``text``: the key in :data:`TEXTS` (default: the kind's own).
    ``data``: ids and codes. Returns whether it was sent or waits for a digest."""
    if kind not in registry.NOTIFICATION_KINDS:
        raise ValueError(f"unknown Insights notification {kind!r}")
    body = events.clean({"event": kind, **data})
    if not wanted(db, user_id, body) or not ledger.once(db, user_id, NOTICE + kind, subject):
        return False
    if kind in DIGEST_KINDS and notifications.frequency(db, user_id, CATEGORY) != "instant":
        return ledger.once(db, user_id, HELD, f"{kind}:{subject}")
    title, words = TEXTS[text or kind]
    row = notifications.notify(
        db, user_id, CATEGORY, title, words, data=body, group_key=f"insights:{group or f'{kind}:{subject}'}",
        instant=True,
    )  # fmt: skip
    return row is not None


def _replaces(db: Session, user_id: uuid.UUID, report_id: uuid.UUID | None, run_id: uuid.UUID) -> None:
    """The newest run of a report is the one to open: what is still unread about its earlier ones counts as read."""
    if report_id is None:
        return
    about = and_(
        Notification.data["event"].astext.in_(REPORTS), Notification.data["run_id"].astext != str(run_id)
    )
    db.execute(
        update(Notification)
        .where(Notification.user_id == user_id, Notification.category == CATEGORY, Notification.read_at.is_(None),
               about, Notification.data["report_id"].astext == str(report_id))
        .values(read_at=utcnow())
    )  # fmt: skip


@signals.on("report_finished", "report_failed", "export_finished", "export_failed", "milestone", order=600)
def _tell(db: Session, user_id: uuid.UUID | None, data: Any) -> None:
    if user_id is None:
        return
    match data:
        case signals.ReportFinished():
            if data.notify:
                text = "report_shared" if data.recipient else "report_incomplete" if data.warnings else None
                if send(db, user_id, "report_ready", subject=data.run_id, text=text, run_id=data.run_id,
                        report_id=data.report_id):  # fmt: skip
                    _replaces(db, user_id, data.report_id, data.run_id)
        case signals.ReportFailed():
            if data.notify and send(db, user_id, "report_failed", subject=data.run_id, run_id=data.run_id,
                                    report_id=data.report_id, code=data.code):  # fmt: skip
                _replaces(db, user_id, data.report_id, data.run_id)
        case signals.ExportFinished() | signals.ExportFailed():
            if data.notify:
                failed = isinstance(data, signals.ExportFailed)
                send(db, user_id, "export_ready", subject=data.export_id, export_id=data.export_id,
                     text="export_failed" if failed else None,
                     status="failed" if failed else "ready")  # fmt: skip
        case signals.Milestone():
            if data.announce:
                send(db, user_id, "achievement", subject=data.achievement_id, achievement_id=data.achievement_id,
                     key=data.key, group="achievements")  # fmt: skip


@tick.step("notify.quiet", every=timedelta(minutes=15), order=690, always=True)
def _after_quiet_hours(db: Session, now: datetime) -> int:
    """Give webhooks and modules what waited for people's quiet hours to end. Watch and Blend send everybody's when they
    have something waiting; this is for a server where both are off."""
    deferred = Notification.data[notifications.OUTBOUND].astext == "deferred"
    held = db.scalar(select(Notification.id).where(Notification.category == CATEGORY, deferred).limit(1))
    return notifications.deliver_deferred(db) if held is not None else 0


@tick.step("notify.digest", every=timedelta(hours=1), order=700)
def _digest(db: Session, now: datetime) -> int:
    """Tell people about the achievements that waited for their digest."""
    waiting = db.execute(
        select(InsightsLedgerEntry.user_id, func.count(), func.min(InsightsLedgerEntry.created_at))
        .where(InsightsLedgerEntry.kind == HELD, InsightsLedgerEntry.user_id.is_not(None))
        .group_by(InsightsLedgerEntry.user_id)
        .order_by(func.min(InsightsLedgerEntry.created_at))
        .limit(PER_STEP)
    ).all()
    sent = 0
    for user_id, count, first in waiting:
        assert user_id is not None
        period = PERIODS.get(notifications.frequency(db, user_id, CATEGORY), timedelta(0))
        if first + period > now + SLACK:
            continue
        ledger.forget(db, user_id, HELD)
        if not wanted(db, user_id, {"event": "achievement"}):  # turned off since
            continue
        title = "You reached an achievement" if count == 1 else f"You reached {count} achievements"
        row = notifications.notify(
            db, user_id, CATEGORY, title, "Open Insights to see which.", data={"event": DIGEST, "count": int(count)},
            group_key="insights:achievements", digest=True,
        )  # fmt: skip
        sent += row is not None
    return sent
