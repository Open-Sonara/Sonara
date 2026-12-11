"""Sonara Migration (Phase 38) fix round A: a personal source is used only by its owner (administrators included),
body size caps, personal exports downloaded only by their owner, files removed with their rows and orphans swept,
server sources surviving their administrator's deletion, imported counts through duplicate merges, mapping keys past
512 characters, rating and favorite mappings following merges, rollback of plays and counts without a journal,
removal marking per category, scheduled syncs approved after a worker preview, export notifications, quiet waits,
Storage notifications for migration-started jobs, playlist downloads that keep missing entries, import slots that
fill themselves, smart playlist labels in bundles and recording relationships imported from bundles."""

from __future__ import annotations

import io
import json
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Composition,
    ImportBatch,
    ImportedPlayStatistic,
    ImportEntry,
    ListeningEvent,
    MigrationExport,
    MigrationJob,
    MigrationJobStage,
    MigrationPlan,
    MigrationSource,
    MigrationSourceMapping,
    MigrationUpload,
    Notification,
    Playlist,
    PlaylistEntry,
    RecordingRelationship,
    SmartPlaylist,
    Track,
    User,
    UserTrackStatistics,
)
from sonara.models.metadata import Genre
from sonara.services import privacy
from sonara.services.library import duplicates
from sonara.services.migrate import (
    bundles,
    cleanup,
    engine,
    events,
    exports,
    mappings,
    merges,
    plans,
    references,
    reports,
    rollback,
    smart,
    sources,
    sync,
    uploads,
)
from sonara.services.storage.jobs import common as storage_common
from sonara.services.versions import service as versions
from tests.helpers import complete_setup
from tests.integration.test_migrate_portable import (  # noqa: F401  (fixtures used by name)
    M3U,
    _approve_and_run,
    _as,
    _bundle_source,
    _export,
    _file,
    _files_import,
    _library,
    _members,
    _person,
    _preview,
    _set_instance,
    _SyncServer,
    _user,
    journaled_playlists,
    sync_server,
)
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration
API = "/api/v1"


def _files_source(db: Session, owner: User, name: str = "mix.m3u") -> tuple[MigrationUpload, MigrationSource]:
    upload = uploads.receive(db, owner, name, io.BytesIO(M3U))
    return upload, sources.create(db, owner, adapter="files", upload_ids=[upload.id])


def _track(db: Session, title: str, **fields: Any) -> Track:
    track = Track(title=title, title_normalized=title.lower(), search_text=title.lower(), **fields)
    db.add(track)
    db.flush()
    return track


# --- security and privacy ---------------------------------------------------------------------------------------


def test_a_personal_source_is_used_only_by_its_owner_even_by_administrators(
    client: TestClient, app: Any, db: Session
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    admin, listener = _user(db), _user(db, "listener")
    upload, source = _files_source(db, listener)
    plan = plans.create(db, listener, source_id=source.id, categories={"playlists": {"enabled": True}})
    db.commit()

    # the administrator sees the source but can't read it, plan it or run it
    for call in (lambda: sources.test(db, admin, source), lambda: sources.libraries(db, admin, source),
                 lambda: plans.create(db, admin, source_id=source.id, categories={"playlists": {"enabled": True}}),
                 lambda: plans.update(db, admin, plan, name="Mine now"),
                 lambda: engine.create_job(db, plan, admin)):  # fmt: skip
        with pytest.raises(Forbidden):
            call()
        db.rollback()
    with pytest.raises(NotFound):  # another person's upload is nobody else's, administrators included
        uploads.get_for(db, admin, upload.id)
    with pytest.raises(ValidationFailed):  # a personal source has no other accounts to map
        plans.set_user_mapping(db, admin, plan, source_user_id="someone", action="exclude")
    db.rollback()
    r = admin_api.post(f"{API}/migration/plans", json={"source_id": str(source.id),
                                                       "categories": {"playlists": {"enabled": True}}})  # fmt: skip
    assert r.status_code == 403, r.text

    # the owner's job: the administrator may not preview or approve it
    plan = db.get(MigrationPlan, plan.id)
    assert plan is not None
    job = _preview(db, engine.create_job(db, plan, listener))
    with pytest.raises(Forbidden):
        engine.request_preview(db, job, admin)
    db.rollback()
    job = db.get(MigrationJob, job.id)
    assert job is not None
    with pytest.raises(Forbidden):
        engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint)
    db.rollback()
    job = db.get(MigrationJob, job.id)
    assert job is not None
    done = _approve_and_run(db, job, _user(db, "listener"))
    assert done.state in ("completed", "completed_with_errors"), done.error  # its own job runs
    assert uploads.get_for(db, _user(db, "listener"), upload.id).id == upload.id


def test_size_caps_on_settings_free_form_bodies_and_credential_extras(
    client: TestClient, db: Session
) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    upload, source = _files_source(db, admin)
    plan = plans.create(db, admin, source_id=source.id, categories={"playlists": {"enabled": True}})
    db.commit()
    big = "x" * (70 * 1024)

    r = admin_api.post(f"{API}/migration/sources", json={"adapter": "files", "upload_ids": [str(upload.id)],
                                                         "settings": {"note": big}})  # fmt: skip
    assert r.status_code == 422, r.text
    with pytest.raises(ValidationFailed):  # the service caps it too (patches and internal callers)
        sources.create(db, admin, adapter="files", upload_ids=[upload.id], settings_={"note": big})
    db.rollback()
    r = admin_api.post(f"{API}/migration/sources", json={
        "adapter": "files", "upload_ids": [str(upload.id)],
        "credential": {"kind": "api_key", "secret": "s3cret", "extra": {"region": "y" * 5000}}})  # fmt: skip
    assert r.status_code == 422, r.text
    assert "s3cret" not in r.text
    many = {f"k{i}": "v" for i in range(25)}
    r = admin_api.post(f"{API}/migration/sources", json={
        "adapter": "files", "upload_ids": [str(upload.id)],
        "credential": {"kind": "api_key", "secret": "s3cret", "extra": many}})  # fmt: skip
    assert r.status_code == 422, r.text
    r = admin_api.post(
        f"{API}/migration/plans/{plan.id}/wizard", json={"step": "matching", "data": {"x": big}}
    )
    assert r.status_code == 422, r.text


def test_only_the_owner_downloads_a_personal_export(client: TestClient, app: Any, db: Session) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    admin, listener = _user(db), _user(db, "listener")
    export = _export(db, listener, fmt="json", categories=["playlists"])
    assert _file(db, listener, export).is_file()
    with pytest.raises(Forbidden):
        exports.download_path(db, admin, export)
    r = admin_api.get(f"{API}/migration/exports/{export.id}/download")
    assert r.status_code == 403, r.text
    r = admin_api.get(f"{API}/migration/exports?everyone=true")
    assert r.status_code == 200 and str(export.id) in r.text  # administrators still list and delete it

    # the export's own notification: "Your export is ready", opening the Exports page (no job id)
    rows = list(db.scalars(select(Notification).where(Notification.user_id == listener.id,
                                                      Notification.category == "migration")))  # fmt: skip
    assert len(rows) == 1 and rows[0].title == "Your export is ready"
    assert rows[0].data["kind"] == "migration_export" and rows[0].data["event"] == "export_ready"
    assert rows[0].data["export_id"] == str(export.id) and "job_id" not in rows[0].data


def test_exports_emit_no_import_events(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    complete_setup(client)
    admin = _user(db)
    seen: list[str] = []
    original = events.emit

    def record(db_: Session, event_type: str, job: MigrationJob, payload: Any = None, **kw: Any) -> None:
        seen.append(event_type)
        original(db_, event_type, job, payload, **kw)

    monkeypatch.setattr(events, "emit", record)
    _export(db, admin, fmt="json", categories=["playlists"])
    assert "migration.completed" not in seen and "migration.failed" not in seen


def test_deleting_an_account_removes_its_files_and_keeps_its_server_sources(
    client: TestClient, app: Any, db: Session
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "second", "admin")
    _person(admin_api, "listener")
    second, listener = _user(db, "second"), _user(db, "listener")
    # a server source the second administrator connected, with a mapping that names other people's data
    server = sources.create(db, second, adapter="files", scope="server",
                            upload_ids=[uploads.receive(db, second, "srv.m3u", io.BytesIO(M3U)).id])  # fmt: skip
    server_plan = plans.create(db, second, source_id=server.id, categories={"playlists": {"enabled": True}})
    mapping = mappings.upsert(db, server.id, "playlist", "pl:1", dest_id=uuid.uuid4(), state="exact",
                              method="manual")  # fmt: skip
    # the listener's own upload and export
    upload, _personal = _files_source(db, listener)
    db.commit()
    export = _export(db, listener, fmt="json", categories=["playlists"])
    upload_path, export_path = uploads.path_of(upload), _file(db, listener, export)
    upload_id, export_id = upload.id, export.id
    assert upload_path.is_file() and export_path.is_file()

    recent_database_point()  # Sonara Vault: deleting an account needs a recent database point
    r = admin_api.delete(f"{API}/users/{listener.id}")
    assert r.status_code == 204, r.text
    db.expire_all()
    assert not upload_path.exists() and not export_path.exists()
    assert db.get(MigrationUpload, upload_id) is None and db.get(MigrationExport, export_id) is None

    r = admin_api.delete(f"{API}/users/{second.id}")
    assert r.status_code == 204, r.text
    db.expire_all()
    admin = _user(db)
    kept = db.get(MigrationSource, server.id)
    assert kept is not None and kept.owner_id == admin.id
    plan = db.get(MigrationPlan, server_plan.id)
    assert plan is not None and plan.owner_id == admin.id
    assert db.get(MigrationSourceMapping, mapping.id) is not None


def test_the_cleanup_sweeps_files_no_row_names(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    upload, _source = _files_source(db, admin)
    db.commit()
    root = get_settings().data_dir / "migration"
    stray_upload = root / "uploads" / str(uuid.uuid4())
    stray_export = root / "exports" / str(uuid.uuid4())
    young = root / "uploads" / str(uuid.uuid4())
    stray_export.mkdir(parents=True)
    (stray_export / "old.zip").write_bytes(b"PK")
    for path in (stray_upload, young):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"left behind")
    old = time.time() - 3 * 3600
    for path in (stray_upload, stray_export):
        os.utime(path, (old, old))
    kept = uploads.path_of(upload)
    os.utime(kept, (old, old))

    assert cleanup.anything_to_clean(db)
    result = cleanup.run(db)
    assert result["orphans_removed"] == 2
    assert not stray_upload.exists() and not stray_export.exists()
    assert (
        young.exists() and kept.exists()
    )  # a young entry may be about to commit; a ready upload keeps its file


# --- data integrity ---------------------------------------------------------------------------------------------


def test_a_duplicate_merge_keeps_imported_plays_imported(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    keep, gone = _track(db, "Song"), _track(db, "Song (dupe)")
    as_of = utcnow() - timedelta(days=30)
    for name, track, count in (("a.m3u", keep, 10), ("b.m3u", gone, 6)):
        _upload, source = _files_source(db, admin, name)
        db.add(ImportedPlayStatistic(user_id=admin.id, source_id=source.id, source_key=f"k:{name}",
                                     track_id=track.id, play_count=count, as_of=as_of))  # fmt: skip
    db.flush()
    privacy.rebuild_track_statistics(db, admin.id, [keep.id, gone.id])
    db.flush()

    duplicates.merge_track_into(db, gone.id, keep.id, user_id=admin.id)
    db.flush()
    db.expire_all()
    row = db.get(UserTrackStatistics, (admin.id, keep.id))
    assert row is not None
    # overlapping sources combine (never summed), and every play stays imported: none became a native play
    assert row.play_count == 10 and row.imported_play_count == 10
    assert db.scalar(select(func.count()).select_from(ImportedPlayStatistic).where(
        ImportedPlayStatistic.track_id == keep.id)) == 2  # fmt: skip


def test_mapping_keys_past_512_characters_are_found_again(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    _upload, source = _files_source(db, admin)
    long_id = "spotify:playlist:" + "x" * 700
    first = mappings.upsert(
        db, source.id, "playlist", long_id, dest_id=uuid.uuid4(), state="exact", method="manual"
    )
    assert first.source_entity_id.startswith("sha256:") and len(first.source_entity_id) <= mappings.KEY_MAX
    found = mappings.get(db, source.id, "playlist", long_id)
    assert found is not None and found.id == first.id
    assert set(mappings.get_many(db, source.id, "playlist", [long_id])) == {long_id}
    again = mappings.upsert(db, source.id, "playlist", long_id, dest_id=first.dest_id, state="exact",
                            method="manual")  # fmt: skip
    assert again.id == first.id
    assert db.scalar(select(func.count()).select_from(MigrationSourceMapping)) == 1


def test_rating_and_favorite_mappings_follow_merges(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    _upload, source = _files_source(db, admin)
    keep, gone = _track(db, "Keep"), _track(db, "Gone")
    artist = Artist(name="Ada", sort_name="Ada", name_normalized="ada")
    db.add(artist)
    db.flush()
    album_a = Album(title="A", title_normalized="a", album_artist_id=artist.id)
    album_b = Album(title="B", title_normalized="b", album_artist_id=artist.id)
    db.add_all([album_a, album_b])
    db.flush()

    def mapping(entity_type: str, key: str, dest_type: str, dest_id: uuid.UUID, **details: Any) -> uuid.UUID:
        return mappings.upsert(db, source.id, entity_type, key, dest_type=dest_type, dest_id=dest_id, state="exact",
                               method="manual", details=details).id  # fmt: skip

    rating = mapping("rating", "r1", "rating", gone.id)
    fav_track = mapping("favorite", "f1", "favorite", gone.id, kind="track")
    fav_album = mapping("favorite", "f2", "favorite", album_b.id, kind="album")
    merges.on_track_merge(db, gone.id, keep.id)
    merges.on_album_merge(db, album_b.id, album_a.id)
    db.expire_all()
    assert db.get(MigrationSourceMapping, rating).dest_id == keep.id  # type: ignore[union-attr]
    assert db.get(MigrationSourceMapping, fav_track).dest_id == keep.id  # type: ignore[union-attr]
    assert db.get(MigrationSourceMapping, fav_album).dest_id == album_a.id  # type: ignore[union-attr]


def test_removal_marking_never_flags_another_categorys_mappings(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    _upload, source = _files_source(db, admin)
    seen = utcnow()
    ids = {}
    for key, entity_type, category in (("p1", "playlist", "playlists"), ("s1", "playlist", "smart_playlists"),
                                       ("old", "playlist", None), ("c1", "monitor", "collections"),
                                       ("m1", "monitor", "monitoring")):  # fmt: skip
        details = {"category": category} if category else {}
        ids[key] = mappings.upsert(db, source.id, entity_type, key, dest_id=uuid.uuid4(), state="exact",
                                   method="manual", details=details).id  # fmt: skip
    db.execute(text("UPDATE migration_source_mappings SET last_synced_at = now() - interval '1 day'"))
    assert reports.REMOVAL_TYPES["collections"] == "monitor" == reports.REMOVAL_TYPES["monitoring"]

    assert mappings.mark_removed(db, source.id, "playlist", seen_since=seen, category="playlists",
                                 untagged=True) == 2  # its own and the untagged one  # fmt: skip
    assert mappings.mark_removed(db, source.id, "monitor", seen_since=seen, category="collections",
                                 untagged=False) == 1  # fmt: skip
    db.expire_all()
    removed = {k for k, i in ids.items() if db.get(MigrationSourceMapping, i).removed_at is not None}  # type: ignore[union-attr]
    assert removed == {"p1", "old", "c1"}


# --- rollback ---------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("journaled_playlists")
def test_rollback_removes_plays_and_counts_without_journal_entries_and_rebuilds_statistics(
    client: TestClient, db: Session
) -> None:
    complete_setup(client)
    admin = _user(db)
    track = _track(db, "Counted", duration_ms=200_000)
    job = _files_import(db, admin, ["one"])
    assert job.state == "completed"
    # what a history and play-count pass leaves: rows found by the job, none of them journaled
    db.execute(text("DELETE FROM migration_journal WHERE job_id = :j"), {"j": job.id})
    db.add(ListeningEvent(user_id=admin.id, track_id=track.id, client_event_id=uuid.uuid4().hex,
                          started_at=datetime(2025, 1, 2, tzinfo=UTC), played_ms=180_000, duration_ms=200_000,
                          counted=True, origin="migration", migration_source_id=job.source_id,
                          migration_job_id=job.id))  # fmt: skip
    db.add(ImportedPlayStatistic(user_id=admin.id, source_id=job.source_id, source_key="agg:1", track_id=track.id,
                                 play_count=40, as_of=utcnow() - timedelta(days=1), job_id=job.id))  # fmt: skip
    db.flush()
    privacy.rebuild_track_statistics(db, admin.id, [track.id])
    db.commit()
    stats = db.get(UserTrackStatistics, (admin.id, track.id))
    assert stats is not None and stats.imported_play_count == 40

    preview = rollback.rollback_preview(db, job, admin)
    assert preview["events"] == {"count": 1, "removable": True} and preview["aggregates"] == 1
    rolling = rollback.request_rollback(db, job, admin)
    rolling_id = rolling.id
    db.commit()
    engine.run(rolling_id, worker_id="r")
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(ListeningEvent).where(
        ListeningEvent.migration_job_id == job.id)) == 0  # fmt: skip
    assert db.scalar(select(func.count()).select_from(ImportedPlayStatistic)) == 0
    stats = db.get(UserTrackStatistics, (admin.id, track.id))
    assert stats is None or (stats.play_count, stats.imported_play_count) == (0, 0)
    done = db.get(MigrationJob, rolling_id)
    assert (
        done is not None and done.counters["aggregates_removed"] == 1 and done.counters["events_removed"] == 1
    )


# --- seams and engine -------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("journaled_playlists", "sync_server")
def test_a_scheduled_sync_previewed_on_a_worker_is_approved_and_reports_removals(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    complete_setup(client)
    admin = _user(db)
    # a server source read with a key (a sync needs its credential)
    source = sources.create(db, admin, adapter=_SyncServer.id,
                            credential=sources.CredentialInput(kind="api_key", secret="sync-server-key-0123"))  # fmt: skip
    plan = plans.create(db, admin, source_id=source.id, categories={"playlists": {"enabled": True}})
    plan.sync = {"mode": "scheduled", "interval_hours": 6}
    db.commit()
    # the preview hands off to a worker (engine.run); its standing approval is part of the preview itself
    job = sync.request(db, plan, admin, scheduled=True)
    job_id = job.id
    db.commit()
    engine.run(job_id, worker_id="w1")
    db.expire_all()
    job = db.get(MigrationJob, job_id)
    assert (
        job is not None and job.approved_by_id == admin.id and job.state in ("queued", "running", "completed")
    )

    # a sync that removes something reports it in its hook event
    if job.state == "queued":
        engine.run(job_id, worker_id="w2")
    payloads: list[dict[str, Any]] = []
    original = events.emit

    def record(db_: Session, event_type: str, job_: MigrationJob, payload: Any = None, **kw: Any) -> None:
        if event_type == "migration.sync_completed":
            payloads.append(dict(payload or {}))
        original(db_, event_type, job_, payload, **kw)

    monkeypatch.setattr(events, "emit", record)
    monkeypatch.setattr(_SyncServer, "listed", ["Evening"])  # "Morning" is gone
    second = _approve_and_run(db, sync.request(db, db.get(MigrationPlan, plan.id), admin), admin)  # type: ignore[arg-type]
    assert second.state == "completed", second.error
    assert second.counters["removed_at_source"] == 1
    assert payloads and payloads[-1]["removed_at_source"] == 1


def test_waiting_for_the_same_thing_again_is_quiet(client: TestClient, db: Session,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    complete_setup(client)
    admin = _user(db)
    _upload, source = _files_source(db, admin)
    plan = plans.create(db, admin, source_id=source.id, categories={"playlists": {"enabled": True}})
    job = engine.create_job(db, plan, admin)
    seen: list[str] = []
    monkeypatch.setattr(events, "emit", lambda db_, event_type, *a, **kw: seen.append(event_type))
    later = utcnow() + timedelta(minutes=5)
    engine._park(db, job, "storage", later, "Copying files")
    engine._park(db, job, "storage", later, "Copying files")  # a poll: same wait
    assert seen == ["migration.paused"]
    engine._park(db, job, "window", later, "Outside the transfer window")  # a new wait
    assert seen == ["migration.paused", "migration.paused"]
    engine._unpark(job)
    engine._park(db, job, "window", later, "Outside the transfer window")
    assert len(seen) == 3


def test_storage_jobs_a_migration_starts_send_no_storage_notifications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str] = []
    hooks: list[str] = []
    monkeypatch.setattr(storage_common, "notify_admins", lambda db, title, body, **kw: sent.append(title))
    monkeypatch.setattr("sonara.services.hooks.emit", lambda db, event, payload, **kw: hooks.append(event))
    mine = SimpleNamespace(id=uuid.uuid4(), name="Adopt", state="completed", items_done=3, items_failed=0,
                           items_skipped=0, origin={"migration_job_id": str(uuid.uuid4())})  # fmt: skip
    theirs = SimpleNamespace(**{**vars(mine), "origin": {}})
    counts = {"items_done": 3, "items_failed": 0, "bytes": 0}
    storage_common._announce(None, mine, "migration", "Adopt", None, counts)  # type: ignore[arg-type]
    assert sent == [] and hooks == ["storage.migration_completed"]
    storage_common._announce(None, theirs, "migration", "Adopt", None, counts)  # type: ignore[arg-type]
    assert sent == ["Migration finished"] and len(hooks) == 2


def test_the_playlist_download_keeps_entries_without_a_file(client: TestClient, db: Session) -> None:
    api = complete_setup(client)
    admin = _user(db)
    track = _track(db, "No File", duration_ms=120_000)
    playlist = Playlist(owner_id=admin.id, name="Road", position="a0")
    db.add(playlist)
    db.flush()
    db.add_all([PlaylistEntry(playlist_id=playlist.id, track_id=track.id, position="a0"),
                PlaylistEntry(playlist_id=playlist.id, track_id=None, position="a1", title_snapshot="Gone Song",
                              artist_snapshot="Old Band")])  # fmt: skip
    db.commit()
    r = api.get(f"{API}/playlists/{playlist.id}/export?format=m3u8")
    assert r.status_code == 200, r.text
    lines = r.text.splitlines()
    assert lines[0] == "#EXTM3U"
    assert any(
        line.startswith("# Missing:") and "No File" in line and "no audio file" in line for line in lines
    )
    assert any(line.startswith("# Missing:") and "Gone Song" in line and "not in this library" in line
               for line in lines)  # fmt: skip


def test_import_slots_hold_a_reference_recording_and_fill_when_the_music_arrives(
    client: TestClient, db: Session
) -> None:
    from sonara.services.imports import service as imports

    complete_setup(client)
    admin = _user(db)
    batch = ImportBatch(owner_id=admin.id, source_type="text", name="Imported", state="ready")
    db.add(batch)
    db.flush()
    db.add(ImportEntry(batch_id=batch.id, position=0, title="Arriving Song", artists=["Newcomer"],
                       isrc="USNEW2600001", status="unmatched"))  # fmt: skip
    db.flush()
    playlist = imports.apply(db, batch, admin, name=None)
    entry = db.scalar(select(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id))
    assert entry is not None and entry.track_id is None and entry.external_recording_id is not None

    arrived = _track(db, "Arriving Song", isrc="USNEW2600001")
    artist = Artist(name="Newcomer", sort_name="Newcomer", name_normalized="newcomer")
    db.add(artist)
    db.flush()
    from sonara.models import TrackArtist

    db.add(TrackArtist(track_id=arrived.id, artist_id=artist.id, role="primary", position=0))
    db.flush()
    references.reconcile(db, user_id=admin.id)
    db.flush()
    db.refresh(entry)
    assert entry.track_id == arrived.id


# --- bundles ----------------------------------------------------------------------------------------------------


def test_bundle_smart_playlists_carry_labels_that_relink_on_another_server(
    client: TestClient, db: Session, music_dir: Path
) -> None:
    api = complete_setup(client)
    admin = _user(db)
    _library(api, db, music_dir)
    genre = Genre(name="Zorbloop Wave", slug="zorbloop-wave")
    db.add(genre)
    db.flush()
    ada = db.scalar(select(Artist).where(Artist.name == "Ada"))
    assert ada is not None
    playlist = Playlist(owner_id=admin.id, name="Waves", position="a0", kind="smart")
    db.add(playlist)
    db.flush()
    db.add(SmartPlaylist(playlist_id=playlist.id, rules={"match": "all", "rules": [
        {"field": "genre", "op": "eq", "value": str(genre.id)},
        {"match": "any", "rules": [{"field": "artist_id", "op": "eq", "value": str(ada.id)}]}]}))  # fmt: skip
    db.commit()

    export = _export(db, admin, categories=["smart_playlists"])
    line = json.loads(_members(_file(db, admin, export))["data/smart_playlists.jsonl"].splitlines()[0])
    tree = line["rules"]["rules"]
    assert tree["rules"][0]["label"] == "Zorbloop Wave"
    assert tree["rules"][1]["rules"][0]["label"] == "Ada"

    # "the other server": the genre exists under another id
    db.delete(db.get(Genre, genre.id))
    db.flush()
    other = Genre(name="Zorbloop Wave", slug="zorbloop-wave")
    db.add(other)
    db.flush()
    record = bundles.parse("smart_playlists", line)
    translation = smart.translation_of(record, db)
    assert translation is not None and translation.rules is not None
    assert translation.rules["rules"][0]["value"] == str(other.id)


def test_bundle_recording_relationships_are_imported_once_and_roll_back(
    client: TestClient, db: Session, music_dir: Path
) -> None:
    api = complete_setup(client)
    admin = _user(db)
    tracks = _library(api, db, music_dir)
    first, second = tracks["First"], tracks["Second"]
    work = uuid.uuid4()
    kept = versions.create_composition(
        db, admin, title="First Work", original_artist="Ada", musicbrainz_work_id=work
    )
    lost = versions.create_composition(db, admin, title="Other Work", original_artist="Bea")
    lost.iswc = "T-123.456.789-0"
    versions.add_relationship(db, admin, first, kind="recording_of", composition_id=kept.id)
    versions.add_relationship(db, admin, second, kind="recording_of", composition_id=lost.id)
    versions.add_relationship(db, admin, second, kind="derived_from", related_track_id=first.id)
    db.commit()

    export = _export(db, admin, scope="server", categories=["library"])
    path = _file(db, admin, export)
    lines = [json.loads(x) for x in _members(path)[bundles.RELATIONSHIPS].splitlines()]
    assert {x["kind"] for x in lines} == {"recording_of", "derived_from"}
    assert {x["composition"]["title"] for x in lines if x.get("composition")} == {"First Work", "Other Work"}

    # "the other server": the relationships aren't there, nor is the second composition
    _set_instance(db, str(uuid.uuid4()))
    db.execute(text("DELETE FROM recording_relationships"))
    db.delete(db.get(Composition, lost.id))
    db.commit()
    source = _bundle_source(db, admin, path, scope="server")
    assert sources.capabilities(db, admin, source).categories["library"].level == "full"
    plan = plans.create(db, admin, source_id=source.id, categories={"library": {"enabled": True}})
    job = _approve_and_run(db, engine.create_job(db, plan, admin), admin)
    assert job.state == "completed", (job.error, job.report.get("failures"))

    rows = list(db.scalars(select(RecordingRelationship)))
    assert len(rows) == 3 and all(r.status == "confirmed" and r.method == "migration" for r in rows)
    derived = next(r for r in rows if r.kind == "derived_from")
    assert (derived.track_id, derived.related_track_id) == (second.id, first.id)
    found = next(r for r in rows if r.kind == "recording_of" and r.track_id == first.id)
    assert found.composition_id == kept.id  # found again by its MusicBrainz work id
    made = next(r for r in rows if r.kind == "recording_of" and r.track_id == second.id)
    composition = db.get(Composition, made.composition_id)
    assert composition is not None and (composition.title, composition.original_artist_name, composition.iswc) == (
        "Other Work", "Bea", "T-123.456.789-0")  # fmt: skip

    # importing again adds nothing
    plan = db.get(MigrationPlan, plan.id)
    assert plan is not None
    again = _approve_and_run(db, engine.create_job(db, plan, admin), admin)
    assert again.state == "completed", again.error
    assert db.scalar(select(func.count()).select_from(RecordingRelationship)) == 3
    apply_row = db.scalar(select(MigrationJobStage).where(MigrationJobStage.job_id == again.id,
                                                          MigrationJobStage.category == "library",
                                                          MigrationJobStage.stage == "apply"))  # fmt: skip
    assert apply_row is not None and apply_row.counters.get("duplicates_prevented", 0) >= 3

    # the rollback removes the relationships the first import made; compositions stay (like recordings, for review)
    rolling = rollback.request_rollback(db, db.get(MigrationJob, job.id), admin)  # type: ignore[arg-type]
    rolling_id = rolling.id
    db.commit()
    engine.run(rolling_id, worker_id="r")
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(RecordingRelationship)) == 0
    states = dict(db.execute(text("SELECT target_table, revert_state FROM migration_journal")).all())
    assert states == {"recording_relationships": "reverted", "compositions": "review"}
    assert db.get(Composition, composition.id) is not None and db.get(Composition, kept.id) is not None
