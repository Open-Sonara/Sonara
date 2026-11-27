"""Phase 6c: moods, activities, languages, audio analysis and the review dashboard."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AudioFeatures, LibraryScan
from sonara.services.analysis import decode, fingerprint
from sonara.services.analysis import service as analysis
from sonara.services.analysis.features import Features
from sonara.services.library import scanner
from tests.audio import make_flac, make_wav
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration


def features(**overrides: Any) -> Features:
    base: dict[str, Any] = {
        "duration_ms": 4000, "loudness_lufs": -7.5, "loudness_range_lu": 4.0, "peak_dbfs": -0.3, "bpm": 128.0,
        "bpm_confidence": 0.62, "key": "F#", "mode": "major", "camelot": "2B", "key_confidence": 0.71,
        "energy": 0.9, "danceability": 0.8, "onset_rate": 4.2, "brightness_hz": 2100.0,
        "leading_silence_ms": 0, "trailing_silence_ms": 300,
    }  # fmt: skip
    base.update(overrides)
    return Features(**base)


class FakeDecoder:
    def __init__(self) -> None:
        self.by_name: dict[str, Features | Exception] = {}
        self.calls: list[str] = []

    def analyze_file(self, path: Path, *, channels: int, max_seconds: int = 900) -> Features:
        self.calls.append(path.name)
        result = self.by_name.get(path.name, features(energy=0.5, danceability=0.5, mode="minor"))
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def decoder(monkeypatch: pytest.MonkeyPatch) -> FakeDecoder:
    fake = FakeDecoder()
    monkeypatch.setattr(decode, "analyze_file", fake.analyze_file)
    monkeypatch.setattr(decode, "ffmpeg_binary", lambda: "ffmpeg")
    monkeypatch.setattr(
        fingerprint, "fpcalc_binary", lambda: None
    )  # fingerprints are covered in test_duplicates
    return fake


def build(root: Path) -> None:
    make_flac(
        root / "a" / "dance.flac", tags={"title": "Floor Filler", "artist": "DJ Bright", "album": "Club"}
    )
    make_flac(root / "a" / "chill.flac", tags={"title": "Slow Morning", "artist": "Calm Co", "album": "Rest",
                                              "mood": "Chill; Happy", "language": "eng"})  # fmt: skip
    make_flac(root / "a" / "korean.flac", tags={"title": "사랑해", "artist": "Seoul Band", "album": "Hangul"})
    make_flac(root / "a" / "inst.flac", tags={"title": "Theme (Instrumental)", "artist": "Score Co", "album": "OST",
                                             "genre": "Video Game Music"})  # fmt: skip


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    build(music_dir)
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


def track(admin: ApiClient, title: str) -> dict[str, Any]:
    items = admin.get("/api/v1/tracks", params={"limit": 100}).json()["items"]
    return next(t for t in items if t["title"] == title)


def moods_of(admin: ApiClient, track_id: str) -> dict[str, list[str]]:
    fields = admin.get(f"/api/v1/tracks/{track_id}/metadata").json()["fields"]
    return {k: sorted(m["name"] for m in fields[k]["value"]) for k in ("moods", "activities")}


def mood_ids(admin: ApiClient) -> dict[str, str]:
    data = admin.get("/api/v1/moods").json()
    return {m["name"]: m["id"] for m in data["moods"] + data["activities"]}


def test_tags_titles_and_genres_classify_without_analysis(lib: ApiClient) -> None:
    chill = track(lib, "Slow Morning")
    assert moods_of(lib, chill["id"])["moods"] == ["Happy", "Relaxed"]  # "Chill" is an alias of Relaxed
    meta = lib.get(f"/api/v1/tracks/{chill['id']}/metadata").json()
    assert meta["fields"]["languages"]["value"] == [{"code": "en", "status": "known", "source": "embedded"}]
    assert "Relaxing" in moods_of(lib, chill["id"])["activities"]  # rules: relaxed mood -> relaxing
    korean = lib.get(f"/api/v1/tracks/{track(lib, '사랑해')['id']}/metadata").json()
    assert korean["fields"]["languages"]["value"] == [{"code": "ko", "status": "inferred", "source": "title"}]
    inst = track(lib, "Theme (Instrumental)")
    inst_meta = lib.get(f"/api/v1/tracks/{inst['id']}/metadata").json()
    assert inst_meta["fields"]["languages"]["value"][0]["code"] == "zxx"
    assert moods_of(lib, inst["id"])["activities"] == ["Gaming"]  # video game music
    languages = {i["code"]: i["track_count"] for i in lib.get("/api/v1/languages").json()["items"]}
    assert languages == {"en": 1, "ko": 1, "zxx": 1, "und": 1}
    assert {t["title"] for t in lib.get("/api/v1/tracks", params={"language": "ko"}).json()["items"]} == {
        "사랑해"
    }
    gaming = mood_ids(lib)["Gaming"]
    assert {t["title"] for t in lib.get("/api/v1/tracks", params={"mood_id": gaming}).json()["items"]} == {
        "Theme (Instrumental)"
    }


def test_analysis_feeds_moods_and_activities(lib: ApiClient, db: Session, decoder: FakeDecoder) -> None:
    decoder.by_name["dance.flac"] = features()
    decoder.by_name["inst.flac"] = decode.DecodeError("FFmpeg could not decode the file: invalid data")
    result = analysis.run_pending()
    assert result == {"ok": 3, "failed": 1}
    dance = track(lib, "Floor Filler")
    data = lib.get(f"/api/v1/tracks/{dance['id']}/analysis").json()["features"]
    assert (data["bpm"], data["key"], data["mode"], data["camelot"]) == (128.0, "F#", "major", "2B")
    assert data["energy_estimate"] == 0.9 and data["stale"] is False
    assert "instrumentalness" in data["not_included"]
    assert moods_of(lib, dance["id"]) == {"moods": ["Energetic"], "activities": ["Exercising", "Parties"]}
    meta = lib.get(f"/api/v1/tracks/{dance['id']}/metadata").json()
    assert {s["name"] for s in meta["suggestions"]} >= {"Happy"}  # modest confidence: only a suggestion
    failed = lib.get(f"/api/v1/tracks/{track(lib, 'Theme (Instrumental)')['id']}/analysis").json()["features"]
    assert failed["status"] == "failed" and "invalid data" in failed["error"]
    # Unchanged files (including failures) are not analyzed again.
    decoder.calls.clear()
    assert analysis.run_pending() == {}
    assert decoder.calls == []
    status = lib.get("/api/v1/metadata/analysis").json()
    assert status["counts"] == {"analyzed": 3, "failed": 1, "pending": 0}
    assert status["ffmpeg_available"] is True
    # A changed file is analyzed again.
    db.execute(AudioFeatures.__table__.update().values(file_size=1))
    db.commit()
    assert analysis.run_pending() == {"ok": 3, "failed": 1}


def test_review_decisions_and_editor_locks(lib: ApiClient, decoder: FakeDecoder) -> None:
    decoder.by_name["dance.flac"] = features()
    analysis.run_pending()
    ids = mood_ids(lib)
    dance = track(lib, "Floor Filler")
    summary = lib.get("/api/v1/metadata/review").json()
    assert summary["moods"] >= 1 and summary["unknown_language"] == 1
    queue = lib.get("/api/v1/metadata/review/moods").json()
    item = next(i for i in queue["items"] if i["track"]["id"] == dance["id"])
    assert "Happy" in {s["name"] for s in item["suggestions"]}
    assert lib.post(f"/api/v1/tracks/{dance['id']}/moods/{ids['Happy']}/accept").status_code == 204
    assert "Happy" in moods_of(lib, dance["id"])["moods"]
    assert lib.post(f"/api/v1/tracks/{dance['id']}/moods/{ids['Energetic']}/dismiss").status_code == 204
    assert "Energetic" not in moods_of(lib, dance["id"])["moods"]
    analysis.run_pending()  # decisions survive re-classification
    assert lib.delete(f"/api/v1/tracks/{dance['id']}/moods/{ids['Energetic']}/decision").status_code == 204
    assert "Energetic" in moods_of(lib, dance["id"])["moods"]

    # Choosing moods in the editor locks the list; automatic values stop applying until unlocked.
    edited = lib.patch(
        f"/api/v1/tracks/{dance['id']}", json={"mood_ids": [ids["Dreamy"]], "languages": ["ja"]}
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["fields"]["moods"] == {"value": [{"id": ids["Dreamy"], "name": "Dreamy"}],
                                               "source": "user", "locked": True}  # fmt: skip
    assert edited.json()["fields"]["languages"]["value"] == [
        {"code": "ja", "status": "known", "source": "user"}
    ]
    assert moods_of(lib, dance["id"])["activities"] == ["Exercising", "Parties"]  # activities untouched
    bad_kind = lib.patch(f"/api/v1/tracks/{dance['id']}", json={"mood_ids": [ids["Gaming"]]})
    assert bad_kind.status_code == 422
    assert (
        lib.patch(f"/api/v1/tracks/{dance['id']}", json={"languages": ["not a language"]}).status_code == 422
    )
    restored = lib.patch(f"/api/v1/tracks/{dance['id']}", json={"unlock": ["moods"]}).json()
    assert {m["name"] for m in restored["fields"]["moods"]["value"]} >= {"Energetic", "Happy"}
    # Undo the editor change.
    undo = lib.post(f"/api/v1/metadata/changes/{edited.json()['change_set_id']}/undo").json()
    assert undo["conflicts"] == [{"entity_type": "track", "entity_id": dance["id"], "field": "moods",
                                  "reason": "changed again since"}]  # fmt: skip
    meta = lib.get(f"/api/v1/tracks/{dance['id']}/metadata").json()
    assert meta["fields"]["languages"]["locked"] is False


def test_switches(lib: ApiClient, decoder: FakeDecoder, monkeypatch: pytest.MonkeyPatch) -> None:
    background = lib.get("/api/v1/settings/background").json()
    background["auto_categorize"] = False
    assert lib.put("/api/v1/settings/background", json=background).status_code == 200
    decoder.by_name["dance.flac"] = features()
    analysis.run_pending()
    dance = track(lib, "Floor Filler")
    assert moods_of(lib, dance["id"]) == {"moods": [], "activities": []}  # nothing inferred
    assert moods_of(lib, track(lib, "Slow Morning")["id"])["moods"] == [
        "Happy",
        "Relaxed",
    ]  # tags still apply
    settings = lib.get("/api/v1/settings/analysis").json()
    assert settings == {"enabled": True, "max_minutes": 15}
    assert lib.put("/api/v1/settings/analysis", json={"enabled": False, "max_minutes": 15}).status_code == 200
    assert analysis.run_pending() == {"disabled": 1}
    assert lib.put("/api/v1/settings/analysis", json={"enabled": True, "max_minutes": 15}).status_code == 200
    monkeypatch.setattr(decode, "ffmpeg_binary", lambda: None)
    decoder.by_name["dance.flac"] = decode.FFmpegMissing(
        "FFmpeg is not installed, so audio can't be analyzed"
    )
    assert analysis.run_pending() == {"unavailable": 1}
    assert "FFmpeg" in lib.get("/api/v1/metadata/analysis").json()["problem"]
    assert lib.post(f"/api/v1/tracks/{dance['id']}/analysis").status_code == 503


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is not installed")
def test_real_ffmpeg_decoding(tmp_path: Path) -> None:
    path = make_wav(tmp_path / "tone.wav", seconds=6.0)
    result = decode.analyze_file(path, channels=2, max_seconds=60)
    assert result.duration_ms == pytest.approx(6000, abs=150)
