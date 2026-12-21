"""Phase 23: captions for local videos, Vimeo and Dailymotion videos, and hardware-accelerated transcoding."""

from __future__ import annotations

import io
import socket
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.errors import ValidationFailed
from sonara.models import MusicVideo
from sonara.providers.catalog import http
from sonara.providers.metadata import musicbrainz as mb
from sonara.services.videos import captions, media
from sonara.services.videos import service as videos
from tests.helpers import ApiClient
from tests.integration.fakes import FakeProvider
from tests.integration.test_videos import lib  # noqa: F401 - fixture

pytestmark = pytest.mark.integration

SRT = b"""1
00:00:01,000 --> 00:00:03,500
On the open road

2
00:00:04,000 --> 00:00:06,000
<i>again</i>
"""
VTT = b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHola\n"


def test_caption_files_are_converted_and_checked() -> None:
    assert captions.to_vtt(SRT) == (
        "WEBVTT\n\n00:00:01.000 --> 00:00:03.500\nOn the open road\n\n00:00:04.000 --> 00:00:06.000\n<i>again</i>\n"
    )
    assert captions.to_vtt(b"\xef\xbb\xbf" + VTT).startswith("WEBVTT")  # a byte-order mark is fine
    for bad in (b"just some words", b"\x00\x01\x02-->", b"x" * (captions.MAX_BYTES + 1)):
        with pytest.raises(ValidationFailed):
            captions.to_vtt(bad)
    video = Path("/v/Clip.mp4")
    found = captions.sidecars(video, [Path("/v/Clip.vtt"), Path("/v/Clip.en.srt"), Path("/v/Clip.pt-BR.vtt"),
                                      Path("/v/Clip.notes.vtt"), Path("/v/Other.vtt"), Path("/w/Clip.vtt")])  # fmt: skip
    assert [(p.name, lang) for p, lang in found] == [
        ("Clip.en.srt", "en"),
        ("Clip.pt-BR.vtt", "pt-BR"),
        ("Clip.vtt", None),
    ]
    assert (captions.label_for("en"), captions.label_for("pt-BR"), captions.label_for(None)) == (
        "English", "Portuguese", "Captions")  # fmt: skip


def test_local_video_captions(
    lib: dict[str, Any],  # noqa: F811 - fixture
    db: Session,
) -> None:
    admin: ApiClient = lib["admin"]
    folder: Path = lib["videos"]
    folder.mkdir()
    clip = folder / "Highway Band - Open Road (Official Video).mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(2000))
    (folder / "Highway Band - Open Road (Official Video).en.srt").write_bytes(SRT)
    videos.scan(db)
    db.commit()
    [item] = admin.get(f"/api/v1/tracks/{lib['tracks']['Open Road']}/videos").json()["items"]
    video = item["video"]
    [english] = video["captions"]
    assert (english["language"], english["label"], english["source"]) == ("en", "English", "sidecar")
    r = admin.get(english["url"])
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/vtt")
    assert r.text.startswith("WEBVTT") and "00:00:01.000 --> 00:00:03.500" in r.text

    # Uploading: WebVTT or SubRip, for local videos; sidecars follow their files on the next scan.
    up = admin.post(f"/api/v1/videos/{video['id']}/captions", files={"file": ("es.vtt", VTT, "text/vtt")},
                    data={"language": "es"})  # fmt: skip
    assert up.status_code == 201 and up.json()["label"] == "Spanish"
    bad = admin.post(
        f"/api/v1/videos/{video['id']}/captions", files={"file": ("x.txt", b"hello", "text/plain")}
    )
    assert bad.status_code == 422
    assert admin.delete(f"/api/v1/videos/{video['id']}/captions/{english['id']}").status_code == 409
    (folder / "Highway Band - Open Road (Official Video).en.srt").unlink()
    (folder / "Highway Band - Open Road (Official Video).vtt").write_bytes(VTT)
    videos.scan(db)
    db.commit()
    listed = admin.get(f"/api/v1/videos/{video['id']}/captions").json()["items"]
    assert sorted((c["source"], c["label"]) for c in listed) == [
        ("sidecar", "Captions"),
        ("upload", "Spanish"),
    ]
    assert admin.delete(f"/api/v1/videos/{video['id']}/captions/{up.json()['id']}").status_code == 204
    assert admin.get(english["url"]).status_code == 404


class FakeEmbeds:
    def __init__(self) -> None:
        image = io.BytesIO()
        Image.new("RGB", (64, 36), (40, 80, 120)).save(image, format="PNG")
        self.thumbnail = image.getvalue()

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host") or request.url.host
        if host == "vimeo.com" and request.url.path == "/api/oembed.json":
            assert request.url.params["url"] == "https://vimeo.com/76979871"
            return httpx.Response(200, json={"title": "Open Road (Live at the Lake)", "author_name": "Highway Band",
                                             "duration": 201, "thumbnail_url": "https://i.vimeocdn.com/video/1.png"})  # fmt: skip
        if host == "i.vimeocdn.com":
            return httpx.Response(200, content=self.thumbnail, headers={"content-type": "image/png"})
        if host == "api.dailymotion.com" and request.url.path == "/video/x8abc12":
            return httpx.Response(200, json={"title": "Night Drive (Visualizer)", "owner.screenname": "neoncoast",
                                             "duration": 210, "thumbnail_720_url": None, "private": False})  # fmt: skip
        return httpx.Response(404)


def test_vimeo_and_dailymotion_videos(
    lib: dict[str, Any],  # noqa: F811 - fixture
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin: ApiClient = lib["admin"]
    fake = FakeEmbeds()
    monkeypatch.setattr(http, "transport", httpx.MockTransport(fake.handle))
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    road = lib["tracks"]["Open Road"]
    r = admin.post(f"/api/v1/tracks/{road}/videos", json={"url": "https://vimeo.com/76979871"})
    assert r.status_code == 201, r.text
    [item] = r.json()["items"]
    video = item["video"]
    assert (video["source"], video["kind"], video["official"], video["channel"], video["duration_ms"]) == (
        "vimeo", "live", True, "Highway Band", 201000)  # fmt: skip
    assert video["playback"] == {"type": "vimeo", "embed_url": "https://player.vimeo.com/video/76979871?dnt=1",
                                 "watch_url": "https://vimeo.com/76979871"}  # fmt: skip
    assert video["thumbnail_url"].startswith("/api/v1/artwork/") and video["captions"] == []
    assert (
        admin.post(f"/api/v1/videos/{video['id']}/download").status_code == 409
    )  # only YouTube can be downloaded
    up = admin.post(f"/api/v1/videos/{video['id']}/captions", files={"file": ("a.vtt", VTT, "text/vtt")})
    assert up.status_code == 409  # embedded players show their own captions

    night = lib["tracks"]["Night Drive"]
    r = admin.post(f"/api/v1/tracks/{night}/videos", json={"url": "https://dai.ly/x8abc12"})
    assert r.status_code == 201, r.text
    video = r.json()["items"][0]["video"]
    assert (video["source"], video["kind"], video["playback"]["embed_url"]) == (
        "dailymotion", "visualizer", "https://www.dailymotion.com/embed/video/x8abc12")  # fmt: skip
    missing = admin.post(
        f"/api/v1/tracks/{night}/videos", json={"url": "https://www.dailymotion.com/video/x0000000"}
    )
    assert missing.status_code == 422
    assert db.query(MusicVideo).filter(MusicVideo.source_kind.in_(("vimeo", "dailymotion"))).count() == 2


def test_hardware_transcoding_falls_back_to_software(
    lib: dict[str, Any],  # noqa: F811 - fixture
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin: ApiClient = lib["admin"]
    # The arguments for each encoder.
    assert media.codec_args("720p", "nvenc")[1][:5] == [
        "-vf",
        "scale=-2:'min(720,ih)'",
        "-c:v",
        "h264_nvenc",
        "-preset",
    ]
    before, after = media.codec_args("original", "vaapi")
    assert before == ["-vaapi_device", "/dev/dri/renderD128"] and after[:4] == [
        "-vf",
        "format=nv12,hwupload",
        "-c:v",
        "h264_vaapi",
    ]
    assert (
        "h264_qsv" in media.codec_args("480p", "qsv")[1] and "libx264" in media.codec_args("480p", "none")[1]
    )

    # A failing hardware encoder: the conversion is done again in software and the problem is reported.
    monkeypatch.setattr(media, "ffmpeg", lambda: "ffmpeg")
    calls: list[list[str]] = []

    def run(args: list[str], temp: Path) -> bool:
        calls.append(args)
        if "h264_nvenc" in args:
            return False
        temp.write_bytes(b"mp4")
        return True

    monkeypatch.setattr(media, "_run", run)
    problem = media.transcode(
        tmp_path / "in.mkv", tmp_path / "out" / "x.mp4", quality="720p", remux=False, accel="nvenc"
    )
    assert problem and "h264_nvenc" in problem and (tmp_path / "out" / "x.mp4").read_bytes() == b"mp4"
    assert ["h264_nvenc" in c for c in calls] == [True, False] and "libx264" in calls[1]

    monkeypatch.setattr(media, "_encoder_list", lambda binary: frozenset({"libx264", "h264_vaapi"}))
    cfg = admin.get("/api/v1/settings/videos").json()
    assert cfg["hardware_acceleration"] == "none"
    assert (
        admin.put("/api/v1/settings/videos", json={**cfg, "hardware_acceleration": "vaapi"}).status_code
        == 200
    )
    status = admin.get("/api/v1/videos/hardware").json()
    assert status["selected"] == "vaapi" and status["encoders"] == {"nvenc": False, "qsv": False, "vaapi": True,
                                                                    "videotoolbox": False}  # fmt: skip
    assert status["ffmpeg"] is True and status["last_problem"] is None


def test_musicbrainz_listed_videos_come_first(
    lib: dict[str, Any],  # noqa: F811 - fixture
    db: Session,
    fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # MusicBrainz's own links: the recording's URL relationships and its "music video" recording's.
    pages = {
        "recording/11111111-1111-4111-8111-111111111111": {"relations": [
            {"type": "free streaming", "url": {"resource": "https://www.youtube.com/watch?v=mbListed001"}},
            {"type": "music video", "recording": {"id": "22222222-2222-4222-8222-222222222222"}},
        ]},
        "recording/22222222-2222-4222-8222-222222222222": {"relations": [
            {"type": "free streaming", "url": {"resource": "https://youtu.be/mbListed002"}},
        ]},
    }  # fmt: skip
    monkeypatch.setattr(mb, "get_json", lambda path, params, **kw: pages.get(path))
    assert mb.youtube_videos("11111111-1111-4111-8111-111111111111") == ["mbListed001", "mbListed002"]

    road = db.get(videos.Track, uuid.UUID(lib["tracks"]["Open Road"]))
    assert road is not None
    road.musicbrainz_recording_id = uuid.UUID("11111111-1111-4111-8111-111111111111")
    db.commit()
    fake.add("mbListed001", "Open Road (Lyric Video)", uploader="Lyrics Hub", duration_s=200)
    fake.add("mbListed002", "Highway Band - Open Road", uploader="Highway Band", duration_s=201)
    fake.add(
        "searchVid01", "Highway Band - Open Road (Official Video)", uploader="HighwayBandVEVO", duration_s=200
    )
    fake.search_results["highway band open road official video"] = ["searchVid01", "mbListed002"]
    links = videos.match_track(db, road)
    db.commit()
    by_ref = {db.get(MusicVideo, row.video_id).source_ref: row for row in links}  # type: ignore[union-attr]
    # Listed videos are trusted: the official one is confirmed, the lyric video suggested; the search adds the rest.
    assert by_ref["mbListed002"].status == "confirmed" and by_ref["mbListed002"].confidence == 0.95
    assert by_ref["mbListed001"].status == "suggested"
    assert by_ref["searchVid01"].status == "suggested"  # one confirmed video is enough
    assert list(by_ref).count("mbListed002") == 1


def test_waveform_endpoint(
    lib: dict[str, Any],  # noqa: F811 - fixture
    db: Session,
) -> None:
    from sonara.models import AudioFeatures, Track

    admin: ApiClient = lib["admin"]
    track_id = lib["tracks"]["Open Road"]
    assert admin.get(f"/api/v1/tracks/{track_id}/waveform").status_code == 404  # not analyzed yet
    track = db.get(Track, uuid.UUID(track_id))
    assert track is not None and track.primary_audio_file_id is not None
    db.add(AudioFeatures(audio_file_id=track.primary_audio_file_id, analyzer_version=2, status="ok", file_size=1,
                         file_mtime=track.added_at, duration_ms=200000, waveform=bytes(range(0, 160))))  # fmt: skip
    db.commit()
    r = admin.get(f"/api/v1/tracks/{track_id}/waveform")
    assert r.status_code == 200 and r.json()["count"] == 160 and r.json()["bars"][:3] == [0, 1, 2]
    assert r.headers["cache-control"] == "private, max-age=86400"
    assert r.json()["duration_ms"] == r.json()["covers_ms"] == 200_000


@pytest.mark.parametrize(("seconds", "analyzed", "covers"), [
    (2400, 900_000, 900_000), (900, 900_000, 900_000), (200.4, 200_000, 200_000), (None, 200_000, 200_000),
])  # fmt: skip
def test_the_waveform_of_a_long_song_says_how_much_it_shows(
    lib: dict[str, Any],  # noqa: F811 - fixture
    db: Session,
    seconds: float | None,
    analyzed: int,
    covers: int,
) -> None:
    """Only the first 15 minutes of a file are analyzed: the bars and values are those of the beginning."""
    from sonara.models import AudioFeatures, Track

    admin: ApiClient = lib["admin"]
    track = db.get(Track, uuid.UUID(lib["tracks"]["Open Road"]))
    assert track is not None and track.primary_audio_file_id is not None
    track.duration_ms = None if seconds is None else round(seconds * 1000)
    db.add(AudioFeatures(audio_file_id=track.primary_audio_file_id, analyzer_version=2, status="ok", file_size=1,
                         file_mtime=track.added_at, duration_ms=analyzed, waveform=bytes(160)))  # fmt: skip
    db.commit()
    whole = 2_400_000 if seconds == 2400 else covers
    wave = admin.get(f"/api/v1/tracks/{track.id}/waveform").json()
    assert (wave["duration_ms"], wave["covers_ms"]) == (whole, covers)
    found = admin.get(f"/api/v1/tracks/{track.id}/analysis").json()["features"]
    assert (found["duration_ms"], found["covers_ms"]) == (whole, covers)
