"""Sonara Migration (Phase 38, builder MA) without a database: how a plan's media settings are read, which libraries
they select, file mapping keys and review tails (never whole paths), the scan queue (folders covered by a queued
folder, a whole library past the folder cap), why a storage job keeps the migration waiting, and the scanner's
move detection (unique pairs only; a checksum decides when known)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from sonara.services.library.catalog import Arrival, MoveFacts, pair_moves, same_recording
from sonara.services.library.tags import AudioMetadata
from sonara.services.migrate import adoption, media
from sonara.services.storage import background
from sonara.services.storage.jobs import common


def test_media_settings_are_read_leniently() -> None:
    location = uuid.uuid4()
    settings = adoption.media_settings({"media_mode": "copy", "options": {
        "location_id": str(location), "authorize_move": "yes", "verify": "size",
        "libraries": {".": {}, "Jazz": {"mode": "move"}, "Odd": {"mode": "teleport"}, "Two": "zero_copy"}}})  # fmt: skip
    assert (settings.mode, settings.location_id, settings.authorize_move, settings.verify) == ("copy", location, False,
                                                                                                "size")  # fmt: skip
    assert settings.libraries["."] == adoption.LibraryChoice("copy", location)
    assert settings.libraries["Jazz"] == adoption.LibraryChoice("move", location)
    assert settings.libraries["Odd"].mode == "read_only" and any("teleport" in p for p in settings.problems)
    assert settings.libraries["Two"].mode == "zero_copy"
    assert settings.transfers
    plain = adoption.media_settings(None)
    assert (plain.mode, plain.libraries, plain.transfers) == ("read_only", {}, False)
    listed = adoption.media_settings({"options": {"libraries": ["A", "B"], "location_id": "not-a-uuid"}})
    assert set(listed.libraries) == {"A", "B"} and listed.location_id is None and listed.problems


def test_without_a_selection_every_library_but_sub_folders_is_adopted() -> None:
    settings = adoption.media_settings({"media_mode": "zero_copy"})
    assert settings.choice_for(".", "folder") == adoption.LibraryChoice("zero_copy", None)
    assert settings.choice_for("Jazz", "sub_folder") is None
    picked = adoption.media_settings({"options": {"libraries": {"Jazz": {}}}})
    assert picked.choice_for(".", "folder") is None and picked.choice_for("Jazz", "sub_folder") is not None


def test_modes_set_libraries_up() -> None:
    assert [adoption.adoption_mode(m) for m in ("zero_copy", "read_only", "copy", "cloud", "move")] == [
        "zero_copy", "read_only", "read_only", "read_only", "move"]  # fmt: skip


def test_file_keys_and_tails_never_carry_whole_paths() -> None:
    assert media.file_key("/music/a.mp3") == "/music/a.mp3"
    long = "/music/" + "x" * 600 + ".mp3"
    assert media.file_key(long).startswith("sha256:") and len(media.file_key(long)) == 71
    assert media.tail("C:\\Users\\Me\\Music\\Artist\\Album\\01.mp3") == "Artist/Album/01.mp3"
    assert media.tail("\\\\nas\\share\\a.mp3") == "share/a.mp3"
    assert media.tail("file:///Users/me/a%20b.mp3") == "Users/me/a b.mp3"
    assert media.tail("D:\\x\\..\\..\\..\\y.mp3") == "x/y.mp3"  # refused paths: names only, no drive


def test_the_scan_queue_folds_folders() -> None:
    state = media._blank()
    root = uuid.uuid4()
    media._queue_scan(state, root, "A/B")
    media._queue_scan(state, root, "A/B/C")  # inside a queued folder
    media._queue_scan(state, root, "A")  # holds the queued folder: replaces it
    assert [(s["root_id"], s["sub_path"]) for s in state["scans"]] == [(str(root), "A")]
    for n in range(media.MAX_SCAN_FOLDERS + 1):
        media._queue_scan(state, root, f"F{n}")
    assert [(s["sub_path"]) for s in state["scans"]] == [None]  # past the cap: the whole library, once
    media._queue_scan(state, root, "Z")
    assert len(state["scans"]) == 1


def _sjob(state: str, error: str | None = None, done: int = 1, total: int = 3) -> SimpleNamespace:
    return SimpleNamespace(
        state=state, error=error, name="Migration: NAS", items_done=done, items_total=total
    )


def test_a_storage_job_tells_why_the_migration_waits() -> None:
    restricted = f"{common.RESTRICTED_PREFIX}“Cloud” is restricted (budget)."
    assert media.waiting_reason(_sjob("paused", restricted))[0] == "budget"  # type: ignore[arg-type]
    assert media.waiting_reason(_sjob("paused", "The destination is full: 1 GB"))[0] == "quota"  # type: ignore[arg-type]
    window = f"{background.WAIT_PREFIX}outside the transfer window."
    assert media.waiting_reason(_sjob("running", window))[0] == "window"  # type: ignore[arg-type]
    reason, detail, _after = media.waiting_reason(_sjob("paused", "The destination is unavailable"))  # type: ignore[arg-type]
    assert reason == "storage" and "Resume it" in detail
    reason, detail, after = media.waiting_reason(_sjob("running"))  # type: ignore[arg-type]
    assert (reason, after) == ("storage", media.STORAGE_POLL) and "1 of 3" in detail


def _meta(
    title: str = "One", artists: tuple[str, ...] = ("Shared",), duration: int = 200_000
) -> AudioMetadata:
    return AudioMetadata(title=title, artists=list(artists), album="Album", duration_ms=duration)


def _facts(size: int, *, digest: bytes | None = None, title: str = "One") -> MoveFacts:
    from sonara.services.library import catalog
    from sonara.services.metadata import sources

    identity = catalog._identity(sources.embedded_values(_meta(title)))
    return MoveFacts(audio_file_id=uuid.uuid4(), relative_path=f"old/{title}.mp3", size_bytes=size,
                     duration_ms=200_000, content_hash=digest, mtime=None, identity=identity)  # fmt: skip


def test_moves_pair_only_when_certain_and_unique() -> None:
    old = _facts(1000)
    arrival = Arrival(key="new/One.mp3", size=1000, meta=_meta())
    assert same_recording(old, arrival)
    assert not same_recording(old, Arrival(key="x", size=999, meta=_meta()))
    assert not same_recording(old, Arrival(key="x", size=1000, meta=_meta(duration=230_000)))
    assert not same_recording(
        old, Arrival(key="x", size=1000, meta=_meta(title=""))
    )  # untagged: never by tags
    assert not same_recording(old, Arrival(key="x", size=1000, meta=None))
    assert pair_moves([old], [arrival]) == {"new/One.mp3": old}
    twin = _facts(1000)
    assert pair_moves([old, twin], [arrival]) == {}  # could be either: left alone
    assert pair_moves([old], [arrival, Arrival(key="other/One.mp3", size=1000, meta=_meta())]) == {}


def test_a_known_checksum_decides() -> None:
    digest = b"\x01" * 32
    old = _facts(1000, digest=digest)
    same = Arrival(key="a", size=1000, meta=None, checksum=lambda: digest)
    other = Arrival(key="b", size=1000, meta=_meta(), checksum=lambda: b"\x02" * 32)
    assert same_recording(old, same) and not same_recording(old, other)  # tags agree, bytes don't
    assert same.known_digest == digest
