"""Phase 42: private listening sessions leave their window from 1.14 on, so Blends can leave those plays out (decisions
§5.5). Before, the plays were stored unmarked and nobody could tell them apart."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ListeningEvent, PrivateSession, User
from sonara.services import now_playing, privacy, private_sessions
from tests import blend_helpers as h
from tests.helpers import complete_setup, login

NOW = datetime(2027, 6, 1, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)


def _windows(db: Session, user: User) -> list[tuple[datetime, datetime]]:
    db.expire_all()
    rows = db.scalars(
        select(PrivateSession).where(PrivateSession.user_id == user.id).order_by(PrivateSession.started_at)
    )
    return [(r.started_at, r.ends_at) for r in rows]


def test_one_window_per_session(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    private_sessions.changed(db, ben.id, NOW + 9 * HOUR, now=NOW)
    private_sessions.changed(db, ana.id, NOW + HOUR, now=NOW)
    assert _windows(db, ana) == [(NOW, NOW + HOUR)]
    private_sessions.changed(db, ana.id, NOW + 3 * HOUR, now=NOW + HOUR / 2)  # longer
    private_sessions.changed(db, ana.id, NOW + 2 * HOUR, now=NOW + HOUR)  # shorter
    assert _windows(db, ana) == [(NOW, NOW + 2 * HOUR)]
    private_sessions.changed(db, ana.id, None, now=NOW + HOUR)  # ended early
    private_sessions.changed(db, ana.id, None, now=NOW + 1.5 * HOUR)  # there is none now
    assert _windows(db, ana) == [(NOW, NOW + HOUR)]
    private_sessions.changed(db, ana.id, NOW + 5 * HOUR, now=NOW + 4 * HOUR)  # another one
    private_sessions.changed(db, ana.id, NOW + 3 * HOUR, now=NOW + 4.5 * HOUR)  # an end that has passed: now
    assert _windows(db, ana) == [(NOW, NOW + HOUR), (NOW + 4 * HOUR, NOW + 4.5 * HOUR)]
    assert _windows(db, ben) == [(NOW, NOW + 9 * HOUR)]


def test_the_privacy_setting_writes_them(client: TestClient, app: Any, db: Session) -> None:
    complete_setup(client)
    ana = h.make_user(db, "ana")
    api = login(TestClient(app), "ana", h.PASSWORD)

    def put(**body: Any) -> None:
        assert api.put("/api/v1/me/public-profile", json=body).status_code == 200

    put(now_playing=False)
    assert _windows(db, ana) == []
    put(private_minutes=60)
    ((start, end),) = _windows(db, ana)
    assert end - start == HOUR and abs(utcnow() - start) < timedelta(minutes=1)
    put(private_minutes=120)
    put(history=True)  # other settings leave it alone
    ((again, longer),) = _windows(db, ana)
    assert again == start and longer > end
    put(private_minutes=0)
    ((_, closed),) = _windows(db, ana)
    assert closed <= utcnow() and not now_playing.private_session(now_playing.profile(db, ana.id))


def test_which_plays_count_as_private(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    song = h.song(db, "One")
    h.private_session(db, ana, NOW, NOW + HOUR)
    h.private_session(db, ana, NOW + HOUR / 2, NOW + HOUR)  # overlapping ones count once
    times = [NOW - timedelta(seconds=1), NOW, NOW + HOUR / 2, NOW + HOUR - timedelta(seconds=1), NOW + HOUR]
    for user in (ana, ben):
        h.seed_events(db, user, [h.Play(at=t, track=song) for t in times])
    e = ListeningEvent
    kept = db.scalars(
        select(e.started_at).where(e.user_id == ana.id, private_sessions.exclude()).order_by(e.started_at)
    )
    assert kept.all() == [times[0], times[4]]  # a play belongs to the session it started in
    assert len(db.scalars(select(e.id).where(e.user_id == ben.id, private_sessions.exclude())).all()) == 5
    other = e.__table__.alias("le")
    query = select(other.c.id).where(private_sessions.exclude(other.c.started_at, other.c.user_id))
    assert len(db.execute(query).all()) == 7
    ((found,),) = [private_sessions.plays(db, ana.id, "UTC")]
    assert (found.key, found.plays, found.events, found.day) == (f"t:{song.id}", 3, 3, NOW.date())
    assert private_sessions.plays(db, ben.id, "UTC") == []


def test_what_to_subtract_matches_the_rollups(db: Session) -> None:
    """Per local day, source and recording, counted as Time Machine's rollups count."""
    ana = h.make_user(db, "ana", tz="Pacific/Auckland")
    one, source = h.song(db, "One"), h.make_source(db, ana)
    ext = h.make_external(db, "Outside", ["Bo"])
    late = datetime(2027, 5, 31, 13, tzinfo=UTC)  # June 1st in Auckland
    h.private_session(db, ana, late - HOUR, late + 3 * HOUR)
    h.seed_events(db, ana, [
        h.Play(at=late - timedelta(days=2), track=one), h.Play(at=late - timedelta(minutes=90), track=one),
        h.Play(at=late, track=one, played_ms=1000, counted=False, skipped=True), h.Play(at=late + HOUR, track=one),
        h.Play(at=late + 2 * HOUR, external=ext, source=source, title="Outside")])  # fmt: skip
    rows = private_sessions.plays(db, ana.id, "Pacific/Auckland")
    assert [(r.day, r.month, r.source, r.key, r.events, r.plays, r.skipped, r.listened_ms) for r in rows] == sorted([
        (date(2027, 6, 1), date(2027, 6, 1), "native", f"t:{one.id}", 2, 1, 1, 181_000),
        (date(2027, 6, 1), date(2027, 6, 1), str(source.id), f"x:{ext.id}", 1, 1, 0, 180_000)],
        key=lambda r: (r[0], r[2], r[3]))  # fmt: skip
    assert private_sessions.plays(db, ana.id, "Pacific/Auckland", last=date(2027, 5, 31)) == []
    assert (
        len(private_sessions.plays(db, ana.id, "Pacific/Auckland", date(2027, 6, 1), date(2027, 6, 1))) == 2
    )
    assert private_sessions.any_between(db, ana.id, date(2027, 6, 1), date(2027, 6, 1))
    assert not private_sessions.any_between(db, ana.id, date(2027, 6, 5))
    assert not private_sessions.any_between(db, ana.id, last=date(2027, 5, 20))


def test_they_go_with_the_history(db: Session) -> None:
    ana = h.make_user(db, "ana")
    h.private_session(db, ana, NOW - 9 * HOUR, NOW - 8 * HOUR)
    h.private_session(db, ana, NOW - 5 * HOUR, NOW - 4 * HOUR)
    h.private_session(db, ana, NOW - HOUR, NOW + HOUR)  # still on
    private_sessions.history_deleted(db, ana.id, since=NOW - 6 * HOUR, now=NOW)
    assert _windows(db, ana) == [
        (NOW - 9 * HOUR, NOW - 8 * HOUR),
        (NOW, NOW + HOUR),
    ]  # what's next stays private
    private_sessions.history_deleted(db, ana.id, now=NOW + HOUR / 2)
    assert _windows(db, ana) == [(NOW + HOUR / 2, NOW + HOUR)]


def test_deleting_the_history_and_exporting(db: Session) -> None:
    ana = h.make_user(db, "ana")
    now = utcnow()
    h.private_session(db, ana, now - 3 * HOUR, now - 2 * HOUR)
    data = json.loads("".join(privacy.export(db, ana.id)))
    assert len(data["private_sessions"]) == 1 and data["private_sessions"][0]["started_at"].endswith("Z")
    ana = db.get(User, ana.id)  # type: ignore[assignment]  # the export lets go of everything it loaded
    privacy.delete_history(db, ana)
    db.commit()
    assert _windows(db, ana) == []
