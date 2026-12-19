"""Phase 43, IP: when two things of the library become one, everything of this phase that names them follows: definitions,
files and jobs that aren't made yet, plays that are only left as sums, what waits to be sent to a service, what was
announced once, where plays were started from, and what keeps deleted plays away. Saved filters and dashboards have their
own tests (``test_insights_signals.py``, ``test_insights_dashboards.py``)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    ExternalRecording,
    InsightsExport,
    InsightsJob,
    InsightsLedgerEntry,
    InsightsReportRun,
    ListeningEvent,
    ScrobbleItem,
    TimeMachineMonth,
    Track,
    User,
)
from sonara.services import privacy as data_privacy
from sonara.services.insights import ledger, privacy
from sonara.services.insights.selection import Selection
from sonara.services.library import duplicates
from sonara.services.metadata import editor
from sonara.services.timemachine import sealing
from tests import insights_held_helpers as held
from tests import insights_helpers as h
from tests.insights_helpers import Listen
from tests.integration.test_history_comes_back import _starts
from tests.integration.test_migrate_history import feed, history_plan, lib, listen, run, source
from tests.timemachine_helpers import rebuild_now

__all__ = ["feed", "lib"]

pytestmark = pytest.mark.integration


@pytest.fixture
def pair(db: Session) -> dict[str, Any]:
    ana = h.make_user(db, "ana")
    old, new = h.song(db, "Alpha", artist="One"), h.song(db, "Alpha (copy)", artist="One more")
    db.commit()
    return {"ana": ana, "old": old, "new": new}


def test_what_still_asks_about_the_old_one(db: Session, pair: dict[str, Any]) -> None:
    ana, old, new = pair["ana"], pair["old"].id, pair["new"].id
    asks = {"query": {"filters": {"field": "track", "op": "in", "value": [str(old), str(new)]}}}
    export = InsightsExport(user_id=ana.id, kind="query", format="csv", status="expired", params=asks)
    waits = InsightsJob(user_id=ana.id, kind="query", status="waiting", params=asks)
    done = InsightsJob(user_id=ana.id, kind="query", status="completed", params=asks)
    frozen = InsightsReportRun(user_id=ana.id, title="May", status="ready", calculation_version=1, data=asks)
    db.add_all([export, waits, done, frozen])
    held.made_from_plays(db, ana, h.make_user(db, "ben"), pair["old"], utcnow() - timedelta(days=2))
    assert ledger.once(db, ana.id, "song", f"t:{old}") and ledger.once(db, ana.id, "song", f"t:{new}")
    assert ledger.once(db, ana.id, "artist", f"t:{old}", "2026")
    db.commit()

    duplicates.merge_track_into(db, old, new)
    db.commit()
    db.expire_all()
    for row in (export, waits):
        assert row.params["query"]["filters"]["value"] == [str(new)]
    assert done.params == asks and frozen.data == asks  # they say what was asked then
    assert db.scalars(select(ScrobbleItem.track_id)).all() == [new]
    subjects = db.execute(select(InsightsLedgerEntry.kind, InsightsLedgerEntry.subject_key)
                          .where(InsightsLedgerEntry.kind.in_(("song", "artist")))).all()  # fmt: skip
    assert sorted(map(tuple, subjects)) == [("artist", f"t:{new}"), ("song", f"t:{new}")]


def test_plays_that_are_only_left_as_sums(db: Session, pair: dict[str, Any]) -> None:
    """Ana played the old one twice and the new one once in March 2025, Ben the old one once; all of it is summarized."""
    ana, ben, old, new = pair["ana"], h.make_user(db, "ben"), pair["old"], pair["new"]
    march = datetime(2025, 3, 3, 12, tzinfo=UTC)
    h.listen(db, ana, Listen(old, march), Listen(old, march + timedelta(days=1)), Listen(new, march))
    h.listen(db, ben, Listen(old, march))
    for user in (ana, ben):
        rebuild_now(db, user, now=utcnow())
        data_privacy.rebuild_track_statistics(db, user.id, [old.id, new.id])
        db.commit()
        assert sealing.seal(db, user, date(2025, 3, 1)).status == "sealed"
        db.commit()
    assert db.scalar(select(ListeningEvent.id)) is None

    duplicates.merge_track_into(db, old.id, new.id)
    db.commit()
    rows = db.execute(
        select(TimeMachineMonth.user_id, TimeMachineMonth.recording_key, TimeMachineMonth.plays)
    ).all()
    assert sorted(map(tuple, rows)) == sorted([(ana.id, f"t:{new.id}", 3), (ben.id, f"t:{new.id}", 1)])
    stats = {
        s.user_id: s.play_count
        for s in db.scalars(select(privacy.UserTrackStatistics).execution_options(populate_existing=True))
    }
    assert stats == {ana.id: 3, ben.id: 1}


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_where_plays_were_started_from(db: Session, pair: dict[str, Any], kind: str) -> None:
    ana, old, new = pair["ana"], pair["old"], pair["new"]
    if kind == "artist":
        ids = [
            db.scalars(select(editor.Artist.id).where(editor.Artist.name == n)).one()
            for n in ("One", "One more")
        ]
    else:
        owner = db.scalars(select(editor.Artist.id).limit(1)).one()
        albums = [editor.Album(title=t, title_normalized=t.lower(), album_artist_id=owner) for t in ("Debut", "Debut (2)")]  # fmt: skip
        db.add_all(albums)
        db.flush()
        ids = [a.id for a in albums]
        for track, album in zip((old, new), ids, strict=True):
            track.album_id = album
    other = uuid.uuid4()  # a playlist that happens to be something else
    for track, context_type, context in ((old, kind, ids[0]), (old, "playlist", other), (new, kind, ids[1])):
        (played,) = h.listen(db, ana, Listen(track, utcnow() - timedelta(days=1)))
        db.execute(
            update(ListeningEvent)
            .where(ListeningEvent.id == played)
            .values(context_type=context_type, context_id=context)
        )
    db.commit()
    admin = h.make_user(db, "admin")
    if kind == "artist":
        editor.merge_artists(db, admin, db.get_one(editor.Artist, ids[1]), [ids[0]])
    else:
        editor.merge_albums(db, admin, db.get_one(editor.Album, ids[1]), [ids[0]])
    db.commit()
    found = db.execute(select(ListeningEvent.context_type, ListeningEvent.context_id)).all()
    assert sorted(map(str, found)) == sorted(map(str, [(kind, ids[1]), ("playlist", other), (kind, ids[1])]))


# --- deleted plays that a service sends again -------------------------------------------------------------------------------

AT = datetime(2025, 5, 3, 20, 0, tzinfo=UTC)


def _synced(db: Session, lib: dict[str, Any], feed: dict[str, Any]) -> tuple[User, Any]:
    """Roads and Waterloo came from a service; the play of Roads was deleted."""
    user: User = lib["user"]
    feed["ana"] = [listen("Roads", AT), listen("Waterloo", AT + timedelta(minutes=10))]
    plan = history_plan(db, user, source(db, user, "history_feed", "ana"))
    run(db, user, plan)
    return user, plan


def test_a_deleted_play_stays_away_after_its_track_was_merged(
    db: Session, lib: dict[str, Any], feed: dict[str, Any]
) -> None:
    user, plan = _synced(db, lib, feed)
    roads = lib["tracks"]["Roads"]
    assert privacy.delete(db, user, Selection(tracks=(roads,))).events == 1
    db.commit()
    keep = h.song(db, "Roads", artist="Somebody")
    duplicates.merge_track_into(db, roads, keep.id)
    db.commit()
    another = listen("Roads", AT + timedelta(days=2))  # nobody deleted this one
    feed["ana"] = [*feed["ana"], another]
    run(db, user, plan, kind="sync")
    assert _starts(db, user.id) == [AT + timedelta(minutes=10), another.started_at]
    assert (
        db.scalars(select(ListeningEvent.track_id).order_by(ListeningEvent.started_at.desc())).first()
        == keep.id
    )


def test_a_deleted_play_stays_away_after_the_library_got_its_song(
    db: Session, lib: dict[str, Any], feed: dict[str, Any]
) -> None:
    """The song wasn't in the library when its play was deleted; by the next sync it is."""
    user = lib["user"]
    feed["ana"] = [listen("Unheard of", AT), listen("Waterloo", AT + timedelta(minutes=10))]
    plan = history_plan(db, user, source(db, user, "history_feed", "ana"))
    run(db, user, plan)
    event = db.scalars(select(ListeningEvent).where(ListeningEvent.track_id.is_(None))).one()
    assert event.external_recording_id is not None
    reference = event.external_recording_id
    assert privacy.delete(db, user, Selection(recordings=(f"x:{reference}",))).events == 1
    arrived: Track = h.song(db, "Unheard of", artist="Somebody")
    db.execute(
        update(ExternalRecording).where(ExternalRecording.id == reference).values(local_track_id=arrived.id)
    )
    db.commit()
    run(db, user, plan, kind="sync")
    assert _starts(db, user.id) == [AT + timedelta(minutes=10)]
