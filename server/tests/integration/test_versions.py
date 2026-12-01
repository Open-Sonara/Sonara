"""Phase 18: compositions, version types, credits, relationships, duplicates, preferences, statistics, Rewind."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFeatures,
    AudioFingerprint,
    Composition,
    DuplicateGroup,
    DuplicateMember,
    LibraryScan,
    RecordingRelationship,
    Track,
    User,
)
from sonara.services import matching
from sonara.services.library import duplicates, organize, scanner
from sonara.services.rewind import report
from sonara.services.settings import validate_template
from sonara.services.statistics import period
from sonara.services.versions import prefs
from sonara.services.versions import service as versions
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

SONGS = {
    "original": ("Shooting Stars", "Bag Raiders", 200),
    "nightcore": ("Shooting Stars (Nightcore)", "NightcoreReality", 160),
    "acoustic": ("Shooting Stars (Acoustic Cover)", "Jane Doe", 210),
    "named_cover": ("Shooting Stars (Bag Raiders cover)", "Jane Doe", 205),
    "live": ("Shooting Stars (Live)", "Bag Raiders", 230),
    "remaster": ("Shooting Stars (2026 Remaster)", "Bag Raiders", 200),
    "other_band": ("Shooting Stars", "Other Band", 180),
    "drive": ("Night Drive", "Neon Coast", 190),
}


def _features(db: Session, track: Track, bpm: float, key: str) -> None:
    audio = track.primary_audio_file
    assert audio is not None
    db.add(AudioFeatures(audio_file_id=audio.id, analyzer_version=1, status="ok", file_size=audio.size_bytes,
                         file_mtime=audio.mtime, bpm=bpm, musical_key=key, mode="major"))  # fmt: skip


def _fingerprint(db: Session, track: Track, values: np.ndarray) -> None:
    audio = track.primary_audio_file
    assert audio is not None
    db.add(AudioFingerprint(audio_file_id=audio.id, status="ok", duration_s=(track.duration_ms or 0) / 1000,
                            fingerprint=values.astype("<u4").tobytes(), file_size=audio.size_bytes,
                            file_mtime=audio.mtime))  # fmt: skip


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    for key, (title, artist, seconds) in SONGS.items():
        make_mp3(music_dir / f"{key}.mp3", title=title, artist=artist, album=f"{artist} album", seconds=seconds,
                 genre="Synthpop" if key == "original" else ("Folk" if key == "acoustic" else None))  # fmt: skip
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t.title + "|" + t.primary_artists[0].name: t for t in db.scalars(select(Track))}
    ids = {key: tracks[f"{title}|{artist}"].id for key, (title, artist, _) in SONGS.items()}
    # Local analysis: the nightcore edit is 1.25x faster and four semitones higher than the original.
    _features(db, tracks["Shooting Stars|Bag Raiders"], 120.0, "C")
    _features(db, tracks["Shooting Stars (Nightcore)|NightcoreReality"], 150.0, "E")
    # The remaster has the same fingerprint as the original.
    prints = np.random.default_rng(7).integers(0, 2**32, size=900, dtype=np.uint64).astype(np.uint32)
    _fingerprint(db, tracks["Shooting Stars|Bag Raiders"], prints)
    _fingerprint(db, tracks["Shooting Stars (2026 Remaster)|Bag Raiders"], prints)
    db.commit()
    versions.run_pending()
    versions.run_pending()  # versions that waited for their original
    db.expire_all()
    return {"admin": admin, "ids": ids}


def rel(db: Session, track: uuid.UUID, kind: str = "recording_of") -> list[RecordingRelationship]:
    return list(db.scalars(select(RecordingRelationship).where(RecordingRelationship.track_id == track,
                                                               RecordingRelationship.kind == kind)))  # fmt: skip


def test_detection_relationships_and_review(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    types = admin.get("/api/v1/version-types").json()["items"]
    assert {t["slug"] for t in types} >= {"cover", "nightcore", "slowed_reverb", "8d_audio", "remastered"}
    assert next(t for t in types if t["slug"] == "nightcore")["track_count"] == 1

    original = admin.get(f"/api/v1/tracks/{ids['original']}/versions").json()
    assert original["types"] == [] and original["original"]["missing"] is False
    comp_id = original["compositions"][0]["composition"]["id"]
    comp = db.get(Composition, uuid.UUID(comp_id))
    assert (
        comp is not None
        and comp.original_track_id == ids["original"]
        and comp.original_artist_name == "Bag Raiders"
    )

    # A cover that names the original artist is a confident suggestion, but text alone never confirms a link
    # (Phase 33); one that doesn't name it waits for review with less confidence; a song by someone else that only
    # shares the title is never linked.
    (named,) = rel(db, ids["named_cover"])
    assert named.status == "suggested" and str(named.composition_id) == comp_id
    assert named.confidence == 0.89 and named.evidence["text_only"] is True
    (acoustic,) = rel(db, ids["acoustic"])
    assert acoustic.status == "suggested" and acoustic.confidence <= 0.5
    assert all(str(r.composition_id) != comp_id for r in rel(db, ids["other_band"]))
    (live,) = rel(db, ids["live"])
    assert live.status == "suggested" and rel(db, ids["live"], "derived_from") == []  # a new performance

    # Nightcore: tempo and pitch moved together -> suggested, derived from the original recording.
    nightcore = admin.get(f"/api/v1/tracks/{ids['nightcore']}/versions").json()
    assert [t["slug"] for t in nightcore["types"]] == ["nightcore"]
    (derived,) = nightcore["derived_from"]
    assert derived["track"]["id"] == str(ids["original"]) and derived["relationship"]["status"] == "suggested"
    assert derived["relationship"]["evidence"]["tempo"]["kind"] == "nightcore"
    # The remaster: the same fingerprint and performer -> confirmed, derived from the original.
    (remaster,) = rel(db, ids["remaster"], "derived_from")
    assert remaster.status == "confirmed" and remaster.evidence["fingerprint"] == 1.0

    review = admin.get("/api/v1/versions/review").json()
    suggested = {r["track_id"] for r in review["relationships"]}
    assert {str(ids["acoustic"]), str(ids["live"]), str(ids["nightcore"])} <= suggested
    # Confirming the nightcore edit keeps the original performers; the uploader becomes the editor.
    confirm = admin.post("/api/v1/versions/review", json={"relationship_ids": [derived["relationship"]["id"]],
                                                         "status": "confirmed"})  # fmt: skip
    assert confirm.status_code == 200
    credits = {
        (c["role"], c["name"])
        for c in admin.get(f"/api/v1/tracks/{ids['nightcore']}/versions").json()["credits"]
    }
    assert {("performer", "Bag Raiders"), ("editor", "NightcoreReality")} <= credits
    # Rejecting a wrong suggestion sticks, even when detection runs again.
    assert (
        admin.patch(f"/api/v1/relationships/{acoustic.id}", json={"status": "rejected"}).json()["status"]
        == "rejected"
    )
    admin.post(f"/api/v1/tracks/{ids['acoustic']}/versions/detect")
    db.expire_all()
    assert [r.status for r in rel(db, ids["acoustic"])] == ["rejected"]
    # Other Versions of the original lists the confirmed and suggested versions, not the rejected one.
    others = {
        o["track"]["id"]: o
        for o in admin.get(f"/api/v1/tracks/{ids['original']}/versions").json()["other_versions"]
    }
    assert (
        str(ids["named_cover"]) in others
        and str(ids["nightcore"]) in others
        and str(ids["acoustic"]) not in others
    )
    assert others[str(ids["nightcore"])]["types"] == ["nightcore"]
    # Tracks say what they are.
    track = admin.get("/api/v1/tracks", params={"ids": [str(ids["nightcore"])]}).json()["items"][0]
    assert track["version_types"] == ["nightcore"] and track["composition_id"] == comp_id


def test_manual_corrections_credits_mashups_and_cycles(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    comp_id = admin.get(f"/api/v1/tracks/{ids['original']}/versions").json()["compositions"][0][
        "composition"
    ]["id"]

    # People's version types win over detection.
    out = admin.put(
        f"/api/v1/tracks/{ids['live']}/version-types", json={"types": ["live", "acoustic"]}
    ).json()
    assert {t["slug"]: t["status"] for t in out["types"]} == {"acoustic": "confirmed", "live": "confirmed"}
    admin.post(f"/api/v1/tracks/{ids['live']}/versions/detect")
    again = admin.get(f"/api/v1/tracks/{ids['live']}/versions").json()
    assert {t["slug"] for t in again["types"] if t["status"] == "confirmed"} == {"live", "acoustic"}
    assert (
        admin.put(f"/api/v1/tracks/{ids['live']}/version-types", json={"types": ["bogus"]}).status_code == 422
    )

    # Credits: cover artists keep their own attribution; manual credits lock out automatic ones.
    cover = admin.put(f"/api/v1/tracks/{ids['acoustic']}/credits", json={"credits": [
        {"name": "Jane Doe", "role": "cover_artist"}, {"name": "Bag Raiders", "role": "original_artist"}]}).json()  # fmt: skip
    assert cover["credits_locked"] is True and {c["role"] for c in cover["credits"]} == {
        "cover_artist",
        "original_artist",
    }
    assert admin.put(f"/api/v1/tracks/{ids['acoustic']}/credits",
                     json={"credits": [{"name": "X", "role": "drummer"}]}).status_code == 422  # fmt: skip
    # Confirm the acoustic cover by hand: it belongs to the composition, its performer stays Jane Doe.
    made = admin.post(f"/api/v1/tracks/{ids['acoustic']}/relationships",
                      json={"kind": "recording_of", "composition_id": comp_id}).json()  # fmt: skip
    assert made["status"] == "confirmed" and made["origin"] == "user"
    track = admin.get("/api/v1/tracks", params={"ids": [str(ids["acoustic"])]}).json()["items"][0]
    assert [a["name"] for a in track["artists"]] == ["Jane Doe"]

    # Mashups perform several compositions.
    mashup_comp = admin.post("/api/v1/compositions", json={"title": "Night Drive", "original_artist": "Neon Coast",
                                                           "original_track_id": str(ids["drive"])}).json()  # fmt: skip
    for target in (comp_id, mashup_comp["id"]):
        assert admin.post(f"/api/v1/tracks/{ids['other_band']}/relationships",
                          json={"kind": "recording_of", "composition_id": target}).status_code == 201  # fmt: skip
    mashup = admin.get(f"/api/v1/tracks/{ids['other_band']}/versions").json()
    assert {c["composition"]["id"] for c in mashup["compositions"]} >= {comp_id, mashup_comp["id"]}

    # Derivations never loop.
    assert admin.post(f"/api/v1/tracks/{ids['drive']}/relationships",
                      json={"kind": "derived_from", "related_track_id": str(ids["other_band"])}).status_code == 201  # fmt: skip
    loop = admin.post(f"/api/v1/tracks/{ids['other_band']}/relationships",
                      json={"kind": "derived_from", "related_track_id": str(ids["drive"])})  # fmt: skip
    assert loop.status_code == 422

    # Compositions: genres of the composition and of each recording stay separate.
    composition = admin.get(f"/api/v1/compositions/{comp_id}").json()
    assert [g["name"] for g in composition["genres"]] == ["Synthpop"]  # from the original recording
    assert composition["original_track"]["id"] == str(ids["original"])
    assert {r["track"]["id"] for r in composition["recordings"]} >= {
        str(ids["acoustic"]),
        str(ids["named_cover"]),
    }
    acoustic_genres = admin.get("/api/v1/tracks", params={"ids": [str(ids["acoustic"])]}).json()["items"][0][
        "genres"
    ]
    assert [g["name"] for g in acoustic_genres] == ["Folk"]
    folk = next(g for g in admin.get("/api/v1/genres").json()["items"] if g["name"] == "Folk")
    assert [
        g["name"]
        for g in admin.put(f"/api/v1/compositions/{comp_id}/genres", json=[folk["id"]]).json()["genres"]
    ] == ["Folk"]
    assert [
        g["name"]
        for g in admin.get("/api/v1/tracks", params={"ids": [str(ids["original"])]}).json()["items"][0][
            "genres"
        ]
    ] == ["Synthpop"]

    # Artist pages separate own songs, covers by them and covers of their songs (confirmed links; the named cover
    # was only suggested, so someone confirms it).
    (named,) = rel(db, ids["named_cover"])
    assert admin.patch(f"/api/v1/relationships/{named.id}", json={"status": "confirmed"}).status_code == 200
    artists = {a["name"]: a["id"] for a in admin.get("/api/v1/artists", params={"limit": 50}).json()["items"]}
    bag = admin.get(f"/api/v1/artists/{artists['Bag Raiders']}/versions").json()
    assert str(ids["original"]) in {t["id"] for t in bag["own"]}
    assert {str(ids["acoustic"]), str(ids["named_cover"])} <= {t["id"] for t in bag["covers_of"]}
    jane = admin.get(f"/api/v1/artists/{artists['Jane Doe']}/versions").json()
    assert {t["id"] for t in jane["covers_by"]} == {str(ids["acoustic"]), str(ids["named_cover"])}

    # Deleting one recording never deletes the others (or the composition).
    gone = db.get(Track, ids["named_cover"])
    db.delete(gone)
    db.commit()
    db.expire_all()
    assert db.get(Track, ids["original"]) is not None and db.get(Composition, uuid.UUID(comp_id)) is not None
    # Deleting a composition keeps its recordings.
    assert admin.delete(f"/api/v1/compositions/{mashup_comp['id']}").status_code == 204
    assert db.get(Track, ids["drive"]) is not None

    # Version types: administrators add their own; built-ins stay.
    created = admin.post(
        "/api/v1/version-types", json={"name": "Phonk Remix", "category": "derivative"}
    ).json()
    assert created["slug"] == "phonk_remix" and created["builtin"] is False
    assert admin.delete("/api/v1/version-types/cover").status_code == 409
    assert admin.delete("/api/v1/version-types/phonk_remix").status_code == 204


def test_duplicates_never_merge_versions(lib: dict[str, Any], db: Session) -> None:
    # The remaster has the same fingerprint as the original, but it is another version: no duplicate group.
    duplicates.detect(db)
    db.flush()
    pairs = {frozenset(m.track_id for m in db.scalars(select(DuplicateMember).where(DuplicateMember.group_id == g.id)))
             for g in db.scalars(select(DuplicateGroup).where(DuplicateGroup.tier <= 3))}  # fmt: skip
    ids = lib["ids"]
    assert not any({ids["original"], ids["remaster"]} <= p for p in pairs)
    assert not any({ids["original"], ids["acoustic"]} <= p for p in pairs)


def test_search_follows_version_preferences(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    nightcore_rel = rel(db, ids["nightcore"])[0]
    admin.patch(f"/api/v1/relationships/{nightcore_rel.id}", json={"status": "confirmed"})

    def found(**preferences: Any) -> list[str]:
        assert admin.put("/api/v1/me/version-preferences", json=preferences).status_code == 200
        response = admin.get("/api/v1/search", params={"q": "shooting stars", "limit": 20})
        assert response.status_code == 200, response.text
        return [t["id"] for t in response.json()["tracks"]]

    everything = found()
    assert str(ids["nightcore"]) in everything
    # Any preference orders the same results (search used to fail with them: round() of a float in Postgres).
    for preferences in (
        {"mode": "prefer_original"},
        {"mode": "prefer_types", "preferred_types": ["nightcore"]},
        {"explicit": "clean"},
        {"separate_versions": True},
    ):
        assert sorted(found(**preferences)) == sorted(everything)
    # An excluded version still shows, last.
    excluded = found(excluded_types=["nightcore"])
    assert sorted(excluded) == sorted(everything) and excluded[-1] == str(ids["nightcore"])


def test_preferences_matching_browsing_statistics_and_rewind(
    lib: dict[str, Any], db: Session, app: Any
) -> None:
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    nightcore_rel = rel(db, ids["nightcore"])[0]
    admin.patch(f"/api/v1/relationships/{nightcore_rel.id}", json={"status": "confirmed"})
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None

    bad = admin.put("/api/v1/me/version-preferences", json={"mode": "prefer_types", "preferred_types": []})
    assert bad.status_code == 422
    assert admin.put("/api/v1/me/version-preferences", json={"excluded_types": ["cover"], "preferred_types": ["cover"],
                                                             "mode": "prefer_types"}).status_code == 422  # fmt: skip
    saved = admin.put("/api/v1/me/version-preferences", json={"mode": "prefer_types", "preferred_types": ["nightcore"],
                                                              "substitute_in_imports": True}).json()  # fmt: skip
    assert saved["preferred_types"] == ["nightcore"] and saved["substitute_in_imports"] is True

    # Imports: the reference is the original; with "prefer nightcore" and substitution the nightcore edit is used.
    ref = matching.TrackRef(title="Shooting Stars", artists=("Bag Raiders",), duration_ms=200_000)
    plain = matching.match(db, ref, matching.Thresholds())
    assert plain.best is not None and plain.best[0] == ids["original"]
    chosen = matching.match(db, ref, matching.Thresholds(), prefs.load(db, user))
    assert chosen.best is not None and chosen.best[0] == ids["nightcore"]
    assert chosen.best[1].factors["substituted_from"] == str(ids["original"])
    # Excluded versions never decide automatically (here the original is marked live by hand).
    admin.put(f"/api/v1/tracks/{ids['original']}/version-types", json={"types": ["live"]})
    blocked = matching.match(db, ref, matching.Thresholds(), prefs.Prefs(excluded_types=["live"]))
    assert blocked.best is None or blocked.best[0] != ids["original"]
    admin.put(f"/api/v1/tracks/{ids['original']}/version-types", json={"types": []})

    # Browse a version type; smart playlists can ask for it.
    browse = admin.get("/api/v1/version-types/nightcore/tracks").json()["items"]
    assert [t["id"] for t in browse] == [str(ids["nightcore"])]
    smart = admin.post("/api/v1/smart-playlists", json={"name": "Nightcore", "rules": {"match": "all", "rules": [
        {"field": "version_type", "op": "eq", "value": "nightcore"}]}})  # fmt: skip
    assert smart.status_code == 201, smart.text
    entries = admin.get(f"/api/v1/playlists/{smart.json()['playlist']['id']}/entries").json()["items"]
    assert [e["track"]["id"] for e in entries] == [str(ids["nightcore"])]

    # Statistics per recording and per composition.
    now = datetime.now(UTC)
    for n, key in enumerate(("original", "original", "nightcore")):
        assert admin.post("/api/v1/playback/events", json={
            "client_event_id": f"v{n}", "track_id": str(ids[key]), "started_at": (now - timedelta(minutes=40 - n * 5)).isoformat(),
            "played_ms": 150_000, "final": True}).status_code == 200  # fmt: skip
    top = admin.get("/api/v1/statistics/compositions").json()["items"]
    assert top[0]["plays"] == 3 and {r["plays"] for r in top[0]["recordings"]} == {2, 1}
    composition = admin.get(f"/api/v1/compositions/{top[0]['composition']['id']}").json()
    assert composition["plays"] == 3

    # Rewind: the song across versions, and how much listening went to alternative versions.
    p = period(db, user, range_="all")
    cards = {c["type"]: c for c in report.version_cards(db, user, p)}
    assert cards["top_composition"]["plays"] == 3 and cards["top_composition"]["versions"] == 2
    assert cards["version_mix"]["favorite_type"]["slug"] == "nightcore"
    assert 0.3 < cards["version_mix"]["alternative_share"] < 0.4

    # Folder templates know versions.
    assert validate_template("{performing_artist}/{version_type}/{original_title} - {title}.{ext}")
    values = organize.template_values(artist="NightcoreReality", album_artist=None, album=None,
                                      title="Shooting Stars (Nightcore)")  # fmt: skip
    assert values["version_type"] == "Nightcore" and values["original_title"] == "Shooting Stars"
    assert organize.render("{artist}/{version_type}/{title}", organize.template_values(
        artist="Bag Raiders", album_artist=None, album=None, title="Shooting Stars"), "mp3") == "Bag Raiders/Shooting Stars.mp3"  # fmt: skip

    # A standard user can read versions but not change them.
    admin.post("/api/v1/users", json={"username": "user1", "password": "user1-password", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        listener = login(c, "user1", "user1-password")
        assert listener.get(f"/api/v1/tracks/{ids['original']}/versions").status_code == 200
        assert (
            listener.put(f"/api/v1/tracks/{ids['live']}/version-types", json={"types": []}).status_code == 403
        )
        assert listener.get("/api/v1/versions/review").status_code == 403
        assert listener.post("/api/v1/version-types", json={"name": "X"}).status_code == 403
    assert utcnow()  # keep the import used


def test_forgetting_links_and_pruning_single_recording_songs(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    (acoustic,) = rel(db, ids["acoustic"])
    comp_id = acoustic.composition_id
    # Forgetting an automatic link deletes it instead of rejecting it, so detection may suggest it again.
    assert admin.delete(f"/api/v1/relationships/{acoustic.id}", params={"forget": "true"}).status_code == 204
    db.expire_all()
    assert rel(db, ids["acoustic"]) == []
    admin.post(f"/api/v1/tracks/{ids['acoustic']}/versions/detect")
    db.expire_all()
    assert [r.status for r in rel(db, ids["acoustic"])] == ["suggested"]

    # An automatic song left with one recording is removed by the next pass; the recording stays.
    others = list(db.scalars(select(RecordingRelationship).where(RecordingRelationship.composition_id == comp_id,
                                                                 RecordingRelationship.track_id != ids["original"])))  # fmt: skip
    for row in others:
        row.status = "rejected"
    comp = db.get(Composition, comp_id)
    assert comp is not None and comp.origin == "auto" and comp.musicbrainz_work_id is None
    db.commit()
    assert versions.prune_compositions(db) == 1
    db.commit()
    db.expire_all()
    assert db.get(Composition, comp_id) is None and db.get(Track, ids["original"]) is not None

    # A song whose remaining link was confirmed by someone is kept.
    kept = Composition(title="Night Drive", title_normalized="night drive")
    db.add(kept)
    db.flush()
    db.add(RecordingRelationship(track_id=ids["drive"], kind="recording_of", composition_id=kept.id,
                                 status="confirmed", reviewed_by_id=db.scalar(select(User.id).limit(1))))  # fmt: skip
    db.commit()
    assert versions.prune_compositions(db) == 0
