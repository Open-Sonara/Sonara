"""Content-addressed artwork storage with thumbnails and dominant colors."""

from __future__ import annotations

import hashlib
import io
import logging
import os
import uuid
import warnings
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.paths import safe_join
from sonara.models import Artwork

logger = logging.getLogger(__name__)

THUMBNAIL_SIZES = (64, 128, 256, 512)
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 40_000_000  # refuse decompression bombs
FOLDER_IMAGE_NAMES = ("cover", "folder", "front", "album", "albumart", "albumartsmall")
FOLDER_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
_FORMATS = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "WEBP": ("image/webp", "webp"),
            "GIF": ("image/gif", "gif")}  # fmt: skip

Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class InvalidImage(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    sha256: bytes
    mime: str
    ext: str
    width: int
    height: int


def artwork_dir() -> Path:
    return get_settings().resolved_artwork_dir


def _relative_path(digest: str, ext: str) -> str:
    return f"{digest[:2]}/{digest[2:4]}/{digest}.{ext}"


def thumbnail_relative_path(storage_path: str, size: int) -> str:
    stem = storage_path.rsplit(".", 1)[0]
    return f"{stem}@{size}.webp"


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _palette(image: Image.Image) -> dict[str, object]:
    """Pick a representative color and a vivid accent from a downscaled, quantized image."""
    small = image.convert("RGB").resize((48, 48))
    quantized = small.quantize(colors=6, method=Image.Quantize.MEDIANCUT)
    palette = quantized.getpalette() or []
    flat = getattr(quantized, "get_flattened_data", None)  # Pillow >= 12.1; getdata() is deprecated
    counts = Counter(flat() if flat else quantized.getdata())
    colors: list[tuple[int, int, int]] = []
    for index, _count in counts.most_common():
        r, g, b = palette[index * 3 : index * 3 + 3]
        colors.append((r, g, b))

    def saturation(c: tuple[int, int, int]) -> float:
        hi, lo = max(c), min(c)
        return 0.0 if hi == 0 else (hi - lo) / hi

    vivid = max(colors, key=lambda c: saturation(c) * (0.35 + max(c) / 255), default=(128, 128, 128))
    return {"primary": _hex(colors[0]) if colors else "#808080", "vivid": _hex(vivid),
            "palette": [_hex(c) for c in colors[:6]]}  # fmt: skip


# Artwork that only fills a gap (a YouTube download's video thumbnail): any real cover replaces it.
FALLBACK_SOURCES = ("video",)


def is_fallback(db: Session, artwork_id: uuid.UUID | None) -> bool:
    """True for a cover that only fills a gap until a real one is found."""
    if artwork_id is None:
        return False
    return db.scalar(select(Artwork.source).where(Artwork.id == artwork_id)) in FALLBACK_SOURCES


def store_image(db: Session, data: bytes, *, source: str) -> Artwork:
    """Validate, deduplicate and persist an image; returns the (possibly existing) Artwork row."""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise InvalidImage("image is empty or too large")
    digest_bytes = hashlib.sha256(data).digest()
    existing = db.scalar(select(Artwork).where(Artwork.sha256 == digest_bytes))
    if existing is not None:
        return existing

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            probe = Image.open(io.BytesIO(data))
            probe.verify()
            image = Image.open(io.BytesIO(data))
            image.load()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:  # fmt: skip
        raise InvalidImage(f"unreadable image: {exc}") from exc
    fmt = _FORMATS.get(image.format or "")
    if fmt is None:
        raise InvalidImage(f"unsupported image format {image.format}")
    mime, ext = fmt
    width, height = image.size
    if width < 16 or height < 16:
        raise InvalidImage("image is too small")

    digest = digest_bytes.hex()
    base = artwork_dir()
    rel = _relative_path(digest, ext)
    target = safe_join(base, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        tmp = target.with_suffix(target.suffix + f".{os.getpid()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)

    sizes: list[int] = []
    rgb = image.convert("RGBA" if image.mode in ("RGBA", "LA", "P") else "RGB")
    for size in THUMBNAIL_SIZES:
        if size > max(width, height) and sizes:
            break
        thumb = rgb.copy()
        thumb.thumbnail((size, size), Image.Resampling.LANCZOS)
        thumb_path = safe_join(base, thumbnail_relative_path(rel, size))
        if not thumb_path.exists():
            tmp = thumb_path.with_suffix(f".{os.getpid()}.tmp")
            thumb.save(tmp, "WEBP", quality=82, method=4)
            os.replace(tmp, thumb_path)
        sizes.append(size)

    stmt = (
        insert(Artwork)
        .values(
            sha256=digest_bytes,
            mime_type=mime,
            width=width,
            height=height,
            storage_path=rel,
            thumbnail_sizes=sizes,
            source=source,
            dominant_colors=_palette(image),
        )
        .on_conflict_do_nothing(index_elements=[Artwork.sha256])
    )
    db.execute(stmt)
    row = db.scalar(select(Artwork).where(Artwork.sha256 == digest_bytes))
    assert row is not None
    return row


def find_folder_image(directory: Path) -> Path | None:
    """Look for cover.jpg / folder.png / front.webp … in an album directory (case-insensitive)."""
    try:
        names = {entry.name.lower(): entry.name for entry in os.scandir(directory) if entry.is_file()}
    except OSError:
        return None
    for stem in FOLDER_IMAGE_NAMES:
        for ext in FOLDER_IMAGE_EXTS:
            actual = names.get(stem + ext)
            if actual:
                return directory / actual
    return None


def resolve_file(artwork: Artwork, size: int | None) -> tuple[Path, str]:
    """Return the on-disk path and MIME type for ``artwork`` at the closest available size."""
    base = artwork_dir()
    if size is not None and artwork.thumbnail_sizes:
        chosen = next((s for s in sorted(artwork.thumbnail_sizes) if s >= size), max(artwork.thumbnail_sizes))
        thumb = safe_join(base, thumbnail_relative_path(artwork.storage_path, chosen))
        if thumb.exists():
            return thumb, "image/webp"
    return safe_join(base, artwork.storage_path), artwork.mime_type
