"""Split a download into tracks (Phase 35): "it's a whole album or mix" on a download.

The person asks for it with the download (``POST /downloads`` ``split``); the job remembers it in
``download_jobs.split``. While the job runs, what the source says about its chapters (the video's chapters, its
description, the artist it names) is kept with it. Once the track is in the library (``completed``, or ``skipped``
because the library already had it) the worker task ``compilations.after_download`` starts a compilation import from
that track, with the same detection as "Split into tracks…": the video's chapters, chapters in the file, a CUE sheet
next to it, or timestamps in the description.

* Chapters the source gave (video or file chapters, a CUE sheet) with titles, covering the recording: the import is
  processed right away with the default way to make tracks from Settings → Compilations (virtual tracks when the
  person can't split into files or FFmpeg is missing), keeping the original.
* Anything else (description timestamps, which may be starts or lengths; chapters without titles; gaps; nothing
  found): nothing is cut. The import waits for review and the person is notified ("Review the tracks to split").

With a target playlist, the parts take the recording's place there by default (``replace_in_playlist``; see
:mod:`.placement`), and no extra "made from a compilation" playlist is made. Only people who may use the compilation
importer (``imports.create``, the importer turned on) get any of this; for anyone else it stays a plain download and
the job says why. The download itself follows the acquisition permissions and limits as always.

A recording that was split before (a completed import of the same track) isn't split again: its parts are used, so
the library never lists the same songs twice.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, SonaraError, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    CompilationImport,
    CompilationSource,
    DownloadJob,
    Track,
    User,
    VirtualTrack,
)
from sonara.services.compilations import chapters as parse
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

TASK = "compilations.after_download"
STATES = ("waiting", "processing", "review", "done", "failed", "cancelled", "skipped")
# What the source said, kept on the job until the import is made.
_SOURCE_KEYS = ("chapters", "description", "artist")
MAX_DESCRIPTION = 10_000
COVERAGE = 0.9  # chapters covering less of the recording than this aren't trusted on their own
END_SLACK_MS = 3_000  # a video's last chapter may end a little after the downloaded audio does
REQUEUE_AFTER = timedelta(minutes=2)
_NUMBERED = re.compile(r"^\s*(?:chapter|track|part|kapitel|chapitre|cap[ií]tulo|parte|titel)?\s*#?\d+\s*$",
                       re.IGNORECASE)  # fmt: skip


# --- the request ----------------------------------------------------------------------------------------------


def problem(db: Session, user: User | None) -> str | None:
    """Why ``user``'s download can't be split into tracks (None: it can)."""
    from sonara.services import demo
    from sonara.services.compilations import service

    if user is None:
        return "Only downloads someone asked for are split."
    if demo.is_guest(user):
        return "Splitting into tracks isn't available in the demo."
    if not user.has_permission("imports.create"):
        return "You don't have permission to import compilations, so it stays one track."
    if not service.config(db).enabled:
        return "Compilation imports are turned off in the server settings, so it stays one track."
    return None


def request_options(
    db: Session,
    user: User | None,
    *,
    media: str,
    playlist_id: uuid.UUID | None,
    replace_in_playlist: bool,
    same_artist: bool,
) -> dict[str, Any]:
    """``download_jobs.split`` for a new request: waiting for the download, or skipped (it stays a plain download)
    with the reason."""
    if media != "audio":
        raise ValidationFailed({"split": ["only audio downloads can be split into tracks"]})
    options = {"replace_in_playlist": bool(replace_in_playlist and playlist_id), "same_artist": bool(same_artist),
               "import_id": None, "message": None}  # fmt: skip
    reason = problem(db, user)
    if reason is not None:
        return {**options, "state": "skipped", "message": reason}
    return {**options, "state": "waiting"}


def remember_source(split: dict[str, Any], media: Any) -> dict[str, Any]:
    """Keep what the source says about its chapters (``media`` is the provider's MediaInfo) until the import is made."""
    chapters = [c for c in (getattr(media, "chapters", None) or []) if isinstance(c, dict)]
    return {
        **split,
        "chapters": chapters[:500],
        "description": (getattr(media, "description", None) or "")[:MAX_DESCRIPTION] or None,
        "artist": (getattr(media, "artist", None) or "").strip()[:500] or None,
    }


def after_link(db: Session, job: DownloadJob) -> None:
    """The download's track is in the library: start the split once this transaction commits."""
    if job.split and job.split.get("state") == "waiting":
        dispatch.enqueue_after_commit(db, TASK, queue="default", job_id=str(job.id))


def public(split: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the API shows of ``download_jobs.split``."""
    if not split:
        return None
    return {"state": split.get("state", "waiting"), "replace_in_playlist": bool(split.get("replace_in_playlist")),
            "same_artist": bool(split.get("same_artist")), "import_id": split.get("import_id"),
            "message": split.get("message")}  # fmt: skip


def _set(job: DownloadJob, **changes: Any) -> None:
    merged = {**(job.split or {}), **changes}
    if merged.get("state") != "waiting":
        for key in _SOURCE_KEYS:  # the import's source has them now
            merged.pop(key, None)
    job.split = merged


def sync(db: Session, imp: CompilationImport, state: str, message: str | None = None) -> None:
    """Keep the download's split state with its import (processing, done, failed, cancelled)."""
    raw = (imp.options or {}).get("download_job_id")
    if not raw:
        return
    try:
        job = db.get(DownloadJob, uuid.UUID(str(raw)))
    except ValueError:
        return
    if job is not None and job.split:
        _set(job, state=state, import_id=str(imp.id), message=message)


# --- after the download -----------------------------------------------------------------------------------------


def run(job_id: uuid.UUID) -> str:
    """Worker (``compilations.after_download``): start the split of a finished download. Returns the split state."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        job = db.get(DownloadJob, job_id, with_for_update=True)
        if job is None or not job.split or job.split.get("state") != "waiting":
            return "skipped"
        if job.state not in ("completed", "skipped"):
            return "waiting"  # not in the library yet; finishing the download sends this again
        if job.result_track_id is None:
            _set(job, state="failed", message="The downloaded track isn't in the library any more.")
            return "failed"
        user = db.get(User, job.requested_by_id) if job.requested_by_id else None
        reason = problem(db, user)
        if reason is not None or user is None:
            _set(job, state="skipped", message=reason)
            return "skipped"
        try:
            with db.begin_nested():
                return _start(db, user, job)
        except Exception as exc:  # the download is done either way: say why it wasn't split
            logger.exception("splitting a download failed", extra={"job_id": str(job_id)})
            detail = exc.message if isinstance(exc, SonaraError) else "Its chapters couldn't be read."
            message = f"It wasn't split, so it stays one track. {detail}"
            _set(job, state="failed", message=message)
            from sonara.services import notifications

            notifications.notify(db, user.id, "imports", f"“{job.title or 'A download'}” wasn't split", message,
                                 data={"kind": "download", "download_id": str(job.id)})  # fmt: skip
            return "failed"


def _start(db: Session, user: User, job: DownloadJob) -> str:
    from sonara.services import notifications
    from sonara.services.compilations import placement, service

    track = db.get(Track, job.result_track_id)
    if track is None:
        raise NotFound("The downloaded track isn't in the library any more.")
    if db.get(VirtualTrack, track.id) is not None:
        _set(job, state="skipped", message="It's already a part of a split recording.")
        return "skipped"
    targets = _targets(db, user, job, track.id)
    earlier = _earlier(db, track.id)
    if earlier is not None:  # split before: use its parts rather than making the same songs again
        imp, parts = earlier
        placed = placement.replace(db, user, track.id, parts, targets) if targets else []
        visible = imp.user_id == user.id or user.has_permission("library.manage")
        message = "It was split into tracks before; those tracks are used"
        message += " and took its place in the playlist." if any(p["replaced"] for p in placed) else "."
        _set(job, state="done", import_id=str(imp.id) if visible else None, message=message)
        return "done"
    imp, doubt = _create(db, user, job, track)
    if doubt is None:
        try:
            with db.begin_nested():
                service.start(db, user, imp, mode=_mode(db, user), root_id=None, original="keep",
                              create_playlist=not targets, accurate=False, skip_duplicates=True,
                              replace_in_playlists=targets)  # fmt: skip
        except SonaraError as exc:
            doubt = f"It couldn't be processed on its own ({exc.message})."
        else:
            return "processing"  # service.start set the download's split state
    imp.options = {"download_job_id": str(job.id), "replace_in_playlists": [str(p) for p in targets],
                   "create_playlist": not targets, "review": doubt}  # fmt: skip
    _set(job, state="review", import_id=str(imp.id), message=doubt)
    notifications.notify(
        db, user.id, "imports", "Review the tracks to split",
        f"“{imp.name}” is downloaded, but nothing was cut yet. {doubt} Check the chapters, then make the tracks.",
        data={"kind": "compilation", "import_id": str(imp.id)},
    )  # fmt: skip
    return "review"


def _mode(db: Session, user: User) -> str:
    """Settings → Compilations' default way to make tracks, when this person can use it (as the process dialog)."""
    from sonara.services.compilations import service

    mode = str(service.config(db).default_mode)
    if mode == "split" and (not user.has_permission("library.manage") or service.ffmpeg() is None):
        return "virtual"
    return mode


def _targets(db: Session, user: User, job: DownloadJob, track_id: uuid.UUID) -> list[uuid.UUID]:
    """The download's playlist, when the parts are to take the recording's place and the person can do that there."""
    from sonara.services.compilations import placement

    if not (job.split or {}).get("replace_in_playlist") or job.target_playlist_id is None:
        return []
    allowed = {p.id for p in placement.source_playlists(db, user, track_id) if p.replaceable}
    return [job.target_playlist_id] if job.target_playlist_id in allowed else []


def _earlier(db: Session, track_id: uuid.UUID) -> tuple[CompilationImport, list[uuid.UUID]] | None:
    """A completed import of this recording whose every chapter was made, with its parts in order."""
    from sonara.services.compilations import service

    imports = db.scalars(
        select(CompilationImport)
        .join(CompilationSource, CompilationSource.id == CompilationImport.source_id)
        .where(
            CompilationSource.track_id == track_id,
            CompilationImport.status == "completed",
            ~CompilationImport.options.has_key("materialize_of"),
        )
        .order_by(CompilationImport.finished_at.desc().nulls_last())
    )
    for imp in imports:
        rows = [c for c in service.chapters_of(db, imp) if not c.excluded]
        parts = [c.track_id for c in rows if c.status in ("done", "duplicate") and c.track_id]
        if rows and len(parts) == len(rows) and all(db.get(Track, t) is not None for t in parts):
            return imp, parts
    return None


def _create(db: Session, user: User, job: DownloadJob, track: Track) -> tuple[CompilationImport, str | None]:
    """The import of the downloaded track and its chapters; the second value says why it needs review (None: the
    chapters can be used as they are)."""
    from sonara.services.compilations import service

    split = job.split or {}
    own = job.state == "completed"  # "skipped": the library had it already, so the file isn't this download's
    downloaded = None
    if own and job.result_path:
        downloaded = db.scalar(select(AudioFile.id).where(AudioFile.track_id == track.id,
                                                          AudioFile.relative_path == job.result_path).limit(1))  # fmt: skip
    video = [c for c in (split.get("chapters") or []) if isinstance(c, dict)]
    found: list[dict[str, Any]] = video
    cue = None
    if not video:  # chapters in the file itself, or a CUE sheet next to it
        with service._source(db, track) as path:
            found, cue = service.embedded_chapters(path), service._cue_for(db, track, path)
    source = CompilationSource(kind="url", url=job.source_url, provider=job.provider, download_job_id=job.id,
                               track_id=track.id, title=(job.title or track.title)[:500], duration_ms=track.duration_ms,
                               description=split.get("description") or track.source_description, chapters=found,
                               cue_sheet=cue, status="ready", own_download=downloaded is not None,
                               downloaded_file_id=downloaded, created_by_id=user.id)  # fmt: skip
    db.add(source)
    db.flush()
    imp = service._new_import(db, user, source, None)
    imp.options = {"download_job_id": str(job.id)}
    named = split.get("artist") or _artist(track)
    imp.album_artist = named[:500] if named else None
    imp.same_artist = bool(split.get("same_artist")) and imp.album_artist is not None
    db.flush()
    return imp, _detect(db, imp, source)


def _artist(track: Track) -> str | None:
    """The downloaded track's artist, unless nobody named one (the acquisition never takes an uploader for it)."""
    from sonara.services.library.catalog import UNKNOWN_ARTIST

    name = track.primary_artists[0].name if track.primary_artists else None
    return name if name and name != UNKNOWN_ARTIST else None


def _detect(db: Session, imp: CompilationImport, source: CompilationSource) -> str | None:
    """Set the best chapters found with the source (as "Split into tracks…" and links do) and say why they need
    review, or None when they were given by the source and can be used as they are."""
    from sonara.services.compilations import service

    duration = source.duration_ms
    readers: list[tuple[str, Any]] = []
    if source.chapters:
        readers.append(("chapters", lambda: parse.parse_json({"chapters": source.chapters})))
    if source.cue_sheet:
        readers.append(("cue", lambda: parse.parse_cue(source.cue_sheet or "")))
    if source.description:
        readers.append(
            ("description", lambda: parse.parse_tracklist(source.description or "", duration_ms=duration))
        )
    for origin, read in readers:
        parsed: parse.Parsed = read()
        for chapter in parsed.chapters:
            if (
                duration
                and chapter.end_ms is not None
                and duration < chapter.end_ms <= duration + END_SLACK_MS
            ):
                chapter.end_ms = duration
        checked = parse.normalize(parsed.chapters, duration)
        if len(checked.chapters) < 2:
            continue
        service.set_chapters(db, imp, checked.chapters, origin=origin)
        return _doubt(origin, parsed, checked, duration)
    return ("No chapters were found in the video, the file or its description. Paste a tracklist or find the "
            "boundaries in the editor.")  # fmt: skip


def _doubt(origin: str, parsed: parse.Parsed, checked: parse.Checked, duration: int | None) -> str | None:
    """Why chapters can't be used without a look (None: they can). Only chapters the source itself gave, with real
    titles, in order, covering the recording, are trusted: never cut on a guess."""
    if origin == "description":
        return (
            "Its chapters come from timestamps in the description, which may be start times or track lengths."
        )
    if parsed.times == "lengths" or any(c.get("uncertain") for c in checked.chapters):
        return "Some boundaries were worked out, not given."
    problems = parsed.warnings + checked.warnings + checked.errors
    if problems:
        return problems[0]
    if all(_NUMBERED.match(str(c.get("title") or "")) for c in checked.chapters):
        return "Its chapters have numbers, not titles."
    covered = sum(c["end_ms"] - c["start_ms"] for c in checked.chapters)
    if duration and covered < duration * COVERAGE:
        return f"Its chapters cover only {round(100 * covered / duration)}% of the recording."
    return None


# --- reconciliation ----------------------------------------------------------------------------------------------


def reconcile(db: Session) -> int:
    """Send again the splits of finished downloads whose task was lost (a worker stopped)."""
    stale = list(
        db.scalars(
            select(DownloadJob.id)
            .where(
                text("(download_jobs.split ->> 'state') = 'waiting'"),
                DownloadJob.state.in_(("completed", "skipped")),
                DownloadJob.finished_at < utcnow() - REQUEUE_AFTER,
            )
            .limit(50)
        )
    )
    for job_id in stale:
        dispatch.enqueue_after_commit(db, TASK, queue="default", job_id=str(job_id))
    return len(stale)
