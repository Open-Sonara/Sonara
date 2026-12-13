"""Phase 12: the Sonara Inbox — finding complete files, previews, organizing, quarantine and rollback."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import InboxItem, LibraryScan, Track
from sonara.providers.metadata import musicbrainz as mb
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
    monkeypatch.setattr(get_settings(), "videos_dir", tmp_path / "videos")
    (tmp_path / "inbox").mkdir()
    offset = {"s": 0.0}
    monkeypatch.setattr(inbox, "_clock", lambda: time.time() + offset["s"])
    monkeypatch.setattr(mb, "transport", httpx.MockTransport(lambda request: httpx.Response(404, json={})))
    monkeypatch.setattr(mb, "MIN_INTERVAL_MS", 0)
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

    def settle() -> None:
        """Look at every inbox folder once, then let the stability time pass (files are complete afterwards)."""
        assert admin.get("/api/v1/inbox/status").status_code == 200
        offset["s"] += 3600

    return {"admin": admin, "main": music_dir / "Main", "lossless": music_dir / "Lossless", "inbox": tmp_path / "inbox",
            "quarantine": tmp_path / "quarantine", "cfg": cfg, "main_id": main["id"], "lossless_id": lossless["id"],
            "settle": settle, "clock": offset, "videos": tmp_path / "videos"}  # fmt: skip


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


def start(admin: ApiClient, dispatched: list[Any], kind: str, settle: Any = None, **body: Any) -> str:
    if settle is not None:
        settle()
    r = admin.post(f"/api/v1/inbox/{kind}", json=body or None)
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
    env["settle"]()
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
        env["settle"]()
        inbox.run_pending()
    finally:
        fpmod.fpcalc_binary = fpmod_binary  # type: ignore[assignment]
    copy = next(i for i in items(admin, status="quarantined") if i["source_path"] == "again/copy.mp3")
    assert copy["reason"] == "duplicate" and copy["details"]["duplicate_tier"] == 1


def test_quarantine_retry_restore_delete(env: dict[str, Any], dispatched: list[Any]) -> None:
    admin, root = env["admin"], env["inbox"]
    fill(root)
    start(admin, dispatched, "run", env["settle"])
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
    env["settle"]()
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
    run_id = start(admin, dispatched, "run", env["settle"])
    imported = items(admin, run_id=run_id, status="imported")
    # Phase 41: a play of a track the rollback removes keeps its title and artist (Time Machine reads them)
    from datetime import UTC, datetime

    from sonara.models import ListeningEvent, User
    from tests.timemachine_helpers import Play, seed_events

    owner = db.scalar(select(User).where(User.username == "admin"))
    gone = db.get(Track, imported[0]["track_id"])
    assert owner is not None and gone is not None
    gone_title, gone_artist = gone.title, ", ".join(a.name for a in gone.primary_artists)
    [played] = seed_events(db, owner, [Play(datetime(2025, 1, 2, tzinfo=UTC), gone)])
    r = admin.post(f"/api/v1/inbox/runs/{run_id}/rollback")
    assert r.status_code == 200 and r.json() == {"rolled_back": 5, "kept": 0}
    assert (root / "Band - Album A" / "01.mp3").exists() and (root / "track01.mp3").exists()
    assert not (env["main"] / "Band" / "Album A" / "01 - Song One.mp3").exists()
    db.expire_all()
    assert all(db.get(Track, i["track_id"]) is None for i in imported)
    event = db.get(ListeningEvent, played)
    assert event is not None and (event.title_snapshot, event.artist_snapshot) == (gone_title, gone_artist)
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
    env["settle"]()
    inbox.run_pending()
    item = db.scalar(select(InboxItem).where(InboxItem.source_path == "track01.mp3"))
    assert item is not None and item.status == "imported", (item.status, item.reason, item.error)
    assert item.details["source"] == "recognition" and item.details["duplicate_tier"] == 2
    assert item.destination_path == "Somebody/Hits/Real Name.mp3"
    db.expire_all()
    track = db.get(Track, item.track_id)
    assert track is not None and track.title == "Real Name"


def test_another_version_of_a_library_track_is_imported(env: dict[str, Any], db: Session,
                                                        dispatched: list[Any]) -> None:  # fmt: skip
    """Phase 33 (§48.7): a file that sounds like a library track but says it is another version of it (a remaster
    here) is a related recording, not a duplicate: it is imported. A copy of the same version is still a duplicate."""
    root = env["inbox"]
    make_mp3(
        env["main"] / "tagged" / "real.mp3", title="Real Name", artist="Somebody", album="Hits", seconds=4.0
    )
    assert env["admin"].post("/api/v1/library/scan", json={"kind": "full"}).status_code == 202
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id, "test-worker")
    analysis.run_pending()  # the library file's fingerprint goes into the database
    library_track = db.scalar(select(Track).where(Track.title == "Real Name"))
    assert library_track is not None
    # Both sound exactly like the library file (the fake fingerprint goes by the file name).
    make_mp3(root / "remaster" / "real.mp3", title="Real Name (2026 Remaster)", artist="Somebody",
             album="Hits (Remastered)", seconds=4.0)  # fmt: skip
    make_mp3(
        root / "copy" / "real.mp3", title="Real Name", artist="Somebody", album="Hits (Deluxe)", seconds=4.0
    )
    age_all(root)
    env["settle"]()
    inbox.run_pending()
    remaster = db.scalar(select(InboxItem).where(InboxItem.source_path == "remaster/real.mp3"))
    assert remaster is not None and remaster.status == "imported", (
        remaster.status,
        remaster.reason,
        remaster.error,
    )
    assert remaster.duplicate_of_track_id is None and "duplicate_tier" not in remaster.details
    assert remaster.details["related_to"] == {"track_id": str(library_track.id), "versions": ["remastered"],
                                              "library_versions": []}  # fmt: skip
    copy = db.scalar(select(InboxItem).where(InboxItem.source_path == "copy/real.mp3"))
    assert copy is not None and (copy.status, copy.reason) == ("quarantined", "duplicate")
    assert copy.details["duplicate_tier"] == 2 and copy.duplicate_of_track_id == library_track.id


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
    run_id = start(admin, dispatched, "preview", env["settle"])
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


# --- Phase 27: completing the inbox (§41) ---------------------------------------------------------------------


def _atom(name: bytes, payload: bytes) -> bytes:
    import struct

    return struct.pack(">I", 8 + len(payload)) + name + payload


def fake_mp4(path: Path, handlers: tuple[bytes, ...]) -> Path:
    """A tiny MP4 whose tracks have these handler types (b"vide" for a video track, b"soun" for sound)."""
    traks = b"".join(
        _atom(b"trak", _atom(b"mdia", _atom(b"hdlr", bytes(8) + h + bytes(13)))) for h in handlers
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        _atom(b"ftyp", b"isom\x00\x00\x02\x00isom") + _atom(b"moov", traks) + _atom(b"mdat", bytes(3000))
    )
    return path


def put(admin: ApiClient, cfg: dict[str, Any], **changes: Any) -> dict[str, Any]:
    new = {**cfg, **changes}
    r = admin.put("/api/v1/settings/inbox", json=new)
    assert r.status_code == 200, r.text
    return new


def library(admin: ApiClient, music_dir: Path, name: str, **extra: Any) -> dict[str, Any]:
    r = admin.post("/api/v1/library/roots", json={"name": name, "path": str(music_dir / name), "managed": True,
                                                   "create": True, **extra})  # fmt: skip
    assert r.status_code == 201, r.text
    return dict(r.json())


def test_an_unusable_library_falls_through_to_the_next_rule_then_the_default(
    env: dict[str, Any], music_dir: Path, dispatched: list[Any]
) -> None:
    admin, root = env["admin"], env["inbox"]
    off = library(admin, music_dir, "Off")
    assert admin.patch(f"/api/v1/library/roots/{off['id']}", json={"enabled": False}).status_code == 200
    rules = [{"name": "Disabled", "priority": 5, "field": "codec", "operator": "equals", "value": "flac",
              "root_id": off["id"]},
             {"name": "Lossless", "priority": 10, "field": "codec", "operator": "equals", "value": "flac",
              "root_id": env["lossless_id"]},
             {"name": "Also off", "priority": 20, "field": "codec", "operator": "equals", "value": "mp3",
              "root_id": off["id"]}]  # fmt: skip
    put(admin, env["cfg"], rules=rules)
    make_flac(root / "hq" / "a.flac", tags={"title": "Clear", "artist": "Hifi", "album": "Pure"})
    make_mp3(root / "lq" / "b.mp3", title="Plain", artist="Lofi", album="Rough", track="1")
    age_all(root)
    run_id = start(admin, dispatched, "run", env["settle"])
    by_name = {i["source_path"]: i for i in items(admin, run_id=run_id)}
    flac, mp3 = by_name["hq/a.flac"], by_name["lq/b.mp3"]
    assert flac["status"] == "imported" and flac["destination_root_id"] == env["lossless_id"]
    assert flac["details"]["rule"] == "Lossless"
    assert flac["details"]["skipped_destinations"][0]["rule"] == "Disabled"
    assert mp3["status"] == "imported" and mp3["destination_root_id"] == env["main_id"]  # the default library
    assert mp3["details"]["rule"] is None and mp3["details"]["skipped_destinations"][0]["rule"] == "Also off"


def test_no_library_items_wait_in_the_inbox_and_are_not_offered_as_a_quarantine_filter(
    env: dict[str, Any], dispatched: list[Any]
) -> None:
    admin, root = env["admin"], env["inbox"]
    assert admin.patch(f"/api/v1/library/roots/{env['main_id']}", json={"enabled": False}).status_code == 200
    make_mp3(root / "x" / "song.mp3", title="Melody Line", artist="Someone", album="Thing", track="1")
    age_all(root)
    run_id = start(admin, dispatched, "run", env["settle"])
    item = items(admin, run_id=run_id)[0]
    assert (item["status"], item["reason"]) == ("failed", "no_library")
    assert (root / "x" / "song.mp3").exists()
    assert admin.get("/api/v1/inbox/status").json()["waiting_for_library"] == 1
    reasons = admin.get("/api/v1/inbox/reasons").json()
    assert "no_library" in reasons["reasons"] and "no_library" not in reasons["quarantine_reasons"]


def test_restore_in_copy_mode_does_not_duplicate_the_original(
    env: dict[str, Any], dispatched: list[Any]
) -> None:
    admin, root = env["admin"], env["inbox"]
    put(admin, env["cfg"], quarantine_operation="copy")
    (root / "broken.flac").write_bytes(b"not really audio" * 100)
    age_all(root)
    start(admin, dispatched, "run", env["settle"])
    item = next(i for i in items(admin, status="quarantined"))
    assert item["details"]["quarantine_operation"] == "copy" and (root / "broken.flac").exists()
    r = admin.post(f"/api/v1/inbox/items/{item['id']}/restore")
    assert r.status_code == 200 and r.json()["status"] == "restored"
    assert sorted(p.name for p in root.iterdir()) == ["broken.flac"]  # no "broken (2).flac"
    assert not (env["quarantine"] / "inbox" / item["quarantine_path"]).exists()  # Sonara's copy is gone


def test_cleanup_only_removes_folders_the_run_emptied(env: dict[str, Any], dispatched: list[Any]) -> None:
    admin, root = env["admin"], env["inbox"]
    make_mp3(root / "Album" / "Disc" / "01.mp3", title="One", artist="Band", album="Album", track="1")
    (root / "Album" / "Scans").mkdir()  # empty, but no music was in it
    (root / "Later").mkdir()  # someone is about to copy music here
    (root / "Other" / "Deep").mkdir(parents=True)
    age_all(root)
    start(admin, dispatched, "run", env["settle"])
    assert not (root / "Album" / "Disc").exists()  # emptied by the run
    assert (
        (root / "Album" / "Scans").is_dir()
        and (root / "Later").is_dir()
        and (root / "Other" / "Deep").is_dir()
    )


def test_old_files_still_need_two_observations(env: dict[str, Any], dispatched: list[Any]) -> None:
    """Files copied with their original (old) times aren't complete the first time they are seen."""
    admin, root = env["admin"], env["inbox"]
    make_mp3(root / "copying" / "a.mp3", title="Old", artist="Times", album="Kept", track="1")
    old(root / "copying" / "a.mp3", seconds=10 * 365 * 86400)
    assert inbox.run_pending() == {"idle": 1}  # first look: still arriving, as far as Sonara can tell
    status = admin.get("/api/v1/inbox/status").json()
    assert (status["pending"]["ready"], status["pending"]["waiting"]) == (0, 1)
    # It grew since the last look: the wait starts again.
    with (root / "copying" / "a.mp3").open("ab") as handle:
        handle.write(bytes(100))
    old(root / "copying" / "a.mp3", seconds=10 * 365 * 86400)
    env["clock"]["s"] += 3600
    assert inbox.run_pending() == {"idle": 1}
    env["clock"]["s"] += 3600  # unchanged across two looks, an hour apart
    counts = inbox.run_pending()
    assert counts.get("imported") == 1, counts


def test_marker_readiness_needs_no_second_look(env: dict[str, Any], dispatched: list[Any]) -> None:
    admin, root = env["admin"], env["inbox"]
    put(admin, env["cfg"], readiness="marker")
    make_mp3(root / "done" / "a.mp3", title="Marked", artist="Ready", album="Now", track="1")
    (root / "done" / ".sonara-ready").write_text("")
    assert inbox.run_pending().get("imported") == 1


def test_unsupported_files_are_left_or_quarantined(env: dict[str, Any], dispatched: list[Any]) -> None:
    admin, root, cfg = env["admin"], env["inbox"], env["cfg"]
    (root / "stuff").mkdir()
    (root / "stuff" / "bonus.zip").write_bytes(b"PK" + bytes(200))
    (root / "stuff" / "info.nfo").write_text("release notes")
    age_all(root)
    env["settle"]()
    assert admin.get("/api/v1/inbox/status").json()["pending"]["other_files"] == 2  # left alone by default
    assert inbox.run_pending() == {"idle": 1}
    put(admin, cfg, unsupported="quarantine")
    env["settle"]()
    inbox.run_pending()
    quarantined = [(i["source_path"], i["reason"], i["kind"]) for i in items(admin, status="quarantined")]
    assert quarantined == [("stuff/bonus.zip", "unsupported", "other")]
    assert (root / "stuff" / "info.nfo").exists()  # sidecars always stay


class _FakeRecognizer:
    id, name, remote = "fake", "Fake", False

    def __init__(self, candidates: list[Any]) -> None:
        self.candidates = candidates

    def enabled(self, cfg: Any) -> bool:
        return True

    def identify(self, db: Session, sample: Any) -> list[Any]:
        return list(self.candidates)


def test_uncertain_recognition_goes_to_quarantine_and_a_person_picks_the_candidate(
    env: dict[str, Any], db: Session, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.recognition import service as recognition
    from sonara.services.recognition.base import Candidate

    admin, root = env["admin"], env["inbox"]
    found = [Candidate(provider="fake", score=0.72, title="Real Song", artist="Real Artist", album="Real Album",
                       values={"title": "Real Song", "artists": ["Real Artist"], "album": "Real Album"}),
             Candidate(provider="fake", score=0.66, title="Other Song", artist="Someone Else",
                       values={"title": "Other Song", "artists": ["Someone Else"]})]  # fmt: skip
    monkeypatch.setattr(recognition, "PROVIDERS", [_FakeRecognizer(found)])
    make_mp3(root / "track01.mp3", title=None, artist=None, album=None, track=None, year=None, seconds=4.0)
    age_all(root)
    start(admin, dispatched, "run", env["settle"])
    item = items(admin, status="quarantined")[0]
    assert item["reason"] == "uncertain_metadata"
    assert [c["title"] for c in item["details"]["candidates"]] == ["Real Song", "Other Song"]
    assert (
        admin.post(f"/api/v1/inbox/items/{item['id']}/review", json={"candidate": "nope"}).status_code == 422
    )
    key = item["details"]["candidates"][0]["key"]
    r = admin.post(f"/api/v1/inbox/items/{item['id']}/review", json={"candidate": key})
    assert r.status_code == 200, r.text
    reviewed = r.json()
    assert reviewed["status"] == "imported" and reviewed["details"]["source"] == "review"
    assert reviewed["destination_path"] == "Real Artist/Real Album/Real Song.mp3"
    db.expire_all()
    track = db.get(Track, reviewed["track_id"])
    assert track is not None and track.title == "Real Song"


def test_album_type_comes_from_release_type_tags(
    env: dict[str, Any], music_dir: Path, dispatched: list[Any]
) -> None:
    from sonara.services.library.tags import read_metadata

    admin, root = env["admin"], env["inbox"]
    path = make_flac(root / "ost" / "01.flac", tags={"title": "Opening", "artist": "Composer", "album": "The Film",
                                                       "releasetype": ["album", "soundtrack"], "tracknumber": "1"})  # fmt: skip
    meta = read_metadata(path)
    assert meta.release_types == ["album", "soundtrack"]
    facts = inbox.facts_from(meta, path.name)
    assert facts.album_type == "soundtrack" and facts.soundtrack
    assert facts.value("album_type") == ["soundtrack", "album"]
    assert routing.album_type_from(["Album"], compilation=True) == "compilation"
    assert routing.album_type_from(["single"]) == "single"
    assert routing.album_type_from([], genres=["Original Soundtrack"]) == "soundtrack"
    assert routing.album_type_from([]) is None
    scores = library(admin, music_dir, "Scores")
    put(admin, env["cfg"], rules=[{"name": "Soundtracks", "priority": 1, "field": "album_type", "operator": "equals",
                                   "value": "soundtrack", "root_id": scores["id"]}])  # fmt: skip
    run_id = start(admin, dispatched, "preview", env["settle"])
    planned = items(admin, run_id=run_id)[0]
    assert planned["destination_root_id"] == scores["id"] and planned["details"]["rule"] == "Soundtracks"


def test_album_template_and_music_video_template(env: dict[str, Any]) -> None:
    cfg = InboxSettings(templates=InboxTemplates(album="Albums/{album_artist}/{album}/{track} - {title}",
                                                 single="Singles/{artist}/{title}"))  # fmt: skip
    album = routing.Facts(title="Two", artists=["Band"], album="LP", track=2, track_total=9)
    single = routing.Facts(title="Alone", artists=["Band"])
    video = routing.Facts(title="Clip", artists=["Band"], kind="video")
    assert routing.template_for(cfg, album) == ("album", "Albums/{album_artist}/{album}/{track} - {title}")
    assert routing.template_for(cfg, single)[0] == "single"
    assert routing.template_for(cfg, video) == ("music_video", "{artist}/{title}")
    assert routing.render(cfg.templates.music_video, video, ".mp4", added="2026-12-07") == "Band/Clip.mp4"
    with pytest.raises(ValueError, match="title"):
        InboxTemplates(music_video="{artist}")


def test_music_videos_go_to_the_videos_folder_and_audio_only_mp4_stays_audio(
    env: dict[str, Any], db: Session, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.models import MusicVideo, VideoFile
    from sonara.services.inbox import kinds
    from sonara.services.videos import media

    monkeypatch.setattr(media, "ffprobe", lambda: None)
    monkeypatch.setattr(media, "ffmpeg", lambda: None)
    admin, root = env["admin"], env["inbox"]
    clip = fake_mp4(root / "Highway Band - Open Road (Official Video).mp4", (b"vide", b"soun"))
    sound = fake_mp4(root / "sound-only.mp4", (b"soun",))
    assert kinds.media_kind(clip) == "video" and kinds.media_kind(sound) == "audio"
    assert kinds.has_video(clip) is True and kinds.has_video(sound) is False
    assert kinds.by_name("x.mkv") == "media" and kinds.by_name("x.cue") == "sidecar"
    assert kinds.by_name("x.rar") == "unsupported"
    age_all(root)
    run_id = start(admin, dispatched, "run", env["settle"])
    by_name = {i["source_path"]: i for i in items(admin, run_id=run_id)}
    video = by_name["Highway Band - Open Road (Official Video).mp4"]
    assert video["kind"] == "video" and video["status"] == "imported", video
    assert video["details"]["template"] == "music_video" and video["destination_root_id"] is None
    assert video["destination_path"] == "Highway Band/Open Road.mp4"
    assert (env["videos"] / "Highway Band" / "Open Road.mp4").exists() and not clip.exists()
    db.expire_all()
    row = db.get(VideoFile, video["video_file_id"])
    assert row is not None and row.relative_path == "Highway Band/Open Road.mp4"
    music_video = db.get(MusicVideo, row.video_id)
    assert music_video is not None and (music_video.title, music_video.artist) == (
        "Open Road",
        "Highway Band",
    )
    row_id, video_id = row.id, music_video.id
    assert (
        by_name["sound-only.mp4"]["kind"] == "audio"
    )  # an audio file (this tiny one can't be read: corrupt)
    # Rolling back takes the video out of the catalog and puts the file back.
    assert admin.post(f"/api/v1/inbox/runs/{run_id}/rollback").json()["kept"] == 0
    db.expire_all()
    assert clip.exists() and db.get(VideoFile, row_id) is None and db.get(MusicVideo, video_id) is None


def test_template_preview_fills_genre_and_language(env: dict[str, Any], db: Session) -> None:
    from sonara.models.metadata import TrackLanguage

    admin = env["admin"]
    make_flac(env["main"] / "rock" / "01.flac", tags={"title": "Loud", "artist": "Amp", "album": "Volume",
                                                       "genre": "Rock", "tracknumber": "1"})  # fmt: skip
    assert admin.post("/api/v1/library/scan", json={"kind": "full"}).status_code == 202
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id, "test-worker")
    track = db.scalar(select(Track).where(Track.title == "Loud"))
    assert track is not None
    db.add(TrackLanguage(track_id=track.id, language="eng", source="test", status="known"))
    db.commit()
    template = "{primary_genre}/{language}/{genre} - {title}"
    r = admin.post("/api/v1/inbox/templates/preview", json={"template": template})
    assert r.status_code == 200, r.text
    assert r.json()["examples"][0]["path"] == "Rock/eng/Rock - Loud.flac"


REC = "11111111-1111-4111-8111-111111111111"
REL = "22222222-2222-4222-8222-222222222222"
COMPOSER = [
    {"name": "Composer", "artist": {"id": "33333333-3333-4333-8333-333333333333", "name": "Composer"}}
]


def _musicbrainz(request: httpx.Request) -> httpx.Response:
    group = {
        "id": "rg1",
        "primary-type": "Album",
        "secondary-types": ["Soundtrack"],
        "first-release-date": "1999-05-01",
    }
    if request.url.path.endswith(f"/recording/{REC}"):
        return httpx.Response(200, json={
            "id": REC, "title": "Main Theme", "length": 4000, "artist-credit": COMPOSER, "isrcs": [],
            "first-release-date": "1999-05-01", "genres": [{"name": "film score", "count": 3}],
            "releases": [{"id": REL, "title": "The Film (Original Score)", "status": "Official", "date": "1999-05-01",
                          "release-group": group, "artist-credit": COMPOSER, "track-count": 12,
                          "media": [{"position": 1, "tracks": [{"position": 3, "number": "3",
                                                                "recording": {"id": REC}}]}]}],
        })  # fmt: skip
    if request.url.path.endswith(f"/release/{REL}"):
        return httpx.Response(200, json={
            "id": REL, "title": "The Film (Original Score)", "date": "1999-05-01", "status": "Official",
            "release-group": group, "artist-credit": COMPOSER, "label-info": [],
            "text-representation": {"language": "eng"},
        })  # fmt: skip
    return httpx.Response(404, json={"error": "Not Found"})


def test_musicbrainz_fills_album_details_before_routing(
    env: dict[str, Any], music_dir: Path, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin, root = env["admin"], env["inbox"]
    monkeypatch.setattr(mb, "transport", httpx.MockTransport(_musicbrainz))
    scores = library(admin, music_dir, "Scores")
    cfg = put(admin, env["cfg"], rules=[{"name": "Soundtracks", "priority": 1, "field": "album_type",
                                         "operator": "equals", "value": "soundtrack", "root_id": scores["id"]}],
              templates={**env["cfg"]["templates"], "soundtrack": "Soundtracks/{album} ({year})/{track} - {title}"})  # fmt: skip
    make_flac(root / "score" / "theme.flac", tags={"title": "Main Theme", "artist": "Composer",
                                                     "musicbrainz_trackid": REC})  # fmt: skip
    age_all(root)
    run_id = start(admin, dispatched, "preview", env["settle"])
    item = items(admin, run_id=run_id)[0]
    assert item["details"]["musicbrainz"]["method"] == "recording_id", item
    assert {"album", "album_artists", "year", "release_types"} <= set(
        item["details"]["musicbrainz"]["filled"]
    )
    assert item["destination_root_id"] == scores["id"]
    assert item["destination_path"] == "Soundtracks/The Film (Original Score) (1999)/03 - Main Theme.flac"
    assert item["details"]["changes"]["album_type"] == [None, "soundtrack"]
    # Turned off, nothing is asked.
    put(admin, cfg, lookup_metadata=False)
    run_id = start(admin, dispatched, "preview")
    assert "musicbrainz" not in items(admin, run_id=run_id)[0]["details"]


def test_files_of_one_album_share_album_decisions(env: dict[str, Any], dispatched: list[Any]) -> None:
    admin, root = env["admin"], env["inbox"]
    make_mp3(
        root / "Mix" / "01.mp3", title="One", artist="Alpha", album="Summer Mix", track="1/2", seconds=4.0
    )
    make_mp3(
        root / "Mix" / "02.mp3", title="Two", artist="Beta", album="Summer Mix", track="2/2", seconds=4.5
    )
    make_flac(root / "Big" / "CD1" / "01.flac", tags={"title": "First", "artist": "Gamma", "album": "Big",
                                                       "tracknumber": "1", "discnumber": "1", "genre": "hip hop"})  # fmt: skip
    make_flac(root / "Big" / "CD2" / "01.flac", tags={"title": "Second", "artist": "Gamma", "album": "Big",
                                                       "tracknumber": "1", "discnumber": "2", "genre": "Hip-Hop"})  # fmt: skip
    make_mp3(root / "Big" / "CD2" / "02.mp3", title="Third", artist="Gamma", album="Big", track="2", disc="2",
             genre="Hip Hop", seconds=5.0)  # fmt: skip
    age_all(root)
    run_id = start(admin, dispatched, "preview", env["settle"])
    by_name = {i["source_path"]: i for i in items(admin, run_id=run_id)}
    # Different track artists and no album artist: a various-artists compilation, filed together.
    assert by_name["Mix/01.mp3"]["destination_path"] == "Compilations/Summer Mix/01 - Alpha - One.mp3"
    assert by_name["Mix/02.mp3"]["destination_path"] == "Compilations/Summer Mix/02 - Beta - Two.mp3"
    assert by_name["Mix/01.mp3"]["details"]["album_group"]["various"] is True
    # Disc folders are one album: one library (the lossless rule wins for the album), disc numbers in the names.
    big = [by_name["Big/CD1/01.flac"], by_name["Big/CD2/01.flac"], by_name["Big/CD2/02.mp3"]]
    assert {i["destination_root_id"] for i in big} == {env["lossless_id"]}
    assert [i["destination_path"] for i in big] == ["Gamma/Big/1-01 - First.flac", "Gamma/Big/2-01 - Second.flac",
                                                    "Gamma/Big/2-02 - Third.mp3"]  # fmt: skip
    group = big[2]["details"]["album_group"]
    assert (group["files"], group["discs"], group["genre"]) == (
        3,
        2,
        "Hip-hop",
    )  # the taxonomy's name for all three


def test_preview_disk_usage_checks_filesystems_and_free_space(
    env: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections import namedtuple

    admin, root = env["admin"], env["inbox"]

    def main_usage(run_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        run = admin.get(f"/api/v1/inbox/runs/{run_id}").json()
        return run["usage"], next(d for d in run["usage"]["destinations"] if d["root_id"] == env["main_id"])

    make_mp3(root / "a" / "1.mp3", title="One", artist="Band", album="A", track="1")
    age_all(root)
    _usage, main = main_usage(start(admin, dispatched, "preview", env["settle"]))
    assert (main["same_device"], main["additional_bytes"], main["fits"]) == (True, 0, "yes")  # a rename
    monkeypatch.setattr(inbox, "_same_device", lambda a, b: False)  # another filesystem: a verified copy
    usage, main = main_usage(start(admin, dispatched, "preview"))
    assert main["additional_bytes"] == main["bytes"] > 0 and usage["additional_bytes"] == main["bytes"]
    disk = namedtuple("disk", "total used free")
    monkeypatch.setattr(inbox.shutil, "disk_usage", lambda path: disk(10, 9, 1))
    _usage, main = main_usage(start(admin, dispatched, "preview"))
    assert (main["free_bytes"], main["fits"]) == (1, "no")
    assert inbox._space("reflink", True, 100, dry_run=True) in (
        (0, 100),
        (100, 0),
    )  # Linux: only if reflinks work
    assert inbox._space("reflink", True, 100, dry_run=False) == (0, 0)
    assert inbox._space("hardlink", False, 100, dry_run=True) == (100, 0)
    assert inbox._space("copy", True, 100, dry_run=True) == (100, 0)


def test_watched_folders(env: dict[str, Any], db: Session, client: TestClient, music_dir: Path,
                         dispatched: list[Any]) -> None:  # fmt: skip
    import uuid

    from sonara.models import ScheduledTask

    admin = env["admin"]
    drop = music_dir / "Drop"
    body = {"name": "Downloads", "path": str(drop), "mode": "hourly", "operation": "copy",
            "default_root_id": env["lossless_id"], "create": True}  # fmt: skip
    r = admin.post("/api/v1/inbox/folders", json=body)
    assert r.status_code == 201, r.text
    folder = r.json()
    assert folder["path"] == str(drop.resolve()) and drop.is_dir()
    # Paths are checked: inside the allowed locations, never over a library, the inbox or another folder.
    assert (
        admin.post("/api/v1/inbox/folders", json={**body, "path": str(env["main"] / "x")}).status_code == 409
    )
    assert admin.post("/api/v1/inbox/folders", json={**body, "path": str(drop / "sub")}).status_code == 409
    assert admin.post("/api/v1/inbox/folders", json={**body, "path": str(env["inbox"])}).status_code in (
        400,
        409,
    )
    assert admin.post("/api/v1/inbox/folders", json={**body, "path": "relative/path"}).status_code == 400
    schedule = db.scalar(select(ScheduledTask).where(ScheduledTask.entity_id == uuid.UUID(folder["id"])))
    assert schedule is not None and schedule.interval_seconds == 3600 and schedule.enabled
    status = admin.get("/api/v1/inbox/status").json()
    assert [f["name"] for f in status["folders"]] == ["Inbox", "Downloads"] and status["folders"][1][
        "problems"
    ] == []

    # Its own operation (copy) and default library (Lossless), its own journal entries.
    song = make_mp3(
        drop / "Band - Single" / "song.mp3", title="Tune", artist="Band", album="Single", track="1"
    )
    age_all(drop)
    run_id = start(admin, dispatched, "run", env["settle"], folder=folder["id"])
    run = admin.get(f"/api/v1/inbox/runs/{run_id}").json()
    assert (run["scope"], run["folder_id"]) == ("folder", folder["id"])
    item = items(admin, run_id=run_id)[0]
    assert item["folder_id"] == folder["id"] and item["status"] == "imported" and item["operation"] == "copy"
    assert item["destination_root_id"] == env["lossless_id"] and song.exists()
    assert items(admin, folder_id=folder["id"])[0]["id"] == item["id"]
    assert inbox.run_pending(folder_id=uuid.UUID(folder["id"])) == {"idle": 1}  # handled once
    assert admin.post(f"/api/v1/inbox/runs/{run_id}/rollback").json() == {"rolled_back": 1, "kept": 0}
    assert song.exists() and not (env["lossless"] / "Band" / "Single" / "01 - Tune.mp3").exists()

    # Editing and removing.
    r = admin.patch(f"/api/v1/inbox/folders/{folder['id']}", json={"mode": "manual", "name": "DL"})
    assert r.status_code == 200 and (r.json()["mode"], r.json()["name"]) == ("manual", "DL")
    db.expire_all()
    schedule = db.scalar(select(ScheduledTask).where(ScheduledTask.entity_id == uuid.UUID(folder["id"])))
    assert schedule is not None and not schedule.enabled
    assert admin.post("/api/v1/inbox/run", json={"folder": "nope"}).status_code == 422
    assert admin.delete(f"/api/v1/inbox/folders/{folder['id']}").status_code == 204
    db.expire_all()
    assert db.scalar(select(ScheduledTask).where(ScheduledTask.entity_id == uuid.UUID(folder["id"]))) is None
    assert drop.is_dir() and song.exists()  # files are never touched
    assert admin.get("/api/v1/inbox/folders").json()["items"] == []

    assert admin.post("/api/v1/users", json={"username": "listener2", "password": "listener-password",
                                             "roles": ["user"]}).status_code == 201  # fmt: skip
    listener = login(TestClient(client.app), "listener2", "listener-password")
    assert listener.get("/api/v1/inbox/folders").status_code == 403
    assert listener.post("/api/v1/inbox/folders", json=body).status_code == 403


def test_watcher_reacts_to_changes_and_says_how_it_watches(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from sonara.services.inbox import watch

    admin, root = env["admin"], env["inbox"]
    put(admin, env["cfg"], mode="continuous")
    cfg = InboxSettings(**{**env["cfg"], "mode": "continuous"})
    folder = inbox.main_folder(cfg)
    assert (
        watch.state_for(cfg, folder)["state"] == "inactive"
    )  # nothing published yet: the scheduler isn't running
    clock = {"t": 1000.0}
    stop = threading.Event()
    sent: list[str] = []

    def events(*paths: Path, stop_event: Any, **_: Any) -> Any:
        yield {(1, str(Path(paths[0]) / "Album" / "a.mp3"))}
        yield {(1, str(Path(paths[0]) / "Album" / ".a.mp3.123.partial"))}  # hidden: doesn't count
        clock["t"] += 3
        yield set()
        assert sent == []  # still within the quiet time
        clock["t"] += 3
        yield set()
        assert sent == ["main"]  # quiet: a pass is queued
        clock["t"] += 200
        yield set()
        assert sent == ["main", "main"]  # and a confirming pass once files can be complete
        stop.set()
        yield set()

    watcher = watch.InboxWatcher(stop, send=sent.append, watch=events, clock=lambda: clock["t"], mounts="")
    watcher.run()
    assert sent == ["main", "main"]
    assert watch.state_for(cfg, folder)["state"] == "events"
    assert admin.get("/api/v1/inbox/status").json()["watch"]["state"] == "events"

    # Network filesystems (and the polling setting) fall back to the minute check, and say so.
    mounts = "server:/export /mnt/nas nfs4 rw 0 0\n/dev/sda1 / ext4 rw 0 0\n"
    assert watch.filesystem_type(Path("/mnt/nas/inbox"), mounts) == "nfs4"
    assert watch.filesystem_type(Path("/data/inbox"), mounts) == "ext4"
    monkeypatch.setattr(watch, "filesystem_type", lambda path, mounts=None: "cifs")
    targets = watch.InboxWatcher(threading.Event(), send=sent.append, mounts="").targets()
    assert "cifs" in (targets["main"][1] or "")
    watch._publish(watch.InboxWatcher.states(targets))
    state = watch.state_for(cfg, folder)
    assert state["state"] == "polling" and "every minute" in state["detail"]
    polling = InboxSettings(**{**env["cfg"], "mode": "continuous", "watch_method": "polling"})
    assert "every minute" in (watch.events_problem(polling, root) or "")
    plain = InboxSettings(**env["cfg"])
    assert watch.state_for(plain, inbox.main_folder(plain))["state"] == "off"


def test_scheduled_passes_bring_the_follow_up_check_forward(
    env: dict[str, Any], db: Session, dispatched: list[Any]
) -> None:
    from datetime import timedelta

    from sonara.core.timeutil import utcnow
    from sonara.models import ScheduledTask
    from sonara.services import scheduling
    from sonara.worker import tasks

    admin, root = env["admin"], env["inbox"]
    put(admin, env["cfg"], mode="hourly")
    scheduling.ensure_system_schedules(db)
    row = db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == "inbox.run",
                                                ScheduledTask.entity_id.is_(None)))  # fmt: skip
    assert row is not None
    row.next_run_at = utcnow() + timedelta(hours=1)
    db.commit()
    make_mp3(root / "new" / "a.mp3", title="New", artist="Band", album="A", track="1")
    age_all(root)
    assert tasks.inbox_run.run(entity_id=None) == {"idle": 1}  # first look
    db.expire_all()
    row = db.get(ScheduledTask, row.id)
    assert row is not None and row.next_run_at <= utcnow() + timedelta(
        seconds=65
    )  # brought forward (60 s wait)


def test_watcher_with_real_filesystem_events(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """watchfiles itself: a new file in a continuous folder queues a pass over that folder."""
    import threading

    from sonara.services.inbox import watch

    put(env["admin"], env["cfg"], mode="continuous")
    monkeypatch.setattr(watch, "QUIET_S", 0.3)
    stop, got = threading.Event(), threading.Event()
    sent: list[str] = []

    def send(key: str) -> None:
        sent.append(key)
        got.set()

    thread = threading.Thread(target=watch.InboxWatcher(stop, send=send, mounts="").run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        n = 0
        while not got.is_set() and time.monotonic() < deadline:
            (env["inbox"] / f"new-{n}.mp3").write_bytes(b"x" * 100)  # until the watcher has started
            n += 1
            got.wait(1.0)
    finally:
        stop.set()
        thread.join(15)
    assert sent and sent[0] == "main"
    assert not thread.is_alive()


def test_genre_rules_follow_the_taxonomy(env: dict[str, Any], db: Session, music_dir: Path,
                                         dispatched: list[Any]) -> None:  # fmt: skip
    """A rule on a genre matches every spelling of it and its sub-genres ("Hip Hop" catches "trap")."""
    admin, root = env["admin"], env["inbox"]
    rap = library(admin, music_dir, "Rap")
    put(admin, env["cfg"], rules=[{"name": "Hip-hop", "priority": 1, "field": "genre", "operator": "equals",
                                   "value": "Hip Hop", "root_id": rap["id"]}])  # fmt: skip
    make_mp3(root / "a" / "1.mp3", title="Beat", artist="MC", album="Tape", track="1", genre="trap")
    make_mp3(root / "b" / "1.mp3", title="Calm", artist="Quiet", album="Rest", track="1", genre="Jazz")
    age_all(root)
    run_id = start(admin, dispatched, "preview", env["settle"])
    by_name = {i["source_path"]: i for i in items(admin, run_id=run_id)}
    assert (
        by_name["a/1.mp3"]["destination_root_id"] == rap["id"]
        and by_name["a/1.mp3"]["details"]["rule"] == "Hip-hop"
    )
    assert by_name["b/1.mp3"]["destination_root_id"] == env["main_id"]
    taxonomy = inbox.Taxonomy.load(db)
    assert inbox.canonical_genres(taxonomy, ["hip hop", "TRAP"]) == ["Hip-hop", "Trap"]
    assert "hiphop" in taxonomy.keys(["Trap"])


def test_a_renamed_file_keeps_its_own_title_as_the_source_title(
    env: dict[str, Any], db: Session, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phase 33: when identifying a file renames it, the title the file gave itself is kept for version detection."""
    from sonara.services.recognition import service as recognition
    from sonara.services.recognition.base import Candidate

    admin, root = env["admin"], env["inbox"]
    found = [Candidate(provider="fake", score=0.72, title="Real Song", artist="Real Artist", album="Real Album",
                       values={"title": "Real Song", "artists": ["Real Artist"], "album": "Real Album"})]  # fmt: skip
    monkeypatch.setattr(recognition, "PROVIDERS", [_FakeRecognizer(found)])
    make_mp3(root / "upload.mp3", title="Real Song (Nightcore) [HQ]", artist=None, album=None, track=None, year=None,
             seconds=4.0)  # fmt: skip
    age_all(root)
    start(admin, dispatched, "run", env["settle"])
    item = items(admin, status="quarantined")[0]
    key = item["details"]["candidates"][0]["key"]
    reviewed = admin.post(f"/api/v1/inbox/items/{item['id']}/review", json={"candidate": key}).json()
    assert reviewed["status"] == "imported"
    db.expire_all()
    track = db.get(Track, reviewed["track_id"])
    assert track is not None and track.title == "Real Song"
    assert track.source_title == "Real Song (Nightcore) [HQ]" and track.versions_checked_at is None
