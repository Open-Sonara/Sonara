"""File operations that never lose the original.

Every operation writes to a hidden temporary name next to the target, checks it (size and SHA-256 for copies),
and only then gives it its final name. A move within one filesystem is an atomic rename; across filesystems it
is copy, verify, rename, and only then the original is removed. Hard links and reflinks fall back to a verified
copy where the filesystem can't do them.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sys
import uuid
from pathlib import Path

_FICLONE = 0x40049409  # Linux ioctl: share the source's blocks (btrfs, XFS, bcachefs…)


class TransferError(Exception):
    pass


def checksum(path: Path, chunk: int = 1 << 20) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.digest()


def _temp_for(target: Path) -> Path:
    return target.with_name(f".{target.name}.{uuid.uuid4().hex[:12]}.partial")


def _verified_copy(source: Path, target: Path, expected: bytes | None) -> None:
    temp = _temp_for(target)
    try:
        shutil.copy2(source, temp)
        with open(temp, "r+b") as handle:  # Windows can only flush handles opened for writing
            os.fsync(handle.fileno())
        if temp.stat().st_size != source.stat().st_size or checksum(temp) != (expected or checksum(source)):
            raise TransferError("the copy does not match the original")
        os.replace(temp, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()


def _reflink(source: Path, target: Path) -> bool:
    if not sys.platform.startswith("linux"):
        return False
    import fcntl

    temp = _temp_for(target)
    try:
        with open(source, "rb") as src, open(temp, "wb") as dst:
            fcntl.ioctl(dst.fileno(), _FICLONE, src.fileno())
        shutil.copystat(source, temp)
        os.replace(temp, target)
        return True
    except OSError:
        return False
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()


def transfer(source: Path, target: Path, operation: str, *, expected: bytes | None = None) -> str:
    """Put ``source`` at ``target`` (which must not exist). Returns the operation actually performed."""
    if target.exists():
        raise TransferError("a file with that name already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    if operation == "move":
        try:
            if os.stat(source).st_dev == os.stat(target.parent).st_dev:
                os.rename(source, target)  # same filesystem: atomic, nothing to verify
                return "move"
        except OSError:
            pass
        _verified_copy(source, target, expected)
        source.unlink()  # only after the copy is verified and in place
        return "move"
    if operation == "hardlink":
        try:
            os.link(source, target)
            return "hardlink"
        except OSError:
            _verified_copy(source, target, expected)
            return "copy"
    if operation == "reflink":
        if _reflink(source, target):
            return "reflink"
        _verified_copy(source, target, expected)
        return "copy"
    _verified_copy(source, target, expected)
    return "copy"


def remove_partials(target: Path) -> int:
    """Remove the temporary files an interrupted transfer to ``target`` left behind (only those)."""
    removed = 0
    if not target.parent.is_dir():
        return 0
    for path in target.parent.glob(f".{target.name}.*.partial"):
        with contextlib.suppress(OSError):
            path.unlink()
            removed += 1
    return removed
