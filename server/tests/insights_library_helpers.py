"""Helpers for the tests of Sonara Insights' library pages: what a check finds, and rows its tests need."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from sonara.models import (
    AudioAnalysisResult,
    AudioFile,
    AudioFingerprint,
    DownloadJob,
    DuplicateGroup,
    DuplicateMember,
    MetadataLock,
    RecordingQualityStatus,
    Track,
    User,
    UserTrackStatistics,
)
from sonara.services.insights import scope
from sonara.services.insights.library import checks, repairs
from tests.blend_helpers import _root

ALL_ON = repairs.Switches(musicbrainz=True, recognition=True, analysis=True, fingerprints=True, lyrics=True)


def everything_on(monkeypatch: pytest.MonkeyPatch, **off: bool) -> None:
    """Every service is there, whatever this machine has installed; ``lyrics=False`` turns one off."""
    values = {**ALL_ON.__dict__, **off}
    monkeypatch.setattr(repairs, "switches", lambda db: repairs.Switches(**values))


def found(db: Session, check: str, user: User | None = None, *, now: datetime | None = None) -> set[str]:
    """The titles a check finds; with ``user`` as this person sees it."""
    if user is None:
        return _titles(db, checks.Reader(db, now=now), check)
    with scope.as_person(db, user):
        return _titles(db, checks.Reader(db, user, now=now), check)


def _titles(db: Session, reader: checks.Reader, check: str) -> set[str]:
    return set(db.scalars(select(Track.title).where(checks.condition(reader, checks.get(check)))))


def lock(db: Session, kind: str, entity_id: uuid.UUID | None, *fields: str) -> None:
    db.add_all(MetadataLock(entity_type=kind, entity_id=entity_id, field=f) for f in fields)
    db.commit()


def file_of(db: Session, track: Track) -> AudioFile:
    found = db.get(AudioFile, track.primary_audio_file_id)
    assert found is not None
    return found


def set_file(db: Session, track: Track, **columns: Any) -> AudioFile:
    audio = file_of(db, track)
    for key, value in columns.items():
        setattr(audio, key, value)
    db.commit()
    return audio


def add_file(db: Session, track: Track, **columns: Any) -> AudioFile:
    """A second file of a track, in the same folder."""
    first = file_of(db, track)
    audio = AudioFile(**{
        "track_id": track.id, "library_root_id": first.library_root_id, "relative_path": f"{uuid.uuid4()}.mp3",
        "size_bytes": 1000, "mtime": datetime(2024, 1, 1, tzinfo=UTC), "codec": "mp3", "container": "mp3", **columns,
    })  # fmt: skip
    db.add(audio)
    db.commit()
    return audio


def fingerprint(db: Session, *tracks: Track) -> None:
    for track in tracks:
        audio = file_of(db, track)
        db.add(AudioFingerprint(audio_file_id=audio.id, status="ok", file_size=audio.size_bytes,
                                file_mtime=audio.mtime, duration_s=120, fingerprint=b"\x00" * 8))  # fmt: skip
    db.commit()


def duplicates(db: Session, tier: int, tracks: Iterable[Track], status: str = "open") -> DuplicateGroup:
    group = DuplicateGroup(
        kind=("exact", "identical", "possible", "related")[tier - 1],
        tier=tier,
        status=status,
        signature=uuid.uuid4().hex,
        confidence=0.9,
    )
    db.add(group)
    db.flush()
    db.add_all(DuplicateMember(group_id=group.id, track_id=t.id) for t in tracks)
    db.commit()
    return group


def played(db: Session, user: User, plays: dict[str, tuple[Track, int, datetime | None]]) -> None:
    """How often the person played tracks, as Sonara keeps it per track."""
    db.add_all(UserTrackStatistics(user_id=user.id, track_id=track.id, play_count=n, last_played_at=at)
               for track, n, at in plays.values())  # fmt: skip
    db.commit()


def quality(db: Session, track: Track, compliance: str, **columns: Any) -> None:
    db.add(RecordingQualityStatus(track_id=track.id, compliance=compliance, **columns))
    db.commit()


def deep_analysis(db: Session, track: Track, authenticity: str | None, **columns: Any) -> None:
    from sonara.services.quality.analysis import ALGORITHM_VERSION

    audio = file_of(db, track)
    db.add(AudioAnalysisResult(**{
        "audio_file_id": audio.id, "status": "ok", "algorithm_version": ALGORITHM_VERSION,
        "content_version": audio.media_version, "authenticity": authenticity, **columns,
    }))  # fmt: skip
    db.commit()


def downloaded(db: Session, user: User, track: Track, at: datetime, state: str = "completed") -> None:
    source = uuid.uuid4().hex
    db.add(DownloadJob(requested_by_id=user.id, state=state, result_track_id=track.id, finished_at=at, created_at=at,
                       job_key=source, provider="direct", source_kind="track", source_id=source,
                       source_url="https://example.org/a"))  # fmt: skip
    db.commit()


@contextmanager
def questions(db: Session) -> Iterator[list[str]]:
    """Every statement the database gets inside the block."""
    bind, asked = db.get_bind(), list[str]()

    def seen(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        asked.append(statement)

    event.listen(bind, "before_cursor_execute", seen)
    try:
        yield asked
    finally:
        event.remove(bind, "before_cursor_execute", seen)


def many_tracks(db: Session, n: int) -> None:
    """``n`` tracks by ``n / 50`` artists on ``n / 10`` albums, each with a file: every other one MP3, the rest FLAC. Every
    fourth track has no year. Written by the database itself, so large numbers stay quick."""
    root = _root(db, remote=False)
    values = {"n": n, "artists": max(1, n // 50), "albums": max(1, n // 10), "root": root.id}
    for statement in _MANY:
        db.execute(text(statement), values)
    db.commit()


_MANY = (
    """INSERT INTO artists (id, name, sort_name, name_normalized)
       SELECT md5('artist' || i)::uuid, 'Many ' || i, 'Many ' || i, 'many ' || i FROM generate_series(0, :artists - 1) i""",
    """INSERT INTO albums (id, title, title_normalized, album_artist_id)
       SELECT md5('album' || i)::uuid, 'Record ' || i, 'record ' || i, md5('artist' || i % :artists)::uuid
       FROM generate_series(0, :albums - 1) i""",
    """INSERT INTO tracks (id, title, title_normalized, album_id, track_number, duration_ms, release_year, added_at)
       SELECT md5('track' || i)::uuid, 'Song ' || i, 'song ' || i, md5('album' || i % :albums)::uuid, i / :albums + 1,
              180000, CASE WHEN i % 4 = 0 THEN NULL ELSE 1960 + i % 60 END, '2025-01-01T00:00:00Z'
       FROM generate_series(0, :n - 1) i""",
    """INSERT INTO track_artists (track_id, artist_id, role, position)
       SELECT md5('track' || i)::uuid, md5('artist' || (i % :albums) % :artists)::uuid, 'primary', 0
       FROM generate_series(0, :n - 1) i""",
    """INSERT INTO audio_files (id, track_id, library_root_id, relative_path, size_bytes, mtime, codec, container, lossless,
                                status)
       SELECT md5('file' || i)::uuid, md5('track' || i)::uuid, :root, i || '.audio', 5000000 + i, '2024-01-01T00:00:00Z',
              CASE WHEN i % 2 = 0 THEN 'mp3' ELSE 'flac' END, CASE WHEN i % 2 = 0 THEN 'mp3' ELSE 'flac' END, i % 2 = 1,
              'present'
       FROM generate_series(0, :n - 1) i""",
    """UPDATE tracks t SET primary_audio_file_id = f.id FROM audio_files f
       WHERE f.track_id = t.id AND f.library_root_id = :root""",
)
