"""Filesystem path safety.

All user- or admin-supplied paths pass through this module. It resolves real paths (following
symlinks), rejects traversal outside the allowed bases, and sanitizes generated file names.
"""

from __future__ import annotations

import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sonara.core.errors import PathNotAllowed

_MAX_PATH_LEN = 4096
_MAX_COMPONENT_BYTES = 255
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}  # fmt: skip
_INVALID_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')


def is_within(child: Path, parent: Path) -> bool:
    """True if ``child`` equals ``parent`` or lies beneath it. Both must already be resolved."""
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def _check_raw(raw: str) -> None:
    if not raw or len(raw) > _MAX_PATH_LEN:
        raise PathNotAllowed("Path is empty or too long.")
    if "\x00" in raw:
        raise PathNotAllowed("Path contains invalid characters.")


def resolve_within_bases(raw: str, bases: list[Path]) -> tuple[Path, Path]:
    """Resolve ``raw`` (an absolute path) and return ``(resolved, base)``.

    Raises :class:`PathNotAllowed` when the path is relative or its real location (after following
    symlinks) is outside every allowed base.
    """
    _check_raw(raw)
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise PathNotAllowed("Path must be absolute.")
    resolved = Path(os.path.realpath(candidate))
    for base in bases:
        real_base = Path(os.path.realpath(base))
        if is_within(resolved, real_base):
            return resolved, real_base
    allowed = ", ".join(str(b) for b in bases) or "(none configured)"
    raise PathNotAllowed(f"Path is outside the allowed library locations: {allowed}.")


def safe_join(root: Path, relative: str) -> Path:
    """Join a relative path onto ``root`` and guarantee the real result stays inside ``root``."""
    _check_raw(relative)
    rel = PurePosixPath(relative.replace("\\", "/"))
    if rel.is_absolute() or any(part == ".." for part in rel.parts):
        raise PathNotAllowed("Relative path may not be absolute or contain '..'.")
    real_root = Path(os.path.realpath(root))
    target = Path(os.path.realpath(real_root.joinpath(*rel.parts)))
    if not is_within(target, real_root):
        raise PathNotAllowed("Path escapes its root.")
    return target


def paths_overlap(a: Path, b: Path) -> bool:
    return is_within(a, b) or is_within(b, a)


def sanitize_component(name: str, *, fallback: str = "Unknown", max_bytes: int = _MAX_COMPONENT_BYTES) -> str:
    """Make ``name`` safe as a single path component on Linux, Windows (SMB) and macOS."""
    value = unicodedata.normalize("NFC", name or "")
    value = _INVALID_CHARS.sub("_", value)
    value = re.sub(r"\s+", " ", value).strip()
    value = value.rstrip(". ")  # Windows does not allow trailing dots/spaces
    if value in {"", ".", ".."}:
        value = fallback
    if value.split(".")[0].upper() in _WINDOWS_RESERVED:
        value = f"_{value}"
    encoded = value.encode("utf-8")
    if len(encoded) > max_bytes:
        value = encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip(". ")
    return value or fallback


@dataclass(frozen=True, slots=True)
class DirectoryHealth:
    exists: bool
    readable: bool
    writable: bool
    free_bytes: int | None
    total_bytes: int | None


def directory_health(path: Path) -> DirectoryHealth:
    exists = path.is_dir()
    readable = exists and os.access(path, os.R_OK | os.X_OK)
    writable = exists and os.access(path, os.W_OK | os.X_OK)
    free = total = None
    if exists:
        try:
            usage = shutil.disk_usage(path)
            free, total = usage.free, usage.total
        except OSError:
            pass
    return DirectoryHealth(exists, readable, writable, free, total)
