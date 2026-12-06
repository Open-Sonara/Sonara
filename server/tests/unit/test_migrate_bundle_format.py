"""Sonara migration bundles (Phase 38, builder MP) without a database: the manifest is validated before a single record
is read (format, version, the file list, every checksum, the archive caps against traversal, links, oversized members,
zip bombs and too many files), records parse into their types (an unreadable line is an item failure, not the end of
the import), and export helpers keep spreadsheets from running cells as formulas and strip secrets from settings."""

from __future__ import annotations

import hashlib
import json
import stat
import zipfile
from pathlib import Path
from typing import Any

import pytest

from sonara.services.migrate import archives, bundles, exports
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.module import InvalidRecord
from sonara.services.migrate.base import UnreadableFile
from sonara.services.migrate.sonara_data import (
    LyricsRecord,
    PreferencesRecord,
    SettingsRecord,
    WorkflowRecord,
    origin_of,
    qualify,
    scrub,
)

ORIGIN = "6f1c1d2e-0000-4000-8000-000000000001"
PLAYLIST = {"source_id": f"{ORIGIN}:p1", "name": "Road trip",
            "items": [{"track": {"source_id": f"{ORIGIN}:t1", "title": "First"}, "position": 0},
                      {"track": {"source_id": f"{ORIGIN}:t1", "title": "First"}, "position": 1}]}  # fmt: skip


def _manifest(files: dict[str, bytes], **overrides: Any) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "format": bundles.BUNDLE_FORMAT, "format_version": bundles.FORMAT_VERSION, "sonara_version": "1.10.0",
        "instance_id": ORIGIN, "exported_at": "2026-12-06T10:00:00+00:00", "scope": "personal",
        "categories": ["playlists"], "counts": {"playlists": 1},
        "members": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        "member_info": {name: {"category": "playlists", "user": "", "records": 1, "origins": [ORIGIN]}
                        for name in files},
        "media": [], "exported_by": "00000000-0000-4000-8000-0000000000aa",
    }  # fmt: skip
    manifest.update(overrides)
    return manifest


def _bundle(path: Path, members: dict[str, bytes] | None = None, *, manifest: dict[str, Any] | None = None,
            extra: dict[str, bytes] | None = None) -> Path:  # fmt: skip
    members = (
        members if members is not None else {"data/playlists.jsonl": (json.dumps(PLAYLIST) + "\n").encode()}
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in {**members, **(extra or {})}.items():
            archive.writestr(name, data)
        archive.writestr(
            bundles.MANIFEST, json.dumps(manifest if manifest is not None else _manifest(members))
        )
    return path


def _reason(path: Path) -> str:
    with pytest.raises(UnreadableFile) as caught:
        bundles.read_manifest(path)
    return str(caught.value.details["reason"])


def test_a_valid_bundle_is_read_member_by_member(tmp_path: Path) -> None:
    path = _bundle(tmp_path / "ok.sonara-migration.zip")
    manifest = bundles.read_manifest(path)
    assert (manifest.scope, manifest.instance_id, manifest.counts) == ("personal", ORIGIN, {"playlists": 1})
    assert manifest.member_for("playlists", "") == "data/playlists.jsonl" and manifest.users() == []
    name = "data/playlists.jsonl"
    lines = list(bundles.member_lines(path, name, manifest.members[name]))
    assert [n for n, _ in lines] == [0]
    record = bundles.parse("playlists", lines[0][1])
    assert isinstance(record, rec.PlaylistRecord)
    # order and duplicates travel as they are
    assert [(i.position, i.track.source_id) for i in record.items] == [
        (0, f"{ORIGIN}:t1"),
        (1, f"{ORIGIN}:t1"),
    ]
    # reading from a line on (a resumed page) skips the lines before it
    assert list(bundles.member_lines(path, name, manifest.members[name], start=1)) == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"format": "something-else"}, "malformed"),
        ({"format_version": bundles.FORMAT_VERSION + 1}, "unknown_version"),
        ({"format_version": "1"}, "malformed"),
        ({"scope": "everyone"}, "malformed"),
        ({"instance_id": ""}, "malformed"),
        ({"members": {"data/playlists.jsonl": "not-a-checksum"}}, "malformed"),
    ],
)
def test_manifests_that_arent_this_format_are_refused(
    tmp_path: Path, change: dict[str, Any], reason: str
) -> None:
    members = {"data/playlists.jsonl": b"{}\n"}
    path = _bundle(tmp_path / "b.zip", members, manifest=_manifest(members, **change))
    assert _reason(path) == reason


def test_a_newer_format_version_names_the_version_and_isnt_guessed(tmp_path: Path) -> None:
    members = {"data/playlists.jsonl": b"{}\n"}
    path = _bundle(tmp_path / "b.zip", members, manifest=_manifest(members, format_version=7))
    with pytest.raises(UnreadableFile) as caught:
        bundles.read_manifest(path)
    assert "format version 7" in caught.value.message and caught.value.details["reason"] == "unknown_version"


def test_changed_missing_and_unlisted_files_are_refused(tmp_path: Path) -> None:
    members = {"data/playlists.jsonl": b'{"source_id": "x:1", "name": "A"}\n'}
    tampered = _manifest(members)
    tampered["members"]["data/playlists.jsonl"] = hashlib.sha256(b"something else").hexdigest()
    assert _reason(_bundle(tmp_path / "changed.zip", members, manifest=tampered)) == "checksum"
    # the checksum isn't checked without verify (capabilities), but it is before records are read
    path = tmp_path / "changed.zip"
    manifest = bundles.read_manifest(path, verify=False)
    with pytest.raises(UnreadableFile) as caught:
        list(bundles.member_lines(path, "data/playlists.jsonl", manifest.members["data/playlists.jsonl"]))
    assert caught.value.details["reason"] == "checksum"

    listed = _manifest({**members, "data/favorites.jsonl": b""})
    assert _reason(_bundle(tmp_path / "missing.zip", members, manifest=listed)) == "missing"
    assert _reason(_bundle(tmp_path / "extra.zip", members, manifest=_manifest(members),
                           extra={"notes.txt": b"hello"})) == "unexpected_member"  # fmt: skip
    odd = {"data/Playlists.JSONL": b"{}\n"}  # listed, but not named as the format says
    assert _reason(_bundle(tmp_path / "odd.zip", odd)) == "unexpected_member"
    with zipfile.ZipFile(tmp_path / "nomanifest.zip", "w") as archive:
        archive.writestr("data/playlists.jsonl", b"{}\n")
    assert _reason(tmp_path / "nomanifest.zip") == "malformed"
    (tmp_path / "garbage.zip").write_bytes(b"PK\x03\x04 not really a zip")
    assert _reason(tmp_path / "garbage.zip") == "not_an_archive"


def test_unsafe_archives_are_refused_before_anything_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traversal
    with zipfile.ZipFile(tmp_path / "traversal.zip", "w") as archive:
        archive.writestr("../../etc/cron.d/evil", b"* * * * * root sh")
        archive.writestr(bundles.MANIFEST, json.dumps(_manifest({})))
    assert _reason(tmp_path / "traversal.zip") == "unsafe_path"
    with zipfile.ZipFile(tmp_path / "absolute.zip", "w") as archive:
        archive.writestr("/data/playlists.jsonl", b"{}")
    assert _reason(tmp_path / "absolute.zip") == "unsafe_path"

    # a symbolic link
    with zipfile.ZipFile(tmp_path / "link.zip", "w") as archive:
        info = zipfile.ZipInfo("data/playlists.jsonl")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "/etc/passwd")
        archive.writestr(bundles.MANIFEST, json.dumps(_manifest({})))
    assert _reason(tmp_path / "link.zip") == "link"

    # a zip bomb: a member that unpacks to far more than it takes
    bomb = {"data/history.jsonl": b"\n" * (4 * 1024 * 1024)}
    assert _reason(_bundle(tmp_path / "bomb.zip", bomb)) == "ratio"

    # caps narrowed for the test: an oversized member, too many members, too much in all
    big = {"data/playlists.jsonl": (json.dumps(PLAYLIST) + "\n").encode() * 20}
    monkeypatch.setattr(bundles, "LIMITS", archives.Limits(max_member_bytes=500))
    assert _reason(_bundle(tmp_path / "big.zip", big)) == "member_too_large"
    many = {f"data/playlists/{i:08d}-0000-4000-8000-000000000000.jsonl": b"{}\n" for i in range(12)}
    monkeypatch.setattr(bundles, "LIMITS", archives.Limits(max_members=10))
    assert _reason(_bundle(tmp_path / "many.zip", many)) == "too_many_members"
    monkeypatch.setattr(bundles, "LIMITS", archives.Limits(max_total_bytes=1000))
    assert _reason(_bundle(tmp_path / "total.zip", big)) == "too_large"


def test_a_line_over_the_cap_is_refused_and_a_broken_line_is_an_item_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    members = {"data/playlists.jsonl": b'{"source_id": "x:1", "name": "A"}\nnot json\n' + b"[1, 2]\n"}
    path = _bundle(tmp_path / "lines.zip", members)
    manifest = bundles.read_manifest(path)
    name = "data/playlists.jsonl"
    values = [v for _, v in bundles.member_lines(path, name, manifest.members[name])]
    assert isinstance(bundles.parse("playlists", values[0]), rec.PlaylistRecord)
    assert isinstance(values[1], InvalidRecord) and "line 2" in str(values[1])
    assert isinstance(bundles.parse("playlists", values[2]), InvalidRecord)  # a list isn't a record
    monkeypatch.setattr(bundles, "LINE_MAX", 16)
    with pytest.raises(UnreadableFile) as caught:
        list(bundles.member_lines(path, name, manifest.members[name]))
    assert caught.value.details["reason"] == "too_big_to_load"


def test_bundle_only_records_parse_with_their_caps() -> None:
    lyrics = bundles.parse("lyrics", {"source_id": f"{ORIGIN}:t1", "track": {"source_id": f"{ORIGIN}:t1",
                                                                             "title": "First"},
                                      "source": "user", "synced_lrc": "[00:01.00] la" * 3, "offset_ms": 10**9})  # fmt: skip
    assert isinstance(lyrics, LyricsRecord) and lyrics.offset_ms == 600_000 and lyrics.synced_lrc
    assert len(lyrics.synced_lrc) > 30  # long text isn't cut at a title's length
    prefs = bundles.parse("preferences", {"source_id": "a:u", "values": {"theme": "dark"}})
    assert isinstance(prefs, PreferencesRecord) and prefs.values == {"theme": "dark"}
    assert isinstance(bundles.parse("preferences", {"source_id": "a:u", "values": "dark"}), InvalidRecord)
    settings = bundles.parse(
        "settings", {"source_id": "a:lyrics", "group": "lyrics", "value": {"prefetch": False}}
    )
    assert isinstance(settings, SettingsRecord) and settings.group == "lyrics"
    workflow = bundles.parse("automation", {"source_id": "a:w", "name": "Nightly", "scope": "system",
                                            "portable": {"format": "sonara-flow"}})  # fmt: skip
    assert isinstance(workflow, WorkflowRecord) and workflow.scope == "system"
    assert isinstance(bundles.parse("automation", {"source_id": "a:w", "portable": "x" * 10}), InvalidRecord)
    assert isinstance(bundles.parse("media", {"source_id": "a:m"}), InvalidRecord)  # bundles don't carry it


def test_origin_qualified_ids() -> None:
    assert qualify(ORIGIN, "abc") == f"{ORIGIN}:abc"
    assert origin_of(f"{ORIGIN}:track:abc") == (ORIGIN, "track:abc")
    assert origin_of("no-origin") is None and origin_of(":x") is None


def test_settings_lose_secrets_credentialed_urls_and_absolute_paths() -> None:
    value = {"prefetch": True, "api_key": "k-123", "nested": {"client_secret": "s", "keep": 1},
             "feed": "https://bob:hunter2@example.org/feed", "public": "https://example.org/feed",
             "folder": "/srv/music", "windows": "C:\\Music", "unc": "\\\\nas\\share", "list": ["/etc", "ok"]}  # fmt: skip
    cleaned = scrub(value)
    assert cleaned == {"prefetch": True, "nested": {"keep": 1}, "public": "https://example.org/feed",
                       "list": ["ok"]}  # fmt: skip


def test_csv_cells_never_run_as_formulas() -> None:
    assert exports.cell('=HYPERLINK("http://evil")') == '\'=HYPERLINK("http://evil")'
    for text in ("+1", "-2", "@SUM(A1)", "\tx", "\rx"):
        assert exports.cell(text).startswith("'")
    assert exports.cell("Plain title") == "Plain title" and exports.cell(None) == ""
    assert exports.cell(True) == "true" and exports.cell(["a", "b"]) == "a, b"
    assert exports.cell("bell\x07") == "bell"


def test_choosing_media_includes_the_audio_unless_the_option_says_no() -> None:
    from sonara.core.errors import ValidationFailed

    # no account list: nothing to look up, so no database is needed
    assert bundles.clean_options(None, None, "server", {}) == {}  # type: ignore[arg-type]
    assert bundles.clean_options(None, None, "server", {"media": False}) == {"media": False}  # type: ignore[arg-type]
    assert bundles.clean_options(None, None, "server", {"media": True}) == {"media": True}  # type: ignore[arg-type]
    with pytest.raises(ValidationFailed):
        bundles.clean_options(None, None, "personal", {"media": True})  # type: ignore[arg-type]
