"""Compilation importer (Phase 20): sources, chapter editing, detection, and processing into tracks.

Processing happens in the worker (``compilations.process``):

* **split** — every chapter that isn't excluded is cut out of the original with FFmpeg (stream copy, or re-encoded
  for exact boundaries; lossless sources always go to FLAC), tagged, checked for duplicates against the library
  (checksum and fingerprint), and stored in the chosen library; songs without a confident artist are queued for
  recognition and new tracks for MusicBrainz enrichment.
* **virtual** — every chapter becomes a track that plays its span of the original file. Nothing is copied; the
  original keeps its continuous listening experience. Virtual tracks can be turned into files later; once a part
  is a file, its virtual track is folded into it (playlists, likes and history move) so nothing is listed twice.

Either way a playlist in the original order (optional) and a report are made. Phase 35: the parts can also take the
original's place in playlists that hold it (``replace_in_playlists``, :mod:`.placement`) once every chapter was
made, and a download marked "it's a whole album or mix" starts an import by itself (:mod:`.downloads`). The original
is kept unless the import says otherwise, and only after every chapter was made and verified (a cancelled or partly
failed run keeps it). A file the library already owned is never deleted: only the file this import's own download
created can be removed.

A chapter's artist is the one its tracklist, CUE sheet or chapter data names. Without one, it is the album artist
only when someone said every song is by them (``same_artist``); otherwise the track is "Unknown Artist" and is
identified by recognition. The uploader of a link is never taken for the artist.
"""

from __future__ import annotations

import contextlib
import logging
import re
import shutil
import subprocess
import uuid
import zlib
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import (
    Conflict,
    Forbidden,
    IntegrationError,
    NotFound,
    ServiceUnavailable,
    ValidationFailed,
)
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    CompilationChapter,
    CompilationImport,
    CompilationSource,
    DownloadJob,
    LibraryRoot,
    Playlist,
    Track,
    User,
    VirtualTrack,
)
from sonara.services.compilations import chapters as parse
from sonara.services.storage import media as storage_media
from sonara.services.storage import routing as storage_routing
from sonara.worker import dispatch

logger = logging.getLogger(__name__)
LOSSLESS = {"flac", "alac", "wav", "aiff", "pcm_s16le", "pcm_s24le", "ape", "wavpack"}
EXTENSIONS = {"mp3": ".mp3", "aac": ".m4a", "alac": ".m4a", "opus": ".opus", "vorbis": ".ogg", "flac": ".flac",
              "wav": ".wav"}  # fmt: skip
MAX_CHAPTERS = 500
# An import whose worker stopped (or whose task was lost) is sent again by the scheduler: after this long without a
# change and with no worker holding it, at most MAX_RESENDS times before it is marked failed.
RESEND_AFTER = timedelta(minutes=10)
MAX_RESENDS = 3
_LOCK_CLASS = 43  # advisory lock class held by the worker making an import's tracks (the scanner uses 42)
UNKNOWN_ARTIST = "Unknown Artist"
VARIOUS_ARTISTS = "Various Artists"


def config(db: Session) -> Any:
    from sonara.services.settings import CompilationSettings, get_group

    return get_group(db, "compilations", CompilationSettings)


def require_enabled(db: Session) -> None:
    """New imports, processing and turning parts into files need the importer to be on (Settings → Compilations)."""
    if not config(db).enabled:
        raise Forbidden("Compilation imports are turned off in the server settings (Settings → Compilations).",
                        details={"reason": "disabled"})  # fmt: skip


def ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def ffprobe() -> str | None:
    return shutil.which("ffprobe")


def _flags() -> int:
    import sys

    return int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0


# --- sources --------------------------------------------------------------------------------------------------


def _source_path(db: Session, track: Track) -> Path:
    from sonara.services.library import streaming

    return streaming.resolve(db, track).path


def _remote_audio(db: Session, track: Track) -> Any:
    """The track's primary file when it's in a remote library (None for a folder library)."""
    from sonara.services.storage import media

    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None or not media.is_remote_root(audio.library_root):
        return None
    if audio.status != "present":
        raise NotFound("The audio file for this track is not available.")
    return audio


@contextlib.contextmanager
def _source(db: Session, track: Track) -> Iterator[Path]:
    """The recording's file for FFmpeg and FFprobe while the block runs: the file itself in a folder library (as
    before), a copy staged for the moment for a remote library (Phase 31, ``media.local_file``)."""
    from sonara.services.storage import media

    audio = _remote_audio(db, track)
    if audio is None:
        yield _source_path(db, track)
        return
    with media.local_file(db, audio, purpose="compilation") as path:
        yield path


def _cue_for(db: Session, track: Track, path: Path) -> str | None:
    """A CUE sheet next to the recording: next to the file, or next to the object in a remote library."""
    from sonara.services.storage import media, registry
    from sonara.services.storage.base import StorageError

    audio = _remote_audio(db, track)
    if audio is None:
        return _cue_next_to(path)
    adapter = registry.adapter_for(db, media.root_location(db, audio.library_root))
    key = audio.relative_path
    for candidate in (str(PurePosixPath(key).with_suffix(".cue")), f"{key}.cue"):
        try:
            info = adapter.head(candidate)
            if info.size > 1_000_000:
                continue
            raw = adapter.read_range(candidate, 0, max(0, info.size - 1)) if info.size else b""
        except StorageError:
            continue
        for encoding in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
    return None


def embedded_chapters(path: Path) -> list[dict[str, Any]]:
    """Chapters stored in the file (MP4/Matroska/Ogg chapter marks), read with ffprobe."""
    binary = ffprobe()
    if binary is None:
        return []
    try:
        result = subprocess.run([binary, "-v", "error", "-print_format", "json", "-show_chapters", "--", str(path)],  # noqa: S603
                                capture_output=True, timeout=60, check=False, creationflags=_flags())  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    return [c.to_json() for c in parse.parse_json(result.stdout.decode("utf-8", "replace")).chapters]


def _cue_next_to(path: Path) -> str | None:
    for candidate in (path.with_suffix(".cue"), path.with_name(path.name + ".cue")):
        try:
            if candidate.is_file() and candidate.stat().st_size <= 1_000_000:
                raw = candidate.read_bytes()
                for encoding in ("utf-8-sig", "cp1252", "latin-1"):
                    try:
                        return raw.decode(encoding)
                    except UnicodeDecodeError:
                        continue
        except OSError:
            continue
    return None


def get_import(db: Session, user: User, import_id: uuid.UUID) -> CompilationImport:
    imp = db.get(CompilationImport, import_id)
    if imp is None or (imp.user_id != user.id and not user.has_permission("library.manage")):
        raise NotFound("Compilation import not found.")
    refresh_source(db, imp)
    return imp


def list_imports(db: Session, user: User) -> list[CompilationImport]:
    query = select(CompilationImport).order_by(CompilationImport.created_at.desc()).limit(200)
    if not user.has_permission("library.manage"):
        query = query.where(CompilationImport.user_id == user.id)
    return list(db.scalars(query))


def chapters_of(db: Session, imp: CompilationImport) -> list[CompilationChapter]:
    return list(db.scalars(select(CompilationChapter).where(CompilationChapter.import_id == imp.id)
                           .order_by(CompilationChapter.position)))  # fmt: skip


def _new_import(db: Session, user: User, source: CompilationSource, name: str | None) -> CompilationImport:
    imp = CompilationImport(source_id=source.id, user_id=user.id, name=(name or source.title)[:300],
                            album=source.title[:500])  # fmt: skip
    db.add(imp)
    db.flush()
    return imp


def create_from_track(
    db: Session, user: User, track_id: uuid.UUID, name: str | None = None
) -> CompilationImport:
    """Start from a recording in the library; chapters come from the file or a CUE sheet next to it when present.
    The recording's artist becomes the album artist (the DJ of a mix, the band of a concert); songs without an
    artist of their own are only theirs when someone says so."""
    require_enabled(db)
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    if db.get(VirtualTrack, track.id) is not None:
        raise ValidationFailed({"track_id": ["this is already a part of a compilation"]})
    with _source(db, track) as path:
        found_chapters, cue = embedded_chapters(path), _cue_for(db, track, path)
    source = CompilationSource(kind="track", track_id=track.id, title=track.title, duration_ms=track.duration_ms,
                               chapters=found_chapters, cue_sheet=cue, status="ready",
                               created_by_id=user.id)  # fmt: skip
    db.add(source)
    db.flush()
    imp = _new_import(db, user, source, name)
    if track.primary_artists:
        imp.album_artist = track.primary_artists[0].name
    if source.chapters:
        set_chapters(db, imp, source.chapters, origin="chapters")
    elif source.cue_sheet:
        parsed = parse.parse_cue(source.cue_sheet)
        checked = parse.normalize(parsed.chapters, source.duration_ms)
        if checked.chapters:
            set_chapters(db, imp, checked.chapters, origin="cue")
    return imp


def create_from_url(db: Session, user: User, url: str, name: str | None = None) -> CompilationImport:
    """Start from an authorized link: its chapters or description come first; the audio is downloaded through the
    acquisition engine (authorized sources and approvals apply) and becomes the source when it arrives.

    The link's uploader is not taken for the artist: only an artist the service itself names is the album artist."""
    from sonara.providers.acquisition import registry
    from sonara.providers.acquisition.base import AcquisitionError, InvalidSource
    from sonara.services import acquisition

    require_enabled(db)
    if not user.has_permission("acquisition.request"):
        raise Forbidden(
            "You do not have permission to download from links.", details={"missing": ["acquisition.request"]}
        )
    try:
        provider, ref = registry.parse(url)
    except InvalidSource as exc:
        raise ValidationFailed({"url": [str(exc)]}) from exc
    try:
        media = provider.describe(ref)
    except AcquisitionError as exc:
        raise ValidationFailed({"url": [f"couldn't read it: {exc}"]}) from exc
    result = acquisition.request(db, user, url, title_hint=media.title, artist_hint=media.uploader)
    job = result.job
    if job.state in ("failed", "rejected", "cancelled"):
        raise Conflict(job.message or "This link can't be downloaded.")
    # Only a download this request started is this import's own (an earlier request's job, or a link whose audio
    # the library already has, is not: that file can never be removed by the import).
    own = result.created and job.state not in ("skipped", "completed")
    source = CompilationSource(kind="url", url=ref.canonical_url, provider=provider.id, download_job_id=job.id,
                               title=media.title[:500], duration_ms=(media.duration_s or 0) * 1000 or None,
                               description=media.description, chapters=media.chapters, status="downloading",
                               own_download=own, created_by_id=user.id)  # fmt: skip
    db.add(source)
    db.flush()
    imp = _new_import(db, user, source, name)
    imp.album_artist = (media.artist or "").strip()[:500] or None
    video_chapters = parse.parse_json({"chapters": media.chapters}).chapters if media.chapters else []
    for chapters, origin in (
        (video_chapters, "chapters"),
        (
            parse.parse_tracklist(media.description or "", duration_ms=source.duration_ms).chapters,
            "description",
        ),
    ):
        checked = parse.normalize(chapters, source.duration_ms)
        if len(checked.chapters) >= 2:
            set_chapters(db, imp, checked.chapters, origin=origin)
            break
    refresh_source(db, imp)
    return imp


def refresh_source(db: Session, imp: CompilationImport) -> CompilationSource:
    """Follow the download of a link source: ready (with its track) once the audio is in the library."""
    source = db.get(CompilationSource, imp.source_id)
    assert source is not None
    if source.status == "downloading" and source.download_job_id:
        job = db.get(DownloadJob, source.download_job_id)
        if job is None or job.state in ("failed", "cancelled", "rejected"):
            source.status, source.error = "failed", (job.message if job else "The download was removed.")
        elif job.result_track_id is not None and job.state in ("completed", "skipped"):
            track = db.get(Track, job.result_track_id)
            source.track_id, source.status = job.result_track_id, "ready"
            if track is not None and track.duration_ms:
                source.duration_ms = track.duration_ms
            if job.state == "completed" and source.own_download and job.result_path:
                # the exact file this import's download created (the track may have other files too)
                source.downloaded_file_id = db.scalar(
                    select(AudioFile.id).where(AudioFile.track_id == job.result_track_id,
                                               AudioFile.relative_path == job.result_path).limit(1)
                )  # fmt: skip
            else:
                source.own_download = False  # "Already in your library": the file isn't this import's
        db.flush()
    return source


def downloaded_file(db: Session, source: CompilationSource) -> AudioFile | None:
    """The file this import's own download created, while it is still there; None for anything else."""
    if source.kind != "url" or not source.own_download or source.downloaded_file_id is None:
        return None
    audio = db.get(AudioFile, source.downloaded_file_id)
    return audio if audio is not None and audio.status == "present" else None


# --- chapters -------------------------------------------------------------------------------------------------


def _clean(raw: dict[str, Any], n: int) -> dict[str, Any]:
    def text(key: str, limit: int = 500) -> str | None:
        value = raw.get(key)
        return value.strip()[:limit] if isinstance(value, str) and value.strip() else None

    start, end = raw.get("start_ms"), raw.get("end_ms")
    if isinstance(start, bool) or not isinstance(start, int) or start < 0:
        raise ValidationFailed({f"chapters.{n}.start_ms": ["a whole number of milliseconds"]})
    if isinstance(end, bool) or not isinstance(end, int) or end <= start:
        raise ValidationFailed({f"chapters.{n}.end_ms": ["after the start"]})
    return {"start_ms": start, "end_ms": end, "title": text("title") or f"Track {n + 1}", "artist": text("artist"),
            "album": text("album"), "excluded": bool(raw.get("excluded")), "uncertain": bool(raw.get("uncertain"))}  # fmt: skip


def set_chapters(
    db: Session, imp: CompilationImport, chapters: list[dict[str, Any]], *, origin: str = "manual"
) -> list[str]:
    """Replace the chapters (the editor saves them all at once). Overlaps and spans past the end are refused."""
    if imp.status not in ("draft", "failed"):
        raise Conflict("This import has already been processed.")
    if len(chapters) > MAX_CHAPTERS:
        raise ValidationFailed({"chapters": [f"at most {MAX_CHAPTERS} chapters"]})
    rows = sorted((_clean(c, n) for n, c in enumerate(chapters)), key=lambda c: c["start_ms"])
    source = db.get(CompilationSource, imp.source_id)
    duration = source.duration_ms if source else None
    for n, row in enumerate(rows):
        if duration is not None and row["end_ms"] > duration + 1000:
            raise ValidationFailed(
                {f"chapters.{n}.end_ms": [f"after the end of the recording ({parse.fmt(duration)})"]}
            )
        if n and row["start_ms"] < rows[n - 1]["end_ms"]:
            raise ValidationFailed({f"chapters.{n}.start_ms": [f"overlaps “{rows[n - 1]['title']}”"]})
    db.execute(delete(CompilationChapter).where(CompilationChapter.import_id == imp.id))
    for position, row in enumerate(rows, start=1):
        db.add(CompilationChapter(import_id=imp.id, position=position, **row))
    imp.chapter_origin = origin
    db.flush()
    warnings = []
    if duration is not None and rows:
        covered = sum(r["end_ms"] - r["start_ms"] for r in rows if not r["excluded"])
        if covered < duration * 0.5:
            warnings.append("The chapters cover less than half of the recording.")
    return warnings


def from_text(
    db: Session, imp: CompilationImport, text: str, fmt: str = "auto", times: str = "auto"
) -> dict[str, Any]:
    """Chapters from a pasted tracklist, CUE sheet or JSON chapter file. ``times`` says whether a tracklist's
    times are start times or track lengths (``auto``: worked out, see :func:`chapters.looks_like_lengths`)."""
    if fmt not in ("auto", "timestamps", "cue", "json"):
        raise ValidationFailed({"format": ["auto, timestamps, cue or json"]})
    if times not in parse.TIMES:
        raise ValidationFailed({"times": ["auto, starts or lengths"]})
    source = db.get(CompilationSource, imp.source_id)
    duration = source.duration_ms if source else None
    if fmt == "auto":
        parsed = parse.detect(text, times=times, duration_ms=duration)
    elif fmt == "timestamps":
        parsed = parse.parse_tracklist(text, times=times, duration_ms=duration)
    else:
        parsed = parse.parse_cue(text) if fmt == "cue" else parse.parse_json(text)
    checked = parse.normalize(parsed.chapters, duration)
    if not checked.chapters:
        raise ValidationFailed({"text": checked.errors or ["no timestamps found"]})
    warnings = (
        parsed.warnings + checked.warnings + set_chapters(db, imp, checked.chapters, origin=parsed.origin)
    )
    return {"warnings": warnings, "errors": checked.errors, "times": parsed.times}


def from_source(db: Session, imp: CompilationImport, kind: str) -> dict[str, Any]:
    """Use the chapters found with the source again: ``chapters`` (embedded or video), ``cue`` or ``description``."""
    source = db.get(CompilationSource, imp.source_id)
    assert source is not None
    if kind == "chapters" and source.chapters:
        parsed = parse.parse_json({"chapters": [{"start_ms": c["start_ms"], "end_ms": c.get("end_ms"), "title": c["title"],
                                                 "artist": c.get("artist")} if "start_ms" in c else c
                                                for c in source.chapters]})  # fmt: skip
    elif kind == "cue" and source.cue_sheet:
        parsed = parse.parse_cue(source.cue_sheet)
    elif kind == "description" and source.description:
        parsed = parse.parse_tracklist(source.description, duration_ms=source.duration_ms)
    else:
        raise NotFound("The source has no such chapter information.")
    checked = parse.normalize(parsed.chapters, source.duration_ms)
    if not checked.chapters:
        raise ValidationFailed({"kind": checked.errors or ["no usable chapters"]})
    return {
        "warnings": parsed.warnings + checked.warnings + set_chapters(db, imp, checked.chapters, origin=kind),
        "errors": checked.errors,
    }


def from_album(db: Session, imp: CompilationImport, *, album_id: uuid.UUID | None = None,
               durations_ms: list[int] | None = None) -> dict[str, Any]:  # fmt: skip
    """Boundaries from an album's track lengths (an album played back to back) or from given lengths. They are
    worked out, not given, so every one is marked uncertain."""
    titles: list[str] = []
    artists: list[str | None] = []
    if album_id is not None:
        tracks = list(db.scalars(select(Track).where(Track.album_id == album_id)
                                 .order_by(Track.disc_number.nulls_first(), Track.track_number.nulls_last())))  # fmt: skip
        if not tracks or any(not t.duration_ms for t in tracks):
            raise ValidationFailed({"album_id": ["an album whose tracks all have a length"]})
        durations_ms = [t.duration_ms or 0 for t in tracks]
        titles = [t.title for t in tracks]
        artists = [t.primary_artists[0].name if t.primary_artists else None for t in tracks]
    if not durations_ms or any(d <= 0 for d in durations_ms):
        raise ValidationFailed({"durations_ms": ["positive lengths"]})
    source = db.get(CompilationSource, imp.source_id)
    parsed = parse.from_durations(durations_ms, titles or None, artists or None)
    checked = parse.normalize(parsed.chapters, source.duration_ms if source else None)
    origin = "album" if album_id is not None else "durations"
    warnings = checked.warnings + set_chapters(db, imp, checked.chapters, origin=origin)
    if source and source.duration_ms and abs(sum(durations_ms) - source.duration_ms) > 10_000:
        warnings.append("The lengths don't add up to the recording's length; check the boundaries.")
    return {"warnings": warnings, "errors": checked.errors}


_SILENCE = re.compile(r"silence_(start|end): (-?\d+(?:\.\d+)?)")


def silences(path: Path, *, noise_db: float, min_silence_ms: int) -> list[tuple[int, int]]:
    """Silent stretches found by FFmpeg's ``silencedetect`` as (start, end) milliseconds."""
    binary = ffmpeg()
    if binary is None:
        raise ServiceUnavailable("Silence detection needs FFmpeg, which is not installed.")
    command = [binary, "-nostdin", "-hide_banner", "-i", str(path), "-af",
               f"silencedetect=noise={noise_db:g}dB:d={min_silence_ms / 1000:g}", "-f", "null", "-"]  # fmt: skip
    try:
        result = subprocess.run(  # noqa: S603
            command, capture_output=True, timeout=1800, check=False, creationflags=_flags()
        )
    except subprocess.TimeoutExpired as exc:
        raise ServiceUnavailable("Silence detection took too long.") from exc
    found: list[tuple[int, int]] = []
    start: int | None = None
    for kind, value in _SILENCE.findall(result.stderr.decode("utf-8", "replace")):
        ms = max(0, int(float(value) * 1000))
        if kind == "start":
            start = ms
        elif start is not None:
            found.append((start, ms))
            start = None
    return found


def detect_silence(db: Session, imp: CompilationImport, *, noise_db: float | None = None,
                   min_silence_ms: int | None = None) -> dict[str, Any]:  # fmt: skip
    """Boundaries at the middle of silent stretches. Detected boundaries are marked uncertain: continuous mixes
    rarely have clean gaps, so check them before processing."""
    cfg = config(db)
    source = refresh_source(db, imp)
    if source.track_id is None:
        raise Conflict("The recording isn't in the library yet.")
    track = db.get(Track, source.track_id)
    assert track is not None
    with _source(db, track) as path:
        gaps = silences(path, noise_db=noise_db if noise_db is not None else cfg.silence_noise_db,
                        min_silence_ms=min_silence_ms or cfg.silence_min_ms)  # fmt: skip
    duration = source.duration_ms or track.duration_ms
    cuts = [0] + [(a + b) // 2 for a, b in gaps if a > 0 and (duration is None or b < duration)]
    chapters = [parse.Chapter(start_ms=s, title=f"Part {n + 1}") for n, s in enumerate(cuts)]
    checked = parse.normalize(chapters, duration, min_length_ms=cfg.min_segment_s * 1000)
    rows = [{**c, "uncertain": True} for c in checked.chapters]
    if len(rows) < 2:
        return {"warnings": ["No usable silences were found; add boundaries by hand."], "errors": checked.errors,
                "found": len(gaps)}  # fmt: skip
    warnings = checked.warnings + set_chapters(db, imp, rows, origin="silence")
    return {"warnings": warnings, "errors": checked.errors, "found": len(gaps)}


def detect_transitions(
    db: Session, imp: CompilationImport, *, min_length_s: int | None = None
) -> dict[str, Any]:
    """Boundaries where the sound changes (transitions between songs, acoustic changes), from local analysis of the
    decoded audio. Every boundary is a guess and is marked uncertain; continuous mixes are reported as such, since
    their songs overlap and can't be cut out cleanly."""
    from sonara.services.compilations import transitions

    cfg = config(db)
    source = refresh_source(db, imp)
    if source.track_id is None:
        raise Conflict("The recording isn't in the library yet.")
    track = db.get(Track, source.track_id)
    assert track is not None
    if ffmpeg() is None:
        raise ServiceUnavailable("Finding transitions needs FFmpeg, which is not installed.")
    gap = max(cfg.min_segment_s, min_length_s or 60)
    try:
        with _source(db, track) as path:
            found = transitions.analyze(path, min_gap_s=gap)
    except (OSError, ValueError) as exc:
        raise ServiceUnavailable(f"The recording couldn't be analysed: {exc}") from exc
    duration = source.duration_ms or track.duration_ms
    cuts = [0] + [ms for ms in found.boundaries_ms if duration is None or ms < duration]
    chapters = [parse.Chapter(start_ms=s, title=f"Part {n + 1}", uncertain=True) for n, s in enumerate(cuts)]
    checked = parse.normalize(chapters, duration, min_length_ms=cfg.min_segment_s * 1000)
    if len(checked.chapters) < 2:
        return {"warnings": ["No clear transitions were found; add boundaries by hand or paste a tracklist."],
                "errors": checked.errors, "found": 0}  # fmt: skip
    warnings = [
        "Boundaries found from changes in the sound are guesses; listen to each one before processing."
    ]
    if found.continuous:
        warnings.append("Few of these boundaries are at a pause: this sounds like a continuous mix. Its songs blend "
                        "into each other, so a cut will include parts of the neighbouring songs.")  # fmt: skip
    warnings += checked.warnings + set_chapters(db, imp, checked.chapters, origin="transitions")
    return {"warnings": warnings, "errors": checked.errors, "found": len(found.boundaries_ms)}


# --- tracklist providers (modules) ----------------------------------------------------------------------------


def tracklist_providers() -> list[Any]:
    """Enabled modules whose provider supplies tracklists (``tracklists`` capability, ``get_tracklist`` operation)."""
    from sonara.providers.catalog import registry
    from sonara.providers.catalog.base import Capability

    return [p for p in registry.module_providers() if Capability.TRACKLISTS in p.capabilities]


def from_provider(db: Session, imp: CompilationImport, provider_id: str) -> dict[str, Any]:
    """Chapters from a module that supplies tracklists for a link or a recording (an authorized tracklist source).
    The module gets the link (when there is one), the title, the length and the album artist."""
    from sonara.providers.catalog.base import ProviderError

    provider = next((p for p in tracklist_providers() if p.id == provider_id), None)
    if provider is None:
        raise NotFound("No enabled module supplies tracklists under that name.")
    source = db.get(CompilationSource, imp.source_id)
    assert source is not None
    try:
        raw = provider.get_tracklist(url=source.url, title=source.title, duration_ms=source.duration_ms,
                                     artist=imp.album_artist)  # fmt: skip
    except ProviderError as exc:
        status = 404 if exc.code == "not_found" else 422 if exc.code == "unsupported" else 424
        raise IntegrationError(f"{provider.name}: {exc}", code=f"integration_{exc.code}", status_code=status,
                               details={"provider": provider.id, "reason": exc.code}) from exc  # fmt: skip
    parsed = parse.parse_json({"chapters": raw})
    checked = parse.normalize(parsed.chapters, source.duration_ms)
    if not checked.chapters:
        raise ValidationFailed({"provider": checked.errors or [f"{provider.name} has no tracklist for this"]})
    warnings = parsed.warnings + checked.warnings + set_chapters(db, imp, checked.chapters, origin="provider")
    return {"warnings": warnings, "errors": checked.errors}


def update_details(db: Session, imp: CompilationImport, fields: dict[str, Any]) -> CompilationImport:
    if imp.status not in ("draft", "failed"):
        raise Conflict("This import has already been processed.")
    for key in ("name", "album", "album_artist"):
        if key in fields:
            value = (fields[key] or "").strip()
            if key == "name" and not value:
                raise ValidationFailed({"name": ["enter a name"]})
            setattr(imp, key, value[:500] or None if key != "name" else value[:300])
    if "same_artist" in fields:
        imp.same_artist = bool(fields["same_artist"])
    db.flush()
    return imp


# --- processing -----------------------------------------------------------------------------------------------


def start(db: Session, user: User, imp: CompilationImport, *, mode: str, root_id: uuid.UUID | None,
          original: str, create_playlist: bool, accurate: bool, skip_duplicates: bool,
          replace_in_playlists: list[uuid.UUID] | None = None) -> CompilationImport:  # fmt: skip
    """Start processing. ``replace_in_playlists`` (Phase 35): playlists holding the recording where the parts take
    its place once every chapter is made (only playlists ``user`` can change; see :mod:`.placement`)."""
    from sonara.services.compilations import downloads, placement

    require_enabled(db)
    if imp.status not in ("draft", "failed"):
        raise Conflict("This import is already processing or done.")
    source = refresh_source(db, imp)
    if source.status != "ready" or source.track_id is None:
        raise Conflict("The recording isn't in the library yet." if source.status == "downloading"
                       else f"The source can't be used: {source.error or source.status}.")  # fmt: skip
    rows = [c for c in chapters_of(db, imp) if not c.excluded]
    if not rows:
        raise ValidationFailed({"chapters": ["add at least one chapter that isn't excluded"]})
    if mode not in ("split", "virtual"):
        raise ValidationFailed({"mode": ["split or virtual"]})
    if original not in ("keep", "archive", "remove"):
        raise ValidationFailed({"original": ["keep, archive or remove"]})
    if mode == "virtual" and original != "keep":
        raise ValidationFailed({"original": ["virtual tracks play the original, so it is kept"]})
    if original == "remove" and downloaded_file(db, source) is None:
        raise ValidationFailed({"original": [
            "only a recording downloaded for this import can be removed" if source.kind != "url" else
            "this recording wasn't downloaded for this import (the library already had it), so it is kept"]})  # fmt: skip
    if mode == "split":
        if not user.has_permission("library.manage"):
            raise Forbidden("Splitting into files needs permission to manage the library.",
                            details={"missing": ["library.manage"]})  # fmt: skip
        if ffmpeg() is None:
            raise ServiceUnavailable(
                "Splitting needs FFmpeg, which is not installed. Virtual tracks don't need it."
            )
        root = _destination(db, root_id)
        root_id = root.id
    if original == "archive" and not user.has_permission("library.manage"):
        raise Forbidden("Archiving the original needs permission to manage the library.")
    materialize_of = (imp.options or {}).get("materialize_of")  # a split of a virtual import's parts
    replacing = (
        [] if materialize_of else placement.check(db, user, source.track_id, replace_in_playlists or [])
    )
    imp.mode, imp.status, imp.error, imp.started_at = mode, "processing", None, utcnow()
    download_job_id = (imp.options or {}).get("download_job_id")  # started from a download (Phase 35)
    imp.options = {"root_id": str(root_id) if root_id else None, "original": original, "create_playlist": create_playlist,
                   "accurate": accurate, "skip_duplicates": skip_duplicates,
                   "replace_in_playlists": [str(p) for p in replacing]}  # fmt: skip
    if materialize_of:
        imp.options = {**imp.options, "materialize_of": materialize_of, "create_playlist": False}
    if download_job_id:
        imp.options = {**imp.options, "download_job_id": download_job_id}
    db.execute(update(CompilationChapter).where(CompilationChapter.import_id == imp.id)
               .values(status="pending", error=None, track_id=None))  # fmt: skip
    db.flush()
    downloads.sync(db, imp, "processing")
    dispatch.enqueue_after_commit(db, "compilations.process", queue="default", import_id=str(imp.id))
    return imp


def _destination(db: Session, root_id: uuid.UUID | None) -> LibraryRoot:
    from sonara.services import acquisition

    root = (
        db.get(LibraryRoot, root_id)
        if root_id
        else acquisition.destination_root(db, acquisition.settings(db))
    )
    if root is None or not root.enabled:
        raise ValidationFailed({"root_id": ["choose a library"]})
    if root.read_only:
        raise ValidationFailed({"root_id": ["this library is read-only"]})
    return root


def cancel(db: Session, imp: CompilationImport) -> CompilationImport:
    from sonara.services.compilations import downloads

    # Locked: a run that is finishing holds the row, so a cancel never lands on an import that just completed.
    db.refresh(imp, attribute_names=["status"], with_for_update=True)
    if imp.status == "processing":
        imp.status, imp.finished_at, imp.error = "cancelled", utcnow(), "Cancelled."
        # a running worker says so again when it stops; one that was lost never would
        downloads.sync(db, imp, "cancelled", "The split was cancelled; it stays one track.")
    elif imp.status == "draft":
        imp.status = "cancelled"
        downloads.sync(db, imp, "cancelled", "The split was cancelled; it stays one track.")
    db.flush()
    return imp


def delete_import(
    db: Session,
    imp: CompilationImport,
    *,
    remove_virtual_tracks: bool = False,
    actor_id: uuid.UUID | None = None,
) -> None:
    """Delete the import record. Files and playlists it made stay; its virtual tracks (which own no file) are
    removed too when asked (Sonara Vault captures them first: ``tracks.purge``)."""
    if imp.status == "processing":
        raise Conflict("Cancel the import first.")
    if imp.status in ("draft", "failed"):
        from sonara.services.compilations import downloads

        downloads.sync(db, imp, "cancelled", "The split was deleted; it stays one track.")
    if remove_virtual_tracks:
        made = list(db.scalars(select(VirtualTrack.track_id).where(VirtualTrack.import_id == imp.id)))
        if made:
            from sonara.models import TrackArtist
            from sonara.services.library.catalog import prune_entities
            from sonara.services.vault import protection

            operation = protection.guard(db, "tracks.purge", actor_id=actor_id, origin=protection.current_origin(),
                                         entities=protection.track_entities(db, made, files=False),
                                         summary=f"Removing {len(made)} virtual tracks of a compilation")  # fmt: skip

            albums = [a for a in db.scalars(select(Track.album_id).where(Track.id.in_(made)).distinct()) if a]
            artists = list(
                db.scalars(select(TrackArtist.artist_id).where(TrackArtist.track_id.in_(made)).distinct())
            )
            from sonara.services.vault import recycle_purge

            recycle_purge.fill_snapshots(db, made)  # plays and playlist slots keep them by name (Phase 41)
            db.execute(delete(Track).where(Track.id.in_(made)))
            db.flush()
            # The album and artists made for the chapters go too once nothing else uses them.
            prune_entities(db, album_ids=albums, artist_ids=artists)
            protection.finish(db, operation.id, status="completed")
    source = db.get(CompilationSource, imp.source_id)
    db.delete(imp)
    db.flush()
    if (
        source is not None
        and db.scalar(select(CompilationImport.id).where(CompilationImport.source_id == source.id)) is None
    ):
        db.delete(source)
    db.flush()


def _lock(db: Session, import_id: uuid.UUID) -> bool:
    """Take the import's advisory lock for this transaction; False when another transaction holds it (a worker is
    making its tracks, or the scheduler is sending it again)."""
    key = zlib.crc32(import_id.bytes) & 0x7FFFFFFF
    return bool(db.scalar(select(func.pg_try_advisory_xact_lock(_LOCK_CLASS, key))))


def run(import_id: uuid.UUID) -> str:
    """Worker: process an import (split or virtual). Returns the final status.

    The worker holds the import's lock until it commits, so the scheduler (:func:`reconcile`) can tell a running
    import from one whose worker stopped. Whatever goes wrong ends as ``failed`` with the reason, never as an import
    left ``processing``: a playlist that can't take the parts, or a notification that can't be sent, is reported
    without undoing the tracks."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        if not _lock(db, import_id):
            return "skipped"  # another worker has it
        imp = db.get(CompilationImport, import_id)
        if imp is None or imp.status != "processing":
            return "skipped"
        try:
            outcome = _finish(db, imp)
            db.commit()
            return outcome
        except Exception as exc:
            logger.exception("compilation import failed", extra={"import_id": str(import_id)})
            db.rollback()
            return _failed(db, import_id, exc)


def _finish(db: Session, imp: CompilationImport) -> str:
    from sonara.services.compilations import downloads

    report = _split(db, imp) if imp.mode == "split" else _virtual(db, imp)
    db.flush()
    # Locked from here to the commit, so a cancel can't arrive after the parts went into playlists.
    db.refresh(imp, attribute_names=["status"], with_for_update=True)
    if imp.status == "cancelled":
        imp.report = {**report, "cancelled": True}
        downloads.sync(
            db, imp, "cancelled", "The split was cancelled; the playlist keeps the whole recording."
        )
        return "cancelled"
    report = {**report, **_place(db, imp, report)}
    imp.report, imp.status, imp.finished_at = report, "completed", utcnow()
    _notify(db, imp)
    downloads.sync(db, imp, "done")
    db.flush()
    return "completed"


def _failed(db: Session, import_id: uuid.UUID, exc: BaseException) -> str:
    """Record a failed run (after the rollback, holding the import's lock again until this commits)."""
    from sonara.services.compilations import downloads

    _lock(db, import_id)
    imp = db.get(CompilationImport, import_id)
    if imp is None or imp.status != "processing":
        return "skipped"  # cancelled or deleted meanwhile
    imp.status, imp.error, imp.finished_at = "failed", (str(exc) or type(exc).__name__)[:1000], utcnow()
    downloads.sync(
        db, imp, "failed", "Making the tracks failed; it stays one track until it's processed again."
    )
    return "failed"


def reconcile(db: Session) -> int:
    """Send again the imports left ``processing`` by a worker that stopped or a task that was lost (the scheduler,
    every tick). One that nothing changed for :data:`RESEND_AFTER` and that no worker holds is sent again, at most
    :data:`MAX_RESENDS` times; then it's marked failed so it can be processed again by hand. A copy of a task that
    was only waiting in the queue does nothing when it arrives (the lock and the status decide)."""
    from sonara.services.compilations import downloads

    stale = list(
        db.scalars(
            select(CompilationImport)
            .where(
                CompilationImport.status == "processing",
                CompilationImport.updated_at < utcnow() - RESEND_AFTER,
            )
            .order_by(CompilationImport.updated_at)
            .limit(20)
            .with_for_update(skip_locked=True)
        )
    )
    sent = 0
    for imp in stale:
        if not _lock(db, imp.id):
            continue  # a worker is making its tracks
        resends = int((imp.options or {}).get("resends") or 0)
        if resends >= MAX_RESENDS:
            imp.status, imp.finished_at = "failed", utcnow()
            imp.error = (
                "Making the tracks stopped without finishing several times. Process it again to retry."
            )
            downloads.sync(
                db, imp, "failed", "Making the tracks stopped; it stays one track until it's processed again."
            )
            continue
        imp.options = {**(imp.options or {}), "resends": resends + 1}  # also marks it changed now
        dispatch.enqueue_after_commit(db, "compilations.process", queue="default", import_id=str(imp.id))
        sent += 1
    return sent


def _place(db: Session, imp: CompilationImport, report: dict[str, Any]) -> dict[str, Any]:
    """The parts take the recording's place in the chosen playlists (Phase 35), only when every chapter that isn't
    excluded was made: otherwise the playlists keep the recording as they were."""
    from sonara.services.compilations import placement

    chosen = [uuid.UUID(p) for p in (imp.options or {}).get("replace_in_playlists") or []]
    if not chosen:
        return {}
    source = db.get(CompilationSource, imp.source_id)
    rows = [c for c in chapters_of(db, imp) if not c.excluded]
    parts = [c.track_id for c in rows if c.status in ("done", "duplicate") and c.track_id]
    user = db.get(User, imp.user_id)
    if (
        source is None
        or source.track_id is None
        or user is None
        or report.get("verified") is False
        or len(parts) != len(rows)
    ):
        names = {
            row.id: row.name
            for row in db.execute(select(Playlist.id, Playlist.name).where(Playlist.id.in_(chosen)))
        }
        return {"playlists": [{"playlist_id": str(p), "name": names.get(p), "replaced": False, "added": 0,
                               "reason": "Not every chapter was made, so the playlist keeps the whole recording."}
                              for p in chosen]}  # fmt: skip
    try:
        with db.begin_nested():
            return {"playlists": placement.replace(db, user, source.track_id, parts, chosen)}
    except Exception:
        logger.exception("placing the parts in playlists failed", extra={"import_id": str(imp.id)})
        names = {
            row.id: row.name
            for row in db.execute(select(Playlist.id, Playlist.name).where(Playlist.id.in_(chosen)))
        }
        return {"playlists": [{"playlist_id": str(p), "name": names.get(p), "replaced": False, "added": 0,
                               "reason": "It couldn't be changed, so it keeps the whole recording."}
                              for p in chosen]}  # fmt: skip


def _notify(db: Session, imp: CompilationImport) -> None:
    """Tell the person the tracks are made (a notification that can't be sent doesn't undo them)."""
    from sonara.services import notifications

    made = imp.report.get("created", 0)
    try:
        with db.begin_nested():
            notifications.notify(db, imp.user_id, "imports", f"“{imp.name}” is split into {made} tracks",
                                 f"{imp.report.get('duplicates', 0)} were already in your library." if imp.report.get("duplicates")
                                 else "", data={"kind": "compilation", "import_id": str(imp.id)})  # fmt: skip
    except Exception:
        logger.exception("the compilation notification failed", extra={"import_id": str(imp.id)})


def artist_of(imp: CompilationImport, chapter: CompilationChapter) -> tuple[str, bool]:
    """A chapter's artist and whether it is known: its own, the album artist when every song is theirs, or
    "Unknown Artist" (to be identified). An uploader or the recording's artist is never assumed."""
    if chapter.artist:
        return chapter.artist, True
    if imp.same_artist and imp.album_artist:
        return imp.album_artist, True
    return UNKNOWN_ARTIST, False


def album_artist_of(imp: CompilationImport, rows: list[CompilationChapter]) -> str:
    """One album artist for all the tracks (so they stay one album): the import's, the artist every chapter
    shares, or "Various Artists"."""
    if imp.album_artist:
        return imp.album_artist
    named = {artist_of(imp, c)[0] for c in rows if not c.excluded}
    return named.pop() if len(named) == 1 else VARIOUS_ARTISTS


def _people(imp: CompilationImport, chapter: CompilationChapter, album_artist: str) -> tuple[str, str, str]:
    artist, _known = artist_of(imp, chapter)
    album = chapter.album or imp.album or imp.name
    return artist, album, album_artist


def _playlist(db: Session, imp: CompilationImport, track_ids: list[uuid.UUID]) -> uuid.UUID | None:
    if not imp.options.get("create_playlist", True) or not track_ids:
        return None
    from sonara.services import playlists

    owner = db.get(User, imp.user_id)
    assert owner is not None
    playlist = playlists.create_playlist(db, owner, name=imp.name[:200], description="Made from a compilation.",
                                         folder_id=None, visibility="private")  # fmt: skip
    playlists.add_tracks(db, playlist, owner, track_ids=track_ids)
    return playlist.id


def _virtual(db: Session, imp: CompilationImport) -> dict[str, Any]:
    from sonara.services.library.catalog import (
        CatalogCache,
        get_or_create_album,
        get_or_create_artist,
        refresh_search_text,
        set_role_links,
    )
    from sonara.services.library.text import fold

    source = db.get(CompilationSource, imp.source_id)
    assert source is not None
    assert source.track_id is not None
    original = db.get(Track, source.track_id)
    assert original is not None
    cache = CatalogCache()
    made: list[uuid.UUID] = []
    rows = chapters_of(db, imp)
    album_artist = album_artist_of(imp, rows)
    unknown = 0
    for chapter in rows:
        if chapter.excluded:
            chapter.status = "skipped"
            continue
        artist, album, _ = _people(imp, chapter, album_artist)
        known = artist_of(imp, chapter)[1]
        unknown += 0 if known else 1
        artist_id = get_or_create_artist(db, artist, None, cache)
        album_id = get_or_create_album(
            db, album, get_or_create_artist(db, album_artist, None, cache), None, cache
        )
        sources = {"title": "compilation", "album": "compilation"} | (
            {"artists": "compilation"} if known else {}
        )
        track = Track(title=chapter.title, title_normalized=fold(chapter.title)[:500], album_id=album_id,
                      track_number=chapter.position, duration_ms=chapter.end_ms - chapter.start_ms,
                      release_year=original.release_year, available=original.available, field_sources=sources)  # fmt: skip
        db.add(track)
        db.flush()
        set_role_links(track, "primary", [artist_id])
        db.flush()
        refresh_search_text(db, track)
        db.add(VirtualTrack(track_id=track.id, source_track_id=original.id, start_ms=chapter.start_ms,
                            end_ms=chapter.end_ms, import_id=imp.id))  # fmt: skip
        chapter.track_id, chapter.status = track.id, "done"
        made.append(track.id)
    db.flush()
    imp.playlist_id = _playlist(db, imp, made)
    # Recognition listens to files; virtual parts have none, so unknown songs are identified once they're files.
    return {"mode": "virtual", "created": len(made), "duplicates": 0, "failed": 0,
            "excluded": sum(1 for c in rows if c.excluded), "playlist_id": str(imp.playlist_id) if imp.playlist_id else None,
            "original": "kept", "unidentified": unknown, "recognition_queued": 0}  # fmt: skip


def _codec_plan(audio: AudioFile, accurate: bool) -> tuple[list[str], str]:
    """(FFmpeg output options, extension) for one chapter."""
    codec = (audio.codec or "").lower()
    if codec in LOSSLESS or audio.lossless:
        return ["-c:a", "flac"], ".flac"  # decoded and re-encoded losslessly: exact boundaries, no loss
    extension = EXTENSIONS.get(codec)
    if extension is None:
        return ["-c:a", "libopus", "-b:a", "192k"], ".opus"
    if not accurate:
        return ["-c:a", "copy"], extension
    encoders = {"mp3": ["-c:a", "libmp3lame", "-q:a", "0"], "aac": ["-c:a", "aac", "-b:a", "256k"],
                "opus": ["-c:a", "libopus", "-b:a", "192k"], "vorbis": ["-c:a", "libvorbis", "-q:a", "7"]}  # fmt: skip
    return encoders.get(codec, ["-c:a", "copy"]), extension


def extract(source: Path, target: Path, start_ms: int, end_ms: int, options: list[str]) -> None:
    binary = ffmpeg()
    if binary is None:
        raise ServiceUnavailable("FFmpeg is not installed.")
    command = [binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start_ms / 1000:.3f}",
               "-to", f"{end_ms / 1000:.3f}", "-i", str(source), "-map", "0:a:0", "-map_metadata", "-1",
               "-vn", *options, str(target)]  # fmt: skip
    result = subprocess.run(command, capture_output=True, timeout=1800, check=False, creationflags=_flags())  # noqa: S603
    if result.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-500:] or "FFmpeg failed")


def _tag(
    path: Path, *, title: str, artist: str, album: str, album_artist: str, number: int, total: int
) -> None:
    from sonara.services.library.tags import write_tags

    write_tags(path, {"title": title, "artist": artist, "album": album, "albumartist": album_artist,
                      "tracknumber": f"{number}/{total}"})  # fmt: skip


def _split(db: Session, imp: CompilationImport) -> dict[str, Any]:
    from sonara.core.paths import safe_join
    from sonara.services.inbox import fileops
    from sonara.services.inbox.service import find_duplicate
    from sonara.services.library import organize
    from sonara.services.library.ingest import ingest_file

    source = db.get(CompilationSource, imp.source_id)
    assert source is not None
    assert source.track_id is not None
    original = db.get(Track, source.track_id)
    assert original is not None
    assert original.primary_audio_file is not None
    staged = contextlib.ExitStack()
    src_path = staged.enter_context(_source(db, original))
    root = _destination(db, uuid.UUID(imp.options["root_id"]) if imp.options.get("root_id") else None)
    if not imp.options.get("root_id"):  # Phase 31: storage routing may send the parts to another library
        context = storage_routing.context_for(db, original.primary_audio_file)
        routed = storage_routing.choose_root(db, context, default=root)
        root = routed if routed.enabled and not routed.read_only else root
    options, extension = _codec_plan(original.primary_audio_file, bool(imp.options.get("accurate")))
    template = root.organization_template or "{album_artist}/{album}/{track} - {title}.{ext}"
    work = Path(get_settings().data_dir) / "compilations" / "work" / str(imp.id)
    work.mkdir(parents=True, exist_ok=True)
    rows = chapters_of(db, imp)
    total = sum(1 for c in rows if not c.excluded)
    album_artist = album_artist_of(imp, rows)
    made: list[uuid.UUID] = []
    playlist_ids: list[uuid.UUID] = []
    counts = {"created": 0, "duplicates": 0, "failed": 0}
    unknown: list[uuid.UUID] = []
    # chapter -> a check that the file made for it is still there (before the original goes)
    files: dict[uuid.UUID, Callable[[], bool]] = {}
    cancelled = False
    try:
        for chapter in rows:
            db.flush()
            db.refresh(imp, attribute_names=["status"])
            if imp.status == "cancelled":
                cancelled = True
                break
            if chapter.excluded:
                chapter.status = "skipped"
                continue
            artist, album, _ = _people(imp, chapter, album_artist)
            known = artist_of(imp, chapter)[1]
            temp = work / f"{chapter.position:03d}{extension}"
            try:
                extract(src_path, temp, chapter.start_ms, chapter.end_ms, options)
                _tag(temp, title=chapter.title, artist=artist, album=album, album_artist=album_artist,
                     number=chapter.position, total=total)  # fmt: skip
                digest = fileops.checksum(temp)
                raw, duration = _fingerprint(temp)
                duplicate = find_duplicate(db, digest, raw, duration, temp.stat().st_size)
                if duplicate is not None and imp.options.get("skip_duplicates", True):
                    chapter.track_id, chapter.status = duplicate[0], "duplicate"
                    counts["duplicates"] += 1
                    playlist_ids.append(duplicate[0])
                    temp.unlink(missing_ok=True)
                    continue
                values = organize.template_values(artist=artist, album_artist=album_artist, album=album,
                                                  title=chapter.title, year=original.release_year,
                                                  track=chapter.position, source="compilation")  # fmt: skip
                if storage_media.is_remote_root(root):  # Phase 31: a verified upload into the remote library
                    stored = storage_media.store_new(db, root, organize.render(template, values, extension), temp,
                                                     move=False, sha256=digest)  # fmt: skip
                    relative = stored.relative_path
                    audio = ingest_file(db, root, relative, temp, fallback=(chapter.title, artist, album),
                                        stored=stored)  # fmt: skip
                    if raw is not None:
                        from sonara.services.recognition import store

                        store.remember(db, audio, temp, duration, raw)
                    temp.unlink(missing_ok=True)
                    files[chapter.id] = lambda r=relative: storage_media.object_info(db, root, r) is not None  # type: ignore[misc]
                else:
                    relative = organize.unique_path(
                        Path(root.path), organize.render(template, values, extension)
                    )
                    target = safe_join(Path(root.path), relative)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fileops.transfer(
                        temp, target, "move", expected=digest
                    )  # verified when it crosses filesystems
                    audio = ingest_file(db, root, relative, target, fallback=(chapter.title, artist, album))
                    if raw is not None:
                        from sonara.services.recognition import store

                        store.remember(db, audio, target, duration, raw)
                    files[chapter.id] = target.is_file
                storage_routing.after_import(db, audio)
                chapter.track_id, chapter.status = audio.track_id, "done"
                counts["created"] += 1
                if audio.track_id is not None:
                    made.append(audio.track_id)
                    playlist_ids.append(audio.track_id)
                    if not known:
                        unknown.append(audio.track_id)
            except Exception as exc:
                chapter.status, chapter.error = "failed", str(exc)[:500]
                counts["failed"] += 1
                temp.unlink(missing_ok=True)
            db.flush()
    finally:
        shutil.rmtree(work, ignore_errors=True)
        staged.close()
    queued = 0
    if made:
        from sonara.services.metadata.enrichment import request_refresh
        from sonara.services.recognition.service import queue_tracks

        request_refresh(db, made)
        if unknown:
            queued = queue_tracks(db, unknown)  # songs without a confident artist: identify them
    materialize_of = imp.options.get("materialize_of")
    retired = 0
    if materialize_of:
        # parts of a virtual import turned into files: fold each virtual track into its file (its playlist follows)
        retired, imp.playlist_id = _retire_virtual(db, imp, uuid.UUID(materialize_of))
    else:
        imp.playlist_id = _playlist(db, imp, playlist_ids)
    # The original is only archived or removed once every chapter was made and its file is still there.
    unmade = [c for c in rows if not c.excluded and c.status not in ("done", "duplicate")]
    lost = [c for c in rows if c.status == "done" and not (c.id in files and _still_there(files[c.id]))]
    requested = imp.options.get("original", "keep")
    if requested == "keep":
        action = "kept"
    elif cancelled:
        action = "kept, because the import was cancelled"
    elif unmade or lost:
        action = f"kept, because {len(unmade) + len(lost)} of {total} chapters weren't made"
    else:
        action = _original(db, imp, source, original)
    return {"mode": "split", **counts, "excluded": sum(1 for c in rows if c.excluded),
            "playlist_id": str(imp.playlist_id) if imp.playlist_id else None, "original": action,
            "original_requested": requested, "verified": not (cancelled or unmade or lost), "root": root.name,
            "unidentified": len(unknown), "recognition_queued": queued, "retired_virtual": retired}  # fmt: skip


def _still_there(check: Callable[[], bool]) -> bool:
    from sonara.services.storage.base import StorageError

    try:
        return check()
    except StorageError:
        return False  # can't confirm it: the original stays


def _retire_virtual(
    db: Session, imp: CompilationImport, virtual_import_id: uuid.UUID
) -> tuple[int, uuid.UUID | None]:
    """After a virtual import's parts became files (``imp``), fold each virtual track whose chapter was made into
    the new track: playlist entries, likes, ratings and history move, and the virtual track goes. Parts that
    weren't made stay virtual. Returns how many were folded and the playlist that now holds the files."""
    from sonara.models import TrackArtist
    from sonara.services.library.catalog import prune_entities
    from sonara.services.library.duplicates import merge_track_into

    virtual = db.get(CompilationImport, virtual_import_id)
    if virtual is None:
        return 0, None
    made = {
        c.position: c.track_id
        for c in chapters_of(db, imp)
        if c.status in ("done", "duplicate") and c.track_id
    }
    pairs: list[tuple[CompilationChapter, uuid.UUID, uuid.UUID]] = []
    for chapter in chapters_of(db, virtual):
        target = made.get(chapter.position)
        if (
            chapter.track_id
            and target
            and chapter.track_id != target
            and db.get(VirtualTrack, chapter.track_id)
        ):
            pairs.append((chapter, chapter.track_id, target))
    old_ids = [old for _, old, _ in pairs]
    albums = (
        [a for a in db.scalars(select(Track.album_id).where(Track.id.in_(old_ids)).distinct()) if a]
        if old_ids
        else []
    )
    artists = list(db.scalars(select(TrackArtist.artist_id).where(TrackArtist.track_id.in_(old_ids)).distinct())) if old_ids else []  # fmt: skip
    for chapter, old, target in pairs:
        _drop_doubles(db, old, target)
        merge_track_into(db, old, target)
        chapter.track_id = target
    db.flush()
    if old_ids:
        prune_entities(db, album_ids=albums, artist_ids=artists)
    virtual.report = {
        **(virtual.report or {}),
        "materialized_into": str(imp.id),
        "retired_virtual": len(pairs),
    }
    db.flush()
    return len(pairs), virtual.playlist_id


def _drop_doubles(db: Session, old: uuid.UUID, target: uuid.UUID) -> None:
    """A playlist that already holds the file (a part found as a duplicate) keeps it once: the virtual part's entries
    there go instead of moving to the file, so nothing is listed twice (Phase 35)."""
    from sonara.models import PlaylistEntry
    from sonara.services import playlists

    holding = select(PlaylistEntry.playlist_id).where(PlaylistEntry.track_id == target)
    doubled = list(db.scalars(select(PlaylistEntry.playlist_id).distinct()
                              .where(PlaylistEntry.track_id == old, PlaylistEntry.playlist_id.in_(holding))))  # fmt: skip
    if not doubled:
        return
    db.execute(
        delete(PlaylistEntry).where(PlaylistEntry.track_id == old, PlaylistEntry.playlist_id.in_(doubled))
    )
    for playlist in db.scalars(select(Playlist).where(Playlist.id.in_(doubled))):
        playlists._touch(db, playlist)


def _fingerprint(path: Path) -> tuple[Any, float]:
    from sonara.services.analysis import fingerprint as fp

    if fp.fpcalc_binary() is None:
        return None, 0.0
    try:
        duration, raw = fp.fingerprint_file(path)
        return raw, duration
    except Exception:
        return None, 0.0


def _original(db: Session, imp: CompilationImport, source: CompilationSource, original: Track) -> str:
    """Archive or remove the original once every chapter is made and verified (the caller checks that).

    Only the exact file this import's own download created is ever removed; a recording the library already had
    (even one a link points to) is kept whatever the options say. Archiving moves the file, never deletes it."""
    action = imp.options.get("original", "keep")
    if action == "keep":
        return "kept"
    from sonara.core.paths import safe_join
    from sonara.services.library.catalog import refresh_availability

    if db.scalar(select(VirtualTrack.track_id).where(VirtualTrack.source_track_id == original.id).limit(1)):
        return "kept, because virtual tracks of another import play it"
    if action == "remove":
        audio = downloaded_file(db, source)
        if audio is None:
            return "kept, because it wasn't downloaded for this import"
    else:
        audio = original.primary_audio_file
    if audio is None or audio.library_root.read_only:
        return "kept (read-only library)"
    operation = None
    if action == "remove":  # Sonara Vault keeps the file's bytes first (compilations.remove_original)
        from sonara.core.errors import ProtectionBlocked
        from sonara.services.vault import protection

        try:
            operation = protection.guard(db, "compilations.remove_original", actor_id=imp.user_id,
                                         origin=protection.current_origin(),
                                         media=[protection.audio_media(db, audio)],
                                         summary="Removing a compilation's original after its chapters were made")  # fmt: skip
        except ProtectionBlocked as exc:
            return f"kept, because Sonara Vault couldn't protect it first ({exc.message})"
    if storage_media.is_remote_root(audio.library_root):
        outcome = _original_remote(db, imp, audio, action)
        if outcome is None:
            return "kept"
        audio.status, audio.missing_since = "missing", utcnow()
        db.flush()
        refresh_availability(db, [original.id])
        if operation is not None:
            protection.finish(db, operation.id, status="completed")
        return outcome
    path = safe_join(Path(audio.library_root.path), audio.relative_path)
    if action == "archive":
        archive = Path(get_settings().data_dir) / "compilations" / "archive"
        archive.mkdir(parents=True, exist_ok=True)
        target = archive / f"{imp.id}{path.suffix}"
        shutil.move(str(path), target)
        outcome = f"archived to {target.name}"
        # Sonara Storage: archived files go to the "archived" location when a routing rule places them there
        from sonara.services.storage.jobs import archive as storage_archive

        remote = storage_archive.offload(db, target, key_parts=["compilations", target.name])
        if remote is not None:
            outcome = f"archived to {remote[1]} on “{remote[0].name}”"
    elif action == "remove":
        path.unlink(missing_ok=True)
        outcome = "removed"
    else:
        return "kept"
    audio.status, audio.missing_since = "missing", utcnow()
    db.flush()
    refresh_availability(db, [original.id])
    if operation is not None:
        from sonara.services.vault import protection

        protection.finish(db, operation.id, status="completed")
    return outcome


def _original_remote(db: Session, imp: CompilationImport, audio: AudioFile, action: str) -> str | None:
    """Archive or remove an original in a remote library. Archiving copies it where storage routing sends archived
    files (``choose_location(content_type="archived")``; none means the compilations archive folder), verified,
    before the object leaves the library; removing deletes the object (an explicit option)."""
    from sonara.services.storage import objects

    suffix = PurePosixPath(audio.relative_path).suffix
    if action == "archive":
        context = storage_routing.context_for(db, audio)
        context.content_type = "archived"
        location = storage_routing.choose_location(db, context, default=None)
        if location is None:
            archive = Path(get_settings().data_dir) / "compilations" / "archive"
            target = archive / f"{imp.id}{suffix}"
            _info, digest = storage_media.fetch_to(db, audio, target)
            if audio.content_hash is not None and digest != audio.content_hash:
                target.unlink(missing_ok=True)
                return None
            outcome = f"archived to {target.name}"
        else:
            key = f"compilations/{imp.id}{suffix}"
            objects.copy(db, storage_media.root_location(db, audio.library_root), audio.relative_path, location, key,
                         sha256=audio.content_hash, if_none_match=True)  # fmt: skip
            outcome = f"archived to {location.name}"
        storage_media.delete_primary(db, audio, reason="compilation_archive")
        return outcome
    if action == "remove":
        storage_media.delete_primary(db, audio, reason="compilation_remove")
        return "removed"
    return None


# --- virtual track playback ------------------------------------------------------------------------------------


def segment(db: Session, track: Track) -> VirtualTrack | None:
    return db.get(VirtualTrack, track.id)


def segment_codec(audio: AudioFile) -> str:
    """The codec :func:`segment_file` cuts a part of this file to: FLAC for lossless originals, Opus for codecs that
    can't be cut as they are, otherwise the original's own (copied, not encoded again)."""
    options, _ = _codec_plan(audio, accurate=False)
    encoder = options[1]
    return {"libopus": "opus", "copy": (audio.codec or "").lower()}.get(encoder, encoder)


def segment_file(db: Session, virtual: VirtualTrack) -> tuple[Path, str]:
    """The span of the original as a file (cut once with FFmpeg and cached), with its media type."""
    from sonara.services.library import streaming, transcode

    original = db.get(Track, virtual.source_track_id)
    if original is None:
        raise NotFound("The recording this part comes from is gone.")
    options, extension = _codec_plan(streaming.source_file(db, original), accurate=False)
    if options[1] == "flac":
        options, extension = ["-c:a", "flac"], ".flac"
    cache = transcode.cache_dir() / "segments"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{virtual.track_id}-{virtual.start_ms}-{virtual.end_ms}{extension}"
    if not path.is_file():
        if ffmpeg() is None:
            raise ServiceUnavailable("Playing part of a recording as its own stream needs FFmpeg. Players can play the "
                                     "original from the segment's start instead.")  # fmt: skip
        # FFmpeg picks the container from the extension, so it stays last ("x.partial.mp3", not "x.mp3.partial").
        temp = path.with_name(f"{path.stem}.partial{path.suffix}")
        # A remote original is read from the cache or a staged copy (Phase 31).
        with streaming.local_target(db, original, purpose="segment") as target:
            extract(target.path, temp, virtual.start_ms, virtual.end_ms, options)
        temp.replace(path)
    media = {".flac": "audio/flac", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".opus": "audio/ogg",
             ".ogg": "audio/ogg", ".wav": "audio/wav"}.get(extension, "application/octet-stream")  # fmt: skip
    return path, media


def materialize(
    db: Session, user: User, imp: CompilationImport, *, root_id: uuid.UUID | None
) -> CompilationImport:
    """Turn the virtual tracks of an import into files: a new split import of the parts that are still virtual.
    When it finishes, each part made into a file replaces its virtual track (see :func:`_retire_virtual`), so the
    library never lists a song twice and the import's playlist plays the files."""
    require_enabled(db)
    if imp.mode != "virtual" or imp.status != "completed":
        raise Conflict("Only completed virtual imports can be turned into files.")
    busy = db.scalar(select(CompilationImport.id).where(
        CompilationImport.options["materialize_of"].astext == str(imp.id),
        CompilationImport.status.in_(("draft", "processing"))).limit(1))  # fmt: skip
    if busy is not None:
        raise Conflict("Its parts are already being turned into files.")
    chapters = chapters_of(db, imp)
    still_virtual = {
        c.id for c in chapters if not c.excluded and c.track_id and db.get(VirtualTrack, c.track_id)
    }
    if not still_virtual:
        raise Conflict("Every part of this import is already a file.")
    copy = CompilationImport(source_id=imp.source_id, user_id=user.id, name=imp.name, album=imp.album,
                             album_artist=imp.album_artist, same_artist=imp.same_artist,
                             chapter_origin=imp.chapter_origin, options={"materialize_of": str(imp.id)})  # fmt: skip
    db.add(copy)
    db.flush()
    for chapter in chapters:
        db.add(CompilationChapter(import_id=copy.id, position=chapter.position, start_ms=chapter.start_ms,
                                  end_ms=chapter.end_ms, title=chapter.title, artist=chapter.artist, album=chapter.album,
                                  excluded=chapter.id not in still_virtual, uncertain=chapter.uncertain))  # fmt: skip
    db.flush()
    return start(db, user, copy, mode="split", root_id=root_id, original="keep", create_playlist=False, accurate=False,
                 skip_duplicates=True)  # fmt: skip
