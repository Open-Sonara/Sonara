"""Phase 33 (§48): duplicate merges keep recording data, automatic merges stay away from different versions, credits
keep their origin through re-detection, reviewed links outlive their reviewer, duplicate classes, and relationships
across a storage migration."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFeatures,
    AudioFile,
    AudioFingerprint,
    Composition,
    DuplicateGroup,
    LibraryScan,
    MetadataLock,
    RecordingArtistCredit,
    RecordingFingerprint,
    RecordingRelationship,
    RecordingRelationshipReview,
    RecordingSimilarityScore,
    RecordingVersionAssignment,
    Track,
    User,
)
from sonara.providers.metadata import musicbrainz as mb
from sonara.services.library import duplicates, scanner
from sonara.services.versions import service as versions
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup, login
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration

RNG = np.random.default_rng(48)


def _print() -> np.ndarray:
    return RNG.integers(0, 2**32, size=900, dtype=np.uint64).astype(np.uint32)


def scan(db: Session) -> None:
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    db.expire_all()


def tracks(db: Session) -> dict[str, Track]:
    return {f"{t.title}|{t.primary_artists[0].name}": t for t in db.scalars(select(Track))}


def admin_id(db: Session) -> uuid.UUID:
    found = db.scalar(select(User.id).where(User.username == "admin"))
    assert found is not None
    return found


def fingerprint(db: Session, track: Track, values: np.ndarray) -> None:
    audio = track.primary_audio_file
    assert audio is not None
    db.add(AudioFingerprint(audio_file_id=audio.id, status="ok", duration_s=(track.duration_ms or 0) / 1000,
                            fingerprint=values.astype("<u4").tobytes(), file_size=audio.size_bytes,
                            file_mtime=audio.mtime))  # fmt: skip


def features(
    db: Session, track: Track, loudness: float, loudness_range: float = 6.0, peak: float = -1.0
) -> None:
    audio = track.primary_audio_file
    assert audio is not None
    db.add(AudioFeatures(audio_file_id=audio.id, analyzer_version=2, status="ok", file_size=audio.size_bytes,
                         file_mtime=audio.mtime, loudness_lufs=loudness, loudness_range_lu=loudness_range,
                         peak_dbfs=peak))  # fmt: skip


def groups(admin: ApiClient, **params: Any) -> list[dict[str, Any]]:
    r = admin.get("/api/v1/library/duplicates", params={"limit": 100, **params})
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


def members(group: dict[str, Any]) -> set[str]:
    return {m["track"]["title"] + "|" + m["track"]["format"]["codec"] for m in group["members"]}


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    make_flac(music_dir / "keep.flac", tags={"title": "Northern Light", "artist": "Aurora Field", "album": "Skies",
                                             "isrc": "GBAYE2100001"})  # fmt: skip
    make_mp3(music_dir / "copy.mp3", title="Northern Light", artist="Aurora Field", album="Skies (Deluxe)",
             isrc="GBAYE2100001", seconds=4.0)  # fmt: skip
    make_mp3(
        music_dir / "nightcore.mp3", title="Northern Light (Nightcore)", artist="NC Channel", album="Edits"
    )
    make_mp3(music_dir / "glass.mp3", title="Glass Rain", artist="Aurora Field", album="Skies")
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    scan(db)
    return {"admin": admin}


def _pair(db: Session) -> tuple[uuid.UUID, uuid.UUID]:
    """(the FLAC that is kept, the MP3 that is merged into it)."""
    rows = list(db.scalars(select(Track).where(Track.title == "Northern Light")))
    flac = next(t for t in rows if t.primary_audio_file and t.primary_audio_file.codec == "flac")
    mp3 = next(t for t in rows if t.id != flac.id)
    return flac.id, mp3.id


def test_merges_carry_recording_data_over(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    keep, gone = _pair(db)
    duplicates.detect(db)  # the same ISRC: one recording, found before anyone said more about the copies
    db.commit()
    found = tracks(db)
    nightcore, glass = found["Northern Light (Nightcore)|NC Channel"].id, found["Glass Rain|Aurora Field"].id
    me, now = admin_id(db), utcnow()
    song = Composition(title="Northern Light", title_normalized="northern light", origin="user", verified=True,
                       original_track_id=gone)  # fmt: skip
    medley = Composition(title="Glass Rain", title_normalized="glass rain")
    db.add_all([song, medley])
    db.flush()
    rva = RecordingVersionAssignment
    db.add_all([
        rva(track_id=keep, version_slug="explicit", status="suggested", origin="title", confidence=0.6),
        rva(track_id=gone, version_slug="explicit", status="confirmed", origin="user", confidence=1.0),
        rva(track_id=keep, version_slug="clean", status="suggested", origin="title", confidence=0.6),
        rva(track_id=gone, version_slug="clean", status="rejected", origin="user", confidence=1.0),
        rva(track_id=gone, version_slug="lofi", status="suggested", origin="tags", confidence=0.9),
        RecordingArtistCredit(track_id=gone, name="Max Martin", role="producer", origin="musicbrainz", confidence=0.95),
        RecordingArtistCredit(track_id=gone, name="DJ X", role="remixer", origin="title", confidence=0.8),
        RecordingArtistCredit(track_id=keep, name="dj x", role="remixer", origin="tags", confidence=0.9),
    ])  # fmt: skip
    rr = RecordingRelationship
    confirmed_song = rr(track_id=gone, kind="recording_of", composition_id=song.id, status="confirmed", origin="user",
                        method="manual", confidence=1.0, reviewed_by_id=me, reviewed_at=now)  # fmt: skip
    db.add_all([
        confirmed_song,
        rr(track_id=keep, kind="recording_of", composition_id=song.id, status="suggested", method="title",
           confidence=0.6),
        rr(track_id=gone, kind="recording_of", composition_id=medley.id, status="confirmed", origin="user",
           method="manual", confidence=1.0),
        # A nightcore edit made from the merged copy is an edit of the kept one afterwards.
        rr(track_id=nightcore, kind="derived_from", related_track_id=gone, status="confirmed", method="title",
           confidence=0.8, reviewed_by_id=me, reviewed_at=now),
        # Links between the two copies would point the kept track at itself; a loop through another recording too.
        rr(track_id=gone, kind="derived_from", related_track_id=keep, status="rejected", method="title",
           confidence=0.5, reviewed_by_id=me, reviewed_at=now),
        rr(track_id=keep, kind="derived_from", related_track_id=glass, status="confirmed", origin="user",
           method="manual", confidence=1.0),
        rr(track_id=glass, kind="derived_from", related_track_id=gone, status="confirmed", origin="user",
           method="manual", confidence=1.0),
        RecordingSimilarityScore(track_a_id=min(gone, nightcore, key=str), track_b_id=max(gone, nightcore, key=str),
                                 method="tempo", score=0.8),
        RecordingSimilarityScore(track_a_id=min(gone, keep, key=str), track_b_id=max(gone, keep, key=str),
                                 method="fingerprint", score=0.99),
        RecordingRelationshipReview(track_id=gone, subject="version_types", action="edit", user_id=me),
        RecordingFingerprint(fingerprint=b"\x00" * 8, file_sha256=b"\x01" * 32, track_id=gone),
    ])  # fmt: skip
    db.flush()
    db.add(RecordingRelationshipReview(track_id=gone, relationship_id=confirmed_song.id, subject="relationship",
                                       action="create", user_id=me))  # fmt: skip
    db.commit()

    (group,) = [g for g in groups(admin) if g["kind"] == "same_recording"]
    assert group["warnings"] == [] and group["duplicate_class"] == "quality_variant"  # FLAC and MP3
    r = admin.post(f"/api/v1/library/duplicates/{group['id']}/resolve",
                   json={"action": "merge", "keep_track_id": str(keep)})  # fmt: skip
    assert r.status_code == 200, r.text
    assert (r.json()["merged"], r.json()["warnings"], r.json()["dropped_links"]) == (1, [], 2)
    db.expire_all()
    assert db.get(Track, gone) is None

    # Version types: a person's decision beats detection; the rest moves.
    types = {
        a.version_slug: (a.status, a.origin) for a in db.scalars(select(rva).where(rva.track_id == keep))
    }
    assert types == {
        "explicit": ("confirmed", "user"),
        "clean": ("rejected", "user"),
        "lofi": ("suggested", "tags"),
    }
    # Credits: the same remixer once (the stronger origin), the producer moved.
    credits = {(c.role, c.name, c.origin) for c in db.scalars(select(RecordingArtistCredit)
                                                                .where(RecordingArtistCredit.track_id == keep))}  # fmt: skip
    assert credits == {("remixer", "dj x", "tags"), ("producer", "Max Martin", "musicbrainz")}
    # Relationships both ways: combined, moved, re-pointed; the self-link and the loop are dropped.
    links = {
        (r.kind, r.composition_id or r.related_track_id): r
        for r in db.scalars(select(rr).where(rr.track_id == keep))
    }
    assert set(links) == {("recording_of", song.id), ("recording_of", medley.id), ("derived_from", glass)}
    assert (links[("recording_of", song.id)].status, links[("recording_of", song.id)].origin) == (
        "confirmed",
        "user",
    )
    edit = db.scalar(select(rr).where(rr.track_id == nightcore))
    assert edit is not None and edit.related_track_id == keep and edit.status == "confirmed"
    assert (
        db.scalar(select(rr).where(rr.track_id == glass)) is None
    )  # glass -> keep would close keep -> glass
    assert db.get(Composition, song.id).original_track_id == keep  # type: ignore[union-attr]
    scores = {(s.track_a_id, s.track_b_id, s.method) for s in db.scalars(select(RecordingSimilarityScore))}
    assert scores == {(min(keep, nightcore, key=str), max(keep, nightcore, key=str), "tempo")}
    assert db.scalar(select(RecordingFingerprint.track_id)) == keep
    # The review trail follows the kept track (and the kept link); the merge itself is recorded.
    reviews = list(
        db.scalars(select(RecordingRelationshipReview).where(RecordingRelationshipReview.track_id == keep))
    )
    assert {(v.subject, v.action) for v in reviews} >= {("version_types", "edit"), ("relationship", "create"),
                                                         ("recording", "merge")}  # fmt: skip
    created = next(v for v in reviews if v.action == "create")
    assert created.relationship_id == links[("recording_of", song.id)].id
    merge = next(v for v in reviews if v.action == "merge")
    assert merge.details["merged_track_id"] == str(gone) and merge.details["group_id"] == group["id"]
    assert len(merge.details["dropped"]) == 2 and merge.user_id == me
    # Other Versions of the kept track still lists the nightcore edit.
    page = admin.get(f"/api/v1/tracks/{keep}/versions").json()
    assert [d["track"]["id"] for d in page["derivatives"]] == [str(nightcore)]

    # The review trail outlives its recording.
    db.delete(db.get(Track, keep))
    db.commit()
    assert (
        db.scalar(select(RecordingRelationshipReview).where(RecordingRelationshipReview.id == merge.id))
        is not None
    )


def test_locked_credits_stay_as_a_person_set_them(lib: dict[str, Any], db: Session) -> None:
    keep, gone = _pair(db)
    me = admin_id(db)
    db.add_all([
        RecordingArtistCredit(track_id=keep, name="Aurora Field", role="performer", origin="user", verified=True,
                              confidence=1.0),
        MetadataLock(entity_type="track", entity_id=keep, field="credits", locked_by_id=me),
        RecordingArtistCredit(track_id=gone, name="Somebody", role="uploader", origin="source", confidence=0.75),
    ])  # fmt: skip
    db.commit()
    summary = duplicates.merge_track_into(db, gone, keep)
    db.commit()
    assert [c.name for c in db.scalars(select(RecordingArtistCredit).where(RecordingArtistCredit.track_id == keep))] \
        == ["Aurora Field"]  # fmt: skip
    assert summary["dropped"] == [{"credit": {"role": "uploader", "name": "Somebody"},
                                   "reason": "the kept track's credits are locked"}]  # fmt: skip


def test_automatic_merges_skip_different_versions_and_songs(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    keep, gone = _pair(db)
    # The same file twice (tier 1), but someone confirmed different version types on each.
    db.execute(
        update(AudioFile).where(AudioFile.track_id.in_([keep, gone])).values(content_hash=b"\x07" * 32)
    )
    db.commit()
    for track_id, kinds in ((keep, ["live"]), (gone, ["acoustic"])):
        r = admin.put(f"/api/v1/tracks/{track_id}/version-types", json={"types": kinds})
        assert r.status_code == 200, r.text
    settings = admin.get("/api/v1/settings/duplicates").json()
    r = admin.put(
        "/api/v1/settings/duplicates", json={**settings, "action": "keep_best", "min_confidence": 0.9}
    )
    assert r.status_code == 200, r.text
    counts = duplicates.detect(db)
    db.commit()
    assert "auto_resolved" not in counts  # left for a person
    (group,) = [g for g in groups(admin) if g["kind"] == "exact"]
    assert group["status"] == "open" and group["duplicate_class"] == "identical_files"
    assert len(group["warnings"]) == 1 and "different confirmed version types" in group["warnings"][0]
    # Keeping suggested copies in bulk leaves it out too; a person merging it sees the warning again.
    bulk = admin.post(
        "/api/v1/library/duplicates/resolve", json={"group_ids": [group["id"]], "action": "keep_suggested"}
    )
    assert (bulk.json()["resolved"], bulk.json()["skipped"]) == (0, 1)

    # Confirmed recordings of different songs are held back the same way.
    admin.put(f"/api/v1/tracks/{gone}/version-types", json={"types": ["live"]})
    for track_id, title in ((keep, "Northern Light"), (gone, "Northern Lights")):
        song = admin.post("/api/v1/compositions", json={"title": title}).json()
        assert admin.post(f"/api/v1/tracks/{track_id}/relationships",
                          json={"kind": "recording_of", "composition_id": song["id"]}).status_code == 201  # fmt: skip
    counts = duplicates.detect(db)
    db.commit()
    assert "auto_resolved" not in counts
    (group,) = [g for g in groups(admin) if g["kind"] == "exact"]
    assert [w for w in group["warnings"] if "different songs" in w]
    merged = admin.post(f"/api/v1/library/duplicates/{group['id']}/resolve", json={"action": "merge"})
    assert merged.status_code == 200 and merged.json()["warnings"] == group["warnings"]
    # The kept track performs both songs now (a person merged them; nothing was lost).
    db.expire_all()
    kept = uuid.UUID(merged.json()["kept_track_id"])
    assert (
        len(list(db.scalars(select(RecordingRelationship).where(RecordingRelationship.track_id == kept))))
        == 2
    )


def test_detection_keeps_musicbrainz_credits_through_local_passes(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = lib["admin"]
    track = tracks(db)["Glass Rain|Aurora Field"]
    track.title = "Glass Rain (DJ Pulse Remix)"
    track.musicbrainz_recording_id = uuid.uuid4()
    db.commit()
    work = str(uuid.uuid4())
    answer: dict[str, Any] = {"relations": [
        {"type": "performance", "target-type": "work", "attributes": [], "work": {
            "id": work, "title": "Glass Rain",
            "relations": [{"type": "composer", "target-type": "artist", "artist": {"name": "Ana Composer"}}]}},
        {"type": "producer", "target-type": "artist", "artist": {"name": "Pro Ducer"}},
    ]}  # fmt: skip
    state = {"fail": False}

    def fake(path: str, params: dict[str, str], **_: Any) -> Any:
        if state["fail"]:
            raise mb.MusicBrainzError("unreachable")
        return answer

    monkeypatch.setattr(mb, "get_json", fake)

    def credits() -> dict[tuple[str, str], tuple[str, float, str | None]]:
        page = admin.get(f"/api/v1/tracks/{track.id}/versions").json()
        return {
            (c["role"], c["name"]): (c["origin"], c["confidence"], c["evidence"]) for c in page["credits"]
        }

    versions.detect_track(db, track, network=True)
    db.commit()
    first = credits()
    assert (
        first[("remixer", "DJ Pulse")][0] == "title" and first[("remixer", "DJ Pulse")][2] == "DJ Pulse Remix"
    )
    assert first[("composer", "Ana Composer")][:2] == ("musicbrainz", 0.95)
    assert first[("producer", "Pro Ducer")][0] == "musicbrainz"
    # "Detect again" (local evidence only) keeps what MusicBrainz said; so does a pass that can't reach it.
    assert admin.post(f"/api/v1/tracks/{track.id}/versions/detect").status_code == 200
    assert credits() == first
    state["fail"] = True
    db.expire_all()
    versions.detect_track(db, db.get(Track, track.id), network=True)  # type: ignore[arg-type]
    db.commit()
    assert credits() == first
    # MusicBrainz no longer names the producer: a pass that reached it removes it.
    state["fail"] = False
    answer["relations"] = answer["relations"][:1]
    db.expire_all()
    versions.detect_track(db, db.get(Track, track.id), network=True)  # type: ignore[arg-type]
    db.commit()
    assert ("producer", "Pro Ducer") not in credits() and ("composer", "Ana Composer") in credits()
    # The title no longer names the remixer: the local pass removes that one only.
    r = admin.patch(f"/api/v1/tracks/{track.id}", json={"title": "Glass Rain"})
    assert r.status_code == 200, r.text
    assert admin.post(f"/api/v1/tracks/{track.id}/versions/detect").status_code == 200
    assert set(credits()) == {("composer", "Ana Composer")}


def test_reviewed_links_survive_the_reviewers_account(lib: dict[str, Any], db: Session, app: Any) -> None:
    admin: ApiClient = lib["admin"]
    track = tracks(db)["Glass Rain|Aurora Field"]
    song = Composition(title="Glass Rain", title_normalized="glass rain")
    db.add(song)
    db.flush()
    link = RecordingRelationship(track_id=track.id, kind="recording_of", composition_id=song.id, status="suggested",
                                 method="title", confidence=0.6)  # fmt: skip
    db.add(link)
    db.commit()
    r = admin.post(
        "/api/v1/users", json={"username": "curator", "password": "curator-password", "roles": ["admin"]}
    )
    assert r.status_code == 201, r.text
    curator_id = r.json()["id"]
    with TestClient(app, base_url="http://testserver") as other:
        curator = login(other, "curator", "curator-password")
        assert (
            curator.patch(f"/api/v1/relationships/{link.id}", json={"status": "confirmed"}).status_code == 200
        )
    recent_database_point()  # Sonara Vault: deleting an account needs a recent database point
    assert admin.delete(f"/api/v1/users/{curator_id}").status_code == 204
    db.expire_all()
    row = db.get(RecordingRelationship, link.id)
    assert row is not None and row.reviewed_by_id is None and row.reviewed_at is not None
    # Detection finds nothing supporting the link any more, but a person confirmed it: it stays, and so does its song.
    versions.detect_track(db, db.get(Track, track.id))  # type: ignore[arg-type]
    db.commit()
    assert versions.prune_compositions(db) == 0
    db.commit()
    db.expire_all()
    assert db.get(RecordingRelationship, link.id) is not None and db.get(Composition, song.id) is not None


def test_duplicate_classes(client: TestClient, music_dir: Path, db: Session) -> None:
    make_flac(
        music_dir / "nl.flac", tags={"title": "Northern Light", "artist": "Aurora Field", "album": "Skies"}
    )
    make_mp3(music_dir / "nl.mp3", title="Northern Light", artist="Aurora Field", album="Skies", seconds=3.0)
    make_mp3(music_dir / "echo1.mp3", title="Echo", artist="Valley", album="One")
    make_mp3(music_dir / "echo2.mp3", title="Echo", artist="Valley", album="Two")
    make_mp3(music_dir / "echo-live.mp3", title="Echo (Live)", artist="Valley", album="Live")
    make_mp3(music_dir / "tide1.mp3", title="Tide", artist="Harbor", album="Tide")
    make_mp3(music_dir / "tide2.mp3", title="Tide", artist="Harbor", album="Tide (Deluxe)")
    make_mp3(music_dir / "glow.mp3", title="Glow", artist="Neon", album="Glow")
    make_mp3(music_dir / "glow-fast.mp3", title="Glow (Sped Up)", artist="Neon", album="Glow", seconds=2.5)
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    scan(db)
    rows = list(db.scalars(select(Track)))
    by_album = {(t.title, t.album.title if t.album else None): t for t in rows}
    nl, echo, tide = _print(), _print(), _print()
    for track in rows:
        if track.title == "Northern Light":
            fingerprint(db, track, nl)
        elif track.title == "Echo":
            fingerprint(db, track, echo)
        elif track.title == "Tide":
            fingerprint(db, track, tide)
    # The two "Tide" copies sound the same, but one is mastered much louder: another mastering.
    features(db, by_album[("Tide", "Tide")], -14.0)
    features(db, by_album[("Tide", "Tide (Deluxe)")], -7.5)
    features(db, by_album[("Echo", "One")], -9.0)
    features(db, by_album[("Echo", "Two")], -9.1)
    db.commit()
    duplicates.detect(db)
    db.commit()
    found = groups(admin) + groups(admin, tier=4)
    classes = {g["duplicate_class"]: g for g in found}
    assert members(classes["quality_variant"]) == {"Northern Light|flac", "Northern Light|mp3"}
    assert classes["quality_variant"]["tier"] == 2
    assert members(classes["re_encode"]) == {"Echo|mp3"} and classes["re_encode"]["tier"] == 2
    mastering = classes["mastering"]
    assert mastering["tier"] == 4 and mastering["kind"] == "related"
    assert {m["track"]["title"] for m in mastering["members"]} == {"Tide"}
    assert all("mastering" in m["reasons"] for m in mastering["members"])
    assert {m["track"]["title"] for m in classes["independent_performance"]["members"]} == {
        "Echo",
        "Echo (Live)",
    }
    assert {m["track"]["title"] for m in classes["modified_performance"]["members"]} == {
        "Glow",
        "Glow (Sped Up)",
    }
    # Related recordings are never merged; differently mastered copies included.
    r = admin.post(f"/api/v1/library/duplicates/{mastering['id']}/resolve", json={"action": "merge"})
    assert r.status_code == 409
    assert db.scalar(select(DuplicateGroup.duplicate_class).where(DuplicateGroup.id == uuid.UUID(mastering["id"]))) \
        == "mastering"  # fmt: skip


def test_relationships_survive_a_storage_migration(client: TestClient, music_dir: Path, db: Session) -> None:
    from tests.integration.storage_jobs_helpers import files, library, migrate
    from tests.storage_helpers import create_local_location

    admin = complete_setup(client)
    root = library(admin, db, music_dir / "lib", [
        {"file": "a.mp3", "title": "Shooting Stars", "artist": "Bag Raiders"},
        {"file": "b.mp3", "title": "Shooting Stars (Nightcore)", "artist": "NightcoreReality"},
    ])  # fmt: skip
    by_title = {t.title: t for t in db.scalars(select(Track))}
    original, edit = by_title["Shooting Stars"], by_title["Shooting Stars (Nightcore)"]
    admin.put(f"/api/v1/tracks/{edit.id}/version-types", json={"types": ["nightcore"]})
    made = admin.post(f"/api/v1/tracks/{edit.id}/relationships",
                      json={"kind": "derived_from", "related_track_id": str(original.id)})  # fmt: skip
    assert made.status_code == 201, made.text
    admin.put(f"/api/v1/tracks/{edit.id}/credits", json={"credits": [{"name": "Bag Raiders", "role": "performer"},
                                                                      {"name": "NightcoreReality", "role": "editor"}]})  # fmt: skip
    before = {f.id: f.track_id for f in files(db, root)}

    folder = music_dir / "elsewhere"
    folder.mkdir()
    home = create_local_location(admin, str(folder))
    admin.post(f"/api/v1/storage/locations/{home['id']}/test")
    assert admin.post(f"/api/v1/storage/locations/{home['id']}/enable").status_code == 200
    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": home["id"]})  # fmt: skip
    assert job["state"] == "completed", job
    db.expire_all()
    moved = {a.id: a for a in db.scalars(select(AudioFile).where(AudioFile.id.in_(before)))}
    assert {a.id: a.track_id for a in moved.values()} == before  # same files, same recordings
    assert all(a.library_root.path == str(folder.resolve()) for a in moved.values())
    page = admin.get(f"/api/v1/tracks/{edit.id}/versions").json()
    assert [d["track"]["id"] for d in page["derived_from"]] == [str(original.id)]
    assert [t["slug"] for t in page["types"]] == ["nightcore"]
    assert {(c["role"], c["name"]) for c in page["credits"]} == {("performer", "Bag Raiders"),
                                                                 ("editor", "NightcoreReality")}  # fmt: skip
    others = admin.get(f"/api/v1/tracks/{original.id}/versions").json()
    assert [d["track"]["id"] for d in others["derivatives"]] == [str(edit.id)]


def test_merging_across_albums_keeps_the_other_release(lib: dict[str, Any], db: Session) -> None:
    """§48.2: the same recording on two releases is two tracks; merging them keeps the other release, which lists the
    kept track as an appearance."""
    from sonara.models import Album
    from sonara.services.library import catalog

    admin: ApiClient = lib["admin"]
    keep, _ = _pair(db)
    deluxe = db.scalar(select(Album).where(Album.title == "Skies (Deluxe)"))
    assert deluxe is not None
    deluxe_id = deluxe.id
    duplicates.detect(db)
    db.commit()
    (group,) = [g for g in groups(admin) if g["kind"] == "same_recording"]
    r = admin.post(f"/api/v1/library/duplicates/{group['id']}/resolve",
                   json={"action": "merge", "keep_track_id": str(keep)})  # fmt: skip
    assert r.status_code == 200, r.text

    page = admin.get(f"/api/v1/albums/{deluxe.id}").json()
    assert page["tracks"] == [] and page["track_count"] == 1
    (appearance,) = page["appearances"]
    assert appearance["track"]["id"] == str(keep) and appearance["track"]["album"]["title"] == "Skies"
    assert (appearance["track_number"], appearance["source"]) == (1, "merge")
    listed = admin.get("/api/v1/albums", params={"limit": 50}).json()["items"]
    counts = {a["title"]: a["track_count"] for a in listed}
    assert (counts["Skies (Deluxe)"], counts["Skies"]) == (1, 2)
    assert (
        admin.get(f"/api/v1/albums/{db.scalar(select(Track.album_id).where(Track.id == keep))}").json()[
            "appearances"
        ]
        == []
    )  # its own album doesn't list it twice
    # Scans' clean-up keeps an album that only has appearances; it goes with the last of them.
    catalog.prune_orphans(db)
    db.commit()
    assert db.get(Album, deluxe.id) is not None
    db.delete(db.get(Track, keep))
    db.commit()
    catalog.prune_orphans(db)
    db.commit()
    db.expire_all()
    assert db.get(Album, deluxe_id) is None
