"""Sonara Vault (Phase 40) selective restore: staging databases (created, reused, dropped), previews (dependencies,
conflicts, media availability, unsupported and forbidden items), every conflict policy on a playlist, a recording
brought back with its per-user data and its audio file (checksum verified) while unrelated rows stay the same, an
identity match by MusicBrainz id, read-only libraries never written, workflows restored disabled, the safety snapshot
undo, an interrupted restore resuming, and ``identity.resolve`` without a Migration source. Skips without CREATEDB."""

from __future__ import annotations

import hashlib
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioFile,
    FlowWorkflow,
    LibraryRoot,
    Playlist,
    PlaylistEntry,
    Track,
    TrackArtist,
    User,
    UserRating,
    VaultRestore,
    VaultSnapshot,
    VaultStagingDatabase,
)
from sonara.services.vault import jobs, restore_apply, restore_staging
from tests.helpers import ApiClient, complete_setup, login
from tests.vault_helpers import FileSpec, builtin_destination, make_point, run_jobs_inline

pytestmark = pytest.mark.integration
API = "/api/v1"


@pytest.fixture(autouse=True)
def createdb() -> None:
    if not restore_staging.can_create():
        pytest.skip("the test database role can't create databases")


@pytest.fixture(autouse=True)
def other_builders(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The recycle and policies builders' stubs, faked: hidden subjects, reapplied deletions, budgets."""
    from sonara.services.vault import budgets, deletions

    state: dict[str, Any] = {"hidden": {}, "reapplied": []}
    monkeypatch.setattr(deletions, "hidden_subjects", lambda db: state["hidden"])
    monkeypatch.setattr(
        deletions, "reapply", lambda db, *, since, replaced: state["reapplied"].append(since) or {}
    )
    monkeypatch.setattr(budgets, "check_object", lambda db, **kw: None)
    monkeypatch.setattr(budgets, "record_transfer", lambda db, **kw: None)
    return state


@pytest.fixture(autouse=True)
def drop_staging(db_clean: None) -> Any:
    yield
    from sonara.db.session import session_scope

    with session_scope() as db:
        for stage in db.scalars(select(VaultStagingDatabase).where(VaultStagingDatabase.state != "dropped")):
            restore_staging._drop_database(stage.database_name)
            stage.state = "dropped"


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def _user(db: Session, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def _root(db: Session, admin: ApiClient, path: Path, *, read_only: bool = False) -> LibraryRoot:
    path.mkdir(parents=True, exist_ok=True)
    r = admin.post(f"{API}/library/roots", json={"name": f"Root {uuid.uuid4().hex[:6]}", "path": str(path),
                                                 "read_only": read_only})  # fmt: skip
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    return root


def _track(db: Session, title: str, artist: Artist, album: Album | None = None, **kw: Any) -> Track:
    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None,
                  search_text=title.lower(), **kw)  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    db.flush()
    return track


def _audio(db: Session, root: LibraryRoot, track: Track, relative: str, data: bytes) -> AudioFile:
    target = Path(root.path) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    audio = AudioFile(track_id=track.id, library_root_id=root.id, relative_path=relative, size_bytes=len(data),
                      mtime=utcnow(), codec="flac", container="flac", lossless=True, status="present",
                      content_hash=hashlib.sha256(data).digest())  # fmt: skip
    db.add(audio)
    db.flush()
    track.primary_audio_file_id = audio.id
    db.flush()
    return audio


def _restore(api: ApiClient, dispatched: list[Any], point_id: uuid.UUID, items: list[dict[str, str]], policy: str,
             *, decisions: dict[str, str] | None = None, target: dict[str, str] | None = None) -> dict[str, Any]:  # fmt: skip
    """Preview and run a restore through the API (jobs run inline); returns the finished restore."""
    body: dict[str, Any] = {
        "point_id": str(point_id),
        "selection": {"items": items},
        "conflict_policy": policy,
    }
    if target:
        body["target"] = target
    r = api.post(f"{API}/vault/restores/preview", json=body)
    assert r.status_code == 202, r.text
    restore_id = r.json()["id"]
    assert run_jobs_inline(dispatched) == ["completed"]
    previewed = api.get(f"{API}/vault/restores/{restore_id}").json()
    assert previewed["preview"]["state"] == "ready", previewed["preview"]
    r = api.post(f"{API}/vault/restores", json={"restore_id": restore_id, "decisions": decisions or {}})
    assert r.status_code == 202, r.text
    run_jobs_inline(dispatched)
    done = api.get(f"{API}/vault/restores/{restore_id}").json()
    done["previewed"] = previewed["preview"]
    return done


def _fingerprint(db: Session, sql: str) -> str:
    rows = db.execute(
        text(f"SELECT md5(coalesce(string_agg(x::text, ',' ORDER BY x::text), '')) FROM ({sql}) x")  # noqa: S608
    )
    return str(rows.scalar())


def test_recording_comes_back_with_its_user_data_and_file(client: TestClient, app: Any, db: Session, music_dir: Path,
                                                          vault_dir: Path, dispatched: list[Any],
                                                          other_builders: dict[str, Any]) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "listener", "user")
    listener = _user(db, "listener")
    root = _root(db, admin, music_dir)
    band = Artist(name="Band", sort_name="Band", name_normalized="band")
    db.add(band)
    db.flush()
    album = Album(title="LP", title_normalized="lp", album_artist_id=band.id)
    db.add(album)
    db.flush()
    song = _track(db, "Song", band, album)
    other = _track(db, "Other", band, album)
    data = b"fLaC" + uuid.uuid4().bytes * 512
    audio = _audio(db, root, song, "Band/LP/01 Song.flac", data)
    _audio(db, root, other, "Band/LP/02 Other.flac", b"other bytes")
    db.add_all([UserRating(user_id=listener.id, track_id=song.id, rating=5),
                UserRating(user_id=listener.id, track_id=other.id, rating=2)])  # fmt: skip
    playlist = Playlist(owner_id=listener.id, name="Mix", description="", position="a0")
    db.add(playlist)
    db.flush()
    db.add_all([PlaylistEntry(playlist_id=playlist.id, track_id=song.id, position="a0", title_snapshot="Song"),
                PlaylistEntry(playlist_id=playlist.id, track_id=other.id, position="a1", title_snapshot="Other")])  # fmt: skip
    db.commit()
    song_id, audio_id = song.id, audio.id
    point = make_point(db, builtin_destination(db), files=[
        FileSpec(audio.relative_path, data, asset_id=str(audio.id), track_id=str(song.id), root_id=str(root.id))])  # fmt: skip

    # the recording is purged after the point: row, file row and file
    (Path(root.path) / audio.relative_path).unlink()
    db.execute(delete(AudioFile).where(AudioFile.id == audio_id))
    db.execute(delete(Track).where(Track.id == song_id))
    db.commit()
    unrelated = ("SELECT * FROM users", "SELECT * FROM artists", "SELECT * FROM albums", "SELECT * FROM library_roots",
                 f"SELECT * FROM user_ratings WHERE track_id = '{other.id}'",  # noqa: S608
                 f"SELECT id, title, album_id FROM tracks WHERE id = '{other.id}'",  # noqa: S608
                 f"SELECT * FROM audio_files WHERE track_id = '{other.id}'")  # noqa: S608  # fmt: skip
    before = [_fingerprint(db, q) for q in unrelated]

    done = _restore(admin, dispatched, point.id, [{"type": "recording", "id": str(song_id)}], "missing_only")
    item = done["previewed"]["items"][0]
    assert item["status"] == "missing" and item["action"] == "restore", item
    assert item["media"] == {"files": 1, "available": 1, "bytes": len(data)}
    assert (
        item["rows"]["tracks"] == 1 and item["rows"]["user_ratings"] == 1 and item["rows"]["audio_files"] == 1
    )
    assert done["estimate"]["estimate"] is True and done["estimate"]["media_bytes"] == len(data)
    assert done["state"] == "completed", done
    result = done["results"]["entities"][f"recording:{song_id}"]
    assert result["outcome"] == "restored" and result["media"][0]["outcome"] == "restored", result
    assert done["duration_s"] is not None and done["duration_s"] >= 0

    db.expire_all()
    back = db.get(Track, song_id)
    assert back is not None and back.title == "Song" and back.album_id == album.id and back.available
    assert db.get(UserRating, (listener.id, song_id)).rating == 5  # type: ignore[union-attr]
    restored_audio = db.get(AudioFile, audio_id)
    assert restored_audio is not None and restored_audio.status == "present"
    assert hashlib.sha256((Path(root.path) / restored_audio.relative_path).read_bytes()).digest() == hashlib.sha256(
        data).digest()  # fmt: skip
    entries = db.scalars(select(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id)
                         .order_by(PlaylistEntry.position)).all()  # fmt: skip
    assert [e.track_id for e in entries] == [song_id, other.id]  # the playlist entry is linked again
    assert [_fingerprint(db, q) for q in unrelated] == before
    assert other_builders["reapplied"] == [point.created_at]
    assert db.scalar(select(func.count()).select_from(VaultStagingDatabase)
                     .where(VaultStagingDatabase.state == "ready")) == 1  # fmt: skip


def test_conflict_policies_on_a_playlist_and_undo(client: TestClient, app: Any, db: Session, tmp_path: Path,
                                                  vault_dir: Path, dispatched: list[Any]) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "listener", "user")
    api = _as(app, "listener")
    listener = _user(db, "listener")
    band = Artist(name="Band", sort_name="Band", name_normalized="band")
    db.add(band)
    db.flush()
    t1, t2, t3, t4 = (_track(db, f"T{i}", band) for i in range(1, 5))
    playlist = Playlist(owner_id=listener.id, name="Road trip", description="From backup", position="a0")
    db.add(playlist)
    db.flush()
    for position, track in enumerate((t1, t2, t3)):
        db.add(PlaylistEntry(playlist_id=playlist.id, track_id=track.id, position=f"a{position}",
                             title_snapshot=track.title, artist_snapshot="Band"))  # fmt: skip
    db.commit()
    pid = playlist.id
    point = make_point(db, builtin_destination(db))
    item = [{"type": "playlist", "id": str(pid)}]

    def titles() -> list[str]:
        db.expire_all()
        rows = db.execute(select(Track.title).join(PlaylistEntry, PlaylistEntry.track_id == Track.id)
                          .where(PlaylistEntry.playlist_id == pid).order_by(PlaylistEntry.position)).scalars()  # fmt: skip
        return list(rows)

    # after the point: T3 removed, T4 added, the description emptied
    db.execute(delete(PlaylistEntry).where(PlaylistEntry.playlist_id == pid, PlaylistEntry.track_id == t3.id))
    db.add(PlaylistEntry(playlist_id=pid, track_id=t4.id, position="a3", title_snapshot="T4"))
    db.execute(text("UPDATE playlists SET description = '' WHERE id = :p"), {"p": pid})
    db.commit()

    kept = _restore(api, dispatched, point.id, item, "missing_only")
    assert kept["previewed"]["items"][0]["status"] == "exists" and kept["previewed"]["conflicts"] == [
        f"playlist:{pid}"
    ]
    assert kept["results"]["entities"][f"playlist:{pid}"]["outcome"] == "kept_current"
    assert titles() == ["T1", "T2", "T4"]

    added = _restore(api, dispatched, point.id, item, "keep_current")
    assert added["results"]["entities"][f"playlist:{pid}"]["outcome"] == "added_missing"
    assert titles() == ["T1", "T2", "T4", "T3"]  # the removed entry comes back after the live ones
    assert db.get(Playlist, pid).description == ""  # type: ignore[union-attr]

    db.execute(text("UPDATE playlist_entries SET artist_snapshot = NULL WHERE track_id = :t"), {"t": t1.id})
    db.commit()
    merged = _restore(api, dispatched, point.id, item, "merge")
    assert merged["results"]["entities"][f"playlist:{pid}"]["filled"] == 1
    db.expire_all()
    assert db.scalar(select(PlaylistEntry.artist_snapshot).where(PlaylistEntry.track_id == t1.id)) == "Band"
    assert db.get(Playlist, pid).description == ""  # type: ignore[union-attr]  # set, so merge leaves it

    replaced = _restore(api, dispatched, point.id, item, "use_backup")
    outcome = replaced["results"]["entities"][f"playlist:{pid}"]
    assert outcome["outcome"] == "replaced" and outcome["safety_snapshot_id"]
    assert titles() == ["T1", "T2", "T3"]
    assert db.scalar(select(func.count()).select_from(VaultSnapshot).where(
        VaultSnapshot.owner_kind == "restore_safety", VaultSnapshot.owner_id == uuid.UUID(replaced["id"]))) == 1  # fmt: skip
    r = api.post(f"{API}/vault/restores/{replaced['id']}/undo")
    assert r.status_code == 202, r.text
    assert run_jobs_inline(dispatched) == ["completed"]
    assert titles() == ["T1", "T2", "T4", "T3"]  # as it was before the restore
    assert api.post(f"{API}/vault/restores/{replaced['id']}/undo").status_code == 409

    copied = _restore(api, dispatched, point.id, item, "copy")
    copy_id = copied["results"]["entities"][f"playlist:{pid}"]["live_id"]
    assert copy_id != str(pid)
    copy = db.get(Playlist, uuid.UUID(copy_id))
    assert copy is not None and copy.name == "Road trip" and copy.owner_id == listener.id
    assert titles() == ["T1", "T2", "T4", "T3"]

    r = api.post(f"{API}/vault/restores/preview", json={"point_id": str(point.id), "selection": {"items": item},
                                                        "conflict_policy": "ask"})  # fmt: skip
    run_jobs_inline(dispatched)
    assert api.post(f"{API}/vault/restores", json={"restore_id": r.json()["id"]}).status_code == 400
    asked = api.post(f"{API}/vault/restores", json={"restore_id": r.json()["id"],
                                                     "decisions": {f"playlist:{pid}": "skip"}})  # fmt: skip
    assert asked.status_code == 202, asked.text
    run_jobs_inline(dispatched)
    assert api.get(f"{API}/vault/restores/{r.json()['id']}").json()["results"]["entities"][f"playlist:{pid}"][
        "outcome"] == "kept_current"  # fmt: skip

    # the same id is free again: restored as it was
    db.execute(delete(Playlist).where(Playlist.id == pid))
    db.commit()
    again = _restore(api, dispatched, point.id, item, "missing_only")
    assert again["results"]["entities"][f"playlist:{pid}"]["outcome"] == "restored"
    assert titles() == ["T1", "T2", "T3"]
    # one staging database served every restore of the point
    assert db.scalar(select(func.count()).select_from(VaultStagingDatabase)) == 1


def test_identity_match_read_only_root_and_previews(client: TestClient, app: Any, db: Session, music_dir: Path,
                                                    vault_dir: Path, dispatched: list[Any]) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "listener", "user")
    _person(admin, "guest", "restricted")
    listener_api, guest = _as(app, "listener"), _as(app, "guest")
    listener = _user(db, "listener")
    root = _root(db, admin, music_dir)
    band = Artist(name="Band", sort_name="Band", name_normalized="band", musicbrainz_id=str(uuid.uuid4()))
    db.add(band)
    db.flush()
    mbid = str(uuid.uuid4())
    song = _track(db, "Song", band, musicbrainz_recording_id=mbid, duration_ms=200_000)
    kept = _track(db, "Kept", band)
    data = b"read only bytes"
    audio = _audio(db, root, kept, "Band/kept.flac", data)
    db.add(UserRating(user_id=listener.id, track_id=song.id, rating=4))
    theirs = Playlist(owner_id=_user(db, "admin").id, name="Admin's", position="a0")
    db.add(theirs)
    db.commit()
    song_id, kept_id, audio_id = song.id, kept.id, audio.id
    point = make_point(db, builtin_destination(db), files=[
        FileSpec(audio.relative_path, data, asset_id=str(audio.id), track_id=str(kept.id), root_id=str(root.id))])  # fmt: skip

    # re-imported under a new id with the same MusicBrainz id
    db.execute(delete(Track).where(Track.id == song_id))
    reimported = _track(db, "Song (re-import)", band, musicbrainz_recording_id=mbid, duration_ms=200_000)
    db.commit()
    done = _restore(admin, dispatched, point.id, [{"type": "recording", "id": str(song_id)}], "keep_current")
    item = done["previewed"]["items"][0]
    assert item["status"] == "matches" and item["live_id"] == str(reimported.id), item
    assert done["results"]["entities"][f"recording:{song_id}"]["outcome"] == "added_missing"
    db.expire_all()
    assert db.get(UserRating, (listener.id, reimported.id)).rating == 4  # type: ignore[union-attr]
    assert db.get(Track, song_id) is None

    # a read-only library is never written
    db.execute(text("UPDATE library_roots SET read_only = true WHERE id = :r"), {"r": root.id})
    (Path(root.path) / "Band/kept.flac").unlink()
    db.execute(delete(AudioFile).where(AudioFile.id == audio_id))
    db.execute(delete(Track).where(Track.id == kept_id))
    db.commit()
    done = _restore(admin, dispatched, point.id, [{"type": "recording", "id": str(kept_id)}], "missing_only")
    result = done["results"]["entities"][f"recording:{kept_id}"]
    assert result["outcome"] == "restored" and result["media"][0] == {
        "audio_file_id": str(audio_id), "outcome": "not_written", "reason": "read_only_root"}  # fmt: skip
    assert not (Path(root.path) / "Band/kept.flac").exists()

    # previews say what can't be done; permissions per entity and per type
    r = listener_api.post(f"{API}/vault/restores/preview", json={
        "point_id": str(point.id), "conflict_policy": "missing_only", "selection": {"items": [
            {"type": "playlist", "id": str(theirs.id)}, {"type": "playlist", "id": str(uuid.uuid4())},
            {"type": "music_video", "id": str(uuid.uuid4())}]}})  # fmt: skip
    assert r.status_code == 202, r.text
    run_jobs_inline(dispatched)
    preview = listener_api.get(f"{API}/vault/restores/{r.json()['id']}").json()["preview"]
    assert [i["status"] for i in preview["items"]] == ["forbidden", "not_in_point", "unsupported"]
    assert "label" not in preview["items"][0]
    assert listener_api.post(f"{API}/vault/restores/preview", json={
        "point_id": str(point.id), "selection": {"items": [{"type": "recording", "id": str(song_id)}]}}).status_code == 403  # fmt: skip
    assert guest.post(f"{API}/vault/restores/preview", json={
        "point_id": str(point.id), "selection": {"items": [{"type": "playlist", "id": str(theirs.id)}]}}).status_code == 403  # fmt: skip
    assert listener_api.get(f"{API}/vault/restores/{done['id']}").status_code == 404
    assert [x["id"] for x in listener_api.get(f"{API}/vault/restores").json()["items"]] == [r.json()["id"]]
    assert listener_api.get(f"{API}/vault/restores", params={"state": "preview"}).status_code == 200
    unknown = listener_api.get(f"{API}/vault/restores", params={"state": "made-up"})
    assert unknown.status_code == 400 and "preview" in unknown.json()["error"]["details"]["states"]


def test_workflows_come_back_disabled_and_restores_resume(client: TestClient, app: Any, db: Session,
                                                          vault_dir: Path, dispatched: list[Any],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "listener", "user")
    api = _as(app, "listener")
    listener = _user(db, "listener")
    workflow = FlowWorkflow(owner_id=listener.id, scope="personal", name="Nightly", draft={}, enabled=True)
    lists = [Playlist(owner_id=listener.id, name=f"List {i}", position=f"a{i}") for i in range(2)]
    db.add_all([workflow, *lists])
    db.commit()
    ids = [workflow.id, *(p.id for p in lists)]
    point = make_point(db, builtin_destination(db))
    db.execute(delete(FlowWorkflow).where(FlowWorkflow.id == ids[0]))
    db.execute(delete(Playlist).where(Playlist.id.in_(ids[1:])))
    db.commit()

    calls: list[str] = []
    real = restore_apply.apply_entity

    def counting(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(args[3].key)
        return real(*args, **kwargs)

    monkeypatch.setattr(restore_apply, "apply_entity", counting)
    monkeypatch.setattr(
        jobs, "RUN_BUDGET_S", 0.0
    )  # every checkpoint hands the job on: a restart after each entity
    items = [{"type": "workflow", "id": str(ids[0])}, *({"type": "playlist", "id": str(i)} for i in ids[1:])]
    done = _restore(api, dispatched, point.id, items, "missing_only")
    assert done["state"] == "completed", done
    assert sorted(calls) == sorted(f"{i['type']}:{i['id']}" for i in items)  # each entity applied once
    db.expire_all()
    back = db.get(FlowWorkflow, ids[0])
    assert back is not None and back.enabled is False and back.suspended is True
    assert back.suspended_reason == restore_apply.WORKFLOW_REVIEW
    assert all(db.get(Playlist, i) is not None for i in ids[1:])


def test_staging_databases_are_reused_then_dropped(client: TestClient, db: Session, tmp_path: Path,
                                                   vault_dir: Path) -> None:  # fmt: skip
    complete_setup(client)
    point = make_point(db, builtin_destination(db))
    first = restore_staging.ensure(db, point, folder=tmp_path)
    again = restore_staging.ensure(db, point, folder=tmp_path)
    assert first.id == again.id and first.state == "ready" and first.alembic_revision
    with restore_staging.engine_for(first.database_name) as engine, engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users")).scalar() == 1
    restore = VaultRestore(point_id=point.id, state="running", selection={}, requested_by_id=None)
    db.add(restore)
    db.commit()
    first.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    # in use by a running restore: kept
    job = jobs.create(db, "restore", restore_id=restore.id, enqueue=False)
    restore.job_id = job.id
    db.commit()
    assert restore_staging.sweep(db) == {"dropped": 0, "in_use": 1}
    jobs.cancel(db, job)
    db.commit()
    assert restore_staging.sweep(db) == {"dropped": 1, "in_use": 0}
    db.commit()
    admin = create_engine(get_settings().resolved_database_url, poolclass=NullPool)
    try:
        with admin.connect() as conn:
            assert conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"),
                                {"n": first.database_name}).scalar() is None  # fmt: skip
    finally:
        admin.dispose()


def test_identity_without_a_source_writes_nothing(db: Session) -> None:
    from sonara.models import MigrationSourceMapping, TrackExternalId
    from sonara.services.migrate import identity
    from sonara.services.migrate.records import TrackRecord

    band = Artist(name="Band", sort_name="Band", name_normalized="band")
    db.add(band)
    db.flush()
    mbid = str(uuid.uuid4())
    track = _track(db, "Song", band, musicbrainz_recording_id=mbid, duration_ms=180_000)
    db.commit()
    found = identity.resolve(db, None, [TrackRecord(source_id="x", title="Song", artists=["Band"], duration_ms=180_000,
                                                    musicbrainz_recording_id=mbid)],
                             write_mappings=True, references=True)  # fmt: skip
    assert found[0].usable() and found[0].track_id == track.id
    assert db.scalar(select(func.count()).select_from(MigrationSourceMapping)) == 0
    assert db.scalar(select(func.count()).select_from(TrackExternalId)) == 0
