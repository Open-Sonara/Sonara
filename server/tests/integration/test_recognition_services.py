"""Phase 23: the optional paid recognition services (AudD, ACRCloud) and identifying what a microphone hears."""

from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.services.analysis import service as analysis
from sonara.services.recognition import base, remote
from sonara.services.recognition import service as recognition
from tests.helpers import ApiClient, login
from tests.integration.test_recognition import (  # noqa: F401 - fixtures
    REC_MYSTERY,
    FakeAcoustID,
    fake_acoustid,
    job_for,
    lib,
    prints,
)

pytestmark = pytest.mark.integration

REC_WALTZ = "88888888-8888-4888-8888-888888888888"


class FakeServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, httpx.Request]] = []
        self.audd: dict[str, Any] = {"status": "success", "result": None}
        self.acr: dict[str, Any] = {"status": {"code": 1001, "msg": "No result"}}

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.audd.io":
            self.calls.append(("audd", request))
            return httpx.Response(200, json=self.audd)
        assert request.url.host == "identify-eu-west-1.acrcloud.com" and request.url.path == "/v1/identify"
        self.calls.append(("acrcloud", request))
        return httpx.Response(200, json=self.acr)


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> FakeServices:
    fake = FakeServices()
    monkeypatch.setattr(remote, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(remote, "clip_of", lambda path, duration_s, **kw: b"ID3clip-" + path.name.encode())
    monkeypatch.setattr(remote, "convert_recording", lambda data, filename: b"ID3mic-" + data[:8])
    cfg = get_settings()
    monkeypatch.setattr(cfg, "audd_api_token", SecretStr("audd-token"))
    monkeypatch.setattr(cfg, "acrcloud_host", "identify-eu-west-1.acrcloud.com")
    monkeypatch.setattr(cfg, "acrcloud_access_key", "acr-key")
    monkeypatch.setattr(cfg, "acrcloud_access_secret", SecretStr("acr-secret"))
    return fake


AUDD_WALTZ = {"status": "success", "result": {
    "artist": "Clara Moon feat. Ivo", "title": "Paper Waltz", "album": "Lanterns", "release_date": "2019-04-02",
    "song_link": "https://lis.tn/PaperWaltz",
    "musicbrainz": [{"id": REC_WALTZ, "length": 4100, "isrcs": ["GBXYZ1900001"]}],
    "spotify": {"external_ids": {"isrc": "GBXYZ1900001"}, "duration_ms": 4100},
}}  # fmt: skip


def test_audd_answers_are_read(services: FakeServices) -> None:
    services.audd = AUDD_WALTZ
    [found] = remote.AudDProvider().identify_clip(b"clip", reference_s=4.0)
    assert (found.title, found.artist, found.recording_id, found.link) == (
        "Paper Waltz", "Clara Moon feat. Ivo", REC_WALTZ, "https://lis.tn/PaperWaltz",
    )  # fmt: skip
    assert found.score == remote.AUDD_AGREES  # the length agrees with the file
    assert found.values == {"title": "Paper Waltz", "artists": ["Clara Moon"], "featured_artists": ["Ivo"],
                            "album": "Lanterns", "isrc": "GBXYZ1900001", "mb_recording_id": REC_WALTZ, "year": 2019}  # fmt: skip
    [(name, request)] = services.calls
    body = request.content
    assert name == "audd" and b'name="api_token"' in body and b"audd-token" in body and b"ID3" not in body[:0]
    assert b'name="file"; filename="clip.mp3"' in body and b"musicbrainz,spotify,apple_music" in body

    # Without a length match the match waits for review; an empty answer is no match; limits are "try later".
    [found] = remote.AudDProvider().identify_clip(b"clip", reference_s=None)
    assert found.score == remote.AUDD_SCORE
    services.audd = {"status": "success", "result": None}
    assert remote.AudDProvider().identify_clip(b"clip", reference_s=4.0) == []
    services.audd = {"status": "error", "error": {"error_code": 902, "error_message": "Limit reached"}}
    with pytest.raises(base.RecognitionUnavailable):
        remote.AudDProvider().identify_clip(b"clip", reference_s=4.0)
    services.audd = {"status": "error", "error": {"error_code": 900, "error_message": "Wrong token"}}
    with pytest.raises(base.RecognitionError, match="Wrong token"):
        remote.AudDProvider().identify_clip(b"clip", reference_s=4.0)


def test_acrcloud_requests_are_signed_and_answers_read(
    services: FakeServices, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote.time, "time", lambda: 1_700_000_000)
    services.acr = {"status": {"code": 0, "msg": "Success"}, "metadata": {"music": [{
        "title": "Paper Waltz", "artists": [{"name": "Clara Moon"}], "album": {"name": "Lanterns"}, "score": 100,
        "duration_ms": 60_000, "release_date": "2019-04-02", "external_ids": {"isrc": "GBXYZ1900001"},
        "external_metadata": {"musicbrainz": [{"track": {"id": REC_WALTZ}}]},
    }]}}  # fmt: skip
    [found] = remote.ACRCloudProvider().identify_clip(b"clip", reference_s=4.0)
    assert (found.title, found.artist, found.album, found.recording_id) == (
        "Paper Waltz",
        "Clara Moon",
        "Lanterns",
        REC_WALTZ,
    )
    assert found.score == pytest.approx(0.95 * 0.8)  # capped, and the 60-second edit isn't this 4-second file
    [(_, request)] = services.calls
    expected = base64.b64encode(hmac.new(b"acr-secret", b"POST\n/v1/identify\nacr-key\naudio\n1\n1700000000",
                                         hashlib.sha1).digest()).decode()  # fmt: skip
    for field, value in (("access_key", "acr-key"), ("data_type", "audio"), ("signature_version", "1"),
                         ("timestamp", "1700000000"), ("sample_bytes", "4"), ("signature", expected)):  # fmt: skip
        assert f'name="{field}"\r\n\r\n{value}\r\n'.encode() in request.content, field

    services.acr = {"status": {"code": 1001, "msg": "No result"}}
    assert remote.ACRCloudProvider().identify_clip(b"clip", reference_s=None) == []
    services.acr = {"status": {"code": 3014, "msg": "invalid signature"}}
    with pytest.raises(base.RecognitionError, match="access key or signature"):
        remote.ACRCloudProvider().identify_clip(b"clip", reference_s=None)
    services.acr = {"status": {"code": 3015, "msg": "QpS limit exceeded"}}
    with pytest.raises(base.RecognitionUnavailable):
        remote.ACRCloudProvider().identify_clip(b"clip", reference_s=None)


@pytest.mark.usefixtures("prints", "fake_acoustid")
def test_paid_services_are_asked_last_and_within_the_daily_limit(
    lib: ApiClient,  # noqa: F811 - fixture
    db: Session,
    services: FakeServices,
) -> None:
    cfg = lib.get("/api/v1/settings/recognition").json()
    assert (cfg["audd"], cfg["acrcloud"], cfg["paid_daily_limit"], cfg["microphone"]) == (
        True,
        True,
        100,
        True,
    )
    lib.put("/api/v1/settings/recognition", json={**cfg, "acrcloud": False, "paid_daily_limit": 1})
    services.audd = AUDD_WALTZ
    recognition.queue_unidentified(db)
    db.commit()
    analysis.run_pending()
    recognition.run_pending()

    # Conclusive local and AcoustID answers never reach AudD; only the inconclusive "mystery" file did (one clip).
    assert [name for name, _ in services.calls] == ["audd"]
    assert b"ID3clip-mystery.mp3" in services.calls[0][1].content
    # Its length agrees with the file and it leads AcoustID's guesses clearly, so it is applied.
    mystery = job_for(db, "mystery.mp3")
    assert mystery.status == "applied" and "audd" in mystery.providers
    assert lib.get(f"/api/v1/tracks/{mystery.track_id}").json()["title"] == "Paper Waltz"
    assert {c["provider"] for c in mystery.candidates} >= {"acoustid", "audd"}
    best = mystery.candidates[0]
    assert (best["provider"], best["title"], best["link"]) == (
        "audd",
        "Paper Waltz",
        "https://lis.tn/PaperWaltz",
    )
    assert any(c["recording_id"] == REC_MYSTERY for c in mystery.candidates)

    summary = lib.get("/api/v1/recognition/summary").json()
    assert summary["paid_used_today"] == 1 and summary["paid_daily_limit"] == 1
    assert {s["id"]: (s["configured"], s["enabled"]) for s in summary["services"]} == {
        "audd": (True, True), "acrcloud": (True, False)}  # fmt: skip

    # Over the limit, AudD isn't asked again today and the reason is recorded.
    recognition.queue_tracks(db, [mystery.track_id])
    db.commit()
    recognition.run_pending()
    db.expire_all()
    again = job_for(db, "mystery.mp3")
    assert len(services.calls) == 1 and "daily limit" in (again.error or "")


def test_microphone_recognition(
    lib: ApiClient,  # noqa: F811 - fixture
    client: TestClient,
    services: FakeServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording = {"audio": ("clip.webm", b"webm-recording-bytes", "audio/webm")}

    # A listener can use it; the clip goes to AudD first, then ACRCloud when AudD knows nothing.
    lib.post("/api/v1/users", json={"username": "liz", "password": "listener-password-1", "roles": ["user"]})
    liz = login(TestClient(client.app, base_url="http://testserver"), "liz", "listener-password-1")
    assert liz.get("/api/v1/recognition/listen").json() == {
        "available": True,
        "reason": None,
        "services": ["AudD", "ACRCloud"],
    }
    services.acr = {"status": {"code": 0, "msg": "Success"}, "metadata": {"music": [{
        "title": "Fine Song", "artists": [{"name": "Known Band"}], "score": 90, "external_ids": {"isrc": "QZABC2000001"},
    }]}}  # fmt: skip
    r = liz.post("/api/v1/recognition/listen", files=recording)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "matched" and body["providers"] == ["audd", "acrcloud"]
    [match] = body["matches"]
    assert (match["title"], match["artist"], match["isrc"], match["score"]) == (
        "Fine Song",
        "Known Band",
        "QZABC2000001",
        0.9,
    )
    assert match["library_track"]["title"] == "Fine Song"  # the library has it (by title and artist)
    assert [name for name, _ in services.calls] == ["audd", "acrcloud"]
    assert all(b"ID3mic-webm-rec" in request.content for _, request in services.calls)

    # Nothing found: an honest "no match"; the recording is never kept.
    services.acr = {"status": {"code": 1001, "msg": "No result"}}
    body = liz.post("/api/v1/recognition/listen", files=recording).json()
    assert body == {"status": "no_match", "matches": [], "providers": ["audd", "acrcloud"], "error": None}

    # Too big, switched off, or no service: refused with the reason.
    big = {"audio": ("clip.webm", b"x" * (remote.LISTEN_MAX_BYTES + 1), "audio/webm")}
    assert liz.post("/api/v1/recognition/listen", files=big).status_code == 422
    cfg = lib.get("/api/v1/settings/recognition").json()
    lib.put("/api/v1/settings/recognition", json={**cfg, "microphone": False})
    assert liz.get("/api/v1/recognition/listen").json()["available"] is False
    assert liz.post("/api/v1/recognition/listen", files=recording).status_code == 403
    lib.put("/api/v1/settings/recognition", json={**cfg, "microphone": True})
    monkeypatch.setattr(get_settings(), "audd_api_token", None)
    monkeypatch.setattr(get_settings(), "acrcloud_host", None)
    state = liz.get("/api/v1/recognition/listen").json()
    assert state["available"] is False and "AudD or ACRCloud" in state["reason"]
    r = liz.post("/api/v1/recognition/listen", files=recording)
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "unavailable"

    # Signed-out visitors can't use it.
    assert TestClient(client.app).post("/api/v1/recognition/listen", files=recording).status_code == 401


class FakeListener:
    """A recognition module granted recognition:audio."""

    def __init__(self, answer: list[base.Candidate]) -> None:
        self.id, self.name, self.audio, self.remote = (
            "module:io.github.open-sonara.shazam",
            "Shazam",
            True,
            True,
        )
        self.answer = answer
        self.heard: list[bytes] = []

    def enabled(self, cfg: Any) -> bool:
        return True

    def identify(self, db: Session, sample: base.Sample) -> list[base.Candidate]:
        return []

    def identify_clip(self, db: Session, clip: bytes, duration_s: float) -> list[base.Candidate]:
        self.heard.append(clip)
        return self.answer


def test_audio_modules_are_asked_before_paid_services(
    lib: ApiClient,  # noqa: F811 - fixture
    client: TestClient,
    services: FakeServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sonara.services.recognition import modules

    song = base.Candidate(provider="module:io.github.open-sonara.shazam", score=0.9, title="Fine Song",
                          artist="Known Band", values={"title": "Fine Song", "artists": ["Known Band"]},
                          link="https://www.shazam.com/track/1")  # fmt: skip
    listener = FakeListener([song])
    monkeypatch.setattr(modules, "recognizers", lambda db: [listener])
    state = lib.get("/api/v1/recognition/listen").json()
    assert state["available"] and state["services"] == ["Shazam", "AudD", "ACRCloud"]
    body = lib.post(
        "/api/v1/recognition/listen", files={"audio": ("clip.webm", b"webm-recording-bytes", "audio/webm")}
    ).json()
    assert (
        body["providers"] == ["module:io.github.open-sonara.shazam"] and services.calls == []
    )  # nothing paid
    assert body["matches"][0]["link"] == "https://www.shazam.com/track/1"
    assert body["matches"][0]["library_track"]["title"] == "Fine Song" and listener.heard == [
        b"ID3mic-webm-rec"
    ]

    # Without paid services, a module alone makes microphone recognition available; nothing at all says why not.
    monkeypatch.setattr(get_settings(), "audd_api_token", None)
    monkeypatch.setattr(get_settings(), "acrcloud_host", None)
    assert lib.get("/api/v1/recognition/listen").json() == {
        "available": True,
        "reason": None,
        "services": ["Shazam"],
    }
    monkeypatch.setattr(modules, "recognizers", lambda db: [])
    state = lib.get("/api/v1/recognition/listen").json()
    assert not state["available"] and "recognition module" in state["reason"]
