"""Phase 34: client network classification, copy order by routing preference, media keys and encoding keys."""

from __future__ import annotations

import ipaddress
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sonara.core import network
from sonara.core.net import client_known
from sonara.models import AudioFile, StorageLocation
from sonara.services.library import media_key, transcode
from sonara.services.storage import media, metering

LOCAL = network.parse_networks(network.DEFAULT_LOCAL_NETWORKS)


def conn(host: str | None, forwarded: str | None = None) -> Any:
    """Enough of a Starlette connection for core.net.client_ip."""
    headers = {"x-forwarded-for": forwarded} if forwarded else {}
    return SimpleNamespace(client=SimpleNamespace(host=host) if host else None, headers=headers)


@pytest.mark.parametrize(
    ("ip", "expected"),
    [
        ("127.0.0.1", "local"),
        ("10.1.2.3", "local"),
        ("172.16.5.4", "local"),
        ("172.32.0.1", "remote"),  # just outside 172.16.0.0/12
        ("192.168.178.20", "local"),
        ("169.254.10.10", "local"),
        ("::1", "local"),
        ("fd12:3456::1", "local"),  # unique local
        ("fe80::1%eth0", "local"),  # link-local with a zone
        ("::ffff:192.168.1.5", "local"),  # IPv4-mapped
        ("::ffff:8.8.8.8", "remote"),
        ("8.8.8.8", "remote"),
        ("2001:db8::1", "remote"),
        ("100.64.0.1", "remote"),  # CGNAT is not a local network by default
        ("not-an-ip", "remote"),
        (None, "remote"),
    ],
)
def test_classify(ip: str | None, expected: str) -> None:
    assert network.classify(ip, LOCAL) == expected


def test_custom_networks_and_validation() -> None:
    nets = network.parse_networks(["100.64.0.0/10", " 192.0.2.7 "])
    assert nets == [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("192.0.2.7/32")]
    assert network.classify("100.100.1.1", nets) == "local"
    assert network.classify("192.168.1.1", nets) == "remote"  # only what's configured
    with pytest.raises(ValueError, match="does not appear to be"):
        network.parse_networks(["999.1.1.1/8"])


def test_settings_validate_networks() -> None:
    from pydantic import ValidationError

    from sonara.services.settings import StreamingSettings

    value = StreamingSettings(local_networks=["10.0.0.1/8", "10.0.0.0/8", "fd00::/8"])
    assert value.local_networks == ["10.0.0.0/8", "fd00::/8"]  # normalised, no repeats
    with pytest.raises(ValidationError):
        StreamingSettings(local_networks=["192.168.0.0/33"])
    assert StreamingSettings().variants_enabled is False  # off by default
    with pytest.raises(ValidationError):  # one enabled profile per quality
        StreamingSettings(variant_profiles=[
            {"key": "a", "label": "A", "bitrate_kbps": 96, "quality": "standard"},
            {"key": "b", "label": "B", "bitrate_kbps": 128, "quality": "standard"},
        ])  # fmt: skip


def test_client_network_honours_trusted_proxies_and_ignores_spoofing(monkeypatch: pytest.MonkeyPatch) -> None:
    # tests/conftest.py trusts 127.0.0.0/8 and 10.0.0.0/8 as proxies
    assert network.client_network(conn("192.168.1.9"), networks=LOCAL) == "local"
    assert network.client_network(conn("203.0.113.9"), networks=LOCAL) == "remote"
    # behind a trusted proxy: the forwarded client counts
    assert network.client_network(conn("127.0.0.1", "203.0.113.9"), networks=LOCAL) == "remote"
    assert network.client_network(conn("10.0.0.2", "192.168.1.30"), networks=LOCAL) == "local"
    # a remote client claiming a local address in its own header isn't believed (its peer isn't a trusted proxy)
    assert network.client_network(conn("203.0.113.9", "192.168.1.30"), networks=LOCAL) == "remote"
    assert network.client_network(conn(None), networks=LOCAL) == "remote"


def test_what_is_recorded_when_a_proxy_does_not_say_who_the_client_is() -> None:
    """Phase 43 (II14): playback still goes by the proxy's address, but nobody writes down "at home" for everyone."""
    silent, unreadable = conn("10.0.0.2"), conn("10.0.0.2", "unknown")
    for request in (silent, unreadable):
        assert network.client_network(request, networks=LOCAL) == "local"
        assert not client_known(request) and metering.client_network(request) is None
    assert metering.client_network(conn("10.0.0.2", "192.168.1.30")) == "local"
    assert metering.client_network(conn("10.0.0.2", "203.0.113.9")) == "remote"
    assert metering.client_network(conn("203.0.113.9")) == "remote"  # no proxy in between
    assert metering.client_network(conn(None)) is None


def _location(name: str, priority: int = 100, local: str = "allow", remote: str = "allow") -> StorageLocation:
    return StorageLocation(
        id=uuid.uuid4(), name=name, priority=priority, route_local=local, route_remote=remote
    )


def _copy(location: StorageLocation, role: str, *, local: bool = False, readable: bool = True) -> media.Copy:
    return media.Copy(location=location, key=f"{location.name}.flac", role=role,  # type: ignore[arg-type]
                      local_path=Path(f"/x/{location.name}") if local else None, size=1, etag=None, version=None,
                      archived=False, preferred=False, healthy=readable)  # fmt: skip


def test_route_by_network_keeps_the_order_when_everything_allows() -> None:
    home, r2, b2 = _location("home"), _location("r2", 10), _location("b2", 20)
    found = [_copy(r2, "replica"), _copy(home, "primary", local=True), _copy(b2, "backup")]
    for net in ("local", "remote"):
        assert media.route_by_network(found, net) == found  # type: ignore[arg-type]


def test_route_by_network_follows_preferences_and_never_drops_a_copy() -> None:
    home = _location("home", remote="avoid", local="prefer")
    r2 = _location("r2", 10, local="avoid", remote="prefer")
    b2 = _location("b2", 20)
    cache_of_cloud = _copy(_location("cloud-lib", local="avoid", remote="avoid"), "cache", local=True)
    down = _copy(_location("down", remote="prefer"), "replica", readable=False)
    found = [
        _copy(r2, "replica"),
        cache_of_cloud,
        _copy(home, "primary", local=True),
        _copy(b2, "backup"),
        down,
    ]
    remote = media.route_by_network(found, "remote")
    assert [c.location.name for c in remote] == ["r2", "cloud-lib", "b2", "home", "down"]
    local = media.route_by_network(found, "local")
    assert [c.location.name for c in local] == ["home", "cloud-lib", "b2", "r2", "down"]
    # a cached copy is on this server: it ranks as "allow" whatever its source location prefers
    assert remote[1].role == "cache" and local[1].role == "cache"
    assert sorted(id(c) for c in remote) == sorted(id(c) for c in found)  # only the order changes


def _audio(**fields: Any) -> AudioFile:
    defaults: dict[str, Any] = {"id": uuid.UUID(int=7), "content_hash": None, "object_etag": None,
                                "size_bytes": 1000, "mtime": datetime(2026, 1, 2, tzinfo=UTC)}  # fmt: skip
    return AudioFile(**{**defaults, **fields})


def test_media_keys() -> None:
    plain = _audio()
    key = media_key.media_key(plain)
    assert (
        key.startswith(f"{uuid.UUID(int=7).hex}.") and key.endswith(".orig") and len(key.split(".")[1]) == 16
    )
    assert media_key.media_key(_audio()) == key  # stable
    assert media_key.media_key(_audio(size_bytes=1001)) != key  # new content, new key
    hashed = _audio(content_hash=bytes(range(32)))
    assert media_key.content_version(hashed) == bytes(range(32)).hex()[:16]
    # with a checksum the key doesn't change when the file only moves (new mtime, another location)
    assert media_key.media_key(hashed) == media_key.media_key(
        _audio(content_hash=bytes(range(32)), mtime=datetime.now(UTC))
    )
    remote = media_key.media_key(_audio(object_etag="abc"))
    assert remote != key and media_key.media_key(_audio(object_etag="abc", mtime=datetime.now(UTC))) == remote
    assert media_key.media_key(plain, "opus-128-48000-2-abcd1234").endswith(".opus-128-48000-2-abcd1234")
    assert media_key.source_of(media_key.media_key(plain, "opus-128-48000-2-x")) == media_key.source_of(key)
    assert "http" not in key and "/" not in key  # never a URL


def test_if_none_match() -> None:
    key = "a.b.orig"
    assert media_key.not_modified('"a.b.orig"', key)
    assert media_key.not_modified('"x.y.orig", W/"a.b.orig"', key)
    assert media_key.not_modified("*", key)
    assert not media_key.not_modified('"a.b.opus"', key)
    assert not media_key.not_modified("a.b.orig", key)  # an unquoted value isn't an entity tag
    assert not media_key.not_modified(None, key)


def test_encoding_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transcode, "ffmpeg_version", lambda: "ffmpeg version 7.1")
    opus = transcode._transcode("standard", "opus", 128, "x")
    key = opus.encoding
    assert key.startswith("opus-128-48000-2-") and len(key.rsplit("-", 1)[1]) == 8
    assert (
        transcode._transcode("high", "opus", 128, "other reason").encoding == key
    )  # the reason isn't part of it
    assert transcode._transcode("standard", "opus", 96, "x").encoding != key
    assert transcode._transcode("standard", "aac", 128, "x", sample_rate_hz=44100).encoding.startswith(
        "aac-128-44100-2-"
    )
    assert transcode._transcode("standard", "mp3", 128, "x", channels=1).encoding.startswith("mp3-128-src-1-")
    flac = transcode._transcode("lossless", "flac", None, "x", channels=None)
    assert flac.lossless and flac.encoding.startswith("flac-src-src-") and flac.label == "flac; lossless"
    assert "-b:a" not in transcode.encoder_args(flac) and "-ac" not in transcode.encoder_args(flac)
    monkeypatch.setattr(transcode, "ffmpeg_version", lambda: "ffmpeg version 8.0")
    assert (
        transcode._transcode("standard", "opus", 128, "x").encoding != key
    )  # an FFmpeg upgrade: another key
    original = transcode.Plan(False, "original", "flac", None, True, "original file")
    assert original.encoding == "orig"
