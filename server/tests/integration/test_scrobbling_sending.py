"""Scrobbling (Phase 43): sending every play exactly once through the ways services, networks and workers fail. The
services are fakes (``scrobble_helpers``) that keep whatever arrives, twice if it came twice."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.crypto import encrypt_secret
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import Notification, ScheduledTask, ScrobbleAccount, ScrobbleItem, Track, User
from sonara.services.scrobble import registry, sender
from sonara.services.scrobble.clients import listenbrainz
from tests.helpers import ApiClient
from tests.scrobble_helpers import (  # noqa: F401  (the fixtures, with a leading underscore, are used by name)
    API,
    DOWN,
    LASTFM,
    LB,
    LOST,
    Dispatched,
    FakeServices,
    _admin,
    _ana,
    _fake,
    _fm,
    _lastfm_keys,
    _track,
    _user,
    account_of,
    ago,
    items,
    play,
    work,
)
from tests.timemachine_helpers import make_track

pytestmark = pytest.mark.integration


def _plays(db: Session, user: User, count: int) -> list[str]:
    """``count`` queued plays, ten minutes apart: "Song 00" is the oldest."""
    titles = [f"Song {n:02d}" for n in range(count)]
    for n, title in enumerate(titles):
        play(db, user, make_track(db, title), ago(minutes=10 * (count - n)))
    return titles


def _due(db: Session, dispatched: Dispatched) -> None:
    """The wait is over: the schedule starts every account again."""
    db.execute(update(ScrobbleAccount).values(retry_at=None))
    db.commit()
    sender.tick()
    work(dispatched)


def test_plays_go_in_batches_oldest_first(
    ana: ScrobbleAccount, fm: ScrobbleAccount, fake: FakeServices, user: User, db: Session, dispatched: Dispatched,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    small = registry.Service("lastfm", "Last.fm", 4, 30_000, timedelta(days=14))
    monkeypatch.setitem(registry.SERVICES, "lastfm", small)
    titles = _plays(db, user, 10)
    dispatched.clear()  # the messages got lost
    sender.tick()
    work(dispatched)
    assert fake.titles(LB) == titles and fake.titles(LASTFM) == titles
    assert fake.submissions(LB) == 1 and fake.submissions(LASTFM) == 3


def test_a_long_queue_goes_on_in_another_run(
    ana: ScrobbleAccount, fake: FakeServices, user: User, db: Session, dispatched: Dispatched,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setitem(
        registry.SERVICES, "listenbrainz", registry.Service("listenbrainz", "ListenBrainz", 2, 0, None)
    )
    titles = _plays(db, user, 5)
    dispatched.clear()
    ticks = iter(range(0, 10_000, 100))  # every look at the clock is 100 s later
    monkeypatch.setattr(sender, "clock", lambda: float(next(ticks)))
    sender.run(ana.id)
    assert fake.titles() == titles[:2]
    assert [t[0] for t in dispatched] == ["scrobble.send"]
    work(dispatched)
    assert fake.titles() == titles


def test_one_bad_play_does_not_hold_up_the_others(
    admin: ApiClient,
    ana: ScrobbleAccount,
    fake: FakeServices,
    user: User,
    db: Session,
    dispatched: Dispatched,
) -> None:
    titles = _plays(db, user, 7)
    fake.invalid = {"Song 04"}
    work(dispatched)
    assert fake.titles() == [t for t in titles if t != "Song 04"]
    left = admin.get(f"{API}/accounts/{ana.id}/not-sent").json()
    assert [(x["title"], x["reason_code"], x["can_retry"]) for x in left] == [("Song 04", "not_valid", True)]
    # its name is corrected, and it goes again, alone
    db.execute(update(Track).where(Track.title == "Song 04").values(title="Song four"))
    db.commit()
    r = admin.post(f"{API}/accounts/{ana.id}/retry", json={"ids": [left[0]["id"]]})
    assert r.json() == {"retried": 1, "left": 0}
    work(dispatched)
    assert fake.titles()[-1] == "Song four" and len(fake.listens) == 7


def test_a_service_that_is_down_is_tried_later_and_nothing_is_lost(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    fake.answers = [503, 503, 503]
    play(db, user, track)
    for expected in (1, 2, 4):
        work(dispatched)
        row = account_of(db, user)
        assert row.retry_at is not None
        assert expected - 0.2 <= (row.retry_at - utcnow()).total_seconds() / 60 <= expected * 1.2 + 0.1
        asked = len(fake.requests)
        sender.tick()  # not before its time, whoever asks
        work(dispatched)
        sender.run(ana.id)
        assert len(fake.requests) == asked
        body = admin.get(API).json()["accounts"][0]
        assert (body["state"], body["problem_code"], body["waiting"]) == ("retrying", "busy", 1)
        db.execute(update(ScrobbleAccount).values(retry_at=utcnow() - timedelta(seconds=1)))
        db.commit()
        sender.tick()
    assert fake.submissions() == 3
    work(dispatched)
    assert fake.titles() == ["Roads"]
    body = admin.get(API).json()["accounts"][0]
    assert (body["state"], body["problem"], body["waiting"], body["retry_at"]) == ("ok", None, 0, None)


def test_try_now_does_not_wait(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    fake.answers = [503]
    play(db, user, track)
    work(dispatched)
    assert fake.listens == []
    assert admin.post(f"{API}/accounts/{ana.id}/check").json()["state"] == "ok"
    work(dispatched)
    assert fake.titles() == ["Roads"]


def test_a_lost_answer_is_not_a_second_play(
    ana: ScrobbleAccount, fm: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    """Last.fm with Pro is asked; ListenBrainz gets exactly the same listen again, which it stores once."""
    fake.pro = True
    fake.answers = [LOST, LOST]
    play(db, user, track)
    work(dispatched)
    assert {i.status for i in items(db)} == {"sending"}
    _due(db, dispatched)
    assert fake.titles(LASTFM) == ["Roads"]
    again = [x for x in fake.listens if x.host == LB]
    assert len(again) == 2 and again[0] == again[1]
    assert {i.status for i in items(db)} == {"sent"}


def test_a_lost_answer_of_last_fm_without_pro_sends_the_same_again(
    fm: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    """Nobody can be asked then: the same second and names again, never anything else."""
    fake.answers = [LOST]
    play(db, user, track)
    work(dispatched)
    db.execute(update(Track).values(title="Renamed meanwhile"))
    _due(db, dispatched)
    assert len(fake.listens) == 2 and fake.listens[0] == fake.listens[1]


def test_a_compatible_server_that_says_it_has_the_play(
    admin: ApiClient, fake: FakeServices, user: User, db: Session, dispatched: Dispatched
) -> None:
    """Maloja answers 409 to a timestamp it has: that's a play sent, alone and in a batch."""
    address = "https://maloja.example/apis/listenbrainz"
    r = admin.post(f"{API}/listenbrainz", json={"token": "token-of-ana", "address": address})
    assert r.status_code == 201, r.text
    db.execute(update(ScrobbleAccount).values(plays_from=ago(days=1)))
    titles = _plays(db, user, 3)
    dispatched.clear()
    fake.answers = [LOST]
    sender.run(account_of(db, user).id)
    assert fake.titles("maloja.example") == titles
    _due(db, dispatched)
    assert fake.titles("maloja.example") == titles
    assert {i.status for i in items(db)} == {"sent"}


def test_while_last_fm_cannot_say_what_arrived_nothing_is_sent_again(
    fm: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    fake.pro = True
    fake.answers = [LOST]
    play(db, user, track)
    work(dispatched)
    for _ in range(3):
        fake.key_error = 11  # offline for a while
        _due(db, dispatched)
        assert [i.status for i in items(db)] == ["sending"]
    fake.key_error = None
    _due(db, dispatched)
    assert fake.titles(LASTFM) == ["Roads"] and [i.status for i in items(db)] == ["sent"]


def test_a_worker_that_died_while_sending(
    ana: ScrobbleAccount, fake: FakeServices, user: User, db: Session, dispatched: Dispatched,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The plays arrived, and the process ended before it wrote that down."""
    _plays(db, user, 3)
    dispatched.clear()

    class Killed(BaseException):
        pass

    def killed(self: Any, outcomes: Any) -> None:
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(sender._Run, "_answered", killed)
        with pytest.raises(Killed):
            sender.run(ana.id)
    assert {i.status for i in items(db)} == {"sending"} and len(fake.listens) == 3
    sender.tick()
    work(dispatched)
    assert {i.status for i in items(db)} == {"sent"}
    assert len({(x.at, x.title) for x in fake.listens}) == 3  # the same three, to the second


def test_two_workers_never_send_for_one_account_at_once(
    ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    play(db, user, track)
    account_id = ana.id
    db.commit()
    inside: list[dict[str, int]] = []

    def meanwhile(request: httpx.Request) -> httpx.Response:
        inside.append(sender.run(account_id))
        return httpx.Response(200, json={"status": "ok"})

    fake.answers = [meanwhile]
    work(dispatched)
    assert inside == [{}] and fake.submissions() == 1


def test_disconnecting_while_a_request_runs(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    """The answer has nowhere to go, and nothing breaks: no request holds a transaction open."""
    play(db, user, track)
    address = f"{API}/accounts/{ana.id}"
    db.commit()

    def meanwhile(request: httpx.Request) -> httpx.Response:
        assert admin.delete(address).status_code == 204
        return httpx.Response(200, json={"status": "ok"})

    fake.answers = [meanwhile]
    work(dispatched)
    assert items(db) == []


def test_rate_limits_are_kept(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    fake.headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-In": "40"}
    fake.answers = [429]
    play(db, user, track)
    work(dispatched)
    row = account_of(db, user)
    assert row.last_error == "rate_limited" and row.retry_at is not None
    assert 39 <= (row.retry_at - utcnow()).total_seconds() <= 49
    # nobody else asks either while the pause lasts
    fake.headers = {}
    asked = len(fake.requests)
    assert admin.post(f"{API}/listenbrainz", json={"token": "token-of-ben"}).status_code == 422
    assert len(fake.requests) == asked
    get_redis().delete(f"scrobble:pause:{LB}")
    # and one request a second, whoever it is for: the pace is shared through Redis
    monkeypatch.setattr(listenbrainz, "MIN_INTERVAL_MS", 1000)
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        get_redis().delete(f"scrobble:pace:{LB}")

    monkeypatch.setattr(listenbrainz, "sleep", sleep)
    listenbrainz.ListenBrainzClient("token-of-ana").check()
    assert slept == []
    listenbrainz.ListenBrainzClient("token-of-ben").check()
    assert slept


def test_last_fms_daily_limit_waits_and_its_refusals_are_shown(
    admin: ApiClient, fm: ScrobbleAccount, fake: FakeServices, user: User, db: Session, dispatched: Dispatched
) -> None:
    titles = _plays(db, user, 4)
    fake.ignored = {"Song 00": 1, "Song 02": 5, "Song 03": 5}
    work(dispatched)
    assert fake.titles(LASTFM) == ["Song 01"]
    assert [i.status for i in items(db)] == ["refused", "sent", "waiting", "waiting"]
    row = account_of(db, user, "lastfm")
    assert row.last_error == "daily_limit" and row.retry_at is not None
    assert timedelta(hours=2.9) < row.retry_at - utcnow() < timedelta(hours=3.7)
    left = admin.get(f"{API}/accounts/{fm.id}/not-sent").json()
    assert [(x["title"], x["reason"]) for x in left] == [
        ("Song 00", "Last.fm doesn't accept this artist name.")
    ]
    fake.ignored = {}
    assert admin.post(f"{API}/accounts/{fm.id}/retry", json={}).json() == {"retried": 1, "left": 0}
    work(dispatched)
    assert sorted(fake.titles(LASTFM)) == titles


def test_a_revoked_sign_in_stops_the_account_and_says_so(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    fake.tokens = {}
    play(db, user, track, ago(minutes=60))
    work(dispatched)
    body = admin.get(API).json()["accounts"][0]
    assert (body["state"], body["problem_code"], body["waiting"]) == ("disconnected", "sign_in_refused", 1)
    assert "Connect the account again" in body["problem"]
    (note,) = db.scalars(select(Notification).where(Notification.category == "scrobbling"))
    assert note.title == "ListenBrainz needs to be connected again"
    assert "Roads" not in note.body and " ana" not in note.body
    asked = len(fake.requests)
    play(db, user, track, ago(minutes=30))  # keeps waiting with the others
    sender.tick()
    work(dispatched)
    assert len(fake.requests) == asked
    assert admin.post(f"{API}/accounts/{ana.id}/retry", json={}).status_code == 409
    # connected again: everything that waited goes
    fake.tokens = {"new-token-of-ana": "ana"}
    assert admin.post(f"{API}/listenbrainz", json={"token": "new-token-of-ana"}).status_code == 200
    work(dispatched)
    assert fake.titles() == ["Roads", "Roads"]


def test_an_account_on_hold_is_not_a_revoked_token(
    ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    fake.answers = [401]  # ListenBrainz' answer for people without a confirmed e-mail address
    play(db, user, track)
    work(dispatched)
    row = account_of(db, user)
    assert (row.status, row.last_error) == ("connected", "account_refused")
    assert [i.status for i in items(db)] == ["waiting"]


def test_the_servers_last_fm_key_is_an_administrators_problem(
    fm: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    fake.key_error = 10
    play(db, user, track)
    work(dispatched)
    row = account_of(db, user, "lastfm")
    assert (row.status, row.last_error) == ("connected", "server_key")
    assert row.retry_at is not None and row.retry_at > utcnow() + timedelta(minutes=55)
    monkeypatch.setattr(get_settings(), "lastfm_api_secret", None)
    _due(db, dispatched)
    assert account_of(db, user, "lastfm").last_error == "no_server_key"
    assert [i.status for i in items(db)] == ["waiting"]


def test_a_changed_secret_key_asks_for_a_new_sign_in(
    ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    db.execute(update(ScrobbleAccount).values(credentials_encrypted=b"not readable"))
    db.commit()
    play(db, user, track)
    work(dispatched)
    row = account_of(db, user)
    assert (row.status, row.last_error) == ("disconnected", "sign_in_unreadable") and fake.requests == []


def test_after_fourteen_days_a_play_is_given_up(
    admin: ApiClient, ana: ScrobbleAccount, fm: ScrobbleAccount, fake: FakeServices, user: User, track: Track,
    db: Session, dispatched: Dispatched,
) -> None:  # fmt: skip
    lb_id, fm_id = ana.id, fm.id
    play(db, user, track)
    dispatched.clear()
    by_account = {i.account_id: i for i in items(db)}
    assert abs(by_account[lb_id].expires_at - utcnow() - timedelta(days=14)) < timedelta(minutes=1)
    assert by_account[fm_id].expires_at == by_account[fm_id].started_at + timedelta(days=14)
    db.execute(update(ScrobbleItem).values(expires_at=utcnow() - timedelta(seconds=1)))
    db.execute(update(ScrobbleAccount).values(retry_at=utcnow() + timedelta(hours=3)))  # they never get to it
    db.commit()
    assert sender.tick()["expired"] == 2
    work(dispatched)
    assert fake.listens == []
    (left,) = admin.get(f"{API}/accounts/{lb_id}/not-sent").json()
    assert (left["title"], left["reason_code"]) == ("Roads", "expired")
    assert admin.post(f"{API}/accounts/{lb_id}/retry", json={}).json() == {"retried": 1, "left": 0}
    work(dispatched)
    assert fake.titles() == ["Roads"]
    # a play Last.fm won't take anymore is said to be too old at once, and can't be tried again
    db.execute(update(ScrobbleAccount).values(plays_from=utcnow() - timedelta(days=40), retry_at=None))
    db.commit()
    play(db, user, track, ago(days=20))
    work(dispatched)
    late = admin.get(f"{API}/accounts/{fm_id}/not-sent").json()[-1]
    assert (late["reason_code"], late["can_retry"]) == ("too_old", False)
    assert admin.post(f"{API}/accounts/{fm_id}/retry", json={"ids": [late["id"]]}).json() == {
        "retried": 0,
        "left": 1,
    }
    assert fake.titles(LB) == ["Roads", "Roads"]  # ListenBrainz takes it


def test_old_rows_are_cleaned_up(
    ana: ScrobbleAccount, fake: FakeServices, user: User, db: Session, dispatched: Dispatched
) -> None:
    _plays(db, user, 3)
    fake.invalid = {"Song 01"}
    work(dispatched)
    db.execute(update(ScrobbleItem).values(finished_at=utcnow() - timedelta(days=31)))
    db.commit()
    assert sender.tick()["removed"] == 1
    db.execute(update(ScrobbleItem).values(finished_at=utcnow() - timedelta(days=91)))
    db.commit()
    assert sender.tick()["removed"] == 2


def test_no_names_or_tokens_in_the_logs(
    ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    with caplog.at_level(logging.DEBUG, logger="sonara"):
        fake.answers = [503, LOST, DOWN, 401]
        for minutes in (120, 90, 60, 30):
            play(db, user, track, ago(minutes=minutes))
            _due(db, dispatched)
        fake.tokens = {}
        _due(db, dispatched)
    records = " ".join(str(vars(r)) for r in caplog.records)
    assert "scrobbling waits" in records and "sign_in_refused" in records
    for private in ("token-of-ana", "Roads", "Portishead", "'ana'"):
        assert private not in records


def test_the_schedule_runs_the_tick(admin: ApiClient, db: Session) -> None:
    from sonara.services import scheduling
    from sonara.worker import tasks_scrobble

    scheduling.ensure_system_schedules(db)
    db.commit()
    assert tasks_scrobble.scrobble_tick() == {"started": 0, "expired": 0, "removed": 0}
    db.expire_all()
    row = db.scalars(select(ScheduledTask).where(ScheduledTask.task_name == "scrobble.tick")).one()
    assert row.last_status == "succeeded"


def test_an_unchecked_account_is_checked_before_anything_is_sent(
    ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    """How a restore leaves every account (``backup.AFTER_RESTORE``)."""
    db.execute(update(ScrobbleAccount).values(checked_at=None))
    db.commit()
    play(db, user, track)
    work(dispatched)
    assert [what for _, what, _ in fake.requests] == ["/1/validate-token", "/1/submit-listens"]
    # the token is somebody else's by now: nothing goes to their account
    other = encrypt_secret("token-of-ben")
    db.execute(update(ScrobbleAccount).values(checked_at=None, credentials_encrypted=other))
    db.commit()
    play(db, user, track, ago(minutes=40))
    work(dispatched)
    assert fake.titles() == ["Roads"] and account_of(db, user).status == "disconnected"


def test_a_server_in_recovery_mode_sends_nothing(
    ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services.vault import recovery_mode

    play(db, user, track)
    with monkeypatch.context() as patch:
        patch.setattr(recovery_mode, "is_active", lambda db: True)
        work(dispatched)
        sender.tick()
        work(dispatched)
        assert fake.requests == []
    _due(db, dispatched)
    assert fake.titles() == ["Roads"]
