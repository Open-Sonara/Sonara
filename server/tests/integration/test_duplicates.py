"""Phase 6d: fingerprints, duplicate detection and resolution."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import AudioFile, LibraryScan
from sonara.services.analysis import decode
from sonara.services.analysis import fingerprint as fp
from sonara.services.analysis import service as analysis
from sonara.services.library import duplicates, scanner
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration

RNG = np.random.default_rng(7)
SONG = RNG.integers(0, 2**32, 900, dtype=np.uint64).astype(np.uint32)
OTHER = RNG.integers(0, 2**32, 900, dtype=np.uint64).astype(np.uint32)


def noisy(values: np.ndarray, flip: float, shift: int = 0) -> np.ndarray:
    """The same audio re-encoded: a few bits differ, maybe a little leading silence."""
    mask = RNG.random((values.size, 32)) < flip
    flips = (mask * (1 << np.arange(32, dtype=np.uint64))).sum(axis=1).astype(np.uint32)
    out = values ^ flips
    return (
        np.concatenate([RNG.integers(0, 2**32, shift, dtype=np.uint64).astype(np.uint32), out])
        if shift
        else out
    )


def build(root: Path) -> None:
    make_flac(root / "best" / "song.flac", tags={"title": "Northern Light", "artist": "Aurora Field", "album": "Skies",
                                                "isrc": "GBAYE2100001"})  # fmt: skip
    make_mp3(root / "mp3" / "song.mp3", title="Northern Light", artist="Aurora Field", album="Skies (Deluxe)",
             isrc="GBAYE2100001", seconds=4.0)  # fmt: skip
    make_mp3(root / "live" / "song.mp3", title="Northern Light (Live)", artist="Aurora Field", album="Live",
             isrc="GBAYE2100099", seconds=4.0)  # fmt: skip
    make_mp3(root / "maybe" / "a.mp3", title="Echo", artist="Valley", album="One", seconds=4.0)
    make_mp3(root / "maybe" / "b.mp3", title="Echo", artist="Valley", album="Two", seconds=4.0)
    make_mp3(root / "untagged" / "track01.mp3", title="Track 01", artist="Unknown", album=None, seconds=4.0)
    make_mp3(root / "tagged" / "real.mp3", title="Real Name", artist="Somebody", album="Hits", seconds=4.0)


@pytest.fixture
def prints(monkeypatch: pytest.MonkeyPatch) -> dict[str, np.ndarray]:
    by_name = {"track01.mp3": SONG, "real.mp3": noisy(SONG, 0.03, shift=12)}

    def fake(path: Path) -> tuple[float, np.ndarray]:
        return 4.0, by_name.get(path.name, RNG.integers(0, 2**32, 900, dtype=np.uint64).astype(np.uint32))

    monkeypatch.setattr(fp, "fingerprint_file", fake)
    monkeypatch.setattr(fp, "fpcalc_binary", lambda: "fpcalc")
    monkeypatch.setattr(decode, "ffmpeg_binary", lambda: None)  # analysis itself is not under test here
    return by_name


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    build(music_dir)
    admin = complete_setup(client)
    r = admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": False})
    assert r.status_code == 201, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    assert ("library.duplicates", {}) in dispatched  # scans that change things queue a check
    return admin


def titles(admin: ApiClient, group: dict[str, Any]) -> list[str]:
    return sorted(f"{m['track']['title']}|{m['track']['format']['codec']}" for m in group["members"])


def groups(admin: ApiClient, status: str = "open") -> list[dict[str, Any]]:
    return list(admin.get("/api/v1/library/duplicates", params={"status": status}).json()["items"])


def test_similarity_scores() -> None:
    assert fp.similarity(SONG, SONG)[0] == 1.0
    score, offset = fp.similarity(noisy(SONG, 0.03, shift=12), SONG)
    assert score > 0.9 and offset == 12
    assert fp.similarity(SONG, OTHER)[0] < 0.6
    assert fp.unpack(fp.pack(SONG)).tolist() == SONG.tolist()
    duration, values = fp.parse_output(b'{"duration": 241.3, "fingerprint": [1, 4294967295, -1]}')
    assert duration == 241.3 and values.tolist() == [1, 4294967295, 4294967295]
    with pytest.raises(fp.FingerprintError):
        fp.parse_output(b"not json")


def test_detection_by_identifiers_metadata_and_fingerprints(lib: ApiClient, db: Session,
                                                            prints: dict[str, np.ndarray]) -> None:  # fmt: skip
    duplicates.detect(db)
    db.commit()
    found = groups(lib)
    by_kind = {g["kind"]: g for g in found}
    same = by_kind["same_recording"]
    assert titles(lib, same) == [
        "Northern Light|flac",
        "Northern Light|mp3",
    ]  # the live version is not included
    assert {r for m in same["members"] for r in m["reasons"]} == {"isrc"}
    flac_id = next(m["track"]["id"] for m in same["members"] if m["track"]["format"]["codec"] == "flac")
    assert same["suggested_keep_track_id"] == flac_id  # lossless wins
    assert titles(lib, by_kind["possible"]) == ["Echo|mp3", "Echo|mp3"]
    assert len(found) == 2

    # Fingerprints find the untagged copy; fingerprints that differ clear the metadata-only "possible" pair.
    result = analysis.run_pending()
    assert result["fingerprinted"] == 7
    found = groups(lib)
    kinds = sorted((g["tier"], g["kind"]) for g in found)
    assert kinds == [(2, "identical"), (3, "same_recording")]  # the re-encoded copy matches at >= 0.95
    by_prints = next(g for g in found if any("fingerprint" in m["reasons"] for m in g["members"]))
    assert sorted(m["track"]["title"] for m in by_prints["members"]) == ["Real Name", "Track 01"]
    assert by_prints["confidence"] > 0.9
    status = lib.get("/api/v1/metadata/analysis").json()
    assert status["fpcalc_available"] is True and status["fingerprints"]["fingerprinted"] == 7


def test_keep_both_is_remembered(lib: ApiClient, db: Session) -> None:
    duplicates.detect(db)
    db.commit()
    possible = next(g for g in groups(lib) if g["kind"] == "possible")
    r = lib.post(f"/api/v1/library/duplicates/{possible['id']}/resolve", json={"action": "keep_both"})
    assert r.status_code == 200, r.text
    assert (r.json()["group"]["status"], r.json()["group"]["resolution"]) == ("resolved", "kept_both")
    duplicates.detect(db)
    db.commit()
    assert all(g["kind"] != "possible" for g in groups(lib))
    assert [g["resolution"] for g in groups(lib, "resolved")] == ["kept_both"]
    assert (
        lib.post(
            f"/api/v1/library/duplicates/{possible['id']}/resolve", json={"action": "keep_both"}
        ).status_code
        == 409
    )


def test_merge_moves_everything_and_keeps_files(lib: ApiClient, db: Session, music_dir: Path) -> None:
    duplicates.detect(db)
    db.commit()
    group = next(g for g in groups(lib) if g["kind"] == "same_recording")
    flac = next(m["track"] for m in group["members"] if m["track"]["format"]["codec"] == "flac")
    mp3 = next(m["track"] for m in group["members"] if m["track"]["format"]["codec"] == "mp3")
    playlist = lib.post("/api/v1/playlists", json={"name": "Mix", "track_ids": [mp3["id"]]}).json()
    assert lib.put(f"/api/v1/me/favorites/track/{mp3['id']}").status_code == 204

    r = lib.post(f"/api/v1/library/duplicates/{group['id']}/resolve", json={"action": "merge"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["kept_track_id"], body["merged"], body["files_moved_to_trash"]) == (flac["id"], 1, 0)
    entries = lib.get(f"/api/v1/playlists/{playlist['id']}/entries").json()["items"]
    assert entries[0]["track"]["id"] == flac["id"]
    liked = lib.get("/api/v1/me/favorites/track/ids", params={"ids": [flac["id"], mp3["id"]]}).json()["items"]
    assert liked == [flac["id"]]
    assert lib.get(f"/api/v1/tracks/{mp3['id']}").status_code == 404
    kept = lib.get(f"/api/v1/tracks/{flac['id']}").json()
    assert kept["format"]["codec"] == "flac" and kept["album"]["title"] == "Skies"

    # The extra file stays on disk, belongs to the kept track, and its tags don't change it on rescans.
    assert (music_dir / "mp3" / "song.mp3").exists()
    db.expire_all()
    files = list(db.scalars(select(AudioFile).where(AudioFile.track_id == flac["id"])))
    assert len(files) == 2
    assert lib.post("/api/v1/library/scan", json={"kind": "full"}).status_code == 202
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    assert lib.get(f"/api/v1/tracks/{flac['id']}").json()["album"]["title"] == "Skies"


def test_merge_can_move_other_files_to_trash(lib: ApiClient, db: Session, music_dir: Path) -> None:
    duplicates.detect(db)
    db.commit()
    group = next(g for g in groups(lib) if g["kind"] == "same_recording")
    trash = get_settings().resolved_quarantine_dir / "duplicates"
    before = set(
        trash.rglob("song.*.mp3")
    )  # the folder is the whole test session's: other tests' copies may be there
    r = lib.post(
        f"/api/v1/library/duplicates/{group['id']}/resolve", json={"action": "merge", "remove_files": True}
    )
    assert r.status_code == 200, r.text
    assert (r.json()["files_moved_to_trash"], r.json()["files_left_in_place"]) == (1, 0)
    assert not (music_dir / "mp3" / "song.mp3").exists()
    assert len(set(trash.rglob("song.*.mp3")) - before) == 1
    bad = lib.post(f"/api/v1/library/duplicates/{group['id']}/resolve", json={"action": "merge"})
    assert bad.status_code == 409


def test_read_only_libraries_are_never_touched(client: TestClient, music_dir: Path, db: Session,
                                               dispatched: list[Any]) -> None:  # fmt: skip
    build(music_dir)
    admin = complete_setup(client)
    assert (
        admin.post(
            "/api/v1/library/roots", json={"name": "RO", "path": str(music_dir), "read_only": True}
        ).status_code
        == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id, "test-worker")
    duplicates.detect(db)
    db.commit()
    group = next(g for g in groups(admin) if g["kind"] == "same_recording")
    r = admin.post(
        f"/api/v1/library/duplicates/{group['id']}/resolve", json={"action": "merge", "remove_files": True}
    )
    assert (r.json()["files_moved_to_trash"], r.json()["files_left_in_place"]) == (0, 1)
    assert (music_dir / "mp3" / "song.mp3").exists()


def test_backup_folder_restore_and_checks(lib: ApiClient, db: Session, music_dir: Path, music_base: Path,
                                          dispatched: list[Any]) -> None:  # fmt: skip
    settings = lib.get("/api/v1/settings/duplicates").json()
    assert (settings["move_files"], settings["backup_folder"]) == (False, None)
    put = lambda **v: lib.put("/api/v1/settings/duplicates", json={**settings, **v})  # noqa: E731
    # A folder Sonara scans (or one it can't reach) would bring the copies back: refused.
    inside = put(backup_folder=str(music_dir / "backups"))
    assert inside.status_code == 422 and "overlaps the library" in inside.text
    assert put(backup_folder="backups").status_code == 422
    assert put(backup_folder=str(Path(music_base).parent.parent / "elsewhere")).status_code == 422
    folder = music_base / f"duplicate-backups-{music_dir.name}"
    assert put(backup_folder=str(folder), move_files=True).status_code == 200

    duplicates.detect(db)
    db.commit()
    group = next(g for g in groups(lib) if g["kind"] == "same_recording")
    r = lib.post(
        f"/api/v1/library/duplicates/{group['id']}/resolve", json={"action": "merge", "remove_files": True}
    )
    assert r.status_code == 200, r.text
    assert (r.json()["files_moved_to_trash"], r.json()["backup_problem"]) == (1, None)
    assert not (music_dir / "mp3" / "song.mp3").exists()
    listed = lib.get("/api/v1/library/duplicates/backups").json()
    assert listed["folder"] == str(folder) and listed["folder_problem"] is None and listed["total"] == 1
    (backup,) = listed["items"]
    assert (backup["title"], backup["artist"], backup["root_name"], backup["relative_path"]) == (
        "Northern Light", "Aurora Field", "Main", "mp3/song.mp3")  # fmt: skip
    assert backup["automatic"] is False and Path(backup["backup_path"]).is_file()
    assert Path(backup["backup_path"]).is_relative_to(folder)

    # Restoring puts it back where it was and scans the library: it's a track (and a duplicate) again.
    restored = lib.post(f"/api/v1/library/duplicates/backups/{backup['id']}/restore")
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "restored" and restored.json()["restored_path"] == "mp3/song.mp3"
    assert (music_dir / "mp3" / "song.mp3").is_file() and not Path(backup["backup_path"]).exists()
    assert any(name == "library.scan" for name, _ in dispatched)
    assert lib.post(f"/api/v1/library/duplicates/backups/{backup['id']}/restore").status_code == 409
    assert lib.get("/api/v1/library/duplicates/backups").json()["total"] == 0
    assert lib.get("/api/v1/library/duplicates/backups", params={"status": "restored"}).json()["total"] == 1
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    duplicates.detect(db)
    db.commit()
    assert any(g["kind"] == "same_recording" for g in groups(lib))


def test_automatic_merges_can_move_copies_out(lib: ApiClient, db: Session, music_dir: Path,
                                              prints: dict[str, np.ndarray]) -> None:  # fmt: skip
    analysis.run_pending()  # fingerprints: the untagged copy and the tagged one are identical (tier 2)
    settings = lib.get("/api/v1/settings/duplicates").json()
    r = lib.put("/api/v1/settings/duplicates",
                json={**settings, "action": "keep_original", "move_files": True, "min_confidence": 0.9})  # fmt: skip
    assert r.status_code == 200, r.text
    counts = duplicates.detect(db)
    db.commit()
    assert counts["auto_resolved"] == 1
    left = [
        p.name
        for p in (music_dir / "untagged" / "track01.mp3", music_dir / "tagged" / "real.mp3")
        if p.exists()
    ]
    assert len(left) == 1  # the copy added first stays; the other is in the backup folder
    (backup,) = lib.get("/api/v1/library/duplicates/backups").json()["items"]
    assert backup["automatic"] is True and Path(backup["backup_path"]).is_file()
    assert Path(backup["backup_path"]).is_relative_to(get_settings().resolved_quarantine_dir / "duplicates")
    assert backup["relative_path"] in ("untagged/track01.mp3", "tagged/real.mp3")


def test_resolving_several_groups_at_once(lib: ApiClient, db: Session, music_dir: Path) -> None:
    duplicates.detect(db)
    db.commit()
    found = groups(lib)
    assert sorted(g["kind"] for g in found) == ["possible", "same_recording"]
    ids = [g["id"] for g in found]
    r = lib.post("/api/v1/library/duplicates/resolve", json={"group_ids": ids, "action": "keep_suggested",
                                                              "remove_files": True})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json() | {"backup_problem": None} == {"resolved": 2, "skipped": 0, "merged": 2, "files_moved_to_trash": 2,
                                                    "files_left_in_place": 0, "backup_problem": None}  # fmt: skip
    assert groups(lib) == [] and len(groups(lib, "resolved")) == 2
    # The lossless Northern Light stayed; what was resolved already is skipped.
    assert (music_dir / "best" / "song.flac").exists() and not (music_dir / "mp3" / "song.mp3").exists()
    again = lib.post("/api/v1/library/duplicates/resolve", json={"group_ids": ids, "action": "keep_both"})
    assert again.json()["skipped"] == 2
    assert (
        lib.post(
            "/api/v1/library/duplicates/resolve", json={"group_ids": [], "action": "keep_both"}
        ).status_code
        == 422
    )
