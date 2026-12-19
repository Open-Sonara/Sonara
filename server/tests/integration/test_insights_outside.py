"""What other people see of somebody's listening (``services/insights/outside.py`` and what is made of it): as if the hidden
plays had never been. A twin who never played them is the yardstick."""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import Track
from sonara.services import connect, now_playing, privacy, statistics
from sonara.services.insights import outside, profile, scope
from tests.helpers import complete_setup, login
from tests.insights_helpers import (
    PASSWORD,
    Listen,
    forget_rollups,
    listen,
    make_user,
    private_session,
    rebuild_now,
    set_settings,
)
from tests.insights_sharing_helpers import NOW, World, allow, at, hide, world

pytestmark = pytest.mark.integration

TZ = ZoneInfo("UTC")


def title(db: Session, track_id: uuid.UUID) -> str:
    track = db.get(Track, track_id)
    assert track is not None
    return track.title


def seen(db: Session, user: Any, first: date = date(2025, 12, 1), last: date = date(2026, 3, 18), **how: Any
         ) -> dict[str, Any]:  # fmt: skip
    """Everything a page could be made of, through the door."""
    with scope.as_person(db, user):
        r = statistics.Reading(db, user, statistics.days_period("custom", first, last, TZ),
                               sc=outside.scope_for(db, user, now=NOW, ensure=False, **how))  # fmt: skip
        return {
            "totals": r.totals(),
            "days": {day.isoformat(): c.counts() for day, c in r.days.items()},
            "hours": {hour: (c.plays, c.listened_ms) for hour, c in r.hours.items()},
            "tracks": [(title(db, t.track_id), t.plays, t.listening_ms) for t in r.top_tracks()],
            "artists": [(a["artist"].name, a["plays"]) for a in r.top_artists()],
            "genres": [(g["genre"].name, g["plays"], g["share"]) for g in r.top_genres()["items"]],
            "new": sorted(str(a.id) for a in r.new_artists),
            "unmatched": (r.visible.unmatched_plays, r.visible.hidden),
        }  # fmt: skip


def test_hidden_is_like_never_played(db: Session) -> None:
    w = world(db)
    theirs, twins = seen(db, w.ana), seen(db, w.twin)
    assert theirs == twins
    assert theirs["totals"]["plays"] == 61 and theirs["totals"]["listening_ms"] == 61 * 180_000
    assert theirs["tracks"][0] == ("Alpha 1", 30, 5_400_000)
    assert theirs["unmatched"] == (0, 0)


def test_hidden_is_like_never_played_without_rollups(db: Session) -> None:
    w = world(db, rebuild=False)
    for user in (w.ana, w.twin):
        forget_rollups(db, user)
    theirs = seen(db, w.ana)
    assert theirs == seen(db, w.twin)
    assert theirs["totals"]["plays"] == 61


@pytest.mark.parametrize(("first", "last", "plays"), [
    (date(2026, 1, 1), date(2026, 1, 31), 27), (date(2026, 2, 10), date(2026, 2, 12), 3),
    (date(2026, 3, 18), date(2026, 3, 18), 0), (date(2026, 2, 1), date(2026, 2, 28), 23),
])  # fmt: skip
def test_in_every_part_of_the_time(db: Session, first: date, last: date, plays: int) -> None:
    w = world(db)
    theirs = seen(db, w.ana, first, last)
    assert theirs == seen(db, w.twin, first, last)
    assert theirs["totals"]["plays"] == plays


def test_private_plays_are_like_never_played(db: Session) -> None:
    """The one that is running too, and months the rollups have already counted."""
    w = world(db)
    before = seen(db, w.twin)
    private_session(db, w.twin, at(1, 5, 17), at(1, 7, 12))  # January 5 and 6 at 18:00
    after = seen(db, w.twin)
    assert after["totals"]["plays"] == before["totals"]["plays"] - 2
    assert "2026-01-05" not in after["days"] and "2026-01-07" in after["days"]


def test_a_session_ends_with_its_last_moment(db: Session) -> None:
    w = world(db)
    private_session(
        db, w.twin, at(1, 5, 18), at(1, 6, 18)
    )  # a play at its start is private, one at its end isn't
    assert sorted(seen(db, w.twin)["days"])[:2] == ["2026-01-06", "2026-01-07"]


def test_imported_history_only_when_asked_for(db: Session) -> None:
    w = world(db)
    assert "2026-01-02" not in seen(db, w.ana)["days"]
    assert seen(db, w.ana, include_imported=True)["totals"]["plays"] == 62


def test_explicit_is_the_readers_matter_inside_the_server(db: Session) -> None:
    w = world(db)
    assert seen(db, w.ana, explicit=False)["totals"]["plays"] == 65  # four plays of Delta 3


def test_restrictions_of_the_person_count(db: Session) -> None:
    w = world(db, hiding=False)
    everything = seen(db, w.ana, explicit=False)["totals"]["plays"]
    w.ana.restrictions = {"hide_explicit": True}
    db.commit()
    assert seen(db, w.ana, explicit=False)["totals"]["plays"] == everything - 4


def test_the_state_follows_every_change(db: Session) -> None:
    """Every change that changes what others see changes the name it is cached under."""
    w = world(db, hiding=False)
    names = [outside.state(db, w.ana)]

    def changed() -> bool:
        names.append(outside.state(db, w.ana))
        return names[-1] not in names[:-1]

    hide(db, w)
    assert changed()
    private_session(db, w.ana, at(1, 1), at(1, 2))
    assert changed()
    w.ana.restrictions = {"hide_explicit": True}
    db.commit()
    assert changed()
    rebuild_now(db, w.ana, now=NOW + timedelta(days=40))
    assert changed()
    assert outside.state(db, w.ana) == names[-1]
    assert outside.state(db, w.twin) not in names


def test_frozen_content_outlives_only_what_hides_less(db: Session) -> None:
    w = world(db)
    then = outside.hiding(db, w.ana)
    assert outside.still_fine(db, w.ana, then)
    profile_of(db, w).hidden_playlist_ids = []
    db.commit()
    assert outside.still_fine(db, w.ana, then)  # less hidden than then
    profile_of(db, w).hidden_artist_ids = [*profile_of(db, w).hidden_artist_ids, uuid.uuid4()]
    db.commit()
    assert not outside.still_fine(db, w.ana, then)
    assert not outside.still_fine(db, w.ana, None)


def profile_of(db: Session, w: World) -> Any:
    from sonara.services import now_playing

    return now_playing.profile(db, w.ana.id)


def test_a_hidden_artist_stays_hidden_when_merged(db: Session) -> None:
    from sonara.models import Artist
    from sonara.services.insights import merges
    from tests.insights_helpers import make_artist

    w = world(db)
    old = profile_of(db, w).hidden_artist_ids[0]
    new = make_artist(db, "Secret (band)")
    merges.merged(db, "artist", old, new.id)
    db.commit()
    assert profile_of(db, w).hidden_artist_ids == [new.id]
    assert db.get(Artist, old) is not None


def test_nobody_without_a_history(db: Session) -> None:
    quiet = make_user(db, "quiet")
    found = seen(db, quiet)
    assert found["totals"]["plays"] == 0 and found["tracks"] == [] and found["days"] == {}


# --- the public page (``profile.py``, ``GET /public/users/{handle}/statistics``) --------------------------------------


QUARTER = {"from": "2026-01-01", "to": "2026-03-31"}
EVERYTHING = {key: {"on": True} for key in profile.STATISTICS}


def publish(db: Session, user: Any, visibility: Any = "public", **config: Any) -> None:
    shown = profile.read_config({"period": QUARTER, "statistics": EVERYTHING, **config})
    profile.update(db, user, visibility=visibility, config=shown)
    db.commit()


def page(db: Session, user: Any, now: Any = NOW) -> dict[str, Any] | None:
    config = profile.at_handle(db, user)
    return profile.page(db, user, config, now=now) if config is not None else None


def test_the_public_page_is_like_the_twins(db: Session) -> None:
    w = world(db)
    allow(db)
    for user in (w.ana, w.twin):
        publish(db, user)
    theirs, twins = page(db, w.ana), page(db, w.twin)
    assert theirs is not None and json.dumps(theirs, sort_keys=True) == json.dumps(twins, sort_keys=True)
    shown = {s["key"]: s for s in theirs["statistics"]}
    assert list(shown) == list(profile.STATISTICS)
    assert shown["listening_time"]["content"]["number"]["value"] == "3 h 3 min"  # 61 times 3 minutes
    assert shown["listening_time"]["content"]["facts"][0]["value"] == "61"
    assert shown["listening_time"]["through"] == "2026-03-17"
    assert [(e["title"], e["value"]) for e in shown["top_artists"]["content"]["entries"]] == [
        ("Alpha", "31 plays"), ("Beta", "20 plays"), ("Gamma", "10 plays")]  # fmt: skip
    assert theirs["name"] is None and "Secret" not in json.dumps(theirs)


def test_nothing_says_something_was_hidden(db: Session) -> None:
    """The person reads in their preview what is left out; visitors read nothing of the kind."""
    w = world(db)
    allow(db)
    publish(db, w.ana, include_imported=False)
    words = ("hidden", "hide", "private", "left out", "explicit", "imported", "not visible")
    assert not [word for word in words if word in json.dumps(page(db, w.ana)).lower()]
    config = profile.config_of(profile.get(db, w.ana))
    assert profile.preview(db, w.ana, config, now=NOW)["left_out"] == [
        "What you played in private sessions.", "Recordings that aren't in the library.", "The artists you hide.",
        "Explicit tracks.", "What you started from playlists you hide.", "Imported history.",
    ]  # fmt: skip


def test_too_little_is_not_shown(db: Session) -> None:
    """Below 20 plays, and for shares of less than 28 days, visitors read only that there isn't enough."""
    w = world(db)
    allow(db)
    few = {"from": "2026-03-01", "to": "2026-03-17"}  # 11 plays
    short = {"from": "2026-01-05", "to": "2026-01-31"}  # 27 plays in 27 days
    publish(db, w.ana, statistics={
        "top_artists": {"on": True, "period": few}, "listening_time": {"on": True, "period": few},
        "genres": {"on": True, "period": short}, "heatmap": {"on": True, "period": short},
        "favorite_track": {"on": True, "period": short},
    })  # fmt: skip
    shown = {s["key"]: s for s in (page(db, w.ana) or {})["statistics"]}
    for key in ("top_artists", "listening_time", "genres", "heatmap"):
        assert shown[key]["content"] is None and shown[key]["message"] == profile.NOT_YET, key
        assert shown[key]["pictures"] == {} and shown[key]["through"] is None
    assert shown["favorite_track"]["content"]["lead"]["title"] == "Alpha 1"
    config = profile.config_of(profile.get(db, w.ana))
    said = {s["key"]: s["message"] for s in profile.preview(db, w.ana, config, now=NOW)["statistics"]}
    assert (
        "20 plays" in said["top_artists"] and "28 days" in said["heatmap"] and said["favorite_track"] is None
    )


def test_delay(db: Session) -> None:
    """March 17 has a play: it is there with a delay of one day, not with two, and each statistic has its own."""
    w = world(db)
    allow(db)
    publish(db, w.ana, delay_days=2, statistics={
        "listening_time": {"on": True}, "top_tracks": {"on": True, "delay_days": 1, "limit": 10},
    })  # fmt: skip
    time, tracks = (page(db, w.ana) or {})["statistics"]
    assert time["content"]["facts"][0]["value"] == "60" and time["through"] == "2026-03-16"
    assert "Alpha 2" in [e["title"] for e in tracks["content"]["entries"]]
    with pytest.raises(ValidationFailed):
        profile.read_config({"delay_days": -1})


def test_changes_once_a_day(db: Session) -> None:
    w = world(db)
    allow(db)
    publish(db, w.ana, statistics={"listening_time": {"on": True}})

    def number(now: Any) -> str:
        return str((page(db, w.ana, now) or {})["statistics"][0]["content"]["facts"][0]["value"])

    morning = number(at(3, 18, 8))
    listen(db, w.ana, *(Listen(w.lib["Beta 1"], at(3, 18, 9, n)) for n in range(5)))
    assert number(at(3, 18, 23)) == morning == "61"
    rebuild_now(db, w.ana, now=at(3, 19, 1))
    assert number(at(3, 19, 2)) == "66"


def test_public_statistics_change_once_an_hour(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Totals that move with every play tell whoever asks every minute when it was. Deleted plays are gone at once."""
    w = world(db)
    row = now_playing.profile(db, w.ana.id)
    row.statistics = True
    db.commit()
    now = utcnow()

    def plays(*when: int) -> int:
        monkeypatch.setattr(now_playing, "utcnow", lambda: at(*when))
        return int(now_playing.public_statistics(db, w.ana, row)["plays"])

    assert plays(3, 18, 8, 5) == 0
    listen(db, w.ana, *(Listen(w.lib["Beta 1"], now - timedelta(minutes=10 + n)) for n in range(5)))
    assert plays(3, 18, 8, 20) == 0
    assert plays(3, 18, 9, 1) == 5
    privacy.delete_history(db, w.ana, since=now - timedelta(days=1))
    db.commit()
    assert plays(3, 18, 9, 2) == 0


@pytest.mark.parametrize("what", ["artist", "playlist", "explicit", "session", "restrictions", "imported"])
def test_caches_follow_privacy(db: Session, what: str) -> None:
    """The page was just counted and is in the cache; the next request after a change has the new numbers."""
    w = world(db, hiding=False)
    allow(db)
    row = now_playing.profile(db, w.ana.id)
    row.hide_explicit = False
    db.commit()
    publish(db, w.ana, statistics={"listening_time": {"on": True}})

    def number() -> int:
        return int((page(db, w.ana) or {})["statistics"][0]["content"]["facts"][0]["value"])

    # 61, then 46 of the hidden artist, 4 explicit and 2 from the playlist (not what was private, imported or unknown)
    assert number() == 61 + 46 + 4 + 2
    if what == "artist":
        row.hidden_artist_ids = [w.secret["own"].artist_links[0].artist_id]
    elif what == "playlist":
        row.hidden_playlist_ids = [w.playlist.id]
    elif what == "explicit":
        row.hide_explicit = True
    elif what == "session":
        private_session(db, w.ana, at(3, 10), at(3, 10, 23))
    elif what == "restrictions":
        w.ana.restrictions = {"hide_explicit": True}
    else:
        publish(db, w.ana, statistics={"listening_time": {"on": True}}, include_imported=True)
    db.commit()
    left = {"artist": -46, "playlist": -2, "explicit": -4, "session": -1, "restrictions": -4, "imported": 1}
    assert number() == 113 + left[what]


def test_unlisted_is_only_behind_a_link(db: Session, client: TestClient) -> None:
    w = world(db)
    allow(db)
    now_playing.profile(db, w.ana.id).handle = "ana-listens"
    url = "/api/v1/public/users/ana-listens/statistics"
    missing = client.get("/api/v1/public/users/nobody-here/statistics")
    for visibility in ("private", "unlisted"):
        publish(db, w.ana, visibility)
        answer = client.get(url)
        assert (
            answer.status_code == 404
            and answer.json()["error"]["message"] == missing.json()["error"]["message"]
        )
    publish(db, w.ana, "public")
    answer = client.get(url)
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["plays"] is None and body["top_tracks"] is None  # the old switch is off
    assert [s["key"] for s in body["insights"]["statistics"]] == list(profile.STATISTICS)
    set_settings(db, public_sharing=False)
    assert client.get(url).status_code == 404


def test_only_what_is_on(db: Session) -> None:
    w = world(db)
    allow(db)
    assert page(db, w.ana) is None  # nothing was ever said
    publish(db, w.ana, statistics={"top_tracks": {"on": False}, "genres": {}})
    assert page(db, w.ana) is None
    publish(db, w.ana, statistics={"top_tracks": {"on": True}, "genres": {"on": False}}, show_name=True)
    shown = page(db, w.ana)
    assert shown is not None and [s["key"] for s in shown["statistics"]] == ["top_tracks"]
    assert shown["name"] == w.ana.display_name


def test_a_profile_needs_the_server_to_allow_it(db: Session) -> None:
    w = world(db)
    config = profile.read_config({"statistics": EVERYTHING})
    with pytest.raises(Forbidden) as refused:
        profile.update(db, w.ana, visibility="public", config=config)
    assert refused.value.details == {"reason": "public_sharing"}
    profile.update(db, w.ana, visibility="private", config=config)  # choosing is fine
    found = profile.get_out(db, w.ana)
    assert not found["available"] and "administrator" in found["reason"] and found["visibility"] == "private"
    for wrong in ({"statistics": {"blend": {"on": True}}}, {"period": {"spec": "era:1"}}, {"show_mail": True},
                  {"statistics": {"genres": {"on": True, "period": {"preset": "nope"}}}}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            profile.read_config(wrong)


# --- what was public before Insights ----------------------------------------------------------------------------------


def _recent(db: Session, user: Any, w: World, now: Any) -> None:
    """This month by the real clock: three plays of a song, two of the hidden artist's, one in a private session."""
    listen(db, user, *(Listen(w.lib["Alpha 1"], now - timedelta(days=n)) for n in (2, 3, 4)),
           *(Listen(w.secret["own"], now - timedelta(days=n, hours=1)) for n in (2, 3)),
           Listen(w.lib["Beta 1"], now - timedelta(days=5)))  # fmt: skip
    private_session(db, user, now - timedelta(days=5, hours=1), now - timedelta(days=5) + timedelta(hours=1))


def test_existing_statistics_route(db: Session, client: TestClient) -> None:
    """Its totals counted what its lists left out: the difference was the hidden artist."""
    w = world(db, plays=False)
    now = utcnow()
    _recent(db, w.ana, w, now)
    row = now_playing.profile(db, w.ana.id)
    row.handle, row.statistics, row.history = "ana-listens", True, True
    db.commit()
    body = client.get("/api/v1/public/users/ana-listens/statistics").json()
    assert (body["range"], body["plays"], body["minutes"], body["tracks"], body["artists"]) == (
        "30d",
        3,
        9,
        1,
        1,
    )
    assert [a["name"] for a in body["top_artists"]] == ["Alpha"] and len(body["top_tracks"]) == 1
    assert body["insights"] is None
    played = client.get("/api/v1/public/users/ana-listens/recently-played").json()["items"]
    assert [p["track"]["title"] for p in played] == [
        "Alpha 1"
    ] * 3  # not what was played in the private session
    row.hidden_artist_ids = []
    db.commit()
    assert client.get("/api/v1/public/users/ana-listens/statistics").json()["plays"] == 5


def test_what_is_played_now_follows_the_same_rule(db: Session, client: TestClient) -> None:
    """A track on a hidden artist's album isn't in the statistics; it wasn't hidden from Now Playing and the list of what
    was played."""
    w = world(db, plays=False)
    now = utcnow()
    listen(db, w.ana, *(Listen(t, now - timedelta(hours=n)) for n, t in enumerate(w.secret.values(), 1)),
           Listen(w.lib["Alpha 1"], now - timedelta(hours=9)))  # fmt: skip
    row = now_playing.profile(db, w.ana.id)
    row.handle, row.now_playing, row.history, row.hide_explicit = "ana-listens", True, True, False
    db.commit()
    base = "/api/v1/public/users/ana-listens"
    played = client.get(f"{base}/recently-played").json()["items"]
    assert [p["track"]["title"] for p in played] == ["Alpha 1"]
    for track in w.secret.values():
        state = {"track_id": str(track.id), "playing": True, "updated_at": now.isoformat(), "position_ms": 0}
        get_redis().set(connect._state_key(w.ana.id), json.dumps(state))
        assert client.get(f"{base}/now-playing").json()["playing"] is False, track.title


def test_a_public_page_alone_shows_nothing_else(db: Session, client: TestClient) -> None:
    """Turning the Insights profile on opens neither Now Playing nor the history."""
    w = world(db)
    allow(db)
    now_playing.profile(db, w.ana.id).handle = "ana-listens"
    publish(db, w.ana)
    base = "/api/v1/public/users/ana-listens"
    assert client.get(f"{base}/statistics").status_code == 200
    assert client.get(f"{base}/recently-played").status_code == 404
    current = client.get(f"{base}/now-playing").json()
    assert not current.get("track") and not current.get("playing")


# --- in the API ------------------------------------------------------------------------------------------------------


def test_choosing_what_is_public(db: Session, client: TestClient, app: Any) -> None:
    complete_setup(client)
    world(db)
    allow(db)
    api = login(TestClient(app), "ana", PASSWORD)
    url = "/api/v1/insights/profile"
    first = api.get(url).json()
    assert first["visibility"] == "private" and first["available"] and first["config"]["delay_days"] == 1
    assert [s["key"] for s in first["statistics"]] == list(profile.STATISTICS)
    config = {
        "period": QUARTER,
        "statistics": {"top_tracks": {"on": True, "limit": 3}, "genres": {"on": True}},
    }
    before = api.post(f"{url}/preview", json=config).json()
    assert [e["title"] for e in before["statistics"][0]["content"]["entries"]] == [
        "Alpha 1",
        "Beta 1",
        "Gamma 1",
    ]
    assert before["problems"] == [] and before["left_out"]
    assert api.get(url).json() == first  # looking changed nothing
    saved = api.put(url, json={"visibility": "unlisted", "config": config})
    assert saved.status_code == 200, saved.text
    assert saved.json()["config"]["statistics"]["top_tracks"] == {
        "on": True, "period": None, "delay_days": None, "limit": 3}  # fmt: skip
    again = api.put(url, json={"visibility": "unlisted", "config": saved.json()["config"]})
    assert again.json() == saved.json()  # what is read can be sent back
    assert api.get(url).json() == saved.json()
    for wrong in ({"visibility": "everybody", "config": {}}, {"visibility": "public"},
                  {"visibility": "public", "config": {"statistics": {"genres": {"limit": 99}}}}):  # fmt: skip
        assert api.put(url, json=wrong).status_code == 422
