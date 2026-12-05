"""Sonara Quality (Phase 36), QP with a database: official profiles (read-only, copied, exported and imported as
templates), personal and shared profiles and their permissions, assignments and the effective profile (inheritance
order with sources, genre priority, personal and collection profiles), the recording status (classification, events,
history, accepting and approving fallbacks, the classify job), the preview, one ranking (``refresh_availability``
with the pin and the evaluator, unchanged without Quality; duplicate merges with a suspected transcode) and the
smart playlist fields."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioAnalysisResult,
    AudioFile,
    Collection,
    Genre,
    LibraryRoot,
    QualityHistory,
    QualityJob,
    QualityProfile,
    QualityProfileAssignment,
    RecordingQualityStatus,
    Track,
    TrackArtist,
    TrackGenre,
    User,
)
from sonara.services.library import catalog, duplicates
from sonara.services.quality import jobs, profiles, status
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"

LADDER = [
    {"key": "lossless", "label": "Lossless", "kind": "preferred", "rules": [{"lossless": True}]},
    {"key": "high", "label": "High lossy", "kind": "acceptable",
     "rules": [{"codecs": ["mp3", "opus"], "min_bitrate_kbps": {"mp3": 256, "opus": 128}}]},
    {"key": "low", "label": "Low lossy", "kind": "temporary", "rules": [{"codecs": ["mp3", "opus"]}]},
]  # fmt: skip


# --- helpers ------------------------------------------------------------------------------------------------------


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


class _Session:
    """Another person signed in (closed at the end of the test)."""

    def __init__(self, app: Any, name: str) -> None:
        self.raw = TestClient(app, base_url="http://testserver")
        self.raw.__enter__()
        self.api = login(self.raw, name, f"{name}-password-1")

    def close(self) -> None:
        self.raw.__exit__(None, None, None)


@pytest.fixture
def people(app: Any, client: TestClient) -> Any:
    admin = complete_setup(client)
    _person(admin, "sam", "user")
    _person(admin, "lea", "library_manager")
    _person(admin, "kid", "restricted")
    sessions = {name: _Session(app, name) for name in ("sam", "lea", "kid")}
    yield {"admin": admin, **{name: s.api for name, s in sessions.items()}}
    for s in sessions.values():
        s.close()


def _root(db: Session, admin: ApiClient, path: Path) -> LibraryRoot:
    r = admin.post(f"{API}/library/roots", json={"name": f"Root {uuid.uuid4().hex[:6]}", "path": str(path),
                                                 "read_only": True})  # fmt: skip
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    return root


def _artist(db: Session, name: str) -> Artist:
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower())
    db.add(artist)
    db.flush()
    return artist


def _track(db: Session, title: str, *, artist: Artist | None = None, album: Album | None = None) -> Track:
    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None,
                  search_text=title.lower(), available=True)  # fmt: skip
    db.add(track)
    db.flush()
    if artist is not None:
        db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
        db.flush()
    return track


def _file(db: Session, root: LibraryRoot, track: Track, name: str, *, codec: str = "mp3", bitrate: int = 320,
          status_: str = "present", primary: bool = True) -> AudioFile:  # fmt: skip
    lossless = codec in ("flac", "alac", "pcm")
    audio = AudioFile(track_id=track.id, library_root_id=root.id, relative_path=name, size_bytes=8_000_000,
                      mtime=utcnow(), codec=codec, container=codec, bitrate_kbps=bitrate, sample_rate_hz=44100,
                      duration_ms=200_000, lossless=lossless, status=status_)  # fmt: skip
    db.add(audio)
    db.flush()
    if primary:
        track.primary_audio_file_id = audio.id
        db.flush()
    return audio


def _analysis(db: Session, audio: AudioFile, authenticity: str) -> None:
    db.add(AudioAnalysisResult(audio_file_id=audio.id, algorithm_version=1, status="ok", measured={}, spectral={},
                               claims={}, diagnostics=[], authenticity=authenticity, authenticity_confidence=0.9))  # fmt: skip
    db.flush()


def _system_profile(db: Session, name: str, tier_list: list[dict[str, Any]] | None = None,
                    **settings: Any) -> QualityProfile:  # fmt: skip
    profile = QualityProfile(scope="system", name=name, origin="user",
                             settings=profiles.validate_settings({"tiers": tier_list or LADDER, **settings}))  # fmt: skip
    db.add(profile)
    db.flush()
    return profile


def _assign(
    db: Session, profile: QualityProfile, kind: str, target: uuid.UUID | None, priority: int = 0
) -> None:
    db.add(
        QualityProfileAssignment(profile_id=profile.id, target_kind=kind, target_id=target, priority=priority)
    )
    db.flush()


def _effective(api: ApiClient, track: Track) -> dict[str, Any]:
    r = api.get(f"{API}/quality/effective", params={"track_id": str(track.id)})
    assert r.status_code == 200, r.text
    return r.json()[str(track.id)]  # type: ignore[no-any-return]


# --- profiles -----------------------------------------------------------------------------------------------------


def test_officials_are_read_only_copyable_and_listed_first(people: Any, db: Session) -> None:
    admin, sam = people["admin"], people["sam"]
    listing = admin.get(f"{API}/quality/profiles").json()
    keys = [p["official_key"] for p in listing["items"]]
    assert keys[:8] == list(profiles.OFFICIAL_KEYS)
    assert all(not p["editable"] and p["official"] for p in listing["items"][:8])
    assert listing["options"]["can_manage"] is True and "opus" in [
        c["key"] for c in listing["options"]["codecs"]
    ]
    assert [t["key"] for t in listing["default_settings"]["tiers"]] == ["lossless", "high", "fallback"]
    hybrid = next(p for p in listing["items"] if p["official_key"] == "hybrid_cloud")
    assert {r["key"]: r["on"] for r in hybrid["relies_on"]} == {"storage_streaming.variants_enabled": False,
                                                                "storage.routing.audio": False}  # fmt: skip
    official = listing["items"][0]
    r = admin.patch(f"{API}/quality/profiles/{official['id']}", json={"name": "Mine now"})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "official_profile"
    assert admin.delete(f"{API}/quality/profiles/{official['id']}").status_code == 409
    copied = sam.post(f"{API}/quality/profiles/{official['id']}/copy", json={}).json()
    assert copied["scope"] == "personal" and copied["editable"] and copied["name"].endswith("(copy)")
    settings = copied["settings"]
    settings["tiers"][0]["label"] = "Only verified"
    changed = sam.patch(f"{API}/quality/profiles/{copied['id']}", json={"settings": settings}).json()
    assert changed["version"] == 2 and changed["settings"]["tiers"][0]["label"] == "Only verified"
    assert (
        sam.patch(f"{API}/quality/profiles/{copied['id']}", json={"settings": settings}).json()["version"]
        == 2
    )
    # officials are created once, on first use, and never twice
    admin.get(f"{API}/quality/profiles")
    assert len(db.scalars(select(QualityProfile).where(QualityProfile.official_key.isnot(None))).all()) == 8


def test_personal_and_shared_profile_permissions(people: Any, db: Session) -> None:
    admin, sam, lea, kid = people["admin"], people["sam"], people["lea"], people["kid"]
    body = {"name": "Mine", "settings": {"tiers": LADDER}}
    mine = sam.post(f"{API}/quality/profiles", json=body)
    assert mine.status_code == 201 and mine.json()["scope"] == "personal"
    shared = sam.post(f"{API}/quality/profiles", json={**body, "scope": "system"})
    assert shared.status_code == 403 and shared.json()["error"]["details"]["missing"] == ["quality.manage"]
    shared = lea.post(f"{API}/quality/profiles", json={**body, "name": "House", "scope": "system"})
    assert shared.status_code == 201
    house = shared.json()["id"]
    assert sam.patch(f"{API}/quality/profiles/{house}", json={"name": "Taken"}).status_code == 403
    assert sam.get(f"{API}/quality/profiles/{house}").status_code == 200  # shared profiles are visible
    assert admin.get(f"{API}/quality/profiles/{mine.json()['id']}").status_code == 404  # personal ones aren't
    assert kid.get(f"{API}/quality/profiles").status_code == 403
    bad = sam.post(f"{API}/quality/profiles", json={"name": "Bad", "settings": {"tiers": [
        {"key": "x", "label": "X", "kind": "preferred", "rules": [{"codecs": ["opus"], "min_bitrate_kbps": {"mp3": 1}}]}
    ]}})  # fmt: skip
    assert bad.status_code == 422
    assert "settings.tiers.0.rules.0.min_bitrate_kbps" in bad.json()["error"]["details"]["fields"]
    # assignments, a recording's own profile and fallback decisions need quality.manage
    assert (
        sam.put(f"{API}/quality/assignments", json={"target_kind": "server", "profile_id": house}).status_code
        == 403
    )
    track = _track(db, "Song")
    db.commit()
    assert sam.put(f"{API}/tracks/{track.id}/quality/profile", json={"profile_id": house}).status_code == 403
    assert sam.post(f"{API}/tracks/{track.id}/quality/accept-fallback", json={}).status_code == 403
    assert sam.post(f"{API}/tracks/{track.id}/quality/approve-fallback").status_code == 403
    # a personal profile or one waiting for review can't be assigned
    r = lea.put(f"{API}/quality/assignments", json={"target_kind": "server", "profile_id": mine.json()["id"]})
    assert r.status_code == 404  # someone else's personal profile
    own = lea.post(f"{API}/quality/profiles", json={**body, "name": "Lea's"}).json()
    r = lea.put(f"{API}/quality/assignments", json={"target_kind": "server", "profile_id": own["id"]})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "personal_profile"
    r = lea.put(f"{API}/quality/assignments", json={"target_kind": "album", "target_id": str(uuid.uuid4()),
                                                    "profile_id": house})  # fmt: skip
    assert r.status_code == 404


def test_template_round_trip_needs_review(people: Any, db: Session, dispatched: list[Any]) -> None:
    from sonara.core.errors import ValidationFailed
    from sonara.services import templates

    admin = people["admin"]
    source = admin.post(f"{API}/quality/profiles", json={"name": "Source", "scope": "system", "settings": {
        "tiers": LADDER, "monitoring": {"enabled": True}}}).json()  # fmt: skip
    portable = admin.get(f"{API}/quality/profiles/{source['id']}/export").json()
    assert portable["format"] == "sonara.quality_profile" and source["id"] not in str(portable)
    imported = admin.post(
        f"{API}/quality/profiles/import", json={"content": portable, "name": "Imported"}
    ).json()
    profile, review = imported["profile"], imported["review"]
    assert profile["needs_review"] and profile["origin"] == "import" and profile["scope"] == "personal"
    assert profile["settings"]["monitoring"]["enabled"] is False
    assert [i["field"] for i in review["turned_off"]] == ["monitoring.enabled"]
    assert profile["settings"]["tiers"] == source["settings"]["tiers"]
    r = admin.put(f"{API}/quality/personal-profile", json={"profile_id": profile["id"]})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "needs_review"
    assert admin.post(f"{API}/quality/profiles/{profile['id']}/review").json()["needs_review"] is False
    copy = admin.post(f"{API}/quality/profiles/{profile['id']}/copy", json={"scope": "system"}).json()
    assert admin.put(f"{API}/quality/assignments", json={"target_kind": "server",
                                                         "profile_id": copy["id"]}).status_code == 200  # fmt: skip
    # the same content as a registry template
    manifest = templates.validate({"id": "org.example.quality-tiers", "kind": "quality_profile", "name": "Shared tiers",
                                   "version": "1.0.0", "content": portable})  # fmt: skip
    applied = templates.apply(db, _admin(db), manifest)
    created = db.get(QualityProfile, uuid.UUID(applied["profile_id"]))
    assert created is not None and created.origin == "template" and created.needs_review
    assert applied["review"]["needs_review"] is True
    with pytest.raises(ValidationFailed):  # a newer format is refused before anything is created
        templates.validate({"id": "org.example.quality-new", "kind": "quality_profile", "name": "New", "version": "1.0.0",
                            "content": {**portable, "version": 2}})  # fmt: skip


# --- assignments and the effective profile ------------------------------------------------------------------------


def test_inheritance_order_with_sources(people: Any, db: Session, music_dir: Path) -> None:
    admin = people["admin"]
    root = _root(db, admin, music_dir)
    artist = _artist(db, "Band")
    album = Album(title="Record", title_normalized="record", album_artist_id=artist.id)
    db.add(album)
    db.flush()
    genre = Genre(name="Jazz", slug=f"jazz-{uuid.uuid4().hex[:6]}")
    db.add(genre)
    db.flush()
    track = _track(db, "Song", artist=artist, album=album)
    db.add(TrackGenre(track_id=track.id, genre_id=genre.id, source="tags", confidence=1.0))
    _file(db, root, track, "song.mp3")
    db.commit()
    assert _effective(admin, track) == {"profile_id": None, "name": None, "version": None, "source": None,
                                        "shared": True, "limited": []}  # fmt: skip
    levels = [("server", None), ("library_root", root.id), ("genre", genre.id), ("artist", artist.id),
              ("album", album.id), ("track", track.id)]  # fmt: skip
    for kind, target in levels:
        profile = _system_profile(db, f"P {kind}")
        _assign(db, profile, kind, target)
        db.commit()
        found = _effective(admin, track)
        assert (found["source"], found["name"], found["shared"]) == (kind, f"P {kind}", True), kind
    # removing the closest level falls back to the next one
    r = admin.get(f"{API}/quality/assignments", params={"target_kind": "track"}).json()["items"]
    assert r[0]["target_name"] == "Song" and r[0]["profile_name"] == "P track"
    assert admin.delete(f"{API}/quality/assignments/{r[0]['id']}").status_code == 204
    assert _effective(admin, track)["source"] == "album"
    listing = admin.get(f"{API}/quality/assignments").json()["items"]
    assert [a["target_kind"] for a in listing] == ["server", "library_root", "genre", "artist", "album"]


def test_genre_priority_parents_and_user_genres(people: Any, db: Session) -> None:
    admin = people["admin"]
    parent = Genre(name="Electronic", slug=f"electronic-{uuid.uuid4().hex[:6]}")
    db.add(parent)
    db.flush()
    child = Genre(name="Ambient", slug=f"ambient-{uuid.uuid4().hex[:6]}", parent_id=parent.id)
    other = Genre(name="Bossa", slug=f"bossa-{uuid.uuid4().hex[:6]}")
    db.add_all([child, other])
    db.flush()
    track = _track(db, "Drift")
    db.add(TrackGenre(track_id=track.id, genre_id=child.id, source="tags", confidence=1.0))
    db.add(TrackGenre(track_id=track.id, genre_id=other.id, source="tags", confidence=1.0))
    p_parent, p_other = _system_profile(db, "Parent genre"), _system_profile(db, "Other genre")
    _assign(db, p_parent, "genre", parent.id, priority=0)
    _assign(db, p_other, "genre", other.id, priority=0)
    db.commit()
    assert (
        _effective(admin, track)["name"] == "Other genre"
    )  # equal priority: by genre name (Bossa < Electronic)
    assignment = db.scalar(
        select(QualityProfileAssignment).where(QualityProfileAssignment.target_id == parent.id)
    )
    assert assignment is not None
    assignment.priority = 10
    db.commit()
    assert _effective(admin, track)["name"] == "Parent genre"  # higher priority wins; parents count
    # a person's own genres override the automatic ones
    db.add(TrackGenre(track_id=track.id, genre_id=other.id, source="user", confidence=1.0))
    db.commit()
    assert _effective(admin, track)["name"] == "Other genre"


def test_personal_and_collection_profiles_are_not_shared(
    people: Any, db: Session, dispatched: list[Any]
) -> None:
    admin, sam = people["admin"], people["sam"]
    track = _track(db, "Song")
    house = _system_profile(db, "House")
    _assign(db, house, "server", None)
    db.commit()
    mine = sam.post(f"{API}/quality/profiles", json={"name": "Mine", "settings": {"tiers": LADDER}}).json()
    assert (
        sam.put(f"{API}/quality/personal-profile", json={"profile_id": mine["id"]}).json()["profile"]["id"]
        == mine["id"]
    )
    assert sam.get(f"{API}/quality/personal-profile").json()["profile"]["name"] == "Mine"
    found = _effective(sam, track)
    assert (found["source"], found["shared"], found["name"]) == ("personal", False, "Mine")
    assert _effective(admin, track)["source"] == "server"
    view = sam.get(f"{API}/tracks/{track.id}/quality").json()
    assert view["profile"]["name"] == "House" and view["personal"]["profile"]["name"] == "Mine"
    row = db.get(RecordingQualityStatus, track.id)
    assert row is not None and row.profile_id == house.id and row.profile_source == "server"  # the shared one
    assert sam.put(f"{API}/quality/personal-profile", json={"profile_id": None}).json()["profile"] is None
    # collections: their assignment, else their collection profile's reference; shared only for system ones
    collection = Collection(scope="system", owner_id=None, kind="dynamic", name="Jazz", definition={})
    db.add(collection)
    db.flush()
    collected = _system_profile(db, "Collected")
    _assign(db, collected, "collection", collection.id)
    db.commit()
    one = profiles.effective(db, [track.id], collection_id=collection.id)[track.id]
    assert (one.name, one.source, one.shared) == ("Collected", "collection", True)
    assert (
        profiles.effective(db, [track.id])[track.id].name == "House"
    )  # collections never change the shared status
    personal = Collection(
        scope="personal", owner_id=_admin(db).id, kind="dynamic", name="Mine", definition={}
    )
    db.add(personal)
    db.flush()
    _assign(db, collected, "collection", personal.id)
    assert profiles.effective(db, [track.id], collection_id=personal.id)[track.id].shared is False


def test_replace_without_backup_is_limited_until_allowed(people: Any, db: Session) -> None:
    track = _track(db, "Song")
    risky = _system_profile(db, "Risky", replacement="replace_without_backup")
    _assign(db, risky, "server", None)
    db.commit()
    assert _effective(people["admin"], track)["limited"] == ["replace_without_backup"]


# --- status -------------------------------------------------------------------------------------------------------


def test_status_classifies_and_announces_changes(people: Any, db: Session, music_dir: Path,
                                                 monkeypatch: pytest.MonkeyPatch, dispatched: list[Any]) -> None:  # fmt: skip
    from sonara.services.quality import events

    emitted: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(events, "emit", lambda db_, kind, payload: emitted.append((kind, payload)))
    admin = people["admin"]
    root = _root(db, admin, music_dir)
    track = _track(db, "Song")
    flac = _file(db, root, track, "song.flac", codec="flac", bitrate=900)
    other = _track(db, "Other")
    _file(db, root, other, "other.mp3", bitrate=320)
    db.commit()
    house = admin.post(f"{API}/quality/profiles", json={"name": "House", "scope": "system", "settings": {
        "tiers": LADDER, "fallback": {"mode": "temporary", "minimum_tier": "high"}}}).json()  # fmt: skip
    assert admin.put(f"{API}/quality/assignments", json={"target_kind": "server",
                                                         "profile_id": house["id"]}).status_code == 200  # fmt: skip
    classify = db.scalar(select(QualityJob).where(QualityJob.kind == "classify"))
    assert classify is not None and classify.job_key == "quality:classify"
    assert status.refresh_dirty(db) == 2  # governed recordings without a row are assessed
    db.commit()
    row = db.get(RecordingQualityStatus, track.id)
    assert row is not None and (row.compliance, row.tier_key, row.tier_kind) == (
        "preferred",
        "lossless",
        "preferred",
    )
    assert row.desired_tier_rank == 0 and row.assessed_audio_file_id == flac.id and not row.dirty
    assert db.get(RecordingQualityStatus, other.id).compliance == "acceptable"  # type: ignore[union-attr]
    assert db.scalar(select(QualityHistory).where(QualityHistory.action == "classified",
                                                  QualityHistory.track_id == track.id)) is not None  # fmt: skip
    assert status.refresh_dirty(db) == 0  # nothing left
    # the lossless file goes missing and only a low MP3 remains: below the minimum, announced once
    flac.status = "missing"
    _file(db, root, track, "song.mp3", bitrate=128)
    catalog.refresh_availability(db, [track.id])
    assert db.get(RecordingQualityStatus, track.id).dirty  # type: ignore[union-attr]
    status.refresh_dirty(db)
    db.commit()
    violations = [p for kind, p in emitted if kind == "quality.profile_violation"]
    assert len(violations) == 1 and violations[0]["track_id"] == track.id
    assert violations[0]["previous_compliance"] == "preferred" and violations[0]["tier_key"] == "low"
    assert status.refresh(db, [track.id]) == []  # unchanged: no second event
    assert len([k for k, _ in emitted if k == "quality.profile_violation"]) == 1
    # the lossless file is back: the desired tier is reached
    flac.status = "present"
    catalog.refresh_availability(db, [track.id])
    status.refresh_dirty(db)
    db.commit()
    achieved = [p for kind, p in emitted if kind == "quality.target_achieved"]
    assert achieved == [{"track_id": track.id, "profile_id": uuid.UUID(house["id"]), "tier_key": "lossless",
                         "audio_file_id": flac.id}]  # fmt: skip
    # a profile change bumps its version, marks the rows dirty and starts the job again
    settings = house["settings"]
    settings["tiers"][1]["rules"][0]["min_bitrate_kbps"] = {"mp3": 320, "opus": 160}
    changed = admin.patch(f"{API}/quality/profiles/{house['id']}", json={"settings": settings}).json()
    assert changed["version"] == 2
    db.expire_all()
    assert db.get(RecordingQualityStatus, other.id).dirty  # type: ignore[union-attr]
    view = admin.get(f"{API}/tracks/{other.id}/quality").json()
    assert view["status"]["dirty"] is False and view["profile"]["version"] == 2
    assert view["compliance"] == "acceptable" and view["tier"]["key"] == "high"
    assert {d["key"] for d in view["dimensions"]} >= {"encoding", "integrity", "authenticity", "profile"}
    assert view["status"]["assessed_file"]["codec"] == "mp3"


def test_accepting_and_approving_fallbacks(people: Any, db: Session, music_dir: Path,
                                           monkeypatch: pytest.MonkeyPatch, dispatched: list[Any]) -> None:  # fmt: skip
    from sonara.services.quality import events

    emitted: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(events, "emit", lambda db_, kind, payload: emitted.append((kind, payload)))
    admin, lea = people["admin"], people["lea"]
    root = _root(db, admin, music_dir)
    low, best = _track(db, "Low"), _track(db, "Best")
    low_file = _file(db, root, low, "low.mp3", bitrate=128)
    _file(db, root, best, "best.flac", codec="flac", bitrate=900)
    ask = _system_profile(db, "Ask", fallback={"mode": "ask"})
    _assign(db, ask, "server", None)
    db.commit()
    view = lea.get(f"{API}/tracks/{low.id}/quality").json()
    assert view["compliance"] == "temporary" and view["needs_approval"] and view["actions"]["approve"]
    approved = lea.post(f"{API}/tracks/{low.id}/quality/approve-fallback").json()
    assert approved["needs_approval"] is False and approved["approval"] is not None
    assert approved["compliance"] == "temporary"  # it stays a temporary fallback
    assert ("quality.fallback_accepted", {"track_id": low.id, "audio_file_id": low_file.id, "tier_key": "low",
                                          "permanent": False}) in emitted  # fmt: skip
    accepted = lea.post(f"{API}/tracks/{low.id}/quality/accept-fallback", json={"permanent": True}).json()
    assert accepted["status"]["accepted_permanently"] and accepted["actions"]["undo_accept"]
    assert sum(1 for k, p in emitted if k == "quality.fallback_accepted" and p["permanent"]) == 1
    lea.post(f"{API}/tracks/{low.id}/quality/accept-fallback", json={"permanent": True})  # twice: nothing new
    assert sum(1 for k, p in emitted if k == "quality.fallback_accepted" and p["permanent"]) == 1
    undone = lea.post(f"{API}/tracks/{low.id}/quality/accept-fallback", json={"permanent": False}).json()
    assert undone["status"]["accepted_permanently"] is False
    actions = [h.action for h in db.scalars(select(QualityHistory).where(QualityHistory.track_id == low.id))]
    assert actions.count("fallback_accepted") == 2 and actions.count("fallback_approved") == 1
    r = lea.post(f"{API}/tracks/{best.id}/quality/accept-fallback", json={"permanent": True})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "nothing_to_accept"
    r = lea.post(f"{API}/tracks/{best.id}/quality/approve-fallback")
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "not_temporary"
    # a recording's own profile, set from its page
    strict = _system_profile(db, "Strict", fallback={"mode": "strict"})
    db.commit()
    own = lea.put(f"{API}/tracks/{low.id}/quality/profile", json={"profile_id": str(strict.id)}).json()
    assert own["profile"]["source"] == "track" and own["compliance"] == "below_minimum"
    assert (
        lea.put(f"{API}/tracks/{low.id}/quality/profile", json={"profile_id": None}).json()["profile"][
            "source"
        ]
        == "server"
    )


def test_classify_job_assesses_in_batches(people: Any, db: Session, music_dir: Path, dispatched: list[Any],
                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = people["admin"]
    root = _root(db, admin, music_dir)
    for n in range(5):
        _file(db, root, _track(db, f"Song {n}"), f"{n}.mp3")
    house = _system_profile(db, "House")
    db.commit()
    monkeypatch.setattr(status, "BATCH", 2)
    assert admin.put(f"{API}/quality/assignments", json={"target_kind": "server",
                                                         "profile_id": str(house.id)}).status_code == 200  # fmt: skip
    job = db.scalar(select(QualityJob).where(QualityJob.kind == "classify"))
    assert job is not None and ("quality.job", {"job_id": str(job.id)}) in dispatched
    db.commit()
    assert jobs.run(job.id) == "completed"
    db.expire_all()
    done = db.get(QualityJob, job.id)
    assert done is not None and done.result["assessed"] == 5 and done.progress == 1.0
    assert db.query(RecordingQualityStatus).filter(RecordingQualityStatus.dirty.is_(False)).count() == 5
    # the reconcile pass picks up what turns dirty later
    status.mark_all_dirty(db)
    assert status.refresh_dirty(db) == 5


def test_preview_counts_honestly(people: Any, db: Session, music_dir: Path) -> None:
    admin = people["admin"]
    root = _root(db, admin, music_dir)
    _file(db, root, _track(db, "Lossless"), "a.flac", codec="flac", bitrate=900)
    _file(db, root, _track(db, "High"), "b.mp3", bitrate=320)
    _file(db, root, _track(db, "Low"), "c.mp3", bitrate=96)
    unknown = _track(db, "Unknown")
    _file(db, root, unknown, "d.opus", codec="opus", bitrate=0)
    db.commit()
    r = admin.post(f"{API}/quality/profiles/preview", json={"settings": {"tiers": LADDER, "fallback": {
        "mode": "acceptable"}}})  # fmt: skip
    assert r.status_code == 200, r.text
    preview = r.json()
    assert preview["sampled"] == preview["total"] == 4
    assert preview["counts"] == {"preferred": 1, "acceptable": 1, "temporary": 0, "below_minimum": 1,
                                 "not_assessable": 1, "unavailable": 0}  # fmt: skip
    assert (
        preview["not_assessable"] == 1 and preview["not_assessable_reasons"][0]["code"] == "bitrate_unknown"
    )
    assert {t["key"]: t["count"] for t in preview["tiers"]} == {"lossless": 1, "high": 1, "low": 1}
    assert db.scalar(select(RecordingQualityStatus).limit(1)) is None  # a preview stores nothing


def test_deleting_a_profile_removes_its_assignments(people: Any, db: Session, dispatched: list[Any]) -> None:
    admin = people["admin"]
    house = admin.post(f"{API}/quality/profiles", json={"name": "House", "scope": "system",
                                                        "settings": {"tiers": LADDER}}).json()  # fmt: skip
    admin.put(f"{API}/quality/assignments", json={"target_kind": "server", "profile_id": house["id"]})
    assert admin.get(f"{API}/quality/profiles/{house['id']}").json()["used_by"] == 1
    assert admin.delete(f"{API}/quality/profiles/{house['id']}").status_code == 204
    assert admin.get(f"{API}/quality/assignments").json()["items"] == []
    actions = {h.action for h in db.scalars(select(QualityHistory))}
    assert {"profile_created", "profile_assigned", "profile_deleted"} <= actions


# --- one ranking --------------------------------------------------------------------------------------------------


def test_refresh_availability_keeps_the_pin_and_follows_the_profile(
    people: Any, db: Session, music_dir: Path
) -> None:
    root = _root(db, people["admin"], music_dir)
    track = _track(db, "Song")
    mp3 = _file(db, root, track, "song.mp3", bitrate=320)
    flac = _file(db, root, track, "song.flac", codec="flac", bitrate=900, primary=False)
    db.commit()
    catalog.refresh_availability(db, [track.id])
    db.refresh(track)
    assert track.primary_audio_file_id == flac.id  # without Quality: lossless first, as before
    track.preferred_audio_file_id = mp3.id
    catalog.refresh_availability(db, [track.id])
    db.refresh(track)
    assert track.primary_audio_file_id == mp3.id  # the pin wins
    track.preferred_audio_file_id = None
    small = _system_profile(db, "Small files", [
        {"key": "efficient", "label": "Efficient", "kind": "preferred",
         "rules": [{"codecs": ["mp3", "opus"], "min_bitrate_kbps": {"mp3": 256}}]},
        {"key": "rest", "label": "Rest", "kind": "acceptable", "rules": [{}]},
    ])  # fmt: skip
    _assign(db, small, "server", None)
    catalog.refresh_availability(db, [track.id])
    db.refresh(track)
    assert track.primary_audio_file_id == mp3.id  # the profile prefers the MP3
    track.preferred_audio_file_id = flac.id
    catalog.refresh_availability(db, [track.id])
    db.refresh(track)
    assert track.primary_audio_file_id == flac.id  # and the pin still wins over the profile


def test_duplicates_keep_best_skips_a_suspected_transcode(people: Any, db: Session, music_dir: Path) -> None:
    root = _root(db, people["admin"], music_dir)
    suspect, honest = _track(db, "Song"), _track(db, "Song")
    flac = _file(db, root, suspect, "suspect.flac", codec="flac", bitrate=900)
    _file(db, root, honest, "honest.mp3", bitrate=320)
    db.commit()
    ids = [suspect.id, honest.id]
    assert duplicates.choose(db, ids, "keep_best") == suspect.id  # nothing known: lossless first
    _analysis(db, flac, "possible_lossy_origin")
    assert duplicates.choose(db, ids, "keep_best") == suspect.id  # a "possible" verdict isn't proof
    db.execute(AudioAnalysisResult.__table__.update().where(AudioAnalysisResult.audio_file_id == flac.id)
               .values(authenticity="likely_lossy_origin"))  # fmt: skip
    assert duplicates.choose(db, ids, "keep_best") == honest.id
    real = _track(db, "Song")
    _file(db, root, real, "real.flac", codec="flac", bitrate=900)  # added after the suspect
    assert duplicates.choose(db, [suspect.id, real.id], "prefer_lossless") == real.id
    assert duplicates.best_track(db, ids) == honest.id
    assert duplicates.best_of(duplicates.qualities(db, ids), ids) == honest.id
    # a manager's verdict overrides the analysis
    db.execute(AudioAnalysisResult.__table__.update().where(AudioAnalysisResult.audio_file_id == flac.id)
               .values(authenticity_override="confirmed_by_source"))  # fmt: skip
    assert duplicates.choose(db, ids, "keep_best") == suspect.id
    # under a shared profile the profile's ranking decides
    small = _system_profile(db, "Small", [
        {"key": "mp3", "label": "MP3", "kind": "preferred", "rules": [{"codecs": ["mp3"]}]},
        {"key": "rest", "label": "Rest", "kind": "acceptable", "rules": [{}]},
    ])  # fmt: skip
    _assign(db, small, "server", None)
    assert duplicates.choose(db, ids, "keep_best") == honest.id


# --- smart playlist fields ----------------------------------------------------------------------------------------


def test_smart_playlist_quality_fields(people: Any, db: Session, music_dir: Path) -> None:
    from sonara.core.errors import ValidationFailed
    from sonara.services.discovery import rules

    root = _root(db, people["admin"], music_dir)
    good, temp, none = _track(db, "Good"), _track(db, "Temp"), _track(db, "None")
    _file(db, root, good, "good.flac", codec="flac", bitrate=900)
    _file(db, root, temp, "temp.mp3", bitrate=128)
    _file(db, root, none, "none.mp3", bitrate=320)
    house = _system_profile(db, "House")
    _assign(db, house, "track", good.id)
    _assign(db, house, "track", temp.id)
    status.refresh(db, [good.id, temp.id])
    db.commit()
    user_id = _admin(db).id

    def matching(field: str, op: str, value: Any = None) -> set[str]:
        condition: dict[str, Any] = {"field": field, "op": op}
        if value is not None:
            condition["value"] = value
        tree = rules.validate({"match": "all", "rules": [condition]}, db)
        return set(db.scalars(select(Track.title).where(rules.compile_rules(db, tree, user_id))))

    assert matching("quality_tier", "eq", "preferred") == {"Good"}
    assert matching("quality_tier", "ne", "preferred") == {"Temp", "None"}
    assert matching("quality_tier", "empty") == {"None"}
    assert matching("quality_compliance", "eq", "temporary") == {"Temp"}
    assert matching("quality_compliance", "eq", "no_profile") == {"None"}
    assert matching("temporary_fallback", "eq", True) == {"Temp"}
    assert matching("temporary_fallback", "eq", False) == {"Good", "None"}
    with pytest.raises(ValidationFailed):
        rules.validate(
            {"match": "all", "rules": [{"field": "quality_compliance", "op": "eq", "value": "great"}]}, db
        )
    fields = {f["name"]: f for f in people["admin"].get(f"{API}/smart-playlists/fields").json()["fields"]}
    assert fields["quality_tier"]["kind"] == "quality_tier" and fields["temporary_fallback"]["kind"] == "bool"
