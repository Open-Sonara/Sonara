"""Phase 6a: genres, eras, precedence, field locks, edits with history/undo, merges and artwork."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.models import LibraryScan, Track, TrackSource
from sonara.services.library import scanner
from sonara.services.metadata import maintenance
from sonara.services.metadata.genres import genre_key, split_values
from tests.audio import make_mp3, png_bytes
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration


def build(root: Path) -> None:
    make_mp3(root / "a" / "01.mp3", title="Concrete", artist="MC Lyric", album="Street Poems", track="1/2",
             year="1999", genre="Hip-Hop/Rap")  # fmt: skip
    make_mp3(root / "a" / "02.mp3", title="Night Bus", artist="MC Lyric", album="Street Poems", track="2/2",
             year="1999", genre="Chillhop")  # fmt: skip
    make_mp3(root / "b" / "01.mp3", title="Amen Break", artist="Jungle Unit", album="Rollers", track="1/1",
             year="2021", genre="Drum & Bass; unknown")  # fmt: skip
    make_mp3(root / "c" / "01.mp3", title="Old Tune", artist="The Elders", album="Vintage", track="1/1",
             year="1973", genre=None)  # fmt: skip


def scan(admin: ApiClient, db: Session, kind: str = "full") -> None:
    r = admin.post("/api/v1/library/scan", json={"kind": kind})
    assert r.status_code == 202, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    build(music_dir)
    admin = complete_setup(client)
    r = admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


def tracks(admin: ApiClient, **params: Any) -> dict[str, dict[str, Any]]:
    return {
        t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 100, **params}).json()["items"]
    }


def genres(admin: ApiClient) -> dict[str, dict[str, Any]]:
    return {g["name"]: g for g in admin.get("/api/v1/genres").json()["items"]}


def test_genre_normalization() -> None:
    assert genre_key("Hip-Hop") == genre_key("hip hop") == genre_key("HipHop") == "hiphop"
    assert genre_key("Drum & Bass") == genre_key("drum n bass") == genre_key("Drum'n'Bass") == "drumandbass"
    assert genre_key("R&B") == "randb"
    assert genre_key("n/a") == "na"
    assert split_values(["Rock; Pop", "Hip-Hop/Rap", "(17)", "rock"]) == ["Rock", "Pop", "Hip-Hop", "Rap"]


def test_scan_classifies_genres_from_tags(lib: ApiClient) -> None:
    by_title = tracks(lib)
    assert sorted(g["name"] for g in by_title["Concrete"]["genres"]) == ["Hip-hop", "Rap"]
    assert [g["name"] for g in by_title["Amen Break"]["genres"]] == ["Drum and bass"]  # "unknown" is ignored
    assert by_title["Old Tune"]["genres"] == []
    all_genres = genres(lib)
    chillhop = all_genres["Chillhop"]  # unknown tag -> new genre, flagged for review
    assert (chillhop["auto_created"], chillhop["needs_review"], chillhop["is_system"]) == (True, True, False)
    assert all_genres["Hip-hop"]["is_system"] is True
    listing = lib.get("/api/v1/genres").json()
    assert listing["uncategorized_count"] == 1
    assert "unknown" in listing["ignored"]
    # Sub-genres count toward their parent when browsing.
    electronic = all_genres["Electronic"]["id"]
    assert set(tracks(lib, genre_id=electronic)) == {"Amen Break"}
    assert set(tracks(lib, uncategorized=True)) == {"Old Tune"}
    albums = lib.get("/api/v1/albums", params={"genre_id": all_genres["Hip-hop"]["id"]}).json()["items"]
    assert [a["title"] for a in albums] == ["Street Poems"]


def test_genre_administration(lib: ApiClient, db: Session) -> None:
    all_genres = genres(lib)
    chillhop = all_genres["Chillhop"]
    # Create "Lo-fi" under Hip-hop and merge Chillhop into it: the tag keeps mapping there.
    lofi = lib.post("/api/v1/genres", json={"name": "Lo-fi", "parent_id": all_genres["Hip-hop"]["id"]})
    assert lofi.status_code == 201, lofi.text
    assert lib.post("/api/v1/genres", json={"name": "lofi"}).status_code == 409
    merged = lib.post(f"/api/v1/genres/{lofi.json()['id']}/merge", json={"source_ids": [chillhop["id"]]})
    assert merged.status_code == 200, merged.text
    assert "chillhop" in merged.json()["aliases"]
    assert [g["name"] for g in tracks(lib)["Night Bus"]["genres"]] == ["Lo-fi"]
    scan(lib, db)  # a rescan does not recreate Chillhop
    assert "Chillhop" not in genres(lib)
    assert [g["name"] for g in tracks(lib)["Night Bus"]["genres"]] == ["Lo-fi"]

    # Renaming keeps the old spelling as an alias; parents cannot form cycles.
    hip_hop = genres(lib)["Hip-hop"]
    renamed = lib.patch(f"/api/v1/genres/{hip_hop['id']}", json={"name": "Hip hop & rap"})
    assert renamed.status_code == 200, renamed.text
    assert "hiphop" in renamed.json()["aliases"]
    cycle = lib.patch(f"/api/v1/genres/{hip_hop['id']}", json={"parent_id": lofi.json()["id"]})
    assert cycle.status_code == 422

    # Built-in genres cannot be deleted; deleting a tagged custom genre ignores the tag.
    assert lib.delete(f"/api/v1/genres/{genres(lib)['Rap']['id']}").status_code == 409
    gone = lib.delete(f"/api/v1/genres/{lofi.json()['id']}")
    assert gone.status_code == 200 and gone.json() == {"ignored": ["chillhop"]}
    assert tracks(lib)["Night Bus"]["genres"] == []
    scan(lib, db)
    assert "Lo-fi" not in genres(lib) and "Chillhop" not in genres(lib)

    # An alias links a spelling to a genre; removing the ignore brings the tag back.
    jazz = genres(lib)["Jazz"]
    aliased = lib.post(f"/api/v1/genres/{jazz['id']}/aliases", json={"alias": "Chillhop"})
    assert aliased.status_code == 200, aliased.text
    assert [g["name"] for g in tracks(lib)["Night Bus"]["genres"]] == ["Jazz"]
    assert lib.delete("/api/v1/genres/aliases/chillhop").status_code == 204
    assert [g["name"] for g in tracks(lib)["Night Bus"]["genres"]] == ["Chillhop"]
    assert lib.post("/api/v1/genres/ignored", json={"alias": "Chillhop"}).status_code == 204
    assert tracks(lib)["Night Bus"]["genres"] == []


def test_eras(lib: ApiClient) -> None:
    eras = {e["id"]: e for e in lib.get("/api/v1/eras").json()["items"]}
    assert list(eras) == ["1970s", "1990s", "2020s"]
    assert eras["1990s"]["track_count"] == 2 and eras["1990s"]["album_count"] == 1
    assert set(tracks(lib, era="1990s")) == {"Concrete", "Night Bus"}
    assert set(tracks(lib, era="before-1950")) == set()
    assert lib.get("/api/v1/tracks", params={"era": "199x"}).status_code == 422
    assert [a["title"] for a in lib.get("/api/v1/albums", params={"era": "1970s"}).json()["items"]] == [
        "Vintage"
    ]


def test_edit_locks_survive_rescans_and_unlock_restores(lib: ApiClient, db: Session) -> None:
    track = tracks(lib)["Concrete"]
    r = lib.patch(f"/api/v1/tracks/{track['id']}", json={"title": "Concrete (Remastered)", "year": 2001,
                                                          "featured_artists": ["Guest Star"]})  # fmt: skip
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["fields"]["title"] == {"value": "Concrete (Remastered)", "source": "user", "locked": True}
    assert body["fields"]["year"]["locked"] is True
    assert body["fields"]["album"]["locked"] is False
    assert body["fields"]["album"]["source"] == "embedded"
    assert [a["name"] for a in body["track"]["artists"]] == ["MC Lyric", "Guest Star"]
    assert {s["source"] for s in body["sources"]} == {"embedded", "filename"}
    scan(lib, db)
    after = tracks(lib)["Concrete (Remastered)"]
    assert after["year"] == 2001
    assert [a["name"] for a in after["artists"]] == ["MC Lyric", "Guest Star"]
    # Unlocking the title goes back to the tag value; the year stays locked.
    unlocked = lib.patch(f"/api/v1/tracks/{track['id']}", json={"unlock": ["title"]}).json()
    assert unlocked["fields"]["title"] == {"value": "Concrete", "source": "embedded", "locked": False}
    assert unlocked["fields"]["year"]["value"] == 2001
    # Validation
    assert lib.patch(f"/api/v1/tracks/{track['id']}", json={"title": ""}).status_code == 422
    assert lib.patch(f"/api/v1/tracks/{track['id']}", json={"isrc": "nope"}).status_code == 422
    assert lib.patch(f"/api/v1/tracks/{track['id']}", json={"lock": ["bogus"]}).status_code == 422
    assert (
        lib.patch(f"/api/v1/tracks/{track['id']}", json={"title": "x", "unlock": ["title"]}).status_code
        == 422
    )


def test_history_and_undo(lib: ApiClient) -> None:
    track = tracks(lib)["Night Bus"]
    edit = lib.patch(
        f"/api/v1/tracks/{track['id']}", json={"album": "Late Lines", "artists": ["MC Lyric", "DJ Two"]}
    )
    assert edit.status_code == 200, edit.text
    assert edit.json()["track"]["album"]["title"] == "Late Lines"
    change_id = edit.json()["change_set_id"]
    detail = lib.get(f"/api/v1/metadata/changes/{change_id}").json()
    assert {e["field"] for e in detail["entries"]} == {"album", "artists"}
    assert detail["undoable"] is True
    history = lib.get("/api/v1/metadata/changes", params={"entity_id": track["id"]}).json()["items"]
    assert [h["id"] for h in history] == [change_id]
    undone = lib.post(f"/api/v1/metadata/changes/{change_id}/undo")
    assert undone.status_code == 200, undone.text
    assert undone.json()["conflicts"] == []
    restored = tracks(lib)["Night Bus"]
    assert restored["album"]["title"] == "Street Poems"
    assert [a["name"] for a in restored["artists"]] == ["MC Lyric"]
    meta = lib.get(f"/api/v1/tracks/{track['id']}/metadata").json()
    assert meta["fields"]["album"]["locked"] is False and meta["fields"]["artists"]["locked"] is False
    assert lib.post(f"/api/v1/metadata/changes/{change_id}/undo").status_code == 409
    # The empty album created by the edit is pruned.
    assert "Late Lines" not in {a["title"] for a in lib.get("/api/v1/albums").json()["items"]}
    # A field changed again after an edit is reported, not overwritten.
    first = lib.patch(f"/api/v1/tracks/{track['id']}", json={"composer": "A. Writer"}).json()["change_set_id"]
    lib.patch(f"/api/v1/tracks/{track['id']}", json={"composer": "B. Writer"})
    conflict = lib.post(f"/api/v1/metadata/changes/{first}/undo").json()
    assert [c["field"] for c in conflict["conflicts"]] == ["composer"]
    assert (
        lib.get(f"/api/v1/tracks/{track['id']}/metadata").json()["fields"]["composer"]["value"] == "B. Writer"
    )


def test_bulk_edit_and_genre_choice(lib: ApiClient, db: Session) -> None:
    by_title = tracks(lib)
    all_genres = genres(lib)
    ids = [by_title["Concrete"]["id"], by_title["Night Bus"]["id"]]
    r = lib.post("/api/v1/tracks/bulk-edit", json={"track_ids": ids, "year": 2000,
                                                     "add_genre_ids": [all_genres["Jazz"]["id"]],
                                                     "remove_genre_ids": [all_genres["Rap"]["id"]]})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["entity_count"] == 2
    after = tracks(lib)
    assert sorted(g["name"] for g in after["Concrete"]["genres"]) == ["Hip-hop", "Jazz"]
    assert sorted(g["name"] for g in after["Night Bus"]["genres"]) == ["Chillhop", "Jazz"]
    assert after["Concrete"]["year"] == 2000
    scan(lib, db)  # the user's genre choice is locked
    assert sorted(g["name"] for g in tracks(lib)["Concrete"]["genres"]) == ["Hip-hop", "Jazz"]
    assert lib.post("/api/v1/tracks/bulk-edit", json={"track_ids": ids, "title": "Same"}).status_code == 422
    undo = lib.post(f"/api/v1/metadata/changes/{r.json()['id']}/undo").json()
    assert undo["conflicts"] == []
    back = tracks(lib)
    assert sorted(g["name"] for g in back["Concrete"]["genres"]) == ["Hip-hop", "Rap"]
    assert back["Concrete"]["year"] == 1999


def test_album_and_artist_edits_survive_rescans(lib: ApiClient, db: Session) -> None:
    album_id = tracks(lib)["Concrete"]["album"]["id"]
    r = lib.patch(f"/api/v1/albums/{album_id}", json={"title": "Street Poems (Deluxe)", "label": "Indie Co",
                                                        "album_type": "ep"})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["fields"]["title"] == {"value": "Street Poems (Deluxe)", "source": None, "locked": True}
    artist_id = tracks(lib)["Concrete"]["artists"][0]["id"]
    renamed = lib.patch(f"/api/v1/artists/{artist_id}", json={"name": "MC Lyrical"})
    assert renamed.status_code == 200, renamed.text
    scan(lib, db)
    after = tracks(lib)
    assert after["Concrete"]["album"] == {"id": album_id, "title": "Street Poems (Deluxe)"}
    assert after["Night Bus"]["album"]["id"] == album_id
    assert after["Concrete"]["artists"][0] == {"id": artist_id, "name": "MC Lyrical"}
    assert lib.get("/api/v1/search", params={"q": "lyrical"}).json()["tracks"]
    # Name clashes point at merging.
    other = after["Amen Break"]["artists"][0]["id"]
    clash = lib.patch(f"/api/v1/artists/{other}", json={"name": "mc lyrical"})
    assert clash.status_code == 409
    other_album = after["Amen Break"]["album"]["id"]
    assert lib.patch(f"/api/v1/albums/{other_album}", json={"album_artist": "MC Lyrical",
                                                            "title": "Street Poems (Deluxe)"}).status_code == 409  # fmt: skip
    assert lib.patch(f"/api/v1/albums/{album_id}", json={"album_type": "bogus"}).status_code == 422


def test_artwork_upload_and_reset(lib: ApiClient) -> None:
    album_id = tracks(lib)["Concrete"]["album"]["id"]
    image = png_bytes((10, 200, 30), size=320)
    r = lib.client.put(f"/api/v1/albums/{album_id}/artwork", files={"file": ("cover.png", image, "image/png")},
                       headers={"X-CSRF-Token": lib.csrf or ""})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["fields"]["artwork"]["locked"] is True
    assert r.json()["fields"]["artwork"]["value"].startswith("/api/v1/artwork/")
    bad = lib.client.put(f"/api/v1/albums/{album_id}/artwork", files={"file": ("x.png", b"nope", "image/png")},
                         headers={"X-CSRF-Token": lib.csrf or ""})  # fmt: skip
    assert bad.status_code == 422
    reset = lib.delete(f"/api/v1/albums/{album_id}/artwork")
    assert reset.status_code == 200, reset.text
    assert reset.json()["fields"]["artwork"] == {"value": None, "source": None, "locked": False}


def test_merges(lib: ApiClient, db: Session, music_dir: Path) -> None:
    make_mp3(music_dir / "d" / "01.mp3", title="Concrete Live", artist="M.C. Lyric", album="Street Poems",
             track="3/3", year="1999")  # fmt: skip
    scan(lib, db)
    artists = {a["name"]: a for a in lib.get("/api/v1/artists", params={"limit": 100}).json()["items"]}
    target, source = artists["MC Lyric"]["id"], artists["M.C. Lyric"]["id"]
    r = lib.post(f"/api/v1/artists/{target}/merge", json={"source_ids": [source]})
    assert r.status_code == 200, r.text
    assert r.json()["undoable"] is False
    after = tracks(lib)
    assert after["Concrete Live"]["artists"][0]["id"] == target
    # Both "Street Poems" albums now belong to one artist, so they were merged.
    assert after["Concrete Live"]["album"]["id"] == after["Concrete"]["album"]["id"]
    scan(lib, db)  # the old spelling stays linked to the merged artist
    assert tracks(lib)["Concrete Live"]["artists"][0]["id"] == target
    names = {a["name"] for a in lib.get("/api/v1/artists", params={"limit": 100}).json()["items"]}
    assert "M.C. Lyric" not in names
    undo = lib.post(f"/api/v1/metadata/changes/{r.json()['id']}/undo")
    assert undo.status_code == 409
    # Album merge
    vintage = tracks(lib)["Old Tune"]["album"]["id"]
    rollers = tracks(lib)["Amen Break"]["album"]["id"]
    merged = lib.post(f"/api/v1/albums/{vintage}/merge", json={"source_ids": [rollers]})
    assert merged.status_code == 200, merged.text
    assert tracks(lib)["Amen Break"]["album"]["id"] == vintage
    scan(lib, db)
    assert tracks(lib)["Amen Break"]["album"]["id"] == vintage


def test_precedence_setting_and_reresolve(lib: ApiClient, db: Session, dispatched: list[Any]) -> None:
    assert lib.get("/api/v1/settings/metadata").json() == {
        "precedence": ["authoritative", "embedded", "enrichment", "inferred"]
    }
    bad = lib.put(
        "/api/v1/settings/metadata", json={"precedence": ["embedded", "embedded", "inferred", "enrichment"]}
    )
    assert bad.status_code == 422
    dispatched.clear()
    order = {"precedence": ["inferred", "authoritative", "embedded", "enrichment"]}
    assert lib.put("/api/v1/settings/metadata", json=order).status_code == 200
    assert [name for name, _ in dispatched] == ["metadata.reresolve"]
    assert maintenance.reresolve_all() == 4
    assert set(tracks(lib)) == {"01", "02"}  # filenames now win over tags
    lib.put(
        "/api/v1/settings/metadata",
        json={"precedence": ["authoritative", "embedded", "enrichment", "inferred"]},
    )
    maintenance.reresolve_all()
    assert "Concrete" in tracks(lib)


def test_tracks_without_recorded_tags_are_reread(lib: ApiClient, db: Session) -> None:
    track = db.scalar(select(Track).where(Track.title == "Amen Break"))
    assert track is not None
    db.execute(delete(TrackSource).where(TrackSource.track_id == track.id))
    db.commit()
    # Re-resolving without sources keeps the current values.
    maintenance.reresolve_all()
    assert "Amen Break" in tracks(lib)
    scan(lib, db, kind="incremental")
    db.expire_all()
    sources = set(db.scalars(select(TrackSource.source).where(TrackSource.track_id == track.id)))
    assert sources == {"embedded", "filename"}
    assert [g["name"] for g in tracks(lib)["Amen Break"]["genres"]] == ["Drum and bass"]
