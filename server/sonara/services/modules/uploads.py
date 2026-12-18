"""Audio files handed to the Inbox over the API: modules granted ``inbox:upload`` and people with ``inbox.upload``.

This replaces mounting the inbox folder into a module (modules never get host directories). A file is streamed to a
hidden temporary file inside the inbox folder (the inbox skips hidden folders), checked — a file type the Inbox
imports, a size limit, a safe name — and moved into ``<inbox>/<batch>/`` without replacing anything. From there the
Inbox treats it like any file dropped into the folder: it waits until the batch is complete (unchanged for a while,
or marked complete), then identifies it, looks for duplicates, sorts it into the library or quarantines it. Nothing
is written to a library folder here.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import uuid
from pathlib import Path, PurePosixPath
from typing import IO, Any

from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.core.paths import safe_join, sanitize_component
from sonara.models import User
from sonara.services import acquisition_log, audit
from sonara.services.library.tags import SUPPORTED_EXTENSIONS

MAX_BYTES = 2 * 1024**3  # 2 GB per file
TEMP_FOLDER = ".sonara-uploads"
BATCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.,()&'+-]{0,99}$")
CHUNK = 1 << 20


def _batch(db: Session, user: User, batch: str | None) -> str:
    if batch is None or not batch.strip():
        from sonara.services.modules.service import module_for_service_user

        module = module_for_service_user(db, user.id)
        owner = module.id if module is not None else user.username
        return sanitize_component(f"upload-{owner}", max_bytes=100)
    value = batch.strip()
    if not BATCH.fullmatch(value) or value.endswith((".", " ")):
        raise ValidationFailed(
            {"batch": ["a folder name: letters, digits, spaces and _ . , ( ) & ' + -, up to 100"]}
        )
    return value


def _name(filename: str | None) -> str:
    raw = PurePosixPath((filename or "").replace("\\", "/")).name
    suffix = PurePosixPath(raw).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValidationFailed(
            {"file": [f"an audio file the Inbox imports ({', '.join(sorted(SUPPORTED_EXTENSIONS))})"]}
        )
    stem = sanitize_component(PurePosixPath(raw).stem.lstrip("."), fallback="upload", max_bytes=180)
    return stem + suffix


def _reserve(folder: Path, name: str) -> Path:
    """A new, empty file in ``folder`` named ``name`` (or ``name (2)``…): nothing that exists is ever replaced."""
    stem, suffix = PurePosixPath(name).stem, PurePosixPath(name).suffix
    for counter in range(1, 1000):
        candidate = folder / (name if counter == 1 else f"{stem} ({counter}){suffix}")
        try:
            os.close(os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
        except FileExistsError:
            continue
        return candidate
    raise Conflict("Too many files with this name in that batch.")


def receive(db: Session, user: User, filename: str | None, stream: IO[bytes], *, batch: str | None = None,
            complete: bool = True) -> dict[str, Any]:  # fmt: skip
    """Store one uploaded audio file in the Inbox and return where it went."""
    from sonara.services.inbox import service as inbox

    cfg = inbox.settings(db)
    if not cfg.enabled:
        raise Conflict(
            "The Inbox is turned off, so it can't take files. An administrator can turn it on in Settings → Inbox."
        )
    name = _name(filename)
    folder_name = _batch(db, user, batch)
    root = inbox.inbox_dir()
    root.mkdir(parents=True, exist_ok=True)
    temp_dir = safe_join(root, TEMP_FOLDER)
    temp_dir.mkdir(exist_ok=True)
    temp = temp_dir / f"{uuid.uuid4().hex}.part"
    digest = hashlib.sha256()
    written = 0
    try:
        with temp.open("wb") as out:
            while chunk := stream.read(CHUNK):
                written += len(chunk)
                if written > MAX_BYTES:
                    raise ValidationFailed({"file": [f"files can be at most {MAX_BYTES // 1024**3} GB"]})
                digest.update(chunk)
                out.write(chunk)
        if written == 0:
            raise ValidationFailed({"file": ["the file is empty"]})
        folder = safe_join(root, folder_name)
        folder.mkdir(parents=True, exist_ok=True)
        target = _reserve(folder, name)
        os.replace(temp, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
    if complete and cfg.readiness == "marker":
        (folder / cfg.marker_name).touch()
    relative = target.relative_to(Path(os.path.realpath(root))).as_posix()
    audit.record(db, "inbox.upload", actor=user, target_type="inbox_file",
                 details={"path": relative, "size_bytes": written})  # fmt: skip
    from sonara.services.modules.service import module_for_service_user

    module = module_for_service_user(db, user.id)
    if module is not None:  # Phase 43: what a module acquires reaches the download log this way
        acquisition_log.module_delivered(db, module.id, relative, written)
    return {"path": relative, "batch": folder_name, "size_bytes": written, "sha256": digest.hexdigest(),
            "readiness": cfg.readiness, "complete": complete}  # fmt: skip
