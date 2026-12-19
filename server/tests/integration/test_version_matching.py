"""Phase 33: version matching signals, audio compared after undoing a speed change, module and custom types, genres
and source titles (spec §48.3, 48.5-48.7)."""

from __future__ import annotations

import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine
from sonara.models import (
    Composition,
    Genre,
    LibraryScan,
    RecordingRelationship,
    RecordingSimilarityScore,
    RecordingVersionAssignment,
    RecordingVersionType,
    Track,
)
from sonara.services.library import scanner
from sonara.services.versions import audio_match
from sonara.services.versions import service as versions
from tests.audio import make_flac, make_mp3, music_like, tag_wav, write_wav
from tests.helpers import ApiClient, complete_setup
from tests.integration.test_modules import FakeNetwork, register_and_enable, service_key
from tests.integration.test_modules import net as net

pytestmark = pytest.mark.integration


def _scan(client: TestClient, music_dir: Path, db: Session) -> ApiClient:
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    return admin


def _track(db: Session, title: str) -> Track:
    track = db.scalar(select(Track).where(Track.title == title))
    assert track is not None, title
    return track


def _rels(db: Session, track_id: uuid.UUID, kind: str = "recording_of") -> list[RecordingRelationship]:
    return list(db.scalars(select(RecordingRelationship).where(RecordingRelationship.track_id == track_id,
                                                               RecordingRelationship.kind == kind)))  # fmt: skip


def _detect(db: Session) -> None:
    db.commit()
    versions.run_pending()
    versions.run_pending()
    db.expire_all()


def test_identifiers_link_recordings_and_text_alone_never_confirms(
    client: TestClient, music_dir: Path, db: Session
) -> None:
    work = str(uuid.uuid4())
    make_mp3(
        music_dir / "a.mp3", title="Hurt", artist="Johnny Cash", album="American IV", isrc="USUM70300001"
    )
    make_mp3(music_dir / "b.mp3", title="Hurt (Johnny Cash cover)", artist="Jane Doe", album="Covers")
    # The same recording under another title, found by its ISRC.
    make_mp3(music_dir / "c.mp3", title="Herido", artist="Johnny Cash", album="Singles", isrc="USUM70300001")
    # Two recordings of one work, named by the MusicBrainz work id and ISWC in their tags (no shared title).
    make_flac(music_dir / "d.flac", tags={"TITLE": "Wonderwall", "ARTIST": "Oasis", "ALBUM": "Morning Glory",
                                          "MUSICBRAINZ_WORKID": work, "ISWC": "T0700005261"})  # fmt: skip
    make_flac(music_dir / "e.flac", tags={"TITLE": "Wonderwall (Acoustic)", "ARTIST": "Ryan Adams",
                                          "ALBUM": "Live", "ISWC": "T-070.000.526-1"})  # fmt: skip
    make_mp3(music_dir / "f.mp3", title="Mr. Brightside", artist="The Killers", album="Hot Fuss")
    make_mp3(music_dir / "g.mp3", title="Brightside", artist="Killers Fan", album="Bootlegs")
    _scan(client, music_dir, db)
    # A MusicBrainz recording id shared across titles.
    mbid = uuid.uuid4()
    for title in ("Mr. Brightside", "Brightside"):
        _track(db, title).musicbrainz_recording_id = mbid
    _detect(db)

    hurt, cover, herido = _track(db, "Hurt"), _track(db, "Hurt (Johnny Cash cover)"), _track(db, "Herido")
    # "Song (X cover)" + X's "Song": a confident suggestion, never confirmed on text alone (it used to be 0.90).
    (named,) = _rels(db, cover.id)
    assert named.status == "suggested" and named.confidence < 0.9 and named.evidence["text_only"] is True
    # The same ISRC is an independent signal: confirmed, with the ISRC as evidence.
    (by_isrc,) = _rels(db, herido.id)
    assert by_isrc.status == "confirmed" and by_isrc.evidence["isrc"] == "USUM70300001"
    assert by_isrc.evidence["found_by"] == "isrc" and "text_only" not in by_isrc.evidence
    assert by_isrc.composition_id == _rels(db, hurt.id)[0].composition_id
    (by_mbid,) = _rels(db, _track(db, "Brightside").id)
    assert by_mbid.status == "confirmed" and by_mbid.evidence["musicbrainz_recording"] == str(mbid)
    # Work id and ISWC from the tags: one composition, both linked (origin "tags"), never pruned.
    oasis, adams = _track(db, "Wonderwall"), _track(db, "Wonderwall (Acoustic)")
    (a,), (b,) = _rels(db, oasis.id), _rels(db, adams.id)
    assert a.composition_id == b.composition_id and a.origin == b.origin == "tags" and a.status == "confirmed"
    composition = db.get(Composition, a.composition_id)
    assert composition is not None and str(composition.musicbrainz_work_id) == work
    assert composition.iswc == "T-070.000.526-1" and composition.original_track_id == oasis.id
    assert versions.prune_compositions(db) == 0


@pytest.mark.parametrize("first", ["iswc", "work_id"])
def test_a_song_takes_the_identifier_it_lacked(
    client: TestClient, music_dir: Path, db: Session, first: str
) -> None:
    """Whichever file is read first: one knows only the ISWC, the other the MusicBrainz work as well."""
    work = str(uuid.uuid4())
    make_flac(music_dir / "a.flac", tags={"TITLE": "Wonderwall", "ARTIST": "Oasis", "MUSICBRAINZ_WORKID": work,
                                          "ISWC": "T0700005261"})  # fmt: skip
    make_flac(music_dir / "b.flac", tags={"TITLE": "Wonderwall (Acoustic)", "ARTIST": "Ryan Adams",
                                          "ISWC": "T-070.000.526-1"})  # fmt: skip
    _scan(client, music_dir, db)
    later = _track(db, "Wonderwall" if first == "iswc" else "Wonderwall (Acoustic)")
    later.versions_checked_at = later.created_at  # as if it were read already: the other one comes first
    _detect(db)
    _track(db, later.title).versions_checked_at = None
    _detect(db)
    (a,), (b,) = (_rels(db, _track(db, title).id) for title in ("Wonderwall", "Wonderwall (Acoustic)"))
    assert a.composition_id == b.composition_id and a.status == b.status == "confirmed"
    song = db.get(Composition, a.composition_id)
    assert song is not None and (str(song.musicbrainz_work_id), song.iswc) == (work, "T-070.000.526-1")
    assert song.original_track_id == a.track_id and versions.prune_compositions(db) == 0


def test_musicbrainz_recording_links_and_mashup_titles(
    client: TestClient, music_dir: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.providers.metadata import musicbrainz as mb

    for name, title, artist in (("a", "Toxic", "Britney Spears"), ("b", "Seven Nation Army", "The White Stripes"),
                                ("c", "Toxic x Seven Nation Army (Mashup)", "DJ Blend"),
                                ("d", "Club Mashup", "DJ Blend")):  # fmt: skip
        make_mp3(music_dir / f"{name}.mp3", title=title, artist=artist, album=f"{artist} album")
    _scan(client, music_dir, db)
    _detect(db)
    toxic, army = _track(db, "Toxic"), _track(db, "Seven Nation Army")
    mashup = _track(db, "Toxic x Seven Nation Army (Mashup)")
    # The title names both songs: suggested links to each (several parents), never confirmed on text alone.
    parents = {r.related_track_id: r for r in _rels(db, mashup.id, "derived_from")}
    assert set(parents) == {toxic.id, army.id}
    assert all(
        r.status == "suggested" and r.method == "mashup_title" and r.confidence < 0.9
        for r in parents.values()
    )

    # MusicBrainz says "Club Mashup" mashes up both recordings: confirmed derived_from links to each.
    club = _track(db, "Club Mashup")
    ids = {toxic.id: uuid.uuid4(), army.id: uuid.uuid4()}
    for track_id, mbid in ids.items():
        db.get(Track, track_id).musicbrainz_recording_id = mbid  # type: ignore[union-attr]
    club.musicbrainz_recording_id = uuid.uuid4()
    db.commit()
    payload = {"id": str(club.musicbrainz_recording_id), "relations": [
        {"type": "mashes up", "target-type": "recording", "direction": "forward",
         "recording": {"id": str(ids[toxic.id]), "title": "Toxic"}},
        {"type": "mashes up", "target-type": "recording", "direction": "forward",
         "recording": {"id": str(ids[army.id]), "title": "Seven Nation Army"}},
        {"type": "remix", "target-type": "recording", "direction": "backward", "recording": {"id": str(uuid.uuid4())}},
    ]}  # fmt: skip
    monkeypatch.setattr(mb, "get_json", lambda path, params=None, **_: payload)
    versions.detect_track(db, club, network=True)
    db.commit()
    links = {r.related_track_id: r for r in _rels(db, club.id, "derived_from")}
    assert set(links) == {toxic.id, army.id}
    assert all(r.status == "confirmed" and r.origin == "musicbrainz" and r.evidence["musicbrainz_link"] == "mashes up"
               for r in links.values())  # fmt: skip


def _encode(source: Path, target: Path, audio_filter: str) -> Path:
    binary = audio_match.ffmpeg_binary()
    assert binary is not None
    subprocess.run(  # noqa: S603 - fixed arguments
        [binary, "-y", "-loglevel", "error", "-i", str(source), "-af", audio_filter, "-acodec", "pcm_s16le",
         str(target)], check=True)  # fmt: skip
    return target


def test_audio_compared_after_undoing_a_speed_change(
    client: TestClient, music_dir: Path, db: Session
) -> None:
    if not audio_match.available():
        pytest.skip("FFmpeg is not installed")
    nightcore = "asetrate=44100*1.25,aresample=44100"
    original = tag_wav(write_wav(music_dir / "original.wav", music_like(1)), title="Night Ride", artist="Neon Coast",
                       album="Night Ride")  # fmt: skip
    tag_wav(_encode(original, music_dir / "nightcore.wav", nightcore), title="Night Ride (Nightcore)",
            artist="Speedy Edits")  # fmt: skip
    # A re-upload that says nothing about being sped up (no album, no version in the title).
    tag_wav(
        _encode(original, music_dir / "reupload.wav", nightcore), title="Night Ride", artist="Uploads 4 U"
    )
    # A sped-up edit of another song that only shares the title.
    other = write_wav(music_dir / "other_src.wav.tmp", music_like(2))
    tag_wav(
        _encode(other, music_dir / "other.wav", nightcore), title="Night Ride (Sped Up)", artist="Fast Lane"
    )
    other.unlink()
    admin = _scan(client, music_dir, db)
    _detect(db)
    source = db.scalar(select(Track).where(Track.title == "Night Ride", Track.album_id.is_not(None)))
    assert source is not None
    edit = _track(db, "Night Ride (Nightcore)")
    # The nightcore edit matches once it's slowed back down: an independent signal, so the link is confirmed.
    (derived,) = _rels(db, edit.id, "derived_from")
    assert derived.related_track_id == source.id and derived.status == "confirmed"
    heard = derived.evidence["audio"]
    assert heard["transform"] == "resample" and abs(heard["ratio"] - 1.25) < 0.01 and heard["match"] is True
    first, second = sorted((edit.id, source.id), key=str)
    score = db.get(RecordingSimilarityScore, (first, second, "fp_adjusted"))
    assert score is not None and score.score >= audio_match.MATCH
    # The re-upload declares nothing: the audio proposes "nightcore" (a suggestion, origin audio); the source is the
    # release (it's on an album), so the re-upload is the edit; which one is the edit is inferred, so the derived link
    # waits for review while the shared composition is certain.
    reupload = db.scalar(select(Track).where(Track.title == "Night Ride", Track.album_id.is_(None)))
    assert reupload is not None
    assignment = db.get(RecordingVersionAssignment, (reupload.id, "nightcore"))
    assert assignment is not None and assignment.status == "suggested" and assignment.origin == "audio"
    assert [e["origin"] for e in assignment.sources] == ["audio"]
    (composition_link,) = _rels(db, reupload.id)
    assert composition_link.status == "confirmed" and composition_link.evidence["audio"]["match"] is True
    (maybe,) = _rels(db, reupload.id, "derived_from")
    assert maybe.status == "suggested" and maybe.related_track_id == source.id
    # Another song sped up by the same amount doesn't match: nothing links it on the title alone.
    stranger = _track(db, "Night Ride (Sped Up)")
    assert _rels(db, stranger.id, "derived_from") == [] and _rels(db, stranger.id) == []
    a, b = sorted((stranger.id, source.id), key=str)
    miss = db.get(RecordingSimilarityScore, (a, b, "fp_adjusted"))
    assert miss is not None and miss.score < audio_match.MATCH
    # The versions API shows what was measured.
    other_versions = admin.get(f"/api/v1/tracks/{source.id}/versions").json()["other_versions"]
    measured = next(o for o in other_versions if o["track"]["id"] == str(edit.id))["similarity"]
    assert any(m["method"] == "fp_adjusted" and m["details"]["transform"] == "resample" for m in measured)
    compare = admin.get(f"/api/v1/tracks/{edit.id}/versions/compare", params={"other": str(source.id)}).json()
    assert {m["method"] for m in compare["similarity"]} >= {"fp_adjusted"}
    assert compare["relationships"][0]["kind"] == "derived_from"


def test_custom_keywords_module_types_and_evidence(
    client: TestClient, music_dir: Path, db: Session, net: FakeNetwork
) -> None:
    make_mp3(music_dir / "a.mp3", title="Midnight City (Vaporwave)", artist="Mall Soft", album="Plaza")
    make_mp3(music_dir / "b.mp3", title="Midnight City (Piano Version)", artist="Keys", album="Keys")
    make_mp3(music_dir / "c.mp3", title="Midnight City (Leaked)", artist="M83", album="Vault")
    admin = _scan(client, music_dir, db)
    _detect(db)
    leaked = _track(db, "Midnight City (Leaked)")
    assert db.get(RecordingVersionAssignment, (leaked.id, "unreleased")) is not None

    # An administrator's type with keywords: detection finds it in titles (whole words, plain text only).
    bad = admin.post("/api/v1/version-types", json={"name": "Vaporwave", "category": "derivative",
                                                    "keywords": ["(a+)+$"]})  # fmt: skip
    assert bad.status_code == 422
    made = admin.post("/api/v1/version-types", json={"name": "Vaporwave", "category": "derivative",
                                                     "keywords": ["vaporwave", "slushwave"]})  # fmt: skip
    assert made.status_code == 201 and made.json()["keywords"] == ["vaporwave", "slushwave"]
    _detect(db)  # the type's keywords marked matching titles for detection
    vapor = _track(db, "Midnight City (Vaporwave)")
    row = db.get(RecordingVersionAssignment, (vapor.id, "vaporwave"))
    assert row is not None and row.status == "confirmed" and row.origin == "title"
    assert row.sources[0]["origin"] == "title" and "Vaporwave" in row.sources[0]["evidence"]

    # A module adds its own type while it's enabled and allowed, and suggests types for tracks.
    manifest = {
        "id": "community.example.versions", "name": "Version Finder", "version": "1.0.0", "sonara_api_version": "1",
        "runtime": "container", "entrypoint": "http://example-module:8080",
        "permissions": ["library:read", "versions:write"],
        "version_types": [{"slug": "phonk", "name": "Phonk remix", "category": "derivative", "keywords": ["phonk"]},
                          {"slug": "cover", "name": "Not mine"}],
    }  # fmt: skip
    register_and_enable(admin, manifest)
    db.expire_all()
    phonk = db.get(RecordingVersionType, "phonk")
    assert phonk is not None and phonk.active and phonk.module_id == "community.example.versions"
    assert db.get(RecordingVersionType, "cover").builtin  # type: ignore[union-attr]  # an existing slug isn't taken
    key = service_key(admin, "community.example.versions")
    piano = _track(db, "Midnight City (Piano Version)")
    url = f"/api/v1/tracks/{piano.id}/version-types/module"
    said = client.put(url, headers=key, json={"types": [{"slug": "phonk", "confidence": 0.6, "evidence": "model v2"},
                                                        {"slug": "piano", "confidence": 0.95}]})  # fmt: skip
    assert said.status_code == 200, said.text
    by_slug = {a["slug"]: a for a in said.json()}
    assert by_slug["phonk"]["status"] == "suggested" and by_slug["phonk"]["origin"] == "module"
    # "piano" was already found in the title: the module's word is kept beside it, best first.
    assert [s["origin"] for s in by_slug["piano"]["sources"]] == ["module", "title"]
    assert by_slug["piano"]["sources"][0]["module_id"] == "community.example.versions"
    assert (
        client.put(url, headers=key, json={"types": [{"slug": "bogus", "confidence": 1}]}).status_code == 422
    )
    assert admin.put(url, json={"types": []}).status_code == 403  # people can't speak for a module
    # A person's decision wins over the module.
    admin.post(
        "/api/v1/versions/review/types",
        json={"track_id": str(piano.id), "slug": "phonk", "status": "rejected"},
    )
    client.put(url, headers=key, json={"types": [{"slug": "phonk", "confidence": 0.99}]})
    db.expire_all()
    assert db.get(RecordingVersionAssignment, (piano.id, "phonk")).status == "rejected"  # type: ignore[union-attr]
    # Withdrawing leaves the title's evidence alone.
    assert client.delete(url, headers=key).status_code == 204
    db.expire_all()
    piano_row = db.get(RecordingVersionAssignment, (piano.id, "piano"))
    assert piano_row is not None and [s["origin"] for s in piano_row.sources] == ["title"]

    # Switched off: the type stays (with its assignments) but is inactive; switched on again it's back.
    assert admin.post("/api/v1/modules/community.example.versions/disable").status_code in (200, 204)
    db.expire_all()
    assert db.get(RecordingVersionType, "phonk").active is False  # type: ignore[union-attr]
    listed = {t["slug"]: t for t in admin.get("/api/v1/version-types").json()["items"]}
    assert listed["phonk"]["active"] is False and listed["phonk"]["module_id"] == "community.example.versions"
    assert admin.patch("/api/v1/version-types/phonk", json={"name": "Mine now"}).status_code == 409
    # Removed with its data: its types go; recordings stay.
    removed = admin.delete("/api/v1/modules/community.example.versions", params={"remove_data": "true"})
    assert removed.status_code in (200, 204), removed.text
    db.expire_all()
    assert db.get(RecordingVersionType, "phonk") is None and db.get(Track, piano.id) is not None


def test_genres_source_titles_and_composition_genre_rule(
    client: TestClient, music_dir: Path, db: Session
) -> None:
    make_mp3(music_dir / "a.mp3", title="Clair", artist="Pianist", album="Etudes", genre="Synthpop")
    make_mp3(music_dir / "b.mp3", title="Clair (Piano Version)", artist="Keys Player", album="Keys")
    make_mp3(music_dir / "c.mp3", title="Other", artist="Someone", album="Else")
    admin = _scan(client, music_dir, db)
    _detect(db)
    piano = _track(db, "Clair (Piano Version)")
    classical = db.scalar(select(Genre).where(Genre.name == "Classical"))
    assert classical is not None
    # A piano arrangement suggests Classical and Instrumental (existing genres), without touching its own genres.
    out = admin.get(f"/api/v1/tracks/{piano.id}/versions").json()
    suggested = {g["name"]: g for g in out["genre_suggestions"]}
    assert (
        set(suggested) == {"Classical", "Instrumental"} and suggested["Classical"]["reason"] == "version_type"
    )
    track = admin.get("/api/v1/tracks", params={"ids": [str(piano.id)]}).json()["items"][0]
    assert "Classical" not in {g["name"] for g in track["genres"]}
    # Accepting adds it (an edit that can be undone); dismissing one stops it coming back.
    url = f"/api/v1/tracks/{piano.id}/genre-suggestions"
    accepted = admin.post(f"{url}/{classical.id}", json={"status": "accepted"})
    assert accepted.status_code == 200 and [g["name"] for g in accepted.json()["genre_suggestions"]] == [
        "Instrumental"
    ]
    track = admin.get("/api/v1/tracks", params={"ids": [str(piano.id)]}).json()["items"][0]
    assert "Classical" in {g["name"] for g in track["genres"]}
    dismissed = admin.post(f"{url}/{suggested['Instrumental']['id']}", json={"status": "dismissed"})
    assert dismissed.json()["genre_suggestions"] == []
    admin.post(f"/api/v1/tracks/{piano.id}/versions/detect")
    assert admin.get(f"/api/v1/tracks/{piano.id}/versions").json()["genre_suggestions"] == []
    assert admin.post(f"{url}/{uuid.uuid4()}", json={"status": "dismissed"}).status_code == 404

    # Source titles: shown, editable (people with metadata.edit), read again by detection.
    other = _track(db, "Other")
    saved = admin.put(f"/api/v1/tracks/{other.id}/source", json={"source_title": "Other (Nightcore) [HD]",
                                                                 "source_description": "Original: Someone - Other"})  # fmt: skip
    assert saved.status_code == 200 and saved.json()["source_title"] == "Other (Nightcore) [HD]"
    assert admin.get(f"/api/v1/tracks/{other.id}").json()["source_title"] == "Other (Nightcore) [HD]"
    _detect(db)
    row = db.get(RecordingVersionAssignment, (other.id, "nightcore"))
    assert row is not None and row.origin == "source_title"

    # Smart playlists and browsing can use the composition's genre (separate from each recording's genres).
    original = _track(db, "Clair")
    composition_id = versions.primary_compositions(db, [original.id])[original.id]
    synthpop = db.scalar(select(Genre).where(Genre.name == "Synthpop"))
    assert synthpop is not None
    links = db.scalars(
        select(RecordingRelationship).where(RecordingRelationship.composition_id == composition_id)
    )
    for link in links:
        link.status = "confirmed"
    db.commit()
    admin.put(f"/api/v1/compositions/{composition_id}/genres", json=[str(synthpop.id)])
    rules = {"match": "all", "rules": [{"field": "composition_genre", "op": "eq", "value": str(synthpop.id)}]}
    preview = admin.post("/api/v1/smart-playlists/preview", json={"rules": rules})
    assert preview.status_code == 200, preview.text
    found = {t["id"] for t in preview.json()["tracks"]}
    assert found == {str(original.id), str(piano.id)}  # the piano version's own genres don't say Synthpop
    browse = admin.get("/api/v1/compositions", params={"genre_id": str(synthpop.id)}).json()["items"]
    assert [c["id"] for c in browse] == [str(composition_id)]
    catalog = {f["name"]: f for f in admin.get("/api/v1/smart-playlists/fields").json()["fields"]}
    assert catalog["composition_genre"]["kind"] == "genre"


@pytest.fixture
def before_0053(migrated_db: str, db_clean: None) -> Any:
    engine = get_engine()
    with engine.begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0053-1")
    try:
        yield
    finally:
        upgrade_to_head()


def test_migration_upgrades_a_custom_unreleased_type_in_place(before_0053: None) -> None:
    engine = get_engine()
    with engine.begin() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM recording_version_types WHERE slug = 'unreleased'")
            ).scalar()
            == 0
        )
        conn.execute(text("INSERT INTO recording_version_types (slug, name, category, same_performance, builtin, "
                          "browsable, position) VALUES ('unreleased', 'Leaks', 'other', false, false, true, 1000)"))  # fmt: skip
    upgrade_to_head()
    with engine.connect() as conn:
        row = conn.execute(text("SELECT name, builtin, category, position, active, keywords FROM recording_version_types "
                                "WHERE slug = 'unreleased'")).one()  # fmt: skip
        assert (row.name, row.builtin, row.category, row.position, row.active) == (
            "Leaks",
            True,
            "performance",
            305,
            True,
        )
        assert row.keywords == []
