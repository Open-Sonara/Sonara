"""Sonara Time Machine (Phase 41) On This Day: exact-date plays per earlier year (newest first, grouped by recording
with counts), nearby plays labeled apart, years without anything left out, exclusions, leap days (29 February maps
to 28 February; on 28 February of a year without a 29th the earlier leap days are nearby), the person's local day,
favorites with known dates, playlists created or changed that day, first albums and artists (a fake of
``milestones.list_milestones`` until Milestones is there), sessions, the overview block, saving as a stable
soundtrack and playlist, and the share subjects ``on_this_day`` and ``mix_snapshot``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import (
    Favorite,
    Playlist,
    PlaylistEntry,
    TimeMachineExclusion,
    TimeMachineMixSnapshot,
    User,
    VaultRevision,
)
from sonara.services import playlists
from sonara.services.timemachine import history, milestones, mixes, on_this_day, overview, shares
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import (
    PASSWORD,
    WEST,
    Play,
    make_album,
    make_artist,
    make_track,
    make_user,
    rebuild_now,
    seed_events,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


def noon(day: date, tz: str = "UTC", hour: int = 12) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo(tz))


def collect(db: Session, user: User, day: date, window: int | None = None) -> dict[str, Any]:
    return on_this_day.collect(db, user, history.scope(db, user, ensure=False), day, window=window)


def titles(group: dict[str, Any]) -> list[str]:
    return [(i["track"] or i["reference"])["title"] for i in group["items"]]


def test_years_group_exact_and_nearby_plays_and_leave_empty_years_out(db: Session) -> None:
    user = make_user(db, "ana", tz="UTC")
    a, b, c, d = (make_track(db, t) for t in ("Alpha", "Beta", "Gamma", "Delta"))
    seed_events(db, user, [
        Play(noon(date(2021, 1, 1)), d),  # the first known listen
        Play(noon(date(2021, 6, 15)), a),
        Play(noon(date(2022, 6, 20)), d),  # five days off: outside a window of 3
        *(Play(datetime(2023, 6, 15, 8, 4 * n, tzinfo=UTC), a) for n in range(3)),
        Play(datetime(2023, 6, 15, 8, 12, tzinfo=UTC), b, played_ms=None, source="imported"),
        Play(noon(date(2023, 6, 17)), c),
    ])  # fmt: skip
    rebuild_now(db, user)
    found = collect(db, user, date(2024, 6, 15), window=3)
    assert found["day"] == "2024-06-15" and found["window"] == 3 and found["first_known"] == "2021-01-01"
    assert [(y["year"], y["years_ago"], y["date"]) for y in found["years"]] == [(2023, 1, "2023-06-15"),
                                                                                (2021, 3, "2021-06-15")]  # fmt: skip
    then = found["years"][0]
    assert titles(then["exact"]) == ["Alpha", "Beta"]
    assert (then["exact"]["plays"], then["exact"]["recordings"], then["exact"]["unknown_durations"]) == (
        4,
        2,
        1,
    )
    assert then["exact"]["items"][0]["evidence"]["plays"] == 3 and then["exact"]["items"][0]["playable"]
    assert then["nearby"]["from"] == "2023-06-12" and then["nearby"]["to"] == "2023-06-18"
    assert titles(then["nearby"]) == ["Gamma"] and then["nearby"]["items"][0]["evidence"]["nearby"] is True
    assert then["mapped_from_leap_day"] is False
    assert [(s["plays"], s["sources"][0]["key"]) for s in then["sessions"]] == [
        (3, "native"),
        (1, "imported"),
    ]
    assert "unknown_durations" in [w["code"] for w in found["warnings"]]
    # a window of 0: no nearby group at all
    assert [y["nearby"] for y in collect(db, user, date(2024, 6, 15), window=0)["years"]] == [None, None]
    # exclusions: a recording and a date range are never shown
    db.add(TimeMachineExclusion(user_id=user.id, kind="recording", ref_key=f"t:{b.id}"))
    db.add(TimeMachineExclusion(user_id=user.id, kind="range", range_start=date(2021, 6, 15),
                                range_end=date(2021, 6, 15)))  # fmt: skip
    db.commit()
    kept = collect(db, user, date(2024, 6, 15), window=3)
    assert [y["year"] for y in kept["years"]] == [2023] and titles(kept["years"][0]["exact"]) == ["Alpha"]
    # nothing before the first known listen: no years at all
    assert collect(db, user, date(2021, 3, 1))["years"] == []


def test_leap_days(db: Session) -> None:
    user = make_user(db, "ben", tz="UTC")
    a, b, c = (make_track(db, t) for t in ("On The 28th", "On The 29th", "Day Before"))
    seed_events(db, user, [
        Play(noon(date(2020, 2, 27)), c), Play(noon(date(2020, 2, 28)), a), Play(noon(date(2020, 2, 29)), b),
        Play(noon(date(2023, 2, 28)), a),
    ])  # fmt: skip
    rebuild_now(db, user)
    # 29 February: years without one use 28 February
    leap = collect(db, user, date(2024, 2, 29), window=0)
    assert [(y["year"], y["date"], y["mapped_from_leap_day"]) for y in leap["years"]] == [
        (2023, "2023-02-28", True), (2020, "2020-02-29", False)]  # fmt: skip
    assert titles(leap["years"][1]["exact"]) == ["On The 29th"] and leap["years"][1]["nearby"] is None
    # 28 February of a year without a 29th: the earlier leap day is nearby even with a window of 0
    plain = collect(db, user, date(2025, 2, 28), window=0)
    assert [y["year"] for y in plain["years"]] == [2023, 2020]
    old = plain["years"][1]
    assert (
        titles(old["exact"]) == ["On The 28th"]
        and old["nearby"]["from"] == old["nearby"]["to"] == "2020-02-29"
    )
    assert titles(old["nearby"]) == ["On The 29th"] and plain["years"][0]["nearby"] is None
    # a wider window reaches the day before as well
    wide = collect(db, user, date(2025, 2, 28), window=1)
    assert sorted(titles(wide["years"][1]["nearby"])) == ["Day Before", "On The 29th"]
    assert on_this_day.target_day(date(2024, 2, 29), 2023) == (date(2023, 2, 28), True)
    assert on_this_day.target_day(date(2024, 2, 29), 2020) == (date(2020, 2, 29), False)


def test_what_else_happened_that_day_in_the_persons_time_zone(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = make_user(db, "cal", tz=WEST)
    fresh_artist = make_artist(db, "Newcomer")
    fresh = make_album(db, "Fresh", fresh_artist)
    old = make_album(db, "Old", "Veteran")
    f1, f2 = make_track(db, "Fresh One", artist=fresh_artist, album=fresh), make_track(db, "Fresh Two",
                                                                                       artist=fresh_artist, album=fresh)  # fmt: skip
    o1, o2 = make_track(db, "Old One", artist="Veteran", album=old), make_track(db, "Old Two", artist="Veteran",
                                                                                 album=old)  # fmt: skip
    day = date(2023, 5, 10)
    # 20:00 in Los Angeles on 10 May is 03:00 UTC on 11 May: still 10 May for the person
    seed_events(db, user, [
        Play(noon(date(2022, 1, 5), WEST), o1),
        Play(noon(day, WEST, 20), f1), Play(noon(day, WEST, 20) + timedelta(minutes=4), o2),
        Play(noon(date(2023, 5, 11), WEST, 9), f2),
    ])  # fmt: skip
    rebuild_now(db, user)
    zone = ZoneInfo(WEST)
    that_day = datetime(2023, 5, 10, 18, tzinfo=zone)
    db.add_all([
        Favorite(user_id=user.id, entity_type="track", entity_id=f1.id, created_at=that_day, date_known=True),
        Favorite(user_id=user.id, entity_type="track", entity_id=o1.id, created_at=that_day, date_known=False),
        Favorite(user_id=user.id, entity_type="album", entity_id=fresh.id, created_at=that_day, date_known=True),
        Favorite(user_id=user.id, entity_type="artist", entity_id=fresh_artist.id, created_at=that_day,
                 date_known=True),
    ])  # fmt: skip
    made = playlists.create_playlist(db, user, name="Made That Day")
    changed = playlists.create_playlist(db, user, name="Changed That Day")
    db.flush()
    db.execute(update(Playlist).where(Playlist.id == made.id).values(created_at=that_day))
    db.add_all([
        VaultRevision(entity_type="playlist", entity_id=str(changed.id), owner_id=user.id, number=1, state={},
                      source="user", actor_id=user.id, created_at=that_day),
        VaultRevision(entity_type="playlist", entity_id=str(changed.id), owner_id=user.id, number=2, state={},
                      source="system", actor_id=None, created_at=that_day),
    ])  # fmt: skip
    db.commit()

    # without Milestones (its stub raises NotImplementedError) there are no first artists, and the answer says so
    def unavailable(*args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("built by the rediscovery area")

    monkeypatch.setattr(milestones, "list_milestones", unavailable)
    found = collect(db, user, date(2024, 5, 10), window=0)
    assert found["tz"] == WEST and found["milestones_available"] is False
    [year] = found["years"]
    assert year["date"] == "2023-05-10" and titles(year["exact"]) == ["Fresh One", "Old Two"]
    assert [a["title"] for a in year["albums"]] == ["Fresh"]  # "Old" was played before
    assert [i["track"]["title"] for i in year["favorites"]["items"]] == [
        "Fresh One"
    ]  # date unknown: left out
    assert year["favorites"]["albums"] == [{"id": str(fresh.id), "title": "Fresh", "artist": "Newcomer"}]
    assert year["favorites"]["artists"] == [{"id": str(fresh_artist.id), "name": "Newcomer"}]
    assert year["playlists"] == [
        {"id": str(changed.id), "name": "Changed That Day", "created": False, "changes": 1},
        {"id": str(made.id), "name": "Made That Day", "created": True, "changes": 0},
    ]
    assert [s["events"] for s in year["sessions"]] == [2] and year["sessions"][0]["day"] == "2023-05-10"
    assert year["artists"] == []
    # with Milestones (a fake of BR's list_milestones): the artists first known that day
    milestone = uuid.uuid4()
    asked: list[tuple[Any, ...]] = []

    def fake(db: Session, user: User, *, first: date | None = None, last: date | None = None,
             kinds: Any = None) -> list[Any]:  # fmt: skip
        asked.append((first, last, tuple(kinds or ())))
        return (
            [SimpleNamespace(id=milestone, subject_id=fresh_artist.id, precision="second")]
            if first == day
            else []
        )

    monkeypatch.setattr(milestones, "list_milestones", fake)
    found = collect(db, user, date(2024, 5, 10), window=0)
    assert found["milestones_available"] is True and (day, day, ("first_artist",)) in asked
    assert found["years"][0]["artists"] == [{"milestone_id": str(milestone), "artist_id": str(fresh_artist.id),
                                             "name": "Newcomer", "precision": "second"}]  # fmt: skip


def test_restrictions_hide_recordings_and_unavailable_ones_follow_the_preference(db: Session) -> None:
    user = make_user(db, "dee", tz="UTC", hide_explicit=True)
    clean, rude = make_track(db, "Clean"), make_track(db, "Rude", explicit=True)
    seed_events(db, user, [Play(noon(date(2022, 8, 1)), clean), Play(noon(date(2022, 8, 1), hour=11), clean),
                           Play(noon(date(2022, 8, 1), hour=13), rude),
                           Play(noon(date(2022, 8, 1), hour=14), title="Elsewhere", artist="Somebody")])  # fmt: skip
    rebuild_now(db, user)
    found = collect(db, user, date(2023, 8, 1), window=0)
    assert titles(found["years"][0]["exact"]) == ["Clean", "Elsewhere"] and found["hidden"] == 1
    assert "restricted_hidden" in [w["code"] for w in found["warnings"]]
    assert found["years"][0]["exact"]["items"][1]["kind"] == "reference"
    from tests.timemachine_helpers import set_prefs

    set_prefs(db, user, substitution={"mode": "equivalent", "unavailable": "skip"})
    skipped = collect(db, user, date(2023, 8, 1), window=0)
    assert titles(skipped["years"][0]["exact"]) == ["Clean"] and skipped["skipped"] == 1


@pytest.fixture
def people(client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    assert admin.put(f"{API}/me/preferences", json={"timezone": "UTC"}).status_code == 200
    make_user(db, "other", tz="UTC")
    other = login(TestClient(client.app, base_url="http://testserver"), "other", PASSWORD)
    return {"admin": admin, "owner": owner, "other": other}


def test_routes_overview_saving_and_sharing(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    today = datetime.now(UTC).date()
    last_year, _ = on_this_day.target_day(today, today.year - 1)
    a, b, c = (make_track(db, t) for t in ("Then", "Also Then", "Around Then"))
    near = last_year - timedelta(days=1)
    seed_events(db, owner, [Play(noon(last_year, hour=9), a), Play(noon(last_year, hour=10), a),
                            Play(noon(last_year, hour=11), b), Play(noon(near), c)])  # fmt: skip
    rebuild_now(db, owner)
    r = admin.get(f"{TM}/on-this-day", params={"window": 2})
    assert r.status_code == 200, r.text
    assert [y["year"] for y in r.json()["years"]] == [last_year.year]
    assert (
        admin.get(f"{TM}/on-this-day", params={"date": (today + timedelta(days=1)).isoformat()}).status_code
        == 422
    )
    assert admin.get(f"{TM}/on-this-day", params={"window": 8}).status_code == 422
    assert people["other"].get(f"{TM}/on-this-day").json()["years"] == []
    # the overview block: years with plays on today's date and a few recordings
    sc = history.scope(db, owner, ensure=False)
    block = next(b["data"] for b in overview.build(db, owner, sc, only={"on_this_day"})["blocks"])
    assert block["years"] == [last_year.year] and block["plays"] == 3 and block["recordings"] == 2
    assert [i["track"]["title"] for i in block["featured"]] == ["Then", "Also Then"]
    other_user = db.scalar(select(User).where(User.username == "other"))
    assert other_user is not None
    assert overview.build(db, other_user, history.scope(db, other_user, ensure=False),
                          only={"on_this_day"})["blocks"] == []  # fmt: skip
    # saving: a stable soundtrack of the date, exact plays first then nearby, and a playlist
    saved = admin.post(f"{TM}/on-this-day/save", json={"window": 2, "include_nearby": True, "save_playlist": True,
                                                        "playlist_name": "One Year Ago"})  # fmt: skip
    assert saved.status_code == 201, saved.text
    body = saved.json()
    assert body["mix"]["origin"] == "on_this_day" and body["mix"]["strategy"] == "on_this_day"
    assert [i["track"]["title"] for i in body["snapshot"]["items"]] == ["Then", "Also Then", "Around Then"]
    assert body["playlist"]["added"] == 3
    playlist_id = uuid.UUID(body["playlist"]["playlist_id"])
    assert db.get(Playlist, playlist_id).name == "One Year Ago"  # type: ignore[union-attr]
    assert len(list(db.scalars(select(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist_id)))) == 3
    snap_id = uuid.UUID(body["snapshot"]["id"])
    # share subjects: today's On This Day and the saved snapshot, redacted
    share = shares.subject("on_this_day")
    assert share is not None
    live = share(db, owner, None, {"exact_timestamps": True, "durations": True})
    [year] = live["years"]
    assert live["kind"] == "on_this_day" and year["exact"] == {
        "plays": 3, "recordings": 2,
        "items": [{"track_id": str(a.id), "title": "Then", "artist": "Artist", "album": None,
                   "evidence": {"kinds": ["played"], "plays": 2, "nearby": False,
                                "first_at": noon(last_year, hour=9).isoformat()[:7],
                                "last_at": noon(last_year, hour=10).isoformat()[:7]}},
                  {"track_id": str(b.id), "title": "Also Then", "artist": "Artist", "album": None,
                   "evidence": {"kinds": ["played"], "plays": 1, "nearby": False,
                                "first_at": noon(last_year, hour=11).isoformat()[:7],
                                "last_at": noon(last_year, hour=11).isoformat()[:7]}}]}  # fmt: skip
    assert year["sessions"] and set(year["sessions"][0]) == {"day", "start", "end", "plays", "recordings",
                                                             "approximate", "reconstructed", "sources",
                                                             "device_label"}  # fmt: skip
    assert len(year["sessions"][0]["start"]) == 7
    kept = share(db, owner, snap_id, {})
    assert kept["kind"] == "on_this_day" and [e["title"] for e in kept["entries"]] == ["Then", "Also Then",
                                                                                       "Around Then"]  # fmt: skip
    assert (
        kept["day"] == today.isoformat()
        and kept["entries"][0]["played_at"] == noon(last_year, hour=9).isoformat()
    )
    as_mix = shares.subject("mix_snapshot")
    assert as_mix is not None
    redacted = as_mix(db, owner, snap_id, {"exact_timestamps": True, "durations": True})
    assert (
        redacted["kind"] == "mix_snapshot"
        and redacted["entries"][0]["played_at"] == last_year.isoformat()[:7]
    )
    assert "listened_ms" not in redacted["entries"][0]["evidence"]
    assert "likes" not in redacted["entries"][0] and len(redacted["generated_at"]) == 7
    with pytest.raises(ValidationFailed):
        as_mix(db, owner, None, {})
    # another person's snapshot is not found
    with pytest.raises(NotFound):
        as_mix(db, other_user, snap_id, {})
    with pytest.raises(NotFound):
        share(db, other_user, snap_id, {})
    # a snapshot of another strategy isn't an On This Day snapshot
    plain = mixes.generate(
        db, owner, {"periods": [f"year:{last_year.year}"], "strategy": "most_played"}, inline=True
    )
    assert isinstance(plain, TimeMachineMixSnapshot)
    with pytest.raises(ValidationFailed):
        share(db, owner, plain.id, {})
    # saving without a playlist keeps only the soundtrack (another person's: from their own history, empty here)
    restricted = people["other"].post(f"{TM}/on-this-day/save", json={"save_playlist": False})
    assert restricted.status_code == 201, restricted.text
    assert restricted.json()["playlist"] is None and restricted.json()["snapshot"]["items"] == []
