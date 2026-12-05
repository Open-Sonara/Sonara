"""Sonara Quality (Phase 36) experience with a database: the overview's metrics from fixtures (each from its owner's
data, "not available" until the owner is built), its filters and content restrictions; the comparison's dimensions,
level matching, permissions and a recording's own assets; quality history (filters, who sees what, paging, surviving
deletions and storage changes) and its CSV and JSON exports."""

from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioAnalysisResult,
    AudioBackup,
    AudioFeatures,
    AudioFile,
    Collection,
    CollectionRequirement,
    LibraryRoot,
    MediaAssetLocation,
    QualityHistory,
    QualityJob,
    RecordingQualityStatus,
    StorageLocation,
    StorageProvider,
    Track,
    TrackArtist,
    User,
)
from sonara.services.quality import (
    analysis,
    assets,
    backups,
    candidates,
    compare,
    exports,
    integrity,
    optimize,
    overview,
    playback,
    profiles,
    spectrogram,
    status,
    tiers,
    upgrade,
)
from sonara.services.quality import history as quality_history
from sonara.services.quality.analysis import ALGORITHM_VERSION
from sonara.services.quality.base import not_built
from sonara.services.quality.types import EffectiveProfile, Evaluation, TierMatch
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
OVERVIEW = f"{API}/quality/overview"
HISTORY = f"{API}/quality/history"


def _noop(*args: Any, **kwargs: Any) -> None:
    return None


# Building a part = replacing its stub with a function that isn't one (overview.built reads the code, not data).
PARTS: dict[str, list[tuple[Any, str]]] = {
    "analysis": [(analysis, "record")],
    "integrity": [(integrity, "record")],
    "spectrogram": [(spectrogram, "request")],
    "profiles": [(status, "refresh")],
    "upgrades": [(candidates, "record")],
    "lifecycle": [(upgrade, "start")],
    "backups": [(backups, "create")],
    "preference": [(assets, "set_preferred")],
    "streaming": [(playback, "stream")],
}


def _stub(*args: Any, **kwargs: Any) -> None:
    not_built("this part")  # all a stub does, so overview.built reads it as not built


def _unbuild(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every part as a stub again (each area is built on this server), to see what the overview and the comparison
    say about parts that aren't."""
    for module, attr in [pair for pairs in PARTS.values() for pair in pairs]:
        monkeypatch.setattr(module, attr, _stub)
    for module, attr in ((tiers, "evaluate"), (profiles, "effective"), (optimize, "estimate")):
        monkeypatch.setattr(module, attr, _stub)


def _build(monkeypatch: pytest.MonkeyPatch, *names: str, savings: int | None = None) -> None:
    """Only these parts built (all of them without names), the evaluator and the estimate not unless a test says so."""
    _unbuild(monkeypatch)
    for name in names or tuple(PARTS):
        for module, attr in PARTS[name]:
            monkeypatch.setattr(module, attr, _noop)
    if savings is not None:
        monkeypatch.setattr(optimize, "estimate", lambda db: savings)


def _user(db: Session, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


class People:
    """Signed-in clients: admin (quality.manage), sam (quality.use), kid (quality.use, explicit tracks hidden)."""

    def __init__(self, app: Any, admin: ApiClient) -> None:
        self.admin = admin
        self._raw: list[TestClient] = []
        self.sam = self._as(app, "sam")
        self.kid = self._as(app, "kid")

    def _as(self, app: Any, name: str) -> ApiClient:
        raw = TestClient(app, base_url="http://testserver")
        raw.__enter__()
        self._raw.append(raw)
        return login(raw, name, f"{name}-password-1")

    def close(self) -> None:
        for raw in self._raw:
            raw.__exit__(None, None, None)


def _root(db: Session, admin: ApiClient, path: Path, name: str) -> LibraryRoot:
    path.mkdir(parents=True, exist_ok=True)
    r = admin.post(f"{API}/library/roots", json={"name": name, "path": str(path), "read_only": True})
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    return root


def _track(
    db: Session, title: str, artist: Artist, *, album: Album | None = None, explicit: bool = False
) -> Track:
    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None,
                  search_text=title.lower(), explicit=explicit)  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    db.flush()
    return track


def _file(db: Session, root: LibraryRoot, track: Track, name: str, *, codec: str = "mp3", primary: bool = False,
          status_: str = "present", **kw: Any) -> AudioFile:  # fmt: skip
    lossless = codec == "flac"
    audio = AudioFile(track_id=track.id, library_root_id=root.id, relative_path=name, size_bytes=kw.pop("size", 8_000_000),
                      mtime=datetime(2026, 1, 1, tzinfo=UTC), codec=codec, container=codec,
                      bitrate_kbps=1000 if lossless else 320, sample_rate_hz=44100, duration_ms=200_000,
                      lossless=lossless, status=status_, **kw)  # fmt: skip
    db.add(audio)
    db.flush()
    if primary:
        track.primary_audio_file_id = audio.id
        db.flush()
    return audio


def _analysis(db: Session, audio: AudioFile, *, status_: str = "ok", stale: bool = False, lufs: float | None = None,
              authenticity: str | None = None, **measured: Any) -> None:  # fmt: skip
    if lufs is not None:
        measured["integrated_lufs"] = lufs
    db.add(AudioAnalysisResult(audio_file_id=audio.id, algorithm_version=ALGORITHM_VERSION, status=status_,
                               content_version="stale0000" if stale else audio.media_version, measured=measured,
                               spectral={"cutoff_hz": 21500}, authenticity=authenticity))  # fmt: skip
    db.flush()


@pytest.fixture
def lib(app: Any, client: TestClient, db: Session, music_dir: Path) -> Any:
    """Four recordings over two library folders:

    * One (Ada, album First): a FLAC playing (analysed, -10 LUFS) and an MP3 (analysed, -14 LUFS, likely lossy origin,
      failed integrity) in folder B, plus a retired MP3. Preferred compliance.
    * Two (Bo): an MP3 in folder B, never analysed; acceptable, temporary, an upgrade available.
    * Three (Bo, explicit): an MP3 whose analysis is stale (possible lossy origin, not counted); below minimum.
    * Four (Ada): a FLAC whose analysis failed; never assessed.
    """
    admin = complete_setup(client)
    _person(admin, "sam", "user")
    _person(admin, "kid", "user")
    a_root = _root(db, admin, music_dir / "a", "Folder A")
    b_root = _root(db, admin, music_dir / "b", "Folder B")
    ada = Artist(name="Ada", sort_name="Ada", name_normalized="ada")
    bo = Artist(name="Bo", sort_name="Bo", name_normalized="bo")
    db.add_all([ada, bo])
    db.flush()
    first = Album(title="First", title_normalized="first", album_artist_id=ada.id)
    db.add(first)
    db.flush()
    one = _track(db, "One", ada, album=first)
    two = _track(db, "Two", bo)
    three = _track(db, "Three", bo, explicit=True)
    four = _track(db, "Four", ada)
    f1 = _file(db, a_root, one, "one.flac", codec="flac", primary=True)
    f1b = _file(db, b_root, one, "one.mp3", integrity_status="failed", integrity_level="full_decode")
    f1r = _file(db, a_root, one, "one-old.mp3", status_="retired")
    f2 = _file(db, b_root, two, "two.mp3", primary=True)
    f3 = _file(db, a_root, three, "three.mp3", primary=True)
    f4 = _file(db, a_root, four, "four.flac", codec="flac", primary=True)
    _analysis(db, f1, lufs=-10.0, loudness_range_lu=6.0, sample_peak_dbfs=-0.5, authenticity="no_indicators",
              silence={"leading_ms": 120, "trailing_ms": 0, "gaps": []})  # fmt: skip
    _analysis(
        db, f1b, lufs=-14.0, loudness_range_lu=6.2, sample_peak_dbfs=-1.0, authenticity="likely_lossy_origin"
    )
    _analysis(db, f3, stale=True, lufs=-8.0, authenticity="possible_lossy_origin")
    _analysis(db, f4, status_="failed")
    db.add_all([
        RecordingQualityStatus(track_id=one.id, compliance="preferred", tier_kind="preferred", tier_key="lossless",
                               pinned_mastering="2011 remaster"),
        RecordingQualityStatus(track_id=two.id, compliance="acceptable", tier_kind="acceptable", temporary=True,
                               upgrade_available=True),
        RecordingQualityStatus(track_id=three.id, compliance="below_minimum", tier_kind="rejected"),
    ])  # fmt: skip
    sam, kid, admin_user = _user(db, "sam"), _user(db, "kid"), _user(db, "admin")
    kid.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.add_all([
        QualityJob(kind="upgrade", state="running", track_id=one.id, created_by_id=sam.id),
        QualityJob(kind="upgrade", state="waiting", waiting_for="approval", track_id=two.id,
                   created_by_id=admin_user.id),
        QualityJob(kind="upgrade", state="completed", track_id=three.id, created_by_id=sam.id),
        QualityJob(kind="analyze", state="running", track_id=four.id, created_by_id=sam.id),
    ])  # fmt: skip
    provider = StorageProvider(name="Cloud", kind="s3", flavor="aws")
    db.add(provider)
    db.flush()
    bucket = StorageLocation(provider_id=provider.id, name="Bucket", bucket="music", enabled=True)
    db.add(bucket)
    db.flush()
    db.add(MediaAssetLocation(asset_type="audio", asset_id=f4.id, location_id=bucket.id, object_key="four.flac",
                              role="replica", state="present", verify_ok=True))  # fmt: skip
    db.add_all([
        AudioBackup(audio_file_id=f1b.id, track_id=one.id, size_bytes=1000, source_sha256=b"1" * 32, state="verified",
                    protection="protected", location_id=bucket.id),
        AudioBackup(audio_file_id=f2.id, track_id=two.id, size_bytes=500, source_sha256=b"2" * 32, state="creating",
                    protection="standard"),
        AudioBackup(audio_file_id=f3.id, track_id=three.id, size_bytes=700, source_sha256=b"3" * 32,
                    state="verified"),
        AudioBackup(audio_file_id=f4.id, track_id=four.id, size_bytes=9000, source_sha256=b"4" * 32, state="deleted"),
    ])  # fmt: skip
    collection = Collection(owner_id=admin_user.id, scope="personal", kind="custom", name="Admin's picks")
    db.add(collection)
    db.flush()
    db.add(CollectionRequirement(collection_id=collection.id, requirement_key=f"track:{one.id}",
                                 identity_key=f"track:{one.id}", kind="recording", track_id=one.id,
                                 satisfied_track_id=one.id, satisfaction="owned", source="user"))  # fmt: skip
    db.commit()
    people = People(app, admin)
    yield SimpleNamespace(people=people, admin=admin, sam=people.sam, kid=people.kid, roots={"a": a_root, "b": b_root},
                          artists={"ada": ada, "bo": bo}, album=first, tracks={"one": one, "two": two, "three": three,
                          "four": four}, files={"f1": f1, "f1b": f1b, "f1r": f1r, "f2": f2, "f3": f3, "f4": f4},
                          bucket=bucket, collection=collection, users={"sam": sam, "kid": kid, "admin": admin_user},
                          music_dir=music_dir)  # fmt: skip
    people.close()


def _values(body: dict[str, Any]) -> dict[str, Any]:
    return {key: metric["value"] for key, metric in body["metrics"].items()}


# --- overview -----------------------------------------------------------------------------------------------------


def test_overview_says_what_is_not_available_instead_of_zero(
    lib: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unbuild(monkeypatch)
    r = lib.sam.get(OVERVIEW)
    assert r.status_code == 200, r.text
    body = r.json()
    assert list(body["metrics"]) == list(overview.METRICS)
    for key, metric in body["metrics"].items():
        assert metric["available"] is False and metric["value"] is None, key
        assert metric["reason"] == "not_built" and metric["feature"] == overview.SOURCES[key], key
    assert body["metrics"]["estimated_savings_bytes"]["estimated"] is True
    assert body["parts"] == dict.fromkeys(overview.parts(), False)
    assert body["compliance"] is None and body["options"]["tier_kinds"] == []
    assert body["recordings"] == 4  # what is known without any part of Quality
    assert {f["codec"]: f["count"] for f in body["formats"]} == {"flac": 2, "mp3": 2}
    # filtering by tier needs profiles
    r = lib.sam.get(OVERVIEW, params={"tier_kind": "preferred"})
    assert r.status_code == 501 and r.json()["error"]["code"] == "not_supported"
    assert r.json()["error"]["details"]["feature"] == "profiles"


def test_overview_reads_each_metric_from_its_owner(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(monkeypatch, savings=123_456)
    body = lib.admin.get(OVERVIEW).json()
    assert all(metric["available"] for metric in body["metrics"].values())
    assert _values(body) == {
        "analyzed": 1,  # One: current and ok
        "awaiting_analysis": 2,  # Two: none; Three: stale (Four failed: Audio Health lists it)
        "preferred_compliance": 1,
        "acceptable_compliance": 1,
        "temporary_fallbacks": 1,
        "suspected_transcodes": 1,  # One's MP3 (Three's verdict is stale)
        "integrity_failures": 1,
        "available_upgrades": 1,
        "active_upgrades": 2,  # running and waiting upgrades, not finished ones or other kinds
        "backup_bytes": 2200,  # live backups only
        "estimated_savings_bytes": 123_456,
    }
    m = body["metrics"]
    assert m["analyzed"]["total"] == 4 and m["awaiting_analysis"]["failed"] == 1
    assert m["preferred_compliance"]["total"] == 3 and m["suspected_transcodes"]["likely"] == 1
    assert m["suspected_transcodes"]["possible"] == 0
    assert m["active_upgrades"] == {**m["active_upgrades"], "waiting_for_approval": 1, "scope": "all"}
    assert m["backup_bytes"]["count"] == 3 and m["backup_bytes"]["protected_bytes"] == 1700
    assert (
        m["estimated_savings_bytes"]["estimated"] is True
        and m["estimated_savings_bytes"].get("unfiltered") is None
    )
    assert body["compliance"] == {"preferred": 1, "acceptable": 1, "temporary": 0, "below_minimum": 1,
                                  "not_assessable": 0, "unavailable": 0, "no_profile": 0, "unassessed": 1}  # fmt: skip
    assert body["options"]["tier_kinds"] == ["preferred", "acceptable", "temporary", "emergency", "rejected"]
    assert [o["name"] for o in body["options"]["library_roots"]] == ["Folder A", "Folder B"]
    assert body["options"]["collections"] == [
        {"id": str(lib.collection.id), "name": "Admin's picks", "provider": None}
    ]
    locations = {o["name"]: o for o in body["options"]["locations"]}
    assert set(locations) == {"Bucket", "Folder A", "Folder B"}  # each library folder has its own location
    assert locations["Bucket"] == {"id": str(lib.bucket.id), "name": "Bucket", "provider": "Cloud"}
    # people who don't manage Quality see their own upgrades, no storage locations, not others' collections
    sam = lib.sam.get(OVERVIEW).json()
    assert (
        sam["metrics"]["active_upgrades"]["value"] == 1
        and sam["metrics"]["active_upgrades"]["scope"] == "yours"
    )
    assert sam["options"]["locations"] == [] and sam["options"]["collections"] == []
    # nothing computed yet
    monkeypatch.setattr(optimize, "estimate", lambda db: None)
    savings = lib.sam.get(OVERVIEW).json()["metrics"]["estimated_savings_bytes"]
    assert savings == {**savings, "available": False, "value": None, "reason": "not_computed"}


def test_overview_filters(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(monkeypatch, savings=10)

    def get(**params: Any) -> dict[str, Any]:
        r = lib.admin.get(OVERVIEW, params=params)
        assert r.status_code == 200, (params, r.text)
        return r.json()

    album = get(album_id=str(lib.album.id))
    assert album["recordings"] == 1 and album["metrics"]["analyzed"]["value"] == 1
    assert album["filters"] == {"album_id": str(lib.album.id)}
    assert (
        album["metrics"]["estimated_savings_bytes"]["unfiltered"] is True
    )  # an estimate of the whole library
    bo = get(artist_id=str(lib.artists["bo"].id))
    assert bo["recordings"] == 2 and bo["metrics"]["awaiting_analysis"]["value"] == 2
    assert bo["metrics"]["backup_bytes"]["value"] == 1200 and bo["compliance"]["below_minimum"] == 1
    mp3 = get(codec="MP3")
    assert mp3["recordings"] == 2 and mp3["filters"]["codec"] == "mp3"
    assert {f["codec"] for f in mp3["formats"]} == {"flac", "mp3"}  # every choice stays listed
    folder_b = get(library_root_id=str(lib.roots["b"].id))
    assert folder_b["recordings"] == 1  # Two plays from folder B
    assert folder_b["metrics"]["suspected_transcodes"]["value"] == 1  # One's MP3 lives in folder B
    assert folder_b["metrics"]["integrity_failures"]["value"] == 1
    bucket = get(location_id=str(lib.bucket.id))
    assert bucket["recordings"] == 1  # Four has a replica there
    assert bucket["metrics"]["backup_bytes"]["value"] == 1000  # backups stored in the bucket
    location_b = get(location_id=str(lib.roots["b"].storage_location_id))
    assert location_b["recordings"] == 1 and location_b["metrics"]["suspected_transcodes"]["value"] == 1
    picks = get(collection_id=str(lib.collection.id))
    assert picks["recordings"] == 1 and picks["metrics"]["preferred_compliance"]["value"] == 1
    acceptable = get(tier_kind="acceptable")
    assert acceptable["recordings"] == 1 and acceptable["metrics"]["temporary_fallbacks"]["value"] == 1
    upgrades = get(artist_id=str(lib.artists["ada"].id))
    assert upgrades["metrics"]["active_upgrades"]["value"] == 1
    # bad filters
    assert lib.admin.get(OVERVIEW, params={"tier_kind": "best"}).status_code == 422
    assert lib.admin.get(OVERVIEW, params={"album_id": "nope"}).status_code == 422
    assert lib.admin.get(OVERVIEW, params={"collection_id": str(uuid.uuid4())}).status_code == 404
    # someone else's personal collection is not found
    assert lib.sam.get(OVERVIEW, params={"collection_id": str(lib.collection.id)}).status_code == 404


def test_overview_counts_only_what_a_restricted_person_may_see(
    lib: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build(monkeypatch, savings=10)
    body = lib.kid.get(OVERVIEW).json()
    assert body["recordings"] == 3  # Three is explicit
    values = _values(body)
    assert values["awaiting_analysis"] == 1 and values["backup_bytes"] == 1500
    assert body["compliance"]["below_minimum"] == 0
    assert {f["codec"]: f["count"] for f in body["formats"]} == {"flac": 2, "mp3": 1}
    assert values["active_upgrades"] == 0  # kid started none


def test_every_part_is_built_on_this_server(lib: Any) -> None:
    """With all of Quality merged nothing is a stub: the overview and a comparison read the real parts."""
    assert overview.parts() == dict.fromkeys(overview.parts(), True)
    body = lib.admin.get(OVERVIEW).json()
    assert body["parts"] == dict.fromkeys(overview.parts(), True)
    assert all(metric["available"] for metric in body["metrics"].values()), body["metrics"]
    r = _compare(lib.admin, lib.files["f1"].id, lib.files["f1b"].id)
    assert r.status_code == 200, r.text
    compared = r.json()
    assert compared["playback"]["available"] is True and compared["preference"]["available"] is True
    assert all(asset["tier"].get("reason") != "not_built" for asset in compared["assets"])


def test_overview_needs_quality_use(app: Any, client: TestClient) -> None:
    admin = complete_setup(client)
    _person(admin, "rex", "restricted")
    raw = TestClient(app, base_url="http://testserver")
    with raw:
        rex = login(raw, "rex", "rex-password-1")
        for path in ("/quality/overview", "/quality/history", "/quality/history/export",
                     f"/quality/compare?track_id={uuid.uuid4()}"):  # fmt: skip
            assert rex.get(f"{API}{path}").status_code == 403, path


# --- comparison ---------------------------------------------------------------------------------------------------


def _compare(api: ApiClient, *ids: Any, **params: Any) -> Any:
    query = [("audio_file_id", str(i)) for i in ids] + [(k, str(v)) for k, v in params.items()]
    return api.get(f"{API}/quality/compare", params=query)


def test_compare_two_assets_of_a_recording(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _unbuild(monkeypatch)
    f1, f1b = lib.files["f1"], lib.files["f1b"]
    r = _compare(lib.admin, f1.id, f1b.id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [a["audio_file_id"] for a in body["assets"]] == [str(f1.id), str(f1b.id)]
    for asset in body["assets"]:
        assert set(compare.DIMENSIONS) <= set(asset), set(compare.DIMENSIONS) - set(asset)
    first, second = body["assets"]
    assert body["reference_audio_file_id"] == str(f1.id) and body["same_recording"] is True
    assert first["primary"] is True and second["primary"] is False and first["playable"] is True
    assert first["identity"] == {"title": "One", "artists": ["Ada"], "album": "First", "isrc": None,
                                 "version_types": [], "same_recording": True}  # fmt: skip
    # level matching: everything down to the quietest (-14 LUFS), from Quality's own analysis
    assert body["level_match_lufs"] == -14.0 and body["level_match_source"] == "quality_analysis"
    assert first["loudness"]["gain_db"] == -4.0 and second["loudness"]["gain_db"] == 0.0
    assert first["loudness"]["integrated_lufs"]["provenance"] == "measured"
    assert first["mastering"] == {"state": "reference", "pinned": "2011 remaster"}
    assert second["mastering"]["state"] == "different" and second["mastering"]["loudness_lu"] == 4.0
    assert first["codec"]["codec"]["value"] == "flac" and first["codec"]["lossless"]["value"] is True
    assert (
        first["duration"]["leading_silence_ms"] == 120.0 and second["duration"]["leading_silence_ms"] is None
    )
    assert first["provenance"]["authenticity"]["value"] == "no_indicators"
    assert second["provenance"]["authenticity"]["value"] == "likely_lossy_origin"
    assert second["integrity"] == {**second["integrity"], "available": False, "status": "failed",
                                   "level": "full_decode"}  # fmt: skip
    assert first["spectrogram"]["available"] is False and first["spectrogram"]["cutoff_hz"]["value"] == 21500
    assert first["tier"] == {"available": False, "reason": "not_built"}
    # storage: copies, never paths; location names for people who manage Quality or Storage
    [library] = first["storage"]["copies"]
    assert library == {**library, "provider_kind": "local", "health": "healthy", "kind": "library",
                       "state": "present", "protected": False, "location": "Folder A",
                       "location_id": str(lib.roots["a"].storage_location_id)}  # fmt: skip
    assert second["storage"]["copies"][0]["location"] == "Folder B"
    text = r.text
    assert "one.flac" not in text and "one.mp3" not in text and str(lib.music_dir) not in text
    assert body["playback"] == {"available": False, "reason": "not_built"}
    assert body["preference"] == {"available": False, "allowed": True}
    sam = _compare(lib.sam, f1.id, f1b.id).json()
    assert "location" not in sam["assets"][1]["storage"]["copies"][0]
    assert sam["preference"] == {"available": False, "allowed": False}


def test_compare_when_the_parts_are_built(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(monkeypatch, "streaming", "preference", "integrity", "spectrogram")
    f1, f1b, f2 = lib.files["f1"], lib.files["f1b"], lib.files["f2"]
    tier = TierMatch(key="lossless", label="Lossless", rank=0, kind="preferred")

    def effective(
        db: Session, track_ids: list[uuid.UUID], *, user: Any = None, **kw: Any
    ) -> dict[uuid.UUID, Any]:
        mine = EffectiveProfile(profile_id=uuid.uuid4(), name="Mine", version=1, settings={}, source="personal",
                                shared=False)  # fmt: skip
        return {t: mine if t == lib.tracks["one"].id else EffectiveProfile.none() for t in track_ids}

    def evaluate(facts: Any, profile: Any, **kw: Any) -> Evaluation:
        lossless = facts.lossless.value is True
        return Evaluation(profile_id=profile.profile_id, profile_version=1, tier=tier if lossless else None,
                          desired=tier, compliance="preferred" if lossless else "below_minimum", assessable=True,
                          reasons=() if lossless else ("Lossy",))  # fmt: skip

    monkeypatch.setattr(profiles, "effective", effective)
    monkeypatch.setattr(tiers, "evaluate", evaluate)
    body = _compare(lib.sam, f1.id, f1b.id).json()
    assert body["playback"] == {"available": True, "reason": None}
    assert body["preference"] == {"available": True, "allowed": False}  # sam doesn't manage Quality
    first, second = body["assets"]
    assert first["tier"]["profile"]["name"] == "Mine" and first["tier"]["tier"]["label"] == "Lossless"
    assert second["tier"]["compliance"] == "below_minimum" and second["tier"]["reasons"] == ["Lossy"]
    assert first["integrity"]["available"] is True and first["spectrogram"]["available"] is True
    # two recordings: no shared profile, never a preferred asset across them
    mixed = _compare(lib.admin, f1.id, f2.id).json()
    assert mixed["same_recording"] is False and mixed["assets"][1]["identity"]["same_recording"] is False
    assert mixed["assets"][1]["tier"]["compliance"] == "no_profile"
    assert mixed["preference"] == {"available": True, "allowed": False}
    assert mixed["level_match_lufs"] is None and mixed["level_match_source"] is None  # Two isn't analysed


def test_compare_falls_back_to_feature_analysis(lib: Any, db: Session) -> None:
    f1, f2, f3 = (db.get(AudioFile, lib.files[k].id) for k in ("f1", "f2", "f3"))
    assert f1 is not None and f2 is not None and f3 is not None
    for audio, lufs in ((f1, -11.0), (f2, -9.0)):
        db.add(AudioFeatures(audio_file_id=audio.id, analyzer_version=1, status="ok", file_size=audio.size_bytes,
                             file_mtime=audio.mtime, loudness_lufs=lufs, loudness_range_lu=5.0, peak_dbfs=-1.0))  # fmt: skip
    # features of other bytes don't count
    db.add(AudioFeatures(audio_file_id=f3.id, analyzer_version=1, status="ok", file_size=1, file_mtime=f3.mtime,
                         loudness_lufs=-3.0))  # fmt: skip
    db.commit()
    body = _compare(lib.admin, f1.id, f2.id).json()
    assert body["level_match_source"] == "feature_analysis" and body["level_match_lufs"] == -11.0
    assert [a["loudness"]["gain_db"] for a in body["assets"]] == [0.0, -2.0]
    assert body["assets"][0]["loudness"]["sources"] == ["feature_analysis", "quality_analysis"]
    stale = _compare(lib.admin, f1.id, f3.id).json()
    assert stale["level_match_lufs"] is None and stale["assets"][1]["loudness"]["sources"] == []


def test_compare_permissions_and_limits(lib: Any) -> None:
    f1, f1b, f1r, f3 = lib.files["f1"], lib.files["f1b"], lib.files["f1r"], lib.files["f3"]
    assert _compare(lib.admin, f1.id).status_code == 422
    assert _compare(lib.admin, f1.id, f1.id).status_code == 422  # two different assets
    assert _compare(lib.admin, *[uuid.uuid4() for _ in range(7)]).status_code == 422
    missing = _compare(lib.admin, f1.id, uuid.uuid4())
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"
    # retired assets only for people who manage Quality
    assert _compare(lib.sam, f1.id, f1r.id).status_code == 404
    retired = _compare(lib.admin, f1.id, f1r.id).json()["assets"][1]
    assert retired["status"] == "retired" and retired["playable"] is True
    # content restrictions
    assert _compare(lib.kid, f1.id, f3.id).status_code == 404
    assert _compare(lib.kid, f1.id, f1b.id).status_code == 200


def test_compare_a_recordings_own_assets(lib: Any, db: Session) -> None:
    one = lib.tracks["one"]
    sam = lib.sam.get(f"{API}/quality/compare", params={"track_id": str(one.id)}).json()
    assert [a["audio_file_id"] for a in sam["assets"]] == [str(lib.files["f1"].id), str(lib.files["f1b"].id)]
    admin = lib.admin.get(f"{API}/quality/compare", params={"track_id": str(one.id)}).json()
    assert [a["status"] for a in admin["assets"]] == [
        "present",
        "present",
        "retired",
    ]  # playing first, retired last
    alone = lib.sam.get(f"{API}/quality/compare", params={"track_id": str(lib.tracks["two"].id)})
    assert alone.status_code == 200 and len(alone.json()["assets"]) == 1  # one asset still shows
    assert (
        lib.kid.get(f"{API}/quality/compare", params={"track_id": str(lib.tracks["three"].id)}).status_code
        == 404
    )
    assert lib.sam.get(f"{API}/quality/compare", params={"track_id": str(uuid.uuid4())}).status_code == 404
    assert lib.sam.get(f"{API}/quality/compare").status_code == 422
    # a recording without a file of its own (a part of a compilation) has nothing to compare
    bare = _track(db, "Part", lib.artists["ada"])
    db.commit()
    r = lib.sam.get(f"{API}/quality/compare", params={"track_id": str(bare.id)})
    assert r.status_code == 422 and "no audio file of its own" in r.json()["error"]["message"]


# --- history and exports ------------------------------------------------------------------------------------------


@pytest.fixture
def entries(lib: Any, db: Session) -> dict[str, QualityHistory]:
    """Seven entries a minute apart (oldest first)."""
    sam, admin = lib.users["sam"], lib.users["admin"]
    one, two, three, four = (db.get(Track, lib.tracks[k].id) for k in ("one", "two", "three", "four"))
    formula = _track(db, "=1+2", lib.artists["ada"])
    flow = {"workflow_id": str(uuid.uuid4()), "execution_id": str(uuid.uuid4()), "depth": 0}
    made = {
        "analysed": quality_history.record(db, "analysis_completed", track=one, audio_file_id=lib.files["f1"].id,
                                           verified=True),
        "requested": quality_history.record(db, "upgrade_requested", track=two, actor=sam, origin=flow,
                                            details={"reason": "manual", "candidate": "Secret source"}),
        "profile": quality_history.record(db, "profile_changed", actor=admin, details={"name": "Admin's own"}),
        "preferred": quality_history.record(db, "preference_changed", track=three, actor=admin,
                                            details={"reason": "listening", "note": "private note"}),
        "replaced": quality_history.record(db, "asset_replaced", track=one, actor=sam, verified=True,
                                           before={"codec": "mp3", "bitrate_kbps": 320,
                                                   "tier": {"key": "acceptable", "label": "Acceptable"}},
                                           after={"codec": "flac", "lossless": True, "tier_key": "lossless"}),
        "failed": quality_history.record(db, "backup_failed", track=four, outcome="failed",
                                         details={"failure": "checksum_mismatch"}),
        "formula": quality_history.record(db, "classified", track=formula, details={"compliance": "acceptable"}),
    }  # fmt: skip
    base = utcnow().replace(microsecond=0) - timedelta(hours=1)
    for index, entry in enumerate(made.values()):
        entry.created_at = base + timedelta(minutes=index)
    db.commit()
    return made


def _ids(items: list[dict[str, Any]]) -> list[str]:
    return [item["id"] for item in items]


def test_history_lists_newest_first_with_filters(lib: Any, entries: dict[str, QualityHistory]) -> None:
    e = {k: str(v.id) for k, v in entries.items()}
    everything = lib.admin.get(HISTORY).json()
    assert _ids(everything["items"]) == list(reversed(list(e.values())))
    assert everything["next_cursor"] is None

    def ids(**params: Any) -> list[str]:
        r = lib.admin.get(HISTORY, params=params)
        assert r.status_code == 200, (params, r.text)
        return _ids(r.json()["items"])

    assert ids(action=["asset_replaced", "upgrade_requested"]) == [e["replaced"], e["requested"]]
    assert ids(outcome="failed") == [e["failed"]]
    assert ids(verified="true") == [e["replaced"], e["analysed"]]
    assert ids(track_id=str(lib.tracks["one"].id)) == [e["replaced"], e["analysed"]]
    assert ids(actor_id=str(lib.users["sam"].id)) == [e["replaced"], e["requested"]]
    since = entries["preferred"].created_at
    assert ids(since=since.isoformat(), until=entries["failed"].created_at.isoformat()) == [e["replaced"],
                                                                                          e["preferred"]]  # fmt: skip
    assert lib.admin.get(HISTORY, params={"action": "made_up"}).status_code == 422
    assert lib.admin.get(HISTORY, params={"outcome": "great"}).status_code == 422
    # paging: no entry twice, none missed
    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = lib.admin.get(HISTORY, params={"limit": 3, **({"cursor": cursor} if cursor else {})}).json()
        seen += _ids(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == _ids(everything["items"])
    # one recording's history
    track = lib.sam.get(f"{API}/tracks/{lib.tracks['one'].id}/quality/history").json()
    assert _ids(track["items"]) == [e["replaced"], e["analysed"]]
    assert lib.sam.get(f"{API}/tracks/{uuid.uuid4()}/quality/history").status_code == 404


def test_history_shows_people_only_what_they_may_see(lib: Any, entries: dict[str, QualityHistory]) -> None:
    e = {k: str(v.id) for k, v in entries.items()}
    admin = {item["id"]: item for item in lib.admin.get(HISTORY).json()["items"]}
    sam = {item["id"]: item for item in lib.sam.get(HISTORY).json()["items"]}
    kid = {item["id"]: item for item in lib.kid.get(HISTORY).json()["items"]}
    # managers see names, ids, every detail and where an automation came from
    assert admin[e["requested"]]["actor"] == {"kind": "person", "id": str(lib.users["sam"].id), "name": "Sam"}
    assert (
        admin[e["requested"]]["origin"]["kind"] == "flow" and "workflow_id" in admin[e["requested"]]["origin"]
    )
    assert admin[e["profile"]]["details"] == {"name": "Admin's own"}
    # others: no one else's profile changes, no names, plain details only
    assert e["profile"] not in sam
    assert sam[e["requested"]]["actor"] == {"kind": "you", "id": None, "name": None}
    assert sam[e["requested"]]["origin"] == {"kind": "flow"}
    assert sam[e["requested"]]["details"] == {"reason": "manual", "candidate": "Secret source"}  # their own
    assert sam[e["preferred"]]["actor"] == {"kind": "person", "id": None, "name": None}
    assert sam[e["preferred"]]["details"] == {"reason": "listening"}
    assert sam[e["analysed"]]["actor"] == {"kind": "sonara", "id": None, "name": None}
    assert sam[e["replaced"]]["before"]["codec"] == "mp3" and sam[e["replaced"]]["after"]["lossless"] is True
    # content restrictions: nothing about recordings kid can't see (Three is explicit), nor others' track-less entries
    assert e["preferred"] not in kid and e["profile"] not in kid
    assert e["analysed"] in kid and e["replaced"] in kid
    assert lib.kid.get(f"{API}/tracks/{lib.tracks['three'].id}/quality/history").status_code == 404
    # only managers ask what someone else did
    r = lib.sam.get(HISTORY, params={"actor_id": str(lib.users["admin"].id)})
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert lib.sam.get(HISTORY, params={"actor_id": str(lib.users["sam"].id)}).status_code == 200


def test_history_survives_deletions_and_storage_changes(lib: Any, db: Session,
                                                        entries: dict[str, QualityHistory]) -> None:  # fmt: skip
    before = {item["id"]: item for item in lib.admin.get(HISTORY).json()["items"]}
    # the bucket goes away (copies and backups move off it); Four is deleted
    for copy in db.scalars(select(MediaAssetLocation).where(MediaAssetLocation.location_id == lib.bucket.id)):
        db.delete(copy)
    for backup in db.scalars(select(AudioBackup).where(AudioBackup.location_id == lib.bucket.id)):
        backup.location_id = None
    db.delete(db.get(StorageLocation, lib.bucket.id))
    db.execute(delete(Track).where(Track.id == lib.tracks["four"].id))
    db.commit()
    after = {item["id"]: item for item in lib.admin.get(HISTORY).json()["items"]}
    assert set(after) == set(before)
    failed = after[str(entries["failed"].id)]
    assert failed["track_id"] is None and failed["track_title"] == "Four" and failed["artist_name"] == "Ada"
    for key, item in after.items():
        if key != str(entries["failed"].id):
            assert item == before[key]


def _export(api: ApiClient, **params: Any) -> Any:
    query = [(k, str(x)) for k, v in params.items() for x in (v if isinstance(v, list) else [v])]
    return api.get(f"{HISTORY}/export", params=query)


def test_exports_stream_csv_and_json(lib: Any, entries: dict[str, QualityHistory]) -> None:
    r = _export(lib.admin)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-disposition"].startswith('attachment; filename="sonara-quality-history-')
    assert r.headers["content-disposition"].endswith('.csv"')
    rows = list(csv.reader(io.StringIO(r.text)))
    assert tuple(rows[0]) == exports.CSV_COLUMNS
    assert len(rows) == 1 + len(entries)
    by_action = {row[1]: dict(zip(exports.CSV_COLUMNS, row, strict=True)) for row in rows[1:]}
    assert by_action["classified"]["track_title"] == "'=1+2"  # never a formula
    assert (
        by_action["asset_replaced"]["before_tier"] == "Acceptable"
        and by_action["asset_replaced"]["actor"] == "Sam"
    )
    assert by_action["asset_replaced"]["after_lossless"] == "true"
    assert by_action["upgrade_requested"]["origin"] == "flow"
    assert json.loads(by_action["backup_failed"]["details"]) == {"failure": "checksum_mismatch"}
    assert str(lib.music_dir) not in r.text and ".flac" not in r.text
    # JSON: the API's entries, every one, as one array
    j = _export(lib.admin, format="json")
    assert j.status_code == 200 and j.headers["content-type"].startswith("application/json")
    assert j.headers["content-disposition"].endswith('.json"')
    assert _ids(j.json()) == _ids(lib.admin.get(HISTORY).json()["items"])
    # filters apply; nothing matching is still a valid file
    assert [e["action"] for e in _export(lib.admin, format="json", action=["asset_replaced"]).json()] == [
        "asset_replaced"
    ]
    assert _export(lib.admin, format="json", outcome="cancelled").json() == []
    assert len(list(csv.reader(io.StringIO(_export(lib.admin, outcome="cancelled").text)))) == 1


def test_exports_follow_permissions(lib: Any, entries: dict[str, QualityHistory]) -> None:
    sam = _export(lib.sam, format="json").json()
    assert _ids(sam) == _ids(lib.sam.get(HISTORY).json()["items"])
    assert str(entries["profile"].id) not in _ids(sam)
    assert all(e["actor"].get("name") is None for e in sam)
    sam_csv = _export(lib.sam).text
    assert "Admin's own" not in sam_csv and "Sam" not in sam_csv and "private note" not in sam_csv
    kid = _export(lib.kid, format="json").json()
    assert str(entries["preferred"].id) not in _ids(kid) and "Three" not in json.dumps(kid)
    # bad filters fail before anything streams
    assert _export(lib.sam, actor_id=lib.users["admin"].id).status_code == 403
    assert _export(lib.sam, action="made_up").status_code == 422
    assert _export(lib.sam, format="xml").status_code == 422
