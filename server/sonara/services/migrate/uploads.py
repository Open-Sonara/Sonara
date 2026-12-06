"""Uploaded export files (decisions §3): streamed to ``<data>/migration/uploads/<id>`` in chunks (never held in
memory), capped at ``migration.max_upload_mb``, hashed (SHA-256) and sniffed for what they are. The original file name
is kept as plain text for display only; the stored file has no name of its own, so nothing a person sends becomes a
path. Uploads expire after ``migration.upload_retention_hours`` (``migrate.cleanup`` deletes them) unless a job in
progress still uses them. An upload belongs to the person who sent it; administrators (``migration.manage``) may use
anyone's.

The gateway lets this route take bodies up to 2 GB (the others: 200 MB): ``deploy/gateway/Caddyfile``.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import IO, Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.paths import safe_join
from sonara.core.text import plain_text
from sonara.core.timeutil import utcnow
from sonara.models import MigrationJob, MigrationSource, MigrationUpload, User
from sonara.models.migrate import JOB_ACTIVE
from sonara.services import audit
from sonara.services.migrate.base import settings

CHUNK = 1 << 20
SNIFF_BYTES = 64 * 1024
FOLDER = "migration/uploads"
TEMP_SUFFIX = ".part"


def uploads_dir() -> Path:
    return get_settings().data_dir / "migration" / "uploads"


def path_of(upload: MigrationUpload) -> Path:
    """The stored file (inside the uploads folder; raises when the row points anywhere else)."""
    if not upload.stored_path:
        raise NotFound("This upload has no file.")
    return safe_join(get_settings().data_dir, upload.stored_path)


def _display_name(filename: str | None) -> str:
    raw = PurePosixPath((filename or "").replace("\\", "/")).name
    return plain_text(raw, 255) or "upload"


def sniff(head: bytes, filename: str = "") -> str:
    """What a file looks like from its first bytes and name (``models.migrate.UPLOAD_KINDS``)."""
    name = filename.lower()
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    if head.startswith(b"\x1f\x8b"):
        return "tar" if name.endswith((".tar.gz", ".tgz")) else "gzip"
    if len(head) > 262 and head[257:262] == b"ustar":
        return "tar"
    if head.startswith(b"bplist00"):
        return "plist"
    try:
        sample = head.decode("utf-8")
    except UnicodeDecodeError:
        try:
            sample = head[:-4].decode("utf-8")  # a multi-byte character cut at the end of the sample
        except UnicodeDecodeError:
            return "unknown"
    sample = sample.lstrip("﻿").lstrip()
    lower = sample[:4096].lower()
    if name.endswith(".nsp"):
        return "nsp"
    if lower.startswith("<"):
        if "<plist" in lower:
            return "plist"
        if "<playlist" in lower and "xspf" in lower:
            return "xspf"
        return "xml"
    if lower.startswith("#extm3u") or name.endswith((".m3u", ".m3u8")):
        return "m3u"
    if lower.startswith("[playlist]") or name.endswith(".pls"):
        return "pls"
    if sample.startswith("{"):
        if '"playlist"' in lower and ("jspf" in lower or name.endswith(".jspf")):
            return "jspf"
        lines = sample.split("\n", 2)
        if len(lines) > 1 and lines[0].rstrip().endswith("}") and lines[1].lstrip().startswith("{"):
            return "jsonl"
        return "json"
    if sample.startswith("["):
        return "json"
    if name.endswith(".jsonl"):
        return "jsonl"
    first = sample.split("\n", 1)[0]
    if name.endswith(".tsv") or ("\t" in first and "," not in first):
        return "tsv"
    if name.endswith(".csv") or first.count(",") >= 1:
        return "csv"
    return "text" if sample else "unknown"


def receive(db: Session, user: User, filename: str | None, stream: IO[bytes]) -> MigrationUpload:
    """Store one uploaded export: streamed, capped, hashed, sniffed. Returns the ``ready`` upload row."""
    cfg = settings(db)
    limit = cfg.max_upload_mb * 1024 * 1024
    upload = MigrationUpload(owner_id=user.id, filename=_display_name(filename), state="uploading")
    db.add(upload)
    db.flush()
    folder = uploads_dir()
    folder.mkdir(parents=True, exist_ok=True)
    relative = f"{FOLDER}/{upload.id.hex}"
    target = safe_join(get_settings().data_dir, relative)
    temp = target.with_name(target.name + TEMP_SUFFIX)
    digest = hashlib.sha256()
    written = 0
    head = b""
    try:
        with temp.open("wb") as out:
            while chunk := stream.read(CHUNK):
                written += len(chunk)
                if written > limit:
                    raise ValidationFailed({"file": [f"files can be at most {cfg.max_upload_mb} MB"]})
                if len(head) < SNIFF_BYTES:
                    head += chunk[: SNIFF_BYTES - len(head)]
                digest.update(chunk)
                out.write(chunk)
        if written == 0:
            raise ValidationFailed({"file": ["the file is empty"]})
        os.replace(temp, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
    upload.size_bytes, upload.sha256 = written, digest.hexdigest()
    upload.detected_kind = sniff(head, upload.filename)
    upload.stored_path, upload.state = relative, "ready"
    upload.expires_at = utcnow() + timedelta(hours=cfg.upload_retention_hours)
    audit.record(db, "migration.upload", actor=user, target_type="migration_upload", target_id=upload.id,
                 details={"size_bytes": written, "kind": upload.detected_kind})  # fmt: skip
    db.flush()
    return upload


def get_for(db: Session, user: User, upload_id: uuid.UUID) -> MigrationUpload:
    """An upload the person may use: their own, or anyone's for ``migration.manage``."""
    upload = db.get(MigrationUpload, upload_id)
    if upload is None or upload.state in ("deleted",):
        raise NotFound("Upload not found.")
    if upload.owner_id != user.id and not user.has_permission("migration.manage"):
        raise NotFound("Upload not found.")
    return upload


def list_for(db: Session, user: User, *, limit: int = 50) -> list[MigrationUpload]:
    """The person's uploads that still have a file, newest first."""
    return list(db.scalars(select(MigrationUpload).where(MigrationUpload.owner_id == user.id,
                                                         MigrationUpload.state.in_(("ready", "uploading")))
                           .order_by(MigrationUpload.created_at.desc()).limit(max(1, min(limit, 200)))))  # fmt: skip


def require_ready(db: Session, user: User, upload_ids: list[uuid.UUID]) -> list[MigrationUpload]:
    """The person's ready uploads, in the order given (refuses expired or someone else's)."""
    out = []
    for upload_id in upload_ids:
        upload = get_for(db, user, upload_id)
        if upload.state != "ready":
            raise Conflict("That upload has expired. Upload the file again.",
                           details={"reason": "upload_expired", "upload_id": str(upload_id)})  # fmt: skip
        out.append(upload)
    return out


def in_use(db: Session, upload_id: uuid.UUID) -> bool:
    """Whether a job in progress reads this upload (its source lists it)."""
    return db.scalar(
        select(MigrationJob.id).join(MigrationSource, MigrationSource.id == MigrationJob.source_id)
        .where(MigrationSource.upload_ids.contains([upload_id]), MigrationJob.state.in_(JOB_ACTIVE)).limit(1)
    ) is not None  # fmt: skip


def _remove_file(upload: MigrationUpload) -> None:
    with contextlib.suppress(FileNotFoundError, NotFound):
        path_of(upload).unlink()


def delete(db: Session, user: User, upload: MigrationUpload) -> None:
    """Delete an upload's file now (refused while a job in progress uses it)."""
    if in_use(db, upload.id):
        raise Conflict("A migration in progress still reads this file.", details={"reason": "in_use"})
    _remove_file(upload)
    upload.state = "deleted"
    audit.record(
        db, "migration.upload_deleted", actor=user, target_type="migration_upload", target_id=upload.id
    )
    db.flush()


def extend_for_job(db: Session, upload_ids: list[uuid.UUID], until: datetime) -> None:
    """Keep these uploads at least until ``until`` (a job started that reads them)."""
    if upload_ids:
        db.execute(update(MigrationUpload).where(MigrationUpload.id.in_(upload_ids), MigrationUpload.state == "ready",
                                                 MigrationUpload.expires_at < until).values(expires_at=until))  # fmt: skip


def release(db: Session, upload_ids: list[uuid.UUID], until: datetime) -> None:
    """A job that read these uploads ended: they expire at ``until`` again, unless another active job still reads them
    (that job's end releases them)."""
    for upload_id in upload_ids:
        if not in_use(db, upload_id):
            db.execute(update(MigrationUpload).where(MigrationUpload.id == upload_id, MigrationUpload.state == "ready")
                       .values(expires_at=until))  # fmt: skip


def expire_due(db: Session, now: datetime | None = None, *, limit: int = 500) -> int:
    """Delete uploads past their retention that no job in progress uses (``migrate.cleanup``)."""
    now = now or utcnow()
    count = 0
    rows = db.scalars(select(MigrationUpload).where(MigrationUpload.state.in_(("ready", "uploading")),
                                                    MigrationUpload.expires_at <= now)
                      .order_by(MigrationUpload.expires_at).limit(limit)).all()  # fmt: skip
    for upload in rows:
        if in_use(db, upload.id):
            continue
        _remove_file(upload)
        upload.state = "expired"
        count += 1
    # interrupted uploads leave .part files behind; a day later nothing can still be writing them
    folder = uploads_dir()
    if folder.is_dir():
        cutoff = (now - timedelta(days=1)).timestamp()
        for leftover in folder.glob(f"*{TEMP_SUFFIX}"):
            with contextlib.suppress(OSError):
                if leftover.stat().st_mtime < cutoff:
                    leftover.unlink()
    db.flush()
    return count


def out(upload: MigrationUpload) -> dict[str, Any]:
    return {"id": str(upload.id), "filename": upload.filename, "size_bytes": upload.size_bytes,
            "sha256": upload.sha256, "detected_kind": upload.detected_kind, "state": upload.state,
            "created_at": upload.created_at.isoformat(),
            "expires_at": upload.expires_at.isoformat() if upload.expires_at else None}  # fmt: skip


__all__ = [
    "delete",
    "expire_due",
    "extend_for_job",
    "get_for",
    "in_use",
    "list_for",
    "out",
    "path_of",
    "receive",
    "release",
    "require_ready",
    "sniff",
    "uploads_dir",
]  # fmt: skip
