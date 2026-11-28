"""Phase 12: the Sonara Inbox — finding complete files, previews, organizing, quarantine and rollback."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import InboxItem, LibraryScan, Track
from sonara.services.analysis import decode
from sonara.services.analysis import fingerprint as fp
from sonara.services.analysis import service as analysis
from sonara.services.inbox import routing
from sonara.services.inbox import service as inbox
from sonara.services.library import organize, scanner
from sonara.services.settings import InboxSettings, InboxTemplates
from tests.audio import make_flac, make_mp3, png_bytes
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

RNG = np.random.default_rng(23)


def _random() -> np.ndarray:
    return RNG.integers(0, 2**32, 900, dtype=np.uint64).astype(np.uint32)


SONG = _random()


def old(path: Path, seconds: int = 3600) -> Path:
    """Pretend the file finished copying a while ago."""
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))
    return path


def age_all(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_file():
            old(path)


@pytest.fixture
def env(client: TestClient, music_dir: Path, db: Session, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:  # fmt: skip
    monkeypatch.setattr(get_settings(), "inbox_dir", tmp_path / "inbox")
    monkeypatch.setattr(get_settings(), "quarantine_dir", tmp_path / "quarantine")
    (tmp_path / "inbox").mkdir()
    prints: dict[str, np.ndarray] = {"real.mp3": SONG, "track01.mp3": SONG.copy()}
    seen: dict[str, np.ndarray] = {}

    def fake(path: Path) -> tuple[float, np.ndarray]:
        return 4.0, prints[path.name] if path.name in prints else seen.setdefault(str(path), _random())

    monkeypatch.setattr(fp, "fingerprint_file", fake)
    monkeypatch.setattr(fp, "fpcalc_binary", lambda: "fpcalc")
    monkeypatch.setattr(decode, "ffmpeg_binary", lambda: None)
    admin = complete_setup(client)
    main = admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir / "Main"), "managed": True,
                                                      "create": True}).json()  # fmt: skip
    lossless = admin.post("/api/v1/library/roots", json={"name": "Lossless", "path": str(music_dir / "Lossless"),
                                                          "managed": True, "create": True}).json()  # fmt: skip
    current = admin.get("/api/v1/settings/inbox").json()
    assert current["enabled"] is False  # opt-in
    cfg = {**current, "enabled": True, "stable_seconds": 60, "default_root_id": main["id"],
           "rules": [{"name": "Lossless", "priority": 10, "field": "codec", "operator": "equals", "value": "flac",
                      "root_id": lossless["id"]}]}  # fmt: skip
    r = admin.put("/api/v1/settings/inbox", json=cfg)
    assert r.status_code == 200, r.text
    return {"admin": admin, "main": music_dir / "Main", "lossless": music_dir / "Lossless", "inbox": tmp_path / "inbox",
            "quarantine": tmp_path / "quarantine", "cfg": cfg, "main_id": main["id"]}  # fmt: skip


def fill(inbox_root: Path) -> None:
    album = inbox_root / "Band - Album A"
    make_mp3(
        album / "01.mp3",
        title="Song One",
        artist="Band",
        album="Album A",
        track="1/2",
        year="2020",
        seconds=4.0,
    )
    make_mp3(
        album / "02.mp3",
        title="Song Two",
        artist="Band",
        album="Album A",
        track="2/2",
        year="2020",
        seconds=4.5,
    )
    (album / "cover.jpg").write_bytes(png_bytes((10, 20, 30), size=64))
    make_flac(
        inbox_root / "hq" / "x.flac",
        tags={"title": "Clear", "artist": "Hifi", "album": "Pure", "tracknumber": "3"},
    )
    make_mp3(
        inbox_root / "track01.mp3", title=None, artist=None, album=None, track=None, year=None, seconds=4.0
    )
    (inbox_root / "broken.flac").write_bytes(b"not really audio" * 100)
    (inbox_root / "notes.txt").write_text("hello")
    age_all(inbox_root)


def start(admin: ApiClient, dispatched: list[Any], kind: str) -> str:
    r = admin.post(f"/api/v1/inbox/{kind}")
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    assert ("inbox.run", {"run_id": run_id}) in dispatched
    import uuid

    inbox.run_pending(uuid.UUID(run_id))
    return str(run_id)


def items(admin: ApiClient, **params: Any) -> list[dict[str, Any]]:
    return list(admin.get("/api/v1/inbox/items", params={"limit": 200, **params}).json()["items"])


def test_preview_then_import(env: dict[str, Any], db: Session, dispatched: list[Any]) -> None:
    admin, root = env["admin"], env["inbox"]
    fill(root)
    status = admin.get("/api/v1/inbox/status").json()
    assert (
        status["pending"]["ready"] == 5 and status["pending"]["other_files"] == 1 and status["problems"] == []
    )

    # A preview decides everything and changes nothing.
    run_id = start(admin, dispatched, "preview")
    run = admin.get(f"/api/v1/inbox/runs/{run_id}").json()
    assert run["dry_run"] is True and run["status"] == "completed"
    by_name = {i["source_path"]: i for i in items(admin, run_id=run_id)}
    assert by_name["Band - Album A/01.mp3"]["status"] == "planned"
    assert by_name["Band - Album A/01.mp3"]["destination_path"] == "Band/Album A/01 - Song One.mp3"
    assert by_name["hq/x.flac"]["details"]["rule"] == "Lossless"
    assert (by_name["track01.mp3"]["status"], by_name["track01.mp3"]["reason"]) == (
        "quarantined",
        "unknown_recording",
    )
    assert (by_name["broken.flac"]["status"], by_name["broken.flac"]["reason"]) == ("quarantined", "corrupt")
    assert (
        run["usage"]["planned_bytes"] > 0 and run["usage"]["additional_bytes"] == 0
    )  # moves need no extra space
    assert (root / "Band - Album A" / "01.mp3").exists() and not (env["main"] / "Band").exists()

    # The real run moves, catalogs, brings the cover along, quarantines the rest and tidies up.
    run_id = start(admin, dispatched, "run")
    run = admin.get(f"/api/v1/inbox/runs/{run_id}").json()
    assert (run["counts"]["imported"], run["counts"]["quarantined"]) == (3, 2), run
    assert (env["main"] / "Band" / "Album A" / "01 - Song One.mp3").exists()
    assert (env["main"] / "Band" / "Album A" / "cover.jpg").exists()
    assert (env["lossless"] / "Hifi" / "Pure" / "03 - Clear.flac").exists()
    assert not (root / "Band - Album A").exists() and not (root / "hq").exists()  # emptied folders removed
    assert (root / "notes.txt").exists()  # not music: left alone
    quarantined = {i["source_path"]: i for i in items(admin, status="quarantined")}
    assert (env["quarantine"] / "inbox" / quarantined["track01.mp3"]["quarantine_path"]).exists()
    db.expire_all()
    imported = items(admin, run_id=run_id, status="imported")
    track = db.get(Track, imported[0]["track_id"])
    assert track is not None and track.available
    titles = {t.title for t in db.scalars(select(Track))}
    assert {"Song One", "Song Two", "Clear"} <= titles
    notes = admin.get("/api/v1/notifications").json()["items"]
    assert any(n["title"] == "Inbox processed" for n in notes)

    # Nothing new: the scheduled pass doesn't even create a run.
    assert inbox.run_pending() == {"idle": 1}
    previews = [r for r in admin.get("/api/v1/inbox/runs").json()["items"] if r["dry_run"]]
    assert admin.delete(f"/api/v1/inbox/runs/{previews[0]['id']}").status_code == 204
    assert admin.delete(f"/api/v1/inbox/runs/{run_id}").status_code == 409  # real runs stay
    # An exact copy of a library file is a tier 1 duplicate even without fingerprints.
    import shutil

    from sonara.services.analysis import fingerprint as fpmod

    fpmod_binary = fpmod.fpcalc_binary
    try:
        fpmod.fpcalc_binary = lambda: None  # type: ignore[assignment]
        db.execute(text("UPDATE audio_files SET content_hash = NULL"))  # library checksums unknown
        db.commit()
        (root / "again").mkdir()
        shutil.copyfile(env["main"] / "Band" / "Album A" / "02 - Song Two.mp3", root / "again" / "copy.mp3")
        age_all(root / "again")
        inbox.run_pending()
    finally:
        fpmod.fpcalc_binary = fpmod_binary  # type: ignore[assignment]
    copy = next(i for i in items(admin, status="quarantined") if i["source_path"] == "again/copy.mp3")
    assert copy["reason"] == "duplicate" and copy["details"]["duplicate_tier"] == 1


def test_quarantine_retry_restore_delete(env: dict[str, Any], dispatched: list[Any]) -> None:
    admin, root = env["admin"], env["inbox"]
    fill(root)
    start(admin, dispatched, "run")
    quarantined = {i["source_path"]: i for i in items(admin, status="quarantined")}

    # Retry with the details a person knows.
    unknown = quarantined["track01.mp3"]
    r = admin.post(
        f"/api/v1/inbox/items/{unknown['id']}/retry", json={"title": "Found It", "artist": "Someone"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "imported" and r.json()["details"]["source"] == "person"
    assert (env["main"] / "Someone" / "Singles" / "Found It.mp3").exists()
    assert not (env["quarantine"] / "inbox" / unknown["quarantine_path"]).exists()

    # Retrying a corrupt file keeps it in quarantine; restore puts it back; delete removes it for good.
    broken = quarantined["broken.flac"]
    assert admin.post(f"/api/v1/inbox/items/{broken['id']}/retry", json={}).json()["status"] == "quarantined"
    assert admin.post(f"/api/v1/inbox/items/{broken['id']}/restore").json()["status"] == "restored"
    assert (root / "broken.flac").exists()
    old(root / "broken.flac")
    inbox.run_pending()
    again = next(i for i in items(admin, status="quarantined") if i["source_path"] == "broken.flac")
    r = admin.delete(f"/api/v1/inbox/items/{again['id']}/file")
    assert r.json()["status"] == "deleted"
    assert not (env["quarantine"] / "inbox" / again["quarantine_path"]).exists()
    assert admin.post(f"/api/v1/inbox/items/{again['id']}/restore").status_code == 409


def test_rollback_returns_files_and_removes_tracks(
    env: dict[str, Any], db: Session, dispatched: list[Any]
) -> None:
    admin, root = env["admin"], env["inbox"]
    fill(root)
    run_id = start(admin, dispatched, "run")
    imported = items(admin, run_id=run_id, status="imported")
    r = admin.post(f"/api/v1/inbox/runs/{run_id}/rollback")
    assert r.status_code == 200 and r.json() == {"rolled_back": 5, "kept": 0}
    assert (root / "Band - Album A" / "01.mp3").exists() and (root / "track01.mp3").exists()
    assert not (env["main"] / "Band" / "Album A" / "01 - Song One.mp3").exists()
    db.expire_all()
    assert all(db.get(Track, i["track_id"]) is None for i in imported)
    assert admin.get(f"/api/v1/inbox/runs/{run_id}").json()["status"] == "rolled_back"
    assert admin.post(f"/api/v1/inbox/runs/{run_id}/rollback").status_code == 200  # nothing left to undo
    assert inbox.run_pending() == {"idle": 1}  # rolled-back files wait until they change


def test_readiness_copy_mode_duplicates_and_conflicts(env: dict[str, Any], dispatched: list[Any]) -> None:
    admin, root, cfg = env["admin"], env["inbox"], env["cfg"]
    r = admin.put("/api/v1/settings/inbox", json={**cfg, "operation": "copy", "quarantine_operation": "copy",
                                                  "readiness": "marker"})  # fmt: skip
    assert r.status_code == 200, r.text
    first = make_mp3(
        root / "drop" / "a.mp3", title="Twice", artist="Echo", album="Same", track="1", seconds=4.0
    )
    age_all(root)
    assert inbox.run_pending() == {"idle": 1}  # no marker yet
    (root / "drop" / ".sonara-ready").write_text("")
    inbox.run_pending()
    assert (
        env["main"] / "Echo" / "Same" / "01 - Twice.mp3"
    ).exists() and first.exists()  # copied: original stays
    assert not (root / "drop" / ".sonara-ready").exists()  # marker removed once the folder is handled
    assert inbox.run_pending() == {"idle": 1}  # copies aren't imported twice

    # The same file again (tier 1 duplicate) and a different file that would land on the same path.
    (root / "again").mkdir()
    (root / "again" / "a.mp3").write_bytes(first.read_bytes())
    make_mp3(root / "again" / "b.mp3", title="Twice", artist="Echo", album="Same", track="1", seconds=5.0)
    (root / "again" / ".sonara-ready").write_text("")
    age_all(root / "again")  # only the new files: an untouched file keeps its time
    inbox.run_pending()
    reasons = {i["source_path"]: i["reason"] for i in items(admin, status="quarantined")}
    assert reasons == {"again/a.mp3": "duplicate", "again/b.mp3": "conflict"}
    assert (root / "again" / "a.mp3").exists()  # quarantine copies, the original stays

    # Still being copied: a fresh file waits.
    r = admin.put("/api/v1/settings/inbox", json={**cfg, "readiness": "stable"})
    make_mp3(root / "fresh.mp3", title="New", artist="Echo", album="Later", seconds=4.0)
    assert admin.get("/api/v1/inbox/status").json()["pending"]["waiting"] == 1
    assert inbox.run_pending() == {"idle": 1}


def test_unknown_files_are_recognized_from_the_library(env: dict[str, Any], db: Session, music_dir: Path,
                                                       dispatched: list[Any]) -> None:  # fmt: skip
    admin, root, cfg = env["admin"], env["inbox"], env["cfg"]
    make_mp3(
        env["main"] / "tagged" / "real.mp3", title="Real Name", artist="Somebody", album="Hits", seconds=4.0
    )
    assert admin.post("/api/v1/library/scan", json={"kind": "full"}).status_code == 202
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id, "test-worker")
    analysis.run_pending()  # the library file's fingerprint goes into the database
    admin.put("/api/v1/settings/inbox", json={**cfg, "duplicates": "import"})
    make_mp3(root / "track01.mp3", title=None, artist=None, album=None, track=None, year=None, seconds=4.0)
    age_all(root)
    inbox.run_pending()
    item = db.scalar(select(InboxItem).where(InboxItem.source_path == "track01.mp3"))
    assert item is not None and item.status == "imported", (item.status, item.reason, item.error)
    assert item.details["source"] == "recognition" and item.details["duplicate_tier"] == 2
    assert item.destination_path == "Somebody/Hits/Real Name.mp3"
    db.expire_all()
    track = db.get(Track, item.track_id)
    assert track is not None and track.title == "Real Name"


def test_templates_routing_and_safety(
    env: dict[str, Any], db: Session, client: TestClient, music_dir: Path
) -> None:
    admin = env["admin"]
    facts = routing.Facts(title="Theme", artists=["Composer"], album_artists=["Various Artists"], album="OST",
                          genres=["Soundtrack"], disc=2, disc_total=2, codec="flac", lossless=True, year=1994)  # fmt: skip
    cfg = InboxSettings(
        templates=InboxTemplates(soundtrack="Soundtracks/{album} ({year})/{disc_track} {title}.{ext}")
    )
    kind, template = routing.template_for(cfg, facts)
    assert kind == "soundtrack"
    assert routing.render(template, facts, ".flac", added="2026-11-29") == "Soundtracks/OST (1994)/Theme.flac"
    assert organize.render("{decade}/{primary_genre}/{title}.{ext}",
                           organize.template_values(artist="A", album_artist=None, album=None, title="T", year=1987,
                                                    genre="Rock"), ".mp3") == "1980s/Rock/T.mp3"  # fmt: skip
    with pytest.raises(ValueError, match="ext"):
        InboxTemplates(default="{title}.{ext}/x")
    examples = admin.post(
        "/api/v1/inbox/templates/preview", json={"template": "{album_artist}/{title}.{ext}"}
    )
    assert examples.status_code == 200 and examples.json() == {"examples": []}  # empty library
    assert (
        admin.post("/api/v1/inbox/templates/preview", json={"template": "{nope}/{title}"}).status_code == 422
    )
    assert admin.put("/api/v1/settings/inbox", json={**env["cfg"], "marker_name": "../x"}).status_code == 422

    # The inbox must stay separate from every library.
    admin.post(
        "/api/v1/library/roots", json={"name": "Wrong", "path": str(music_dir / "Wrong"), "create": True}
    )
    get_settings().inbox_dir = music_dir / "Wrong" / "inbox"
    assert admin.get("/api/v1/inbox/status").json()["problems"]
    assert inbox.run_pending() == {"misconfigured": 1}

    assert admin.post("/api/v1/users", json={"username": "listener", "password": "listener-password",
                                             "roles": ["user"]}).status_code == 201  # fmt: skip
    listener = login(TestClient(client.app), "listener", "listener-password")
    assert listener.get("/api/v1/inbox/status").status_code == 403
    assert listener.put("/api/v1/settings/inbox", json=env["cfg"]).status_code == 403


def test_interrupted_imports_are_repaired(env: dict[str, Any], db: Session, dispatched: list[Any]) -> None:
    """A crash after the journal entry but before cataloging: the next run finishes the job."""
    admin, root = env["admin"], env["inbox"]
    source = make_mp3(
        root / "late" / "song.mp3", title="Late", artist="Night", album="Shift", track="1", seconds=4.0
    )
    age_all(root)
    run_id = start(admin, dispatched, "preview")
    planned = items(admin, run_id=run_id)[0]
    target = env["main"] / planned["destination_path"]
    target.parent.mkdir(parents=True)
    target.write_bytes(source.read_bytes())  # the file arrived; the source was not removed yet
    (target.parent / f".{target.name}.abc.partial").write_bytes(b"leftover")
    run = inbox.create_run(db, trigger="manual", dry_run=False, actor=None)
    db.add(InboxItem(run_id=run.id, source_path="late/song.mp3", batch="late", size_bytes=source.stat().st_size,
                     mtime=inbox._mtime(source.stat().st_mtime), sha256=inbox.fileops.checksum(source),
                     status="importing", operation="move", destination_root_id=env["main_id"],
                     destination_path=planned["destination_path"]))  # fmt: skip
    db.commit()
    inbox.run_pending()
    db.expire_all()
    item = db.scalar(select(InboxItem).where(InboxItem.run_id == run.id))
    assert item is not None and item.status == "imported" and item.track_id is not None
    assert not source.exists() and target.exists()
    assert not (target.parent / f".{target.name}.abc.partial").exists()
