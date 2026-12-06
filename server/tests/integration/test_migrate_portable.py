"""Sonara Migration (Phase 38) portability with a database (builder MP): exports in every format with expiring
downloads and no credentials; Sonara migration bundles exported and imported into another account and another
installation (playlist order and duplicates, favorites, ratings, history timestamps, imported counts, Flow workflows
imported turned off, preferences, ids remapped), server bundles with account mapping, lyrics, music videos and
settings; echo prevention coming back home (A to B and back to A); rollback previews and runs (rows changed since or
used elsewhere kept, values restored, imported plays removed, an interrupted rollback resumed, source files
untouched); reports without secrets or paths; incremental sync that's idempotent and marks what the source removed;
scheduled sync through ``scheduled_tasks``; the cutover checklist; and the portability routes.

The other builders' writers (playlists, favorites, ratings, history, counts, workflows) and the identity service are
merged later: these tests stand in for them with small writers that record what the bundle handed over, the way the
foundation's tests do."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from sonara.core import ordering
from sonara.core.errors import Conflict, Forbidden, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    AudioFile,
    AuditLog,
    FlowWorkflow,
    ImportedPlayStatistic,
    ListeningEvent,
    MigrationExport,
    MigrationJob,
    MigrationJournalEntry,
    MigrationSource,
    MigrationSourceMapping,
    MigrationUpload,
    MusicVideo,
    Playlist,
    PlaylistEntry,
    ScheduledTask,
    Track,
    TrackArtist,
    TrackLyrics,
    TrackVideoLink,
    User,
    UserPreferences,
    UserRating,
)
from sonara.models.playlists import Favorite
from sonara.services.migrate import (
    bundles,
    cutover,
    engine,
    exports,
    history,
    identity,
    instance,
    mappings,
    plans,
    reports,
    rollback,
    sources,
    sync,
    uploads,
)
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CategoryEstimate,
    ConnectionResult,
    Page,
    Scope,
    Support,
)
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.flow_helpers import graph, node

pytestmark = pytest.mark.integration
API = "/api/v1"
M3U = b"#EXTM3U\n#EXTINF:200,Ada - First\n/music/first.mp3\n"
LISTENED = datetime(2025, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)


# --- helpers --------------------------------------------------------------------------------------------------------


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str = "user") -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "email": f"{name}@example.org", "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def _library(api: ApiClient, db: Session, music_dir: Path) -> dict[str, Track]:
    """Three recordings by Ada: First (ISRC, MusicBrainz id, a file), Second (ISRC, no file), Third (a file)."""
    r = api.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": False})
    assert r.status_code == 201, r.text
    root_id = uuid.UUID(r.json()["id"])
    artist = Artist(name="Ada", sort_name="Ada", name_normalized="ada")
    db.add(artist)
    db.flush()
    out: dict[str, Track] = {}
    for title, isrc, mbid, with_file in (("First", "USAAA2600001", uuid.uuid4(), True),
                                         ("Second", "USAAA2600002", None, False),
                                         ("Third", None, None, True)):  # fmt: skip
        track = Track(title=title, title_normalized=title.lower(), search_text=title.lower(), isrc=isrc,
                      musicbrainz_recording_id=mbid, duration_ms=200_000)  # fmt: skip
        db.add(track)
        db.flush()
        db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
        if with_file:
            data = b"ID3" + title.encode() * 64
            (music_dir / "Ada").mkdir(exist_ok=True)
            (music_dir / "Ada" / f"{title}.mp3").write_bytes(data)
            audio = AudioFile(track_id=track.id, library_root_id=root_id, relative_path=f"Ada/{title}.mp3",
                              size_bytes=len(data), mtime=datetime.now(UTC), codec="mp3", container="mp3",
                              content_hash=hashlib.sha256(data).digest())  # fmt: skip
            db.add(audio)
            db.flush()
            track.primary_audio_file_id = audio.id
        out[title] = track
    db.flush()
    return out


def _playlist(db: Session, owner: User, name: str, slots: list[Track | tuple[str, str]]) -> Playlist:
    playlist = Playlist(owner_id=owner.id, name=name, position=ordering.key_between(None, None))
    db.add(playlist)
    db.flush()
    for slot, key in zip(slots, ordering.keys_after(None, len(slots)), strict=True):
        if isinstance(slot, Track):
            db.add(PlaylistEntry(playlist_id=playlist.id, track_id=slot.id, position=key))
        else:
            db.add(PlaylistEntry(playlist_id=playlist.id, track_id=None, position=key, title_snapshot=slot[0],
                                 artist_snapshot=slot[1]))  # fmt: skip
    db.flush()
    return playlist


def _event(
    db: Session, user: User, track: Track | None, started: datetime, *, title: str | None = None
) -> None:
    db.add(ListeningEvent(user_id=user.id, track_id=track.id if track else None, client_event_id=uuid.uuid4().hex,
                          started_at=started, played_ms=180_000, duration_ms=200_000, counted=True,
                          time_precision="second", title_snapshot=title, artist_snapshot="Old Band" if title else None))  # fmt: skip


def _prefs(db: Session, user: User, **values: Any) -> None:
    row = db.get(UserPreferences, user.id)
    if row is None:
        row = UserPreferences(user_id=user.id)
        db.add(row)
    for key, value in values.items():
        setattr(row, key, value)
    db.flush()


def _set_instance(db: Session, value: str) -> None:
    """Pretend to be another installation (the instance id is what bundles name as their origin)."""
    instance.instance_id(db)
    db.execute(text("UPDATE system_settings SET value = jsonb_build_object('instance_id', CAST(:v AS text)) "
                    "WHERE key = 'instance'"), {"v": value})  # fmt: skip
    db.commit()


def _export(db: Session, owner: User, *, fmt: str = "bundle", categories: list[str], scope: str = "personal",
            options: dict[str, Any] | None = None) -> MigrationExport:  # fmt: skip
    if fmt == "bundle":
        job = bundles.request_export(db, owner, categories=categories, scope=scope, options=options)
        export = db.scalar(select(MigrationExport).where(MigrationExport.job_id == job.id))
    else:
        export = exports.create_export(
            db, owner, scope=scope, format=fmt, categories=categories, options=options
        )
    assert export is not None and export.job_id is not None
    export_id, job_id = export.id, export.job_id
    db.commit()
    assert engine.run(job_id, worker_id="exporter") == "completed"
    db.expire_all()
    done = db.get(MigrationExport, export_id)
    assert done is not None and done.state == "ready", done.error if done else None
    return done


def _file(db: Session, owner: User, export: MigrationExport) -> Path:
    return exports.download_path(db, owner, export)


def _upload_file(db: Session, owner: User, path: Path) -> MigrationUpload:
    return uploads.receive(db, owner, path.name, io.BytesIO(path.read_bytes()))


def _approve_and_run(db: Session, job: MigrationJob, by: User, *, confirm: bool = False) -> MigrationJob:
    """Preview (unless the job already waits for approval), approve as ``by`` and run."""
    job_id = job.id
    ready = job if job.state == "ready" else _preview(db, job)
    engine.approve(db, ready, by, preview_fingerprint=ready.preview_fingerprint, confirm_destructive=confirm)
    db.commit()
    engine.run(job_id, worker_id="w2")
    db.expire_all()
    done = db.get(MigrationJob, job_id)
    assert done is not None
    return done


def _preview(db: Session, job: MigrationJob) -> MigrationJob:
    job_id = job.id
    db.commit()
    assert engine.run(job_id, worker_id="w1") == "ready"
    db.expire_all()
    ready = db.get(MigrationJob, job_id)
    assert ready is not None
    return ready


def _bundle_source(db: Session, owner: User, path: Path, *, scope: str | None = None) -> MigrationSource:
    upload = _upload_file(db, owner, path)
    assert upload.detected_kind == "zip"
    source = sources.create(db, owner, adapter="sonara_bundle", upload_ids=[upload.id], scope=scope)
    result = sources.test(db, owner, source)
    assert result.ok, result.detail
    return source


def _match(db: Session, track: rec.TrackRecord | None) -> uuid.UUID | None:
    """The stand-in identity: checksum, then MusicBrainz id, then ISRC, then the exact title."""
    if track is None:
        return None
    if track.checksum and track.checksum.startswith("sha256:"):
        found = db.scalar(select(AudioFile.track_id).where(
            AudioFile.content_hash == bytes.fromhex(track.checksum.removeprefix("sha256:"))))  # fmt: skip
        if found:
            return found
    if track.musicbrainz_recording_id:
        found = db.scalar(select(Track.id).where(Track.musicbrainz_recording_id ==
                                                 uuid.UUID(track.musicbrainz_recording_id)))  # fmt: skip
        if found:
            return found
    if track.isrc:
        found = db.scalar(select(Track.id).where(Track.isrc == track.isrc))
        if found:
            return found
    if track.title and not track.source_id.split(":", 1)[-1].startswith(("entry:", "event:", "aggregate:")):
        return db.scalar(select(Track.id).where(Track.title == track.title).limit(1))
    return None


@pytest.fixture
def standin_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """MI's ``identity.resolve`` (merged later), standing in with :func:`_match`."""

    def resolve(db: Session, source: Any, records: Any, *, source_user_id: str = "", job: Any = None,
                write_mappings: bool = True) -> list[identity.Resolution]:  # fmt: skip
        out = []
        for record in records:
            track_id = _match(db, record)
            out.append(identity.Resolution(source_key=record.source_id, state="exact" if track_id else "unmatched",
                                           track_id=track_id))  # fmt: skip
        return out

    monkeypatch.setattr(identity, "resolve", resolve)


def _estimate(pctx: engine.PreviewContext) -> CategoryEstimate:
    return pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)


@pytest.fixture
def writers(standin_identity: None) -> Iterator[dict[str, list[Any]]]:
    """Stand-in writers for the other builders' categories: they record what the bundle handed over and write rows
    (journaled, so rollbacks see them) the simple way."""
    from sonara.services.flow import portable as flow_portable

    engine.handlers()  # load the builders' modules first so they don't replace these later
    names = ("playlists", "favorites", "ratings", "history", "play_counts", "automation")
    previous = {name: engine._HANDLERS.get(name) for name in names}
    got: dict[str, list[Any]] = defaultdict(list)

    def playlists(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        for record in records:
            got["playlists"].append(record)
            assert sctx.user_id is not None
            playlist = Playlist(
                owner_id=sctx.user_id, name=record.name, position=ordering.key_between(None, None)
            )
            sctx.db.add(playlist)
            sctx.db.flush()
            keys = ordering.keys_after(None, len(record.items)) if record.items else []
            for item, key in zip(record.items, keys, strict=True):
                track_id = _match(sctx.db, item.track)
                sctx.db.add(PlaylistEntry(playlist_id=playlist.id, track_id=track_id, position=key,
                                          title_snapshot=None if track_id else item.track.title))  # fmt: skip
            sctx.db.flush()
            mapping = mappings.upsert(sctx.db, sctx.source.id, "playlist", record.source_id,
                                      source_user_id=sctx.scope.source_user_id, dest_id=playlist.id, state="exact",
                                      method="manual", job_id=sctx.job.id)  # fmt: skip
            sctx.journal("created", "playlists", playlist.id, mapping_id=mapping.id)
            result.imported += 1
        return result

    def favorites(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        for record in records:
            got["favorites"].append(record)
            track_id = _match(sctx.db, record.track)
            if track_id is None or sctx.db.get(Favorite, (sctx.user_id, "track", track_id)) is not None:
                result.skipped += 1
                continue
            sctx.db.add(Favorite(user_id=sctx.user_id, entity_type="track", entity_id=track_id))
            sctx.db.flush()
            sctx.journal("created", "favorites", f"{sctx.user_id}:track:{track_id}")
            result.imported += 1
        return result

    def ratings(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        for record in records:
            got["ratings"].append(record)
            track_id = _match(sctx.db, record.track)
            if track_id is None:
                result.skipped += 1
                continue
            sctx.db.add(UserRating(user_id=sctx.user_id, track_id=track_id,
                                   rating=round(record.value / record.scale_max * 5)))  # fmt: skip
            sctx.db.flush()
            sctx.journal("created", "user_ratings", f"{sctx.user_id}:{track_id}")
            result.imported += 1
        return result

    def listens(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        for record in records:
            got["history"].append(record)
            track_id = _match(sctx.db, record.track)
            sctx.db.add(ListeningEvent(
                user_id=sctx.user_id, track_id=track_id,
                client_event_id=history.client_event_id(sctx.source.id, record.source_event_id),
                started_at=record.started_at, played_ms=record.played_ms or 0, duration_ms=record.duration_ms,
                counted=bool(record.counted), origin="migration", migration_source_id=sctx.source.id,
                migration_job_id=sctx.job.id, time_precision=record.time_precision,
                title_snapshot=None if track_id else record.track.title))  # fmt: skip
            result.imported += 1
        sctx.db.flush()
        return result

    def counts(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        for record in records:
            got["play_counts"].append(record)
            assert sctx.user_id is not None
            sctx.db.add(ImportedPlayStatistic(user_id=sctx.user_id, source_id=sctx.source.id,
                                              source_key=record.source_key, track_id=_match(sctx.db, record.track),
                                              play_count=record.play_count, skip_count=record.skip_count,
                                              as_of=record.as_of, job_id=sctx.job.id))  # fmt: skip
            result.imported += 1
        sctx.db.flush()
        return result

    def automation(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        owner = sctx.db.get(User, sctx.job.owner_id)
        assert owner is not None
        for record in records:
            got["automation"].append(record)
            assert isinstance(record, bundles.WorkflowRecord)
            workflow, _ = flow_portable.import_file(sctx.db, owner, record.portable, name=record.name)
            sctx.journal("created", "flow_workflows", workflow.id)
            result.imported += 1
        return result

    for name, apply in (("playlists", playlists), ("favorites", favorites), ("ratings", ratings),
                        ("history", listens), ("play_counts", counts), ("automation", automation)):  # fmt: skip
        engine.register_category(name, estimate=_estimate, apply=apply)
    try:
        yield got
    finally:
        for name, handler in previous.items():
            if handler is not None:
                engine._HANDLERS[name] = handler
            else:
                engine.unregister_category(name)


def _members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


# --- exports --------------------------------------------------------------------------------------------------------


def test_exports_in_each_format_with_expiring_downloads(
    client: TestClient, app: Any, db: Session, music_dir: Path
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    listener_api = _as(app, "listener")
    admin = _user(db)
    tracks = _library(admin_api, db, music_dir)
    first, second, third = tracks["First"], tracks["Second"], tracks["Third"]
    tricky = Track(title='=HYPERLINK("http://evil.example")', title_normalized="tricky", search_text="tricky")
    db.add(tricky)
    db.flush()
    _playlist(db, admin, "Road trip", [first, second, first, ("Gone Song", "Old Band")])
    _playlist(db, admin, "Night: drive/2", [third])
    db.add_all([Favorite(user_id=admin.id, entity_type="track", entity_id=second.id),
                Favorite(user_id=admin.id, entity_type="track", entity_id=tricky.id),
                UserRating(user_id=admin.id, track_id=first.id, rating=4)])  # fmt: skip
    _event(db, admin, first, LISTENED)
    _prefs(db, admin, theme="light", preferences={"home": "compact", "api_token": "tok-SECRET-1",
                                                  "feed": "https://bob:hunter2@x.example/"})  # fmt: skip
    db.commit()

    # M3U8: a ZIP of two playlists; every slot is either a location or a "# Missing:" line, in order
    r = admin_api.post(f"{API}/migration/exports", json={"format": "m3u8", "categories": ["playlists"]})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["state"] == "queued" and body["downloadable"] is False and "stored_path" not in body
    assert admin_api.get(f"{API}/migration/exports/{body['id']}/download").status_code == 409  # not ready yet
    db.expire_all()
    job_id = uuid.UUID(body["job_id"])
    assert engine.run(job_id, worker_id="x") == "completed"
    ready = admin_api.get(f"{API}/migration/exports/{body['id']}").json()
    assert ready["state"] == "ready" and ready["downloadable"] and ready["counts"] == {
        "playlists": 2, "entries": 3, "missing": 2}  # fmt: skip
    assert ready["filename"].endswith(".zip") and len(ready["sha256"]) == 64
    download = admin_api.get(f"{API}/migration/exports/{body['id']}/download")
    assert download.status_code == 200 and hashlib.sha256(download.content).hexdigest() == ready["sha256"]
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        names = sorted(archive.namelist())
        assert names == ["Night_ drive_2.m3u8", "Road trip.m3u8"]
        road = archive.read("Road trip.m3u8").decode()
    assert road.splitlines() == ["#EXTM3U", "#PLAYLIST:Road trip", "#EXTINF:200,Ada - First", "Ada/First.mp3",
                                 "# Missing: Ada - Second (no audio file)", "#EXTINF:200,Ada - First",
                                 "Ada/First.mp3", "# Missing: Old Band - Gone Song (not in this library)"]  # fmt: skip
    assert str(music_dir) not in road  # relative paths unless asked otherwise
    # someone else can't see or download it; listing is per person
    assert listener_api.get(f"{API}/migration/exports/{body['id']}/download").status_code == 404
    assert listener_api.get(f"{API}/migration/exports").json()["items"] == []
    assert listener_api.get(f"{API}/migration/exports", params={"everyone": True}).status_code == 403

    # mapped paths under the prefix another app sees the library at; absolute paths are for administrators
    mapped = _export(db, admin, fmt="m3u8", categories=["playlists"],
                     options={"paths": "mapped", "path_prefix": "D:\\Music"})  # fmt: skip
    with zipfile.ZipFile(_file(db, admin, mapped)) as archive:
        assert "D:\\Music\\Ada\\First.mp3" in archive.read("Road trip.m3u8").decode()
    assert "path_prefix" not in exports.out(mapped)["options"]
    listener = _user(db, "listener")
    r = listener_api.post(f"{API}/migration/exports", json={"format": "m3u8", "categories": ["playlists"],
                                                            "options": {"paths": "absolute"}})  # fmt: skip
    assert r.status_code == 422, r.text
    absolute = _export(db, admin, fmt="m3u8", categories=["playlists"], options={"paths": "absolute"})
    with zipfile.ZipFile(_file(db, admin, absolute)) as archive:
        assert str(music_dir).replace("\\", "/") + "/Ada/First.mp3" in archive.read("Road trip.m3u8").decode()

    # XSPF: identifiers for every recording that has them, a location only where there's a file
    xspf = _export(db, admin, fmt="xspf", categories=["playlists"])
    with zipfile.ZipFile(_file(db, admin, xspf)) as archive:
        document = archive.read("Road trip.xspf").decode()
    assert document.count("<track>") == 4 and document.count("<location>") == 2
    assert "<identifier>urn:isrc:USAAA2600002</identifier>" in document
    assert (
        f"<identifier>https://musicbrainz.org/recording/{first.musicbrainz_recording_id}</identifier>"
        in document
    )
    assert "<title>Gone Song</title>" in document and "<creator>Old Band</creator>" in document

    # CSV: one file per category in a ZIP; spreadsheet formulas are neutralized
    sheet = _export(db, admin, fmt="csv", categories=["favorites", "ratings", "history"])
    with zipfile.ZipFile(_file(db, admin, sheet)) as archive:
        favorites = list(csv.DictReader(io.StringIO(archive.read("favorites.csv").decode())))
        ratings = list(csv.DictReader(io.StringIO(archive.read("ratings.csv").decode())))
        plays = list(csv.DictReader(io.StringIO(archive.read("history.csv").decode())))
    assert {f["title"] for f in favorites} == {"Second", '\'=HYPERLINK("http://evil.example")'}
    assert ratings[0]["stars"] == "4" and ratings[0]["isrc"] == "USAAA2600001"
    assert datetime.fromisoformat(plays[0]["started_at"]) == LISTENED and plays[0]["origin"] == "sonara"
    single = _export(db, admin, fmt="csv", categories=["ratings"])
    assert single.filename is not None and single.filename.endswith(".csv")

    # JSON: everything personal in one streamed document, without secrets or password hashes
    everything = _export(db, admin, fmt="json", categories=list(exports.SCOPE_CATEGORIES["personal"]))
    raw = _file(db, admin, everything).read_text(encoding="utf-8")
    document = json.loads(raw)
    assert document["format"] == "sonara-export" and document["scope"] == "personal"
    assert document["instance_id"] == instance.instance_id(db)
    assert [i["track"]["title"] for i in document["categories"]["playlists"][0]["items"]] == [
        "First", "Second", "First", "Gone Song"]  # fmt: skip
    assert document["categories"]["preferences"][0]["values"]["preferences"] == {"home": "compact"}
    for secret in ("tok-SECRET-1", "hunter2", admin.password_hash, str(music_dir)):
        assert secret not in raw
    assert all(i["track"]["path"] is None for i in document["categories"]["playlists"][0]["items"])

    # what a scope and a format can hold; server exports are for administrators
    with pytest.raises(ValidationFailed):
        exports.create_export(db, admin, scope="personal", format="m3u8", categories=["favorites"])
    with pytest.raises(Forbidden):
        exports.create_export(db, listener, scope="server", format="json", categories=["library"])
    library = _export(db, admin, fmt="csv", categories=["library"], scope="server")
    rows = list(csv.DictReader(io.StringIO(_file(db, admin, library).read_text(encoding="utf-8"))))
    by_title = {row["title"]: row for row in rows}
    assert by_title["First"]["relative_path"] == "Ada/First.mp3" and by_title["Second"]["relative_path"] == ""
    assert by_title["First"]["checksum"].startswith("sha256:")

    # deleting removes the file now; expired downloads are cleaned up
    folder = exports.exports_dir() / str(sheet.id)
    assert folder.is_dir()
    assert admin_api.delete(f"{API}/migration/exports/{sheet.id}").status_code == 204
    assert not folder.exists() and admin_api.get(f"{API}/migration/exports/{sheet.id}").status_code == 404
    db.expire_all()
    db.execute(update(MigrationExport).where(MigrationExport.id == xspf.id)
               .values(expires_at=utcnow() - timedelta(minutes=1)))  # fmt: skip
    assert exports.expire_due(db) == 1
    db.commit()
    assert db.get(MigrationExport, xspf.id).state == "expired"  # type: ignore[union-attr]
    assert not (exports.exports_dir() / str(xspf.id)).exists()
    assert admin_api.get(f"{API}/migration/exports/{xspf.id}/download").status_code == 404
    assert db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.action == "migration.export_requested")) >= 7  # fmt: skip


def test_too_many_exports_at_once_and_a_cancelled_export(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    made = [exports.create_export(db, admin, scope="personal", format="json", categories=["favorites"])
            for _ in range(exports.MAX_ACTIVE)]  # fmt: skip
    with pytest.raises(Conflict) as caught:
        exports.create_export(db, admin, scope="personal", format="json", categories=["favorites"])
    assert caught.value.details["reason"] == "too_many_exports"
    # deleting a queued export cancels its job; the runner then leaves it alone
    exports.delete(db, admin, made[0])
    job = db.get(MigrationJob, made[0].job_id)
    assert job is not None and job.state in ("cancelling", "cancelled")
    db.commit()


# --- bundles --------------------------------------------------------------------------------------------------------


def test_a_personal_bundle_moves_into_another_account_on_another_server(
    client: TestClient, app: Any, db: Session, music_dir: Path, writers: dict[str, list[Any]]
) -> None:
    from sonara.services.flow import service as flow_service

    admin_api = complete_setup(client)
    _person(admin_api, "listener", "admin")  # importing workflows needs migration.manage
    admin = _user(db)
    tracks = _library(admin_api, db, music_dir)
    first, second, third = tracks["First"], tracks["Second"], tracks["Third"]
    road = _playlist(db, admin, "Road trip", [first, second, first, ("Gone Song", "Old Band")])
    db.add_all([Favorite(user_id=admin.id, entity_type="track", entity_id=second.id),
                UserRating(user_id=admin.id, track_id=first.id, rating=4)])  # fmt: skip
    _event(db, admin, first, LISTENED)
    _event(db, admin, third, LISTENED + timedelta(days=1, microseconds=7))
    _event(db, admin, None, LISTENED + timedelta(days=2), title="Gone Song")
    lastfm = sources.create(db, admin, adapter="files", upload_ids=[uploads.receive(db, admin, "a.m3u",
                                                                                     io.BytesIO(M3U)).id])  # fmt: skip
    statistic = ImportedPlayStatistic(user_id=admin.id, source_id=lastfm.id, source_key="lastfm:third",
                                      track_id=third.id, play_count=12, skip_count=1, as_of=LISTENED)  # fmt: skip
    db.add(statistic)
    db.flush()
    statistic_id = statistic.id
    workflow_graph = graph([node("start", "trigger.manual"), node("folder", "action.playlist.create_folder",
                                                                  name="Automatic")], [("start", "folder")])  # fmt: skip
    nightly = flow_service.create(db, admin, name="Nightly mix", description=None, scope="personal",
                                  graph=workflow_graph, options={})  # fmt: skip
    nightly.enabled = True
    _prefs(db, admin, theme="light", accent_color="#112233", timezone="Europe/Berlin",
           preferences={"home.layout": "compact", "api_token": "tok-SECRET-1"})  # fmt: skip
    db.commit()
    origin = instance.instance_id(db)
    categories = ["playlists", "favorites", "ratings", "history", "play_counts", "automation", "preferences"]

    export = _export(db, admin, categories=categories)
    path = _file(db, admin, export)
    assert path.name.endswith(bundles.SUFFIX)
    manifest = bundles.read_manifest(path)
    assert (manifest.scope, manifest.instance_id, manifest.exported_by) == ("personal", origin, str(admin.id))
    assert manifest.counts == {"playlists": 1, "favorites": 1, "ratings": 1, "history": 3, "play_counts": 1,
                               "automation": 1, "preferences": 1}  # fmt: skip
    assert manifest.member_info["data/playlists.jsonl"]["origins"] == [origin]
    raw = b"".join(_members(path).values())
    assert (
        b"tok-SECRET-1" not in raw and admin.password_hash.encode() not in raw and b"users.jsonl" not in raw
    )

    # another server: a different installation; the bundle goes into the listener's account there
    _set_instance(db, str(uuid.uuid4()))
    listener = _user(db, "listener")
    # importing workflows needs an administrator and a server-scope source; with no account mapped, a personal
    # bundle's data goes into the account of whoever imports it
    source = _bundle_source(db, listener, path, scope="server")
    assert source.installation_id == origin and source.detected_version
    plan = plans.create(
        db, listener, source_id=source.id, categories={c: {"enabled": True} for c in categories}
    )
    job = _preview(db, engine.create_job(db, plan, listener))
    assert {c: job.preview["categories"][c]["records"] for c in categories} == manifest.counts
    assert not job.preview["destructive"]
    job = _approve_and_run(db, job, listener)
    assert job.state == "completed", (
        job.report.get("failures"),
        job.report.get("categories"),
        job.report.get("reviews"),
    )

    # playlists keep their order and duplicates (a slot without a recording keeps its snapshot)
    mine = db.scalar(select(Playlist).where(Playlist.owner_id == listener.id, Playlist.name == "Road trip"))
    assert mine is not None and mine.id != road.id
    slots = list(db.execute(select(PlaylistEntry.track_id, PlaylistEntry.title_snapshot)
                            .where(PlaylistEntry.playlist_id == mine.id).order_by(PlaylistEntry.position)))  # fmt: skip
    assert [tuple(s) for s in slots] == [
        (first.id, None),
        (second.id, None),
        (first.id, None),
        (None, "Gone Song"),
    ]
    # ids are remapped: the source id names the origin, the destination is new
    mapping = db.scalar(select(MigrationSourceMapping).where(MigrationSourceMapping.source_id == source.id,
                                                             MigrationSourceMapping.entity_type == "playlist"))  # fmt: skip
    assert (
        mapping is not None
        and mapping.source_entity_id == f"{origin}:{road.id}"
        and mapping.dest_id == mine.id
    )
    assert db.get(Favorite, (listener.id, "track", second.id)) is not None
    assert db.get(UserRating, (listener.id, first.id)).rating == 4  # type: ignore[union-attr]
    # history keeps its timestamps to the microsecond
    plays = list(db.scalars(select(ListeningEvent).where(ListeningEvent.user_id == listener.id)
                            .order_by(ListeningEvent.started_at)))  # fmt: skip
    assert [p.started_at for p in plays] == [LISTENED, LISTENED + timedelta(days=1, microseconds=7),
                                             LISTENED + timedelta(days=2)]  # fmt: skip
    assert [p.track_id for p in plays] == [first.id, third.id, None] and plays[
        2
    ].title_snapshot == "Gone Song"
    assert all(r.source_event_id.startswith(f"{origin}:") for r in writers["history"])
    # imported counts travel as counts (Sonara's own statistics come from the plays and aren't counted twice)
    counted = db.scalar(select(ImportedPlayStatistic).where(ImportedPlayStatistic.user_id == listener.id))
    assert counted is not None and (counted.play_count, counted.track_id) == (12, third.id)
    assert counted.source_key == f"{origin}:{statistic_id}"  # named by the installation it was counted on
    # workflows arrive turned off
    workflow = db.scalar(select(FlowWorkflow).where(FlowWorkflow.owner_id == listener.id))
    assert workflow is not None and workflow.name == "Nightly mix" and workflow.enabled is False
    # preferences: supported ones applied, secrets never travelled
    prefs = db.get(UserPreferences, listener.id)
    assert prefs is not None and (prefs.theme, prefs.accent_color, prefs.timezone) == ("light", "#112233",
                                                                                       "Europe/Berlin")  # fmt: skip
    assert prefs.preferences == {"home.layout": "compact"}
    assert job.report["outcome"] == "completed" and job.report["journal"]["user_preferences"] == {
        "updated": 1
    }


def test_echoes_are_skipped_coming_back_home(
    client: TestClient, db: Session, music_dir: Path, writers: dict[str, list[Any]]
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    admin, listener = _user(db), _user(db, "listener")
    tracks = _library(admin_api, db, music_dir)
    road = _playlist(db, admin, "Road trip", [tracks["First"]])
    db.add_all([Favorite(user_id=admin.id, entity_type="track", entity_id=tracks["Second"].id),
                UserRating(user_id=admin.id, track_id=tracks["First"].id, rating=5)])  # fmt: skip
    db.commit()
    home = instance.instance_id(db)
    path = _file(db, admin, _export(db, admin, categories=["playlists", "favorites", "ratings"]))
    categories = {c: {"enabled": True} for c in ("playlists", "favorites", "ratings")}

    # the bundle comes back to this server and its rows are still here: nothing is imported twice
    source = _bundle_source(db, admin, path)
    job = _preview(db, engine.create_job(db, plans.create(db, admin, source_id=source.id, categories=categories),
                                         admin))  # fmt: skip
    assert job.preview["categories"]["playlists"]["duplicates"] == 1
    assert any("started on this server" in (w.get("text") or "") for w in job.preview["warnings"])
    job = _approve_and_run(db, job, admin)
    assert writers["playlists"] == [] and writers["favorites"] == [] and writers["ratings"] == []
    assert db.scalar(select(func.count()).select_from(Playlist).where(Playlist.owner_id == admin.id)) == 1

    # A to B and back to A: the copy on B keeps A's ids, so A recognizes its own rows
    _set_instance(db, "b0000000-0000-4000-8000-00000000000b")
    on_b = _bundle_source(db, listener, path)
    _approve_and_run(db, engine.create_job(db, plans.create(db, listener, source_id=on_b.id,
                                                            categories={"playlists": {"enabled": True}}), listener),
                     listener)  # fmt: skip
    assert [r.name for r in writers["playlists"]] == ["Road trip"]
    copy = db.scalar(select(Playlist).where(Playlist.owner_id == listener.id))
    assert copy is not None
    back = _file(db, listener, _export(db, listener, categories=["playlists"]))
    manifest = bundles.read_manifest(back)
    assert manifest.instance_id != home and manifest.member_info["data/playlists.jsonl"]["origins"] == [home]
    lines = [json.loads(line) for line in _members(back)["data/playlists.jsonl"].splitlines()]
    assert lines[0]["source_id"] == f"{home}:{road.id}"

    _set_instance(db, home)
    writers["playlists"].clear()
    returned = _bundle_source(db, admin, back)
    job = _preview(db, engine.create_job(db, plans.create(db, admin, source_id=returned.id,
                                                          categories={"playlists": {"enabled": True}}), admin))  # fmt: skip
    assert job.preview["categories"]["playlists"]["duplicates"] == 1
    _approve_and_run(db, job, admin)
    assert writers["playlists"] == []
    # the copy on "B" (here the listener's) is a different row: once A's original is gone it imports again
    db.execute(PlaylistEntry.__table__.delete().where(PlaylistEntry.playlist_id == road.id))
    db.delete(db.get(Playlist, road.id))
    db.commit()
    again = _bundle_source(db, admin, back)
    _approve_and_run(db, engine.create_job(db, plans.create(db, admin, source_id=again.id,
                                                            categories={"playlists": {"enabled": True}}), admin),
                     admin)  # fmt: skip
    assert [r.name for r in writers["playlists"]] == ["Road trip"]


def test_a_server_bundle_maps_accounts_and_carries_lyrics_videos_and_settings(
    client: TestClient, db: Session, music_dir: Path, writers: dict[str, list[Any]]
) -> None:
    from sonara.services import settings as settings_service

    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    _person(admin_api, "newcomer")
    admin, listener, newcomer = _user(db), _user(db, "listener"), _user(db, "newcomer")
    tracks = _library(admin_api, db, music_dir)
    first = tracks["First"]
    _playlist(db, listener, "Mine", [first, tracks["Third"]])
    db.add(TrackLyrics(track_id=first.id, status="found", source="user", synced_lrc="[00:01.00] Hello",
                       plain_text="Hello", language="en"))  # fmt: skip
    db.add(
        TrackLyrics(
            track_id=tracks["Third"].id, status="found", source="embedded", plain_text="From the tags"
        )
    )
    video = MusicVideo(title="First (Official Video)", kind="official", source_kind="youtube",
                       source_ref="dQw4w9WgXcQ", official=True)  # fmt: skip
    db.add(video)
    db.flush()
    db.add(TrackVideoLink(track_id=first.id, video_id=video.id, status="confirmed", is_default=True))
    lyrics_settings = settings_service.get_group(db, "lyrics", settings_service.LyricsSettings)
    settings_service.put_group(
        db, "lyrics", lyrics_settings.model_copy(update={"prefetch": False}), actor=admin
    )
    db.commit()

    export = _export(db, admin, scope="server", categories=["playlists", "lyrics", "music_videos", "settings"],
                     options={"users": [str(listener.id)]})  # fmt: skip
    path = _file(db, admin, export)
    members = _members(path)
    manifest = bundles.read_manifest(path)
    assert manifest.scope == "server" and manifest.users() == [str(listener.id)]
    assert f"data/playlists/{listener.id}.jsonl" in members and bundles.USERS in members
    people = [json.loads(line) for line in members[bundles.USERS].splitlines()]
    assert [p["name"] for p in people] == ["listener"] and people[0]["email"] == "listener@example.org"
    assert b"password" not in members[bundles.USERS] and listener.password_hash.encode() not in b"".join(
        members.values())  # fmt: skip
    lyric_lines = [json.loads(line) for line in members["data/lyrics.jsonl"].splitlines()]
    assert [line["source"] for line in lyric_lines] == [
        "user"
    ]  # embedded lyrics come from the files, not bundles
    settings_lines = {json.loads(line)["group"] for line in members["data/settings.jsonl"].splitlines()}
    assert "lyrics" in settings_lines and "migration" not in settings_lines and "oidc" not in settings_lines

    # "the other server": a new installation where the lyrics are missing and the settings differ
    _set_instance(db, str(uuid.uuid4()))
    db.delete(db.get(TrackLyrics, first.id))
    lyrics_now = settings_service.get_group(db, "lyrics", settings_service.LyricsSettings)
    settings_service.put_group(db, "lyrics", lyrics_now.model_copy(update={"prefetch": True}), actor=admin)
    db.commit()
    source = _bundle_source(db, admin, path, scope="server")
    assert source.scope == "server"
    capabilities = sources.capabilities(db, admin, source)
    assert (
        capabilities.categories["users"].level == "full"
        and capabilities.categories["media"].level == "unsupported"
    )
    plan = plans.create(db, admin, source_id=source.id, categories={c: {"enabled": True} for c in
                                                                    ("playlists", "lyrics", "music_videos", "settings")})  # fmt: skip
    plans.set_user_mapping(
        db, admin, plan, source_user_id=str(listener.id), action="existing", user_id=newcomer.id
    )
    job = _preview(db, engine.create_job(db, plan, admin))
    assert job.preview["destructive"]  # replacing server settings needs an administrator's confirmation
    with pytest.raises(ValidationFailed):
        engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint)
    db.rollback()
    job = _approve_and_run(db, db.get(MigrationJob, job.id), admin, confirm=True)  # type: ignore[arg-type]
    assert job.state == "completed", (job.error, job.report.get("errors"), job.report.get("failures"))

    assert [r.name for r in writers["playlists"]] == ["Mine"]
    assert db.scalar(select(Playlist.name).where(Playlist.owner_id == newcomer.id)) == "Mine"
    restored = db.get(TrackLyrics, first.id)
    assert restored is not None and (restored.status, restored.source, restored.synced_lrc) == (
        "found", "user", "[00:01.00] Hello")  # fmt: skip
    db.refresh(first)
    assert first.lyrics_status == "synced"
    assert db.scalar(select(func.count()).select_from(MusicVideo)) == 1  # found again by service and id
    assert settings_service.get_group(db, "lyrics", settings_service.LyricsSettings).prefetch is False

    # the rollback preview writes nothing; the rollback restores the settings and removes what was created
    preview = rollback.rollback_preview(db, job, admin)
    assert preview["rollbackable"] and preview["restored"] >= 1 and preview["removed"] >= 2
    assert db.get(TrackLyrics, first.id) is not None
    rolling = rollback.request_rollback(db, job, admin)
    rolling_id = rolling.id
    db.commit()
    assert engine.run(rolling_id, worker_id="r1") == "rolled_back"
    db.expire_all()
    assert settings_service.get_group(db, "lyrics", settings_service.LyricsSettings).prefetch is True
    assert db.get(TrackLyrics, first.id) is None
    assert db.scalar(select(Playlist.id).where(Playlist.owner_id == newcomer.id)) is None
    assert db.get(TrackLyrics, tracks["Third"].id) is not None  # never imported, never touched
    original = db.get(MigrationJob, job.id)
    assert original is not None and original.state == "rolled_back"
    assert original.report["rollback"]["complete"] is True


# --- rollback -------------------------------------------------------------------------------------------------------


@pytest.fixture
def journaled_playlists() -> Iterator[None]:
    """A stand-in ``playlists`` writer for rollback tests: creates one playlist per file, except ``mine.m3u``, which
    changes the description of the person's existing playlist "Mine" (journaling its ``before`` value)."""
    engine.handlers()
    previous = engine._HANDLERS.get("playlists")

    def apply(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        for record in records:
            assert sctx.user_id is not None
            if record.name == "mine":
                row = sctx.db.scalar(
                    select(Playlist).where(Playlist.owner_id == sctx.user_id, Playlist.name == "Mine")
                )
                assert row is not None
                sctx.journal(
                    "updated", "playlists", row.id, before={"columns": {"description": row.description}}
                )
                row.description = "Imported description"
            else:
                row = Playlist(
                    owner_id=sctx.user_id, name=record.name, position=ordering.key_between(None, None)
                )
                sctx.db.add(row)
                sctx.db.flush()
                sctx.journal("created", "playlists", row.id)
            sctx.db.flush()
            mappings.upsert(sctx.db, sctx.source.id, "playlist", record.source_id, dest_id=row.id, state="exact",
                            method="manual", job_id=sctx.job.id)  # fmt: skip
            result.imported += 1
        return result

    engine.register_category("playlists", estimate=_estimate, apply=apply, batch_size=1)
    try:
        yield
    finally:
        if previous is not None:
            engine._HANDLERS["playlists"] = previous
        else:
            engine.unregister_category("playlists")


def _named_m3u(name: str) -> bytes:
    return f"#EXTM3U\n#PLAYLIST:{name}\n#EXTINF:200,Ada - First\n/music/first.mp3\n".encode()


def _files_import(db: Session, owner: User, names: list[str]) -> MigrationJob:
    rows = [uploads.receive(db, owner, f"{name}.m3u", io.BytesIO(_named_m3u(name))) for name in names]
    source = sources.create(db, owner, adapter="files", upload_ids=[u.id for u in rows])
    plan = plans.create(db, owner, source_id=source.id, categories={"playlists": {"enabled": True}})
    return _approve_and_run(db, engine.create_job(db, plan, owner), owner)


def test_rollback_keeps_what_changed_or_is_used_and_resumes_after_an_interruption(
    client: TestClient, app: Any, db: Session, journaled_playlists: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    _person(admin_api, "other")
    listener_api, other_api = _as(app, "listener"), _as(app, "other")
    listener, other = _user(db, "listener"), _user(db, "other")
    mine = Playlist(owner_id=listener.id, name="Mine", description="My own words", position="a0")
    db.add(mine)
    db.commit()
    mine_id = mine.id
    job = _files_import(db, listener, ["gone", "edited", "liked", "mine"])
    assert job.state == "completed", job.error
    job_id = job.id
    created = {p.name: p.id for p in db.scalars(select(Playlist).where(Playlist.owner_id == listener.id))}
    assert set(created) == {"Mine", "gone", "edited", "liked"}
    # what the import wrote: imported plays and counts arrive with the job's id (MH's writers set it)
    db.add(ListeningEvent(user_id=listener.id, client_event_id="mig:x", started_at=LISTENED, played_ms=1,
                          origin="migration", migration_source_id=job.source_id, migration_job_id=job.id))  # fmt: skip
    db.add(ImportedPlayStatistic(user_id=listener.id, source_id=job.source_id, source_key="k", play_count=3,
                                 job_id=job.id, created_at=utcnow()))  # fmt: skip
    # after the import: someone edits one playlist, someone else likes another
    later = utcnow() + timedelta(minutes=5)
    db.execute(
        update(Playlist)
        .where(Playlist.id == created["edited"])
        .values(name="edited by hand", updated_at=later)
    )
    db.add(Favorite(user_id=other.id, entity_type="playlist", entity_id=created["liked"]))
    db.commit()
    upload_paths = [uploads.path_of(u) for u in db.scalars(select(MigrationUpload))]
    assert all(p.is_file() for p in upload_paths)

    # another person can't roll it back; the preview writes nothing
    assert other_api.post(f"{API}/migration/jobs/{job_id}/rollback-preview").status_code == 404
    r = listener_api.post(f"{API}/migration/jobs/{job_id}/rollback-preview")
    assert r.status_code == 200, r.text
    preview = r.json()
    assert preview["rollbackable"] and preview["complete"] and preview["entries"] == 4
    assert (preview["removed"], preview["restored"], preview["kept_modified"], preview["kept_referenced"]) == (
        1, 1, 1, 1)  # fmt: skip
    assert (
        preview["events"]["count"] == 1 and preview["events"]["removable"] is False
    )  # MH's removal not built yet
    assert preview["aggregates"] == 1
    assert "Source files and the source itself are never touched." in preview["notes"]
    db.expire_all()
    assert db.get(Playlist, created["gone"]) is not None
    assert db.scalar(select(func.count()).select_from(MigrationJournalEntry).where(
        MigrationJournalEntry.revert_state.isnot(None))) == 0  # fmt: skip

    # MH's history.remove_job_events (merged later), standing in
    def remove_job_events(db_: Session, original: MigrationJob) -> int:
        result = db_.execute(
            ListeningEvent.__table__.delete().where(ListeningEvent.migration_job_id == original.id)
        )
        return int(result.rowcount or 0)

    monkeypatch.setattr(history, "remove_job_events", remove_job_events)
    # interrupted after the first page of one entry
    monkeypatch.setattr(rollback, "PAGE", 1)
    real_keep_going = engine.keep_going
    calls = {"n": 0}

    def keep_going_once(db_: Session, job_: MigrationJob) -> bool:
        calls["n"] += 1
        return False if calls["n"] == 1 else real_keep_going(db_, job_)

    monkeypatch.setattr(engine, "keep_going", keep_going_once)
    r = listener_api.post(f"{API}/migration/jobs/{job_id}/rollback")
    assert r.status_code == 202, r.text
    rolling_id = uuid.UUID(r.json()["id"])
    # a second rollback of the same migration isn't queued twice
    assert listener_api.post(f"{API}/migration/jobs/{job_id}/rollback").status_code == 409
    db.expire_all()
    assert engine.run(rolling_id, worker_id="r1") == "paused"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(MigrationJournalEntry).where(
        MigrationJournalEntry.job_id == job_id, MigrationJournalEntry.revert_state.isnot(None))) == 1  # fmt: skip
    rolling = db.get(MigrationJob, rolling_id)
    assert rolling is not None
    engine.resume(db, rolling, listener)
    db.commit()
    assert engine.run(rolling_id, worker_id="r2") == "rolled_back"
    db.expire_all()

    assert db.get(Playlist, created["gone"]) is None
    assert db.get(Playlist, created["edited"]) is not None  # changed since: kept
    assert db.get(Playlist, created["liked"]) is not None  # someone else uses it: kept
    assert db.get(Playlist, mine_id).description == "My own words"  # type: ignore[union-attr]
    assert (
        db.scalar(
            select(func.count()).select_from(ListeningEvent).where(ListeningEvent.user_id == listener.id)
        )
        == 0
    )
    assert db.scalar(select(func.count()).select_from(ImportedPlayStatistic)) == 0
    assert all(p.is_file() for p in upload_paths)  # source files untouched
    rolled = db.get(MigrationJob, rolling_id)
    assert rolled is not None and rolled.state == "rolled_back"
    assert (rolled.counters["removed"], rolled.counters["restored"], rolled.counters["kept_modified"],
            rolled.counters["kept_referenced"], rolled.counters["events_removed"],
            rolled.counters["aggregates_removed"]) == (1, 1, 1, 1, 1, 1)  # fmt: skip
    original = db.get(MigrationJob, job_id)
    assert (
        original is not None and original.state == "completed"
    )  # some rows were kept: not fully rolled back
    assert (
        original.report["rollback"]["complete"] is False and original.report["rollback"]["kept_modified"] == 1
    )
    # the mapping of what was removed is forgotten (a later run imports it again)
    gone = db.scalar(select(MigrationSourceMapping).where(MigrationSourceMapping.dest_id == created["gone"]))
    assert gone is None
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "migration.rollback"))
    assert audit is not None and audit.details["complete"] is False
    # nothing is left to roll back for the rows already handled
    again = listener_api.post(f"{API}/migration/jobs/{job_id}/rollback-preview").json()
    assert again["entries"] == 0 and again["blocked"] == "nothing_left"


def test_only_the_owner_or_an_administrator_rolls_back(
    client: TestClient, db: Session, journaled_playlists: None
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    _person(admin_api, "other")
    listener, other, admin = _user(db, "listener"), _user(db, "other"), _user(db)
    job = _files_import(db, listener, ["one"])
    with pytest.raises(Forbidden):
        rollback.rollback_preview(db, job, other)
    assert rollback.rollback_preview(db, job, admin)["rollbackable"]
    export_job = bundles.request_export(db, listener, categories=["playlists"])
    with pytest.raises(Conflict) as caught:
        rollback.rollback_preview(db, export_job, listener)
    assert caught.value.details["reason"] == "not_rollbackable"
    db.rollback()


# --- reports --------------------------------------------------------------------------------------------------------


def test_reports_never_carry_secrets_or_paths(
    client: TestClient, app: Any, db: Session, journaled_playlists: None
) -> None:
    from sonara.models import MigrationJobStage

    admin_api = complete_setup(client)
    admin = _user(db)
    job = _files_import(db, admin, ["one", "two"])
    secrets = ("hunter2", "tok-SECRET-9", "/home/bob/Music", "C:\\Users\\bob", "\\\\nas\\share")
    stage = db.scalar(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id,
                                                      MigrationJobStage.stage == "apply"))  # fmt: skip
    assert stage is not None
    stage.error = "GET https://bob:hunter2@music.example.org/rest?token=tok-SECRET-9 failed"
    stage.failures = [{"key": "x", "reason": "can't read /home/bob/Music/a.flac or C:\\Users\\bob\\b.flac "
                                             "or \\\\nas\\share\\c.flac"}]  # fmt: skip
    job.error = "password=hunter2 at /home/bob/Music"
    job.preview = {**job.preview, "warnings": [{"text": "token=tok-SECRET-9 in https://bob:hunter2@x.org/"}]}
    db.flush()
    document = reports.build(db, job)
    text_ = json.dumps(document, default=str)
    for secret in secrets:
        assert secret not in text_, secret
    assert document["outcome"] == "completed" and document["source"]["platform"] == "files"
    assert document["totals"]["imported"] == 2 and document["rollback"]["available"] is True
    assert document["summary"] and document["state"] == job.state
    csv_text = "".join(reports.to_csv(db, job))
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert rows[0][:4] == ["section", "category", "stage", "state"]
    diagnostics = json.dumps(reports.diagnostics(db, job), default=str)
    for secret in secrets:
        assert secret not in csv_text and secret not in diagnostics, secret
    db.commit()
    r = admin_api.get(f"{API}/migration/jobs/{job.id}/report.csv")
    assert r.status_code == 200 and "hunter2" not in r.text
    r = admin_api.get(f"{API}/migration/jobs/{job.id}/diagnostics")
    assert r.status_code == 200 and "hunter2" not in r.text


# --- sync -----------------------------------------------------------------------------------------------------------


def test_incremental_sync_is_idempotent_and_marks_what_the_source_removed(
    client: TestClient, db: Session, journaled_playlists: None
) -> None:
    complete_setup(client)
    admin = _user(db)
    job = _files_import(db, admin, ["one", "two"])
    assert job.state == "completed"
    plan = db.get(plans.MigrationPlan, job.plan_id)
    source = db.get(MigrationSource, job.source_id)
    assert plan is not None and source is not None
    assert db.scalar(select(func.count()).select_from(MigrationSourceMapping)) == 2
    # the source no longer lists "two" (here: the person uploaded only "one" again)
    source.upload_ids = list(source.upload_ids)[:1]
    db.commit()

    first = _approve_and_run(db, sync.request(db, plan, admin), admin)
    assert first.kind == "sync" and first.state == "completed", first.error
    assert db.scalar(select(func.count()).select_from(Playlist).where(Playlist.owner_id == admin.id)) == 3
    removed = list(
        db.scalars(select(MigrationSourceMapping).where(MigrationSourceMapping.removed_at.isnot(None)))
    )
    assert len(removed) == 1 and removed[0].source_entity_id.endswith(str(source.upload_ids[0])) is False
    assert first.counters["removed_at_source"] == 1 and first.report["removed_at_source"] == {"playlists": 1}
    assert db.get(Playlist, removed[0].dest_id) is not None  # nothing is deleted in Sonara
    assert reports.removed_at_source(db, source.id) == {"playlist": 1}

    plan = db.get(plans.MigrationPlan, plan.id)
    assert plan is not None
    second = _approve_and_run(db, sync.request(db, plan, admin), admin)
    assert second.state == "completed"
    assert (
        db.scalar(select(func.count()).select_from(MigrationSourceMapping)) == 2
    )  # recognized, not duplicated
    assert second.counters["removed_at_source"] == 0
    assert db.scalar(select(func.count()).select_from(MigrationSourceMapping).where(
        MigrationSourceMapping.removed_at.isnot(None))) == 1  # fmt: skip


class _SyncServer(BaseAdapter):
    """A server source that changes without uploads (scheduled sync); never contacts anything."""

    id: ClassVar[str] = "test_sync_server"
    name: ClassVar[str] = "Test sync server"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key",)
    categories: ClassVar[dict[str, Support]] = {"playlists": Support("full", incremental=True)}
    listed: ClassVar[list[str]] = ["Morning"]

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        return ConnectionResult(ok=True, detail="Connected.", version="1.0")

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        return CategoryEstimate(category=category, records=len(self.listed))

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        yield Page(records=[rec.PlaylistRecord(source_id=f"pl:{n}", name=n) for n in self.listed], cursor=None,
                   total=len(self.listed))  # fmt: skip


@pytest.fixture
def sync_server() -> Iterator[None]:
    registry.register(_SyncServer())
    try:
        yield
    finally:
        registry.unregister(_SyncServer.id)


def test_scheduled_sync_uses_scheduled_tasks_and_never_approves_destructive_previews(
    client: TestClient,
    db: Session,
    journaled_playlists: None,
    sync_server: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sonara.worker import tasks_migrate_sync

    complete_setup(client)
    admin = _user(db)
    source = sources.create(db, admin, adapter=_SyncServer.id)
    plan = plans.create(db, admin, source_id=source.id, categories={"playlists": {"enabled": True}})
    assert sync.upload_only(db, source) is False

    sync.schedule(db, plan, admin, {"mode": "scheduled", "interval_hours": 6})
    row = db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == sync.TASK))
    assert row is not None and row.entity_id == plan.id and row.interval_seconds == 6 * 3600 and row.enabled
    assert plan.sync["mode"] == "scheduled"
    sync.schedule(db, plan, admin, {"mode": "manual"})
    assert db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == sync.TASK)) is None
    sync.schedule(db, plan, admin, {"mode": "scheduled", "interval_hours": 6})
    db.commit()
    assert (
        db.scalar(
            select(func.count()).select_from(AuditLog).where(AuditLog.action == "migration.sync_scheduled")
        )
        == 3
    )

    # the scheduler's task: a preview, approved as the owner because nothing in it is destructive
    assert tasks_migrate_sync.scheduled_sync.run(str(plan.id)) == "started"
    db.expire_all()
    job = db.scalar(select(MigrationJob).where(MigrationJob.plan_id == plan.id))
    assert job is not None and job.kind == "sync" and job.state == "queued" and job.approved_by_id == admin.id
    assert job.params["sync"]["scheduled"] is True and job.automation_policy["mode"] != "allow_all"
    row = db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == sync.TASK))
    assert row is not None and row.last_error is None
    # while it runs, the next interval finds the source busy
    assert sync.run_scheduled(db, plan.id) == "busy"
    engine.run(job.id, worker_id="w")
    db.expire_all()

    # a preview with something destructive waits for a person
    def destructive(pctx: engine.PreviewContext) -> CategoryEstimate:
        estimate = _estimate(pctx)
        estimate.destructive.append({"kind": "replace", "count": 1, "label": "Replaces a playlist."})
        return estimate

    handler = engine._HANDLERS["playlists"]
    monkeypatch.setitem(engine._HANDLERS, "playlists", engine.CategoryHandler(
        **{**{f: getattr(handler, f) for f in handler.__dataclass_fields__}, "estimate": destructive}))  # fmt: skip
    assert sync.run_scheduled(db, plan.id) == "waiting_for_approval"
    db.expire_all()
    waiting = db.scalar(
        select(MigrationJob).where(MigrationJob.plan_id == plan.id, MigrationJob.state == "ready")
    )
    assert waiting is not None and waiting.approved_by_id is None
    engine.cancel(db, waiting, admin)
    db.commit()

    # an archived plan stops its schedule; uploaded files sync by hand only
    plan = db.get(plans.MigrationPlan, plan.id)
    assert plan is not None
    plan.state = "archived"
    db.commit()
    assert sync.run_scheduled(db, plan.id) == "skipped"
    assert db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == sync.TASK)) is None
    files = sources.create(db, admin, adapter="files", upload_ids=[uploads.receive(db, admin, "a.m3u",
                                                                                    io.BytesIO(M3U)).id])  # fmt: skip
    files_plan = plans.create(db, admin, source_id=files.id, categories={"playlists": {"enabled": True}})
    with pytest.raises(ValidationFailed):
        sync.schedule(db, files_plan, admin, {"mode": "scheduled", "interval_hours": 6})
    db.rollback()


# --- cutover --------------------------------------------------------------------------------------------------------


def test_the_cutover_checklist_and_marking_a_plan_as_cut_over(
    client: TestClient, app: Any, db: Session, journaled_playlists: None
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "other")
    admin, other = _user(db), _user(db, "other")
    upload = uploads.receive(db, admin, "one.m3u", io.BytesIO(M3U))
    source = sources.create(db, admin, adapter="files", upload_ids=[upload.id])
    plan = plans.create(db, admin, source_id=source.id, categories={"playlists": {"enabled": True}})
    items = {i["key"]: i for i in cutover.checklist(db, plan, admin)}
    assert list(items) == ["media", "playlists", "history", "accounts", "storage", "reviews", "changes"]
    assert items["playlists"]["state"] == "unknown" and items["changes"]["state"] == "unknown"
    with pytest.raises(Conflict) as caught:
        cutover.mark_cut_over(db, plan, admin)
    assert caught.value.details["reason"] == "nothing_imported"

    job = _approve_and_run(db, engine.create_job(db, plan, admin), admin)
    assert job.state == "completed"
    plan = db.get(plans.MigrationPlan, plan.id)
    assert plan is not None
    r = admin_api.get(f"{API}/migration/plans/{plan.id}/cutover")
    assert r.status_code == 200, r.text
    items = {i["key"]: i for i in r.json()["items"]}
    assert items["playlists"]["state"] in ("ok", "attention") and items["history"]["state"] == "ok"
    assert items["accounts"]["state"] == "ok" and items["reviews"]["state"] == "ok"
    assert items["changes"]["state"] == "attention"  # never synchronized since
    with pytest.raises(Forbidden):
        cutover.mark_cut_over(db, plan, other)
    r = admin_api.post(f"{API}/migration/plans/{plan.id}/cutover")
    assert r.status_code == 200, r.text
    db.expire_all()
    plan = db.get(plans.MigrationPlan, plan.id)
    assert plan is not None and plan.cutover_at is not None and plan.cutover_by_id == admin.id
    assert db.scalar(select(AuditLog).where(AuditLog.action == "migration.cutover")) is not None
    source_row = db.get(MigrationSource, source.id)
    assert source_row is not None and source_row.state != "disconnected"  # never touches the source


# --- routes ---------------------------------------------------------------------------------------------------------


def test_portability_routes(client: TestClient, app: Any, db: Session, tmp_path: Path) -> None:
    from sonara.api.v1 import migrate_portable

    app.include_router(
        migrate_portable.router, prefix=API
    )  # registered by the lead at merge (api/v1/__init__)
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    _person(admin_api, "other")
    listener_api = _as(app, "listener")
    admin = _user(db)
    db.commit()

    r = admin_api.get(f"{API}/migration/instance")
    assert r.status_code == 200, r.text
    assert r.json()["instance_id"] == instance.instance_id(db) and r.json()["bundle_format_version"] == 1
    assert r.json()["bundle_suffix"] == bundles.SUFFIX
    assert listener_api.get(f"{API}/migration/instance").status_code == 403

    path = _file(db, admin, _export(db, admin, categories=["favorites"]))
    r = listener_api.post(f"{API}/migration/uploads", files={"file": (path.name, path.read_bytes(),
                                                                      "application/zip")})  # fmt: skip
    assert r.status_code == 201, r.text
    upload_id = r.json()["id"]
    r = listener_api.get(f"{API}/migration/uploads/{upload_id}/bundle")
    assert r.status_code == 200, r.text
    summary = r.json()
    assert summary["scope"] == "personal" and summary["counts"] == {"favorites": 0}
    assert summary["from_this_server"] is True and summary["encrypted"] is False
    assert (
        _as(app, "other").get(f"{API}/migration/uploads/{upload_id}/bundle").status_code == 404
    )  # not theirs

    with zipfile.ZipFile(tmp_path / "not-a-bundle.zip", "w") as archive:
        archive.writestr("readme.txt", "hello")
    r = listener_api.post(f"{API}/migration/uploads", files={"file": ("not-a-bundle.zip",
                                                                      (tmp_path / "not-a-bundle.zip").read_bytes(),
                                                                      "application/zip")})  # fmt: skip
    r = listener_api.get(f"{API}/migration/uploads/{r.json()['id']}/bundle")
    assert r.status_code == 422 and r.json()["error"]["code"] == "unreadable_file"

    # bundles are queued through the foundation's route; their download appears in exports
    r = listener_api.post(f"{API}/migration/bundles", json={"categories": ["playlists"]})
    assert r.status_code == 202, r.text
    assert r.json()["kind"] == "export_bundle"
    r = listener_api.post(f"{API}/migration/bundles", json={"categories": ["settings"]})
    assert r.status_code == 422  # personal bundles hold your own data
    r = listener_api.post(f"{API}/migration/bundles", json={"categories": ["playlists"], "scope": "server"})
    assert r.status_code == 403
