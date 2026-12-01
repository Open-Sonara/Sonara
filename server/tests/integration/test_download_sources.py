"""What a song downloaded from YouTube gets from its video: the video itself, a cover when it has none, and, for
edits like nightcore, the song it was made from."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.models import Album, Artwork, AudioFile, MusicVideo, RecordingArtistCredit, Track, TrackVideoLink
from sonara.services.videos import sources
from tests.integration.fakes import V1, V2, V3, FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration


def letterboxed(width: int = 480, height: int = 360, bar: int = 45) -> bytes:
    """A thumbnail like YouTube's hqdefault: a 16:9 picture with black bars above and below."""
    image = Image.new("RGB", (width, height), (0, 0, 0))
    image.paste(Image.new("RGB", (width, height - 2 * bar), (200, 40, 90)), (0, bar))
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


def test_square_cover_trims_bars_and_keeps_the_centre() -> None:
    cover = sources.square_cover(letterboxed())
    assert cover is not None
    image = Image.open(io.BytesIO(cover))
    assert image.size == (270, 270)  # the 480x270 picture between the bars, centre square
    assert image.getpixel((5, 5))[0] > 150  # no black bar left
    dark = io.BytesIO()
    Image.new("RGB", (480, 360), (5, 5, 5)).save(dark, "PNG")
    assert sources.square_cover(dark.getvalue()) is not None  # a dark picture isn't trimmed away
    assert sources.square_cover(b"not an image") is None


def download(admin: Any, db: Session, fake: FakeProvider, video_id: str) -> Track:
    grant(admin, "video", f"https://www.youtube.com/watch?v={video_id}")
    job = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{video_id}"}).json()
    assert run_jobs(db) == ["completed"]
    db.expire_all()
    done = admin.get(f"/api/v1/downloads/{job['id']}").json()
    track = db.get(Track, done["result_track_id"])
    assert track is not None
    return track


def test_a_download_gets_its_video_and_a_cover(
    setup: dict[str, Any], fake: FakeProvider, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = setup["admin"]
    asked: list[str] = []
    monkeypatch.setattr(sources, "fetch_thumbnail", lambda vid: asked.append(vid) or letterboxed())
    fake.add(V1, "Nova Lines - Neon Rain (Official Video)", uploader="NovaLinesVEVO")
    track = download(admin, db, fake, V1)
    links = admin.get(f"/api/v1/tracks/{track.id}/videos").json()["items"]
    assert len(links) == 1
    link = links[0]
    assert (link["status"], link["same_recording"], link["is_default"]) == ("confirmed", True, True)
    assert link["video"]["playback"]["watch_url"].endswith(V1) and link["video"]["official"] is True
    # No cover in the file: the thumbnail, squared, stands in, marked as a fallback.
    audio = db.scalar(select(AudioFile).where(AudioFile.track_id == track.id))
    assert audio is not None and audio.artwork_id is not None and asked == [V1]
    art = db.get(Artwork, audio.artwork_id)
    assert art is not None and (art.source, art.width, art.height) == ("video", 270, 270)
    assert admin.get(f"/api/v1/tracks/{track.id}").json()["artwork_url"]
    # YouTube's auto-generated "- Topic" uploads are a still image: no video link, but their picture is the cover.
    fake.add(V2, "Quiet Hours", uploader="Nova Lines - Topic", track="Quiet Hours", artist="Nova Lines")
    topic = download(admin, db, fake, V2)
    assert admin.get(f"/api/v1/tracks/{topic.id}/videos").json()["items"] == []
    topic_audio = db.scalar(select(AudioFile).where(AudioFile.track_id == topic.id))
    assert topic_audio is not None and topic_audio.artwork_id is not None


def test_a_real_cover_replaces_the_stand_in(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.library import artwork as artwork_service
    from sonara.services.library import catalog
    from sonara.services.metadata import sources as metadata_sources

    monkeypatch.setattr(sources, "fetch_thumbnail", lambda vid: letterboxed())
    fake.add(V1, "Nova Lines - Neon Rain", uploader="Nova Lines", album="Night Drive")
    track = download(setup["admin"], db, fake, V1)
    album = db.get(Album, track.album_id)
    assert album is not None and album.artwork_id is not None
    assert artwork_service.is_fallback(db, album.artwork_id)
    real = io.BytesIO()
    Image.new("RGB", (300, 300), (10, 120, 200)).save(real, "PNG")
    cover = artwork_service.store_image(db, real.getvalue(), source="embedded")
    catalog._update_album(db, album, metadata_sources.Resolved(), set(), cover.id)
    assert album.artwork_id == cover.id  # a cover in the file wins over the thumbnail


def test_nightcore_downloads_credit_the_original(
    setup: dict[str, Any], fake: FakeProvider, db: Session
) -> None:
    admin = setup["admin"]
    fake.add(V1, "「Nightcore」 Sweet but Psycho - Ava Max ♡ (Lyrics)", uploader="Nightcore Venyx",
             description="Artist ➥ Ava Max\n\nSong ➥ Sweet but Psycho\n\nStream ➥ https://avamax.lnk.to/x")  # fmt: skip
    track = download(admin, db, fake, V1)
    body = admin.get(f"/api/v1/tracks/{track.id}").json()
    assert body["title"] == "Sweet but Psycho (Nightcore)"
    assert [a["name"] for a in body["artists"]] == ["Ava Max"]
    assert track.source_title == "「Nightcore」 Sweet but Psycho - Ava Max ♡ (Lyrics)"
    # Phase 33: the start of the description is kept for detection, and both are shown.
    assert track.source_description is not None and track.source_description.startswith("Artist ➥ Ava Max")
    assert body["source_title"] == track.source_title
    versions = admin.get(f"/api/v1/tracks/{track.id}/versions").json()
    assert versions["source_description"] == track.source_description
    credits = {
        (c.role, c.name)
        for c in db.scalars(select(RecordingArtistCredit).where(RecordingArtistCredit.track_id == track.id))
    }
    # The channel made the edit and uploaded it; it is never credited as the performer.
    assert credits == {
        ("original_artist", "Ava Max"),
        ("editor", "Nightcore Venyx"),
        ("uploader", "Nightcore Venyx"),
    }
    # A plain upload is split as before.
    fake.add(V2, "Nova Lines - Neon Rain", uploader="Nova Lines")
    plain = download(admin, db, fake, V2)
    assert (plain.title, admin.get(f"/api/v1/tracks/{plain.id}").json()["artists"][0]["name"]) == (
        "Neon Rain",
        "Nova Lines",
    )


def test_older_downloads_catch_up(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                  monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    fake.add(V1, "Nova Lines - Neon Rain", uploader="Nova Lines")
    fake.add(V3, "Nova Lines - Low Tide", uploader="Nova Lines")
    first, second = download(setup["admin"], db, fake, V1), download(setup["admin"], db, fake, V3)
    # As if they were downloaded before this existed: no links, no covers.
    db.execute(TrackVideoLink.__table__.delete())
    db.execute(update(AudioFile).values(artwork_id=None))
    db.commit()
    monkeypatch.setattr(sources, "fetch_thumbnail", lambda vid: letterboxed())
    assert sources.catch_up(db, limit=1) == {"videos": 1, "covers": 1}
    assert sources.catch_up(db, limit=5) == {"videos": 1, "covers": 1}
    assert sources.catch_up(db, limit=5) == {"videos": 0, "covers": 0}  # nothing left, nothing repeated
    db.expire_all()
    for track in (first, second):
        assert (
            db.scalar(select(TrackVideoLink.status).where(TrackVideoLink.track_id == track.id)) == "confirmed"
        )
    assert db.scalar(select(MusicVideo.source_ref).where(MusicVideo.source_ref == V3)) == V3


def test_edits_downloaded_the_old_way_are_credited_again(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.library.tags import read_metadata
    from sonara.services.versions import upload_source

    admin = setup["admin"]
    description = "✔ Ava Max - Sweet But Psycho\n✔ Lyrics in video!"
    fake.add(
        V1, "Nightcore - Sweet But Psycho (Lyrics)", uploader="RubyChan's Nightcore", description=description
    )
    fake.add(
        V2, "Nightcore - Monster (Lyrics)", uploader="RubyChan's Nightcore", description="Artist: Skillet"
    )
    # Downloaded before credits were read from uploads: "Sweet But Psycho" by an artist called "Nightcore".
    with monkeypatch.context() as m:
        m.setattr(upload_source, "from_upload", lambda *a, **k: None)
        old = download(admin, db, fake, V1)
        edited = download(admin, db, fake, V2)
    assert (old.title, old.primary_artists[0].name) == ("Sweet But Psycho", "Nightcore")
    # Someone fixed the second one by hand: it's left alone.
    r = admin.patch(f"/api/v1/tracks/{edited.id}", json={"title": "Monster (Nightcore edit)"})
    assert r.status_code == 200, r.text
    assert sources.reattribute_catch_up(db) == 1
    db.expire_all()
    fixed = db.get(Track, old.id)
    assert fixed is not None
    assert (fixed.title, [a.name for a in fixed.primary_artists]) == (
        "Sweet But Psycho (Nightcore)",
        ["Ava Max"],
    )
    audio = db.scalar(select(AudioFile).where(AudioFile.track_id == old.id))
    assert audio is not None
    tags = read_metadata(Path(audio.library_root.path) / audio.relative_path)
    assert (tags.title, tags.artists) == ("Sweet But Psycho (Nightcore)", ["Ava Max"])
    credits = {
        (c.role, c.name)
        for c in db.scalars(select(RecordingArtistCredit).where(RecordingArtistCredit.track_id == old.id))
    }
    assert credits == {
        ("original_artist", "Ava Max"),
        ("editor", "RubyChan's Nightcore"),
        ("uploader", "RubyChan's Nightcore"),
    }
    assert db.get(Track, edited.id).title == "Monster (Nightcore edit)"  # type: ignore[union-attr]
    # Nothing is read again until next month.
    assert sources.reattribute_catch_up(db) == 0


def test_an_uploader_is_never_taken_for_the_performer(
    setup: dict[str, Any], fake: FakeProvider, db: Session
) -> None:
    """§48.4: a channel that names no artist doesn't become the artist. The track is "Unknown Artist" (so recognition
    and version detection take a look) and the channel is credited as the uploader; artists' own channels and
    yt-dlp's structured artist still name the performer."""
    from sonara.services.recognition.base import unidentified_reason

    admin = setup["admin"]

    def credits(track: Track) -> set[tuple[str, str, str]]:
        return {(c.role, c.name, c.origin) for c in db.scalars(select(RecordingArtistCredit)
                                                               .where(RecordingArtistCredit.track_id == track.id))}  # fmt: skip

    fake.add(V1, "Neon Rain | Lyrics", uploader="Lyric Hub")
    plain = download(admin, db, fake, V1)
    assert (plain.title, [a.name for a in plain.primary_artists]) == ("Neon Rain", ["Unknown Artist"])
    assert credits(plain) == {("uploader", "Lyric Hub", "source")}
    assert unidentified_reason(db, plain) == "unknown_artist"  # recognition picks it up
    assert plain.versions_checked_at is None  # and version detection
    # An edit that names no original artist: the channel is its editor and uploader, not the performer.
    fake.add(V2, "Nightcore - Lonely Road (Lyrics)", uploader="RubyChan's Nightcore")
    edit = download(admin, db, fake, V2)
    assert (edit.title, [a.name for a in edit.primary_artists]) == (
        "Lonely Road (Nightcore)",
        ["Unknown Artist"],
    )
    assert credits(edit) == {
        ("editor", "RubyChan's Nightcore", "source"),
        ("uploader", "RubyChan's Nightcore", "source"),
    }
    # An artist's own channel ("- Topic") and the structured artist field do name the performer.
    fake.add(V3, "Low Tide", uploader="Nova Lines - Topic")
    topic = download(admin, db, fake, V3)
    assert [a.name for a in topic.primary_artists] == ["Nova Lines"]
    assert ("uploader", "Nova Lines - Topic", "source") in credits(topic)
    fake.add("ddddddddddd", "Glass Hours", uploader="Some Channel", artist="Harbor Lights")
    structured = download(admin, db, fake, "ddddddddddd")
    assert (structured.title, [a.name for a in structured.primary_artists]) == (
        "Glass Hours",
        ["Harbor Lights"],
    )


def test_old_edits_naming_no_original_keep_their_artist(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.versions import upload_source

    fake.add(V1, "Nightcore - Lonely Road (Lyrics)", uploader="RubyChan's Nightcore")
    with monkeypatch.context() as m:
        m.setattr(upload_source, "from_upload", lambda *a, **k: None)
        old = download(setup["admin"], db, fake, V1)
    assert (old.title, old.primary_artists[0].name) == ("Lonely Road", "Nightcore")
    assert sources.reattribute_catch_up(db) == 1
    db.expire_all()
    fixed = db.get(Track, old.id)
    assert fixed is not None
    # Retitled as the edit it is; the channel isn't made the artist (and the artist isn't rewritten).
    assert (fixed.title, [a.name for a in fixed.primary_artists]) == (
        "Lonely Road (Nightcore)",
        ["Nightcore"],
    )
    roles = {
        (c.role, c.name)
        for c in db.scalars(select(RecordingArtistCredit).where(RecordingArtistCredit.track_id == old.id))
    }
    assert roles == {("editor", "RubyChan's Nightcore"), ("uploader", "RubyChan's Nightcore")}
