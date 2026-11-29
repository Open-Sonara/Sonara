"""Sonara Flow library actions: metadata edits that respect locks, genres, tags, the review queue, scans of a library
or one folder, organizing and moving files between managed libraries, the Inbox quarantine, dry runs, permissions
and scopes."""

from __future__ import annotations

import shutil
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AudioFile, Genre, InboxItem, InboxRun, LibraryScan, Track, TrackEnrichment
from sonara.services.metadata import history
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import (
    FLOW,
    action_graph,
    build_library,
    dry_run,
    make_user,
    one_action,
    run_scans,
)
from tests.integration.flow_helpers import create, graph, node, run, steps

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _track(db: Session, track_id: str) -> Track:
    db.expire_all()
    found = db.get(Track, uuid.UUID(track_id))
    assert found is not None
    return found


def test_metadata_actions_respect_locks(
    admin: ApiClient, db: Session, music_dir: Path, dispatched: list[Any]
) -> None:
    lib = build_library(admin, db, music_dir)
    alpha = lib["tracks"]["Alpha"]["id"]
    rock = db.scalar(select(Genre.id).where(Genre.slug == "rock"))
    assert rock is not None
    g = graph(
        [
            node("start", "trigger.manual", entity="track"),
            node(
                "edit",
                "action.library.update_metadata",
                changes={"year": "1999", "composer": "{{track.artist}}"},
            ),
            node("genre", "action.library.assign_genre", genre_id=str(rock)),
            node("tag", "action.library.add_tag", tag="Workout"),
            node("lock", "action.library.lock_metadata", fields=["title"]),
            node("review", "action.library.flag_review"),
        ],
        [("start", "edit"), ("edit", "genre"), ("genre", "tag"), ("tag", "lock"), ("lock", "review")],
    )
    wf = create(admin, g)
    ex = run(admin, wf["id"], dispatched, entity_type="track", entity_id=alpha)
    assert ex["state"] == "completed", ex
    by = steps(ex)
    assert by["edit"]["output"] == {"changed": ["composer", "year"], "skipped_locked": []}
    assert by["genre"]["output"]["changed"] is True and by["genre"]["output"]["genres"] == ["Rock"]
    assert by["tag"]["output"]["tag"]["name"] == "Workout" and by["tag"]["output"]["tracks"] == 1
    assert by["lock"]["output"] == {"locked": ["title"], "already": []}
    track = _track(db, alpha)
    assert track.release_year == 1999 and track.composer == "Band A"
    locked = history.locked_fields(db, "track", track.id)
    assert {"year", "composer", "genres", "title"} <= locked  # edits lock their fields, as in the editor
    state = db.get(TrackEnrichment, (track.id, "musicbrainz"))
    assert state is not None and state.status == "review"
    tags = admin.get(f"/api/v1/tracks/{alpha}/metadata").json()["fields"]["tags"]["value"]
    assert [t["name"] for t in tags] == ["Workout"]

    # locked fields are left alone (reported), unless the step may change them
    step = one_action(admin, dispatched, "action.library.update_metadata", track_id=alpha,
                      changes={"year": 2001, "title": "Alpha (Live)", "disc_number": 2})  # fmt: skip
    assert step["state"] == "completed", step
    assert step["output"] == {"changed": ["disc_number"], "skipped_locked": ["year", "title"]}
    track = _track(db, alpha)
    assert track.release_year == 1999 and track.title == "Alpha" and track.disc_number == 2
    step = one_action(admin, dispatched, "action.library.assign_genre", track_id=alpha, genre_id=str(rock),
                      mode="remove")  # fmt: skip
    assert step["output"]["skipped"] == "locked" and step["output"]["genres"] == ["Rock"]
    step = one_action(admin, dispatched, "action.library.update_metadata", track_id=alpha, changes={"year": 2001},
                      change_locked=True)  # fmt: skip
    assert step["output"]["changed"] == ["year"] and _track(db, alpha).release_year == 2001

    # tags come off again; unknown fields are refused when publishing
    step = one_action(admin, dispatched, "action.library.remove_tag", track_id=alpha, tag="workout")
    assert step["output"]["tracks"] == 1
    assert admin.get(f"/api/v1/tracks/{alpha}/metadata").json()["fields"]["tags"]["value"] == []
    wf = create(admin, action_graph("action.library.update_metadata", track_id=alpha, changes={"bpm": 120}),
                publish=False, enable=False)  # fmt: skip
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/publish")
    assert r.status_code == 422 and "bpm" in r.text


def test_dry_runs_permissions_and_scopes(admin: ApiClient, client: TestClient, db: Session, music_dir: Path,
                                         dispatched: list[Any]) -> None:  # fmt: skip
    lib = build_library(admin, db, music_dir)
    bravo = lib["tracks"]["Bravo"]["id"]
    step = dry_run(admin, dispatched, "action.library.update_metadata", track_id=bravo,
                   changes={"title": "Changed", "artists": "X, Y"})  # fmt: skip
    assert step["state"] == "completed" and step["simulated"] is True
    assert step["output"]["would"] == "Change title, artists on “Bravo”"
    step = dry_run(admin, dispatched, "action.library.add_tag", track_id=bravo, tag="Calm")
    assert step["output"]["would"] == "Tag “Bravo” with “Calm”"
    track = _track(db, bravo)
    assert track.title == "Bravo" and not history.locked_fields(db, "track", track.id)
    assert admin.get(f"/api/v1/tracks/{bravo}/metadata").json()["fields"]["tags"]["value"] == []

    # a person without metadata.edit: the step fails with permission_missing
    alice, _ = make_user(admin, client, "alice")
    step = one_action(alice, dispatched, "action.library.add_tag", track_id=bravo, tag="Mine")
    assert step["state"] == "failed" and step["error"]["code"] == "permission_missing"

    # server-wide actions are system-only: a personal workflow can't publish them
    for type_name, config in (("action.library.scan", {}), ("action.library.organize", {"track_id": bravo}),
                              ("action.library.quarantine", {"item_id": str(uuid.uuid4())})):  # fmt: skip
        wf = create(admin, action_graph(type_name, **config), publish=False, enable=False)
        r = admin.post(f"{FLOW}/workflows/{wf['id']}/publish")
        assert r.status_code == 422, (type_name, r.text)


def test_scans_of_libraries_and_folders(
    admin: ApiClient, db: Session, music_dir: Path, dispatched: list[Any]
) -> None:
    lib = build_library(admin, db, music_dir)
    root = lib["root"]["id"]
    step = one_action(admin, dispatched, "action.library.scan", scope="system", kind="full")
    assert step["state"] == "completed" and step["output"]["created"] is True
    scan = db.get(LibraryScan, uuid.UUID(step["output"]["scan_id"]))
    assert (
        scan is not None
        and scan.trigger == "automation"
        and scan.kind == "full"
        and scan.library_root_id is None
    )
    run_scans(db)

    # a folder's scan reads only that folder: a removed file elsewhere isn't marked missing
    (music_dir / "B" / "01.mp3").unlink()
    make_mp3(music_dir / "A" / "04.mp3", title="Foxtrot", artist="Band A", album="First", track="4/4")
    step = one_action(
        admin, dispatched, "action.library.scan_folder", scope="system", root_id=root, sub_path="A/"
    )
    assert step["state"] == "completed" and step["output"]["sub_path"] == "A"
    run_scans(db)
    db.expire_all()
    statuses = {a.relative_path: a.status for a in db.scalars(select(AudioFile))}
    assert statuses["A/04.mp3"] == "present" and statuses["B/01.mp3"] == "present"
    assert admin.get("/api/v1/library/scans").json()["items"][0]["sub_path"] == "A"
    for bad in ("../outside", "Nope"):
        step = one_action(admin, dispatched, "action.library.scan_folder", scope="system", root_id=root,
                          sub_path=bad)  # fmt: skip
        assert step["state"] == "failed" and step["error"]["code"] == "path_not_allowed", step


def test_organize_and_move_between_managed_libraries(admin: ApiClient, db: Session, music_dir: Path,
                                                     music_base: Path, dispatched: list[Any]) -> None:  # fmt: skip
    lib = build_library(admin, db, music_dir, managed=True)
    alpha, bravo = lib["tracks"]["Alpha"]["id"], lib["tracks"]["Bravo"]["id"]
    step = dry_run(admin, dispatched, "action.library.organize", scope="system", track_id=alpha)
    assert step["output"]["would"] == "Move “Alpha” from Music/A/01.mp3 to Music/Band A/First/01 - Alpha.mp3"
    assert (music_dir / "A" / "01.mp3").is_file()
    step = one_action(admin, dispatched, "action.library.organize", scope="system", track_id=alpha)
    assert step["state"] == "failed" and step["error"]["code"] == "confirmation_required"
    step = one_action(admin, dispatched, "action.library.organize", scope="system", track_id=alpha,
                      confirm_permanent=True)  # fmt: skip
    assert step["state"] == "completed", step
    assert step["output"]["moved"] is True and step["output"]["to"] == "Music/Band A/First/01 - Alpha.mp3"
    assert not (music_dir / "A" / "01.mp3").exists()
    assert (music_dir / "Band A" / "First" / "01 - Alpha.mp3").is_file()
    db.expire_all()
    audio = db.scalar(select(AudioFile).where(AudioFile.track_id == uuid.UUID(alpha)))
    assert audio is not None and audio.relative_path == "Band A/First/01 - Alpha.mp3"
    step = one_action(admin, dispatched, "action.library.organize", scope="system", track_id=alpha,
                      confirm_permanent=True)  # fmt: skip
    assert step["output"]["moved"] is False

    other, read_only = Path(tempfile.mkdtemp(dir=music_base)), Path(tempfile.mkdtemp(dir=music_base))
    try:
        r = admin.post("/api/v1/library/roots", json={"name": "Archive", "path": str(other), "managed": True})
        assert r.status_code == 201, r.text
        run_scans(db)
        step = one_action(admin, dispatched, "action.library.move", scope="system", track_id=bravo,
                          root_id=r.json()["id"], confirm_permanent=True)  # fmt: skip
        assert step["state"] == "completed", step
        assert (other / "Band A" / "First" / "02 - Bravo.mp3").is_file() and not (
            music_dir / "A" / "02.mp3"
        ).exists()
        db.expire_all()
        moved = db.scalar(select(AudioFile).where(AudioFile.track_id == uuid.UUID(bravo)))
        assert moved is not None and str(moved.library_root_id) == r.json()["id"]
        # read-only libraries are never written to
        ro = admin.post("/api/v1/library/roots", json={"name": "Read only", "path": str(read_only),
                                                       "read_only": True})  # fmt: skip
        assert ro.status_code == 201, ro.text
        step = one_action(admin, dispatched, "action.library.move", scope="system", track_id=bravo,
                          root_id=ro.json()["id"], confirm_permanent=True)  # fmt: skip
        assert (
            step["state"] == "failed"
            and step["error"]["code"] == "conflict"
            and "read-only" in step["error"]["message"]
        )
    finally:
        shutil.rmtree(other, ignore_errors=True)
        shutil.rmtree(read_only, ignore_errors=True)


def test_quarantine_files_the_inbox_left(admin: ApiClient, db: Session, dispatched: list[Any]) -> None:
    from sonara.services.inbox import service as inbox

    folder = inbox.inbox_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "notes.xyz"
    path.write_bytes(b"not audio")
    st = path.stat()
    run_row = InboxRun(trigger="manual", status="completed", started_at=datetime.now(UTC))
    db.add(run_row)
    db.flush()
    item = InboxItem(run_id=run_row.id, source_path="notes.xyz", kind="other", batch="", size_bytes=st.st_size,
                     mtime=datetime.fromtimestamp(st.st_mtime, UTC).replace(microsecond=0), status="skipped",
                     reason="unsupported")  # fmt: skip
    imported = InboxItem(run_id=run_row.id, source_path="song.mp3", kind="audio", batch="", size_bytes=1,
                         mtime=datetime.now(UTC), status="imported")  # fmt: skip
    db.add_all([item, imported])
    db.commit()
    step = one_action(admin, dispatched, "action.library.quarantine", scope="system", item_id=str(imported.id),
                      confirm_permanent=True)  # fmt: skip
    assert step["state"] == "failed" and step["error"]["code"] == "conflict"
    step = one_action(admin, dispatched, "action.library.quarantine", scope="system", item_id=str(item.id),
                      confirm_permanent=True)  # fmt: skip
    assert step["state"] == "completed", step
    assert step["output"]["quarantined"] is True and step["output"]["reason"] == "unsupported"
    assert not path.exists() and (inbox.quarantine_dir() / step["output"]["path"]).is_file()
    db.expire_all()
    assert db.get(InboxItem, item.id).status == "quarantined"  # type: ignore[union-attr]


def test_recognition_analysis_and_enrichment(admin: ApiClient, db: Session, music_dir: Path, dispatched: list[Any],
                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.models import AudioFeatures
    from sonara.services.analysis import service as analysis
    from sonara.services.metadata import enrichment
    from sonara.services.recognition import service as recognition

    lib = build_library(admin, db, music_dir)
    charlie = lib["tracks"]["Charlie"]["id"]

    def recognize(db_: Session, job: Any, cfg: Any) -> Any:
        job.status, job.best_score, job.candidates = "review", 0.7, [{"key": "x", "score": 0.7}]
        return job

    def analyze(db_: Session, track: Track) -> AudioFeatures:
        return AudioFeatures(status="ok", bpm=128.0, musical_key="A", mode="minor", camelot="8A", energy=0.8,
                             danceability=0.7, loudness_lufs=-9.0, duration_ms=63000)  # fmt: skip

    def enrich(db_: Session, track: Track, cfg: Any, *, actor: Any = None) -> TrackEnrichment:
        return TrackEnrichment(track_id=track.id, provider="musicbrainz", status="no_match", score=None)

    monkeypatch.setattr(recognition, "recognize", recognize)
    monkeypatch.setattr(analysis, "analyze_track_now", analyze)
    monkeypatch.setattr(enrichment, "enrich_track", enrich)
    step = one_action(admin, dispatched, "action.library.identify", track_id=charlie)
    assert (
        step["state"] == "completed"
        and step["output"]["status"] == "review"
        and step["output"]["candidates"] == 1
    )
    step = one_action(admin, dispatched, "action.library.identify", track_id=charlie, when="queue")
    assert step["output"]["status"] == "queued" and ("recognition.run", {}) in dispatched
    step = one_action(admin, dispatched, "action.library.analyze", track_id=charlie)
    assert step["output"]["bpm"] == 128.0 and step["output"]["camelot"] == "8A"
    step = one_action(admin, dispatched, "action.library.enrich", track_id=charlie)
    assert step["state"] == "completed" and step["output"]["status"] == "no_match"
