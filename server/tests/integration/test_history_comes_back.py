"""Phase 43, IP: deleted plays stay deleted. One test for every way they could come back: a song that is playing, a phone
that was offline, a service that is kept in sync (also one that has the same play under another name), counting again, what
waits to be sent, and a restored backup, whole or in part. And none of them keeps out more than was chosen."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ListeningEvent, ScrobbleAccount, ScrobbleItem, User, UserTrackStatistics
from sonara.services import playback
from sonara.services import privacy as data_privacy
from sonara.services.insights import privacy
from sonara.services.insights.selection import Selection
from sonara.services.timemachine import aggregates, sealing
from sonara.services.vault import deletions
from tests import insights_helpers as h
from tests.helpers import ApiClient
from tests.insights_helpers import Listen
from tests.integration.play_helpers import API, SONG, Clock, event_of, send, song_of, stats_of
from tests.integration.test_migrate_history import (
    events_of,
    feed,
    history_plan,
    lib,
    listen,
    native,
    run,
    source,
)

__all__ = ["feed", "lib"]

pytestmark = pytest.mark.integration
HISTORY = f"{API}/me/history"


def _delete(api: ApiClient, **chosen: Any) -> dict[str, Any]:
    """As the website does it: look, then confirm what was shown."""
    seen = api.get(f"{HISTORY}/preview", params=chosen)
    assert seen.status_code == 200, seen.text
    done = api.delete(HISTORY, params={**chosen, "confirm": seen.json()["events"]})
    assert done.status_code == 200, done.text
    assert {**done.json(), "preview": True} == seen.json()
    answer: dict[str, Any] = done.json()
    return answer


def _starts(db: Session, user_id: uuid.UUID) -> list[datetime]:
    db.expire_all()
    return [e.started_at for e in events_of(db, user_id)]


# --- reports that arrive later --------------------------------------------------------------------------------------------


def test_a_song_that_is_playing(api: ApiClient, db: Session, clock: Clock) -> None:
    gone, other = song_of(db, "Gone"), song_of(db, "Other")
    began = clock.now - timedelta(minutes=2)
    send(api, gone, "a", began, 90_000)
    send(api, other, "b", began - timedelta(minutes=10), SONG)
    assert _delete(api, tracks=gone)["events"] == 1
    later = send(api, gone, "a", began, 120_000, final=True)
    assert later["recorded"] is False and later["reason"] == "deleted" and stats_of(db, gone) == (0, 0, 0, 0)
    assert send(api, other, "b", began - timedelta(minutes=10), SONG, final=True)["recorded"] is True
    clock.forward(60_000)
    assert send(api, gone, "c", clock.now, 0)["recorded"] is True  # what starts afterwards counts again


def test_a_phone_that_was_offline(api: ApiClient, db: Session, clock: Clock) -> None:
    """It sends its plays after its history was deleted: those of the chosen app and day stay out, others come."""
    song = song_of(db)
    noon = (clock.now - timedelta(days=3)).replace(hour=12, minute=0, second=0, microsecond=0)
    send(api, song, "there", noon, SONG, final=True, client="mobile")
    gone = _delete(api, clients="mobile", first_day=noon.date().isoformat(), last_day=noon.date().isoformat())
    assert gone["events"] == 1
    for cid, at, client, kept in (
        ("same app and day", noon + timedelta(hours=1), "mobile", False),
        ("another app", noon + timedelta(hours=2), "web", True),
        ("the day after", noon + timedelta(days=1), "mobile", True),
    ):
        assert send(api, song, cid, at, SONG, final=True, client=client)["recorded"] is kept, cid
    assert stats_of(db, song)[0] == 2


# --- services that are kept in sync ---------------------------------------------------------------------------------------


def test_a_service_that_sends_its_history_again(
    db: Session, lib: dict[str, Any], feed: dict[str, Any]
) -> None:
    user, at = lib["user"], datetime(2025, 5, 3, 20, 0, tzinfo=UTC)
    roads, waterloo = listen("Roads", at), listen("Waterloo", at + timedelta(minutes=10))
    feed["ana"] = [roads, waterloo]
    plan = history_plan(db, user, source(db, user, "history_feed", "ana"))
    run(db, user, plan)
    assert privacy.delete(db, user, Selection(tracks=(lib["tracks"]["Roads"],))).events == 1
    db.commit()
    new = listen("Roads", utcnow().replace(microsecond=0) + timedelta(seconds=1))  # after the deletion
    feed["ana"] = [roads, waterloo, new]
    run(db, user, plan, kind="sync")
    assert _starts(db, user.id) == [waterloo.started_at, new.started_at]


def test_a_service_that_has_the_same_play(db: Session, lib: dict[str, Any], feed: dict[str, Any]) -> None:
    """Plays of one app were deleted. A service that got them too doesn't say what they were played on; they are the same
    plays all the same. Another play of the song on the same evening is none of them."""
    user, at = lib["user"], datetime(2025, 5, 3, 20, 0, tzinfo=UTC)
    roads = lib["tracks"]["Roads"]
    native(db, user.id, roads, at)
    db.commit()
    event = db.scalars(select(ListeningEvent)).one()
    event.client = "desktop"
    db.commit()
    assert privacy.delete(db, user, Selection(clients=("desktop",))).events == 1
    db.commit()
    again = listen("Roads", at + timedelta(hours=1))
    feed["ana"] = [listen("Roads", at + timedelta(seconds=1)), again, listen("Waterloo", at)]
    plan = history_plan(db, user, source(db, user, "history_feed", "ana"))
    run(db, user, plan, kind="sync")
    assert _starts(db, user.id) == [
        at,
        again.started_at,
    ]  # Waterloo at the same time, and Roads an hour later


# --- counting again ----------------------------------------------------------------------------------------------------------


def _world(db: Session) -> tuple[User, dict[str, Any]]:
    """Ana's plays at noon of three days in April and two in May 2025: "Alpha" every day, "Beta" on the first of each
    month, an hour later."""
    ana = h.make_user(db, "ana")
    songs = {t: h.song(db, t, artist=f"{t} artist", duration_ms=200_000) for t in ("Alpha", "Beta")}
    plays = [Listen(songs["Alpha"], datetime(2025, m, d, 12, tzinfo=UTC), 190_000)
             for m, d in ((4, 1), (4, 2), (4, 3), (5, 1), (5, 2))]  # fmt: skip
    plays += [Listen(songs["Beta"], datetime(2025, m, 1, 13, tzinfo=UTC), 190_000) for m in (4, 5)]
    h.listen(db, ana, *plays)
    data_privacy.rebuild_track_statistics(db, ana.id)
    db.commit()
    h.rebuild_now(db, ana)
    return ana, songs


def _counts(db: Session, user: User) -> dict[str, int]:
    """Plays per song as the statistics and the rollups have them: both say the same."""
    from sonara.models import TimeMachineMonth, Track

    db.expire_all()
    titles = {t.id: t.title for t in db.scalars(select(Track))}
    rows = db.scalars(select(UserTrackStatistics).where(UserTrackStatistics.user_id == user.id))
    listed = {titles[r.track_id]: r.play_count for r in rows if r.play_count}
    summed: dict[str, int] = {}
    for row in db.scalars(select(TimeMachineMonth).where(TimeMachineMonth.user_id == user.id)):
        assert row.track_id is not None
        summed[titles[row.track_id]] = summed.get(titles[row.track_id], 0) + row.plays
    assert {k: v for k, v in summed.items() if v} == listed
    return listed


def test_counting_again(db: Session) -> None:
    ana, songs = _world(db)
    assert _counts(db, ana) == {"Alpha": 5, "Beta": 2}
    privacy.delete(db, ana, Selection(tracks=(songs["Beta"].id,)))
    db.commit()
    h.rebuild_now(db, ana)
    assert _counts(db, ana) == {"Alpha": 5}
    h.forget_rollups(db, ana)  # from the beginning, and the statistics too
    playback.recount(db, [ana.id])
    db.commit()
    h.rebuild_now(db, ana)
    assert _counts(db, ana) == {"Alpha": 5}


def test_what_waits_to_be_sent(db: Session) -> None:
    ana, songs = _world(db)
    account = ScrobbleAccount(
        user_id=ana.id, service="listenbrainz", external_user="ana", credentials_encrypted=b"x"
    )
    db.add(account)
    db.flush()
    for song in songs.values():
        db.add(ScrobbleItem(account_id=account.id, kind="play", event_id=f"w-{song.title}", track_id=song.id,
                            started_at=datetime(2025, 5, 1, 12, tzinfo=UTC), payload={"title": song.title},
                            expires_at=utcnow() + timedelta(days=1)))  # fmt: skip
    db.commit()
    privacy.delete(db, ana, Selection(tracks=(songs["Beta"].id,)))
    db.commit()
    assert [item.payload["title"] for item in db.scalars(select(ScrobbleItem))] == ["Alpha"]


# --- backups -----------------------------------------------------------------------------------------------------------------


def _backup(db: Session, user: User) -> list[dict[str, Any]]:
    table = ListeningEvent.__table__
    return [dict(r) for r in db.execute(select(table).where(table.c.user_id == user.id)).mappings()]


def _restore(db: Session, user: User, rows: list[dict[str, Any]]) -> None:
    """The person's plays are the backup's again, and nothing is counted."""
    table = ListeningEvent.__table__
    db.execute(table.delete().where(table.c.user_id == user.id))
    db.execute(insert(table), rows)
    aggregates.forget(db, user.id)
    data_privacy.rebuild_track_statistics(db, user.id)
    db.commit()


@pytest.mark.parametrize("chosen", ["song", "days", "song and day"])
def test_a_restored_backup(db: Session, chosen: str) -> None:
    ana, songs = _world(db)
    wanted, left = {
        "song": (Selection(tracks=(songs["Beta"].id,)), {"Alpha": 5}),
        "days": (Selection(first_day=date(2025, 4, 2), last_day=date(2025, 5, 1)), {"Alpha": 2, "Beta": 1}),
        "song and day": (Selection(tracks=(songs["Alpha"].id,), first_day=date(2025, 5, 2)), {"Alpha": 4, "Beta": 2}),
    }[chosen]  # fmt: skip
    started, rows = utcnow(), _backup(db, ana)
    privacy.delete(db, ana, wanted)
    db.commit()
    h.rebuild_now(db, ana)
    assert _counts(db, ana) == left
    _restore(db, ana, rows)
    h.rebuild_now(db, ana)
    assert _counts(db, ana) == {"Alpha": 5, "Beta": 2}
    for _ in range(2):  # (the second time there is nothing left to do)
        deletions.reapply(db, since=started)
        db.commit()
        h.rebuild_now(db, ana)
        assert _counts(db, ana) == left


def test_what_was_played_after_the_deletion_survives_the_restore(db: Session) -> None:
    """The same song on a chosen day, put there after the deletion (an import, a late report): nobody deleted that."""
    ana, songs = _world(db)
    started = utcnow()
    privacy.delete(db, ana, Selection(tracks=(songs["Beta"].id,)))
    db.commit()
    h.listen(db, ana, Listen(songs["Beta"], datetime(2025, 4, 2, 13, tzinfo=UTC), 190_000))
    rows = _backup(db, ana)
    _restore(db, ana, rows)
    deletions.reapply(db, since=started)
    db.commit()
    h.rebuild_now(db, ana)
    assert _counts(db, ana) == {"Alpha": 5, "Beta": 1}


def test_a_restored_backup_whose_old_plays_were_summarized(db: Session) -> None:
    """April was summarized and "Beta" deleted. A backup from before has April's single plays: "Beta" goes from them."""
    ana, songs = _world(db)
    started, rows = utcnow(), _backup(db, ana)
    assert sealing.seal(db, ana, date(2025, 4, 1)).status == "sealed"
    db.commit()
    assert privacy.delete(db, ana, Selection(tracks=(songs["Beta"].id,))).summarized == 1
    db.commit()
    h.rebuild_now(db, ana)
    assert _counts(db, ana) == {"Alpha": 5}
    _restore(db, ana, rows)
    deletions.reapply(db, since=started)
    db.commit()
    h.rebuild_now(db, ana)
    assert _counts(db, ana) == {"Alpha": 5}


def test_single_things_restored_leave_what_is_there(db: Session) -> None:
    """Somebody restored one playlist from a backup: the deletion is applied again to the database there is, where it is
    done already. Nothing else goes, also not from summarized months."""
    ana, songs = _world(db)
    started = utcnow()
    sealing.seal(db, ana, date(2025, 4, 1))
    db.commit()
    privacy.delete(db, ana, Selection(first_day=date(2025, 4, 2), last_day=date(2025, 4, 2)))
    db.commit()
    h.rebuild_now(db, ana)
    assert _counts(db, ana) == {"Alpha": 4, "Beta": 2}
    later = datetime(2025, 5, 3, 12, tzinfo=UTC)
    h.listen(db, ana, Listen(songs["Alpha"], later, 190_000))
    aggregates.invalidate_at(db, ana.id, [later])
    data_privacy.rebuild_track_statistics(db, ana.id)
    db.commit()
    deletions.reapply(db, since=started, replaced=False)
    db.commit()
    h.rebuild_now(db, ana)
    assert _counts(db, ana) == {"Alpha": 5, "Beta": 2}


# --- the routes --------------------------------------------------------------------------------------------------------------


def test_a_selection_needs_the_number_that_was_shown(api: ApiClient, db: Session, clock: Clock) -> None:
    song = song_of(db)
    for n in (1, 2):
        send(api, song, f"p{n}", clock.now - timedelta(hours=n), SONG, final=True)
    refused = api.delete(HISTORY, params={"tracks": song})
    assert refused.status_code == 422 and "confirm" in refused.json()["error"]["details"]["fields"]
    changed = api.delete(HISTORY, params={"tracks": song, "confirm": 1})
    assert changed.status_code == 409
    assert changed.json()["error"]["details"] == {"reason": "changed", "events": 2}
    assert len(db.scalars(select(ListeningEvent.id)).all()) == 2  # nothing went
    seen = api.get(f"{HISTORY}/preview", params={"tracks": song}).json()
    assert (seen["preview"], seen["events"], seen["plays"], seen["recordings"]) == (True, 2, 2, 1)
    assert seen["listened_ms"] == 2 * SONG and seen["summarized"] == 0
    assert "No recovery point" in seen["backups"] and "can't be taken back" in seen["downloaded_files"]


@pytest.mark.parametrize("wrong", [{"track": "x"}, {"tracks": "x"}, {"clients": ""}, {"sinse": "2025-01-01"}])
def test_a_misspelled_choice_deletes_nothing(api: ApiClient, db: Session, clock: Clock, wrong: dict[str, str]) -> None:  # fmt: skip
    """An unknown parameter that was ignored would leave "everything"."""
    send(api, song_of(db), "p", clock.now - timedelta(hours=1), SONG, final=True)
    for answer in (api.delete(HISTORY, params=wrong), api.get(f"{HISTORY}/preview", params=wrong)):
        assert answer.status_code == 422, answer.text
    assert event_of(db, "p").counted


def test_the_forms_there_were(api: ApiClient, db: Session, clock: Clock) -> None:
    song = song_of(db)
    for n in (1, 30):
        send(api, song, f"p{n}", clock.now - timedelta(hours=n), SONG, final=True)
    since = (clock.now - timedelta(hours=2)).isoformat()
    answer = api.delete(HISTORY, params={"since": since})
    assert (answer.status_code, answer.content) == (204, b"")
    assert len(db.scalars(select(ListeningEvent.id)).all()) == 1
    assert api.delete(HISTORY).status_code == 204
    assert db.scalars(select(ListeningEvent.id)).all() == []
    assert api.get(f"{HISTORY}/preview").json()["events"] == 0
