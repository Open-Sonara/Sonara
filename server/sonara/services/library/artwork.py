"""Content-addressed artwork storage with thumbnails and dominant colors.

Artwork is written to the artwork folder as before. When a Sonara Storage routing rule places ``album_artwork`` or
``artist_artwork`` on a location, new artwork is uploaded there in the background (``storage.artwork_offload``):
the original and its thumbnails go under ``artwork/<path>``, ``artwork.storage_location_id`` is set, and the local
files move into the artwork read cache (``cache/artwork``). :func:`resolve_file` serves cached files, fetching a
missing one from its location first; ids stay content-addressed, so responses keep their immutable caching.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import logging
import os
import shutil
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


def artwork_cache_dir() -> Path:
    """Local copies of artwork stored on a storage location (a cache: refetched when missing)."""
    return get_settings().resolved_cache_dir / "artwork"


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


def open_image(data: bytes, *, smallest: int = 16) -> tuple[Image.Image, str, str]:
    """Decode and check an uploaded image: ``(image, mime, ext)``. Raises InvalidImage when it is empty, larger than
    :data:`MAX_IMAGE_BYTES`, unreadable, over :data:`MAX_PIXELS` (decompression bombs), not JPEG, PNG, WebP or GIF,
    or smaller than ``smallest`` px (16: anything less isn't a cover)."""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise InvalidImage("image is empty or too large")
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
    width, height = image.size
    if width < smallest or height < smallest:
        raise InvalidImage("image is too small")
    return image, fmt[0], fmt[1]


def store_image(db: Session, data: bytes, *, source: str, content_type: str = "album_artwork") -> Artwork:
    """Validate, deduplicate and persist an image; returns the (possibly existing) Artwork row. ``content_type``
    (``album_artwork`` or ``artist_artwork``) is what storage routing rules see."""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise InvalidImage("image is empty or too large")
    digest_bytes = hashlib.sha256(data).digest()
    existing = db.scalar(select(Artwork).where(Artwork.sha256 == digest_bytes))
    if existing is not None:
        return existing

    image, mime, ext = open_image(data)
    width, height = image.size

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
    stored = len(data)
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
        stored += thumb_path.stat().st_size
        sizes.append(size)

    stmt = (
        insert(Artwork)
        .values(
            sha256=digest_bytes,
            mime_type=mime,
            width=width,
            height=height,
            storage_path=rel,
            size_bytes=stored,
            thumbnail_sizes=sizes,
            source=source,
            dominant_colors=_palette(image),
        )
        .on_conflict_do_nothing(index_elements=[Artwork.sha256])
    )
    db.execute(stmt)
    row = db.scalar(select(Artwork).where(Artwork.sha256 == digest_bytes))
    assert row is not None
    _route(db, row, content_type, len(data))
    return row


def _route(db: Session, row: Artwork, content_type: str, size: int) -> None:
    """New artwork that a routing rule places on a storage location is uploaded there after this commits."""
    if row.storage_location_id is not None or content_type not in ("album_artwork", "artist_artwork"):
        return
    from sonara.services.storage import routing
    from sonara.worker import dispatch

    try:
        location = routing.choose_location(db, routing.RouteContext(content_type=content_type, size_bytes=size),
                                           default=None)  # fmt: skip
    except Exception:
        logger.debug("artwork routing skipped", exc_info=True)
        return
    if location is not None:
        dispatch.enqueue_after_commit(db, "storage.artwork_offload", queue="default", artwork_id=str(row.id),
                                      content_type=content_type)  # fmt: skip


def files(artwork: Artwork) -> list[str]:
    """An image's original and thumbnails, relative to the artwork folder."""
    return [
        artwork.storage_path,
        *(thumbnail_relative_path(artwork.storage_path, s) for s in artwork.thumbnail_sizes),
    ]


def offload(artwork_id: uuid.UUID, *, content_type: str = "album_artwork") -> str:
    """``storage.artwork_offload``: upload an artwork's original and thumbnails (verified) to the location its
    routing rule picks, then keep the local files only as the read cache. Anything failing leaves it local."""
    from sonara.db.session import session_scope
    from sonara.services.storage import objects, registry, routing

    with session_scope() as db:
        art = db.get(Artwork, artwork_id)
        if art is None or art.storage_location_id is not None:
            return "skipped"
        location = routing.choose_location(db, routing.RouteContext(content_type=content_type), default=None)
        if location is None:
            return "kept"
        base = artwork_dir()
        local = [(rel, safe_join(base, rel)) for rel in files(art)]
        if not all(path.is_file() for _, path in local):
            return "kept"
        uploaded: list[str] = []
        try:
            for rel, path in local:
                mime = art.mime_type if rel == art.storage_path else "image/webp"
                objects.put_file(db, location, f"artwork/{rel}", path, content_type=mime)
                uploaded.append(rel)
        except Exception as exc:
            logger.warning("artwork kept locally: upload failed",
                           extra={"artwork_id": str(artwork_id), "error": type(exc).__name__})  # fmt: skip
            adapter = registry.adapter_for(db, location)
            for rel in uploaded:
                with contextlib.suppress(Exception):
                    adapter.delete(f"artwork/{rel}")
            return "kept"
        art.storage_location_id = location.id
    cache = artwork_cache_dir()
    for rel, path in local:
        target = safe_join(cache, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(path, target)
        except OSError:
            with contextlib.suppress(OSError):
                shutil.copy2(path, target)
                path.unlink()
    return "uploaded"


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


def resolve_file(artwork: Artwork, size: int | None, *, db: Session | None = None) -> tuple[Path, str]:
    """Return the on-disk path and MIME type for ``artwork`` at the closest available size. Artwork on a storage
    location comes from the artwork read cache, fetched first when it isn't there (the path doesn't exist when the
    location can't be reached: callers treat that as missing)."""
    if artwork.storage_location_id is not None:
        return _resolve_remote(artwork, size, db)
    base = artwork_dir()
    if size is not None and artwork.thumbnail_sizes:
        chosen = next((s for s in sorted(artwork.thumbnail_sizes) if s >= size), max(artwork.thumbnail_sizes))
        thumb = safe_join(base, thumbnail_relative_path(artwork.storage_path, chosen))
        if thumb.exists():
            return thumb, "image/webp"
    return safe_join(base, artwork.storage_path), artwork.mime_type


def _resolve_remote(artwork: Artwork, size: int | None, db: Session | None) -> tuple[Path, str]:
    cache = artwork_cache_dir()
    wanted: list[tuple[str, str]] = []
    if size is not None and artwork.thumbnail_sizes:
        chosen = next((s for s in sorted(artwork.thumbnail_sizes) if s >= size), max(artwork.thumbnail_sizes))
        wanted.append((thumbnail_relative_path(artwork.storage_path, chosen), "image/webp"))
    wanted.append((artwork.storage_path, artwork.mime_type))
    for rel, mime in wanted:
        target = safe_join(cache, rel)
        if target.is_file() or _fetch(artwork, rel, target, db):
            return target, mime
    return safe_join(cache, artwork.storage_path), artwork.mime_type


def _fetch(artwork: Artwork, rel: str, target: Path, db: Session | None) -> bool:
    from sonara.models import StorageLocation
    from sonara.services.storage import objects

    def get(session: Session) -> bool:
        location = session.get(StorageLocation, artwork.storage_location_id)
        if location is None:
            return False
        objects.get_to_file(session, location, f"artwork/{rel}", target, foreground=True)
        return True

    try:
        if db is not None:
            return get(db)
        from sonara.db.session import session_scope

        with session_scope() as session:
            return get(session)
    except Exception as exc:
        logger.info("artwork not fetched from storage", extra={"artwork_id": str(artwork.id),
                                                               "error": type(exc).__name__})  # fmt: skip
        return False
