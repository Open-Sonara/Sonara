"""Phase 43: what players may say about a play — the optional fields (an odd one never costs the play), batches of
plays that waited on the device, diagnostics, what was delivered to which player, plays shared with services while the
history is off, and what the playback events say."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Device, ListeningEvent, User, UserTrackStatistics
from sonara.services.play_reports import instant
from tests.helpers import ApiClient
from tests.integration.play_helpers import (
    API,
    EVENTS,
    MINUTE,
    SONG,
    Clock,
    event_of,
    outcome,
    send,
    song_of,
    stats_of,
)

pytestmark = pytest.mark.integration


# --- the optional fields ------------------------------------------------------------------------------------------


def _device(db: Session, owner: uuid.UUID, name: str = "Kitchen") -> Device:
    device = Device(user_id=owner, name=name, device_type="browser", client_name="Firefox")
    db.add(device)
    db.flush()
    return device


def test_every_field_a_player_knows_is_kept(api: ApiClient, db: Session, clock: Clock, me: User) -> None:
    song = song_of(db)
    device = _device(db, me.id)
    db.commit()
    began = clock.now
    took = SONG // 2 + 10_000
    now = clock.forward(took)
    done = send(
        api, song, "a", began, SONG, final=True, schema_version=2, client_time=now, ended_at=now, client="web",
        device_id=str(device.id), source_kind="mix", source_ref="daily-1", wall_ms=took - 10_000,
        covered_ms=SONG - 5_000, start_position_ms=0, end_position_ms=SONG, speed=2.0, offline=False, shuffle=True,
        repeat_mode="all", pauses=1, seeks=2, crossfade_ms=0, context={"type": "liked"})  # fmt: skip
    assert outcome(done) == (True, True, False)
    event = event_of(db, "a")
    assert (event.client, event.device_id, event.device_label) == ("web", device.id, "Kitchen")
    assert (event.source_kind, event.source_ref, event.context_type) == ("mix", "daily-1", "liked")
    assert (event.wall_ms, event.covered_ms, event.speed) == (took - 10_000, SONG - 5_000, 2.0)
    assert (event.start_position_ms, event.end_position_ms) == (0, SONG)
    assert (event.offline, event.shuffle, event.repeat_mode) == (False, True, "all")
    assert event.detail == {"pauses": 1, "seeks": 2, "crossfade_ms": 0}
    assert event.schema_version == 2 and event.reported_at is not None


def test_odd_values_cost_the_field_not_the_play(api: ApiClient, db: Session, clock: Clock) -> None:
    song = song_of(db)
    began = clock.now
    clock.forward(MINUTE)
    r = api.post(EVENTS, json={
        "client_event_id": "a", "track_id": song, "started_at": began.isoformat(), "played_ms": MINUTE,
        "client_time": "half past nine", "ended_at": [12], "client": ["web"], "device_id": "kitchen",
        "source_kind": "telepathy", "source_ref": "x" * 500, "wall_ms": "long", "covered_ms": -5,
        "start_position_ms": 10**12, "end_position_ms": None, "speed": 0, "offline": "yes", "shuffle": 1,
        "repeat_mode": "twice", "continues": {}, "pauses": 2.6, "seeks": True, "schema_version": "two",
        "context": {"type": "moon", "id": "x"}, "something_new": {"a": 1}})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["counted"] is True
    event = event_of(db, "a")
    assert (event.client, event.device_id, event.wall_ms, event.speed) == (None, None, None, None)
    assert (event.offline, event.shuffle, event.repeat_mode, event.context_type) == (None, None, None, None)
    assert event.source_kind == "other" and event.source_ref == "x" * 96
    assert (event.covered_ms, event.start_position_ms) == (0, SONG)
    assert event.detail == {"pauses": 3}
    # a known kind of list with an id that can't be one keeps the kind
    send(api, song, "b", clock.now, 0, context={"type": "playlist", "id": "mine"})
    assert (event_of(db, "b").context_type, event_of(db, "b").context_id) == ("playlist", None)


def test_a_device_must_be_the_persons_own(api: ApiClient, db: Session) -> None:
    song = song_of(db)
    other = User(username="other", display_name="Other", password_hash="x")
    db.add(other)
    db.flush()
    theirs = _device(db, other.id, "Their phone")
    db.commit()
    for cid, device in (("a", str(theirs.id)), ("b", str(uuid.uuid4()))):
        send(api, song, cid, utcnow(), 0, device_id=device)
        assert event_of(db, cid).device_id is None and event_of(db, cid).device_label is None


def test_no_device_names_for_people_who_do_not_want_them(api: ApiClient, db: Session, me: User) -> None:
    from sonara.services.insights import preferences

    device = _device(db, me.id)
    preferences.update(db, me, {"device_names": False})
    db.commit()
    send(api, song_of(db), "a", utcnow(), 0, device_id=str(device.id), client="web")
    event = event_of(db, "a")
    assert event.device_id == device.id and event.device_label is None


def test_the_end_of_a_song_that_faded_into_the_next(api: ApiClient, db: Session, clock: Clock) -> None:
    """Its last twelve seconds played under the next song: heard to the end, but they aren't listening time."""
    song = song_of(db, duration_ms=MINUTE)
    began = clock.now
    heard = MINUTE - 12_000
    done = send(api, song, "a", began, heard, final=True, client_time=clock.forward(heard), wall_ms=heard,
                covered_ms=heard, end_position_ms=heard, crossfade_ms=12_000)  # fmt: skip
    assert outcome(done) == (True, True, False) and event_of(db, "a").played_ms == heard
    # a song can't claim more than was left of it
    began = clock.now
    done = send(api, song, "b", began, 40_000, final=True, client_time=clock.forward(40_000), wall_ms=40_000,
                covered_ms=40_000, end_position_ms=55_000, crossfade_ms=12_000)  # fmt: skip
    assert outcome(done) == (True, False, False)
    assert (event_of(db, "b").detail or {})["crossfade_ms"] == 5_000


def test_parts_of_a_song_heard_again(api: ApiClient, db: Session, clock: Clock) -> None:
    """The first half twice: that's listening time, but not the whole song."""
    song = song_of(db)
    began = clock.now
    done = send(api, song, "a", began, SONG, final=True, client_time=clock.forward(SONG), wall_ms=SONG,
                covered_ms=SONG // 2)  # fmt: skip
    assert outcome(done) == (True, False, False) and event_of(db, "a").played_ms == SONG
    began = clock.now
    send(
        api,
        song,
        "b",
        began,
        2 * SONG,
        client_time=clock.forward(2 * SONG),
        wall_ms=2 * SONG,
        covered_ms=SONG,
    )
    assert event_of(db, "b").played_ms == 2 * SONG  # more than the song is long


# --- batches ------------------------------------------------------------------------------------------------------


def test_the_server_says_what_it_understands(api: ApiClient) -> None:
    assert api.get(f"{API}/auth/me").json()["features"]["playback_events"] == 2


def test_a_batch_of_plays_that_waited(api: ApiClient, db: Session, clock: Clock) -> None:
    song, gone = song_of(db), str(uuid.uuid4())
    now = clock.now

    def play(cid: Any, track: str, ago_h: float, **fields: Any) -> dict[str, Any]:
        began = now - timedelta(hours=ago_h)
        return {"client_event_id": cid, "track_id": track, "started_at": began.isoformat(), "played_ms": SONG,
                "wall_ms": SONG, "covered_ms": SONG, "final": True, "offline": True, "schema_version": 2,
                "ended_at": (began + timedelta(milliseconds=SONG)).isoformat(), **fields}  # fmt: skip

    batch = {"client_time": now.isoformat(), "events": [
        play("a", song, 30), play("b", song, 29), play("a", song, 30), play("c", gone, 3),
        play("d", song, 24 * 45), {"client_event_id": "e", "played_ms": 4}, play(7, song, 2),
        play("nul\x00", song, 4), play("f", song, 1, context={"type": "unheard-of"}),
    ]}  # fmt: skip
    r = api.post(f"{EVENTS}/batch", json=batch)
    assert r.status_code == 200, r.text
    assert [(x["client_event_id"], x["status"], x["reason"]) for x in r.json()["results"]] == [
        ("a", "recorded", None), ("b", "recorded", None), ("a", "duplicate", None),
        ("c", "refused", "track_not_found"), ("d", "refused", "too_old"), ("e", "refused", "invalid"),
        (None, "refused", "invalid"), ("nul\x00", "refused", "invalid"), ("f", "recorded", None),
    ]  # fmt: skip
    assert stats_of(db, song) == (3, 3, 0, 0)
    event = event_of(db, "a")
    assert event.offline is True and event.started_at == now - timedelta(hours=30)
    assert event.ended_at == event.started_at + timedelta(milliseconds=SONG)
    again = api.post(f"{EVENTS}/batch", json=batch).json()["results"]
    assert [x["status"] for x in again] == ["duplicate"] * 3 + ["refused"] * 5 + ["duplicate"]
    assert stats_of(db, song) == (3, 3, 0, 0)
    many = [play(str(n), song, 1) for n in range(101)]
    assert api.post(f"{EVENTS}/batch", json={"events": many}).status_code == 422


def test_a_phone_with_a_wrong_clock_sends_its_batch(api: ApiClient, db: Session, clock: Clock) -> None:
    song = song_of(db)
    wrong = clock.now + timedelta(hours=5)
    began = wrong - timedelta(hours=1)
    r = api.post(f"{EVENTS}/batch", json={"client_time": wrong.isoformat(), "events": [
        {"client_event_id": "a", "track_id": song, "started_at": began.isoformat(), "played_ms": SONG, "final": True,
         "wall_ms": SONG}]})  # fmt: skip
    assert r.json()["results"][0]["status"] == "recorded"
    late = clock.now - timedelta(hours=8)  # when the play was first (not) sent: no clock to go by
    r = api.post(f"{EVENTS}/batch", json={"client_time": clock.now.isoformat(), "events": [
        {"client_event_id": "b", "track_id": song, "started_at": late.isoformat(), "played_ms": SONG, "final": True,
         "wall_ms": SONG, "client_time": late.isoformat()}]})  # fmt: skip
    assert event_of(db, "b").started_at == late
    assert abs(event_of(db, "a").started_at - (clock.now - timedelta(hours=1))) < timedelta(seconds=1)


def test_too_many_batches_are_refused_as_a_whole(
    api: ApiClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.api.v1 import playback_events

    monkeypatch.setattr(playback_events, "BATCHES_PER_MINUTE", 1)
    assert api.post(f"{EVENTS}/batch", json={"events": []}).status_code == 200
    r = api.post(f"{EVENTS}/batch", json={"events": []})
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0  # the device keeps its plays


# --- diagnostics --------------------------------------------------------------------------------------------------


def test_diagnostics_are_counted_without_anyone(api: ApiClient, db: Session, me: User) -> None:
    from sonara.services import metrics
    from sonara.services.insights import config, preferences
    from sonara.services.settings import InsightsSettings, put_group

    today = utcnow().date()

    def counted() -> dict[str, list[tuple[Any, ...]]]:
        found = {m: metrics.days(db, m, today, today, group_by=("client", "delivery", last))
                 for m, last in (("playback_start", "network"), ("playback_stall", "network"),
                                 ("playback_error", "code"))}  # fmt: skip
        return {m: [(r["client"], r["delivery"], *([r["code"]] if "code" in r else []), r["count"], r["sum_ms"])
                    for r in rows] for m, rows in found.items()}  # fmt: skip

    body = {"client": "web", "delivery": "stream", "startup_ms": 420.4, "stalls": 2, "stalled_ms": 3_000,
            "errors": ["decode", "not_supported", "gremlins", 5]}  # fmt: skip
    url = f"{API}/playback/diagnostics"
    assert api.post(url, json=body).json() == {"recorded": True}
    first = {"playback_start": [("web", "stream", 1, 420)], "playback_stall": [("web", "stream", 2, 3_000)],
             "playback_error": [("web", "stream", code, 1, 0) for code in ("decode", "other", "unsupported")]}  # fmt: skip
    assert counted() == first
    odd = {
        "client": "tv",
        "delivery": 5,
        "startup_ms": "soon",
        "stalls": -1,
        "errors": "none",
        "track_id": "x",
    }
    assert api.post(url, json=odd).json() == {"recorded": True} and counted() == first
    preferences.update(db, me, {"diagnostics": False})
    db.commit()
    assert api.post(url, json=body).json() == {"recorded": False}
    preferences.update(db, me, {"diagnostics": True})
    put_group(db, "insights", InsightsSettings(diagnostics=False))
    db.commit()
    config.invalidate()
    assert api.post(url, json=body).json() == {"recorded": False} and counted() == first
    put_group(db, "insights", InsightsSettings())
    db.commit()
    config.invalidate()
    offline = {
        "client": "tv",
        "delivery": "offline",
        "startup_ms": 90,
    }  # a copy on the device, an unknown player
    assert api.post(url, json=offline).json() == {"recorded": True}
    assert ("other", "client_cache", 1, 90) in counted()["playback_start"]


# --- what was delivered, per player (IL10) ------------------------------------------------------------------------


def test_two_players_of_a_song_know_what_each_was_sent(
    api: ApiClient, db: Session, me: User, clock: Clock
) -> None:
    """The phone got Opus, the desktop the original: the later stream doesn't speak for the earlier one's play."""
    from sonara.services.quality import playback as delivery

    song = song_of(db)
    phone, desktop = _device(db, me.id, "Phone"), _device(db, me.id, "Desktop")
    db.commit()
    opus, flac = {"audio_file_id": "x", "codec": "opus"}, {"audio_file_id": "x", "codec": "flac"}
    delivery.remember(me.id, uuid.UUID(song), opus, players=[f"device:{phone.id}"])
    delivery.remember(me.id, uuid.UUID(song), flac, players=[f"device:{desktop.id}"])
    send(api, song, "a", clock.now, 0, device_id=str(phone.id))
    send(api, song, "b", clock.now, 0, device_id=str(desktop.id))
    assert event_of(db, "a").delivered == opus and event_of(db, "b").delivered == flac
    # a player that was sent nothing doesn't borrow another's
    third = _device(db, me.id, "Third")
    db.commit()
    send(api, song, "c", clock.now, 0, device_id=str(third.id))
    assert event_of(db, "c").delivered is None
    # a stream without a name stands in, but not for a copy on the device
    delivery.remember(me.id, uuid.UUID(song), opus)
    send(api, song, "d", clock.now, 0, device_id=str(third.id))
    send(api, song, "e", clock.now, 0, device_id=str(third.id), offline=True)
    assert event_of(db, "d").delivered == opus and event_of(db, "e").delivered is None


# --- shared with services, not kept (IX24) ------------------------------------------------------------------------


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """What modules, webhooks and workflows are told."""
    from sonara.services import hooks

    events: list[tuple[str, dict[str, Any]]] = []

    def emit(db: Session, event_type: str, payload: dict[str, Any], **kw: Any) -> int:
        events.append((event_type, payload))
        return 0

    monkeypatch.setattr(hooks, "emit", emit)
    return events


def test_plays_reach_services_while_the_history_is_off(
    api: ApiClient, db: Session, me: User, clock: Clock, told: list[tuple[str, dict[str, Any]]]
) -> None:
    from sonara.services.insights import preferences

    song = song_of(db)
    api.patch(f"{API}/me", json={"history_enabled": False})
    told.clear()  # (the setting itself is told)
    began = clock.now

    def play(cid: str) -> dict[str, Any]:
        send(api, song, cid, began, 0, client_time=began)
        return send(
            api, song, cid, began, SONG, final=True, client_time=clock.now, wall_ms=SONG, covered_ms=SONG
        )

    clock.forward(SONG)
    assert play("a")["reason"] == "history_off" and told == []  # off unless the person turns it on
    preferences.update(db, me, {"share_plays_with_services": True})
    db.commit()
    for _ in range(2):  # a report sent twice is told once
        answer = play("b")
        assert answer["recorded"] is False and answer["reason"] == "shared"  # go on reporting
    assert [(name, p["event_id"]) for name, p in told] == [
        ("playback.started", "b"),
        ("playback.completed", "b"),
    ]
    finished = told[1][1]
    assert finished["counted"] and finished["completed"] and finished["played_ms"] == SONG
    db.expire_all()
    assert db.scalar(select(ListeningEvent)) is None and db.scalar(select(UserTrackStatistics)) is None


# --- what the events say (IX25) -----------------------------------------------------------------------------------


def test_what_the_playback_events_say(
    api: ApiClient, db: Session, clock: Clock, told: list[tuple[str, dict[str, Any]]]
) -> None:
    song = song_of(db)
    began = clock.now
    send(api, song, "a", began, 0, client_time=began, client="web", source_kind="radio")
    send(api, song, "a", began, SONG, final=True, client_time=clock.forward(SONG), wall_ms=SONG, client="web")
    common = {"track_id": song, "event_id": "a", "started_at": instant(began), "duration_ms": SONG,
              "client": "web", "source": "radio"}  # fmt: skip
    bare = [(name, {k: v for k, v in p.items() if k != "network"}) for name, p in told]
    assert bare == [
        ("playback.started", {**common, "played_ms": 0}),
        ("playback.completed", {**common, "played_ms": SONG, "counted": True, "completed": True, "skipped": False}),
    ]  # fmt: skip


def test_a_play_that_goes_on_is_told_once(
    api: ApiClient, db: Session, clock: Clock, told: list[tuple[str, dict[str, Any]]]
) -> None:
    """Cut off after ten seconds it's no skip; cut off once it counted, it isn't counted again by the part after."""
    song = song_of(db)
    for n, cut in enumerate((10_000, MINUTE)):
        told.clear()
        began = clock.now
        first, second = f"{n}-a", f"{n}-b"
        send(api, song, first, began, cut, final=True, client_time=clock.forward(cut), wall_ms=cut, covered_ms=cut,
             interrupted=True)  # fmt: skip
        told_at_the_cut = [name for name, _ in told]
        rest = SONG - cut
        send(api, song, second, clock.now, rest, final=True, client_time=clock.forward(rest), wall_ms=rest,
             covered_ms=rest, continues=first)  # fmt: skip
        assert "playback.skipped" not in [name for name, _ in told]
        finished = [p for name, p in told if name == "playback.completed"]
        assert finished[-1]["continues"] == first and finished[-1]["played_ms"] == SONG
        assert finished[-1]["started_at"] == instant(began)
        if cut == MINUTE:
            assert told_at_the_cut == ["playback.started", "playback.completed"]
            assert [p["counted"] for p in finished] == [True, False]
        else:
            assert told_at_the_cut == ["playback.started"] and [p["counted"] for p in finished] == [True]


def test_a_play_told_hours_later_starts_nothing(
    api: ApiClient, db: Session, clock: Clock, told: list[tuple[str, dict[str, Any]]]
) -> None:
    """A workflow for "when a song starts" mustn't run for what a phone played offline this morning."""
    song = song_of(db)
    began = clock.now - timedelta(hours=6)
    send(api, song, "a", began, SONG, final=True, client_time=clock.now, wall_ms=SONG, offline=True,
         ended_at=began + timedelta(milliseconds=SONG))  # fmt: skip
    assert [name for name, _ in told] == ["playback.completed"]
    assert told[0][1]["started_at"] == instant(began)


# --- what put a track into the queue ------------------------------------------------------------------------------


def test_the_queue_remembers_what_put_each_track_there(api: ApiClient, db: Session) -> None:
    from sonara.models import Track

    songs = [song_of(db, f"Song {n}") for n in range(4)]
    url = f"{API}/playback/queue"
    body: dict[str, Any] = {
        "track_ids": songs,
        "sources": ["radio:track:1\n", "mix:" + "x" * 200, "search:", "gremlin:1"],
    }
    assert api.put(url, json=body).json()["sources"] == [
        "radio:track:1",
        "mix:" + "x" * 96,
        "search",
        "context",
    ]
    body["sources"] = ["context", "user", "autoplay", "gremlin"]
    assert api.put(url, json=body).json()["sources"] == ["context", "user", "autoplay", "context"]
    gone = db.get(Track, uuid.UUID(songs[0]))
    assert gone is not None
    gone.available = False
    db.commit()
    kept = api.get(url).json()
    assert [t["id"] for t in kept["tracks"]] == songs[1:] and kept["sources"] == [
        "user",
        "autoplay",
        "context",
    ]
    for odd in (
        {"track_ids": songs[1:]},
        {"track_ids": songs[1:], "sources": ["user"]},
    ):  # older players, odd ones
        r = api.put(url, json=odd)
        assert r.status_code == 200 and r.json()["sources"] == ["context"] * 3


def test_a_device_says_which_play_it_is_in() -> None:
    """The device taking over goes on with it."""
    from sonara.services.connect import clean_state

    track = str(uuid.uuid4())
    state = {
        "track_id": track,
        "playing": True,
        "play_id": "a-1",
        "source_kind": "mix",
        "source_ref": "daily-1",
    }
    assert clean_state(state) == state
    odd = {"track_id": track, "play_id": "x" * 65, "source_kind": 5, "source_ref": "a\nb"}
    assert clean_state(odd) == {"track_id": track}
