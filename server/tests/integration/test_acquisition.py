from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, DownloadJob, ImportBatch, LibraryScan
from sonara.providers.acquisition import registry, youtube
from sonara.providers.acquisition.base import (
    AcquisitionError,
    CollectionInfo,
    MediaInfo,
    Progress,
    ProgressSink,
    SourceRef,
)
from sonara.services import acquisition
from sonara.services.imports import service as import_service
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration

V1, V2, V3 = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"
CHANNEL = "UC" + "x" * 22
PLAYLIST = "PLtestplaylist123"


class FakeProvider:
    id = "youtube"
    name = "Fake YouTube"

    def __init__(self) -> None:
        self.media: dict[str, MediaInfo] = {}
        self.errors: dict[str, AcquisitionError] = {}
        self.collection: CollectionInfo | None = None
        self.on_acquire: Any = None
        self.acquired: list[str] = []

    def add(self, video_id: str, title: str, uploader: str = "Fake Channel", **kw: Any) -> None:
        self.media[video_id] = MediaInfo(ref=youtube.video(video_id), title=title, uploader=uploader,
                                         channel_id=kw.pop("channel_id", CHANNEL), duration_s=kw.pop("duration_s", 200), **kw)  # fmt: skip

    def parse(self, url: str) -> SourceRef:
        return youtube.parse_source(url)

    def describe(self, ref: SourceRef) -> MediaInfo:
        if ref.id in self.errors:
            raise self.errors[ref.id]
        return self.media[ref.id]

    def enumerate(self, ref: SourceRef, *, limit: int) -> CollectionInfo:
        assert self.collection is not None
        return self.collection

    def acquire(self, ref: SourceRef, workdir: Path, progress: ProgressSink, *, max_bytes: int) -> Path:
        self.acquired.append(ref.id)
        if self.on_acquire:
            self.on_acquire(ref, progress)
        if not progress(Progress(downloaded_bytes=10, total_bytes=100, speed_bps=50.0, eta_s=2)):
            raise AcquisitionError("Cancelled.", "cancelled")
        info = self.media[ref.id]
        return make_mp3(workdir / f"{ref.id}.mp3", title=None, artist=None, album=None, track=None, year=None,
                        seconds=info.duration_s or 60)  # fmt: skip

    def health(self) -> dict[str, object]:
        return {"provider": "youtube", "status": "ok", "yt_dlp_version": "fake"}


@pytest.fixture
def fake() -> Iterator[FakeProvider]:
    provider = FakeProvider()
    registry.reset()
    registry.register(provider)
    yield provider
    registry.reset()


@pytest.fixture
def setup(client: TestClient, music_dir: Path, db: Session, fake: FakeProvider) -> dict[str, Any]:
    managed = music_dir / "Managed"
    existing = music_dir / "Existing"
    make_mp3(existing / "m83.mp3", title="Midnight City", artist="M83", album="Hurry Up", seconds=200)
    admin = complete_setup(client)
    assert (
        admin.post(
            "/api/v1/library/roots", json={"name": "Existing", "path": str(existing), "read_only": True}
        ).status_code
        == 201
    )
    r = admin.post(
        "/api/v1/library/roots",
        json={"name": "Managed", "path": str(managed), "managed": True, "create": True},
    )
    assert r.status_code == 201, r.text
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    return {"admin": admin, "managed": managed}


def grant(api: ApiClient, scope: str, url: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"scope_type": scope, "url": url, "label": scope}
    if scope == "provider":
        body["confirm_all"] = True
    r = api.post("/api/v1/acquisition/sources", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def run_jobs(db: Session) -> list[str]:
    db.expire_all()
    ids = list(
        db.scalars(
            select(DownloadJob.id).where(DownloadJob.state == "queued").order_by(DownloadJob.created_at)
        )
    )
    return [acquisition.run(i, "test") for i in ids]


def test_unauthorized_source_is_refused(setup: dict[str, Any], fake: FakeProvider) -> None:
    fake.add(V1, "Artist - Song")
    r = setup["admin"].post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"})
    assert r.status_code == 403
    assert r.json()["error"]["details"]["reason"] == "not_authorized"
    bad = setup["admin"].post("/api/v1/downloads", json={"url": "https://example.com/x.mp3"})
    assert bad.status_code == 422


def test_full_pipeline_organizes_and_catalogs(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                              dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Nova Lines - Neon Rain (Official Video)", uploader="NovaLinesVEVO")
    grant(admin, "video", f"https://www.youtube.com/watch?v={V1}")
    pl = admin.post("/api/v1/playlists", json={"name": "Downloads"}).json()
    r = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}", "playlist_id": pl["id"]})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["state"] == "queued"  # admins hold acquisition.approve
    assert ("acquisition.run", {"job_id": job["id"]}) in dispatched

    assert run_jobs(db) == ["completed"]
    done = admin.get(f"/api/v1/downloads/{job['id']}").json()
    assert done["state"] == "completed"
    assert (done["artist"], done["title"]) == ("Nova Lines", "Neon Rain")
    target = setup["managed"] / "Nova Lines" / "Singles" / "Neon Rain.mp3"
    assert target.is_file(), "file is organized with the library template"
    track = admin.get(f"/api/v1/tracks/{done['result_track_id']}").json()
    assert track["title"] == "Neon Rain"
    assert [a["name"] for a in track["artists"]] == ["Nova Lines"]
    entries = admin.get(f"/api/v1/playlists/{pl['id']}/entries").json()["items"]
    assert [e["track"]["title"] for e in entries] == ["Neon Rain"]
    db.expire_all()
    audio = db.scalar(select(AudioFile).where(AudioFile.source_key == f"youtube:video:{V1}"))
    assert audio is not None
    assert audio.acquired_at is not None
    assert not any((Path(str(target.parent.parent.parent)).parent / "downloads").glob("**/*"))

    # The same item is never acquired twice.
    again = admin.post("/api/v1/downloads", json={"url": f"https://www.youtube.com/watch?v={V1}"}).json()
    assert again["state"] == "skipped"
    assert again["message"] == "Already in your library."
    assert fake.acquired == [V1]


def test_duplicate_requests_share_the_active_job(setup: dict[str, Any], fake: FakeProvider) -> None:
    fake.add(V1, "A - B")
    grant(setup["admin"], "video", f"https://youtu.be/{V1}")
    first = setup["admin"].post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    second = (
        setup["admin"]
        .post("/api/v1/downloads", json={"url": f"https://music.youtube.com/watch?v={V1}"})
        .json()
    )
    assert first["id"] == second["id"]


def test_channel_grant_is_checked_after_resolving(
    setup: dict[str, Any], fake: FakeProvider, db: Session
) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "channel", f"https://www.youtube.com/channel/{CHANNEL}")
    fake.add(V1, "Good - Song")  # on the granted channel
    fake.add(V2, "Other - Song", channel_id="UC" + "y" * 22)
    admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"})
    j2 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"}).json()
    assert sorted(run_jobs(db)) == ["completed", "failed"]
    failed = admin.get(f"/api/v1/downloads/{j2['id']}").json()
    assert failed["failure_kind"] == "policy"
    assert "not authorized" in failed["message"]


def test_unavailable_vs_transient_failures(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Private")
    fake.errors[V1] = AcquisitionError("Unavailable: Private video", "unavailable")
    fake.add(V2, "A - Flaky")
    fake.errors[V2] = AcquisitionError("Temporary problem: timed out", "transient")
    j1 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    j2 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"}).json()
    assert sorted(run_jobs(db)) == ["failed", "retrying"]
    unavailable = admin.get(f"/api/v1/downloads/{j1['id']}").json()
    assert (unavailable["state"], unavailable["failure_kind"]) == ("failed", "unavailable")
    flaky = admin.get(f"/api/v1/downloads/{j2['id']}").json()
    assert (flaky["state"], flaky["attempts"]) == ("queued", 1)
    assert flaky["next_attempt_at"] is not None
    # Not due yet: a worker picking it up again leaves it alone.
    assert acquisition.run(uuid.UUID(j2["id"])) == "skipped"
    job = db.get(DownloadJob, uuid.UUID(j2["id"]))
    assert job is not None
    for _ in range(3):
        job.next_attempt_at = utcnow() - timedelta(seconds=1)
        db.commit()
        acquisition.run(job.id)
        db.refresh(job)
    assert (job.state, job.failure_kind, job.attempts) == ("failed", "transient", 4)
    retried = admin.post(f"/api/v1/downloads/{j2['id']}/retry").json()
    assert (retried["state"], retried["attempts"]) == ("queued", 0)


def test_policy_limits_and_cancellation(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Too Long", duration_s=4 * 3600)
    fake.add(V2, "A - Cancel Me")
    j1 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    j2 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"}).json()

    def cancel_midway(ref: SourceRef, progress: ProgressSink) -> None:
        admin.post(f"/api/v1/downloads/{j2['id']}/cancel")

    fake.on_acquire = cancel_midway
    run_jobs(db)
    assert admin.get(f"/api/v1/downloads/{j1['id']}").json()["failure_kind"] == "policy"
    cancelled = admin.get(f"/api/v1/downloads/{j2['id']}").json()
    assert cancelled["state"] == "cancelled"
    assert not list(setup["managed"].rglob("*.mp3"))


def test_disk_space_and_concurrency_guards(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Song")
    cfg = admin.get("/api/v1/settings/acquisition").json()
    admin.put("/api/v1/settings/acquisition", json={**cfg, "min_free_space_gb": 10_000})
    job = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    assert run_jobs(db) == ["deferred"]
    waiting = admin.get(f"/api/v1/downloads/{job['id']}").json()
    assert (waiting["state"], waiting["failure_kind"], waiting["attempts"]) == ("queued", "disk_full", 0)
    assert "disk space" in waiting["message"]

    admin.put("/api/v1/settings/acquisition", json={**cfg, "min_free_space_gb": 0})
    row = db.get(DownloadJob, uuid.UUID(job["id"]))
    assert row is not None
    row.next_attempt_at = None
    blocker = DownloadJob(job_key="busy", state="downloading", provider="youtube", source_kind="video",
                          source_id=V3, source_url=f"https://www.youtube.com/watch?v={V3}", heartbeat_at=utcnow())  # fmt: skip
    db.add(blocker)
    background = admin.get("/api/v1/settings/background").json()
    admin.put("/api/v1/settings/background", json={**background, "download_concurrency": 1})
    db.commit()
    assert acquisition.run(row.id) == "deferred"


def test_pause_resume_and_approval(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Song")
    # A system/subscription request (no approving user) waits for approval.
    result = acquisition.request(db, None, f"https://youtu.be/{V1}")
    db.commit()
    assert result.job.state == "awaiting_approval"
    status = admin.post("/api/v1/downloads/pause").json()
    assert status["paused"] is True
    approved = admin.post(f"/api/v1/downloads/{result.job.id}/approve").json()
    assert approved["state"] == "queued"
    assert run_jobs(db) == ["paused"]
    assert admin.post("/api/v1/downloads/resume").json()["paused"] is False
    assert run_jobs(db) == ["completed"]
    listing = admin.get("/api/v1/downloads").json()
    assert listing["counts"]["completed"] == 1
    assert admin.post("/api/v1/downloads/clear").status_code == 204
    assert admin.get("/api/v1/downloads").json()["items"] == []


def test_youtube_playlist_import_and_acquire(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Midnight City", uploader="M83 - Topic", artist="M83", track="Midnight City", duration_s=200)
    fake.add(V2, "Nova Lines - Afterglow", uploader="Nova Lines")
    fake.add(V3, "Kestrel - Low Tide (Official Audio)", uploader="Kestrel")
    fake.collection = CollectionInfo(ref=youtube.playlist(PLAYLIST), title="Fresh Finds", uploader="Me",
                                     entries=[fake.media[V1], fake.media[V2], fake.media[V3]])  # fmt: skip
    r = admin.post(
        "/api/v1/imports/youtube", json={"url": f"https://www.youtube.com/playlist?list={PLAYLIST}"}
    )
    assert r.status_code == 201, r.text
    batch = r.json()
    assert batch["source_type"] == "youtube"
    db.expire_all()
    for batch_id in list(db.scalars(select(ImportBatch.id).where(ImportBatch.state == "queued"))):
        import_service.run_matching(batch_id)
    info = admin.get(f"/api/v1/imports/{batch['id']}").json()
    assert (info["matched"], info["unmatched"]) == (1, 2)  # Midnight City is already in the library

    refused = admin.post(f"/api/v1/imports/{batch['id']}/acquire", json={"all_unmatched": True}).json()
    assert refused["not_authorized"] == 2
    grant(admin, "playlist", f"https://www.youtube.com/playlist?list={PLAYLIST}")
    queued = admin.post(f"/api/v1/imports/{batch['id']}/acquire", json={"all_unmatched": True}).json()
    assert queued["queued"] == 2
    applied = admin.post(f"/api/v1/imports/{batch['id']}/apply", json={}).json()
    assert run_jobs(db) == ["completed", "completed"]
    slots = admin.get(f"/api/v1/playlists/{applied['playlist']['id']}/entries").json()["items"]
    assert [s["track"]["title"] for s in slots] == ["Midnight City", "Afterglow", "Low Tide"]
    rows = admin.get(f"/api/v1/imports/{batch['id']}/entries").json()["items"]
    assert [r["decision"] for r in rows] == ["auto", "acquired", "acquired"]


def test_reconciler_requeues_stale_jobs(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                        dispatched: list[Any]) -> None:  # fmt: skip
    grant(setup["admin"], "provider")
    fake.add(V1, "A - B")
    job = setup["admin"].post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    row = db.get(DownloadJob, uuid.UUID(job["id"]))
    assert row is not None
    row.state, row.heartbeat_at, row.attempts = "downloading", utcnow() - timedelta(hours=1), 1
    db.commit()
    dispatched.clear()
    assert acquisition.reconcile(db) >= 1
    db.commit()
    db.refresh(row)
    assert row.state == "queued"
    assert ("acquisition.run", {"job_id": job["id"]}) in dispatched


def test_status_and_permissions(app: Any, setup: dict[str, Any]) -> None:
    from tests.helpers import login

    status = setup["admin"].get("/api/v1/acquisition/status").json()
    assert status["destination"] == "Managed"
    assert status["providers"][0]["status"] == "ok"
    needs_confirm = setup["admin"].post("/api/v1/acquisition/sources", json={"scope_type": "provider"})
    assert needs_confirm.status_code == 422
    setup["admin"].post(
        "/api/v1/users", json={"username": "user1", "password": "user1-password", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        user = login(c, "user1", "user1-password")
        assert user.get("/api/v1/downloads").status_code == 403
        assert (
            user.post(
                "/api/v1/acquisition/sources", json={"scope_type": "provider", "confirm_all": True}
            ).status_code
            == 403
        )
