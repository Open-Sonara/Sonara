"""Phase 40 (Sonara Vault), the recycle bin for library items: a recording in the bin is gone from browsing, search,
playback, smart playlists, Flow and Subsonic apps (``ifModifiedSince`` sync included) but still owned (imports and
Collections match it); restoring it brings back its playlist slots, likes, ratings and play counts. Albums and artists
are one entry grouping their recordings. Files of managed, writable libraries move to ``.sonara-trash`` and back
(locally and on a storage location), read-only libraries are never written, a file compilation parts are cut from
stays. Permanent deletion previews, needs the count, is protected first, deletes only held files and records what it
left in place so scans never catalogue it again. Expiry tells people first and never purges library items unless
``recycle_bin_purge_files`` is on. Permissions per role."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    LibraryRoot,
    ListeningEvent,
    Notification,
    PlaylistEntry,
    Track,
    TrackArtist,
    User,
    UserTrackStatistics,
    VaultDeletionRecord,
    VaultJob,
    VaultOperation,
    VaultRecycleBin,
    VaultSnapshot,
    VirtualTrack,
)
from sonara.services import matching
from sonara.services.collections import matching as collection_matching
from sonara.services.flow import entities as flow_entities
from sonara.services.vault import config, deletions, recycle
from sonara.services.vault.recycle_purge import expire
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration import recycle_helpers
from tests.integration.recycle_helpers import API, BIN, Lib, as_user, entry, person, rescan, trash
from tests.integration.subsonic_helpers import Library, Subsonic, make_account
from tests.storage_helpers import create_s3_provider, s3_client, s3_location
from tests.vault_helpers import run_jobs_inline

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("journal")]
guarded = recycle_helpers.guarded
journal = recycle_helpers.journal
lib = recycle_helpers.lib


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _audio(db: Session, track_id: str) -> AudioFile:
    db.expire_all()
    audio = db.scalar(select(AudioFile).where(AudioFile.track_id == uuid.UUID(track_id)))
    assert audio is not None
    return audio


def _titles(api: ApiClient) -> set[str]:
    return {t["title"] for t in api.get(f"{API}/tracks", params={"limit": 100}).json()["items"]}


def _open(api: ApiClient, **params: Any) -> list[dict[str, Any]]:
    r = api.get(BIN, params=params)
    assert r.status_code == 200, r.text
    items: list[dict[str, Any]] = r.json()["items"]
    return items


# --- a recording in the bin -------------------------------------------------------------------------------------


def test_a_recording_in_the_bin_is_gone_everywhere_but_still_owned_and_comes_back_whole(
    client: TestClient, db: Session, subsonic_library: Library, journal: Path
) -> None:
    lib = subsonic_library
    admin = lib.admin
    sub = Subsonic(client, make_account(db))
    delta, alpha = str(lib.tracks["Delta"]), str(lib.tracks["Alpha"])
    playlist = admin.post(f"{API}/playlists", json={"name": "Keep", "track_ids": [delta, alpha]}).json()
    assert admin.put(f"{API}/me/favorites/track/{delta}").status_code == 204
    assert admin.put(f"{API}/me/ratings/track/{delta}", json={"rating": 4}).status_code == 204
    db.add(UserTrackStatistics(user_id=_admin(db).id, track_id=lib.tracks["Delta"], play_count=7))
    db.commit()
    rules = {"match": "all", "rules": [{"field": "title", "op": "contains", "value": "Delta"}]}

    def smart() -> list[str]:
        r = admin.post(f"{API}/smart-playlists/preview", json={"rules": rules})
        assert r.status_code == 200, r.text
        return [t["title"] for t in r.json()["tracks"]]

    assert smart() == ["Delta"]
    before = sub.ok("getIndexes")["indexes"]["lastModified"]

    out = trash(admin, "track", [delta], reason="Wrong file")
    assert out["job"] is None
    [item] = out["entries"]
    assert (
        item["entity_type"] == "track" and item["entity_id"] == delta and item["label"] == "Delta — Artist C"
    )
    assert item["state"] == "trashed" and item["reason"] == "Wrong file" and item["restorable"]
    assert item["deleted_by"] == "admin" or item["deleted_by_id"] == str(_admin(db).id)
    assert (
        item["owner_id"] is None and not item["personal"] and item["files"] == 1 and item["held_files"] == 0
    )
    assert item["expires_at"] is not None
    assert admin.post(f"{BIN}/trash", json={"entity_type": "track", "ids": [delta]}).status_code == 409

    # gone: browsing, the track page, streaming, search, smart playlists, Flow
    assert "Delta" not in _titles(admin) and "Alpha" in _titles(admin)
    assert admin.get(f"{API}/tracks/{delta}").status_code == 404
    assert admin.get(f"{API}/tracks/{delta}/stream").status_code == 404
    assert admin.get(f"{API}/search", params={"q": "Delta"}).json()["tracks"] == []
    assert smart() == []
    db.expire_all()
    assert flow_entities.Entities(db, None).get("track", delta) is None
    assert flow_entities.Entities(db, None).get("track", alpha) is not None

    # gone from Subsonic apps, and an app syncing with ifModifiedSince sees the change
    assert sub.error("getSong", {"id": delta})[0] == 70
    assert sub.ok("search3", {"query": "Delta"})["searchResult3"].get("song", []) == []
    synced = [
        s["title"]
        for s in sub.ok("search3", {"query": "", "songCount": 500})["searchResult3"].get("song", [])
    ]
    assert "Delta" not in synced and "Alpha" in synced
    changed = sub.ok("getIndexes", {"ifModifiedSince": before})["indexes"]
    assert changed["lastModified"] > before
    names = {a["name"] for index in changed["index"] for a in index["artist"]}
    assert "Artist C" not in names and "Artist A" in names

    # still owned: an import matches it (the slot shows it unavailable), Collections count it
    db.expire_all()
    track = db.get(Track, lib.tracks["Delta"])
    assert track is not None and track.deleted_at is not None and not track.available
    ref = matching.TrackRef(title="Delta", artists=("Artist C",))
    assert lib.tracks["Delta"] in [t.id for t in matching.find_candidates(db, ref, owned=True)]
    assert lib.tracks["Delta"] not in [t.id for t in matching.find_candidates(db, ref)]
    wanted = collection_matching.Expected(identity_key="delta", title="Delta", artists=("Artist C",))
    assert lib.tracks["Delta"] in collection_matching._library_candidates(db, wanted)

    # the playlist keeps its slot; the entry is in the bin
    assert len(admin.get(f"{API}/playlists/{playlist['id']}/entries").json()["items"]) == 2
    listed = _open(admin)
    assert [e["id"] for e in listed] == [item["id"]]
    assert _open(admin, q="delta")[0]["id"] == item["id"] and _open(admin, q="nothing") == []

    # restore: everything attached comes back with it
    r = admin.post(f"{BIN}/{item['id']}/restore")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "restored" and r.json()["restored_as"] == delta
    got = admin.get(f"{API}/tracks/{delta}")
    assert got.status_code == 200 and got.json()["rating"] == 4
    assert delta in admin.get(f"{API}/me/favorites/track/ids", params={"ids": [delta]}).json()["items"]
    db.expire_all()
    stats = db.get(UserTrackStatistics, (_admin(db).id, lib.tracks["Delta"]))
    assert stats is not None and stats.play_count == 7
    assert len(admin.get(f"{API}/playlists/{playlist['id']}/entries").json()["items"]) == 2
    assert smart() == ["Delta"]
    assert sub.ok("getSong", {"id": delta})["song"]["title"] == "Delta"
    assert _open(admin) == [] and _open(admin, state="restored")[0]["id"] == item["id"]
    assert admin.post(f"{BIN}/{item['id']}/restore").status_code == 409  # not in the bin any more


def test_albums_and_artists_are_one_entry_grouping_their_recordings(
    lib: Lib, db: Session, journal: Path
) -> None:
    admin = lib.admin
    out = trash(admin, "album", [lib.albums["Album"]])
    [group] = out["entries"]
    assert (
        group["entity_type"] == "album"
        and group["label"] == "Album — Band"
        and group["children"] == {"trashed": 2}
    )
    assert _titles(admin) == {"Solo", "Old"}
    assert [e["id"] for e in _open(admin)] == [group["id"]]  # the recordings are listed inside it
    children = _open(admin, group_id=group["id"])
    assert {c["label"] for c in children} == {"One — Band", "Two — Band"}
    detail = entry(admin, group["id"])
    assert len(detail["entries"]) == 2 and detail["relationships"]["recordings"] == 2

    # one recording comes back on its own; the album stays in the bin with the other
    one = next(c for c in children if c["label"].startswith("One"))
    assert admin.post(f"{BIN}/{one['id']}/restore").status_code == 200
    assert _titles(admin) == {"One", "Solo", "Old"}
    assert entry(admin, group["id"])["state"] == "trashed"
    assert entry(admin, group["id"])["children"] == {"restored": 1, "trashed": 1}
    # the album restores what's left and settles
    assert admin.post(f"{BIN}/{group['id']}/restore").status_code == 200
    assert _titles(admin) == {"One", "Two", "Solo", "Old"}
    assert entry(admin, group["id"])["state"] == "restored"

    # an artist: its credited recordings and its albums' recordings
    artist_id = admin.get(f"{API}/tracks/{lib.tracks['Solo']}").json()["artists"][0]["id"]
    [solo] = trash(admin, "artist", [artist_id])["entries"]
    assert solo["entity_type"] == "artist" and solo["label"] == "Solo" and solo["children"] == {"trashed": 1}
    assert _titles(admin) == {"One", "Two", "Old"}
    r = admin.post(f"{BIN}/restore", json={"ids": [solo["id"], str(uuid.uuid4())]})
    assert r.status_code == 200
    results = r.json()["results"]
    assert results[0]["ok"] and not results[1]["ok"] and results[1]["error"]
    assert _titles(admin) == {"One", "Two", "Solo", "Old"}


def test_files_move_to_the_bin_folder_and_back_and_read_only_libraries_are_never_written(
    lib: Lib, db: Session, journal: Path
) -> None:
    admin = lib.admin
    original = lib.managed / "Band" / "Album" / "01 One.mp3"
    data = original.read_bytes()
    old_file = lib.existing / "Old" / "Old.mp3"
    old_stat = old_file.stat()
    out = trash(admin, "track", [lib.tracks["One"], lib.tracks["Old"]], remove_files=True)
    assert out["job"] is None  # two files move in the request
    by = {e["label"].split(" — ")[0]: e for e in out["entries"]}
    assert by["One"]["held_files"] == 1 and by["Old"]["held_files"] == 0

    held = entry(admin, by["One"]["id"])
    [fact] = held["media"]
    assert (
        fact["state"] == "held"
        and fact["root"] == "Managed"
        and fact["relative_path"] == "Band/Album/01 One.mp3"
    )
    assert fact["trash_path"] == f".sonara-trash/{held['id']}/01 One.mp3"
    assert not original.exists() and (lib.managed / fact["trash_path"]).read_bytes() == data
    assert str(lib.managed) not in json.dumps(held)  # no absolute paths in answers
    kept = entry(admin, by["Old"]["id"])["media"][0]
    assert kept["state"] == "read_only" and "read-only" in kept["note"]
    assert old_file.stat().st_mtime == old_stat.st_mtime and old_file.stat().st_size == old_stat.st_size
    assert not (lib.existing / ".sonara-trash").exists()
    audio = _audio(db, lib.tracks["One"])
    assert audio.status == "trashed" and audio.relative_path == fact["trash_path"]

    # scans neither catalogue the held file again nor call it missing
    assert rescan(db) == "completed"
    audio = _audio(db, lib.tracks["One"])
    assert audio.status == "trashed"
    assert (
        db.scalar(
            select(func.count()).select_from(AudioFile).where(AudioFile.relative_path.like(".sonara-trash%"))
        )
        == 1
    )
    assert _audio(db, lib.tracks["Old"]).status == "present"
    assert _titles(admin) == {"Two", "Solo"}

    # a new file took the path meanwhile: the held one comes back under a numbered name
    make_mp3(original, title="Another One", artist="Band", album="Album", track="1/2", seconds=3)
    assert rescan(db, lib.roots["Managed"]) == "completed"
    r = admin.post(f"{BIN}/{by['One']['id']}/restore")
    assert r.status_code == 200, r.text
    back = entry(admin, by["One"]["id"])["media"][0]
    assert back["state"] == "restored" and back["restored_path"] == "Band/Album/01 One (2).mp3"
    assert (lib.managed / "Band" / "Album" / "01 One (2).mp3").read_bytes() == data
    assert not (lib.managed / ".sonara-trash" / by["One"]["id"]).exists()
    assert admin.get(f"{API}/tracks/{lib.tracks['One']}/stream").status_code == 200
    # the read-only one comes back where it always was
    assert admin.post(f"{BIN}/{by['Old']['id']}/restore").status_code == 200
    assert _titles(admin) == {"One", "Two", "Solo", "Old", "Another One"}
    assert old_file.stat().st_mtime == old_stat.st_mtime


def test_a_held_file_whose_library_is_no_longer_managed_blocks_the_restore(
    lib: Lib, db: Session, journal: Path
) -> None:
    admin = lib.admin
    [item] = trash(admin, "track", [lib.tracks["Solo"]], remove_files=True)["entries"]
    db.execute(update(LibraryRoot).where(LibraryRoot.id == lib.roots["Managed"]).values(managed=False))
    db.commit()
    r = admin.post(f"{BIN}/{item['id']}/restore")
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "library_unavailable"
    assert "Managed" in entry(admin, item["id"])["blocker"]
    db.execute(update(LibraryRoot).where(LibraryRoot.id == lib.roots["Managed"]).values(managed=True))
    db.commit()
    assert admin.post(f"{BIN}/{item['id']}/restore").status_code == 200
    assert (lib.managed / "Solo" / "Single" / "01 Solo.mp3").is_file()


def test_audio_file_entries_and_files_compilation_parts_are_cut_from(
    lib: Lib, db: Session, journal: Path
) -> None:
    admin = lib.admin
    two = _audio(db, lib.tracks["Two"])
    [item] = trash(admin, "audio_file", [str(two.id)])["entries"]
    assert item["entity_type"] == "audio_file" and item["label"] == "02 Two.mp3 (Two — Band)"
    assert entry(admin, item["id"])["media"][0]["state"] == "trashed_in_place"
    assert _audio(db, lib.tracks["Two"]).status == "trashed"
    assert "Two" not in _titles(admin)  # its only file is out of the catalog
    assert rescan(db, lib.roots["Managed"]) == "completed"
    assert _audio(db, lib.tracks["Two"]).status == "trashed"  # a scan leaves it alone
    assert admin.post(f"{BIN}/{item['id']}/restore").status_code == 200
    assert _audio(db, lib.tracks["Two"]).status == "present" and "Two" in _titles(admin)

    # a compilation part is cut from "One": its file stays where it is
    source = db.get(Track, uuid.UUID(lib.tracks["One"]))
    assert source is not None
    part = Track(title="One (part)", title_normalized="one (part)", search_text="one (part)", available=True,
                 album_id=source.album_id, duration_ms=500)  # fmt: skip
    db.add(part)
    db.flush()
    db.add(
        TrackArtist(track_id=part.id, artist_id=source.artist_links[0].artist_id, role="primary", position=0)
    )
    db.add(VirtualTrack(track_id=part.id, source_track_id=source.id, start_ms=0, end_ms=500))
    db.commit()
    [one] = trash(admin, "track", [lib.tracks["One"]], remove_files=True)["entries"]
    fact = entry(admin, one["id"])["media"][0]
    assert fact["state"] == "shared" and "compilation parts" in fact["note"]
    assert (lib.managed / "Band" / "Album" / "01 One.mp3").is_file()
    db.expire_all()
    assert not db.get(Track, part.id).available  # type: ignore[union-attr] - the part can't play either
    preview = admin.post(f"{BIN}/{one['id']}/purge/preview").json()
    assert preview["blockers"] and preview["shared"]["compilation_parts"][0]["title"] == "One (part)"
    r = admin.post(f"{BIN}/{one['id']}/purge", json={"confirm": 1})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "compilation_parts"
    assert admin.post(f"{BIN}/{one['id']}/restore").status_code == 200
    db.expire_all()
    assert db.get(Track, part.id).available  # type: ignore[union-attr]


def test_files_on_a_storage_location_move_in_a_job_and_back(
    client: TestClient, db: Session, moto_s3: str, dispatched: list[Any], journal: Path
) -> None:
    from sonara.services.storage import media

    admin = complete_setup(client)
    made = s3_location(admin, moto_s3, prefix="library", provider=create_s3_provider(
        admin, moto_s3, max_attempts=1, connect_timeout_s=1, read_timeout_s=2))  # fmt: skip
    s3 = s3_client(moto_s3)
    data = b"ID3" + bytes(range(256)) * 16  # the bytes only travel; nothing reads them as audio here
    s3.put_object(Bucket=made["bucket"], Key="library/Cloud/a.mp3", Body=data)
    location_id = uuid.UUID(made["location"]["id"])
    from sonara.models import StorageLocation

    location = db.get(StorageLocation, location_id)
    assert location is not None
    location.purpose = "library"
    root = LibraryRoot(name="Cloud", path=media.remote_root_path(location_id), managed=True, read_only=False,
                       storage_location_id=location_id)  # fmt: skip
    db.add(root)
    db.flush()
    track = Track(title="Cloud Song", title_normalized="cloud song", search_text="cloud song", available=True)
    db.add(track)
    db.flush()
    audio = AudioFile(library_root_id=root.id, relative_path="Cloud/a.mp3", size_bytes=len(data), mtime=utcnow(),
                      codec="mp3", container="mp3", track_id=track.id, status="present",
                      content_hash=hashlib.sha256(data).digest())  # fmt: skip
    db.add(audio)
    db.flush()
    track.primary_audio_file_id = audio.id
    db.commit()

    out = trash(admin, "track", [str(track.id)], remove_files=True)
    assert (
        out["job"] is not None and out["job"]["kind"] == "trash"
    )  # files on a storage location move in a job
    [item] = out["entries"]
    assert entry(admin, item["id"])["media"][0]["state"] == "moving"
    run_jobs_inline(dispatched)
    fact = entry(admin, item["id"])["media"][0]
    assert fact["state"] == "held" and fact["trash_path"] == f".sonara-trash/{item['id']}/a.mp3"
    keys = {
        o["Key"] for o in s3.list_objects_v2(Bucket=made["bucket"], Prefix="library/").get("Contents", [])
    }
    assert f"library/.sonara-trash/{item['id']}/a.mp3" in keys and "library/Cloud/a.mp3" not in keys
    db.expire_all()
    assert db.get(VaultJob, uuid.UUID(out["job"]["id"])).status == "completed"  # type: ignore[union-attr]

    r = admin.post(f"{BIN}/{item['id']}/restore")
    assert r.status_code == 200, r.text
    keys = {
        o["Key"] for o in s3.list_objects_v2(Bucket=made["bucket"], Prefix="library/").get("Contents", [])
    }
    assert "library/Cloud/a.mp3" in keys and not any(".sonara-trash" in k for k in keys)
    assert s3.get_object(Bucket=made["bucket"], Key="library/Cloud/a.mp3")["Body"].read() == data
    db.expire_all()
    back = db.get(AudioFile, audio.id)
    assert back is not None and back.status == "present" and back.relative_path == "Cloud/a.mp3"


# --- permanent deletion -------------------------------------------------------------------------------------------


def test_purge_previews_needs_the_count_is_protected_and_records_what_it_left(
    lib: Lib, db: Session, journal: Path, guarded: list[dict[str, Any]], dispatched: list[Any]
) -> None:
    admin = lib.admin
    one, old = lib.tracks["One"], lib.tracks["Old"]
    playlist = admin.post(f"{API}/playlists", json={"name": "Mix", "track_ids": [one, old]}).json()
    assert admin.put(f"{API}/me/favorites/track/{one}").status_code == 204
    me = _admin(db)
    db.add(ListeningEvent(user_id=me.id, track_id=uuid.UUID(one), client_event_id="e1", started_at=utcnow(),
                          played_ms=1000))  # fmt: skip
    db.commit()
    held_audio = _audio(db, one)
    held_id, held_size = held_audio.id, held_audio.size_bytes
    trashed = trash(admin, "track", [one, old], remove_files=True)["entries"]
    by = {e["label"].split(" — ")[0]: e for e in trashed}
    trash_file = lib.managed / ".sonara-trash" / by["One"]["id"] / "01 One.mp3"
    assert trash_file.is_file()

    preview = admin.post(f"{BIN}/{by['One']['id']}/purge/preview").json()
    assert preview["count"] == 1 and preview["entities"]["recordings"] == 1
    assert preview["files"] == {"delete": 1, "delete_bytes": held_size, "left_in_place": 0}
    assert preview["shared"]["playlist_slots"] == 1 and preview["shared"]["favorites"] == 1
    assert preview["shared"]["plays"] == 1 and preview["blockers"] == []
    assert preview["protection"]["kind"] == "tracks.purge"
    assert preview["recovery_points"]["count"] == 0 and "No recovery point" in preview["consequence"]
    db.expire_all()
    assert db.get(Track, uuid.UUID(one)) is not None and trash_file.is_file()  # a preview changes nothing

    r = admin.post(f"{BIN}/{by['One']['id']}/purge", json={"confirm": 2})
    assert r.status_code == 409 and r.json()["error"]["details"] == {"reason": "confirm", "count": 1}
    assert guarded == []
    r = admin.post(f"{BIN}/{by['One']['id']}/purge", json={"confirm": 1})
    assert r.status_code == 200, r.text
    assert r.json() == {"purged": 1, "job": None}
    assert [c.get("kind") or c.get("finish") for c in guarded] == ["tracks.purge", "completed"]
    assert guarded[0]["entities"] == [("track", one)] and guarded[0]["origin"] == "request"
    assert guarded[0]["media"] == [{"asset_type": "audio", "asset_id": str(held_id)}]
    db.expire_all()
    assert db.get(Track, uuid.UUID(one)) is None and db.get(AudioFile, held_id) is None
    assert not trash_file.exists() and not trash_file.parent.exists()
    slots = list(
        db.scalars(select(PlaylistEntry).where(PlaylistEntry.playlist_id == uuid.UUID(playlist["id"])))
    )
    assert len(slots) == 2 and {s.title_snapshot for s in slots if s.track_id is None} == {"One"}
    event = db.scalar(select(ListeningEvent).where(ListeningEvent.client_event_id == "e1"))
    assert event is not None and event.track_id is None and event.title_snapshot == "One"
    assert event.artist_snapshot == "Band"
    record = db.scalar(select(VaultDeletionRecord).where(VaultDeletionRecord.kind == "track_purge"))
    assert record is not None and record.subject["track_id"] == one
    [purged_fact] = record.subject["files"]
    assert purged_fact["left_in_place"] is False and purged_fact["relative_path"].startswith(".sonara-trash/")
    assert str(lib.managed) not in json.dumps(record.subject)
    assert entry(admin, by["One"]["id"])["state"] == "purged"
    assert admin.post(f"{BIN}/{by['One']['id']}/restore").status_code == 409
    journaled = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert [d["id"] for d in journaled] == [str(record.id)]
    assert ("vault.deletions", {}) in [(name, kw) for name, kw in dispatched]
    records = admin.get(f"{API}/vault/deletion-records").json()["items"]
    assert [r["kind"] for r in records] == ["track_purge"]

    # a file Sonara never moved (a read-only library) stays on disk; scans never catalogue it again
    old_file = lib.existing / "Old" / "Old.mp3"
    preview = admin.post(f"{BIN}/{by['Old']['id']}/purge/preview").json()
    assert preview["files"]["left_in_place"] == 1 and "stays where it is" in preview["consequence"]
    assert admin.post(f"{BIN}/{by['Old']['id']}/purge", json={"confirm": 1}).status_code == 200
    assert old_file.is_file()
    db.expire_all()
    record = db.scalar(select(VaultDeletionRecord).where(VaultDeletionRecord.kind == "track_purge",
                                                         VaultDeletionRecord.subject["track_id"].astext == old))  # fmt: skip
    assert record is not None
    left = record.subject["files"][0]
    assert left["left_in_place"] and left["relative_path"] == "Old/Old.mp3"
    assert left["sha256"] == hashlib.sha256(old_file.read_bytes()).hexdigest()
    assert rescan(db) == "completed"
    assert (
        db.scalar(select(func.count()).select_from(AudioFile).where(AudioFile.relative_path == "Old/Old.mp3"))
        == 0
    )
    assert "Old" not in _titles(admin)
    # …unless a different file is put there
    data = old_file.read_bytes()
    old_file.write_bytes(data + b"\0" * 64)
    hidden = deletions.purged_files(db, lib.roots["Existing"])
    assert "Old/Old.mp3" in hidden
    assert rescan(db) == "completed"
    assert (
        db.scalar(select(func.count()).select_from(AudioFile).where(AudioFile.relative_path == "Old/Old.mp3"))
        == 1
    )


def test_purging_an_album_and_bulk_purge(
    lib: Lib, db: Session, journal: Path, guarded: list[dict[str, Any]]
) -> None:
    admin = lib.admin
    [group] = trash(admin, "album", [lib.albums["Album"]], remove_files=True)["entries"]
    assert admin.post(f"{BIN}/{group['id']}/purge/preview").json()["count"] == 2
    assert admin.post(f"{BIN}/{group['id']}/purge", json={"confirm": 2}).status_code == 200
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Track).where(Track.title.in_(("One", "Two")))) == 0
    assert entry(admin, group["id"])["state"] == "purged"
    assert not any((lib.managed / ".sonara-trash").iterdir())
    assert len(db.scalars(select(VaultDeletionRecord)).all()) == 2

    a = trash(admin, "track", [lib.tracks["Solo"]])["entries"][0]
    b = trash(admin, "track", [lib.tracks["Old"]])["entries"][0]
    r = admin.post(f"{BIN}/purge", json={"ids": [a["id"], b["id"]], "confirm": 1})
    assert r.status_code == 409 and r.json()["error"]["details"]["count"] == 2
    r = admin.post(f"{BIN}/purge", json={"ids": [a["id"], b["id"]], "confirm": 2})
    assert r.status_code == 200 and all(x["ok"] for x in r.json()["results"])
    assert _titles(admin) == set()


# --- expiry -------------------------------------------------------------------------------------------------------


def test_expiry_tells_people_first_and_never_purges_library_items_on_its_own(
    lib: Lib, db: Session, journal: Path, guarded: list[dict[str, Any]], dispatched: list[Any]
) -> None:
    admin = lib.admin
    [item] = trash(admin, "track", [lib.tracks["Solo"]], remove_files=True)["entries"]
    playlist = admin.post(f"{API}/playlists", json={"name": "Old mix"}).json()
    assert admin.delete(f"{API}/playlists/{playlist['id']}").status_code == 204
    [mine] = _open(admin, entity_type="playlist")
    soon = utcnow() + timedelta(days=2)
    db.execute(update(VaultRecycleBin).values(expires_at=soon))
    db.commit()

    first = expire(db)
    db.commit()
    assert first["notified"] >= 2 and first["expired"] == 0 and first["dropped"] == 0
    notes = [n.title for n in db.scalars(select(Notification))]
    assert any("leave the recycle bin soon" in t or "leaves the recycle bin soon" in t for t in notes)
    assert expire(db)["notified"] == 0  # once
    db.commit()

    db.execute(update(VaultRecycleBin).values(expires_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    done = expire(db)
    db.commit()
    assert done["expired"] == 1 and done["dropped"] == 1 and done["purges_started"] == 0
    assert entry(admin, item["id"])["state"] == "expired"
    assert entry(admin, item["id"])["restorable"]  # a library item waits for someone
    assert (lib.managed / ".sonara-trash" / item["id"] / "01 Solo.mp3").is_file()
    gone = entry(admin, mine["id"])
    assert gone["state"] == "purged" and not gone["has_snapshot"] and not gone["restorable"]
    record = db.scalar(select(VaultDeletionRecord).where(VaultDeletionRecord.kind == "entity_purge"))
    assert record is not None and record.reason == "expired" and record.subject["entity_type"] == "playlist"
    assert guarded == []

    # with recycle_bin_purge_files, an expired library item is purged in a job, protected first
    settings = config.settings(db).model_dump()
    from sonara.services.settings import put_group

    put_group(db, "vault", {**settings, "recycle_bin_purge_files": True})
    db.commit()
    config.invalidate()
    started = expire(db)
    db.commit()
    assert started["purges_started"] == 1
    job = db.scalar(select(VaultJob).where(VaultJob.kind == "purge"))
    assert job is not None and job.origin == "system"
    run_jobs_inline(dispatched)
    db.expire_all()
    assert db.get(Track, uuid.UUID(lib.tracks["Solo"])) is None
    assert entry(admin, item["id"])["state"] == "purged"
    assert not (lib.managed / ".sonara-trash" / item["id"]).exists()
    assert [c.get("kind") or c.get("finish") for c in guarded] == ["tracks.purge", "completed"]
    assert guarded[0]["origin"] == "system"
    operation = db.get(VaultOperation, guarded[0]["id"])
    assert operation is not None and operation.status == "completed"
    record = db.scalar(select(VaultDeletionRecord).where(VaultDeletionRecord.kind == "track_purge"))
    assert record is not None and record.reason == "expired"


# --- permissions --------------------------------------------------------------------------------------------------


def test_permissions_per_role(
    app: Any, lib: Lib, db: Session, journal: Path, guarded: list[dict[str, Any]]
) -> None:
    admin = lib.admin
    person(admin, "keeper", "library_manager")
    person(admin, "fan", "user")
    keeper, fan = as_user(app, "keeper"), as_user(app, "fan")

    # trashing library items needs library.manage
    assert (
        fan.post(f"{BIN}/trash", json={"entity_type": "track", "ids": [lib.tracks["One"]]}).status_code == 403
    )
    [item] = trash(keeper, "track", [lib.tracks["One"]])["entries"]
    # a listener's own things are theirs; library items aren't
    created = fan.post(f"{API}/playlists", json={"name": "Fan mix", "track_ids": [lib.tracks["Two"]]}).json()
    assert fan.delete(f"{API}/playlists/{created['id']}").status_code == 204
    [own] = _open(fan)
    assert own["entity_type"] == "playlist" and own["personal"] and own["owner"] == "Fan"
    assert fan.get(f"{BIN}/{item['id']}").status_code == 404
    assert fan.post(f"{BIN}/{item['id']}/restore").status_code == 404
    # a library manager sees library items, not other people's things
    assert {e["id"] for e in _open(keeper)} == {item["id"]}
    assert keeper.get(f"{BIN}/{own['id']}").status_code == 404
    assert keeper.post(f"{BIN}/{item['id']}/purge/preview").status_code == 403
    assert keeper.post(f"{BIN}/{item['id']}/purge", json={"confirm": 1}).status_code == 403
    assert keeper.get(f"{API}/vault/deletion-records").status_code == 403
    # an admin sees everything
    assert {e["id"] for e in _open(admin)} == {item["id"], own["id"]}
    # owners restore and purge their own things
    assert fan.post(f"{BIN}/{own['id']}/purge/preview").json()["count"] == 1
    assert fan.post(f"{BIN}/{own['id']}/restore").status_code == 200
    assert fan.get(f"{API}/playlists/{created['id']}").status_code == 200
    assert keeper.post(f"{BIN}/{item['id']}/restore").status_code == 200
    assert "One" in _titles(admin)
    db.expire_all()
    assert recycle.can_purge(_admin(db), db.get(VaultRecycleBin, uuid.UUID(item["id"])))  # type: ignore[arg-type]


def test_demo_guests_and_module_accounts_have_no_bin(lib: Lib, db: Session, journal: Path) -> None:
    from sonara.services import playlists

    for kind in ("module", "demo"):
        account = User(username=f"{kind}-test", display_name=kind.title(), kind=kind, is_active=True,
                       password_hash="!")  # fmt: skip
        db.add(account)
        db.flush()
        owned = playlists.create_playlist(db, account, name=f"{kind} list")
        assert recycle.bin_delete(db, "playlist", owned, actor_id=account.id) is None
        playlists.delete_playlist(db, owned, actor=account)
        db.commit()
    assert db.scalar(select(func.count()).select_from(VaultRecycleBin)) == 0
    assert db.scalar(select(func.count()).select_from(VaultSnapshot)) == 0
