"""Sonara Storage adapters against a real S3 server (moto) and a temporary folder."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import httpx
import pytest

from sonara.services.storage import flavors
from sonara.services.storage.base import (
    BASIC_CAPABILITIES,
    Capability,
    ChecksumMismatch,
    InvalidKey,
    NotSupported,
    ObjectArchived,
    ObjectNotFound,
    PreconditionFailed,
    ReadOnlyLocation,
    StorageAdapter,
)
from sonara.services.storage.local import LocalAdapter
from sonara.services.storage.s3 import S3Adapter
from tests.storage_helpers import make_bucket, s3_client

C = Capability
MiB = 1024 * 1024


def s3_adapter(
    endpoint: str, bucket: str, *, prefix: str = "", flavor: str = "minio", **kw: object
) -> S3Adapter:
    spec = flavors.require("s3", flavor)
    caps = kw.pop(
        "capabilities", spec.capabilities | {C.CONDITIONAL_WRITE, C.ARCHIVE_RESTORE, C.STORAGE_CLASSES}
    )
    return S3Adapter(
        s3_client(endpoint),
        bucket=bucket,
        prefix=prefix,
        flavor=spec,
        capabilities=caps,  # type: ignore[arg-type]
        **kw,
    )  # type: ignore[arg-type]


@pytest.fixture
def bucket(moto_s3: str) -> str:
    return make_bucket(moto_s3)


@pytest.fixture
def s3(moto_s3: str, bucket: str) -> S3Adapter:
    return s3_adapter(moto_s3, bucket, prefix="music/")


@pytest.fixture
def local(tmp_path: Path) -> LocalAdapter:
    base = tmp_path / "store"
    base.mkdir()
    return LocalAdapter(base)


@pytest.fixture(params=["s3", "local"])
def adapter(request: pytest.FixtureRequest, s3: S3Adapter, local: LocalAdapter) -> StorageAdapter:
    return s3 if request.param == "s3" else local


def test_write_head_read_ranges_copy_delete(adapter: StorageAdapter) -> None:
    data = os.urandom(300_000)
    digest = hashlib.sha256(data).digest()
    info = adapter.write_stream(
        "Artist/Album/01 Song.flac", [data[:1000], data[1000:]], size=len(data), sha256=digest
    )
    assert info.size == len(data) and info.key == "Artist/Album/01 Song.flac"
    head = adapter.head("Artist/Album/01 Song.flac")
    assert head.size == len(data) and head.last_modified.tzinfo is not None
    assert adapter.read_range("Artist/Album/01 Song.flac", 1000, 1999) == data[1000:2000]
    with adapter.open("Artist/Album/01 Song.flac", start=10, end=19) as stream:
        assert stream.content_length == 10 and stream.content_range == f"bytes 10-19/{len(data)}"
        assert b"".join(stream) == data[10:20]
    assert adapter.open("Artist/Album/01 Song.flac", start=299_990).read_all() == data[299_990:]
    whole = adapter.open("Artist/Album/01 Song.flac")
    assert whole.content_range is None and whole.read_all() == data
    copied = adapter.copy("Artist/Album/01 Song.flac", "Copies/song.flac")
    assert copied.size == len(data)
    assert adapter.read_range("Copies/song.flac", 0, 99) == data[:100]
    adapter.delete("Copies/song.flac")
    with pytest.raises(ObjectNotFound):
        adapter.head("Copies/song.flac")
    with pytest.raises(ObjectNotFound):
        adapter.read_range("missing.flac", 0, 10)


def test_conditional_write_never_overwrites(adapter: StorageAdapter, tmp_path: Path) -> None:
    source = tmp_path / "a.mp3"
    source.write_bytes(b"first")
    adapter.write_file("a.mp3", source, if_none_match=True)
    source.write_bytes(b"second")
    with pytest.raises(PreconditionFailed):
        adapter.write_file("a.mp3", source, if_none_match=True)
    assert adapter.read_range("a.mp3", 0, 100) == b"first"
    adapter.write_file("a.mp3", source)  # without the condition: replaced
    assert adapter.read_range("a.mp3", 0, 100) == b"second"


def test_wrong_checksum_is_refused(adapter: StorageAdapter) -> None:
    with pytest.raises(ChecksumMismatch):
        adapter.write_stream("bad.mp3", [b"data"], size=4, sha256=hashlib.sha256(b"other").digest())
    with pytest.raises(ObjectNotFound):
        adapter.head("bad.mp3")


@pytest.mark.parametrize("key", ["../escape", "/etc/passwd", "a/../../b", "x\x00y", "c:\\windows"])
def test_unsafe_keys_are_refused(adapter: StorageAdapter, key: str) -> None:
    with pytest.raises(InvalidKey):
        adapter.head(key)
    with pytest.raises(InvalidKey):
        adapter.write_stream(key, [b"x"], size=1)


def test_list_paginates_over_more_than_1000_keys(moto_s3: str, bucket: str) -> None:
    client = s3_client(moto_s3)
    for i in range(1205):
        client.put_object(Bucket=bucket, Key=f"lib/{i:05d}.mp3", Body=b"x")
    client.put_object(Bucket=bucket, Key="elsewhere/outside.mp3", Body=b"x")
    adapter = s3_adapter(moto_s3, bucket, prefix="lib/")
    keys: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = adapter.list("", cursor=cursor)
        keys.extend(o.key for o in page.objects)
        pages += 1
        cursor = page.cursor
        if not cursor:
            break
    assert pages == 2 and len(keys) == 1205 and keys[0] == "00000.mp3" and "outside.mp3" not in keys
    usage = adapter.usage()
    assert usage.used_bytes == 1205 and usage.object_count == 1205


def test_local_list_paginates_and_delimits(local: LocalAdapter) -> None:
    for i in range(25):
        local.write_stream(f"A/{i:02d}.mp3", [b"xy"], size=2)
    local.write_stream("B/one.mp3", [b"z"], size=1)
    local.write_stream("top.mp3", [b"z"], size=1)
    first = local.list("A/", limit=10)
    assert [o.key for o in first.objects][:2] == ["A/00.mp3", "A/01.mp3"] and first.cursor == "A/09.mp3"
    rest = local.list("A/", cursor=first.cursor, limit=100)
    assert len(rest.objects) == 15 and rest.cursor is None
    folders = local.list("", delimiter="/")
    assert folders.prefixes == ["A/", "B/"] and [o.key for o in folders.objects] == ["top.mp3"]
    usage = local.usage()
    assert usage.used_bytes == 52 and usage.object_count == 27 and usage.free_bytes


def test_multipart_upload(moto_s3: str, bucket: str, tmp_path: Path) -> None:
    adapter = s3_adapter(
        moto_s3, bucket, options={"multipart_threshold_bytes": 6 * MiB, "multipart_part_bytes": 5 * MiB}
    )
    source = tmp_path / "big.flac"
    source.write_bytes(os.urandom(12 * MiB + 123))
    digest = hashlib.sha256(source.read_bytes()).digest()
    info = adapter.write_file("big.flac", source, sha256=digest)
    assert info.size == source.stat().st_size
    head = adapter.head("big.flac")
    assert head.etag is not None and head.etag.endswith("-3")  # three parts
    assert head.checksum_sha256 is None  # a multipart checksum is never taken for the content's SHA-256
    assert adapter.read_range("big.flac", 6 * MiB, 6 * MiB + 9) == source.read_bytes()[6 * MiB : 6 * MiB + 10]
    assert not s3_client(moto_s3).list_multipart_uploads(Bucket=bucket).get("Uploads")


def test_failed_multipart_upload_is_aborted(
    moto_s3: str, bucket: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = s3_adapter(
        moto_s3, bucket, options={"multipart_threshold_bytes": 6 * MiB, "multipart_part_bytes": 5 * MiB}
    )
    source = tmp_path / "big.flac"
    source.write_bytes(os.urandom(11 * MiB))
    real = adapter.client.upload_part
    calls = {"n": 0}

    def flaky(**kw: object) -> object:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("connection dropped")
        return real(**kw)

    monkeypatch.setattr(adapter.client, "upload_part", flaky)
    with pytest.raises(Exception):  # noqa: B017, PT011 - the adapter maps it; what matters is the cleanup
        adapter.write_file("big.flac", source)
    assert not s3_client(moto_s3).list_multipart_uploads(Bucket=bucket).get("Uploads")
    with pytest.raises(ObjectNotFound):
        adapter.head("big.flac")


def test_server_side_copy_between_buckets_of_one_provider(moto_s3: str) -> None:
    a, b = make_bucket(moto_s3), make_bucket(moto_s3)
    src = s3_adapter(moto_s3, a, provider_id=None)
    dest = s3_adapter(moto_s3, b, prefix="replica/", provider_id=None)
    src.write_stream("x.mp3", [b"payload"], size=7)
    info = dest.copy("x.mp3", "x.mp3", src=src)
    assert info.size == 7 and dest.read_range("x.mp3", 0, 6) == b"payload"
    assert s3_client(moto_s3).head_object(Bucket=b, Key="replica/x.mp3")["ContentLength"] == 7


def test_copy_streams_between_kinds(s3: S3Adapter, local: LocalAdapter) -> None:
    s3.write_stream("song.mp3", [b"remote bytes"], size=12)
    local.copy("song.mp3", "song.mp3", src=s3)
    assert local.read_range("song.mp3", 0, 100) == b"remote bytes"
    local.write_stream("other.mp3", [b"local bytes"], size=11)
    s3.copy("other.mp3", "other.mp3", src=local)
    assert s3.read_range("other.mp3", 0, 100) == b"local bytes"


def test_presigned_url_serves_ranges(s3: S3Adapter) -> None:
    data = os.urandom(5000)
    s3.write_stream("track.mp3", [data], size=len(data))
    url = s3.presign("track.mp3", expires_s=60, filename="My Song.mp3", content_type="audio/mpeg")
    assert "X-Amz-Signature" in url and "/music/track.mp3" in url
    response = httpx.get(url, headers={"Range": "bytes=100-199"})
    assert response.status_code == 206 and response.content == data[100:200]
    assert response.headers["content-type"] == "audio/mpeg"


def test_presign_needs_the_capability(moto_s3: str, bucket: str, local: LocalAdapter) -> None:
    with pytest.raises(NotSupported):
        local.presign("x", expires_s=60)
    generic = s3_adapter(moto_s3, bucket, flavor="generic", capabilities=BASIC_CAPABILITIES)
    with pytest.raises(NotSupported):
        generic.presign("x", expires_s=60)


def test_archive_and_restore(moto_s3: str, bucket: str) -> None:
    adapter = s3_adapter(moto_s3, bucket, flavor="aws")
    s3_client(moto_s3).put_object(Bucket=bucket, Key="cold.flac", Body=b"frozen", StorageClass="GLACIER")
    head = adapter.head("cold.flac")
    assert head.archived and head.storage_class == "GLACIER" and head.restore is None
    listed = adapter.list("").objects
    assert listed[0].archived
    with pytest.raises(ObjectArchived):
        adapter.read_range("cold.flac", 0, 5)
    state = adapter.restore("cold.flac", days=2)
    assert state.in_progress is False and state.expires_at is not None
    assert not adapter.head("cold.flac").archived
    assert adapter.read_range("cold.flac", 0, 5) == b"frozen"


def test_read_only_adapters_refuse_writes(moto_s3: str, bucket: str, tmp_path: Path) -> None:
    for adapter in (s3_adapter(moto_s3, bucket, read_only=True), LocalAdapter(tmp_path, read_only=True)):
        with pytest.raises(ReadOnlyLocation):
            adapter.write_stream("x.mp3", [b"x"], size=1)
        with pytest.raises(ReadOnlyLocation):
            adapter.delete("x.mp3")


def test_local_writes_are_atomic_and_stay_inside(local: LocalAdapter, tmp_path: Path) -> None:
    local.write_stream("a/b.mp3", [b"data"], size=4)
    assert not [p for p in local.base.rglob("*") if ".sonara-tmp-" in p.name]
    assert local.local_path("a/b.mp3") == (local.base / "a" / "b.mp3").resolve()
    with pytest.raises(ChecksumMismatch):
        local.write_stream("a/c.mp3", [b"abc"], size=5)
    assert not (local.base / "a" / "c.mp3").exists()
    assert not [p for p in local.base.rglob("*") if ".sonara-tmp-" in p.name]


def test_connection_test_probes(s3: S3Adapter, local: LocalAdapter) -> None:
    def fetch(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
        response = httpx.get(url, headers=headers)
        return response.status_code, response.content

    s3.fetch = fetch
    report = s3.test()
    assert report.ok, report.problems
    steps = {s.key: s for s in report.steps}
    assert {"list", "write", "head", "range", "presign", "copy", "delete"} <= set(steps)
    assert report.capabilities["presigned_urls"] is True and report.capabilities["conditional_write"] is True
    assert report.capabilities["multipart_upload"] is True and report.capabilities["versioning"] is False
    assert "checksum_sha256" in report.capabilities and "content_md5" in report.capabilities
    assert not s3.list("").objects  # the test objects were removed
    local_report = local.test()
    assert local_report.ok and not [s.key for s in local_report.steps if s.skipped]
    read_only = LocalAdapter(local.base, read_only=True).test()
    assert read_only.ok and {s.key for s in read_only.steps if s.skipped} == {
        "write",
        "head",
        "range",
        "copy",
        "delete",
    }
