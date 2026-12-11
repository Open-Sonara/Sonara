"""The command-line recovery's repository reader (Phase 40, decisions §11): what a manifest or files list may name, so
a malicious or damaged repository can't make a restore write outside its folders."""

from __future__ import annotations

import gzip
import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from sonara.services.vault import recovery_reader as reader

OBJECT = "objects/ab/" + "ab" + "0" * 62
SHA = "1" * 64


def _entry(**fields: Any) -> dict[str, Any]:
    return {"op": "add", "t": "audio", "path": "Artist/Album/01.flac", "obj": OBJECT, "sha256": SHA, "size": 3,
            **fields}  # fmt: skip


@pytest.mark.parametrize(
    "name",
    ["objects/ab/" + "cd" + "0" * 62, "objects/../keys/x", "keys/vk_0123456789.json", "/objects/ab/" + "ab" + "0" * 62,
     "objects/AB/" + "AB" + "0" * 62, "points/x.json", "", None, 7],
)  # fmt: skip
def test_object_names_outside_the_objects_folder_are_refused(name: Any) -> None:
    with pytest.raises(reader.Unsafe):
        reader.check_object_name(name)


def test_object_names_inside_the_objects_folder_are_accepted() -> None:
    assert reader.check_object_name(OBJECT) == OBJECT


@pytest.mark.parametrize(
    "path",
    ["../x.flac", "a/../../x.flac", "/etc/passwd", "C:/Windows/x.dll", "c:x", "a\\..\\x", "a//b", "./a", "a/./b",
     "a/\x00b", "a/\nb", "", None, "x" * 5000],
)  # fmt: skip
def test_file_paths_that_could_leave_their_folder_are_refused(path: Any) -> None:
    with pytest.raises(reader.Unsafe):
        reader.parse_entry(_entry(path=path))


def test_a_valid_entry_keeps_its_folder_relative_path() -> None:
    entry = reader.parse_entry(_entry(root=str(uuid.uuid4())))
    assert entry.path == "Artist/Album/01.flac" and entry.restorable and entry.key.startswith("audio:")
    secret = reader.parse_entry(_entry(t="file", path="config/secret.key"))
    assert secret.key == "file::config/secret.key"
    with pytest.raises(reader.Unsafe):
        reader.parse_entry(_entry(t="script"))
    with pytest.raises(reader.Unsafe):
        reader.parse_entry(_entry(sha256="nope"))
    skipped = reader.parse_entry(_entry(state="missing_at_capture", obj=None, sha256=None))
    assert not skipped.restorable


def test_lists_with_an_oversized_or_unreadable_line_are_refused(tmp_path: Path) -> None:
    good = tmp_path / "good.jsonl.gz"
    good.write_bytes(gzip.compress(b"\n".join(json.dumps(_entry(size=i)).encode() for i in range(3)) + b"\n"))
    assert [r["size"] for r in reader.iter_jsonl(good)] == [0, 1, 2]
    for name, raw in (("huge", json.dumps(_entry(pad="x" * (reader.MAX_LINE_BYTES + 1))).encode()),
                      ("broken", b"{not json\n"), ("list", b"[1, 2]\n")):  # fmt: skip
        path = tmp_path / f"{name}.jsonl.gz"
        path.write_bytes(gzip.compress(raw))
        with pytest.raises(reader.Unsafe):
            list(reader.iter_jsonl(path))


def test_point_manifests_must_name_their_own_point_and_parts() -> None:
    point_id = uuid.uuid4()
    manifest = {"id": str(point_id), "kind": "full", "status": "complete", "key_id": None,
                "database": {"object": OBJECT, "sha256": SHA, "size": 10},
                "files": {"object": f"points/{point_id}.files.jsonl.gz", "sha256": SHA, "size": 10}}  # fmt: skip
    info = reader.parse_point(manifest, point_id)
    assert info.database is not None and info.files is not None and info.status == "complete"
    with pytest.raises(reader.Unsafe):
        reader.parse_point(manifest, uuid.uuid4())  # another point's manifest
    other = uuid.uuid4()
    for bad in ({"files": {"object": f"points/{other}.files.jsonl.gz", "sha256": SHA}},
                {"database": {"object": "../../etc/passwd", "sha256": SHA}},
                {"database": {"object": OBJECT, "sha256": "short"}}, {"key_id": "../../x"},
                {"parent": "not-a-uuid"}, {"database": "objects"}):  # fmt: skip
        with pytest.raises(reader.Unsafe):
            reader.parse_point({**manifest, **bad}, point_id)
    odd = reader.parse_point({**manifest, "status": "weird", "kind": "other"}, point_id)
    assert (odd.status, odd.kind) == ("partial", "full")  # unknown states are never read as complete


def test_key_files_over_the_limit_are_refused(tmp_path: Path) -> None:
    huge = tmp_path / "kit.txt"
    huge.write_bytes(b"#" * (reader.KEY_FILE_MAX + 1))
    with pytest.raises(reader.RepositoryError, match="too large"):
        reader.keys_from_file(huge, reader.KeyMaterial())
    junk = tmp_path / "junk.txt"
    junk.write_text("hello")
    with pytest.raises(reader.RepositoryError):
        reader.keys_from_file(junk, reader.KeyMaterial())
    assert "AGE-SECRET-KEY" not in repr(reader.KeyMaterial(identities=["AGE-SECRET-KEY-1XYZ"]))
