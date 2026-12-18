"""Phase 39 (B2), Subsonic media: ``stream`` (the original, transcodes for ``format``/``maxBitRate``, ``raw``, ranges,
HEAD, virtual tracks, live transcodes from ``timeOffset`` with ``estimateContentLength``), ``download`` (the switch,
permissions, attachment names), the storage guard's purpose and metering for both (remote storage on moto's S3
server), ``getCoverArt`` for every id kind and size, ``getAvatar``, error documents in the asked format, and
restrictions everywhere. Nothing contacts the internet; tests that decode or transcode need FFmpeg."""

from __future__ import annotations

import io
import shutil
import subprocess
import uuid
import wave
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    AudioFile,
    LibraryRoot,
    ListeningEvent,
    Permission,
    Role,
    StorageLocation,
    Track,
    TransferUsageRecord,
    User,
    UserTrackStatistics,
)
from sonara.services import playlists as playlist_service
from sonara.services.library import transcode
from sonara.services.storage import enforce, media, metering, variants
from sonara.services.subsonic import media as subsonic_media
from tests.integration.subsonic_helpers import (
    Account,
    Library,
    Subsonic,
    find,
    make_account,
    make_ctx,
    parse_json,
    parse_xml,
)
from tests.storage_helpers import s3_client, s3_location

pytestmark = pytest.mark.integration
NEEDS_FFMPEG = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is not installed")


@pytest.fixture(autouse=True)
def _fresh_storage_flags() -> Iterator[None]:
    media.invalidate_remote_flag()
    enforce.invalidate()
    yield
    media.invalidate_remote_flag()
    enforce.invalidate()
    # the transcode cache (transcodes, virtual tracks' segments) is shared by the session: other tests count it
    transcode.clear()
    shutil.rmtree(variants.variants_dir(), ignore_errors=True)


@pytest.fixture
def fan(subsonic_library: Library, db: Session) -> Account:
    return make_account(db, "fan")


@pytest.fixture
def rest(client: Any, fan: Account) -> Subsonic:
    return Subsonic(client, fan)


@pytest.fixture
def fake_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Whole-file transcodes pretend to run: a small file where the command says the output goes."""
    calls: list[list[str]] = []

    def run(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        Path(args[-1]).write_bytes(b"OggS" + b"\x00" * 4096)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: "ffmpeg")
    monkeypatch.setattr(transcode.subprocess, "run", run)
    return calls


def audio_of(db: Session, track_id: uuid.UUID) -> AudioFile:
    db.expire_all()
    track = db.get(Track, track_id)
    assert track is not None and track.primary_audio_file_id is not None
    audio = db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    return audio


def file_bytes(db: Session, track_id: uuid.UUID) -> bytes:
    audio = audio_of(db, track_id)
    return (Path(audio.library_root.path) / audio.relative_path).read_bytes()


def binary(rest: Subsonic, method: str, params: dict[str, Any], **kw: Any) -> httpx.Response:
    """A binary method as apps call it (no ``f``: an error would be XML)."""
    return rest.request(method, params, fmt=None, **kw)


def error_of(response: httpx.Response) -> tuple[int, str]:
    if response.headers["content-type"].startswith("application/json"):
        doc = parse_json(response)
        assert doc["status"] == "failed"
        return int(doc["error"]["code"]), str(doc["error"]["message"])
    root = parse_xml(response)
    error = find(root, "error")
    assert root.get("status") == "failed" and error is not None
    return int(error.get("code", "-1")), str(error.get("message"))


def decoded_seconds(data: bytes) -> float:
    """How long FFmpeg says ``data`` plays (decoded to WAV)."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    done = subprocess.run(  # noqa: S603 - a fixed command in a test
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-f", "wav", "pipe:1"],
        input=data, capture_output=True, check=True,
    )  # fmt: skip
    with wave.open(io.BytesIO(done.stdout)) as w:
        frames = w.getnframes()
        if frames >= 0x7FFF0000 // max(1, w.getsampwidth() * w.getnchannels()):  # a streamed WAV header
            frames = (len(done.stdout) - 44) // (w.getsampwidth() * w.getnchannels())
        return frames / w.getframerate()


def plays(db: Session) -> tuple[int, int]:
    db.expire_all()
    return (
        int(db.scalar(select(func.count()).select_from(ListeningEvent)) or 0),
        int(db.scalar(select(func.coalesce(func.sum(UserTrackStatistics.play_count), 0))) or 0),
    )


def make_alac(db: Session, track_id: uuid.UUID) -> None:
    """Pretend a track's file is ALAC (lossless, 900 kbps): browsers can't all play it, native apps can."""
    audio = audio_of(db, track_id)
    audio.codec, audio.container, audio.lossless, audio.bitrate_kbps = "alac", "mp4", True, 900
    db.commit()


# --- stream: originals, ranges, HEAD ------------------------------------------------------------------------------


def test_stream_sends_the_original_with_ranges_and_never_counts_a_play(
    rest: Subsonic, subsonic_library: Library, db: Session
) -> None:
    alpha = subsonic_library.tracks["Alpha"]
    body = file_bytes(db, alpha)
    before = plays(db)
    r = binary(rest, "stream", {"id": str(alpha)})
    assert r.status_code == 200 and r.content == body
    assert r.headers["content-type"] == "audio/mpeg" and "x-sonara-transcoded" not in r.headers
    assert r.headers["etag"] and r.headers["accept-ranges"] == "bytes"
    assert r.headers["access-control-allow-origin"] == "*" and r.headers["cache-control"].startswith(
        "private"
    )
    ranged = binary(rest, "stream", {"id": str(alpha)}, headers={"Range": "bytes=100-199"})
    assert ranged.status_code == 206 and ranged.content == body[100:200]
    assert ranged.headers["content-range"] == f"bytes 100-199/{len(body)}"
    head = binary(rest, "stream", {"id": str(alpha)}, http="HEAD")
    assert (
        head.status_code == 200 and head.content == b"" and head.headers["content-length"] == str(len(body))
    )
    # the same through POST (formPost) and the .view name
    posted = rest.request("stream.view", {"id": str(alpha)}, fmt=None, form=True)
    assert posted.status_code == 200 and posted.content == body
    assert plays(db) == before == (0, 0)  # streaming never records a play


def test_stream_formats_and_bitrates(
    rest: Subsonic, subsonic_library: Library, db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    alpha = str(subsonic_library.tracks["Alpha"])  # MP3, 128 kbps
    # a limit the original meets, and a format it already has: the original
    for params in (
        {"maxBitRate": 320},
        {"maxBitRate": 128},
        {"format": "mp3"},
        {"format": "raw", "maxBitRate": 64},
    ):
        r = binary(rest, "stream", {"id": alpha, **params})
        assert r.status_code == 200 and "x-sonara-transcoded" not in r.headers, params
    assert fake_ffmpeg == []
    # a lower limit: a transcode at that bitrate (custom quality, the server's codec)
    low = binary(rest, "stream", {"id": alpha, "maxBitRate": 64})
    assert low.status_code == 200 and low.headers["x-sonara-transcoded"] == "opus; 64 kbps"
    assert "64k" in fake_ffmpeg[-1] and "libopus" in fake_ffmpeg[-1]
    # another format: that codec, never above the lossy original's own bitrate
    aac = binary(rest, "stream", {"id": alpha, "format": "m4a"})
    assert (
        aac.headers["x-sonara-transcoded"] == "aac; 128 kbps" and aac.headers["content-type"] == "audio/mp4"
    )
    opus = binary(rest, "stream", {"id": alpha, "format": "opus", "maxBitRate": 96})
    assert opus.headers["x-sonara-transcoded"] == "opus; 96 kbps"
    # an unknown format is ignored (the person's default quality: the original)
    assert "x-sonara-transcoded" not in binary(rest, "stream", {"id": alpha, "format": "wma"}).headers
    assert (
        binary(rest, "stream", {"id": alpha, "maxBitRate": "fast"})
        .headers["content-type"]
        .startswith("text/xml")
    )
    assert rest.error("stream", {"id": alpha, "maxBitRate": "fast"})[0] == 10


def test_lossless_originals_play_as_they_are_in_native_apps(
    rest: Subsonic, subsonic_library: Library, db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    alpha = subsonic_library.tracks["Alpha"]
    make_alac(db, alpha)
    # the website transcodes ALAC for browsers that can't play it ...
    website = subsonic_library.admin.get(f"/api/v1/tracks/{alpha}/stream")
    assert website.status_code == 200 and website.headers["x-sonara-transcoded"].startswith("opus")
    calls = len(fake_ffmpeg)
    # ... Subsonic apps get the original
    r = binary(rest, "stream", {"id": str(alpha)})
    assert (
        r.status_code == 200
        and "x-sonara-transcoded" not in r.headers
        and r.headers["content-type"] == "audio/mp4"
    )
    assert (
        binary(rest, "stream", {"id": str(alpha), "maxBitRate": 1411}).headers.get("x-sonara-transcoded")
        is None
    )
    assert len(fake_ffmpeg) == calls
    capped = binary(rest, "stream", {"id": str(alpha), "maxBitRate": 320})
    assert capped.headers["x-sonara-transcoded"] == "opus; 320 kbps"
    huge = binary(
        rest, "stream", {"id": str(alpha), "maxBitRate": 600}
    )  # a limit above 512: the highest step
    assert huge.headers["x-sonara-transcoded"] == "opus; 320 kbps"
    as_mp3 = binary(rest, "stream", {"id": str(alpha), "format": "mp3"})
    assert as_mp3.headers["x-sonara-transcoded"] == "mp3; 256 kbps"  # the server's high quality


def test_the_persons_default_quality_applies_when_the_app_asks_for_nothing(
    client: Any, subsonic_library: Library, db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    from sonara.models import UserPreferences

    fan = make_account(db, "saver")
    db.merge(UserPreferences(user_id=fan.user_id, streaming_quality="data_saver"))
    db.commit()
    rest = Subsonic(client, fan)
    alpha = str(subsonic_library.tracks["Alpha"])
    assert binary(rest, "stream", {"id": alpha}).headers["x-sonara-transcoded"] == "opus; 64 kbps"
    assert "x-sonara-transcoded" not in binary(rest, "stream", {"id": alpha, "format": "raw"}).headers


def test_stream_refusals_and_restrictions(client: Any, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    clean = Subsonic(client, make_account(db, "clean", restrictions_={"hide_explicit": True}))
    main_only = Subsonic(client, make_account(db, "mainonly",
                                              restrictions_={"library_root_ids": [str(lib.roots["Main"].id)]}))  # fmt: skip
    for method in ("stream", "download"):
        assert clean.error(method, {"id": str(lib.tracks["Bravo"])}) == (70, "Song not found.")
        assert main_only.error(method, {"id": str(lib.tracks["Delta"])}) == (70, "Song not found.")
        assert clean.error(method, {"id": "not-a-uuid"}) == (70, "Song not found.")
        assert clean.error(method, {"id": str(uuid.uuid4())}) == (70, "Song not found.")
        assert clean.error(method)[0] == 10
    # an unavailable track answers 70 like an unknown one
    charlie = db.get(Track, lib.tracks["Charlie"])
    assert charlie is not None
    charlie.available = False
    db.commit()
    assert clean.error("stream", {"id": str(lib.tracks["Charlie"])})[0] == 70
    # errors of binary methods come in the asked format (XML without f)
    r = binary(clean, "stream", {"id": str(lib.tracks["Bravo"])})
    assert r.status_code == 200 and error_of(r) == (70, "Song not found.")
    j = clean.request("stream", {"id": str(lib.tracks["Bravo"])}, fmt="json")
    assert error_of(j) == (70, "Song not found.") and j.headers["access-control-allow-origin"] == "*"
    p = clean.request("stream", {"id": str(lib.tracks["Bravo"]), "callback": "cb"}, fmt="jsonp")
    assert p.headers["content-type"].startswith("text/javascript") and p.text.startswith("cb(")


def test_without_library_stream_permission(client: Any, subsonic_library: Library, db: Session) -> None:
    codes = ("subsonic.use", "library.view")
    role = Role(code="appsonly", name="Apps only", permissions=list(
        db.scalars(select(Permission).where(Permission.code.in_(codes)))))  # fmt: skip
    db.add(role)
    db.commit()
    viewer = Subsonic(client, make_account(db, "viewer", roles=("appsonly",)))
    track = str(subsonic_library.tracks["Alpha"])
    assert viewer.error("stream", {"id": track})[0] == 50
    assert viewer.error("download", {"id": track})[0] == 50
    assert binary(viewer, "getCoverArt", {"id": f"al-{subsonic_library.albums['First']}"}).status_code == 200


@NEEDS_FFMPEG
def test_virtual_tracks_stream_their_part(rest: Subsonic, subsonic_library: Library, db: Session) -> None:
    part = str(subsonic_library.virtual)
    r = binary(rest, "stream", {"id": part})
    assert r.status_code == 200 and r.headers["accept-ranges"] == "bytes"
    assert 0.8 < decoded_seconds(r.content) < 1.3  # one second of "Charlie"
    ranged = binary(rest, "stream", {"id": part}, headers={"Range": "bytes=0-9"})
    assert ranged.status_code == 206 and ranged.content == r.content[:10]
    head = binary(rest, "stream", {"id": part}, http="HEAD")
    assert head.status_code == 200 and head.content == b""


# --- stream: live transcodes from an offset ---------------------------------------------------------------------------


@NEEDS_FFMPEG
def test_time_offset_streams_the_rest_of_the_song(
    rest: Subsonic, subsonic_library: Library, db: Session
) -> None:
    alpha = str(subsonic_library.tracks["Alpha"])  # 3 s of MP3 at 128 kbps
    slots = transcode._live_transcode_slots()
    free = slots._value  # type: ignore[attr-defined]
    before = plays(db)
    r = binary(rest, "stream", {"id": alpha, "timeOffset": 1})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
    assert r.headers["x-sonara-transcoded"] == "mp3; 128 kbps"  # MP3, not above the original's bitrate
    assert r.headers["accept-ranges"] == "none" and "content-range" not in r.headers
    assert abs(decoded_seconds(r.content) - 2.0) < 0.2
    assert slots._value == free  # type: ignore[attr-defined]  # the slot came back
    # the asked format and bitrate; fractional seconds
    opus = binary(rest, "stream", {"id": alpha, "timeOffset": "1.5", "format": "opus", "maxBitRate": 64})
    assert opus.headers["content-type"] == "audio/ogg" and opus.content[:4] == b"OggS"
    assert opus.headers["x-sonara-transcoded"] == "opus; 64 kbps"
    assert abs(decoded_seconds(opus.content) - 1.5) < 0.2
    aac = binary(rest, "stream", {"id": alpha, "timeOffset": 2, "format": "aac"})
    assert aac.headers["content-type"] == "audio/aac" and abs(decoded_seconds(aac.content) - 1.0) < 0.25
    # estimateContentLength: exactly the time left * bitrate / 8
    track = db.get(Track, subsonic_library.tracks["Alpha"])
    assert track is not None and track.duration_ms is not None
    expected = int((track.duration_ms / 1000 - 1) * 128000 / 8)
    estimated = binary(rest, "stream", {"id": alpha, "timeOffset": 1, "estimateContentLength": "true"})
    assert estimated.headers["content-length"] == str(expected) and len(estimated.content) == expected
    # HEAD: the headers, without running FFmpeg
    head = binary(rest, "stream", {"id": alpha, "timeOffset": 1, "estimateContentLength": True}, http="HEAD")
    assert head.status_code == 200 and head.content == b"" and head.headers["content-length"] == str(expected)
    assert slots._value == free  # type: ignore[attr-defined]
    # a virtual track: from a point in its part
    part = binary(rest, "stream", {"id": str(subsonic_library.virtual), "timeOffset": "0.5"})
    assert part.status_code == 200 and abs(decoded_seconds(part.content) - 0.5) < 0.2
    assert plays(db) == before


def test_time_offset_refusals(
    rest: Subsonic, subsonic_library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    alpha = str(subsonic_library.tracks["Alpha"])
    for bad in ("-1", "soon", "nan", "inf"):
        code, message = rest.error("stream", {"id": alpha, "timeOffset": bad})
        assert (code, message) == (10, "Parameter timeOffset must be a number of seconds."), bad
    assert rest.error("stream", {"id": alpha, "timeOffset": 3}) == (
        10, "Parameter timeOffset is past the end of the song.")  # fmt: skip
    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: "ffmpeg")
    monkeypatch.setattr(transcode, "acquire_slot", lambda timeout=0: False)
    code, message = rest.error("stream", {"id": alpha, "timeOffset": 1})
    assert code == 0 and "busy" in message
    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: None)
    code, message = rest.error("stream", {"id": alpha, "timeOffset": 1})
    assert code == 0 and "FFmpeg" in message
    # timeOffset=0 is an ordinary stream
    monkeypatch.undo()
    assert binary(rest, "stream", {"id": alpha, "timeOffset": 0}).headers["accept-ranges"] == "bytes"


def test_a_live_stream_that_produces_nothing_answers_an_error(
    rest: Subsonic, subsonic_library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: sys.executable)
    monkeypatch.setattr(transcode, "live_command", lambda binary, source, p, offset_s: [binary, "-c", "pass"])
    slots = transcode._live_transcode_slots()
    free = slots._value  # type: ignore[attr-defined]
    r = rest.request("stream", {"id": str(subsonic_library.tracks["Alpha"]), "timeOffset": 1}, fmt="json")
    assert error_of(r) == (0, "This song couldn't be played from that point.")
    assert r.headers["access-control-allow-origin"] == "*"
    assert slots._value == free  # type: ignore[attr-defined]


# --- download -------------------------------------------------------------------------------------------------------


def test_download_sends_the_original_as_an_attachment(
    rest: Subsonic, subsonic_library: Library, db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    alpha = subsonic_library.tracks["Alpha"]
    body = file_bytes(db, alpha)
    make_alac(db, alpha)  # never transcoded, whatever the codec
    r = binary(rest, "download", {"id": str(alpha)})
    assert r.status_code == 200 and r.content == body and fake_ffmpeg == []
    assert (
        r.headers["content-disposition"]
        == "attachment; filename=\"01 Alpha.mp3\"; filename*=UTF-8''01%20Alpha.mp3"
    )
    ranged = binary(rest, "download", {"id": str(alpha)}, headers={"Range": "bytes=0-9"})
    assert ranged.status_code == 206 and ranged.content == body[:10]
    assert plays(db) == (0, 0)


def test_download_switch_and_demo_guests(rest: Subsonic, subsonic_library: Library, db: Session) -> None:
    alpha = str(subsonic_library.tracks["Alpha"])
    settings = subsonic_library.admin.get("/api/v1/settings/audio").json()
    settings["offline_downloads"] = False
    assert subsonic_library.admin.put("/api/v1/settings/audio", json=settings).status_code == 200
    assert rest.error("download", {"id": alpha}) == (50, "Downloads aren't available on this server.")
    assert binary(rest, "stream", {"id": alpha}).status_code == 200  # streaming isn't affected
    settings["offline_downloads"] = True
    assert subsonic_library.admin.put("/api/v1/settings/audio", json=settings).status_code == 200
    guest = db.get(User, make_account(db, "guestish").user_id)
    assert guest is not None
    guest.kind = "demo"
    db.commit()
    assert (
        subsonic_media.downloads_allowed(make_ctx(db, guest)) is False
    )  # (guests can't sign in on /rest anyway)


@NEEDS_FFMPEG
def test_download_of_a_virtual_track(rest: Subsonic, subsonic_library: Library) -> None:
    r = binary(rest, "download", {"id": str(subsonic_library.virtual)})
    assert r.status_code == 200 and r.headers["content-disposition"].startswith(
        'attachment; filename="01 - Charlie (part).'
    )


def test_attachment_names() -> None:
    assert subsonic_media.attachment("Beyoncé \u2013 Déjà vu.flac") == (
        'attachment; filename="Beyonc_ _ D_j_ vu.flac"; '
        "filename*=UTF-8''Beyonc%C3%A9%20%E2%80%93%20D%C3%A9j%C3%A0%20vu.flac"
    )
    assert (
        subsonic_media.attachment('a"b\\c\r\n.mp3')
        == "attachment; filename=\"a_b_c.mp3\"; filename*=UTF-8''a%22b%5Cc.mp3"
    )


# --- metering, the guard's purpose and remote storage -----------------------------------------------------------------


@pytest.fixture
def cloud(subsonic_library: Library, moto_s3: str, db: Session) -> dict[str, Any]:
    """An enabled S3 location as a library root, with "Alpha" moved onto it."""
    made = s3_location(subsonic_library.admin, moto_s3, prefix="lib")
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    location.purpose = "library"
    root = LibraryRoot(
        name="Cloud", path=media.remote_root_path(location.id), storage_location_id=location.id
    )
    db.add(root)
    db.commit()
    alpha = subsonic_library.tracks["Alpha"]
    body = file_bytes(db, alpha)
    audio = audio_of(db, alpha)
    client = s3_client(moto_s3)
    client.put_object(Bucket=made["bucket"], Key="lib/music/alpha.mp3", Body=body)
    head = client.head_object(Bucket=made["bucket"], Key="lib/music/alpha.mp3")
    audio.library_root_id, audio.relative_path, audio.size_bytes = root.id, "music/alpha.mp3", len(body)
    audio.object_etag, audio.mtime = head["ETag"].strip('"'), head["LastModified"].replace(microsecond=0)
    db.commit()
    media.invalidate_remote_flag()
    return {**made, "body": body, "location_id": location.id}


def transfers(db: Session) -> list[TransferUsageRecord]:
    metering.flush(db)
    db.commit()
    db.expire_all()
    return list(db.scalars(select(TransferUsageRecord)))


def test_streams_and_downloads_are_metered_with_their_purpose(
    rest: Subsonic, fan: Account, subsonic_library: Library, db: Session, cloud: dict[str, Any]
) -> None:
    alpha = str(subsonic_library.tracks["Alpha"])
    r = binary(rest, "stream", {"id": alpha})
    assert r.status_code == 200 and r.content == cloud["body"]  # proxied from the bucket
    (row,) = transfers(db)
    assert (row.delivery, row.traffic_class, row.user_id) == ("proxied", "interactive", fan.user_id)
    # Phase 43: the app password that was used, the nearest thing to a device
    assert row.device_id == fan.password_credential_id
    assert row.exact_bytes == len(cloud["body"]) and row.location_id == cloud["location_id"]
    d = binary(rest, "download", {"id": alpha})
    assert d.status_code == 200 and d.content == cloud["body"]
    assert d.headers["content-disposition"].startswith('attachment; filename="alpha.mp3"')
    offline = [t for t in transfers(db) if t.traffic_class == "offline"]
    assert len(offline) == 1 and offline[0].exact_bytes == len(cloud["body"])
    # a location that streams direct: a redirect to a short-lived link, counted as an estimate
    assert subsonic_library.admin.patch(f"/api/v1/storage/locations/{cloud['location_id']}",
                                        json={"streaming_mode": "direct"}).status_code == 200  # fmt: skip
    media.invalidate_remote_flag()
    params = {"id": alpha, "v": "1.16.1", "c": "pytest", **rest.credentials()}
    redirect = rest.client.get("/rest/download", params=params, follow_redirects=False)
    assert redirect.status_code == 307 and redirect.headers["access-control-allow-origin"] == "*"
    direct = [t for t in transfers(db) if t.delivery == "direct"]
    assert direct and direct[0].traffic_class == "offline" and direct[0].presigns == 1
    assert plays(db) == (0, 0)


def allowance(lib: Library, **fields: Any) -> None:
    r = lib.admin.post("/api/v1/storage/allowances", json={"name": "Test", "scope": "installation", **fields})
    assert r.status_code == 201, r.text
    enforce.invalidate()


def test_the_guard_sees_downloads_as_offline_and_streams_as_streams(
    rest: Subsonic, subsonic_library: Library, db: Session
) -> None:
    alpha, bravo = str(subsonic_library.tracks["Alpha"]), str(subsonic_library.tracks["Bravo"])
    size = len(file_bytes(db, subsonic_library.tracks["Alpha"]))
    allowance(subsonic_library, traffic_class="offline", deliveries="all", transfer_bytes=size,
              actions=["block_offline"])  # fmt: skip
    for _ in range(2):  # streams don't count against an allowance for offline downloads
        first = binary(rest, "stream", {"id": alpha})
        assert first.status_code == 200 and len(first.content) == size
        assert (
            first.headers["access-control-allow-origin"] == "*" and first.headers["etag"]
        )  # through the guard
    download = binary(rest, "download", {"id": alpha})  # this one does
    assert download.status_code == 200 and len(download.content) == size
    assert download.headers["content-disposition"].startswith("attachment;")  # kept through the guard
    assert rest.error("download", {"id": bravo}) == (
        0,
        "Offline downloads are turned off until the allowance resets.",
    )
    assert binary(rest, "stream", {"id": bravo}).status_code == 200


def test_each_app_holds_its_own_stream_lease(client: Any, fan: Account, subsonic_library: Library) -> None:
    allowance(subsonic_library, deliveries="all", transfer_bytes=10**9, max_streams=1, per_user=True)
    alpha = str(subsonic_library.tracks["Alpha"])
    one, two = (
        Subsonic(client, fan, client_name="Phone app"),
        Subsonic(client, fan, client_name="Desktop app"),
    )
    assert binary(one, "stream", {"id": alpha}).status_code == 200
    assert binary(one, "stream", {"id": alpha}).status_code == 200  # the same app: the same lease
    code, message = two.error("stream", {"id": alpha})
    assert code == 0 and message.startswith("You're already streaming on 1 device")
    assert binary(two, "download", {"id": alpha}).status_code == 200  # downloads hold no lease


@NEEDS_FFMPEG
def test_a_live_stream_of_a_remote_file(
    rest: Subsonic, fan: Account, subsonic_library: Library, db: Session, cloud: dict[str, Any]
) -> None:
    alpha = str(subsonic_library.tracks["Alpha"])
    r = binary(rest, "stream", {"id": alpha, "timeOffset": 1})
    assert r.status_code == 200 and abs(decoded_seconds(r.content) - 2.0) < 0.2
    rows = [t for t in transfers(db) if t.delivery == "transcoded"]
    assert len(rows) == 1 and rows[0].exact_bytes == len(r.content) and rows[0].traffic_class == "interactive"
    assert rows[0].user_id == fan.user_id
    live = transcode.cache_dir() / "live"
    assert not live.exists() or list(live.iterdir()) == []  # the staged copy is gone


# --- cover art and avatars ------------------------------------------------------------------------------------------


def test_cover_art_for_every_id_kind_and_size(rest: Subsonic, fan: Account, subsonic_library: Library,
                                              db: Session) -> None:  # fmt: skip
    lib = subsonic_library
    fan_user = db.get(User, fan.user_id)
    assert fan_user is not None
    playlist = playlist_service.create_playlist(db, fan_user, name="Mine")
    playlist_service.add_tracks(
        db, playlist, fan_user, track_ids=[lib.tracks["Charlie"], lib.tracks["Alpha"]]
    )
    db.commit()
    album = binary(rest, "getCoverArt", {"id": f"al-{lib.albums['First']}"})
    assert album.status_code == 200 and album.headers["content-type"] == "image/png"
    assert album.content.startswith(b"\x89PNG") and album.headers["cache-control"] == "private, max-age=86400"
    small = binary(rest, "getCoverArt", {"id": f"al-{lib.albums['First']}", "size": 64})
    # a thumbnail as JPEG (not every renderer reads WebP); larger than every thumbnail: the original
    assert small.headers["content-type"] == "image/jpeg" and small.content.startswith(b"\xff\xd8")
    assert len(small.content) < len(album.content)
    clamped = binary(rest, "getCoverArt", {"id": f"al-{lib.albums['First']}", "size": 1})  # 16 at least
    assert clamped.headers["content-type"] == "image/jpeg"
    huge = binary(rest, "getCoverArt", {"id": f"al-{lib.albums['First']}", "size": 4096})
    assert huge.headers["content-type"] == "image/png" and huge.content == album.content
    for value in (f"tr-{lib.tracks['Alpha']}", f"ar-{lib.artists['Artist A']}", f"pl-{playlist.id}",
                  str(lib.albums["First"]), str(lib.tracks["Bravo"]), str(lib.artists["Artist A"]), str(playlist.id)):  # fmt: skip
        r = binary(rest, "getCoverArt", {"id": value})
        assert r.status_code == 200 and r.content == album.content, value
    head = binary(rest, "getCoverArt", {"id": f"al-{lib.albums['First']}"}, http="HEAD")
    assert head.status_code == 200 and head.content == b""
    # no art: 70
    for value in (f"al-{lib.albums['Second']}", f"ar-{lib.artists['Artist B']}", f"tr-{lib.tracks['Charlie']}",
                  str(lib.tracks["Charlie"]), f"tr-{lib.virtual}"):  # fmt: skip
        assert rest.error("getCoverArt", {"id": value}) == (70, "Cover art not found."), value
    assert rest.error("getCoverArt", {"id": "al-nope"}) == (70, "Cover art not found.")
    assert rest.error("getCoverArt", {"id": f"pl-{uuid.uuid4()}"})[0] == 70
    assert rest.error("getCoverArt", {"id": str(uuid.uuid4())}) == (70, "Cover art not found.")
    assert rest.error("getCoverArt")[0] == 10
    assert rest.error("getCoverArt", {"id": f"al-{lib.albums['First']}", "size": "big"})[0] == 10
    xml = binary(rest, "getCoverArt", {"id": f"al-{lib.albums['Second']}"})
    assert xml.headers["content-type"].startswith("text/xml") and error_of(xml)[0] == 70


def test_cover_art_keeps_restrictions(client: Any, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    clean = Subsonic(client, make_account(db, "clean", restrictions_={"hide_explicit": True}))
    kids = Subsonic(
        client, make_account(db, "kids", restrictions_={"library_root_ids": [str(lib.roots["Kids"].id)]})
    )
    assert clean.error("getCoverArt", {"id": f"tr-{lib.tracks['Bravo']}"}) == (70, "Song not found.")
    assert clean.error("getCoverArt", {"id": str(lib.tracks["Bravo"])}) == (70, "Cover art not found.")
    assert (
        binary(clean, "getCoverArt", {"id": f"al-{lib.albums['First']}"}).status_code == 200
    )  # Alpha is clean
    assert kids.error("getCoverArt", {"id": f"al-{lib.albums['First']}"}) == (70, "Album not found.")
    assert kids.error("getCoverArt", {"id": f"ar-{lib.artists['Artist A']}"}) == (70, "Artist not found.")
    assert kids.error("getCoverArt", {"id": str(lib.albums["First"])}) == (70, "Cover art not found.")
    # someone else's private playlist
    owner = db.get(User, make_account(db, "owner").user_id)
    assert owner is not None
    private = playlist_service.create_playlist(db, owner, name="Private")
    db.commit()
    assert clean.error("getCoverArt", {"id": f"pl-{private.id}"}) == (70, "Playlist not found.")


def test_avatars(rest: Subsonic, fan: Account) -> None:
    assert rest.error("getAvatar", {"username": fan.username}) == (
        70,
        "Sonara doesn't have profile pictures.",
    )
    r = binary(rest, "getAvatar", {"username": fan.username})
    assert r.headers["content-type"].startswith("text/xml") and error_of(r)[0] == 70
