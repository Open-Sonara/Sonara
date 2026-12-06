"""Personal and server exports (builder MP; decisions §14, spec §54.43): ``migration_exports`` rows run as async jobs
with expiring downloads (playlists M3U8/XSPF/JSON/CSV, favorites, ratings, follows, history with provenance,
statistics, collections, profiles, tags, lyrics only when user-entered or LRCLIB); no credentials, no restricted
third-party content. ``GET /me/export`` stays the synchronous personal JSON.

**How an export runs.** :func:`create_export` checks the categories against the scope and the format, writes the row
(``queued``) and an ``export_bundle`` job (``engine.create_kind_job``, approved by the person asking, one job per
export). The job's runner (``bundles.run_export_job``) writes the file under ``<data>/migration/exports/<export id>/``
streaming (one category at a time, records in pages; a ZIP when there are several files, written member by member,
never in memory), then the row turns ``ready`` with its size and sha256 and expires after :data:`RETENTION`
(``migrate.cleanup`` deletes the file: :func:`expire_due`).

**Scopes.** ``personal``: the person's own data (and library data anyone can see: lyrics people entered, confirmed
recording relationships). ``server`` (``migration.manage``): library-wide data (catalog metadata with paths relative to
their library folder, tags, lyrics, relationships, music videos, system quality profiles). Everyone's personal data
leaves only through a server bundle, where the administrator picks the accounts.

**Playlists as files.** M3U8 never drops an entry silently (MD41): a recording with a file gets ``#EXTINF`` and its
location (``paths``: ``relative`` to its library folder, the default; ``mapped`` under a prefix you give;
``absolute`` only for administrators), anything else becomes a ``# Missing:`` comment line. XSPF names recordings by
identifiers (``urn:isrc:``, MusicBrainz recording URLs) and carries a location only for recordings with a file.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import uuid
import zipfile
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import IO, Any
from urllib.parse import quote
from xml.sax.saxutils import escape

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.paths import safe_join
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    MigrationExport,
    MigrationJob,
    Playlist,
    PlaylistEntry,
    SmartPlaylist,
    Track,
    User,
)
from sonara.models.migrate import JOB_ACTIVE
from sonara.services import audit
from sonara.services.migrate import instance, journal
from sonara.services.migrate.base import safe_message
from sonara.services.migrate.sonara_data import Reader

FORMATS = ("json", "csv", "m3u8", "xspf", "bundle")
FOLDER = "migration/exports"
RETENTION = timedelta(days=7)
MAX_ACTIVE = 3  # exports a person may have queued or running at once
CHECK_EVERY = 2000  # records between two "should this export go on?" checks
EXPORT_FORMAT = "sonara-export"
EXPORT_FORMAT_VERSION = 1
PATH_MODES = ("relative", "mapped", "absolute")
OPTIONS_MAX = 16 * 1024

# what each scope may export (bundles: ``bundles.SCOPE_CATEGORIES``)
SCOPE_CATEGORIES: dict[str, tuple[str, ...]] = {
    "personal": ("playlists", "smart_playlists", "favorites", "ratings", "follows", "history", "play_counts",
                 "collections", "monitoring", "quality_profiles", "tags", "lyrics", "relationships", "preferences"),
    "server": ("library", "tags", "lyrics", "relationships", "music_videos", "quality_profiles"),
}  # fmt: skip
# what each file format can hold
FORMAT_CATEGORIES: dict[str, tuple[str, ...]] = {
    "m3u8": ("playlists", "smart_playlists"),
    "xspf": ("playlists", "smart_playlists"),
    "csv": ("playlists", "smart_playlists", "favorites", "ratings", "follows", "history", "play_counts", "tags",
            "library", "relationships"),
    "json": tuple(dict.fromkeys(SCOPE_CATEGORIES["personal"] + SCOPE_CATEGORIES["server"])),
}  # fmt: skip
ORDER = ("library", "tags", "playlists", "smart_playlists", "favorites", "ratings", "follows", "play_counts", "history",
         "collections", "monitoring", "quality_profiles", "automation", "lyrics", "relationships", "music_videos",
         "preferences", "settings", "media")  # fmt: skip
_FORMULA = ("=", "+", "-", "@", "\t", "\r")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_LINE_BREAKS = re.compile("[\r\n\u2028\u2029]+")


# --- rows -------------------------------------------------------------------------------------------------------


def exports_dir() -> Path:
    return get_settings().data_dir / "migration" / "exports"


def _sorted(categories: Iterable[str]) -> list[str]:
    wanted = list(dict.fromkeys(categories))
    return sorted(wanted, key=lambda c: ORDER.index(c) if c in ORDER else len(ORDER))


def _clean_options(
    db: Session, user: User, scope: str, fmt: str, raw: dict[str, Any] | None
) -> dict[str, Any]:
    raw = dict(raw or {})
    if len(json.dumps(raw, default=str)) > OPTIONS_MAX:
        raise ValidationFailed({"options": ["at most 16 KB"]})
    out: dict[str, Any] = {}
    paths = raw.get("paths") or "relative"
    if paths not in PATH_MODES:
        raise ValidationFailed({"options.paths": [f"one of {', '.join(PATH_MODES)}"]})
    if paths == "absolute" and not user.has_permission("migration.manage"):
        raise ValidationFailed({"options.paths": ["only administrators export absolute paths"]})
    if fmt in ("m3u8", "xspf", "csv", "json"):
        out["paths"] = paths
    if paths == "mapped":
        prefix = str(raw.get("path_prefix") or "").strip()
        if not prefix or len(prefix) > 500 or "\x00" in prefix or _LINE_BREAKS.search(prefix):
            raise ValidationFailed(
                {"options.path_prefix": ["the folder your other app finds this library in"]}
            )
        out["path_prefix"] = prefix
    if fmt == "bundle":
        from sonara.services.migrate import bundles

        out.update(bundles.clean_options(db, user, scope, raw))
    return out


def create_export(db: Session, user: User, *, scope: str, format: str, categories: list[str],
                  options: dict[str, Any] | None = None) -> MigrationExport:  # fmt: skip
    """Queue an export of the person's own data (``personal``) or, with ``migration.manage``, server data."""
    fmt = format
    if fmt not in FORMATS:
        raise ValidationFailed({"format": [f"one of {', '.join(FORMATS)}"]})
    if scope not in SCOPE_CATEGORIES:
        raise ValidationFailed({"scope": ["personal or server"]})
    if scope == "server" and not user.has_permission("migration.manage"):
        raise Forbidden("Only an administrator can export server data.")
    wanted = _sorted(categories)
    if not wanted:
        raise ValidationFailed({"categories": ["choose at least one kind of data"]})
    if fmt == "bundle":
        from sonara.services.migrate import bundles

        allowed: tuple[str, ...] = bundles.SCOPE_CATEGORIES[scope]
    else:
        allowed = tuple(c for c in SCOPE_CATEGORIES[scope] if c in FORMAT_CATEGORIES[fmt])
    unknown = [c for c in wanted if c not in allowed]
    if unknown:
        raise ValidationFailed({"categories": [f"{', '.join(unknown)} can't be exported as {fmt} with {scope} scope "
                                               f"(possible: {', '.join(allowed)})"]})  # fmt: skip
    active = db.scalar(select(MigrationExport.id).where(
        MigrationExport.owner_id == user.id, MigrationExport.state.in_(("queued", "running")))
        .offset(MAX_ACTIVE - 1).limit(1))  # fmt: skip
    if active is not None:
        raise Conflict(f"You already have {MAX_ACTIVE} exports in progress. Wait for one to finish.",
                       details={"reason": "too_many_exports"})  # fmt: skip
    cleaned = _clean_options(db, user, scope, fmt, options)
    export = MigrationExport(owner_id=user.id, scope=scope, format=fmt, categories=wanted, options=cleaned,
                             state="queued", counts={})  # fmt: skip
    db.add(export)
    db.flush()
    from sonara.services.migrate import engine

    job = engine.create_kind_job(db, kind="export_bundle", owner=user, params={"export_id": str(export.id)},
                                 key=f"migration:export:{export.id}")  # fmt: skip
    export.job_id = job.id
    audit.record(db, "migration.export_requested", actor=user, target_type="migration_export", target_id=export.id,
                 details={"scope": scope, "format": fmt, "categories": wanted})  # fmt: skip
    db.flush()
    return export


def list_exports(
    db: Session, user: User, *, everyone: bool = False, limit: int = 50
) -> list[MigrationExport]:
    """The person's exports, newest first (``everyone`` with ``migration.manage``)."""
    query = select(MigrationExport).where(MigrationExport.state != "deleted")
    if not (everyone and user.has_permission("migration.manage")):
        query = query.where(MigrationExport.owner_id == user.id)
    return list(db.scalars(query.order_by(MigrationExport.created_at.desc(), MigrationExport.id.desc())
                           .limit(max(1, min(limit, 200)))))  # fmt: skip


def get_for(db: Session, user: User, export_id: uuid.UUID) -> MigrationExport:
    """An export the person may see (their own; any with ``migration.manage``), else 404."""
    export = db.get(MigrationExport, export_id)
    if (
        export is None
        or export.state == "deleted"
        or (export.owner_id != user.id and not user.has_permission("migration.manage"))
    ):
        raise NotFound("Export not found.")
    return export


def out(export: MigrationExport) -> dict[str, Any]:
    """An export as the API shows it (no stored path, no path prefix)."""
    options = {k: v for k, v in (export.options or {}).items() if k != "path_prefix"}
    now = utcnow()
    return {"id": export.id, "owner_id": export.owner_id, "job_id": export.job_id, "scope": export.scope,
            "format": export.format, "categories": list(export.categories or []), "options": options,
            "state": export.state, "filename": export.filename, "size_bytes": export.size_bytes,
            "sha256": export.sha256, "counts": dict(export.counts or {}), "error": export.error,
            "created_at": export.created_at, "finished_at": export.finished_at, "expires_at": export.expires_at,
            "downloadable": export.state == "ready" and export.expires_at is not None and export.expires_at > now}  # fmt: skip


def _remove_files(export: MigrationExport) -> None:
    folder = exports_dir() / str(export.id)
    if folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)


def delete(db: Session, user: User, export: MigrationExport) -> None:
    """Delete an export's file now (the row stays, ``deleted``); an export still running is cancelled first."""
    if export.owner_id != user.id and not user.has_permission("migration.manage"):
        raise NotFound("Export not found.")
    if export.job_id is not None:
        job = db.get(MigrationJob, export.job_id)
        if job is not None and job.state in JOB_ACTIVE:
            from sonara.services.migrate import engine

            engine.cancel(db, job, user)
    _remove_files(export)
    export.state, export.stored_path = "deleted", None
    audit.record(db, "migration.export_deleted", actor=user, target_type="migration_export", target_id=export.id,
                 details={"format": export.format})  # fmt: skip
    db.flush()


def download_path(db: Session, user: User, export: MigrationExport) -> Path:
    """The ready export's file (404 when expired; 409 while it's being written). A personal export holds its owner's
    full history and playlists, so only its owner downloads it (administrators may list and delete it, 403); a server
    export: its owner or ``migration.manage``."""
    if export.owner_id != user.id:
        if not user.has_permission("migration.manage"):
            raise NotFound("Export not found.")
        if export.scope == "personal":
            raise Forbidden("Only the person who made a personal export can download it.")
    if export.state in ("queued", "running"):
        raise Conflict("This export isn't ready yet.", details={"reason": "not_ready", "state": export.state})
    if (
        export.state != "ready"
        or not export.stored_path
        or (export.expires_at is not None and export.expires_at <= utcnow())
    ):
        raise NotFound("This export expired or was deleted. Export again.")
    path = safe_join(get_settings().data_dir, export.stored_path)
    if not path.is_file():
        raise NotFound("This export's file is gone. Export again.")
    return path


def expire_due(db: Session) -> int:
    """Delete expired export files (``migrate.cleanup``); failed exports' leftovers go too."""
    now = utcnow()
    count = 0
    due = list(db.scalars(select(MigrationExport).where(
        ((MigrationExport.state == "ready") & (MigrationExport.expires_at <= now))
        | ((MigrationExport.state == "failed") & (MigrationExport.stored_path.isnot(None)))).limit(500)))  # fmt: skip
    for export in due:
        _remove_files(export)
        if export.state == "ready":
            export.state = "expired"
        export.stored_path = None
        count += 1
    db.flush()
    return count


# --- writing ----------------------------------------------------------------------------------------------------


class Stopped(Exception):
    """The job was paused or cancelled while writing (the partial file is removed; a resumed export starts over)."""


class Writing:
    """A file being written for an export: ``<data>/migration/exports/<id>/<name>.part`` until :meth:`finish`."""

    def __init__(self, export: MigrationExport, filename: str) -> None:
        self.export, self.filename = export, filename
        self.folder = exports_dir() / str(export.id)
        if self.folder.is_dir():
            shutil.rmtree(self.folder, ignore_errors=True)  # a resumed export starts over
        self.folder.mkdir(parents=True, exist_ok=True)
        self.part = self.folder / (filename + ".part")

    def finish(self, db: Session, counts: dict[str, int]) -> None:
        final = self.folder / self.filename
        os.replace(self.part, final)
        digest = hashlib.sha256()
        with final.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        export = self.export
        now = utcnow()
        export.stored_path = f"{FOLDER}/{export.id}/{self.filename}"
        export.filename, export.size_bytes, export.sha256 = (
            self.filename,
            final.stat().st_size,
            digest.hexdigest(),
        )
        export.counts, export.state, export.error = counts, "ready", None
        export.finished_at, export.expires_at = now, now + RETENTION
        db.flush()

    def abandon(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


class Checker:
    """Calls ``check`` every :data:`CHECK_EVERY` records; raises :class:`Stopped` when it says stop."""

    def __init__(self, check: Callable[[], bool]) -> None:
        self.check, self.count = check, 0

    def tick(self, n: int = 1) -> None:
        self.count += n
        if self.count >= CHECK_EVERY:
            self.count = 0
            if not self.check():
                raise Stopped


def line(value: Any) -> str:
    """A record (dataclass or dict) as one line of JSON."""
    data = asdict(value) if hasattr(value, "__dataclass_fields__") else value
    return json.dumps(journal.jsonable(data), ensure_ascii=False, separators=(",", ":"))


def _one_line(value: Any) -> str:
    return _CONTROL.sub("", _LINE_BREAKS.sub(" ", str(value))).strip() if value is not None else ""


def cell(value: Any) -> str:
    """A CSV cell that a spreadsheet won't run as a formula."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        value = ", ".join(str(v) for v in value)
    if hasattr(value, "isoformat"):
        value = value.isoformat()
    text = _CONTROL.sub("", str(value))
    return "'" + text if text.startswith(_FORMULA) else text


def _xml(value: Any) -> str:
    return escape(_CONTROL.sub("", str(value)))


@contextmanager
def _text_member(target: zipfile.ZipFile | None, name: str, folder: Path) -> Iterator[IO[str]]:
    """A text stream for one output file: a ZIP member (written as it goes) or a plain file."""
    if target is not None:
        with (
            target.open(name, "w", force_zip64=True) as raw,
            io.TextIOWrapper(raw, encoding="utf-8", newline="") as text,
        ):
            yield text
    else:
        with (folder / name).open("w", encoding="utf-8", newline="") as text:
            yield text


# --- playlists as files -----------------------------------------------------------------------------------------


def _playlists(db: Session, owner_id: uuid.UUID, categories: list[str]) -> list[Playlist]:
    query = select(Playlist).where(Playlist.owner_id == owner_id)
    smart = select(SmartPlaylist.playlist_id).where(SmartPlaylist.generator.isnot(None))
    if "playlists" in categories and "smart_playlists" not in categories:
        query = query.where(Playlist.kind != "smart")
    elif "smart_playlists" in categories and "playlists" not in categories:
        query = query.where(Playlist.kind == "smart")
    query = query.where(Playlist.id.notin_(smart))
    return list(db.scalars(query.order_by(Playlist.position, Playlist.id)))


def _entries(
    db: Session, playlist_id: uuid.UUID
) -> Iterator[tuple[PlaylistEntry, Track | None, AudioFile | None]]:
    """A playlist's slots in order with their recording and its file (one page of 1,000 at a time)."""
    after: str | None = None
    while True:
        query = select(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist_id)
        if after is not None:
            query = query.where(PlaylistEntry.position > after)
        page = list(db.scalars(query.order_by(PlaylistEntry.position).limit(1000)))
        for entry in page:
            track = entry.track
            yield entry, track, track.primary_audio_file if track is not None else None
        if len(page) < 1000:
            return
        after = page[-1].position


def _location(audio: AudioFile | None, options: dict[str, Any]) -> str | None:
    if audio is None or audio.status != "present":
        return None
    relative = audio.relative_path.replace("\\", "/")
    mode = options.get("paths") or "relative"
    if mode == "mapped":
        prefix = str(options.get("path_prefix") or "")
        windows = "\\" in prefix or (len(prefix) > 1 and prefix[1] == ":")
        sep = "\\" if windows else "/"
        return prefix.rstrip("\\/") + sep + (relative.replace("/", "\\") if windows else relative)
    if mode == "absolute":
        root = audio.library_root.path if audio.library_root is not None else ""
        if root.startswith("storage://"):
            return f"{root}/{relative}"
        return str(PurePosixPath(root.replace("\\", "/")) / relative)
    return relative


def _label(track: Track | None, entry: PlaylistEntry) -> tuple[str, str]:
    if track is not None:
        return ", ".join(a.name for a in track.display_artists), track.title
    return entry.artist_snapshot or "", entry.title_snapshot or "Unknown recording"


def write_m3u8(db: Session, playlist: Playlist, out_text: IO[str], options: dict[str, Any], checker: Checker
               ) -> dict[str, int]:  # fmt: skip
    """One playlist as M3U8: ``#EXTINF`` and a location per recording with a file, a ``# Missing:`` comment for
    anything else (never dropped, MD41)."""
    out_text.write("#EXTM3U\n")
    out_text.write(f"#PLAYLIST:{_one_line(playlist.name)}\n")
    written = missing = 0
    for entry, track, audio in _entries(db, playlist.id):
        checker.tick()
        artist, title = _label(track, entry)
        location = _location(audio, options)
        duration = track.duration_ms if track is not None else None
        out_text.write(m3u8_entry(artist, title, duration, location, in_library=track is not None))
        if location is None:
            missing += 1
        else:
            written += 1
    return {"entries": written, "missing": missing}


def m3u8_entry(
    artist: str, title: str, duration_ms: int | None, location: str | None, *, in_library: bool
) -> str:
    """One M3U8 entry: ``#EXTINF`` and its location, or a ``# Missing:`` comment line when there's no file to point
    at (never dropped, MD41). Shared with the single-playlist download (``playlists.export_playlist``)."""
    label = _one_line(f"{artist} - {title}" if artist else title)
    if location is None:
        reason = "not in this library" if not in_library else "no audio file"
        return f"# Missing: {label} ({reason})\n"
    seconds = round(duration_ms / 1000) if duration_ms else -1
    return f"#EXTINF:{seconds},{label}\n{_one_line(location)}\n"


def _uri(location: str, options: dict[str, Any]) -> str:
    mode = options.get("paths") or "relative"
    if location.startswith("storage://"):
        return location
    if mode == "relative":
        return quote(location, safe="/")
    posix = location.replace("\\", "/")
    if len(posix) > 1 and posix[1] == ":":
        posix = "/" + posix
    return "file://" + quote(posix, safe="/:")


def write_xspf(db: Session, playlist: Playlist, out_text: IO[str], options: dict[str, Any], checker: Checker
               ) -> dict[str, int]:  # fmt: skip
    """One playlist as XSPF with identifiers (ISRC, MusicBrainz recording) so another app can find recordings
    without paths; a location only for recordings with a file."""
    out_text.write(
        '<?xml version="1.0" encoding="UTF-8"?>\n<playlist version="1" xmlns="http://xspf.org/ns/0/">\n'
    )
    out_text.write(f"  <title>{_xml(playlist.name)}</title>\n")
    if playlist.description:
        out_text.write(f"  <annotation>{_xml(playlist.description)}</annotation>\n")
    out_text.write("  <trackList>\n")
    written = missing = 0
    for entry, track, audio in _entries(db, playlist.id):
        checker.tick()
        artist, title = _label(track, entry)
        out_text.write("    <track>\n")
        location = _location(audio, options)
        if location is not None:
            out_text.write(f"      <location>{_xml(_uri(location, options))}</location>\n")
            written += 1
        else:
            missing += 1
        if track is not None and track.isrc:
            out_text.write(f"      <identifier>urn:isrc:{_xml(track.isrc)}</identifier>\n")
        if track is not None and track.musicbrainz_recording_id:
            out_text.write("      <identifier>https://musicbrainz.org/recording/"
                           f"{track.musicbrainz_recording_id}</identifier>\n")  # fmt: skip
        out_text.write(f"      <title>{_xml(title)}</title>\n")
        if artist:
            out_text.write(f"      <creator>{_xml(artist)}</creator>\n")
        if track is not None and track.album is not None:
            out_text.write(f"      <album>{_xml(track.album.title)}</album>\n")
        if track is not None and track.track_number:
            out_text.write(f"      <trackNum>{int(track.track_number)}</trackNum>\n")
        if track is not None and track.duration_ms:
            out_text.write(f"      <duration>{int(track.duration_ms)}</duration>\n")
        out_text.write("    </track>\n")
    out_text.write("  </trackList>\n</playlist>\n")
    return {"entries": written, "missing": missing}


def _file_stem(name: str, used: set[str]) -> str:
    stem = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in name).strip()[:80] or "playlist"
    candidate, n = stem, 2
    while candidate.lower() in used:
        candidate, n = f"{stem} ({n})", n + 1
    used.add(candidate.lower())
    return candidate


# --- records as CSV and JSON ------------------------------------------------------------------------------------

CSV_COLUMNS: dict[str, tuple[str, ...]] = {
    "playlists": ("playlist", "position", "title", "artists", "album", "duration_ms", "isrc",
                  "musicbrainz_recording_id", "added_at", "in_library"),
    "favorites": ("kind", "title", "artists", "album", "name", "isrc", "musicbrainz_id", "favorited_at"),
    "ratings": ("title", "artists", "album", "isrc", "musicbrainz_recording_id", "stars", "rated_at"),
    "follows": ("name", "musicbrainz_artist_id", "provider_ids", "followed_at"),
    "history": ("started_at", "ended_at", "played_ms", "duration_ms", "counted", "completed", "skipped", "title",
                "artists", "album", "isrc", "musicbrainz_recording_id", "origin", "imported_from", "imported_with",
                "time_precision", "duration_source", "device"),
    "play_counts": ("kind", "title", "artists", "album", "isrc", "musicbrainz_recording_id", "play_count",
                    "skip_count", "complete_count", "total_listened_ms", "first_played_at", "last_played_at", "as_of"),
    "tags": ("tag", "title", "artists", "album", "isrc", "musicbrainz_recording_id"),
    "library": ("title", "artists", "album", "album_artist", "disc", "track", "duration_ms", "year", "isrc",
                "musicbrainz_recording_id", "musicbrainz_release_id", "provider_ids", "genres", "checksum",
                "size_bytes", "relative_path"),
    "relationships": ("kind", "title", "artists", "related_title", "related_artists", "origin"),
}  # fmt: skip
CSV_COLUMNS["smart_playlists"] = CSV_COLUMNS["playlists"]


def _track_cells(track: Any) -> dict[str, Any]:
    return {"title": track.title, "artists": ", ".join(track.artists), "album": track.album, "isrc": track.isrc,
            "musicbrainz_recording_id": track.musicbrainz_recording_id} if track is not None else {}  # fmt: skip


def csv_rows(reader: Reader, category: str, user: User, scope: str) -> Iterator[dict[str, Any]]:
    """The rows of one category's CSV file."""
    if category in ("playlists", "smart_playlists"):
        source = reader.playlists(user.id) if category == "playlists" else reader.smart_playlists(user.id)
        for playlist in source:
            for item in playlist.items:
                in_library = not item.track.source_id.split(":", 1)[-1].startswith("entry:")
                yield {"playlist": playlist.name, "position": item.position + 1, **_track_cells(item.track),
                       "duration_ms": item.track.duration_ms, "added_at": item.added_at, "in_library": in_library}  # fmt: skip
    elif category == "favorites":
        for fav in reader.favorites(user.id):
            yield {"kind": fav.kind, **_track_cells(fav.track), "name": fav.name,
                   "musicbrainz_id": fav.musicbrainz_id, "favorited_at": fav.created_at}  # fmt: skip
    elif category == "ratings":
        for rating in reader.ratings(user.id):
            yield {**_track_cells(rating.track), "stars": int(rating.value), "rated_at": rating.created_at}
    elif category == "follows":
        for follow in reader.follows(user.id):
            yield {"name": follow.name, "musicbrainz_artist_id": follow.musicbrainz_artist_id,
                   "provider_ids": [f"{k}:{v}" for k, v in follow.provider_ids.items()],
                   "followed_at": follow.followed_at}  # fmt: skip
    elif category == "history":
        yield from reader.history_rows(user.id)
    elif category == "play_counts":
        yield from reader.statistics(user.id)
        for agg in reader.aggregates(user.id):
            yield {"kind": "imported", **_track_cells(agg.track), "play_count": agg.play_count,
                   "skip_count": agg.skip_count, "total_listened_ms": agg.listened_ms,
                   "first_played_at": agg.first_played_at, "last_played_at": agg.last_played_at, "as_of": agg.as_of}  # fmt: skip
    elif category == "tags":
        for tag in reader.tags(user.id if scope == "personal" else None):
            for track in tag.tracks:
                yield {"tag": tag.name, **_track_cells(track)}
    elif category == "library":
        for track in reader.catalog():
            yield {**_track_cells(track), "album_artist": track.album_artist, "disc": track.disc_number,
                   "track": track.track_number, "duration_ms": track.duration_ms, "year": track.year,
                   "musicbrainz_release_id": track.musicbrainz_release_id,
                   "provider_ids": [f"{k}:{v}" for k, v in track.provider_ids.items()], "genres": track.genres,
                   "checksum": track.checksum, "size_bytes": track.size_bytes, "relative_path": track.path}  # fmt: skip
    elif category == "relationships":
        for relation in reader.relationships():
            related = relation.related
            yield {"kind": relation.kind, "title": relation.track.title, "artists": ", ".join(relation.track.artists),
                   "related_title": related.title if related else None,
                   "related_artists": ", ".join(related.artists) if related else None, "origin": relation.origin}  # fmt: skip


def json_records(reader: Reader, category: str, user: User, scope: str) -> Iterator[Any]:
    """The records of one category in a JSON export."""
    personal = scope == "personal"
    if category == "playlists":
        yield from reader.playlists(user.id)
    elif category == "smart_playlists":
        yield from reader.smart_playlists(user.id)
    elif category == "favorites":
        yield from reader.favorites(user.id)
    elif category == "ratings":
        yield from reader.ratings(user.id)
    elif category == "follows":
        yield from reader.follows(user.id)
    elif category == "history":
        yield from reader.history_rows(user.id)
    elif category == "play_counts":
        yield from reader.statistics(user.id)
        for agg in reader.aggregates(user.id):
            yield {"kind": "imported", **asdict(agg)}
    elif category == "collections":
        for record in reader.collections(user):
            yield record.options.get("portable")
    elif category == "monitoring":
        yield from reader.monitoring(user.id)
    elif category == "quality_profiles":
        for profile in reader.quality_profiles(user.id if personal else None):
            yield profile.raw.get("portable")
    elif category == "tags":
        yield from reader.tags(user.id if personal else None)
    elif category == "library":
        yield from reader.catalog()
    elif category == "lyrics":
        yield from reader.lyrics()
    elif category == "relationships":
        yield from reader.relationships()
    elif category == "music_videos":
        yield from reader.music_videos()
    elif category == "preferences":
        yield from reader.preferences(user.id)


def _date() -> str:
    return utcnow().strftime("%Y-%m-%d")


def write_export(
    db: Session, job: MigrationJob, export: MigrationExport, check: Callable[[], bool]
) -> dict[str, int]:
    """Write a JSON, CSV, M3U8 or XSPF export (bundles: ``bundles.write_bundle``). Raises :class:`Stopped`."""
    user = db.get(User, export.owner_id)
    if user is None:
        raise NotFound("The person who asked for this export is gone.")
    options = dict(export.options or {})
    categories = list(export.categories or [])
    scope = export.scope
    reader = Reader(db, instance=instance.instance_id(db), with_paths=scope == "server")
    checker = Checker(check)
    counts: dict[str, int] = {}
    fmt = export.format
    if fmt in ("m3u8", "xspf"):
        playlists = _playlists(db, user.id, categories)
        single = len(playlists) == 1
        filename = (f"{_file_stem(playlists[0].name, set())}.{fmt}" if single
                    else f"sonara-playlists-{_date()}.zip")  # fmt: skip
        writing = Writing(export, filename)
        try:
            used: set[str] = set()
            with (zipfile.ZipFile(writing.part, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True)
                  if not single else _nothing()) as archive:  # fmt: skip
                for playlist in playlists:
                    name = f"{_file_stem(playlist.name, used)}.{fmt}"
                    target = archive if not single else None
                    with _text_member(
                        target, name if target is not None else writing.part.name, writing.folder
                    ) as text:
                        writer = write_m3u8 if fmt == "m3u8" else write_xspf
                        result = writer(db, playlist, text, options, checker)
                    counts["playlists"] = counts.get("playlists", 0) + 1
                    counts["entries"] = counts.get("entries", 0) + result["entries"]
                    counts["missing"] = counts.get("missing", 0) + result["missing"]
                if not playlists and archive is not None:
                    with archive.open("README.txt", "w") as raw:
                        raw.write(b"No playlists to export.\n")
            writing.finish(db, counts)
        except BaseException:
            writing.abandon()
            raise
        return counts
    if fmt == "csv":
        single = len(categories) == 1
        filename = (
            f"sonara-{categories[0].replace('_', '-')}-{_date()}.csv"
            if single
            else f"sonara-export-{_date()}.zip"
        )
        writing = Writing(export, filename)
        try:
            with (zipfile.ZipFile(writing.part, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True)
                  if not single else _nothing()) as archive:  # fmt: skip
                for category in categories:
                    columns = CSV_COLUMNS[category]
                    target = archive if not single else None
                    name = f"{category.replace('_', '-')}.csv" if target is not None else writing.part.name
                    with _text_member(target, name, writing.folder) as text:
                        out_csv = csv.writer(text)
                        out_csv.writerow(columns)
                        n = 0
                        for row in csv_rows(reader, category, user, scope):
                            out_csv.writerow([cell(row.get(c)) for c in columns])
                            n += 1
                            checker.tick()
                    counts[category] = n
            writing.finish(db, counts)
        except BaseException:
            writing.abandon()
            raise
        return counts
    filename = f"sonara-export-{_date()}.json"
    writing = Writing(export, filename)
    try:
        with writing.part.open("w", encoding="utf-8") as text:
            header = {"format": EXPORT_FORMAT, "format_version": EXPORT_FORMAT_VERSION,
                      "sonara_version": _version(), "instance_id": reader.instance,
                      "exported_at": utcnow().isoformat(), "scope": scope}  # fmt: skip
            text.write(json.dumps(header, ensure_ascii=False)[:-1] + ',"categories":{')
            for index, category in enumerate(categories):
                text.write(("," if index else "") + json.dumps(category) + ":[")
                n = 0
                for record in json_records(reader, category, user, scope):
                    if record is None:
                        continue
                    text.write(("," if n else "") + line(record))
                    n += 1
                    checker.tick()
                text.write("]")
                counts[category] = n
            text.write("}}\n")
        writing.finish(db, counts)
    except BaseException:
        writing.abandon()
        raise
    return counts


def _version() -> str:
    from sonara import __version__

    return __version__


@contextmanager
def _nothing() -> Iterator[None]:
    yield None


def fail(db: Session, export: MigrationExport, message: str) -> None:
    export.state, export.error, export.finished_at = "failed", safe_message(message, 300), utcnow()
    db.flush()


__all__ = [
    "FORMATS",
    "FORMAT_CATEGORIES",
    "RETENTION",
    "SCOPE_CATEGORIES",
    "Checker",
    "Stopped",
    "Writing",
    "cell",
    "create_export",
    "delete",
    "download_path",
    "expire_due",
    "fail",
    "get_for",
    "line",
    "list_exports",
    "out",
    "write_export",
    "write_m3u8",
    "write_xspf",
]
