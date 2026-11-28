"""Phase 11: recognizing unidentified music, the permanent fingerprint database and duplicate tiers."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import (
    AudioFile,
    LibraryScan,
    RecordingFingerprint,
    Track,
    TrackEnrichment,
    TrackRecognition,
)
from sonara.providers.metadata import acoustid
from sonara.services.analysis import decode
from sonara.services.analysis import fingerprint as fp
from sonara.services.analysis import service as analysis
from sonara.services.library import duplicates, scanner
from sonara.services.metadata import enrichment
from sonara.services.recognition import base
from sonara.services.recognition import service as recognition
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.test_enrichment import REC_GLASS, fake_mb  # noqa: F401 - fixture

pytestmark = pytest.mark.integration

RNG = np.random.default_rng(11)


def _random() -> np.ndarray:
    return RNG.integers(0, 2**32, 900, dtype=np.uint64).astype(np.uint32)


def noisy(values: np.ndarray, flip: float, shift: int = 0) -> np.ndarray:
    mask = RNG.random((values.size, 32)) < flip
    flips = (mask * (1 << np.arange(32, dtype=np.uint64))).sum(axis=1).astype(np.uint32)
    out = values ^ flips
    return np.concatenate([_random()[:shift], out]) if shift else out


SONG, GLASSY, MYSTERY = _random(), _random(), _random()
REC_MYSTERY = "66666666-6666-4666-8666-666666666666"
REC_OTHER = "77777777-7777-4777-8777-777777777777"


class FakeAcoustID:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []
        self.mode = "ok"

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.acoustid.org" and request.method == "POST"
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.calls.append(form)
        if self.mode == "down":
            return httpx.Response(503)
        if self.mode == "bad_key":
            return httpx.Response(
                400, json={"status": "error", "error": {"code": 4, "message": "invalid API key"}}
            )
        results: list[dict[str, Any]] = []
        if form["fingerprint"] == "AQAAaudio_123456":
            results = [{"id": "a1", "score": 0.96, "recordings": [{
                "id": REC_GLASS, "title": "Glass Garden", "duration": 4,
                "artists": [{"id": "44444444-4444-4444-8444-444444444444", "name": "Kestrel"}],
                "releasegroups": [{"id": "rg-field", "title": "Field Notes", "type": "EP"}],
            }]}]  # fmt: skip
        elif form["fingerprint"] == "AQAAmystery":
            results = [
                {"id": "a2", "score": 0.72, "recordings": [{"id": REC_MYSTERY, "title": "Mystery Song", "duration": 4,
                                                             "artists": [{"name": "Band A"}]}]},
                {"id": "a3", "score": 0.7, "recordings": [{"id": REC_OTHER, "title": "Other Tune", "duration": 4,
                                                            "artists": [{"name": "Band B"}]}]},
            ]  # fmt: skip
        return httpx.Response(200, json={"status": "ok", "results": results})


@pytest.fixture
def fake_acoustid(monkeypatch: pytest.MonkeyPatch) -> FakeAcoustID:
    fake = FakeAcoustID()
    monkeypatch.setattr(acoustid, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(acoustid, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(acoustid.time, "sleep", lambda _s: None)
    monkeypatch.setattr(get_settings(), "acoustid_api_key", "test-acoustid-key")
    return fake


@pytest.fixture
def prints(monkeypatch: pytest.MonkeyPatch) -> dict[str, np.ndarray]:
    by_name = {"track01.mp3": SONG, "real.mp3": noisy(SONG, 0.02, shift=5), "audio_123456.mp3": GLASSY,
               "mystery.mp3": MYSTERY, "returning.mp3": noisy(GLASSY, 0.02)}  # fmt: skip
    seen: dict[str, np.ndarray] = {}

    def fake(path: Path) -> tuple[float, np.ndarray]:
        return 4.0, by_name.get(path.name) if path.name in by_name else seen.setdefault(path.name, _random())

    monkeypatch.setattr(fp, "fingerprint_file", fake)
    monkeypatch.setattr(fp, "compressed_fingerprint", lambda path: (4.0, "AQAA" + path.stem))
    monkeypatch.setattr(fp, "fpcalc_binary", lambda: "fpcalc")
    monkeypatch.setattr(decode, "ffmpeg_binary", lambda: None)
    return by_name


def build(root: Path) -> None:
    make_mp3(
        root / "untagged" / "track01.mp3",
        title=None,
        artist=None,
        album=None,
        track=None,
        year=None,
        seconds=4.0,
    )
    make_mp3(root / "tagged" / "real.mp3", title="Real Name", artist="Somebody", album="Hits", seconds=4.0)
    make_mp3(
        root / "misc" / "audio_123456.mp3",
        title="audio_123456",
        artist="Unknown Artist",
        album=None,
        seconds=4.0,
    )
    make_mp3(root / "misc" / "mystery.mp3", title="Mystery", artist=None, album=None, seconds=4.0)
    make_mp3(root / "named" / "fine.mp3", title="Fine Song", artist="Known Band", album="Album", seconds=4.0)


def scan_all(db: Session) -> None:
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session) -> ApiClient:
    build(music_dir)
    admin = complete_setup(client)
    r = admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": False})
    assert r.status_code == 201, r.text
    scan_all(db)
    return admin


def track_by_file(db: Session, name: str) -> Track:
    db.expire_all()
    track = db.scalar(select(Track).join(AudioFile, AudioFile.track_id == Track.id)
                      .where(AudioFile.relative_path.like(f"%{name}")))  # fmt: skip
    assert track is not None
    return track


def job_for(db: Session, name: str) -> TrackRecognition:
    track = track_by_file(db, name)
    job = db.scalar(select(TrackRecognition).where(TrackRecognition.track_id == track.id))
    assert job is not None
    return job


def test_junk_titles_agree_with_the_database(db: Session) -> None:
    junk = ["track01", "Track 01", "Audio_123456", "unknown_song", "01", "", "  - ", "deadbeef1234", "Piste 3",
            "untitled (2)", "REC_0042", "file.mp3"]  # fmt: skip
    real = ["Real Name", "Echo", "Northern Light (Live)", "Song for You", "Track of the Year", "1999 Remix",
            "Faded", "No"]  # fmt: skip
    for title in junk:
        assert base.junk_title(title), title
    for title in real:
        assert not base.junk_title(title), title
    for title in junk + real:
        assert db.scalar(text("SELECT :t ~* :p"), {"t": title, "p": base.JUNK_TITLE_PG}) is base.junk_title(
            title
        ), title


def test_acoustid_responses_are_parsed() -> None:
    results = acoustid.parse({"status": "ok", "results": [
        {"id": "x", "score": 0.5},
        {"id": "y", "score": 0.9, "recordings": [{"id": "r", "title": "T", "duration": 200.4, "artists": [
            {"id": "a", "name": "One", "joinphrase": " feat. "}, {"id": "b", "name": "Two"}],
            "releasegroups": [{"id": "g", "title": "Album", "type": "Album"}]}]},
    ]})  # fmt: skip
    assert [r.id for r in results] == ["y", "x"]
    assert results[0].recordings[0].artist == "One feat. Two" and results[0].recordings[0].duration_s == 200.4
    with pytest.raises(acoustid.AcoustIDError, match="invalid API key"):
        acoustid.parse({"status": "error", "error": {"code": 4, "message": "invalid API key"}})
    with pytest.raises(acoustid.Unavailable):
        acoustid.parse({"status": "error", "error": {"code": 14, "message": "rate limit"}})
    with pytest.raises(acoustid.AcoustIDError):
        acoustid.parse(["nope"])


@pytest.mark.usefixtures("fake_mb")
def test_unidentified_tracks_are_recognized(lib: ApiClient, db: Session, prints: dict[str, np.ndarray],
                                            fake_acoustid: FakeAcoustID,
                                            dispatched: list[Any]) -> None:  # fmt: skip
    # Unidentified: a file without tags, a generic title, an unknown artist. The tagged files are fine.
    assert recognition.queue_unidentified(db) == 3
    db.commit()
    reasons = {name: job_for(db, name).reason for name in ("track01.mp3", "audio_123456.mp3", "mystery.mp3")}
    assert reasons == {
        "track01.mp3": "untagged",
        "audio_123456.mp3": "generic_title",
        "mystery.mp3": "unknown_artist",
    }

    # Fingerprinting stores every file in the permanent database (with its checksum) and asks for recognition.
    result = analysis.run_pending()
    assert result["fingerprinted"] == 5
    assert ("recognition.run", {}) in dispatched
    assert db.scalar(select(func.count()).select_from(RecordingFingerprint)) == 5
    assert db.scalar(select(func.count()).select_from(AudioFile).where(AudioFile.content_hash.is_(None))) == 0

    result = recognition.run_pending()
    assert (result.get("applied"), result.get("review")) == (2, 1), result

    # The untagged copy is the tagged "Real Name" by fingerprint: identified locally, AcoustID not asked.
    copy = track_by_file(db, "track01.mp3")
    body = lib.get(f"/api/v1/tracks/{copy.id}").json()
    assert body["title"] == "Real Name" and [a["name"] for a in body["artists"]] == ["Somebody"]
    assert job_for(db, "track01.mp3").candidates[0]["provider"] == "local"
    assert {c["fingerprint"] for c in fake_acoustid.calls} == {"AQAAaudio_123456", "AQAAmystery"}
    assert all(c["client"] == "test-acoustid-key" and "duration" in c for c in fake_acoustid.calls)

    # AcoustID named the recording; MusicBrainz enrichment then fills in the release by that id.
    glass = track_by_file(db, "audio_123456.mp3")
    assert (glass.title, str(glass.musicbrainz_recording_id)) == ("Glass Garden", REC_GLASS)
    state = db.get(TrackEnrichment, (glass.id, "musicbrainz"))
    assert state is not None and state.status == "pending"
    assert ("metadata.enrich", {}) in dispatched
    stored = db.scalar(select(RecordingFingerprint).where(RecordingFingerprint.track_id == glass.id))
    assert (
        stored is not None and str(stored.musicbrainz_recording_id) == REC_GLASS and stored.confidence >= 0.9
    )
    enrichment.run_pending()
    assert lib.get(f"/api/v1/tracks/{glass.id}").json()["album"]["title"] == "Field Notes"

    summary = lib.get("/api/v1/recognition/summary").json()
    assert summary["jobs"]["applied"] == 2 and summary["needs_review"] == 1 and summary["unidentified"] == 1
    assert summary["fingerprints"]["total"] == 5 and summary["acoustid_configured"] is True
    notes = lib.get("/api/v1/notifications").json()["items"]
    assert any(n["title"] == "Unidentified music recognized" for n in notes)


@pytest.mark.usefixtures("fake_mb")
def test_review_apply_reject_and_bulk_approve(lib: ApiClient, client: TestClient, db: Session,
                                             prints: dict[str, np.ndarray], fake_acoustid: FakeAcoustID) -> None:  # fmt: skip
    analysis.run_pending()
    recognition.run_pending()
    waiting = lib.get("/api/v1/recognition", params={"status": "needs_review"}).json()
    assert waiting["total"] == 1
    item = waiting["items"][0]
    assert item["status"] == "review" and item["track"]["title"] == "Mystery"
    assert [c["title"] for c in item["candidates"]] == ["Mystery Song", "Other Tune"]  # too close to call

    bad = lib.post(f"/api/v1/recognition/{item['id']}/apply", json={"candidate": "recording:nope"})
    assert bad.status_code == 422
    r = lib.post(f"/api/v1/recognition/{item['id']}/apply", json={"candidate": item["candidates"][1]["key"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "applied" and r.json()["track"]["title"] == "Other Tune"

    # Asked again: reject keeps the track as it is and isn't retried automatically.
    mystery = track_by_file(db, "mystery.mp3")
    assert lib.post("/api/v1/recognition/queue", json={"track_ids": [str(mystery.id)]}).json() == {
        "queued": 1
    }
    recognition.run_pending()
    assert lib.post(f"/api/v1/recognition/{item['id']}/reject").json()["status"] == "rejected"
    recognition.run_pending()
    assert job_for(db, "mystery.mp3").status == "rejected"

    # Bulk approval applies the best suggestion.
    lib.post("/api/v1/recognition/queue", json={"track_ids": [str(mystery.id)]})
    recognition.run_pending()
    r = lib.post("/api/v1/recognition/approve", json={"ids": [item["id"]]})
    assert r.json() == {"applied": 1, "skipped": 0, "skipped_ids": []}
    assert lib.get(f"/api/v1/tracks/{mystery.id}").json()["title"] == "Mystery Song"

    # Reviewing needs metadata.edit; deleting fingerprints needs system.manage.
    assert lib.post("/api/v1/users", json={"username": "listener", "password": "listener-password",
                                           "roles": ["user"]}).status_code == 201  # fmt: skip
    listener = login(TestClient(client.app), "listener", "listener-password")
    assert listener.get("/api/v1/recognition/summary").status_code == 403
    assert listener.delete("/api/v1/recognition/fingerprints").status_code == 403


def test_provider_problems_are_recorded(lib: ApiClient, db: Session, prints: dict[str, np.ndarray],
                                        fake_acoustid: FakeAcoustID) -> None:  # fmt: skip
    analysis.run_pending()
    fake_acoustid.mode = "bad_key"
    recognition.run_pending()
    job = job_for(db, "audio_123456.mp3")
    assert job.status == "failed" and "invalid API key" in (job.error or "")
    assert "invalid API key" in (lib.get("/api/v1/recognition/summary").json()["problem"] or "")

    fake_acoustid.mode = "down"
    lib.post("/api/v1/recognition/queue", json={"all_unidentified": True})
    recognition.run_pending()
    job = job_for(db, "audio_123456.mp3")
    assert job.status == "queued" and job.next_attempt_at is not None and "busy" in (job.error or "")


@pytest.mark.usefixtures("fake_mb")
def test_fingerprints_outlive_files(lib: ApiClient, db: Session, music_dir: Path, prints: dict[str, np.ndarray],
                                    fake_acoustid: FakeAcoustID) -> None:  # fmt: skip
    analysis.run_pending()
    recognition.run_pending()
    # The recognized file goes away; later a re-encoded copy comes back under another name.
    (music_dir / "misc" / "audio_123456.mp3").unlink()
    assert lib.post("/api/v1/library/scan", json={"kind": "full"}).status_code == 202
    scan_all(db)
    make_mp3(music_dir / "new" / "returning.mp3", title=None, artist=None, album=None, track=None, year=None,
             seconds=5.0)  # fmt: skip
    assert lib.post("/api/v1/library/scan", json={"kind": "incremental"}).status_code == 202
    scan_all(db)
    analysis.run_pending()
    recognition.run_pending()
    job = job_for(db, "returning.mp3")
    assert job.status == "applied" and str(job.applied_recording_id) == REC_GLASS
    assert "AQAAreturning" not in {c["fingerprint"] for c in fake_acoustid.calls}  # known locally

    counts = lib.get("/api/v1/recognition/fingerprints/summary").json()
    assert counts["total"] == 6
    removed = lib.delete("/api/v1/recognition/fingerprints", params={"scope": "orphaned"}).json()["deleted"]
    assert removed == counts["orphaned"]
    # Deleting everything: files still in the library are added back from their stored fingerprints.
    assert lib.delete("/api/v1/recognition/fingerprints", params={"scope": "all"}).json()["deleted"] > 0
    assert analysis.run_pending()["checksummed"] >= 4
    job = job_for(db, "mystery.mp3")
    assert lib.delete(f"/api/v1/recognition/{job.id}").status_code == 204
    assert lib.get(f"/api/v1/recognition/{job.id}").status_code == 404


# --- duplicate tiers ------------------------------------------------------------------------------------------


def build_duplicates(root: Path) -> None:
    make_mp3(root / "a" / "copy.mp3", title="Same", artist="Twin", album="One", seconds=4.0)
    (root / "b").mkdir()
    shutil.copyfile(root / "a" / "copy.mp3", root / "b" / "copy.mp3")
    make_flac(root / "hq" / "song.flac", tags={"title": "River", "artist": "Delta", "album": "Water"})
    make_mp3(root / "lq" / "song.mp3", title="River", artist="Delta", album="Water (Deluxe)", seconds=4.0)
    make_mp3(root / "live" / "song.mp3", title="River (Live)", artist="Delta", album="Live", seconds=4.0)


@pytest.fixture
def dup_lib(client: TestClient, music_dir: Path, db: Session, monkeypatch: pytest.MonkeyPatch) -> ApiClient:
    build_duplicates(music_dir)
    river = _random()
    by_path = {"hq": river, "lq": noisy(river, 0.02, shift=3)}
    seen: dict[str, np.ndarray] = {}

    def fake(path: Path) -> tuple[float, np.ndarray]:
        key = path.parent.name
        return 4.0, by_path[key] if key in by_path else seen.setdefault(str(path), _random())

    monkeypatch.setattr(fp, "fingerprint_file", fake)
    monkeypatch.setattr(fp, "fpcalc_binary", lambda: "fpcalc")
    monkeypatch.setattr(decode, "ffmpeg_binary", lambda: None)
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir),
                                                      "read_only": False}).status_code == 201  # fmt: skip
    scan_all(db)
    analysis.run_pending()
    return admin


def groups(admin: ApiClient, **params: Any) -> dict[str, Any]:
    return dict(admin.get("/api/v1/library/duplicates", params=params).json())


def test_duplicate_tiers(dup_lib: ApiClient, db: Session) -> None:
    found = groups(dup_lib)
    assert [(g["tier"], g["kind"]) for g in found["items"]] == [(1, "exact"), (2, "identical")]
    exact = found["items"][0]
    assert exact["confidence"] == 1.0 and {r for m in exact["members"] for r in m["reasons"]} == {"checksum"}
    assert found["tiers"] == {"1": 1, "2": 1, "3": 0, "4": 1}
    related = groups(dup_lib, tier=4)["items"]
    assert len(related) == 1 and sorted(m["track"]["title"] for m in related[0]["members"]) == [
        "River", "River", "River (Live)"]  # fmt: skip
    r = dup_lib.post(f"/api/v1/library/duplicates/{related[0]['id']}/resolve", json={"action": "merge"})
    assert r.status_code == 409
    r = dup_lib.post(f"/api/v1/library/duplicates/{related[0]['id']}/resolve", json={"action": "keep_both"})
    assert r.status_code == 200
    duplicates.detect(db)
    db.commit()
    assert groups(dup_lib, tier=4)["items"] == []  # dismissed for good


def test_automatic_actions_only_touch_tiers_one_and_two(
    dup_lib: ApiClient, db: Session, music_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "quarantine_dir", tmp_path / "quarantine")
    current = dup_lib.get("/api/v1/settings/duplicates").json()
    assert current["action"] == "ask"
    r = dup_lib.put(
        "/api/v1/settings/duplicates", json={**current, "action": "quarantine", "min_confidence": 0.95}
    )
    assert r.status_code == 200, r.text
    counts = duplicates.detect(db)
    db.commit()
    assert counts["auto_resolved"] == 2
    assert groups(dup_lib)["items"] == []
    resolved = groups(dup_lib, status="resolved")["items"]
    assert sorted(g["resolution"] for g in resolved) == ["merged", "merged"]
    # The lossless file stays in place; the other copies move to quarantine, nothing is deleted.
    assert (music_dir / "hq" / "song.flac").exists() and not (music_dir / "lq" / "song.mp3").exists()
    quarantined = sorted(
        p.name.split(".")[0] for p in (get_settings().resolved_quarantine_dir / "duplicates").rglob("*.mp3")
    )
    assert quarantined == ["copy", "song"]
    assert groups(dup_lib, tier=4)["tiers"]["4"] == 1  # related versions are never acted on
    notes = dup_lib.get("/api/v1/notifications").json()["items"]
    assert any("resolved automatically" in n["title"] for n in notes)

    r = dup_lib.put("/api/v1/settings/duplicates", json={**current, "action": "ignore"})
    assert r.status_code == 200
    duplicates.detect(db)
    db.commit()
    assert groups(dup_lib)["tiers"] == {"1": 0, "2": 0, "3": 0, "4": 0}
