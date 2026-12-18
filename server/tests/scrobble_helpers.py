"""Fake ListenBrainz, Maloja and Last.fm for the scrobbling tests: they check what they're sent like the real ones
(token, signature, limits, required fields), keep what they accept, and can be told to fail in the ways services fail.
Nothing is contacted."""

from __future__ import annotations

import hashlib
import json
import socket
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.models import ScrobbleAccount, ScrobbleItem, Track, User
from sonara.services import playback
from sonara.services.play_reports import PlayReport
from tests.helpers import ApiClient, complete_setup
from tests.timemachine_helpers import make_track

LB = "api.listenbrainz.org"
LASTFM = "ws.audioscrobbler.com"
KEY, SECRET = "lastfm-test-key", "lastfm-test-secret"
ADDRESSES = {LB: "93.184.216.34", LASTFM: "93.184.216.35", "maloja.example": "93.184.216.36", "nas.lan": "192.168.1.20",
             "inside.example": "127.0.0.1"}  # fmt: skip

LOST = "lost"  # the service took it, but the answer never arrived
DOWN = "down"  # no connection

Answer = int | str | dict[str, Any] | Callable[[httpx.Request], httpx.Response]


@dataclass
class Listen:
    host: str
    user: str
    at: int
    artist: str
    title: str
    metadata: dict[str, Any] = field(default_factory=dict)


class FakeServices:
    def __init__(self) -> None:
        self.tokens = {"token-of-ana": "ana", "token-of-ben": "ben"}  # ListenBrainz and compatible servers
        self.sessions = {"session-ana": "Ana_FM"}  # Last.fm
        self.signins = {"signin-token": ("Ana_FM", "session-ana")}
        self.listens: list[Listen] = []  # every play that arrived, twice if it came twice
        self.playing: list[Listen] = []
        self.loves: list[tuple[str, str, str, int]] = []  # host, user, recording or title, score
        self.requests: list[tuple[str, str, Any]] = []  # host, method or path, body
        self.answers: list[Answer] = []  # the next submissions get these instead, in order
        self.invalid: set[str] = set()  # titles ListenBrainz refuses
        self.ignored: dict[str, int] = {}  # title → Last.fm's ignoredMessage code
        self.pro = False  # whether the owner of the Last.fm key has Pro
        self.key_error: int | None = None  # Last.fm answers everything with this error
        self.headers: dict[str, str] = {}
        self.renamed: dict[str, tuple[str, str]] = {}  # title → (artist, title) the services show instead

    # -- plumbing --

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        if host not in ADDRESSES:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ADDRESSES[host], port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.headers["host"].split(":")[0]
        if host == LASTFM:
            return self._lastfm(request)
        if host in (LB, "maloja.example", "nas.lan"):
            return self._listenbrainz(host, request)
        raise AssertionError(f"unexpected host {host}")

    def _scripted(self, request: httpx.Request, take: Callable[[], httpx.Response]) -> httpx.Response:
        if not self.answers:
            return take()
        answer = self.answers.pop(0)
        if answer == DOWN:
            raise httpx.ConnectError("refused", request=request)
        if answer == LOST:
            take()
            raise httpx.ReadTimeout("timed out", request=request)
        if isinstance(answer, int):
            return httpx.Response(answer, json={"code": answer, "error": "no"}, headers=self.headers)
        if isinstance(answer, dict):
            return httpx.Response(200, json=answer)
        assert callable(answer)
        return answer(request)

    # -- ListenBrainz and servers like it --

    def _listenbrainz(self, host: str, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        payload = json.loads(request.content) if request.content else None
        self.requests.append((host, path, payload))
        if path.startswith("/1/user/"):
            return self._history(host, path, dict(request.url.params))
        assert request.headers["user-agent"].startswith("Sonara/")
        token = request.headers["authorization"].removeprefix("Token ")
        user = self.tokens.get(token)
        if path.endswith("/1/validate-token"):
            if user is None:
                return httpx.Response(200, json={"code": 200, "message": "Token invalid.", "valid": False})
            return httpx.Response(200, json={"code": 200, "message": "ok", "valid": True, "user_name": user})
        if user is None:
            return httpx.Response(401, json={"code": 401, "error": "Invalid authorization token."})
        if path.endswith("/1/feedback/recording-feedback"):
            return self._scripted(request, lambda: self._feedback(host, user, payload))
        assert path.endswith("/1/submit-listens"), path
        if payload["listen_type"] == "playing_now":
            (one,) = payload["payload"]
            assert "listened_at" not in one
            self.playing.append(self._listen(host, user, one))
            return httpx.Response(200, json={"status": "ok"})
        return self._scripted(request, lambda: self._submit(host, user, payload))

    def _shown(self, listen: Listen) -> tuple[str, str]:
        return self.renamed.get(listen.title, (listen.artist, listen.title))

    def _history(self, host: str, path: str, params: dict[str, str]) -> httpx.Response:
        """A person's listens, public, the newest first (what Migration reads)."""
        _, _, _, user, what = path.split("/")
        mine = sorted((x for x in self.listens if x.host == host and x.user == user), key=lambda x: -x.at)
        if what == "listen-count":
            return httpx.Response(200, json={"payload": {"count": len(mine)}})
        mine = [x for x in mine if int(params.get("min_ts", 0)) < x.at < int(params.get("max_ts", 2**40))]
        return httpx.Response(200, json={"payload": {"count": len(mine), "listens": [
            {"listened_at": x.at, "recording_msid": str(uuid.uuid5(uuid.NAMESPACE_URL, x.title)),
             "track_metadata": {"artist_name": self._shown(x)[0], "track_name": self._shown(x)[1],
                                "additional_info": x.metadata.get("additional_info", {})}} for x in mine]}})  # fmt: skip

    @staticmethod
    def _listen(host: str, user: str, one: dict[str, Any]) -> Listen:
        meta = one["track_metadata"]
        assert meta["artist_name"] and meta["track_name"]
        assert None not in meta.values() and None not in meta["additional_info"].values()
        return Listen(host, user, one.get("listened_at", 0), meta["artist_name"], meta["track_name"], meta)

    def _submit(self, host: str, user: str, payload: dict[str, Any]) -> httpx.Response:
        listens = [self._listen(host, user, one) for one in payload["payload"]]
        assert 1 <= len(listens) <= 1000
        assert payload["listen_type"] == ("single" if len(listens) == 1 else "import")
        assert all(isinstance(x.at, int) and x.at > 0 for x in listens)
        if any(x.title in self.invalid for x in listens):
            return httpx.Response(400, json={"code": 400, "error": "a listen isn't valid"})
        have = {(x.host, x.user, x.at) for x in self.listens}
        if host == "maloja.example" and any((host, user, x.at) in have for x in listens):
            return httpx.Response(409, json={"error": {"type": "duplicate_timestamp"}})
        self.listens += listens
        return httpx.Response(200, json={"status": "ok"}, headers=self.headers)

    def _feedback(self, host: str, user: str, payload: dict[str, Any]) -> httpx.Response:
        self.loves.append((host, user, payload["recording_mbid"], payload["score"]))
        return httpx.Response(200, json={"status": "ok"})

    # -- Last.fm --

    def _lastfm(self, request: httpx.Request) -> httpx.Response:
        raw = request.content.decode() if request.method == "POST" else request.url.query.decode()
        params = dict(parse_qsl(raw, keep_blank_values=True))
        method = params["method"]
        self.requests.append((LASTFM, method, dict(params)))
        if self.key_error is not None:
            return self._error(self.key_error)
        assert params["api_key"] == KEY and params["format"] == "json"
        if method == "user.getinfo":
            return httpx.Response(200, json={"user": {"name": params["user"], "playcount": "1"}})
        if method.lower() == "user.getrecenttracks":
            return self._recent(params) if self.pro else self._error(33)
        given = params.pop("api_sig")
        text = "".join(f"{k}{v}" for k, v in sorted(params.items()) if k != "format")
        assert given == hashlib.md5((text + SECRET).encode(), usedforsecurity=False).hexdigest(), "signature"
        if method == "auth.getSession":
            found = self.signins.pop(params["token"], None)
            if found is None:
                return self._error(14)
            return httpx.Response(200, json={"session": {"name": found[0], "key": found[1], "subscriber": 0}})
        user = self.sessions.get(params["sk"])
        if user is None:
            return self._error(9)
        if method == "track.updateNowPlaying":
            self.playing.append(Listen(LASTFM, user, 0, params["artist"], params["track"], params))
            return httpx.Response(200, json={"nowplaying": {}})
        if method in ("track.love", "track.unlove"):
            if not self.pro:
                return self._error(33)
            self.loves.append((LASTFM, user, params["track"], 1 if method == "track.love" else 0))
            return httpx.Response(200, json={})
        assert method == "track.scrobble"
        return self._scripted(request, lambda: self._scrobble(user, params))

    @staticmethod
    def _error(number: int) -> httpx.Response:
        return httpx.Response(
            403 if number in (4, 9, 10, 26) else 400, json={"error": number, "message": "no"}
        )

    def _scrobble(self, user: str, params: dict[str, str]) -> httpx.Response:
        count = sum(1 for k in params if k.startswith("artist["))
        assert 1 <= count <= 50
        out = []
        for i in range(count):
            title = params[f"track[{i}]"]
            code = self.ignored.get(title, 0)
            if not code:
                self.listens.append(Listen(LASTFM, user, int(params[f"timestamp[{i}]"]), params[f"artist[{i}]"], title,
                                           {k.split("[")[0]: v for k, v in params.items() if k.endswith(f"[{i}]")}))  # fmt: skip
            out.append({"track": {"corrected": "0", "#text": title}, "timestamp": params[f"timestamp[{i}]"],
                        "ignoredMessage": {"code": str(code), "#text": ""}})  # fmt: skip
        accepted = sum(1 for o in out if o["ignoredMessage"]["code"] == "0")  # type: ignore[index]
        return httpx.Response(200, json={"scrobbles": {
            "scrobble": out[0] if count == 1 else out,
            "@attr": {"accepted": accepted, "ignored": count - accepted}}})  # fmt: skip

    def _recent(self, params: dict[str, str]) -> httpx.Response:
        found = [x for x in self.listens if x.host == LASTFM and x.user.lower() == params["user"].lower()
                 and int(params.get("from", 0)) <= x.at <= int(params.get("to", 2**40))]  # fmt: skip
        found.sort(key=lambda x: -x.at)
        return httpx.Response(200, json={"recenttracks": {
            "track": [{"name": self._shown(x)[1], "artist": {"#text": self._shown(x)[0]}, "date": {"uts": str(x.at)}}
                      for x in found],
            "@attr": {"page": "1", "totalPages": "1", "total": str(len(found))}}})  # fmt: skip

    # -- what tests ask --

    def titles(self, host: str = LB, user: str | None = None) -> list[str]:
        return [x.title for x in self.listens if x.host == host and (user is None or x.user == user)]

    def submissions(self, host: str = LB) -> int:
        """Requests that sent plays (not "playing now")."""
        return sum(1 for h, what, _ in self.requests
                   if h == host and (what.endswith("submit-listens") or what == "track.scrobble"))  # fmt: skip


def work(dispatched: list[tuple[str, dict[str, Any]]]) -> None:
    """Do what a worker would do with the scrobbling tasks queued so far (and the ones those queue)."""
    from sonara.worker import tasks_scrobble

    while mine := [t for t in dispatched if t[0].startswith("scrobble.")]:
        for task in mine:
            dispatched.remove(task)
        for name, kwargs in mine:
            if name == "scrobble.send":
                tasks_scrobble.scrobble_send(**kwargs)
            else:
                assert name == "scrobble.now_playing"
                tasks_scrobble.scrobble_now_playing(**kwargs)


def ago(**kwargs: float) -> datetime:
    """A start some time ago, with a fraction of a second as players send it."""
    return (utcnow() - timedelta(**kwargs)).replace(microsecond=437_000)


def play(db: Session, user: User, track: Track, at: datetime | None = None, *, played_ms: int = 190_000,
         event: str | None = None, final: bool = True, device_label: str | None = None,
         **report: Any) -> str:  # fmt: skip
    """One report of a play through the real path, committed. ``device_label``: a Subsonic app; ``report``: what newer
    players say beside it (``PlayReport``)."""
    if device_label:
        report.setdefault("client", f"subsonic:{device_label.lower()}")
    name = event or uuid.uuid4().hex
    playback.record_event(db, db.get_one(User, user.id), client_event_id=name, track_id=track.id,
                          started_at=at or ago(minutes=5), played_ms=played_ms, final=final,
                          device_label=device_label, report=PlayReport(**report) if report else None)  # fmt: skip
    db.commit()
    return name


def account_of(db: Session, user: User, service: str = "listenbrainz") -> ScrobbleAccount:
    db.expire_all()
    row = db.scalar(
        select(ScrobbleAccount).where(ScrobbleAccount.user_id == user.id, ScrobbleAccount.service == service)
    )
    assert row is not None
    return row


def items(db: Session, user: User | None = None) -> list[ScrobbleItem]:
    db.expire_all()
    query = select(ScrobbleItem).join(ScrobbleAccount).order_by(ScrobbleItem.started_at)
    if user is not None:
        query = query.where(ScrobbleAccount.user_id == user.id)
    return list(db.scalars(query))


# --- fixtures (test modules import the ones they use) ---------------------------------------------------------------

API = "/api/v1/scrobbling"
Dispatched = list[tuple[str, dict[str, Any]]]


@pytest.fixture(name="fake")
def _fake(monkeypatch: pytest.MonkeyPatch) -> FakeServices:
    """The services in place of the network."""
    services = FakeServices()
    monkeypatch.setattr(outbound, "resolver", services.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(services.handle))
    return services


@pytest.fixture(name="admin")
def _admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture(name="user")
def _user(admin: ApiClient, db: Session) -> User:
    return db.scalars(select(User).where(User.username == "admin")).one()


@pytest.fixture(name="track")
def _track(db: Session) -> Track:
    return make_track(db, "Roads", artist="Portishead", album="Dummy")


def earlier(db: Session, user: User, dispatched: Dispatched, fake: FakeServices) -> ScrobbleAccount:
    """As if the accounts had been connected yesterday: plays of the last hours are theirs. The newest one."""
    db.execute(update(ScrobbleAccount).values(plays_from=utcnow() - timedelta(days=1)))
    db.commit()
    dispatched.clear()
    fake.requests.clear()
    return db.scalars(select(ScrobbleAccount).where(ScrobbleAccount.user_id == user.id)
                      .order_by(ScrobbleAccount.created_at.desc()).limit(1)).one()  # fmt: skip


@pytest.fixture(name="ana")
def _ana(
    admin: ApiClient, fake: FakeServices, user: User, db: Session, dispatched: Dispatched
) -> ScrobbleAccount:
    """A connected ListenBrainz account."""
    r = admin.post(f"{API}/listenbrainz", json={"token": "token-of-ana"})
    assert r.status_code == 201, r.text
    return earlier(db, user, dispatched, fake)


@pytest.fixture(name="lastfm_keys")
def _lastfm_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "lastfm_api_key", KEY)
    monkeypatch.setattr(get_settings(), "lastfm_api_secret", SecretStr(SECRET))


@pytest.fixture(name="fm")
def _fm(
    admin: ApiClient, fake: FakeServices, lastfm_keys: None, user: User, db: Session, dispatched: Dispatched
) -> ScrobbleAccount:
    """A Last.fm account, connected the way a browser does it."""
    r = admin.post(f"{API}/lastfm/authorize", headers={"Origin": "http://testserver"})
    assert r.status_code == 200, r.text
    back = httpx.QueryParams(httpx.URL(r.json()["authorize_url"]).query)["cb"]
    r = admin.get(f"{back}&token=signin-token", follow_redirects=False)
    assert r.headers["location"].endswith("?lastfm=connected"), r.headers["location"]
    return earlier(db, user, dispatched, fake)
