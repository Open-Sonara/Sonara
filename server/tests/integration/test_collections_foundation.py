"""Sonara Collections (Phase 35) foundation with a database: permission grants, the settings group's permission,
re-keying on merges, module data removal, durable jobs, scheduled passes, album and artist favorite events, the
collection queue context, and migration 0060 on existing data (upgrade and downgrade)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine
from sonara.models import (
    Album,
    Artist,
    Collection,
    CollectionJob,
    CollectionRequirement,
    ExternalCatalogReference,
    MissingRecording,
    RecordingMatch,
    ReleaseEdition,
    Track,
    User,
)
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration


def _artist(db: Session, name: str) -> Artist:
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower())
    db.add(artist)
    db.flush()
    return artist


def _album(db: Session, title: str, artist: Artist) -> Album:
    album = Album(title=title, title_normalized=title.lower(), album_artist_id=artist.id)
    db.add(album)
    db.flush()
    return album


def _track(db: Session, title: str, album: Album | None = None) -> Track:
    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None,
                  search_text=title.lower())  # fmt: skip
    db.add(track)
    db.flush()
    return track


def _collection(db: Session, owner: User | None, name: str = "C", **kw: Any) -> Collection:
    collection = Collection(owner_id=owner.id if owner else None, scope="personal" if owner else "system",
                            kind=kw.pop("kind", "custom"), name=name, **kw)  # fmt: skip
    db.add(collection)
    db.flush()
    return collection


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def test_permissions_granted_to_the_default_roles(db: Session) -> None:
    rows = db.execute(text("SELECT r.code, rp.permission_code FROM role_permissions rp JOIN roles r ON r.id = rp.role_id"
                           " WHERE rp.permission_code LIKE 'collections.%'")).all()  # fmt: skip
    granted = {(code, perm) for code, perm in rows}
    assert granted == {("admin", "collections.use"), ("admin", "collections.manage"),
                       ("library_manager", "collections.use"), ("library_manager", "collections.manage"),
                       ("user", "collections.use")}  # fmt: skip


def test_settings_group_needs_acquisition_manage(app: Any, client: TestClient) -> None:
    admin = complete_setup(client)
    assert admin.post("/api/v1/users", json={"username": "lea", "password": "lea-password-1", "display_name": "Lea",
                                             "roles": ["library_manager"]}).status_code == 201  # fmt: skip
    current = admin.get("/api/v1/settings/collections").json()
    r = admin.put("/api/v1/settings/collections", json={**current, "max_auto_acquisitions_per_user_day": 999})
    assert r.status_code == 422
    lea_c = TestClient(app, base_url="http://testserver")
    with lea_c:
        lea: ApiClient = login(lea_c, "lea", "lea-password-1")
        assert (
            lea.get("/api/v1/settings/collections").status_code == 403
        )  # library managers lack acquisition.manage
    # turning monitoring on enables the catalog refresh schedule
    assert (
        admin.put("/api/v1/settings/collections", json={**current, "monitoring_enabled": True}).status_code
        == 200
    )
    with get_engine().connect() as conn:
        enabled = conn.execute(text("SELECT enabled FROM scheduled_tasks WHERE task_name = 'collections.catalog_refresh'"
                                    " AND entity_id IS NULL")).scalar()  # fmt: skip
    assert enabled is True


def test_track_merge_keeps_reviewed_matches_and_requirements(db: Session, client: TestClient) -> None:
    from sonara.services.library.duplicates import merge_track_into

    complete_setup(client)
    owner = _admin(db)
    artist = _artist(db, "Band")
    album = _album(db, "One", artist)
    source, target = _track(db, "Alpha (copy)", album), _track(db, "Alpha", album)
    collection = _collection(db, owner)
    reviewed = RecordingMatch(identity_key="mbrec:1", track_id=source.id, state="verified", origin="user",
                              reviewed_at=utcnow(), reviewed_by_id=owner.id)  # fmt: skip
    auto = RecordingMatch(identity_key="mbrec:1", track_id=target.id, state="possible")
    other = RecordingMatch(identity_key="isrc:X", track_id=source.id, state="high_confidence")
    db.add_all([reviewed, auto, other])
    db.add(CollectionRequirement(collection_id=collection.id, requirement_key=f"track:{source.id}",
                                 identity_key=f"track:{source.id}", kind="recording", track_id=source.id,
                                 satisfied_track_id=source.id, satisfaction="owned", source="user"))  # fmt: skip
    missing = MissingRecording(
        identity_key="mbrec:2", title="Beta", resolved_track_id=source.id, status="completed"
    )
    db.add(missing)
    db.commit()
    merge_track_into(db, source.id, target.id)
    db.commit()
    db.expire_all()
    matches = {
        (m.identity_key, m.state, m.reviewed_at is not None) for m in db.scalars(select(RecordingMatch))
    }
    assert matches == {("mbrec:1", "verified", True), ("isrc:X", "high_confidence", False)}
    assert all(m.track_id == target.id for m in db.scalars(select(RecordingMatch)))
    requirement = db.scalar(select(CollectionRequirement))
    assert (
        requirement is not None
        and requirement.track_id == target.id
        and requirement.satisfied_track_id == target.id
    )
    assert requirement.requirement_key == f"track:{target.id}" == requirement.identity_key
    assert db.get(MissingRecording, missing.id).resolved_track_id == target.id  # type: ignore[union-attr]
    assert db.get(Track, target.id).collections_checked_at is None  # type: ignore[union-attr]


def test_album_and_artist_merges_rekey_collections(app: Any, client: TestClient, db: Session) -> None:
    admin = complete_setup(client)
    owner = _admin(db)
    band, band2 = _artist(db, "Band"), _artist(db, "The Band")
    keep, gone = _album(db, "One", band), _album(db, "One (2)", band)
    edition = ReleaseEdition(title="One", album_id=gone.id, catalog_state="complete")
    db.add(edition)
    collection = _collection(
        db, owner, kind="release", album_id=gone.id, definition={"album_id": str(gone.id)}
    )
    by_artist = _collection(db, owner, "Artist", kind="artist", artist_id=band2.id)
    db.add(
        ExternalCatalogReference(
            provider="musicbrainz", kind="artist", external_id="mb-band2", artist_id=band2.id
        )
    )
    _track(db, "Alpha", gone)
    db.commit()
    r = admin.post(f"/api/v1/albums/{keep.id}/merge", json={"source_ids": [str(gone.id)]})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(ReleaseEdition, edition.id).album_id == keep.id  # type: ignore[union-attr]
    assert db.get(Collection, collection.id).album_id == keep.id  # type: ignore[union-attr]
    r = admin.post(f"/api/v1/artists/{band.id}/merge", json={"source_ids": [str(band2.id)]})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Collection, by_artist.id).artist_id == band.id  # type: ignore[union-attr]
    ref = db.scalar(select(ExternalCatalogReference))
    assert ref is not None and ref.artist_id == band.id


def test_module_data_removal_takes_its_catalog_references(db: Session, client: TestClient) -> None:
    from sonara.services.modules import data

    complete_setup(client)
    pid = data.provider_id("io.example.catalog")
    track = _track(db, "Alpha")
    db.add_all([
        ExternalCatalogReference(provider=pid, kind="release", external_id="r1"),
        ExternalCatalogReference(provider="musicbrainz", kind="release", external_id="r1"),
        RecordingMatch(identity_key="ext:1", track_id=track.id, state="possible", origin="module",
                       module_id="io.example.catalog"),
        RecordingMatch(identity_key="ext:2", track_id=track.id, state="verified", origin="module",
                       module_id="io.example.catalog", reviewed_at=utcnow()),
    ])  # fmt: skip
    db.commit()
    counts = data.remove(db, "io.example.catalog")
    db.commit()
    assert counts["catalog_references"] == 1 and counts["recording_matches"] == 1
    assert [r.provider for r in db.scalars(select(ExternalCatalogReference))] == ["musicbrainz"]
    assert [m.identity_key for m in db.scalars(select(RecordingMatch))] == ["ext:2"]  # reviewed ones stay


def test_jobs_run_dedupe_and_reconcile(db: Session, client: TestClient, dispatched: list[tuple[str, dict[str, Any]]],
                                       monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.collections import jobs

    complete_setup(client)
    owner = _admin(db)
    collection = _collection(db, owner)
    first, created = jobs.create(db, "report", collection=collection, user=owner, job_key="report:x")
    again, created_again = jobs.create(db, "report", collection=collection, user=owner, job_key="report:x")
    db.commit()
    assert created and not created_again and again.id == first.id
    # without a handler (a kind nobody registered): failed, not_supported (B5 built "report": no handlers here)
    monkeypatch.setattr(jobs, "_load_handlers", lambda: None)
    monkeypatch.setattr(jobs, "_HANDLERS", {})
    assert jobs.run(first.id) == "failed"
    db.expire_all()
    failed = db.get(CollectionJob, first.id)
    assert failed is not None and failed.state == "failed" and "isn't built yet" in (failed.error or "")
    # a finished job frees its key
    fresh, created = jobs.create(db, "report", collection=collection, user=owner, job_key="report:x")
    db.commit()
    assert created and fresh.id != first.id

    monkeypatch.setattr(jobs, "_HANDLERS", {"report": lambda s, job: {"lines": 3}, "preview": _ready})
    assert jobs.run(fresh.id) == "completed"
    assert jobs.run(fresh.id) == "skipped"  # never twice
    preview, _ = jobs.create(db, "preview", collection=collection, user=owner)
    db.commit()
    assert jobs.run(preview.id) == "ready"
    db.expire_all()
    done, waiting = db.get(CollectionJob, fresh.id), db.get(CollectionJob, preview.id)
    assert done is not None and done.result == {"lines": 3} and done.progress == 1.0 and done.finished_at
    assert waiting is not None and waiting.expires_at is not None and waiting.finished_at is None

    stale, _ = jobs.create(db, "scan", collection=collection, user=owner)
    stale.state, stale.heartbeat_at, stale.attempts = "running", utcnow() - timedelta(hours=1), 1
    waiting.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    dispatched.clear()
    assert jobs.reconcile(db) == 2
    db.commit()
    assert db.get(CollectionJob, stale.id).state == "queued"  # type: ignore[union-attr]
    assert db.get(CollectionJob, preview.id).state == "cancelled"  # type: ignore[union-attr]
    assert ("collections.job", {"job_id": str(stale.id)}) in dispatched


def test_many_keyed_jobs_on_one_connection(db: Session, client: TestClient) -> None:
    """psycopg prepares a statement after five runs and Postgres then tries a generic plan, which can't match ON
    CONFLICT to the partial unique index when its predicate is bound parameters; the predicate is literal SQL."""
    from sonara.services.collections import jobs

    complete_setup(client)
    owner = _admin(db)
    collection = _collection(db, owner)
    made = [jobs.create(db, "report", collection=collection, user=owner, job_key=f"report:{n}", enqueue=False)
            for n in range(20)]  # fmt: skip
    again = [jobs.create(db, "report", collection=collection, user=owner, job_key=f"report:{n}", enqueue=False)
             for n in range(20)]  # fmt: skip
    db.commit()
    assert all(created for _, created in made) and not any(created for _, created in again)
    assert [job.id for job, _ in again] == [job.id for job, _ in made]


def _ready(db: Session, job: CollectionJob) -> dict[str, Any]:
    job.state = "ready"
    return {"estimated": True}


def test_scheduled_passes_cost_nothing_until_used(db: Session, client: TestClient) -> None:
    from sonara.worker import tasks_collections as tasks

    complete_setup(client)
    for task in (tasks.catalog_refresh, tasks.reconcile, tasks.acquire, tasks.digest, tasks.cleanup):
        assert task.run() == {"skipped": "nothing_to_do"}, task.name
    # enrollment has no cheap guard of its own: its settings switch (off by default) keeps it a no-op
    assert tasks.enroll.run() == {"skipped": "enrollment_disabled"}
    _collection(db, _admin(db), monitoring="full")
    db.commit()
    reconciled = tasks.reconcile.run()
    assert "skipped" not in reconciled and reconciled["tracks"] == 0
    # something is monitored, but monitoring is off on the server: no catalog request
    assert tasks.catalog_refresh.run() == {"skipped": "monitoring_disabled"}
    with get_engine().connect() as conn:
        errors = conn.execute(
            text("SELECT count(*) FROM scheduled_tasks WHERE last_error IS NOT NULL")
        ).scalar()
    assert errors == 0


def test_album_and_artist_favorites_fire_events(app: Any, client: TestClient, db: Session) -> None:
    from sonara.services.flow import intake

    admin = complete_setup(client)
    artist = _artist(db, "Band")
    album = _album(db, "One", artist)
    db.commit()
    recorded: list[tuple[str, dict[str, Any]]] = []
    original = intake.record

    def spy(session: Session, event_type: str, payload: dict[str, Any], user_id: uuid.UUID | None) -> None:
        recorded.append((event_type, payload))
        original(session, event_type, payload, user_id)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(intake, "record", spy)
        assert admin.put(f"/api/v1/me/favorites/album/{album.id}").status_code == 204
        assert admin.put(f"/api/v1/me/favorites/artist/{artist.id}").status_code == 204
        assert (
            admin.put(f"/api/v1/me/favorites/album/{album.id}").status_code == 204
        )  # already liked: no event
    assert recorded == [
        ("album.liked", {"album_id": str(album.id)}),
        ("artist.liked", {"artist_id": str(artist.id)}),
    ]


def test_queue_accepts_the_collection_context(app: Any, client: TestClient, db: Session) -> None:
    admin = complete_setup(client)
    track = _track(db, "Alpha")
    db.commit()
    cid = str(uuid.uuid4())
    r = admin.put(
        "/api/v1/playback/queue",
        json={"track_ids": [str(track.id)], "context": {"type": "collection", "id": cid}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["context"] == {"type": "collection", "id": cid}


# --- migration 0060 on existing data ------------------------------------------------------------------------------


def _migrate(target: str) -> None:
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, target)


@pytest.fixture
def at_0059(migrated_db: str, db_clean: None) -> Iterator[None]:
    _migrate("0059")
    try:
        yield
    finally:
        upgrade_to_head()


def test_migration_carries_existing_data(at_0059: None) -> None:
    engine = get_engine()
    user, artist, other, follow, dupe, recording = (uuid.uuid4() for _ in range(6))
    mbid = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, display_name, password_hash) VALUES (:id, 'u', 'U', 'x')"),
                     {"id": user})  # fmt: skip
        conn.execute(text("INSERT INTO artists (id, name, sort_name, name_normalized, musicbrainz_id) VALUES "
                          "(:a, 'Band', 'Band', 'band', :mb), (:b, 'Other', 'Other', 'other', NULL)"),
                     {"a": artist, "b": other, "mb": mbid})  # fmt: skip
        conn.execute(text("INSERT INTO followed_artists (id, user_id, name, name_key, artist_id, created_at) VALUES "
                          "(:f, :u, 'Band', 'band', :a, now() - interval '1 day'), "
                          "(:d, :u, 'The Band', 'the band', :a, now())"),
                     {"f": follow, "d": dupe, "u": user, "a": artist})  # fmt: skip
        conn.execute(
            text("INSERT INTO tracks (id, title, title_normalized) VALUES (gen_random_uuid(), 'A', 'a')")
        )
        conn.execute(text("INSERT INTO external_recordings (id, title, title_key, artist_key) VALUES (:r, 'S', 's', 'b')"),
                     {"r": recording})  # fmt: skip
        conn.execute(text("INSERT INTO external_recording_identifiers (provider, external_id, recording_id) VALUES "
                          "('musicbrainz', :mb, :r), ('deezer', '123', :r)"), {"mb": str(mbid), "r": recording})  # fmt: skip
    upgrade_to_head()
    with engine.begin() as conn:
        follows = dict(conn.execute(text("SELECT id, musicbrainz_artist_id FROM followed_artists")).all())
        assert follows == {follow: mbid, dupe: None}  # the oldest follow of the artist gets its identity
        modes = conn.execute(text("SELECT DISTINCT monitoring, acquisition_mode FROM followed_artists")).all()
        assert modes == [("disabled", "disabled")]
        assert conn.execute(text("SELECT musicbrainz_recording_id FROM external_recordings")).scalar() == mbid
        # existing tracks don't wait for the reconcile; remix albums are accepted now
        assert (
            conn.execute(text("SELECT count(*) FROM tracks WHERE collections_checked_at IS NULL")).scalar()
            == 0
        )
        conn.execute(text("INSERT INTO albums (id, title, title_normalized, album_artist_id, album_type) "
                          "VALUES (gen_random_uuid(), 'R', 'r', :a, 'remix')"), {"a": artist})  # fmt: skip
    _migrate("0059")
    with engine.begin() as conn:
        assert conn.execute(text("SELECT album_type FROM albums")).scalar() == "other"
        assert conn.execute(text("SELECT to_regclass('collections')")).scalar() is None
        assert (
            conn.execute(text("SELECT count(*) FROM permissions WHERE code LIKE 'collections.%'")).scalar()
            == 0
        )
