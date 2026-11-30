"""The media of quiz questions, sent without saying what it is.

A clip is cut from the track with FFmpeg (only the seconds the question plays, with every tag and picture
stripped) in a codec the client can play, chosen like the normal stream does (``formats``, the listener's or
device's quality). It is cached under the transcoding cache, so the cache's size limit covers clips too. A cover
is the album's artwork, sent through the quiz rather than by its (content-addressed) artwork id.

Phase 31: a track in a remote library is cut from a copy staged for the moment (``media.local_file``), only when the
clip isn't cached yet.
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ServiceUnavailable
from sonara.models import Artwork, AudioFile, RewindQuiz, Track, User
from sonara.services.library import streaming, transcode
from sonara.services.rewind.quiz import media_question

logger = logging.getLogger(__name__)
TIMEOUT_S = 60


def _plan(db: Session, user: User, audio: AudioFile, *, quality: str | None, bitrate: int | None,
          accept: set[str] | None, device_id: uuid.UUID | None) -> transcode.Plan:  # fmt: skip
    """What the clip is encoded as: the normal stream's choice when it transcodes; otherwise (the client could
    play the original) the same codec negotiation, at the original's bitrate up to the "high" quality."""
    choice = transcode.plan(db, user, audio, quality=quality, bitrate=bitrate, accept=accept,
                            device_id=device_id)  # fmt: skip
    if choice.transcode:
        return choice
    tx = transcode._settings(db).transcoding
    codec = tx.codec
    if accept is not None and codec not in accept:
        codec = next((c for c in transcode.CODECS if c in accept), codec)
    kbps = tx.high_kbps if audio.lossless or not audio.bitrate_kbps else min(audio.bitrate_kbps, tx.high_kbps)
    extension, media_type = transcode._CONTAINER[codec]
    return replace(choice, transcode=True, codec=codec, bitrate_kbps=transcode.snap_bitrate(kbps), lossless=False,
                   reason="quiz clip", media_type=media_type, extension=extension)  # fmt: skip


def _audio(db: Session, track: Track) -> tuple[AudioFile, Path | None]:
    """The track's primary file and its path: the path in a folder library, None in a remote one."""
    from sonara.services.storage import media

    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is not None and media.is_remote_root(audio.library_root):
        if audio.status != "present":
            raise NotFound("The audio file for this track is not available.")
        return audio, None
    target = streaming.resolve(db, track)
    return target.audio_file, target.path


@contextlib.contextmanager
def _source(db: Session, audio: AudioFile, path: Path | None) -> Iterator[Path]:
    from sonara.services.storage import media

    if path is not None:
        yield path
        return
    with media.local_file(db, audio, purpose="clip") as staged:
        yield staged


def clip_file(db: Session, user: User, quiz: RewindQuiz, index: int, *, quality: str | None = None,
              bitrate: int | None = None, accept: set[str] | None = None,
              device_id: uuid.UUID | None = None) -> tuple[Path, str]:  # fmt: skip
    """(file, media type) of question ``index``'s clip, cut once and cached."""
    clip = (media_question(quiz, index).get("media") or {}).get("clip")
    if not isinstance(clip, dict) or not clip.get("track_id"):
        raise NotFound("This question has no clip.")
    track = db.get(Track, uuid.UUID(str(clip["track_id"])))
    if track is None:
        raise NotFound("The music of this question is no longer in the library.")
    start_s, duration_s = float(clip.get("start_s") or 0), float(clip.get("duration_s") or 0)
    from sonara.services.compilations import service as compilations

    virtual = compilations.segment(db, track)
    if virtual is not None:  # a part of a compilation: cut from the original, from the part's start
        source = db.get(Track, virtual.source_track_id)
        if source is None:
            raise NotFound("The music of this question is no longer in the library.")
        start_s += virtual.start_ms / 1000
        track = source
    audio, source_path = _audio(db, track)
    plan = _plan(db, user, audio, quality=quality, bitrate=bitrate, accept=accept, device_id=device_id)
    assert plan.extension is not None
    assert plan.media_type is not None
    stamp = int(audio.mtime.timestamp())
    path = (transcode.cache_dir() / "quiz-clips" / audio.id.hex[:2]
            / f"{audio.id.hex}-{stamp}-{round(start_s * 10)}-{round(duration_s * 10)}-{plan.codec}-{plan.bitrate_kbps}.{plan.extension}")  # fmt: skip
    if path.exists():
        os.utime(path)  # most recently used
        return path, plan.media_type
    binary = transcode.ffmpeg_binary()
    if binary is None:
        raise ServiceUnavailable("Quiz clips need FFmpeg, which isn't installed on the server.")
    path.parent.mkdir(parents=True, exist_ok=True)
    slots = transcode._transcode_slots()
    if not slots.acquire(timeout=transcode.SLOT_WAIT_S):
        raise ServiceUnavailable("The server is busy transcoding; try the clip again shortly.")
    partial = path.with_suffix(path.suffix + f".{uuid.uuid4().hex[:8]}.part")
    stack = contextlib.ExitStack()
    try:
        args = transcode.command(
            binary, stack.enter_context(_source(db, audio, source_path)), partial, plan
        )  # strips tags and pictures (-map_metadata -1)
        at = args.index("-i")
        args[at:at] = ["-ss", f"{start_s:.2f}", "-t", f"{duration_s:.2f}"]
        flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0
        try:
            done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                args, capture_output=True, timeout=TIMEOUT_S, check=False, creationflags=flags
            )
        except subprocess.TimeoutExpired as exc:
            raise ServiceUnavailable("Cutting the clip took too long.") from exc
        if done.returncode != 0 or not partial.exists() or partial.stat().st_size == 0:
            message = done.stderr.decode("utf-8", "replace").strip().splitlines()
            logger.warning("quiz clip failed", extra={"audio_file_id": str(audio.id),
                                                      "reason": message[-1] if message else done.returncode})  # fmt: skip
            raise ServiceUnavailable("This clip couldn't be prepared.")
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)
        slots.release()
        stack.close()
    return path, plan.media_type


def cover_file(db: Session, quiz: RewindQuiz, index: int, size: int | None) -> tuple[Path, str]:
    """(file, media type) of question ``index``'s cover."""
    from sonara.services.library import artwork as artwork_service

    artwork_id = (media_question(quiz, index).get("media") or {}).get("artwork_id")
    if not artwork_id:
        raise NotFound("This question has no cover.")
    artwork = db.get(Artwork, uuid.UUID(str(artwork_id)))
    if artwork is None:
        raise NotFound("The cover of this question is no longer in the library.")
    path, media_type = artwork_service.resolve_file(artwork, size or 512)
    if not path.is_file():
        raise NotFound("The cover of this question is missing.")
    return path, media_type
