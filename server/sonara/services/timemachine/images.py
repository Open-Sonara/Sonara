"""Images a person attaches to life chapters and memories (``timemachine_images``, decisions §10, TX1).

Never ``artwork`` rows (those are global and can be linked publicly): an upload is decoded and checked with the
artwork module's Pillow helpers (``artwork.open_image``: at most 20 MB and 40 million pixels, JPEG, PNG, WebP or GIF,
at least 16 px), turned upright from its EXIF orientation, scaled to at most 2048 px on its longest side and
re-encoded as WebP, which drops its metadata (camera, location). Stored under
``<data dir>/timemachine/images/<user id>/<image id>.webp`` (``sonara.core.paths.safe_join``) and served to its owner
only (``GET /timemachine/images/{id}``, private caching). The same upload by the same person is stored once (SHA-256
of the uploaded bytes, per owner).

An image goes when its last chapter or memory lets go of it (:func:`release`), when the person deletes it, with all
of their Time Machine data, or with their account (:func:`on_user_deleted`). Images uploaded and never attached are
removed after a day (checked on the person's next upload).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import shutil
import uuid
from collections.abc import Iterable
from datetime import timedelta
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.paths import safe_join
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import TimeMachineChapter, TimeMachineImage, TimeMachineMemory, User
from sonara.services.library import artwork
from sonara.worker import dispatch

MAX_BYTES = artwork.MAX_IMAGE_BYTES
MAX_EDGE = 2048
MAX_IMAGES = 1000
WEBP_QUALITY = 85
UNATTACHED_FOR = timedelta(days=1)

__all__ = ["MAX_BYTES", "MAX_EDGE", "MAX_IMAGES", "delete", "file_path", "get", "images_dir", "on_user_deleted",
           "out", "referenced", "release", "store"]  # fmt: skip


def images_dir() -> Path:
    """``<data dir>/timemachine/images``."""
    return get_settings().data_dir / "timemachine" / "images"


def file_path(row: TimeMachineImage) -> Path:
    return safe_join(images_dir(), row.rel_path)


def _remove_later(db: Session, paths: Iterable[Path]) -> None:
    files = list(paths)
    if not files:
        return

    def remove() -> None:
        for path in files:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    dispatch.after_commit(db, remove)


def out(row: TimeMachineImage) -> dict[str, Any]:
    return {"id": str(row.id), "mime": row.mime, "width": row.width, "height": row.height, "bytes": row.bytes,
            "created_at": row.created_at, "url": f"/api/v1/timemachine/images/{row.id}"}  # fmt: skip


def get(db: Session, user: User, image_id: uuid.UUID) -> TimeMachineImage:
    """The person's own image (NotFound for anyone else's)."""
    row = db.get(TimeMachineImage, image_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Image not found.")
    return row


def _encode(data: bytes) -> tuple[bytes, int, int]:
    try:
        image, _, _ = artwork.open_image(data)
    except artwork.InvalidImage as exc:
        raise ValidationFailed({"file": [str(exc)]}) from exc
    with contextlib.suppress(Exception):  # a broken EXIF block leaves the image as it is
        image = ImageOps.exif_transpose(image)
    alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    image = image.convert("RGBA" if alpha else "RGB")
    image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=WEBP_QUALITY, method=4)
    return buffer.getvalue(), image.width, image.height


def referenced(db: Session, image_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """Of these images, those a chapter or memory still uses."""
    ids = list(set(image_ids))
    if not ids:
        return set()
    used = set(
        db.scalars(select(TimeMachineChapter.image_id).where(in_values(TimeMachineChapter.image_id, ids)))
    )
    used |= set(
        db.scalars(select(TimeMachineMemory.image_id).where(in_values(TimeMachineMemory.image_id, ids)))
    )
    return {i for i in used if i is not None}


def _prune_unattached(db: Session, user_id: uuid.UUID) -> int:
    """Images the person uploaded more than a day ago and never attached."""
    old = list(db.scalars(select(TimeMachineImage).where(TimeMachineImage.user_id == user_id,
                                                         TimeMachineImage.created_at < utcnow() - UNATTACHED_FOR)))  # fmt: skip
    used = referenced(db, [r.id for r in old])
    gone = [r for r in old if r.id not in used]
    for row in gone:
        db.delete(row)
    _remove_later(db, (file_path(r) for r in gone))
    return len(gone)


def store(db: Session, user: User, data: bytes) -> TimeMachineImage:
    """Check, re-encode and keep an uploaded image for the person (see the module docstring). ValidationFailed
    (field ``file``) for anything that isn't a usable image, or past :data:`MAX_IMAGES`."""
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": [f"images up to {MAX_BYTES // (1024 * 1024)} MB"]})
    digest = hashlib.sha256(data).hexdigest()
    existing = db.scalar(select(TimeMachineImage).where(TimeMachineImage.user_id == user.id,
                                                        TimeMachineImage.sha256 == digest).limit(1))  # fmt: skip
    if existing is not None and file_path(existing).is_file():
        return existing
    _prune_unattached(db, user.id)
    count = db.scalar(
        select(func.count()).select_from(TimeMachineImage).where(TimeMachineImage.user_id == user.id)
    )
    if existing is None and (count or 0) >= MAX_IMAGES:
        raise ValidationFailed({"file": [f"at most {MAX_IMAGES} images: delete some first"]})
    encoded, width, height = _encode(data)
    row = existing or TimeMachineImage(id=uuid.uuid4(), user_id=user.id, sha256=digest, mime="image/webp",
                                       rel_path="", width=0, height=0, bytes=0)  # fmt: skip
    row.rel_path = f"{user.id}/{row.id}.webp"
    row.width, row.height, row.bytes = width, height, len(encoded)
    target = file_path(row)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(encoded)
    os.replace(tmp, target)
    if existing is None:
        db.add(row)
    db.flush()
    return row


def release(db: Session, image_ids: Iterable[uuid.UUID | None]) -> int:
    """These images lost a chapter or memory: delete those nothing uses any more (files after commit)."""
    ids = {i for i in image_ids if i is not None}
    if not ids:
        return 0
    db.flush()
    used = referenced(db, ids)
    gone = [r for r in db.scalars(select(TimeMachineImage).where(in_values(TimeMachineImage.id, list(ids))))
            if r.id not in used]  # fmt: skip
    for row in gone:
        db.delete(row)
    db.flush()
    _remove_later(db, (file_path(r) for r in gone))
    return len(gone)


def delete(db: Session, user: User, image_id: uuid.UUID) -> None:
    """Delete one of the person's images (chapters and memories that showed it lose it)."""
    row = get(db, user, image_id)
    path = file_path(row)
    db.delete(row)
    db.flush()
    _remove_later(db, [path])


def on_user_deleted(db: Session, user_id: uuid.UUID) -> None:
    """The person's account goes (their rows cascade): their image folder goes after commit."""
    folder = images_dir() / str(user_id)

    def remove() -> None:
        shutil.rmtree(folder, ignore_errors=True)

    dispatch.after_commit(db, remove)
