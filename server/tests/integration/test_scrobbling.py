"""Scrobbling (Phase 43): connecting accounts, what is queued and what isn't, and everything that makes queued plays go
away again. Sending is in ``test_scrobbling_sending.py``. The services are fakes (``scrobble_helpers``)."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, ListeningEvent, ScrobbleAccount, ScrobbleItem, Track, TrackArtist, User
from sonara.services import playback, privacy, private_sessions, scrobble
from sonara.services.play_upkeep import close_open as playback_close_open
from tests.helpers import ApiClient, login
from tests.scrobble_helpers import (  # noqa: F401  (the fixtures, with a leading underscore, are used by name)
    API,
    KEY,
    LASTFM,
    LB,
    SECRET,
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
    earlier,
    items,
    play,
    work,
)
from tests.timemachine_helpers import make_artist, make_track

pytestmark = pytest.mark.integration


# --- connecting ---------------------------------------------------------------------------------------------------


def test_nothing_is_sent_or_kept_before_an_account_is_connected(
    admin: ApiClient, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    play(db, user, track)
    assert not [t for t in dispatched if t[0].startswith("scrobble.")]
    assert items(db) == [] and fake.requests == []
    out = admin.get(API).json()
    assert out["accounts"] == [] and out["enabled"]
    assert {s["id"]: (s["available"], s["reason"]) for s in out["services"]} == {
        "listenbrainz": (True, None), "custom": (True, None), "lastfm": (False, "no_server_key")}  # fmt: skip


def test_connecting_listenbrainz_checks_the_token_and_keeps_it_secret(
    admin: ApiClient, fake: FakeServices, user: User, db: Session
) -> None:
    r = admin.post(f"{API}/listenbrainz", json={"token": "not-a-token"})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["fields"]["token"] == ["ListenBrainz doesn't know this token"]
    r = admin.post(f"{API}/listenbrainz", json={"token": " token-of-ana "})
    assert r.status_code == 201, r.text
    body = r.json()
    shown = (body["external_user"], body["state"], body["name"], body["server"])
    assert shown == ("ana", "ok", "ListenBrainz", None)
    # the switches' defaults: what could surprise someone is off
    switches = {"paused": False, "now_playing": True, "include_private": False, "include_subsonic": False,
                "include_explicit": True, "sync_loved": False}  # fmt: skip
    assert {k: body[k] for k in switches} == switches
    row = account_of(db, user)
    assert b"token-of-ana" not in row.credentials_encrypted
    assert "token" not in admin.get(API).text
    # the same account again: a new token, not a second account
    fake.tokens = {"another-token": "Ana"}
    r = admin.post(f"{API}/listenbrainz", json={"token": "another-token"})
    assert (r.status_code, r.json()["id"]) == (200, body["id"])
    entries = list(db.scalars(select(AuditLog).where(AuditLog.action == "scrobbling.connect")
                              .order_by(AuditLog.created_at)))  # fmt: skip
    assert [e.details["new"] for e in entries] == [True, False]
    assert "ana" not in str([e.details for e in entries]).lower()
    assert admin.delete(f"{API}/accounts/{body['id']}").status_code == 204
    assert admin.get(API).json()["accounts"] == []
    gone = select(func.count()).select_from(AuditLog).where(AuditLog.action == "scrobbling.disconnect")
    assert db.scalar(gone) == 1


def test_a_server_of_your_own_is_reached_only_where_the_administrator_allows(
    admin: ApiClient, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    def connect(address: str) -> httpx.Response:
        return admin.post(f"{API}/listenbrainz", json={"token": "token-of-ana", "address": address})  # type: ignore[no-any-return]

    r = connect("https://maloja.example/apis/listenbrainz/1/")
    assert r.status_code == 201, r.text
    assert (r.json()["server"], r.json()["name"]) == (
        "https://maloja.example/apis/listenbrainz",
        "maloja.example",
    )
    for address in ("http://nas.lan:42010/apis/listenbrainz", "http://maloja.example", "ftp://maloja.example",
                    "https://inside.example", "https://user:pass@maloja.example", "http://169.254.169.254"):  # fmt: skip
        r = connect(address)
        assert r.status_code == 422, address
        assert r.json()["error"]["details"]["fields"]["address"], address
    assert "administrator" in connect("http://nas.lan:42010").json()["error"]["message"]
    r = admin.put("/api/v1/settings/scrobbling", json={"allow_private_networks": True})
    assert r.status_code == 200, r.text
    assert connect("http://nas.lan:42010/apis/listenbrainz").status_code == 201
    assert connect("https://inside.example").status_code == 422  # this machine itself: never
    # both get the same play; neither is ListenBrainz
    earlier(db, user, dispatched, fake)
    play(db, user, track)
    work(dispatched)
    assert fake.titles("maloja.example") == fake.titles("nas.lan") == ["Roads"] and fake.titles(LB) == []
    # allowing it was taken back: nothing more goes there, and it isn't lost
    admin.put("/api/v1/settings/scrobbling", json={"allow_private_networks": False})
    play(db, user, track, ago(minutes=30))
    work(dispatched)
    assert len(fake.titles("nas.lan")) == 1 and len(fake.titles("maloja.example")) == 2
    nas = next(a for a in admin.get(API).json()["accounts"] if a["name"] == "nas.lan")
    assert (nas["state"], nas["problem_code"], nas["waiting"]) == ("retrying", "address_not_allowed", 1)


def test_connecting_last_fm_through_its_own_page(
    admin: ApiClient, fake: FakeServices, user: User, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def start(origin: str) -> httpx.Response:
        return admin.post(f"{API}/lastfm/authorize", headers={"Origin": origin})  # type: ignore[no-any-return]

    def callback_of(response: httpx.Response) -> str:
        return httpx.QueryParams(httpx.URL(response.json()["authorize_url"]).query)["cb"]

    r = start("http://testserver")
    assert r.status_code == 422 and "administrator" in r.json()["error"]["message"]
    monkeypatch.setattr(get_settings(), "lastfm_api_key", KEY)
    monkeypatch.setattr(get_settings(), "lastfm_api_secret", SecretStr(SECRET))
    assert next(s for s in admin.get(API).json()["services"] if s["id"] == "lastfm")["available"]
    r = start("http://testserver")
    assert r.json()["authorize_url"].startswith("https://www.last.fm/api/auth/?") and SECRET not in r.text
    back = callback_of(r)
    assert back.startswith("http://testserver/api/v1/scrobbling/lastfm/callback?state=")
    # a made-up state does nothing
    r = admin.get("/api/v1/scrobbling/lastfm/callback?state=x&token=signin-token", follow_redirects=False)
    assert r.status_code == 303 and "lastfm=error" in r.headers["location"]
    r = admin.get(f"{back}&token=signin-token", follow_redirects=False)
    assert r.headers["location"] == "/settings/integrations/scrobbling?lastfm=connected"
    row = account_of(db, user, "lastfm")
    assert (row.external_user, row.status) == ("Ana_FM", "connected")
    assert b"session-ana" not in row.credentials_encrypted
    # once only
    r = admin.get(f"{back}&token=signin-token", follow_redirects=False)
    assert "lastfm=error" in r.headers["location"]
    assert db.scalar(select(func.count()).select_from(ScrobbleAccount)) == 1
    # the address to come back to is this server's: the browser's own when it's the host asked, else the configured one
    monkeypatch.setattr(get_settings(), "public_url", "https://testserver.example")
    from sonara.services.scrobble import accounts

    evil = accounts.start_lastfm(db, user, origin="https://evil.example", host="testserver")
    assert "evil" not in evil and "testserver.example" in evil


def test_the_sign_in_belongs_to_who_started_it(
    admin: ApiClient, fake: FakeServices, lastfm_keys: None, db: Session, app: Any
) -> None:
    r = admin.post(f"{API}/lastfm/authorize", headers={"Origin": "http://testserver"})
    back = httpx.QueryParams(httpx.URL(r.json()["authorize_url"]).query)["cb"]
    with TestClient(app, base_url="http://testserver") as other:
        r = other.get(f"{back}&token=signin-token", follow_redirects=False)
        assert r.headers["location"].startswith("/login")
        ben = _person(admin, other, "ben")
        r = ben.get(f"{back}&token=signin-token", follow_redirects=False)
        assert "someone%20else" in r.headers["location"]
    assert db.scalar(select(func.count()).select_from(ScrobbleAccount)) == 0


def _person(admin: ApiClient, client: TestClient, name: str) -> ApiClient:
    r = admin.post("/api/v1/users", json={"username": name, "password": "correct horse battery", "roles": ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    return login(client, name, "correct horse battery")


def test_accounts_are_private_and_keys_stay_out(admin: ApiClient, ana: ScrobbleAccount, app: Any) -> None:
    with TestClient(app, base_url="http://testserver") as other:
        ben = _person(admin, other, "ben")
        assert ben.get(API).json()["accounts"] == []
        for method, path, body in (("patch", "", {"paused": True}), ("post", "/check", {}), ("post", "/retry", {}),
                                   ("get", "/not-sent", None), ("delete", "", None)):  # fmt: skip
            extra = {"json": body} if body is not None else {}
            r = getattr(ben, method)(f"{API}/accounts/{ana.id}{path}", **extra)
            assert r.status_code == 404, path
    r = admin.post("/api/v1/me/api-keys", json={"name": "k", "scopes": ["library:read", "library:write"]})
    assert r.status_code == 201, r.text
    secret = r.json().get("token") or r.json()["key"]
    with TestClient(app, base_url="http://testserver") as bare:
        for path in (API, f"{API}/accounts/{ana.id}/not-sent"):
            r = bare.get(path, headers={"Authorization": f"Bearer {secret}"})
            assert r.status_code == 403, r.text


# --- what is queued -----------------------------------------------------------------------------------------------


def test_a_finished_play_is_sent_once_with_its_exact_start(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    from sonara.services.scrobble import sender

    at = ago(minutes=3)  # still inside the track: "playing now" makes sense
    event = play(db, user, track, at, played_ms=15_000, final=False)
    work(dispatched)
    assert [x.title for x in fake.playing] == ["Roads"] and fake.listens == []  # playing now, not a play yet
    play(db, user, track, at, played_ms=120_000, event=event, final=False)
    assert not [t for t in dispatched if t[0].startswith("scrobble.")] and items(db) == []
    play(db, user, track, at, played_ms=170_000, event=event)
    play(db, user, track, at, played_ms=170_000, event=event)  # the final report again
    work(dispatched)
    (listen,) = fake.listens
    assert (listen.user, listen.at, listen.artist, listen.title) == (
        "ana", int(at.timestamp()), "Portishead", "Roads")  # fmt: skip
    info = listen.metadata["additional_info"]
    assert listen.metadata["release_name"] == "Dummy" and info["duration_ms"] == 200_000
    assert info["media_player"] == info["submission_client"] == "Sonara"
    (row,) = items(db)
    assert (row.status, row.payload, row.event_id) == ("sent", {}, event)
    body = admin.get(API).json()["accounts"][0]
    assert (body["sent"], body["waiting"], body["not_sent"], body["state"]) == (1, 0, 0, "ok")
    assert body["last_sent_at"]
    # whatever starts it again: nothing is sent twice
    sender.tick()
    for _ in range(3):
        sender.run(ana.id)
    work(dispatched)
    assert len(fake.listens) == 1


def test_skips_and_short_plays_are_not_scrobbled(
    ana: ScrobbleAccount, fm: ScrobbleAccount, fake: FakeServices, user: User, db: Session, dispatched: Dispatched
) -> None:  # fmt: skip
    long_track = make_track(db, "Long", duration_ms=600_000)
    short = make_track(db, "Interlude", duration_ms=28_000)
    play(db, user, long_track, ago(minutes=60), played_ms=5_000)  # a skip
    play(db, user, long_track, ago(minutes=50), played_ms=60_000)  # counts in Sonara, not for them
    play(db, user, short, ago(minutes=40), played_ms=28_000)  # ListenBrainz takes it, Last.fm wants over 30 s
    play(db, user, long_track, ago(minutes=30), played_ms=240_000)
    work(dispatched)
    assert fake.titles(LB) == ["Interlude", "Long"]
    assert fake.titles(LASTFM) == ["Long"]


def test_switches_decide_per_account(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    rude = make_track(db, "Rude", explicit=True)
    minutes = 200

    def titles_after(**switches: bool) -> list[str]:
        nonlocal minutes
        r = admin.patch(f"{API}/accounts/{ana.id}", json=switches)
        assert r.status_code == 200, r.text
        db.expire_all()
        fake.listens.clear()
        minutes -= 20
        play(db, user, track, ago(minutes=minutes), device_label="Symfonium")
        play(db, user, rude, ago(minutes=minutes - 5))
        work(dispatched)
        return fake.titles()

    assert titles_after() == ["Rude"]  # plays of Subsonic apps: off by default, the apps send them
    assert titles_after(include_subsonic=True) == ["Roads", "Rude"]
    assert titles_after(include_explicit=False) == ["Roads"]
    assert titles_after(include_explicit=True, paused=True) == []
    assert titles_after(paused=False) == [
        "Roads",
        "Rude",
    ]  # what was played during the pause isn't sent later
    assert admin.patch(f"{API}/accounts/{ana.id}", json={"token": "x"}).status_code == 422


def test_a_play_that_goes_on_elsewhere_is_sent_once(
    ana: ScrobbleAccount, fake: FakeServices, user: User, db: Session, dispatched: Dispatched
) -> None:
    """From the phone to the computer: one play with the first part's start, also when that part alone was too short for
    the service, and never a second one when the first part was long enough already."""
    song = make_track(db, "Long", duration_ms=300_000)
    for at, phone, computer in ((ago(minutes=50), 60_000, 230_000), (ago(minutes=30), 200_000, 90_000)):
        fake.listens.clear()
        first = play(db, user, song, at, played_ms=phone, interrupted=True, schema_version=2)
        work(dispatched)
        assert fake.titles() == (["Long"] if phone > 150_000 else [])
        play(
            db,
            user,
            song,
            at + timedelta(milliseconds=phone),
            played_ms=computer,
            continues=first,
            schema_version=2,
        )
        work(dispatched)
        assert [(x.title, x.at) for x in fake.listens] == [("Long", int(at.timestamp()))]


def test_a_first_part_that_arrives_last_completes_the_play(
    ana: ScrobbleAccount, fake: FakeServices, user: User, db: Session, dispatched: Dispatched
) -> None:
    """The phone was offline: the computer's part alone was too short."""
    song, at = make_track(db, "Long", duration_ms=300_000), ago(minutes=20)
    play(db, user, song, at + timedelta(minutes=2), played_ms=100_000, continues="phone", schema_version=2)
    work(dispatched)
    assert fake.listens == []
    play(db, user, song, at, played_ms=120_000, event="phone", interrupted=True, schema_version=2)
    work(dispatched)
    assert [(x.title, x.at) for x in fake.listens] == [("Long", int(at.timestamp()))]


def test_a_play_whose_player_went_silent_is_sent_when_it_is_closed(
    ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    """A closed tab never says the play is over."""
    at = ago(hours=8)
    event = play(db, user, track, at, final=False, schema_version=2)
    work(dispatched)
    assert fake.listens == []
    db.execute(update(ListeningEvent).where(ListeningEvent.client_event_id == event)
               .values(reported_at=at + timedelta(minutes=4)))  # fmt: skip
    db.commit()
    assert playback_close_open(db) == 1
    work(dispatched)
    assert [(x.title, x.at) for x in fake.listens] == [("Roads", int(at.timestamp()))]


def test_a_paused_account_keeps_what_waited(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    from sonara.services.scrobble import sender

    play(db, user, track)  # queued, not sent yet
    admin.patch(f"{API}/accounts/{ana.id}", json={"paused": True})
    work(dispatched)
    sender.tick()
    work(dispatched)
    assert fake.listens == [] and admin.get(API).json()["accounts"][0]["waiting"] == 1
    admin.patch(f"{API}/accounts/{ana.id}", json={"paused": False})
    work(dispatched)
    assert fake.titles() == ["Roads"]


def test_private_sessions_stay_private(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    person = db.get_one(User, user.id)
    private_sessions.changed(db, user.id, utcnow() + timedelta(hours=1))
    db.commit()
    at = utcnow() + timedelta(milliseconds=50)  # a moment into the private session

    def report(final: bool) -> None:
        scrobble.enqueue(db, person, scrobble.Play("private-one", track.id, at, 190_000, final, counted=True, first=True))  # fmt: skip
        db.commit()
        work(dispatched)

    report(False)
    report(True)
    assert fake.playing == [] and fake.listens == [] and items(db) == []
    admin.patch(f"{API}/accounts/{ana.id}", json={"include_private": True})
    db.expire_all()
    report(False)
    report(True)
    assert fake.titles() == ["Roads"] and len(fake.playing) == 1


def test_with_sonaras_history_off_only_who_wants_it_is_scrobbled(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    db.get_one(User, user.id).history_enabled = False
    db.commit()
    play(db, user, track, ago(minutes=60))
    work(dispatched)
    assert fake.listens == [] and not admin.get(API).json()["share_while_history_off"]
    assert admin.patch(API, json={"share_while_history_off": True}).json()["share_while_history_off"]
    db.expire_all()
    at = ago(minutes=3)
    event = play(db, user, track, at, played_ms=10_000, final=False)
    play(db, user, track, at, played_ms=40_000, event=event, final=False)
    play(db, user, track, at, played_ms=999_999_999, event=event)
    play(db, user, track, at + timedelta(seconds=20))  # another device reports the same listening
    play(db, user, track, ago(minutes=30), played_ms=20_000)  # a skip
    # more than the clock allows: one minute isn't half of it
    play(db, user, make_track(db, "Later"), ago(minutes=1), played_ms=999_999_999)
    work(dispatched)
    assert [(x.title, x.at) for x in fake.listens] == [("Roads", int(at.timestamp()))]
    assert len(fake.playing) == 1  # once per play
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == 0  # and Sonara still keeps nothing


def test_plays_from_before_connecting_stay_here(
    admin: ApiClient, fake: FakeServices, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    admin.post(f"{API}/listenbrainz", json={"token": "token-of-ana"})
    play(db, user, track, ago(minutes=10))  # started before, its last report comes after
    work(dispatched)
    assert fake.listens == [] and items(db) == []


def test_a_broken_scrobbler_never_costs_the_play(
    ana: ScrobbleAccount, user: User, track: Track, db: Session, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    from sonara.services.scrobble import queue

    def broken(*_: Any, **__: Any) -> None:
        db.execute(text("SELECT no_such_column"))  # fails in the database, inside the play's transaction

    monkeypatch.setattr(queue, "_queue_play", broken)
    with caplog.at_level(logging.DEBUG, logger="sonara"):
        event = play(db, user, track)
    row = db.scalars(select(ListeningEvent).where(ListeningEvent.client_event_id == event)).one()
    assert row.counted and row.ended_at is not None
    assert "couldn't be handed to scrobbling" in caplog.text
    assert "Roads" not in str([vars(r) for r in caplog.records])
    monkeypatch.setattr(queue, "_accounts", broken)
    playback.set_favorite(db, user, "track", track.id, True)
    db.commit()
    assert playback.record_event(db, user, client_event_id="again", track_id=track.id, started_at=ago(minutes=30),
                                 played_ms=190_000, final=True).counted  # fmt: skip


def test_last_fm_gets_the_first_artist_and_tracks_without_one_are_refused_here(
    admin: ApiClient, ana: ScrobbleAccount, fm: ScrobbleAccount, fake: FakeServices, user: User, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    both = make_track(db, "Duet", artist="Ana")
    second = make_artist(db, "Ben")
    db.add(TrackArtist(track_id=both.id, artist_id=second.id, role="primary", position=1))
    db.commit()
    nobody = make_track(db, "Field recording", artist="Unknown Artist")
    play(db, user, both, ago(minutes=40))
    play(db, user, nobody, ago(minutes=30))
    work(dispatched)
    assert {(x.host, x.artist) for x in fake.listens} == {(LB, "Ana, Ben"), (LASTFM, "Ana")}
    account = next(a for a in admin.get(API).json()["accounts"] if a["service"] == "lastfm")
    (left,) = admin.get(f"{API}/accounts/{account['id']}/not-sent").json()
    assert (left["title"], left["artist"], left["reason_code"]) == ("Field recording", None, "no_artist")
    assert left["reason"] == "The track has no artist, and Last.fm needs one."


# --- loved tracks -------------------------------------------------------------------------------------------------


def test_loved_tracks_only_with_the_switch_and_where_the_service_allows(
    admin: ApiClient, ana: ScrobbleAccount, fm: ScrobbleAccount, fake: FakeServices, user: User, track: Track,
    db: Session, dispatched: Dispatched,
) -> None:  # fmt: skip
    mbid = uuid.uuid4()
    db.execute(update(Track).where(Track.id == track.id).values(musicbrainz_recording_id=mbid))
    db.commit()
    other = make_track(db, "No ID")

    def like(row: Track, liked: bool) -> None:
        playback.set_favorite(db, db.get_one(User, user.id), "track", row.id, liked)
        db.commit()
        work(dispatched)

    like(track, True)
    assert fake.loves == []
    for account in (ana, fm):
        r = admin.patch(f"{API}/accounts/{account.id}", json={"sync_loved": True})
        assert r.status_code == 200
    db.expire_all()
    like(track, False)
    like(other, True)
    like(track, False)  # it already isn't: nothing to say
    assert fake.loves == [(LB, "ana", str(mbid), 0)]
    left = {a["service"]: admin.get(f"{API}/accounts/{a['id']}/not-sent").json()
            for a in admin.get(API).json()["accounts"]}  # fmt: skip
    assert [(x["kind"], x["title"], x["reason_code"]) for x in left["listenbrainz"]] == [
        ("love", "No ID", "no_musicbrainz_id")]  # fmt: skip
    assert {x["reason_code"] for x in left["lastfm"]} == {"pro_required"}
    # off again: what waited or wasn't taken goes
    admin.patch(f"{API}/accounts/{fm.id}", json={"sync_loved": False})
    assert admin.get(f"{API}/accounts/{fm.id}/not-sent").json() == []


# --- what takes queued plays away ---------------------------------------------------------------------------------


def test_deleting_history_takes_what_waits(
    admin: ApiClient, ana: ScrobbleAccount, fake: FakeServices, user: User, track: Track, db: Session,
    dispatched: Dispatched,
) -> None:  # fmt: skip
    open_at = ago(minutes=3)
    unfinished = play(db, user, track, open_at, played_ms=60_000, final=False)
    play(db, user, track, ago(minutes=60))
    assert len(items(db)) == 1
    assert privacy.delete_history(db, db.get_one(User, user.id)) == 2
    db.commit()
    assert items(db) == []
    play(db, user, track, open_at, event=unfinished)  # the rest of a play that was deleted
    work(dispatched)
    assert fake.listens == []


def test_single_plays_can_be_forgotten(
    ana: ScrobbleAccount, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    other = make_track(db, "Other")
    first = play(db, user, track, ago(minutes=60))
    play(db, user, track, ago(minutes=40))
    play(db, user, other, ago(minutes=20))
    assert scrobble.tracks_forgotten(db, user.id, event_ids=[first]) == 1
    assert scrobble.tracks_forgotten(db, user.id) == 0
    assert scrobble.tracks_forgotten(db, user.id, track_ids=[track.id]) == 1
    db.commit()
    assert [i.track_id for i in items(db)] == [other.id]


def test_turning_a_service_off_takes_what_waits_for_it(
    admin: ApiClient, ana: ScrobbleAccount, fm: ScrobbleAccount, fake: FakeServices, user: User, track: Track,
    db: Session, dispatched: Dispatched,
) -> None:  # fmt: skip
    play(db, user, track, ago(minutes=60))
    assert admin.put("/api/v1/settings/scrobbling", json={"lastfm": False}).status_code == 200
    play(db, user, track, ago(minutes=30))
    work(dispatched)
    assert fake.titles(LB) == ["Roads", "Roads"] and fake.titles(LASTFM) == []
    states = {a["service"]: (a["state"], a["waiting"]) for a in admin.get(API).json()["accounts"]}
    assert states == {"listenbrainz": ("ok", 0), "lastfm": ("off", 0)}
    assert admin.post(f"{API}/accounts/{fm.id}/check").status_code == 409
    admin.put("/api/v1/settings/scrobbling", json={"enabled": False})
    play(db, user, track, ago(minutes=10))
    work(dispatched)
    assert len(fake.titles(LB)) == 2
    assert not admin.get(API).json()["enabled"]


def test_the_export_has_everything_but_the_token_and_the_account_takes_all_with_it(
    ana: ScrobbleAccount, user: User, track: Track, db: Session, dispatched: Dispatched
) -> None:
    play(db, user, track)
    exported = "".join(privacy.export(db, user.id))
    (account,) = json.loads(exported)["scrobbling"]["accounts"]
    assert account["account"] == "ana" and account["queue"][0]["title"] == "Roads"
    assert "token-of-ana" not in exported and ana.credentials_encrypted.decode() not in exported
    db.delete(db.get_one(User, user.id))
    db.commit()
    assert db.scalar(select(func.count()).select_from(ScrobbleAccount)) == 0
    assert db.scalar(select(func.count()).select_from(ScrobbleItem)) == 0
