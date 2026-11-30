"""Helpers for the Sonara Storage jobs tests: a small scanned library, locations, and running jobs in-process (the
tasks a job would send are captured by the ``dispatched`` fixture, so tests call the services directly)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AudioFile, LibraryRoot, LibraryScan, StorageLocation, Track
from sonara.services.library import scanner
from sonara.services.storage.jobs import migration, replication
from tests.audio import make_mp3
from tests.helpers import ApiClient

API = "/api/v1/storage"


def library(admin: ApiClient, db: Session, folder: Path, songs: list[dict[str, Any]], *, name: str | None = None,
            managed: bool = True, read_only: bool = False) -> LibraryRoot:  # fmt: skip
    """A scanned local library of small MP3s (``songs``: ``{"file", "title", "artist", "album", "genre"}``)."""
    folder.mkdir(parents=True, exist_ok=True)
    for song in songs:
        make_mp3(folder / song["file"], title=song.get("title", song["file"]), artist=song.get("artist", "Artist"),
                 album=song.get("album", "Album"), genre=song.get("genre"), seconds=song.get("seconds", 1.0))  # fmt: skip
    body = {"name": name or f"Music {uuid.uuid4().hex[:6]}", "path": str(folder), "managed": managed,
            "read_only": read_only, "create": True}  # fmt: skip
    r = admin.post("/api/v1/library/roots", json=body)
    assert r.status_code == 201, r.text
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    db.expire_all()
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    assert len(files(db, root)) == len(songs)
    return root


def files(db: Session, root: LibraryRoot) -> list[AudioFile]:
    db.expire_all()
    return list(db.scalars(select(AudioFile).where(AudioFile.library_root_id == root.id)
                           .order_by(AudioFile.relative_path)))  # fmt: skip


def location(db: Session, location_id: str | uuid.UUID) -> StorageLocation:
    db.expire_all()
    found = db.get(StorageLocation, uuid.UUID(str(location_id)))
    assert found is not None
    return found


def track_of(db: Session, audio: AudioFile) -> Track:
    track = db.get(Track, audio.track_id)
    assert track is not None
    return track


def migrate(admin: ApiClient, db: Session, body: dict[str, Any], *, start: bool = True, run: bool = True
            ) -> dict[str, Any]:  # fmt: skip
    """``POST /storage/migrations``, then the estimate, ``start`` and the worker, in-process."""
    r = admin.post(f"{API}/migrations", json=body)
    assert r.status_code == 201, r.text
    job_id = r.json()["id"]
    assert r.json()["state"] == "estimating"
    migration.estimate(uuid.UUID(job_id))
    if start:
        r = admin.post(f"{API}/migrations/{job_id}/start")
        assert r.status_code == 200, r.text
        if run:
            migration.run(uuid.UUID(job_id))
    db.expire_all()
    return dict(admin.get(f"{API}/migrations/{job_id}").json())


def replicate(admin: ApiClient, db: Session, body: dict[str, Any], *, run: bool = True) -> dict[str, Any]:
    r = admin.post(f"{API}/replications", json=body)
    assert r.status_code == 201, r.text
    job_id = r.json()["id"]
    replication.estimate(uuid.UUID(job_id))
    r = admin.post(f"{API}/replications/{job_id}/start")
    assert r.status_code == 200, r.text
    if run:
        replication.run(uuid.UUID(job_id))
    db.expire_all()
    return dict(admin.get(f"{API}/replications/{job_id}").json())


def items(admin: ApiClient, kind: str, job_id: str) -> list[dict[str, Any]]:
    r = admin.get(f"{API}/{kind}/{job_id}/items")
    assert r.status_code == 200, r.text
    return list(r.json()["items"])
