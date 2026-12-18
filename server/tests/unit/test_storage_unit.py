"""Sonara Storage: pure logic (keys, restore headers, checksums, endpoints, the RangeReader, safe 422 messages)."""

from __future__ import annotations

import base64
import hashlib
import io
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sonara.core.config import get_settings
from sonara.services.storage import endpoints, flavors
from sonara.services.storage.base import (
    EndpointNotAllowed,
    InvalidKey,
    ListPage,
    ObjectInfo,
    ReadStream,
    StorageAdapter,
    normalize_prefix,
    validate_key,
)
from sonara.services.storage.rangeio import RangeReader
from sonara.services.storage.s3 import full_object_sha256, is_archived, parse_restore


@pytest.mark.parametrize(
    "key",
    ["a.flac", "Artist/Album/01 Song.flac", ".sonara-test/abc", "ünïcødé/曲.mp3", "a b/c (2).ogg"],
)
def test_valid_keys(key: str) -> None:
    assert validate_key(key) == key


@pytest.mark.parametrize(
    "key",
    ["", "/abs/path.mp3", "../escape.mp3", "a/../../b", "a/./b", "a//b", "trailing/", "back\\slash",
     "C:/windows", "nul\x00byte", "line\nbreak", "tab\tkey", "del\x7f"],
)  # fmt: skip
def test_invalid_keys(key: str) -> None:
    with pytest.raises(InvalidKey):
        validate_key(key)


def test_key_length_counts_the_prefix() -> None:
    assert validate_key("a" * 1000, prefix="p/" * 10)
    with pytest.raises(InvalidKey):
        validate_key("a" * 1000, prefix="p" * 30)
    with pytest.raises(InvalidKey):
        validate_key("é" * 513)  # 1026 bytes of UTF-8


def test_prefixes_are_normalized() -> None:
    assert normalize_prefix("") == ""
    assert normalize_prefix(None) == ""
    assert normalize_prefix("/music/") == "music/"
    assert normalize_prefix("music/lossless") == "music/lossless/"
    with pytest.raises(InvalidKey):
        normalize_prefix("music/../other")


def test_restore_header_parsing() -> None:
    assert parse_restore(None) is None
    assert parse_restore("garbage") is None
    ongoing = parse_restore('ongoing-request="true"')
    assert ongoing is not None and ongoing.in_progress and ongoing.expires_at is None
    done = parse_restore('ongoing-request="false", expiry-date="Fri, 21 Dec 2012 00:00:00 GMT"')
    assert done is not None and not done.in_progress
    assert done.expires_at == datetime(2012, 12, 21, tzinfo=UTC)


def test_archived_needs_a_completed_unexpired_restore() -> None:
    aws = flavors.require("s3", "aws")
    future = datetime.now(UTC) + timedelta(days=1)
    past = datetime.now(UTC) - timedelta(days=1)
    from sonara.services.storage.base import RestoreState

    assert is_archived(aws, "GLACIER", None)
    assert is_archived(aws, "DEEP_ARCHIVE", RestoreState(in_progress=True))
    assert not is_archived(aws, "GLACIER", RestoreState(in_progress=False, expires_at=future))
    assert is_archived(aws, "GLACIER", RestoreState(in_progress=False, expires_at=past))
    assert not is_archived(aws, "GLACIER_IR", None)  # instant retrieval
    assert not is_archived(aws, "STANDARD", None)
    gcs = flavors.require("s3", "gcs")
    assert not is_archived(gcs, "ARCHIVE", None)  # readable at once on Google Cloud Storage


def test_multipart_checksums_are_never_content_checksums() -> None:
    digest = hashlib.sha256(b"data").digest()
    value = base64.b64encode(digest).decode()
    assert full_object_sha256({"ChecksumSHA256": value, "ETag": '"abc"'}) == digest
    assert (
        full_object_sha256({"ChecksumSHA256": value, "ChecksumType": "FULL_OBJECT", "ETag": '"abc-3"'})
        == digest
    )
    assert full_object_sha256({"ChecksumSHA256": value + "-3"}) is None
    assert full_object_sha256({"ChecksumSHA256": value, "ChecksumType": "COMPOSITE"}) is None
    assert (
        full_object_sha256({"ChecksumSHA256": value, "ETag": '"abc-2"'}) is None
    )  # multipart, type unstated
    assert full_object_sha256({"ChecksumSHA256": "not base64!"}) is None
    assert full_object_sha256({}) is None


def test_flavor_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flavors, "_module_loaders", [])  # modules add theirs from the database
    listing = {(f.kind, f.flavor): f for f in flavors.listing()}
    assert {("local", "disk"), ("local", "smb"), ("local", "nfs"), ("s3", "aws"), ("s3", "r2"), ("s3", "b2"),
            ("s3", "wasabi"), ("s3", "mega"), ("s3", "minio"), ("s3", "garage"), ("s3", "gcs"), ("s3", "generic")} <= set(listing)  # fmt: skip
    r2 = listing[("s3", "r2")]
    assert (
        r2.endpoint_for(region=None, options={"account_id": "a" * 32})
        == f"https://{'a' * 32}.r2.cloudflarestorage.com"
    )
    assert r2.endpoint_for(region=None, options={}) is None
    assert (
        listing[("s3", "b2")].endpoint_for(region="us-west-004", options={})
        == "https://s3.us-west-004.backblazeb2.com"
    )
    assert listing[("s3", "wasabi")].pricing_defaults == {"minimum_storage_days": 90}
    mega = listing[("s3", "mega")]  # its endpoints come from MEGA's own list, and no price is assumed
    assert mega.requires_endpoint and mega.endpoint_for(region="eu-amsterdam", options={}) is None
    assert mega.pricing_defaults == {} and not mega.storage_classes
    generic = listing[("s3", "generic")].to_dict()
    assert generic["capabilities"] == ["delete", "head", "list", "range_read", "read", "write"]
    fields = {f["key"]: f for f in listing[("s3", "aws")].to_dict()["fields"]}
    assert (
        fields["secret_access_key"]["type"] == "secret"
        and fields["secret_access_key"]["target"] == "credential"
    )


# --- endpoints ------------------------------------------------------------------------------------------------------


@pytest.fixture
def no_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "storage_allow_loopback", False)


@pytest.fixture
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    table = {"s3.example.com": "93.184.216.34", "minio.lan": "192.168.1.20", "meta.example": "169.254.169.254",
             "self.example": "127.0.0.1"}  # fmt: skip

    def resolver(host: str, port: int, **kw: Any) -> list[Any]:
        if host not in table:
            raise OSError("no such host")
        return [(2, 1, 6, "", (table[host], port))]

    from sonara.core import outbound

    monkeypatch.setattr(outbound, "resolver", resolver)
    return table


def test_endpoints_need_https_unless_private_access_is_allowed(
    fake_dns: dict[str, str], no_loopback: None
) -> None:
    assert endpoints.validate("https://s3.example.com", allow_private=False) == "https://s3.example.com"
    assert (
        endpoints.validate("https://s3.example.com:9000/", allow_private=False)
        == "https://s3.example.com:9000"
    )
    with pytest.raises(EndpointNotAllowed, match="https"):
        endpoints.validate("http://s3.example.com", allow_private=False)
    with pytest.raises(EndpointNotAllowed):
        endpoints.validate("ftp://s3.example.com", allow_private=False)
    with pytest.raises(EndpointNotAllowed, match="user name"):
        endpoints.validate("https://key:secret@s3.example.com", allow_private=False)
    with pytest.raises(EndpointNotAllowed, match="without a path"):
        endpoints.validate("https://s3.example.com/bucket", allow_private=False)
    with pytest.raises(EndpointNotAllowed, match="resolved"):
        endpoints.validate("https://unknown.example", allow_private=False)


def test_private_endpoints_need_both_switches(fake_dns: dict[str, str], no_loopback: None) -> None:
    with pytest.raises(EndpointNotAllowed, match="private network"):
        endpoints.validate("https://minio.lan", allow_private=False)
    with pytest.raises(EndpointNotAllowed, match="private network"):
        endpoints.validate("https://10.0.0.5:9000", allow_private=False)
    assert endpoints.validate("http://minio.lan:9000", allow_private=True) == "http://minio.lan:9000"
    # link-local (cloud metadata) and loopback are never allowed, private access or not
    with pytest.raises(EndpointNotAllowed, match="reserved"):
        endpoints.validate("http://meta.example", allow_private=True)
    with pytest.raises(EndpointNotAllowed, match="this server"):
        endpoints.validate("http://self.example", allow_private=True)
    with pytest.raises(EndpointNotAllowed, match="this server"):
        endpoints.validate("http://127.0.0.1:9000", allow_private=True)


def test_loopback_only_with_the_test_flag(fake_dns: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "storage_allow_loopback", True)
    assert endpoints.validate("http://127.0.0.1:9000", allow_private=False) == "http://127.0.0.1:9000"
    with pytest.raises(EndpointNotAllowed, match="https"):  # the flag doesn't open plain http to other hosts
        endpoints.validate("http://s3.example.com", allow_private=False)


def test_private_allowed_needs_the_setting_and_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.settings import StorageSettings
    from sonara.services.storage import config

    monkeypatch.setattr(config, "settings", lambda db: StorageSettings(allow_private_endpoints=True))
    assert endpoints.private_allowed(None, True) is True  # type: ignore[arg-type]
    assert endpoints.private_allowed(None, False) is False  # type: ignore[arg-type]
    monkeypatch.setattr(config, "settings", lambda db: StorageSettings(allow_private_endpoints=False))
    assert endpoints.private_allowed(None, True) is False  # type: ignore[arg-type]


# --- RangeReader --------------------------------------------------------------------------------------------------


class MemoryAdapter(StorageAdapter):
    """Just enough adapter for the RangeReader: ranged reads from bytes, counted."""

    kind = "memory"

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.reads: list[tuple[int, int]] = []

    def list(self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000,
             delimiter: str | None = None) -> ListPage:  # fmt: skip
        raise NotImplementedError

    def head(self, key: str) -> ObjectInfo:
        return ObjectInfo(key=key, size=len(self.data), last_modified=datetime.now(UTC))

    def open(self, key: str, *, start: int = 0, end: int | None = None) -> ReadStream:
        raise NotImplementedError

    def read_range(self, key: str, start: int, end: int) -> bytes:
        self.reads.append((start, end))
        return self.data[start : end + 1]

    def write_file(self, key: str, path: Path, **kw: Any) -> ObjectInfo:
        raise NotImplementedError

    def write_stream(self, key: str, chunks: Iterable[bytes], *, size: int | None, **kw: Any) -> ObjectInfo:
        raise NotImplementedError

    def copy(self, src_key: str, dest_key: str, *, src: StorageAdapter | None = None) -> ObjectInfo:
        raise NotImplementedError

    def delete(self, key: str, *, version: str | None = None) -> None:
        raise NotImplementedError


def test_range_reader_reads_like_a_file() -> None:
    data = bytes(range(256)) * 4000  # 1 MB
    adapter = MemoryAdapter(data)
    reader = RangeReader(adapter, "x.bin", block_size=4096, cache_blocks=8)
    assert reader.size == len(data) and reader.seekable() and reader.readable()
    assert reader.read(10) == data[:10]
    assert reader.tell() == 10
    reader.seek(-128, io.SEEK_END)
    assert reader.read() == data[-128:]
    reader.seek(100_000)
    assert reader.read(5000) == data[100_000:105_000]
    reader.seek(5, io.SEEK_CUR)
    assert reader.read(3) == data[105_005:105_008]
    assert reader.read(0) == b""
    reader.seek(len(data) + 10)
    assert reader.read(10) == b""
    reader.seek(0)
    assert reader.read(200_000) == data[:200_000]  # a big read goes straight through
    buffered = io.BufferedReader(RangeReader(adapter, "x.bin", block_size=4096), buffer_size=4096)
    buffered.seek(12345)
    assert buffered.read(100) == data[12345:12445]


def test_range_reader_caches_blocks_and_reads_ahead() -> None:
    data = b"x" * 1_000_000
    adapter = MemoryAdapter(data)
    reader = RangeReader(adapter, "x.bin", size=len(data), block_size=4096, read_ahead=1)
    reader.read(100)
    reader.seek(0)
    reader.read(100)
    assert len(adapter.reads) == 1  # the second read came from the cache
    reader.seek(4096)
    reader.read(10)  # sequential: block 1 plus one block of read-ahead
    assert adapter.reads[-1] == (4096, 3 * 4096 - 1)
    reader.seek(8192)
    reader.read(10)  # block 2 was read ahead
    assert len(adapter.reads) == 2
    assert reader.bytes_downloaded == 3 * 4096 and reader.requests == 2


# --- validation errors that never repeat input --------------------------------------------------------------------


def test_sanitized_validation_messages() -> None:
    from sonara.core.errors import validation_fields

    errors = [
        {"type": "string_too_long", "loc": ("body", "credential", "static", "secret_access_key"),
         "msg": "String should have at most 4096 characters", "input": "SECRET"},
        {"type": "extra_forbidden", "loc": ("body", "AKIAEXAMPLESECRET/xyz"), "msg": "Extra inputs are not permitted",
         "input": "x"},
        {"type": "uuid_parsing", "loc": ("body", "provider_id"),
         "msg": "Input should be a valid UUID, invalid character: found `S` at 1", "input": "SECRET"},
        {"type": "weird_new_type", "loc": ("body", "name"), "msg": "Value SECRET is bad", "input": "SECRET"},
    ]  # fmt: skip
    fields = validation_fields(errors, sanitize=True)
    assert fields == {"credential.static.secret_access_key": ["is too long"], "*": ["isn't an accepted field"],
                      "provider_id": ["must be an id"], "name": ["isn't valid"]}  # fmt: skip
    assert "SECRET" not in repr(fields)
    plain = validation_fields(errors[:1], sanitize=False)
    assert plain == {"credential.static.secret_access_key": ["String should have at most 4096 characters"]}


def test_web_origin_normalizes_the_addresses_cors_allows() -> None:
    from sonara.services.storage.endpoints import web_origin

    assert web_origin(" https://Music.Example.com/ ") == "https://music.example.com"
    assert web_origin("https://music.example.com:443") == "https://music.example.com"
    assert web_origin("http://192.168.1.5:80") == "http://192.168.1.5"
    assert web_origin("http://192.168.1.5:8080") == "http://192.168.1.5:8080"
    assert web_origin("http://[::1]:3000") == "http://[::1]:3000"
    for bad in ("", "music.example.com", "ftp://x.example.com", "https://x.example.com/sonara", "https://x.example.com?a=1",
                "https://user:pw@x.example.com", "https://x.example.com:99999", "https://" + "a" * 300 + ".com"):  # fmt: skip
        with pytest.raises(ValueError, match=r"address|port"):
            web_origin(bad)
