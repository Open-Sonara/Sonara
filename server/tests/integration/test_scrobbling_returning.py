"""Scrobbling and Migration together (Phase 43): what Sonara sent to a service and reads back from it is the same play,
and what Migration imports is never sent out. Through Migration's real adapters and engine; the services are fakes that
show what they were sent (``scrobble_helpers``)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    ListeningEvent,
    ListeningEventSource,
    MigrationJob,
    MigrationSource,
    ScrobbleAccount,
    ScrobbleItem,
    Track,
    User,
)
from sonara.services.migrate import dedupe, engine, plans, sources
from tests.history_helpers import by_title_and_isrc
from tests.scrobble_helpers import (  # noqa: F401  (the fixtures, with a leading underscore, are used by name)
    LASTFM,
    LB,
    Dispatched,
    FakeServices,
    Listen,
    _admin,
    _ana,
    _fake,
    _fm,
    _lastfm_keys,
    _track,
    _user,
    ago,
    items,
    play,
    work,
)
from tests.timemachine_helpers import Play, make_source, make_track, seed_events

pytestmark = pytest.mark.integration


def _import(db: Session, user: User, source: MigrationSource) -> dict[str, int]:
    """The source's history through the real engine: its counters."""
    plan = plans.create(
        db, user, source_id=source.id, categories={"history": {"enabled": True, "options": {}}}
    )
    job = engine.create_job(db, plan, user, kind="import")
    db.commit()
    assert engine.run(job.id, worker_id="test") == "ready"
    db.expire_all()
    job = db.get_one(MigrationJob, job.id)
    engine.approve(db, job, user, preview_fingerprint=job.preview_fingerprint or "")
    db.commit()
    assert engine.run(job.id, worker_id="test") == "completed"
    db.expire_all()
    return {
        k: v
        for k, v in db.get_one(MigrationJob, job.id).counters.items()
        if k in ("imported", "merged", "skipped")
    }


def _count(db: Session, model: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


@pytest.fixture(name="resolved")
def _resolved(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    return by_title_and_isrc(monkeypatch)


@pytest.mark.parametrize("service", ["listenbrainz", "lastfm"])
def test_sent_plays_read_back_are_the_same_plays(
    service: str, fake: FakeServices, ana: ScrobbleAccount, fm: ScrobbleAccount, user: User, track: Track, db: Session,
    dispatched: Dispatched, resolved: list[int],
) -> None:  # fmt: skip
    fake.pro = True
    host, name = (LB, "ana") if service == "listenbrainz" else (LASTFM, "Ana_FM")
    short = make_track(db, "Interlude", duration_ms=40_000)
    other = make_track(db, "Roads (Live)", artist="Portishead")
    start = ago(hours=3)
    # a 40 s track three times in a row: every one is within a minute of the next
    for n in range(3):
        play(db, user, short, start + timedelta(seconds=41 * n), played_ms=40_000)
    play(db, user, track, start + timedelta(minutes=10))
    play(db, user, make_track(db, "Tung Tung"), start + timedelta(minutes=20))
    work(dispatched)
    assert len(fake.titles(host)) == 5
    # the service shows another version of one, and a name nobody here knows for another
    fake.renamed = {"Roads": ("Portishead", "Roads (Live)"), "Tung Tung": ("Somebody Else", "Corrected")}
    # and something they played elsewhere, half a minute after their third Interlude began
    elsewhere = int((start + timedelta(minutes=40)).timestamp())
    fake.listens.append(Listen(host, name, elsewhere, "Artist", "Interlude"))
    source = sources.create(db, user, adapter=service, name=service, account_ref=name.lower())
    db.commit()
    assert _import(db, user, source) == {"imported": 1, "merged": 5, "skipped": 0}
    events = list(db.scalars(select(ListeningEvent).order_by(ListeningEvent.started_at)))
    assert len(events) == 6 and [e.origin for e in events] == [None] * 5 + ["migration"]
    assert other.id not in {e.track_id for e in events}
    assert _count(db, ListeningEventSource) == 6
    # each one with its own play
    links = dict(
        db.execute(select(ListeningEventSource.event_id, ListeningEventSource.source_event_id)).all()
    )
    for event in events:
        assert str(int(event.started_at.timestamp())) in links[event.id]
    # reading it all again changes nothing
    again = _import(db, user, source)
    assert (again["imported"], again["merged"]) == (0, 0) and _count(db, ListeningEvent) == 6


def test_imported_plays_are_never_sent_out(
    fake: FakeServices, ana: ScrobbleAccount, fm: ScrobbleAccount, user: User, track: Track, db: Session,
    dispatched: Dispatched, resolved: list[int],
) -> None:  # fmt: skip
    """The other way round: a history from one service doesn't go to the other, nor back where it came from."""
    for n in range(4):
        at = int(ago(hours=2, minutes=10 * n).timestamp())
        fake.listens.append(Listen(LB, "ana", at, "Portishead", "Roads"))
    source = sources.create(db, user, adapter="listenbrainz", name="LB", account_ref="ana")
    db.commit()
    assert _import(db, user, source)["imported"] == 4
    from sonara.services.scrobble import sender

    sender.tick()
    work(dispatched)
    assert items(db) == [] and len(fake.listens) == 4 and fake.submissions(LASTFM) == 0


def test_without_the_queue_names_and_the_exact_second_decide(
    fake: FakeServices,
    ana: ScrobbleAccount,
    user: User,
    db: Session,
    dispatched: Dispatched,
    resolved: list[int],
) -> None:
    """Sent plays are forgotten after 90 days (and by a restore): the repeats are still told apart."""
    short = make_track(db, "Interlude", duration_ms=40_000)
    start = ago(hours=3)
    for n in range(3):
        play(db, user, short, start + timedelta(seconds=41 * n), played_ms=40_000)
    work(dispatched)
    db.execute(delete(ScrobbleItem))
    source = sources.create(db, user, adapter="listenbrainz", name="LB", account_ref="ana")
    db.commit()
    assert _import(db, user, source) == {"imported": 0, "merged": 3, "skipped": 0}


def test_only_this_persons_account_at_this_service_counts(
    fake: FakeServices, ana: ScrobbleAccount, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    from sonara.services.scrobble import returning

    at = ago(hours=1)
    event = play(db, user, track, at)
    work(dispatched)
    event_id = db.scalars(select(ListeningEvent.id).where(ListeningEvent.client_event_id == event)).one()
    second = at.replace(microsecond=0)

    def own(
        adapter: str, account: str | None, starts: list[datetime], owner: uuid.UUID = user.id
    ) -> dict[int, uuid.UUID]:
        source = make_source(db, user, adapter, adapter)
        source.account_ref = account
        db.commit()
        return returning.own_plays(db, user_id=owner, source_id=source.id, starts=starts)

    assert own("listenbrainz", "ANA", [second]) == {0: event_id}
    assert own("listenbrainz", None, [second - timedelta(seconds=1), second]) == {1: event_id}
    assert own("listenbrainz", "ben", [second]) == {}  # someone else's listens
    assert own("lastfm", "ana", [second]) == {}  # it went to ListenBrainz
    assert own("spotify", "ana", [second]) == {}
    assert own("listenbrainz", "ana", [second], uuid.uuid4()) == {}
    assert own("listenbrainz", "ana", [second, second]) == {}  # two plays in one second: not clear
    assert own("listenbrainz", "ana", []) == {}
    # a play at a server of one's own isn't a listen at ListenBrainz
    db.execute(update(ScrobbleAccount).values(base_url="https://maloja.example"))
    db.commit()
    assert own("listenbrainz", "ana", [second]) == {}


def _incoming(track: Track, at: datetime, precision: str = "second") -> dedupe.Listen:
    return dedupe.Listen(at, track.id, track.title, ["Artist"], time_precision=precision)


def test_an_exact_start_settles_which_play_it_is(db: Session, user: User) -> None:
    track = make_track(db, "Interlude", duration_ms=40_000)
    source = make_source(db, user, "Elsewhere", "listenbrainz")
    start = (utcnow() - timedelta(days=2)).replace(microsecond=437_000)
    whole = start.replace(microsecond=0)

    def find(*records: dedupe.Listen) -> list[tuple[int, Any, bool]]:
        found = dedupe.find(db, user_id=user.id, source_id=source.id, records=list(records), tolerance_s=60)
        return [(m.index, m.event_id, m.ambiguous) for m in found]

    (first,) = seed_events(db, user, [Play(start, track)])
    # the same second is it; the one 40 s later isn't a candidate of anything anymore: a new play
    assert find(_incoming(track, whole), _incoming(track, whole + timedelta(seconds=40))) == [
        (0, first, False)
    ]
    # neither is exact: as before, nobody guesses
    late = [_incoming(track, whole + timedelta(seconds=s)) for s in (5, 25)]
    assert [(i, a) for i, _, a in find(*late)] == [(0, True), (1, True)]
    (second,) = seed_events(db, user, [Play(start + timedelta(seconds=41), track)])
    # one exact, the other then has only one candidate left
    assert find(_incoming(track, whole), _incoming(track, whole + timedelta(seconds=44))) == [
        (0, first, False), (1, second, False)]  # fmt: skip
    # a time known to the minute only is never "the same second"
    minute = _incoming(track, whole, "minute")
    assert [(i, a) for i, _, a in find(minute)] == [(0, True)]
    # two incoming plays in the same second: not settled by it
    assert all(a for _, _, a in find(_incoming(track, whole), _incoming(track, whole)))
