"""Sonara Migration (Phase 38) foundation with a database: the routes' permissions, ownership and ``not_supported``
answers until built, uploads, credentials that never come back, the engine end to end (preview, approval quoting the
fingerprint, batches, pause and resume without importing twice, item failures, the final state, notifications),
refused duplicates and stale previews, reconcile, sticky mapping decisions, the journal, review items, re-keying on
merges, housekeeping, the migration context in ``hooks.emit`` and Flow's intake, and migration 0077 on existing data
(the upgrade adds only nullable columns and new tables; the downgrade falls back without deleting library data)."""

from __future__ import annotations

import io
import shutil
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, ClassVar

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.core.timeutil import utcnow
from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine
from sonara.models import (
    AuditLog,
    FlowEvent,
    ImportedPlayStatistic,
    MigrationJob,
    MigrationJobStage,
    MigrationJournalEntry,
    MigrationReviewItem,
    MigrationSourceCredential,
    MigrationSourceMapping,
    MigrationUpload,
    Notification,
    Track,
    User,
)
from sonara.services.migrate import (
    cleanup,
    engine,
    journal,
    mappings,
    merges,
    plans,
    reviews,
    sources,
    uploads,
)
from sonara.services.migrate import context as mctx
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CategoryEstimate,
    ConnectionResult,
    Scope,
    Support,
)
from sonara.services.migrate.base import PreviewStale
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
M3U_A = b"#EXTM3U\n#EXTINF:200,Artist - First\n/music/first.flac\n"
M3U_B = (
    b"#EXTM3U\n#EXTINF:180,Artist - Second\n/music/second.flac\n#EXTINF:90,Other - Third\n/music/third.mp3\n"
)
SECRET = "very-secret-api-key-WXYZ"


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def _upload(db: Session, user: User, name: str, content: bytes) -> MigrationUpload:
    return uploads.receive(db, user, name, io.BytesIO(content))


class _TestServer(BaseAdapter):
    """A built server source that never contacts anything (credential handling through the routes)."""

    id: ClassVar[str] = "test_server"
    name: ClassVar[str] = "Test server"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key",)
    categories: ClassVar[dict[str, Support]] = {"playlists": Support("full")}

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        assert (
            ctx.credential is not None and ctx.credential.secret == SECRET
        )  # decrypted only for the adapter
        return ConnectionResult(ok=True, detail="Connected.", version="1.0")


@pytest.fixture
def test_server() -> Iterator[None]:
    registry.register(_TestServer())
    try:
        yield
    finally:
        registry.unregister("test_server")


@pytest.fixture
def playlists_handler() -> Iterator[list[str]]:
    """A stand-in ``playlists`` handler (ML builds the real one): records what it applied, writes a mapping and a
    journal entry per playlist, and pauses its job after the first batch when ``pause`` is asked."""
    engine.handlers()  # load the builders' modules first so they don't replace this one later
    previous = engine._HANDLERS.get("playlists")
    applied: list[str] = []

    def estimate(pctx: engine.PreviewContext) -> CategoryEstimate:
        return pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)

    def apply(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        for record in records:
            applied.append(record.source_id)
            mapping = mappings.upsert(sctx.db, sctx.source.id, "playlist", record.source_id, state="exact",
                                      method="manual", job_id=sctx.job.id)  # fmt: skip
            sctx.journal("created", "playlists", uuid.uuid4(), mapping_id=mapping.id)
            result.imported += 1
        if (sctx.options.get("options") or {}).get("pause") and len(applied) == 1:
            sctx.db.execute(
                update(MigrationJob).where(MigrationJob.id == sctx.job.id).values(state="pausing")
            )
        return result

    engine.register_category("playlists", estimate=estimate, apply=apply, batch_size=1)
    try:
        yield applied
    finally:
        if previous is not None:
            engine._HANDLERS["playlists"] = previous
        else:
            engine.unregister_category("playlists")


def _files_job(db: Session, admin: User, contents: list[tuple[str, bytes]], *,
               categories: dict[str, Any] | None = None) -> MigrationJob:  # fmt: skip
    rows = [_upload(db, admin, name, content) for name, content in contents]
    source = sources.create(db, admin, adapter="files", upload_ids=[u.id for u in rows])
    plan = plans.create(
        db, admin, source_id=source.id, categories=categories or {"playlists": {"enabled": True}}
    )
    return engine.create_job(db, plan, admin)


# --- routes -------------------------------------------------------------------------------------------------------


class _Unbuilt(BaseAdapter):
    """A source type whose builder hasn't implemented it (listed, refused)."""

    id: ClassVar[str] = "test_unbuilt"
    name: ClassVar[str] = "Unbuilt"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    built: ClassVar[bool] = False


@pytest.fixture
def unbuilt_adapter() -> Iterator[None]:
    registry.register(_Unbuilt())
    try:
        yield
    finally:
        registry.unregister("test_unbuilt")


def test_routes_need_migration_use_and_answer_not_supported_until_built(
    client: TestClient, app: Any, unbuilt_adapter: None
) -> None:
    admin = complete_setup(client)
    _person(admin, "listener", "user")
    _person(admin, "guest", "restricted")
    listener, guest = _as(app, "listener"), _as(app, "guest")

    assert guest.get(f"{API}/migration/providers").status_code == 403
    providers = listener.get(f"{API}/migration/providers")
    assert providers.status_code == 200, providers.text
    by_id = {p["id"]: p for p in providers.json()["items"]}
    assert by_id["files"]["available"] is True and by_id["files"]["allowed"] is True
    assert by_id["test_unbuilt"]["available"] is False  # listed honestly as unavailable
    assert by_id["test_unbuilt"]["reason"] == "Not available on this server."
    assert listener.get(f"{API}/migration/sources", params={"everyone": True}).status_code == 403

    # a source type Sonara can't read is refused with the reason, an unfinished one as unavailable here
    r = listener.post(f"{API}/migration/sources", json={"adapter": "plex"})
    assert r.status_code in (403, 501), r.text
    r = listener.post(f"{API}/migration/sources", json={"adapter": "test_unbuilt"})
    assert r.status_code == 501 and r.json()["error"]["code"] == "not_supported", r.text
    assert r.json()["error"]["message"].endswith("source isn't available on this server."), r.text


def test_uploads_and_sources_are_private_to_their_owner(client: TestClient, app: Any) -> None:
    admin = complete_setup(client)
    _person(admin, "listener", "user")
    _person(admin, "other", "user")
    listener, other = _as(app, "listener"), _as(app, "other")

    r = listener.post(f"{API}/migration/uploads", files={"file": ("mix.m3u", M3U_A, "audio/x-mpegurl")})
    assert r.status_code == 201, r.text
    upload = r.json()
    assert upload["detected_kind"] == "m3u" and upload["state"] == "ready" and upload["filename"] == "mix.m3u"
    assert "stored_path" not in upload and "path" not in upload
    assert listener.get(f"{API}/migration/uploads").json()["items"][0]["id"] == upload["id"]
    assert other.get(f"{API}/migration/uploads/{upload['id']}").status_code == 404

    r = listener.post(f"{API}/migration/sources", json={"adapter": "files", "upload_ids": [upload["id"]]})
    assert r.status_code == 201, r.text
    source = r.json()
    assert source["scope"] == "personal" and source["credential"] is None
    assert other.get(f"{API}/migration/sources/{source['id']}").status_code == 404
    assert other.post(f"{API}/migration/sources", json={"adapter": "files",
                                                        "upload_ids": [upload["id"]]}).status_code == 404  # fmt: skip
    caps = listener.get(f"{API}/migration/sources/{source['id']}/capabilities")
    assert caps.status_code == 200, caps.text
    assert caps.json()["categories"]["playlists"]["level"] == "partial"
    test = listener.post(f"{API}/migration/sources/{source['id']}/test")
    assert test.status_code == 200 and test.json()["ok"] is True

    plan = listener.post(f"{API}/migration/plans", json={"source_id": source["id"],
                                                          "categories": {"playlists": {"enabled": True}}})  # fmt: skip
    assert plan.status_code == 201, plan.text
    job = listener.post(f"{API}/migration/jobs", json={"plan_id": plan.json()["id"]})
    assert job.status_code == 202, job.text
    assert job.json()["state"] == "queued"
    again = listener.post(f"{API}/migration/jobs", json={"plan_id": plan.json()["id"]})
    assert again.status_code == 409 and again.json()["error"]["details"]["reason"] == "job_active"
    assert other.get(f"{API}/migration/jobs/{job.json()['id']}").status_code == 404
    assert listener.get(f"{API}/migration/jobs/{job.json()['id']}/preview").status_code == 409  # not made yet
    listed = listener.get(f"{API}/migration/jobs").json()
    assert [j["id"] for j in listed["items"]] == [job.json()["id"]] and listed["next_cursor"] is None

    # deleting an upload a job reads is refused; disconnecting keeps the source with its history
    assert listener.delete(f"{API}/migration/uploads/{upload['id']}").status_code == 409
    assert listener.delete(f"{API}/migration/sources/{source['id']}").status_code == 409


def test_uploads_are_capped_streamed_and_hashed(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    from sonara.core.errors import ValidationFailed
    from sonara.services.settings import MigrationSettings

    complete_setup(client)
    admin = _user(db)
    monkeypatch.setattr(
        uploads, "settings", lambda db: MigrationSettings(max_upload_mb=1, upload_retention_hours=5)
    )
    big = b"#EXTM3U\n" + b"x" * (1024 * 1024)
    with pytest.raises(ValidationFailed):
        _upload(db, admin, "big.m3u", big)
    with pytest.raises(ValidationFailed):
        _upload(db, admin, "empty.m3u", b"")
    assert not list(uploads.uploads_dir().glob("*.part"))  # nothing half-written is left behind
    kept = _upload(db, admin, "../../etc/passwd.m3u", M3U_A)
    assert kept.filename == "passwd.m3u" and kept.sha256 == hashlib.sha256(M3U_A).hexdigest()
    assert kept.size_bytes == len(M3U_A) and kept.detected_kind == "m3u"
    assert kept.expires_at is not None and kept.expires_at < utcnow() + timedelta(hours=6)
    assert uploads.path_of(kept).read_bytes() == M3U_A


def test_credentials_are_stored_encrypted_and_never_returned(
    client: TestClient, app: Any, db: Session, test_server: None
) -> None:
    admin = complete_setup(client)
    r = admin.post(f"{API}/migration/sources", json={"adapter": "test_server", "base_url": "https://music.example.org/",
                                                     "credential": {"kind": "api_key", "secret": SECRET}})  # fmt: skip
    assert r.status_code == 201, r.text
    source = r.json()
    assert SECRET not in r.text
    assert source["base_url"] == "https://music.example.org" and source["scope"] == "server"
    assert source["credential"]["kind"] == "api_key" and source["credential"]["key_hint"] == "WXYZ"
    for url in (f"/migration/sources/{source['id']}", "/migration/sources"):
        assert SECRET not in admin.get(f"{API}{url}").text
    test = admin.post(f"{API}/migration/sources/{source['id']}/test")
    assert test.status_code == 200 and test.json()["ok"] is True and SECRET not in test.text

    stored = db.scalar(select(MigrationSourceCredential).where(MigrationSourceCredential.source_id ==
                                                               uuid.UUID(source["id"])))  # fmt: skip
    assert stored is not None and stored.secret_encrypted and SECRET.encode() not in stored.secret_encrypted

    # people without migration.manage can't connect server sources; plain http to the internet is refused
    _person(admin, "listener", "user")
    listener = _as(app, "listener")
    assert listener.post(f"{API}/migration/sources", json={"adapter": "test_server"}).status_code == 403
    r = admin.post(
        f"{API}/migration/sources", json={"adapter": "test_server", "base_url": "http://93.184.216.34"}
    )
    assert r.status_code == 422, r.text

    # disconnecting deletes the credential and keeps the source
    gone = admin.delete(f"{API}/migration/sources/{source['id']}")
    assert (
        gone.status_code == 200
        and gone.json()["state"] == "disconnected"
        and gone.json()["credential"] is None
    )
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(MigrationSourceCredential)) == 0


# --- the engine ---------------------------------------------------------------------------------------------------


def test_engine_runs_a_job_end_to_end(
    client: TestClient,
    db: Session,
    playlists_handler: list[str],
    dispatched: list[tuple[str, dict[str, Any]]],
) -> None:
    complete_setup(client)
    admin = _user(db)
    job = _files_job(db, admin, [("a.m3u", M3U_A), ("b.m3u", M3U_B), ("c.json", b'{"not": "a playlist"}')],
                     categories={"playlists": {"enabled": True, "options": {"pause": True}}})  # fmt: skip
    db.commit()
    assert dispatched[-1] == ("migrate.job", {"job_id": str(job.id)})
    with pytest.raises(Conflict) as caught:
        engine.create_job(db, db.get(plans.MigrationPlan, job.plan_id), admin)  # type: ignore[arg-type]
    assert caught.value.details == {"reason": "job_active", "job_id": str(job.id), "state": "queued"}
    db.rollback()

    # the preview: a dry run that writes nothing
    assert engine.run(job.id, worker_id="w1") == "ready"
    db.expire_all()
    job = db.get(MigrationJob, job.id)
    assert job is not None and job.state == "ready" and job.preview_fingerprint
    line = job.preview["categories"]["playlists"]
    assert (line["records"], line["unsupported"], line["level"]) == (2, 1, "partial")
    assert job.preview["warnings"] and not job.preview["destructive"]
    assert (
        playlists_handler == [] and db.scalar(select(func.count()).select_from(MigrationSourceMapping)) == 0
    )

    # approval quotes the preview the person saw
    with pytest.raises(PreviewStale) as stale:
        engine.approve(db, job, admin, preview_fingerprint="0" * 64)
    assert stale.value.details == {"reason": "fingerprint_mismatch"}
    engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint)
    assert (job.state, job.step, job.approved_by_id) == ("queued", "apply", admin.id)
    assert job.context["policy"] == "suppress"
    approval = db.scalar(select(AuditLog).where(AuditLog.action == "migration.job_approved"))
    assert approval is not None and approval.target_id == str(job.id)
    assert approval.details == {"automation_policy": "suppress", "destructive": 0}
    db.commit()

    # the first batch, then the person's pause takes effect
    assert engine.run(job.id, worker_id="w1") == "paused"
    db.expire_all()
    job = db.get(MigrationJob, job.id)
    assert job is not None
    first = [f"upload:{u}" for u in sources.get_for(db, admin, job.source_id).upload_ids]  # type: ignore[arg-type]
    assert job.state == "paused" and playlists_handler == first[:1]

    # resumed, it continues from its checkpoint: nothing is imported twice, the unreadable file is an item failure
    engine.resume(db, job, admin)
    db.commit()
    assert engine.run(job.id, worker_id="w2") == "completed_with_errors"
    db.expire_all()
    job = db.get(MigrationJob, job.id)
    assert job is not None
    assert playlists_handler == first[:2]
    assert (job.counters["imported"], job.counters["failed"], job.counters["discovered"]) == (2, 1, 3)
    apply_row = db.scalar(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id,
                                                          MigrationJobStage.stage == "apply"))  # fmt: skip
    assert apply_row is not None and apply_row.state == "completed_with_errors"
    assert [f["reason"] for f in apply_row.failures] == [
        "This JSON file isn't a playlist Sonara reads (JSPF, a Sonara playlist export or Spotify's Playlist1.json)."
    ]
    assert job.report["state"] == "completed_with_errors" and job.report["journal"] == {
        "playlists": {"created": 2}
    }
    assert journal.summary(db, job.id) == {"playlists": {"created": 2}}
    assert db.scalar(select(func.count()).select_from(MigrationSourceMapping)) == 2
    note = db.scalar(select(Notification).where(Notification.user_id == admin.id,
                                                Notification.category == "migration")
                     .order_by(Notification.created_at.desc()))  # fmt: skip
    assert note is not None and note.data["event"] == "partially_completed"

    # finished: the uploads go back to their retention; a retry runs only what failed
    upload = db.get(MigrationUpload, uuid.UUID(first[0].removeprefix("upload:")))
    assert (
        upload is not None
        and upload.expires_at is not None
        and upload.expires_at < utcnow() + timedelta(days=30)
    )
    engine.retry(db, job, admin)
    assert job.state == "queued"


def test_stale_previews_and_unbuilt_categories(
    client: TestClient, db: Session, playlists_handler: list[str]
) -> None:
    complete_setup(client)
    admin = _user(db)
    job = _files_job(db, admin, [("a.m3u", M3U_A)],
                     categories={"playlists": {"enabled": True}, "favorites": {"enabled": True}})  # fmt: skip
    db.commit()
    assert engine.run(job.id) == "ready"
    db.expire_all()
    job = db.get(MigrationJob, job.id)
    assert job is not None
    unsupported = {u["category"]: u for u in job.preview["unsupported"]}
    assert set(unsupported) == {"favorites"} and unsupported["favorites"]["level"] == "unsupported"

    plan = db.get(plans.MigrationPlan, job.plan_id)  # type: ignore[arg-type]
    plans.update(db, admin, plan, playlist_conflict="merge")
    with pytest.raises(PreviewStale) as stale:
        engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint)
    assert stale.value.details == {"reason": "preview_stale"}
    engine.request_preview(db, job, admin)
    assert (job.state, job.step) == ("queued", "validate")


def test_reconcile_recovers_jobs_whose_worker_died(
    client: TestClient, db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    complete_setup(client)
    admin = _user(db)
    jobs = []
    for n in range(3):
        job = _files_job(db, admin, [(f"{n}.m3u", M3U_A)])
        jobs.append(job)
    db.commit()
    old = utcnow() - timedelta(minutes=30)
    states = (("running", 1), ("running", engine.MAX_ATTEMPTS), ("pausing", 1))
    for job, (state, attempts) in zip(jobs, states, strict=True):
        db.execute(update(MigrationJob).where(MigrationJob.id == job.id)
                   .values(state=state, step="apply", heartbeat_at=old, attempts=attempts, worker_id="gone"))  # fmt: skip
    db.commit()
    dispatched.clear()
    assert engine.reconcile(db) == 3
    db.commit()
    db.expire_all()
    restarted, failed, paused = (db.get(MigrationJob, j.id) for j in jobs)
    assert restarted is not None and restarted.state == "queued" and restarted.worker_id is None
    assert failed is not None and failed.state == "failed" and failed.error
    assert paused is not None and paused.state == "paused"
    assert dispatched == [("migrate.job", {"job_id": str(restarted.id)})]
    assert engine.reconcile(db) == 0  # cheap and idle now


# --- shared writers -----------------------------------------------------------------------------------------------


def test_mapping_decisions_stick_and_reviews_are_idempotent(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    job = _files_job(db, admin, [("a.m3u", M3U_A)])
    source_id = job.source_id
    assert source_id is not None
    first, second = uuid.uuid4(), uuid.uuid4()
    mapping = mappings.upsert(db, source_id, "track", "src-1", dest_type="track", dest_id=first, state="high",
                              confidence=0.91, method="metadata")  # fmt: skip
    mappings.decide(db, mapping, "rejected", by=admin, note="wrong version")
    again = mappings.upsert(db, source_id, "track", "src-1", dest_type="track", dest_id=second, state="exact",
                            method="isrc", source_hash="h2")  # fmt: skip
    db.refresh(again)
    assert (again.decision, again.state, again.dest_id, again.source_hash) == (
        "rejected",
        "rejected",
        None,
        "h2",
    )
    assert again.details["rejected"] == [{"dest_type": "track", "dest_id": str(first)}]
    assert mappings.settled(again) and not mappings.skipped(again)

    item = reviews.add(db, job=job, source_id=source_id, owner_id=admin.id, kind="unmatched_recording",
                       source_key="src-2", category="playlists", payload={"title": "Song"})  # fmt: skip
    same = reviews.add(db, job=job, source_id=source_id, owner_id=admin.id, kind="unmatched_recording",
                       source_key="src-2", payload={"title": "Song (edit)"})  # fmt: skip
    assert item == same and reviews.count_open(db, job_id=job.id) == 1
    row = db.get(MigrationReviewItem, item)
    assert row is not None
    db.refresh(row)
    assert row.payload == {"title": "Song (edit)"} and row.actions == ["skip", "defer"]
    with pytest.raises(ValueError, match="unknown review kind"):
        reviews.add(db, job=job, source_id=source_id, owner_id=admin.id, kind="nonsense", source_key="x")

    entry = journal.record(db, job, "updated", "tracks", first, before={"title": "Old"}, category="metadata")
    assert entry.target_id == str(first) and entry.before == {"title": "Old"}
    with pytest.raises(ValueError, match="needs the previous values"):
        journal.record(db, job, "replaced", "tracks", first)  # replacing needs the previous values
    assert journal.summary(db, job.id) == {"tracks": {"updated": 1}}  # per table and operation
    assert db.scalar(select(func.count()).select_from(MigrationJournalEntry)) == 1


def test_merges_re_key_mappings_and_imported_statistics(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    job = _files_job(db, admin, [("a.m3u", M3U_A)])
    source_id = job.source_id
    assert source_id is not None
    tracks = [Track(title=t, title_normalized=t.lower(), search_text=t.lower()) for t in ("Kept", "Merged")]
    db.add_all(tracks)
    db.flush()
    kept, merged = tracks
    mappings.upsert(db, source_id, "track", "src-1", dest_type="track", dest_id=merged.id, state="exact")
    db.add(ImportedPlayStatistic(user_id=admin.id, source_id=source_id, source_key="src-1", track_id=merged.id,
                                 play_count=12))  # fmt: skip
    db.flush()
    merges.on_track_merge(db, merged.id, kept.id)
    db.expire_all()
    assert mappings.get(db, source_id, "track", "src-1").dest_id == kept.id  # type: ignore[union-attr]
    stat = db.scalar(select(ImportedPlayStatistic))
    assert stat is not None and stat.track_id == kept.id and stat.play_count == 12


def test_cleanup_expires_uploads_and_drops_old_previews(client: TestClient, db: Session) -> None:
    from sonara.worker import tasks_migrate

    # nothing migrated yet: no temporary folder, and no files earlier tests left in the uploads and exports folders
    # (the cleanup also sweeps those, so their presence alone is work to do)
    for folder in (cleanup.temp_dir(), uploads.uploads_dir(), cleanup._exports_dir()):
        shutil.rmtree(folder, ignore_errors=True)
    assert tasks_migrate.cleanup.run() == {
        "skipped": "nothing_to_do"
    }  # one lookup while nothing was migrated
    complete_setup(client)
    admin = _user(db)
    stale = _upload(db, admin, "old.m3u", M3U_A)
    path = uploads.path_of(stale)
    stale.expires_at = utcnow() - timedelta(hours=1)
    job = _files_job(db, admin, [("kept.m3u", M3U_A)])
    job.state, job.finished_at, job.preview = "cancelled", utcnow() - timedelta(days=40), {"categories": {}}
    leftover = cleanup.job_temp_dir(uuid.uuid4())
    db.commit()

    result = cleanup.run(db, now=utcnow() + timedelta(hours=1))
    assert (result["uploads_expired"], result["previews_dropped"], result["exports_expired"]) == (
        1,
        1,
        0,
    )  # exports are built (MP): none was due
    assert result["temp_removed"] == 0 and leftover.is_dir()  # younger than the retention
    db.commit()
    db.expire_all()
    assert db.get(MigrationUpload, stale.id).state == "expired" and not path.exists()  # type: ignore[union-attr]
    assert db.get(MigrationJob, job.id).preview is None  # type: ignore[union-attr]
    assert cleanup.run(db, now=utcnow() + timedelta(days=30))["temp_removed"] >= 1
    assert not leftover.exists()


# --- the migration context ----------------------------------------------------------------------------------------


@pytest.fixture
def listened(monkeypatch: pytest.MonkeyPatch) -> None:
    """Flow listens to the events used here and something subscribes to them (no real workflow needed)."""
    from sonara.services import hooks
    from sonara.services.flow import intake

    types = frozenset({"playlist.created", "track.liked", "migration.completed"})
    monkeypatch.setattr(intake, "listened_types", lambda db: types)
    monkeypatch.setattr(hooks, "_subscribed_types", lambda db: types)
    monkeypatch.setattr(hooks, "_module_targets", lambda db, event_type, user_id: [])
    monkeypatch.setattr(hooks, "_webhook_targets", lambda db, event_type, user_id: [])


def _context(job_id: uuid.UUID, policy: str, workflows: tuple[uuid.UUID, ...] = ()) -> Any:
    from sonara.services.flow.context import MigrationContext

    return MigrationContext(job_id=job_id, policy=policy, workflow_ids=workflows)


def test_events_inside_a_migration_follow_its_automation_policy(db_clean: None, listened: None) -> None:
    from sonara.db.session import get_sessionmaker
    from sonara.services import hooks

    job_id, workflow = uuid.uuid4(), uuid.uuid4()
    db = get_sessionmaker()()
    try:
        with mctx.inside(_context(job_id, "suppress")) as ctx:
            hooks.emit(db, "playlist.created", {"playlist_id": str(uuid.uuid4())})
            hooks.emit(
                db, "migration.completed", {"job_id": str(job_id)}
            )  # about the job itself: always passes
        assert ctx.suppressed == {"playlist.created": 1}  # counted once although Flow and hooks both held it
        rows = db.scalars(select(FlowEvent)).all()
        assert [r.event_type for r in rows] == ["migration.completed"] and "migration" not in rows[0].payload

        with mctx.inside(_context(job_id, "allow_selected", (workflow,))):
            hooks.emit(db, "track.liked", {"track_id": str(uuid.uuid4())})
        liked = db.scalar(select(FlowEvent).where(FlowEvent.event_type == "track.liked"))
        assert liked is not None
        assert liked.payload["migration"]["job_id"] == str(job_id)
        assert liked.payload["migration"]["workflow_ids"] == [str(workflow)]

        with mctx.inside(_context(job_id, "allow_all")) as ctx, mctx.historical():
            hooks.emit(db, "playlist.created", {"playlist_id": str(uuid.uuid4())})
        assert ctx.suppressed == {"playlist.created": 1}  # imported history never reaches automation
        assert db.scalar(select(func.count()).select_from(FlowEvent)) == 2

        with mctx.inside(_context(job_id, "allow_all")):
            hooks.emit(db, "playlist.created", {"playlist_id": str(uuid.uuid4())})
        marked = db.scalars(select(FlowEvent).where(FlowEvent.event_type == "playlist.created")).all()
        assert len(marked) == 1 and marked[0].payload["migration"] == {"job_id": str(job_id), "historical": False,
                                                                       "bulk": True}  # fmt: skip
        db.rollback()
    finally:
        db.close()


# --- migration 0077 on existing data ------------------------------------------------------------------------------


def _migrate(target: str) -> None:
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, target)


@pytest.fixture
def at_0076(migrated_db: str, db_clean: None) -> Iterator[None]:
    _migrate("0076")
    try:
        yield
    finally:
        upgrade_to_head()


def test_migration_keeps_existing_data_both_ways(at_0076: None) -> None:
    engine_ = get_engine()
    user, track = uuid.uuid4(), uuid.uuid4()
    with engine_.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, display_name, password_hash) VALUES (:id, 'fan', 'Fan', 'x')"),
                     {"id": user})  # fmt: skip
        conn.execute(text("INSERT INTO tracks (id, title, title_normalized, search_text) VALUES (:id, 'T', 't', 't')"),
                     {"id": track})  # fmt: skip
        conn.execute(text("INSERT INTO listening_events (id, user_id, track_id, client_event_id, started_at, played_ms) "
                          "VALUES (:id, :u, :t, 'e1', now(), 1000)"), {"id": uuid.uuid4(), "u": user, "t": track})  # fmt: skip
        conn.execute(text("INSERT INTO user_track_statistics (user_id, track_id, play_count, total_listened_ms) "
                          "VALUES (:u, :t, 3, 2000000000)"), {"u": user, "t": track})  # fmt: skip
    upgrade_to_head()
    with engine_.begin() as conn:
        event = conn.execute(
            text("SELECT origin, migration_job_id, time_precision FROM listening_events")
        ).one()
        assert tuple(event) == (None, None, None)  # existing plays stay as they were
        conn.execute(text("UPDATE user_track_statistics SET total_listened_ms = 5000000000"))  # past 2^31 now
        assert (
            conn.execute(text("SELECT count(*) FROM permissions WHERE code LIKE 'migration.%'")).scalar() == 2
        )
        conn.execute(text("INSERT INTO notifications (id, user_id, category, title, body) "
                          "VALUES (:id, :u, 'migration', 'Done', 'Done')"), {"id": uuid.uuid4(), "u": user})  # fmt: skip
        conn.execute(text("INSERT INTO library_scans (id, kind, state, trigger) VALUES (:id, 'full', 'completed', 'migration')"),
                     {"id": uuid.uuid4()})  # fmt: skip
    _migrate("0076")
    with engine_.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM listening_events")).scalar() == 1
        assert (
            conn.execute(text("SELECT total_listened_ms FROM user_track_statistics")).scalar() == 2147483647
        )
        assert (
            conn.execute(text("SELECT count(*) FROM notifications WHERE category = 'migration'")).scalar()
            == 0
        )
        assert conn.execute(text("SELECT trigger FROM library_scans")).scalar() == "manual"
        assert (
            conn.execute(text("SELECT count(*) FROM permissions WHERE code LIKE 'migration.%'")).scalar() == 0
        )
        assert conn.execute(text("SELECT to_regclass('migration_jobs')")).scalar() is None
