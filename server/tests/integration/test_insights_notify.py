"""Sonara Insights (Phase 43), notifications: who is told, when webhooks and modules hear of it, what they are told, and that
each run of a report is told about on its own. (Once per subject, the digest and the texts: ``test_insights_signals.py``.)"""

from __future__ import annotations

import json
import uuid
from datetime import time
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.crypto import encrypt_secret
from sonara.models import Notification, User, Webhook
from sonara.services import hooks, notifications, webhooks
from sonara.services.insights import notify, signals, tick
from sonara.services.timemachine.notify import quiet_at
from tests import insights_helpers as h

pytestmark = pytest.mark.integration

Queue = list[tuple[str, dict[str, Any]]]


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """What modules heard of (``notification.created``)."""
    seen: list[dict[str, Any]] = []
    emit = hooks.emit

    def record(db: Session, event: str, payload: dict[str, Any], **kw: Any) -> Any:
        if event == "notification.created":
            seen.append(payload)
        return emit(db, event, payload, **kw)

    monkeypatch.setattr(hooks, "emit", record)
    return seen


def hook(db: Session, user: User, kind: str = "discord", categories: list[str] | None = None) -> Webhook:
    row = Webhook(user_id=user.id, name="Phone", kind=kind, url_encrypted=encrypt_secret("https://example.com/x"), url_hint="example.com/…",
                  secret_encrypted=encrypt_secret("s" * 40), categories=categories or [])  # fmt: skip
    db.add(row)
    db.commit()
    return row


def report(
    db: Session, user: User, report_id: uuid.UUID | None, name: str = "report_finished", **more: Any
) -> uuid.UUID:
    run_id = uuid.uuid4()
    signals.send(db, name, user, run_id=run_id, report_id=report_id, **more)
    db.commit()
    return run_id


def notes(db: Session, user: User) -> list[Notification]:
    db.expire_all()
    stmt = select(Notification).where(Notification.user_id == user.id)
    return list(db.scalars(stmt.order_by(Notification.created_at, Notification.id)))


def outside(dispatched: Queue) -> list[dict[str, Any]]:
    return [kwargs["notification"] for name, kwargs in dispatched if name == "notifications.webhook"]


def test_every_run_of_a_report_goes_outside_and_the_newest_is_the_one_to_open(
    db: Session, ana: User, dispatched: Queue, told: list[dict[str, Any]]
) -> None:
    """Three weeks of one report that nobody opened in Sonara, and another report in between."""
    hook(db, ana)
    weekly, other = uuid.uuid4(), uuid.uuid4()
    runs = [report(db, ana, weekly), report(db, ana, weekly, warnings=1)]
    aside = report(db, ana, other)
    runs.append(report(db, ana, weekly, "report_failed", code="timeout"))
    signals.send(
        db, "report_failed", ana, run_id=runs[-1], report_id=weekly, code="timeout"
    )  # the job ran twice
    db.commit()
    assert [n["data"]["run_id"] for n in outside(dispatched)] == [str(r) for r in (*runs[:2], aside, runs[2])]
    assert [p["title"] for p in told] == ["Your report is ready"] * 3 + ["A report couldn't be made"]
    found = notes(db, ana)
    assert [(n.data["run_id"], n.read_at is None) for n in found] == [
        (str(runs[0]), False), (str(runs[1]), False), (str(aside), True), (str(runs[2]), True)]  # fmt: skip
    assert notifications.unread_count(db, ana.id) == 2


def test_runs_without_a_report_dont_replace_each_other(db: Session, ana: User) -> None:
    for _ in range(2):
        report(db, ana, None)
    assert [n.read_at for n in notes(db, ana)] == [None, None]


def test_quiet_hours_hold_what_leaves_sonara_also_without_watch_and_blend(
    db: Session, ana: User, dispatched: Queue, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    hook(db, ana)
    assert quiet_at(notify.preferences.QuietHours(enabled=True, start="22:00", end="07:00"), time(23))
    h.set_preferences(db, ana, quiet_hours={"enabled": True, "start": "00:00", "end": "23:59"})
    monkeypatch.setattr(notify, "quiet_at", lambda quiet, at: quiet.enabled)
    report(db, ana, uuid.uuid4())
    assert len(notes(db, ana)) == 1  # Sonara itself shows it
    assert (outside(dispatched), told) == ([], [])
    assert tick.run(only="notify.quiet") == {"notify.quiet": 0}
    h.set_settings(db, enabled=False)  # what was promised still arrives
    h.set_preferences(db, ana, quiet_hours={"enabled": False, "start": "22:00", "end": "07:00"})
    assert tick.run(only="notify.quiet") == {"notify.quiet": 1}
    assert len(outside(dispatched)) == len(told) == 1
    assert "outbound" not in notes(db, ana)[0].data
    assert tick.run(only="notify.quiet") == {"notify.quiet": 0}


def test_what_discord_webhooks_and_modules_are_told(
    db: Session, ana: User, dispatched: Queue, told: list[dict[str, Any]]
) -> None:
    """Every kind of Insights notification: ids and codes, no name, no number about listening, no address of a file."""
    h.set_preferences(db, ana, achievement_notifications=True)
    discord, generic = hook(db, ana), hook(db, ana, "generic")
    hook(db, ana, "generic", ["account"])  # doesn't want these
    report(db, ana, uuid.uuid4(), recipient=True)
    report(db, ana, uuid.uuid4(), "report_failed", code="forbidden")
    for name, more in (("export_finished", {}), ("export_failed", {"code": "too_large"})):
        signals.send(db, name, ana, export_id=uuid.uuid4(), kind="history", format="csv", **more)
    signals.send(db, "milestone", ana, achievement_id=uuid.uuid4(), key="plays_1000", value=1000)
    db.commit()
    sent = outside(dispatched)
    assert len(sent) == 10
    assert [n["title"] for n in sent[::2]] == [
        "A report you get is ready", "A report couldn't be made", "Your file is ready", "Your file couldn't be made",
        "You reached an achievement"]  # fmt: skip
    codes = {"event", "run_id", "report_id", "code", "export_id", "status", "achievement_id", "key"}
    for notification in sent:
        assert notification["category"] == "insights"
        assert set(notification["data"]) <= codes
        doc = json.loads(webhooks._body(discord, ana, notification)[0])
        (embed,) = doc["embeds"]
        assert (embed["title"], embed["footer"]["text"]) == (notification["title"], "Sonara · Insights")
        said = json.dumps(doc) + json.dumps(
            json.loads(webhooks._body(generic, ana, notification)[0])["notification"]
        )
        assert not any(secret in said for secret in ("http", "token", "/api/", '"1000"', " 1000"))
    assert len(told) == 5
    assert set(told[0]) == {"notification_id", "category", "title", "body"}


def test_who_isnt_told(db: Session, ana: User, dispatched: Queue) -> None:
    hook(db, ana)
    notifications.set_muted(db, ana, ["insights"])
    report(db, ana, uuid.uuid4())
    notifications.set_muted(db, ana, [])
    h.set_preferences(db, ana, enabled=False)
    report(db, ana, uuid.uuid4())
    h.set_preferences(db, ana, enabled=True)
    report(db, ana, uuid.uuid4(), notify=False)
    ana.is_active = False
    db.commit()
    report(db, ana, uuid.uuid4())
    assert notes(db, ana) == []
    assert outside(dispatched) == []
