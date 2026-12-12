"""Restoring media files from a recovery point's objects (restore builder; decisions §11, spec 55.26, 55.29).

A file comes back to its original library path, or into a mapped library (``target.library_root_id``): downloaded
and decrypted into a temporary name beside it, checked against the SHA-256 the point recorded, then given its final
name without replacing anything (an occupied path with other bytes gets a numbered name, like Quality's restores).
Read-only and disabled libraries are never written. Libraries on remote storage locations get the file through
Storage (``objects.put_file`` with ``if_none_match``, as ``restores`` background transfers). Files the point doesn't
hold are listed (``not_in_point``), never acquired: the library's reconciliation (Library, Missing files) handles
those.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.paths import safe_join
from sonara.models import AudioFile, LibraryRoot, VaultObject, VaultRecoveryPoint
from sonara.services.vault import restore_points

logger = logging.getLogger("sonara.vault.restore")

# the website's Missing recordings page: files a restore can't bring back are reconciled through existing services
RECONCILE_LINK = "/collections/missing"

__all__ = ["Sources", "available", "find_entry", "restore_file"]


class Sources:
    """Points opened on destinations, reused across the files of one restore (a chain's files live on its members)."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._open: dict[tuple[str, str], restore_points.PointSource] = {}

    def get(self, point_id: str, destination_id: str) -> restore_points.PointSource:
        key = (point_id, destination_id)
        if key not in self._open:
            point = restore_points.get_point(self.db, uuid.UUID(point_id))
            self._open[key] = restore_points.open_point(
                self.db, point, destination_id=uuid.UUID(destination_id)
            )
        return self._open[key]


def find_entry(
    conn: sqlite3.Connection, audio_id: str, sha256: bytes | None, *, kind: str = "audio"
) -> sqlite3.Row | None:
    """The point's files entry for an asset: by its id, else by the file's SHA-256."""
    row = conn.execute("SELECT * FROM files WHERE t = ? AND id = ?", (kind, audio_id)).fetchone()
    if row is None and sha256:
        row = conn.execute(
            "SELECT * FROM files WHERE t = ? AND sha256 = ? LIMIT 1", (kind, sha256.hex())
        ).fetchone()
    return row if isinstance(row, sqlite3.Row) else None


def available(db: Session, entry: sqlite3.Row) -> str | None:
    """None when the entry's object can be read, else why not."""
    if entry["state"] not in (None, "stored"):
        return f"not_stored:{entry['state']}"
    if not entry["obj"] or not entry["sha256"]:
        return "not_stored"
    found = db.scalar(select(VaultObject.state).where(VaultObject.destination_id == uuid.UUID(entry["destination"]),
                                                      VaultObject.name == entry["obj"]))  # fmt: skip
    if found is not None and found != "present":
        return f"object_{found}"
    return None


def _present(
    audio: AudioFile, root: LibraryRoot, relative: str, size: int, mtime: datetime, sha: bytes
) -> None:
    audio.library_root_id, audio.relative_path = root.id, relative
    audio.size_bytes, audio.mtime, audio.content_hash = size, mtime, sha
    audio.status, audio.status_detail, audio.missing_since = "present", None, None


def restore_file(
    db: Session,
    sources: Sources,
    conn: sqlite3.Connection,
    audio: AudioFile,
    *,
    work_dir: Path,
    target_root: LibraryRoot | None = None,
) -> dict[str, Any]:
    """Bring one audio file's bytes back (commits). Returns ``{"audio_file_id", "outcome", …}``: ``restored``,
    ``already_present``, ``not_written`` (``read_only_root``, ``no_root``), ``unavailable`` (``not_in_point``,
    ``not_stored``, ``object_missing``…) or ``failed``."""
    from sonara.services.quality import assets
    from sonara.services.storage import media, objects
    from sonara.services.storage.base import StorageError

    out: dict[str, Any] = {"audio_file_id": str(audio.id)}
    entry = find_entry(conn, str(audio.id), audio.content_hash)
    if entry is None:
        return out | {"outcome": "unavailable", "reason": "not_in_point", "reconcile": RECONCILE_LINK}
    reason = available(db, entry)
    if reason is not None:
        return out | {"outcome": "unavailable", "reason": reason, "reconcile": RECONCILE_LINK}
    root = target_root or db.get(LibraryRoot, audio.library_root_id)
    if root is None:
        return out | {"outcome": "not_written", "reason": "no_root"}
    if not assets.root_writable(root):
        return out | {"outcome": "not_written", "reason": "read_only_root"}
    expected = bytes.fromhex(entry["sha256"])
    relative = str(entry["path"] or audio.relative_path) if target_root is not None else audio.relative_path
    source = sources.get(entry["point"], entry["destination"])
    try:
        if media.is_remote_root(root):
            location = media.root_location(db, root)
            original = relative
            temp = work_dir / f"media-{uuid.uuid4().hex}"
            try:
                restore_points.fetch_object(db, source, entry["obj"], temp, plaintext_sha256=expected,
                                            plaintext_size=entry["size"], stored_size=entry["stored_size"])  # fmt: skip
                relative = (
                    assets._free_relative(db, root, relative)
                    if _taken(db, root, relative, audio)
                    else relative
                )
                from sonara.services.storage import background

                with background.transfer("restores"):
                    result = objects.put_file(db, location, relative, temp, sha256=expected, if_none_match=True,
                                              readback=False)  # fmt: skip
                _present(
                    audio,
                    root,
                    relative,
                    int(result.info.size),
                    result.info.last_modified or _now(),
                    expected,
                )
                audio.object_etag, audio.object_version = result.info.etag, result.info.version
            finally:
                temp.unlink(missing_ok=True)
            db.commit()
            return out | {"outcome": "restored", "numbered": relative != original}
        base = Path(root.path)
        final = safe_join(base, relative)
        if final.is_file() and assets.sha256_path(final) == expected:
            st = final.stat()
            _present(audio, root, relative, st.st_size, datetime.fromtimestamp(st.st_mtime, UTC), expected)
            db.commit()
            return out | {"outcome": "already_present"}
        original = relative
        if final.exists() or _taken(db, root, relative, audio):
            relative = assets._free_relative(db, root, relative)
            final = safe_join(base, relative)
        final.parent.mkdir(parents=True, exist_ok=True)
        temp = safe_join(base, assets._temp_name(relative))
        try:
            restore_points.fetch_object(db, source, entry["obj"], temp, plaintext_sha256=expected,
                                        plaintext_size=entry["size"], stored_size=entry["stored_size"])  # fmt: skip
            for _ in range(5):
                if assets._link_no_clobber(temp, final):
                    break
                relative = assets._free_relative(db, root, relative)
                final = safe_join(base, relative)
            else:
                return out | {"outcome": "failed", "reason": "no_free_name"}
        finally:
            temp.unlink(missing_ok=True)
        st = final.stat()
        _present(audio, root, relative, st.st_size, datetime.fromtimestamp(st.st_mtime, UTC), expected)
        db.commit()
        return out | {"outcome": "restored", "numbered": relative != original}
    except (StorageError, OSError) as exc:
        db.rollback()
        logger.warning("a media file couldn't be restored: %s", type(exc).__name__)
        return out | {"outcome": "failed", "reason": type(exc).__name__}
    except Exception as exc:
        from sonara.services.vault import crypto

        if isinstance(exc, crypto.DecryptFailed):
            db.rollback()
            return out | {"outcome": "failed", "reason": "damaged"}
        raise


def _taken(db: Session, root: LibraryRoot, relative: str, audio: AudioFile) -> bool:
    """Another catalog row of the root uses the path."""
    other = db.scalar(select(AudioFile.id).where(AudioFile.library_root_id == root.id,
                                                 AudioFile.relative_path == relative, AudioFile.id != audio.id).limit(1))  # fmt: skip
    return other is not None


def _now() -> datetime:
    from sonara.core.timeutil import utcnow

    return utcnow()


def files_for(db: Session, track_id: uuid.UUID) -> list[AudioFile]:
    """A recording's audio file rows that aren't present (the ones a restore brings bytes back for)."""
    rows = db.scalars(select(AudioFile).where(AudioFile.track_id == track_id)).all()
    return [a for a in rows if a.status != "present" or _missing_on_disk(db, a)]


def _missing_on_disk(db: Session, audio: AudioFile) -> bool:
    from sonara.services.storage import media

    root = db.get(LibraryRoot, audio.library_root_id)
    if root is None or media.is_remote_root(root):
        return False
    with contextlib.suppress(Exception):
        return not safe_join(Path(root.path), audio.relative_path).is_file()
    return False


def point_of(db: Session, point_id: str) -> VaultRecoveryPoint | None:
    return db.get(VaultRecoveryPoint, uuid.UUID(point_id))
