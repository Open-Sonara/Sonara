"""Sonara Time Machine (Phase 41) reconstructed listening sessions: gaps, a change of source or device ends a session,
plays known only to the day are never in one, unknown durations (and minute precision, and sources that store end
times) make a session approximate, repeats are kept, recordings that can't play are references, a session crossing
midnight belongs to the day it started in the person's time zone, long sessions are truncated; the routes (newest
first, paged, another person's session is 404) and the file that was played (pinned only with ``quality.use``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, ListeningEvent, Track, User
from sonara.services.timemachine import history, identity, sessions
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import (
    PASSWORD,
    WEST,
    Play,
    make_external,
    make_source,
    make_track,
    make_user,
    seed_events,
    set_prefs,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"
MIN = 60_000


def at(h: int, m: int = 0, day: int = 1) -> datetime:
    return datetime(2021, 3, day, h, m, tzinfo=UTC)


def scope(db: Session, user: User) -> history.HistoryScope:
    return history.scope(db, user, ensure=False)


def test_sessions_split_on_gaps_sources_and_devices(db: Session) -> None:
    user = make_user(db, "ana", tz="UTC")
    a, b = make_track(db, "Alpha"), make_track(db, "Beta")
    spotify = make_source(db, user, "Spotify history", adapter="spotify")
    ids = seed_events(db, user, [
        Play(at(10, 0), a, played_ms=3 * MIN),  # 10:00-10:03
        Play(at(10, 5), b, played_ms=3 * MIN),  # 2 min after: same session
        Play(at(10, 4), a, played_ms=3 * MIN, device_label="Phone"),  # another device: its own session
        Play(at(10, 6), b, played_ms=3 * MIN, source=spotify),  # another source: its own session
        Play(at(10, 39), a, played_ms=3 * MIN),  # 31 min after 10:08: a new session with the default 30-min gap
        Play(date(2021, 3, 1), b, source=spotify),  # known only to the day: never in a session
    ])  # fmt: skip
    found = sessions.list_sessions(db, scope(db, user), date(2021, 3, 1), date(2021, 3, 1))
    assert [(s["id"], s["events"]) for s in found] == [(str(ids[0]), 2), (str(ids[2]), 1), (str(ids[3]), 1),
                                                       (str(ids[4]), 1)]  # fmt: skip
    first = found[0]
    assert first["start"] == at(10, 0).isoformat() and first["end"] == at(10, 8).isoformat()
    assert first["listened_ms"] == 6 * MIN and first["plays"] == 2 and first["recordings"] == 2
    assert first["reconstructed"] is True and first["reason"] == sessions.REASON and first["gap_min"] == 30
    assert first["approximate"] is False and first["truncated"] is False
    assert (
        first["sources"] == [{"key": "native", "name": "Played in Sonara"}] and first["device_label"] is None
    )
    assert found[1]["device_label"] == "Phone"
    assert found[2]["sources"] == [{"key": str(spotify.id), "name": "Spotify history"}]
    # a longer gap joins the later play; a gap out of range is refused
    wider = sessions.list_sessions(db, scope(db, user), date(2021, 3, 1), date(2021, 3, 1), gap_min=45)
    assert (wider[0]["id"], wider[0]["events"]) == (str(ids[0]), 3)
    with pytest.raises(ValidationFailed):
        sessions.list_sessions(db, scope(db, user), date(2021, 3, 1), date(2021, 3, 1), gap_min=2)
    # the preference is the default gap
    set_prefs(db, user, session_gap_min=45)
    assert sessions.list_sessions(db, scope(db, user), date(2021, 3, 1), date(2021, 3, 1))[0]["events"] == 3
    # the day-precision play's id never starts a session
    day_only = db.scalar(select(ListeningEvent.id).where(ListeningEvent.user_id == user.id,
                                                         ListeningEvent.time_precision == "day"))  # fmt: skip
    assert day_only is not None
    with pytest.raises(NotFound):
        sessions.get(db, scope(db, user), day_only)


def test_a_memory_refers_to_a_real_session(db: Session) -> None:
    """BP's session references read this module's sessions (``sessions.get(db, sc, id, gap_min=)``): the day, times,
    counts and the sources by name are kept with the reference and in its share."""
    from sonara.services.timemachine import memories, refs

    user = make_user(db, "ana", tz="UTC")
    a, b = make_track(db, "Alpha"), make_track(db, "Beta")
    ids = seed_events(
        db, user, [Play(at(10, 0), a, played_ms=3 * MIN), Play(at(10, 5), b, played_ms=3 * MIN)]
    )
    memory = memories.create(db, user, {"title": "Morning", "refs": [{"kind": "session", "id": str(ids[0])}]})
    db.commit()
    [ref] = refs.load(db, user, "memory", [memory.id])[memory.id]
    assert ref["kind"] == "session" and ref["status"] == "available"
    data = ref["data"]
    assert (data["day"], data["start"], data["end"]) == (
        "2021-03-01",
        at(10, 0).isoformat(),
        at(10, 8).isoformat(),
    )
    assert (data["plays"], data["listened_ms"], data["approximate"], data["gap_min"]) == (
        2,
        6 * MIN,
        False,
        30,
    )
    assert data["sources"] == ["Played in Sonara"] and data["reconstructed"] is True
    shared = refs.share_out(ref, {"exact_timestamps": False, "durations": False, "source_names": False})
    assert shared is not None and shared["sources"] == ["Played in Sonara"] and shared["plays"] == 2
    # a gap that doesn't start a session there: refused like any session that isn't one
    with pytest.raises(ValidationFailed):
        memories.create(db, user, {"title": "No", "refs": [{"kind": "session", "id": str(ids[1])}]})


def test_unknown_durations_minutes_and_end_times_are_approximate(db: Session) -> None:
    user = make_user(db, "ben", tz="UTC")
    a = make_track(db, "Alpha")
    lastfm = make_source(db, user, "Last.fm", adapter="lastfm")
    web_api = make_source(db, user, "Spotify account", adapter="spotify_api")
    ids = seed_events(db, user, [
        Play(at(9, 0), a, played_ms=None, source=lastfm),  # no duration: ends where it starts
        Play(at(9, 20), a, played_ms=None, source=lastfm),  # 20 min later: same session
        Play(at(9, 55), a, played_ms=None, source=lastfm),  # 35 min later: a new one
        Play(at(12, 0), a, precision="minute", source=lastfm),
        Play(at(15, 0), a, source=web_api),
    ])  # fmt: skip
    found = {
        s["id"]: s for s in sessions.list_sessions(db, scope(db, user), date(2021, 3, 1), date(2021, 3, 1))
    }
    unknown = found[str(ids[0])]
    assert unknown["events"] == 2 and unknown["approximate"] is True
    assert unknown["approximate_reasons"] == ["unknown_durations"] and unknown["unknown_durations"] == 2
    assert unknown["listened_ms"] == 0 and unknown["end"] == at(9, 20).isoformat()
    assert str(ids[2]) in found
    assert found[str(ids[3])]["approximate_reasons"] == ["minute_precision"]
    assert found[str(ids[4])]["approximate_reasons"] == ["end_times"]


def test_items_keep_repeats_and_refer_to_recordings_that_cannot_play(db: Session) -> None:
    user = make_user(db, "cal", tz="UTC")
    keep = make_track(db, "Keep", artist="Kay", album="Kept")
    gone = make_track(db, "Gone", artist="Gee")
    lost = make_track(db, "Lost", artist="Ell")
    ext = make_external(db, "Never Imported", ["Ex"], album="Outside")
    ids = seed_events(db, user, [
        Play(at(20, 0), keep), Play(at(20, 3), gone), Play(at(20, 6), keep), Play(at(20, 9), lost),
        Play(at(20, 12), external=ext, title="Never Imported", artist="Ex"),
        Play(at(20, 15), title="Only A Name", artist="Somebody"), Play(at(20, 18), keep),
    ])  # fmt: skip
    db.execute(update(Track).where(Track.id == gone.id).values(deleted_at=utcnow()))
    db.execute(update(Track).where(Track.id == lost.id).values(available=False))
    db.commit()
    one = sessions.get(db, scope(db, user), ids[0])
    assert one["events"] == 7 and one["plays"] == 7 and one["recordings"] == 5
    found = one["items"]
    assert [i["key"] for i in found] == [f"t:{keep.id}", f"t:{gone.id}", f"t:{keep.id}", f"t:{lost.id}",
                                         f"x:{ext.id}", found[5]["key"], f"t:{keep.id}"]  # fmt: skip
    assert found[5]["key"].startswith("s:")
    assert [i["kind"] for i in found] == ["memory", "reference", "memory", "reference", "reference", "reference",
                                          "memory"]  # fmt: skip
    assert [i["reference"]["reason"] for i in found if i["reference"]] == ["deleted", "file_missing", "not_imported",
                                                                         "not_imported"]  # fmt: skip
    assert found[4]["reference"]["title"] == "Never Imported" and found[4]["reference"]["album"] == "Outside"
    assert found[5]["reference"]["title"] == "Only A Name"
    assert found[0]["playable"] and found[0]["substitution"]["mode"] == "equivalent"
    assert found[0]["evidence"]["event_id"] == str(ids[0]) and found[0]["played_at"] == at(20, 0).isoformat()
    assert [i["position"] for i in found] == list(range(7)) and one["skipped"] == 0
    # skipping unavailable recordings drops the references but keeps the repeats
    set_prefs(db, user, substitution={"mode": "exact", "unavailable": "skip"})
    skipped = sessions.get(db, scope(db, user), ids[0])
    assert [i["key"] for i in skipped["items"]] == [f"t:{keep.id}"] * 3 and skipped["skipped"] == 4
    # a play inside the session isn't a session; nor is another person's
    with pytest.raises(NotFound):
        sessions.get(db, scope(db, user), ids[1])
    other = make_user(db, "dee", tz="UTC")
    with pytest.raises(NotFound):
        sessions.get(db, scope(db, other), ids[0])
    with pytest.raises(NotFound):
        sessions.get(db, scope(db, user), uuid.uuid4())


def test_a_session_crossing_midnight_belongs_to_the_day_it_started(db: Session) -> None:
    user = make_user(db, "eve", tz=WEST)
    a = make_track(db, "Alpha")
    west = ZoneInfo(WEST)
    # 23:50 on 1 March in Los Angeles is 07:50 UTC on 2 March: the person's day decides
    starts = [datetime(2021, 3, 1, 23, 50, tzinfo=west) + timedelta(minutes=10 * n) for n in range(4)]
    ids = seed_events(db, user, [Play(s, a, played_ms=4 * MIN) for s in starts]
                      + [Play(datetime(2021, 3, 2, 9, 0, tzinfo=west), a)])  # fmt: skip
    first = sessions.list_sessions(db, scope(db, user), date(2021, 3, 1), date(2021, 3, 1))
    assert [(s["id"], s["day"], s["events"]) for s in first] == [(str(ids[0]), "2021-03-01", 4)]
    assert first[0]["end"] == (starts[-1] + timedelta(minutes=4)).astimezone(UTC).isoformat()
    second = sessions.list_sessions(db, scope(db, user), date(2021, 3, 2), date(2021, 3, 2))
    assert [(s["id"], s["day"]) for s in second] == [(str(ids[4]), "2021-03-02")]
    assert sessions.get(db, scope(db, user), ids[0])["events"] == 4


def test_long_sessions_are_truncated_the_same_way_listed_or_read(db: Session) -> None:
    user = make_user(db, "fay", tz="UTC")
    a = make_track(db, "Alpha")
    start = at(0, 0)
    ids = seed_events(db, user, [Play(start + timedelta(minutes=20 * n), a, played_ms=3 * MIN)
                                 for n in range(3 * 50)])  # fmt: skip
    listed = sessions.list_sessions(db, scope(db, user), date(2021, 3, 1), date(2021, 3, 1))
    assert len(listed) == 1 and listed[0]["truncated"] is True
    assert listed[0]["events"] == 48 * 3  # the plays within 48 hours of the start
    one = sessions.get(db, scope(db, user), ids[0])
    assert {k: v for k, v in one.items() if k in listed[0]} == listed[0] and len(one["items"]) == 48 * 3
    # the plays after those 48 hours don't start a session of their own on the later days
    assert sessions.list_sessions(db, scope(db, user), date(2021, 3, 2), date(2021, 3, 3)) == []


@pytest.fixture
def people(client: TestClient, db: Session, music_dir: Any) -> dict[str, Any]:
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    assert admin.put(f"{API}/me/preferences", json={"timezone": "UTC"}).status_code == 200
    r = admin.post(f"{API}/library/roots", json={"name": "Music", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    make_user(db, "other", tz="UTC")
    other = login(TestClient(client.app, base_url="http://testserver"), "other", PASSWORD)
    return {"admin": admin, "owner": owner, "other": other, "root_id": uuid.UUID(r.json()["id"])}


def test_session_routes_are_newest_first_paged_and_private(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    a = make_track(db, "Alpha")
    today = utcnow().date()
    days = [today - timedelta(days=n) for n in (1, 2, 3)]
    ids = seed_events(db, owner, [Play(datetime.combine(d, datetime.min.time(), tzinfo=UTC) + timedelta(hours=12), a)
                                  for d in days]
                      + [Play(datetime.combine(today - timedelta(days=200), datetime.min.time(), tzinfo=UTC)
                              + timedelta(hours=12), a)])  # fmt: skip
    page = admin.get(f"{TM}/sessions", params={"limit": 2})
    assert page.status_code == 200, page.text
    body = page.json()
    assert [s["id"] for s in body["items"]] == [str(ids[0]), str(ids[1])] and body["next_cursor"]
    assert body["to"] == today.isoformat() and body["from"] == (today - timedelta(days=29)).isoformat()
    assert body["gap_min"] == 30
    rest = admin.get(f"{TM}/sessions", params={"limit": 2, "cursor": body["next_cursor"]}).json()
    assert [s["id"] for s in rest["items"]] == [str(ids[2])] and rest["next_cursor"] is None
    old = (today - timedelta(days=200)).isoformat()
    assert [
        s["id"] for s in admin.get(f"{TM}/sessions", params={"from": old, "to": old}).json()["items"]
    ] == [str(ids[3])]
    assert (
        admin.get(f"{TM}/sessions", params={"from": (today - timedelta(days=100)).isoformat()}).status_code
        == 422
    )
    assert admin.get(f"{TM}/sessions", params={"from": today.isoformat(),
                                               "to": days[0].isoformat()}).status_code == 422  # fmt: skip
    assert admin.get(f"{TM}/sessions", params={"gap": 1}).status_code == 422
    one = admin.get(f"{TM}/sessions/{ids[0]}")
    assert one.status_code == 200, one.text
    assert one.json()["items"][0]["key"] == f"t:{a.id}" and one.json()["reconstructed"] is True
    # another person's session is not found
    assert people["other"].get(f"{TM}/sessions/{ids[0]}").status_code == 404
    assert people["other"].get(f"{TM}/sessions").json()["items"] == []


def test_the_played_file_is_pinned_only_with_quality_use(people: dict[str, Any], db: Session) -> None:
    owner: User = people["owner"]
    track = make_track(db, "Pinned")
    files = []
    for n in range(2):
        audio = AudioFile(track_id=track.id, library_root_id=people["root_id"], relative_path=f"pinned-{n}.flac",
                          size_bytes=8_000_000, mtime=utcnow(), codec="flac", container="flac", bitrate_kbps=900,
                          sample_rate_hz=44100, duration_ms=200_000, lossless=True, status="present")  # fmt: skip
        db.add(audio)
        db.flush()
        files.append(audio)
    track.primary_audio_file_id = files[1].id
    db.commit()
    ids = seed_events(db, owner, [Play(at(8, 0), track), Play(at(8, 4), track), Play(at(8, 8), track)])
    db.execute(update(ListeningEvent).where(ListeningEvent.id == ids[0])
               .values(delivered={"audio_file_id": str(files[0].id), "codec": "flac"}))  # fmt: skip
    db.execute(update(ListeningEvent).where(ListeningEvent.id == ids[1])
               .values(delivered={"audio_file_id": str(uuid.uuid4()), "codec": "flac"}))  # fmt: skip
    db.commit()
    body = people["admin"].get(f"{TM}/sessions/{ids[0]}").json()
    played = [i["evidence"].get("file") for i in body["items"]]
    assert played[0] == {"audio_file_id": str(files[0].id), "available": True, "note": identity.PLAYED_FILE,
                         "stream_url": f"/api/v1/audio-files/{files[0].id}/stream"}  # fmt: skip
    assert played[1] is not None and played[1]["available"] is False and played[1]["stream_url"] is None
    assert played[2] is None  # not recorded: the stream route picks the file
    # without quality.use the file is named but not pinned
    kid = make_user(db, "kid", role="restricted")
    kid_ids = seed_events(db, kid, [Play(at(8, 0), track)])
    db.execute(update(ListeningEvent).where(ListeningEvent.id == kid_ids[0])
               .values(delivered={"audio_file_id": str(files[0].id)}))  # fmt: skip
    db.commit()
    mine = identity.played_files(db, kid, kid_ids)
    assert mine[kid_ids[0]].available and mine[kid_ids[0]].stream_url is None
    assert mine[kid_ids[0]].out()["note"] == identity.REASONS["exact"]
    # another person's events are never read
    assert identity.played_files(db, kid, ids) == {}
