"""Pictures of the Visualizer: what a preset draws with (``texture``) and what a list shows it by (``preview``).

An upload is decoded with the artwork module's checks (``artwork.open_image``: JPEG, PNG, WebP or GIF, at most 40 million
pixels), turned upright, scaled down (:data:`EDGES`) and written as WebP, which drops what a camera noted in it. It's never an
``artwork`` row: those are everyone's and can be linked. Files are ``<data dir>/visualizer/images/<user id>/<id>.webp``.

**Who may open one** (:func:`readable`): whose it is, and everybody else here while a preset its owner shares uses it.

**How long one stays** (:func:`prune`, an hourly step): as long as a preset, a preset in the recycle bin or one of its
revisions names it, plus a day, so undoing something in an editor finds it again. ``attached_at`` is when it was last known
to be used. Another area that stores references to pictures says so::

    @images.on_used
    def _mine(db: Session, owners: Collection[uuid.UUID]) -> Iterable[uuid.UUID]: ...

Presets name a picture ``asset:<uuid>``. In a file pictures travel inside the document: :func:`take_in` stores them,
:func:`put_in` is the way back, :func:`copy_to` gives somebody a copy of the pictures of a preset they copied.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import io
import os
import threading
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps
from sqlalchemy import Text, cast, event, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, RateLimited, ValidationFailed
from sonara.core.paths import safe_join
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import User, VaultRecycleBin, VaultRevision, VisualizerImage, VisualizerPreset
from sonara.services.library import artwork
from sonara.services.visualizer import catalog, config, documents, presets, tick
from sonara.services.visualizer.accounts import images_dir
from sonara.worker import dispatch

__all__ = [
    "EDGES",
    "MAX_BYTES",
    "MORE_PREVIEWS",
    "Made",
    "copy_to",
    "delete",
    "file_path",
    "for_person",
    "limit",
    "listing",
    "on_used",
    "out",
    "prune",
    "put_in",
    "readable",
    "store",
    "take_in",
    "without_missing",
]

MAX_BYTES = 8 * 1024 * 1024
EDGES = {"texture": 2048, "preview": 640}  # the longest side in pixels
QUALITY = {"texture": 90, "preview": 80}
MORE_PREVIEWS = 50  # a preview per preset, and some that were just uploaded
UNUSED_FOR = timedelta(days=1)
SEEN_EVERY = timedelta(hours=12)  # how often a used one is noted again: not a write per picture and hour
MIME = "image/webp"
# What one becomes in a file when all of them together are too large for it, step by step
_SMALLER = ((2048, 85), (1536, 85), (1280, 82), (1024, 80), (768, 80), (512, 78), (384, 70), (256, 60))
# Making pictures smaller is work for the processor: two exports at once do it, others wait a little or come back later
_SHRINKING = threading.BoundedSemaphore(2)
_SHRINK_WAIT = 20.0  # seconds
# Pictures of one export already made smaller: (picture, longest side) → bytes
Made = dict[tuple[uuid.UUID, int], bytes]
_NAMED = "asset:([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"

Users = Callable[[Session, Collection[uuid.UUID]], Iterable[uuid.UUID]]
_users: dict[str, Users] = {}


def on_used(fn: Users) -> Users:
    """Decorator: ``fn(db, owners)`` gives the pictures its own rows use, of these people."""
    _users[f"{fn.__module__}.{fn.__qualname__}"] = fn
    return fn


def file_path(row: VisualizerImage) -> Path:
    return safe_join(images_dir(), f"{row.user_id}/{row.id}.webp")


def out(row: VisualizerImage) -> dict[str, Any]:
    return {"id": row.id, "asset": f"asset:{row.id}", "kind": row.kind, "url": f"/api/v1/visualizer/images/{row.id}",
            "width": row.width, "height": row.height, "bytes": row.bytes, "used": row.attached_at is not None,
            "created_at": row.created_at}  # fmt: skip


# --- files ----------------------------------------------------------------------------------------------------------------


def _remove_later(db: Session, paths: Iterable[Path]) -> None:
    files = list(paths)

    def remove() -> None:
        for path in files:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    if files:
        dispatch.after_commit(db, remove)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _undo_with(db: Session, row: VisualizerImage) -> None:
    """The file goes again when the row never comes to be: a picture of an import that fails afterwards."""
    path, settled = file_path(row), [False]

    def undo(session: Session, _previous: Any) -> None:
        if not settled[0] and row not in session:
            settled[0] = True
            path.unlink(missing_ok=True)

    dispatch.after_commit(db, lambda: settled.__setitem__(0, True))
    event.listen(db, "after_soft_rollback", undo)


def _webp(image: Image.Image, edge: int, quality: int) -> tuple[bytes, int, int]:
    small = image.copy()
    small.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    small.save(buffer, "WEBP", quality=quality, method=4)
    return buffer.getvalue(), small.width, small.height


def _open(data: bytes, field: str) -> Image.Image:
    """The first picture in it, upright, with nothing but its pixels."""
    try:
        image, _, _ = artwork.open_image(data, smallest=1)  # a strip of colors one pixel high is a texture
    except artwork.InvalidImage as exc:
        said = "isn't a picture Sonara can read (JPEG, PNG, WebP or GIF)"
        if "too large" in str(exc):
            said = "is empty or too large"
        raise ValidationFailed({field: [said]}) from exc
    with contextlib.suppress(Exception):  # a broken EXIF block leaves the picture as it is
        image = ImageOps.exif_transpose(image)
    alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    return image.convert("RGBA" if alpha else "RGB")


# --- keeping ----------------------------------------------------------------------------------------------------------------


def _count(db: Session, user_id: uuid.UUID, kind: str) -> int:
    stmt = select(func.count()).select_from(VisualizerImage)
    return db.scalar(stmt.where(VisualizerImage.user_id == user_id, VisualizerImage.kind == kind)) or 0


def limit(db: Session, kind: str) -> int:
    server = config.settings(db)
    return server.max_images if kind == "texture" else server.max_presets + MORE_PREVIEWS


def _room(db: Session, user_id: uuid.UUID, kind: str) -> None:
    most = limit(db, kind)
    if _count(db, user_id, kind) >= most:
        said = "Pictures for presets are turned off on this server." if not most else (
            f"You can keep {most} pictures. Delete one you no longer need.")  # fmt: skip
        raise Conflict(said, details={"limit": most, "reason": "limit"})


def _same(db: Session, user_id: uuid.UUID, kind: str, digest: str) -> VisualizerImage | None:
    model = VisualizerImage
    stmt = select(model).where(model.user_id == user_id, model.sha256 == digest, model.kind == kind)
    found = db.scalars(stmt.order_by(model.created_at)).first()
    return found if found is not None and file_path(found).is_file() else None


def store(
    db: Session, user: User, data: bytes, kind: str = "texture", *, field: str = "file"
) -> VisualizerImage:
    """Check, rewrite and keep a picture. The same upload is kept once per person and kind. ValidationFailed (``field``) for
    anything that isn't a usable picture, Conflict at the limit."""
    if len(data) > MAX_BYTES:
        raise ValidationFailed({field: [f"is too large: at most {MAX_BYTES // (1024 * 1024)} MB"]})
    digest = hashlib.sha256(data).hexdigest()
    there = _same(db, user.id, kind, digest)
    if there is not None:
        return there
    encoded, width, height = _webp(_open(data, field), EDGES[kind], QUALITY[kind])
    return _add(db, user.id, kind, digest, encoded, width, height)


def _add(db: Session, user_id: uuid.UUID, kind: str, digest: str, data: bytes, width: int, height: int) -> VisualizerImage:  # fmt: skip
    presets.lock_person(db, user_id)
    _room(db, user_id, kind)
    row = VisualizerImage(id=uuid.uuid4(), user_id=user_id, kind=kind, sha256=digest, width=width, height=height,
                          bytes=len(data))  # fmt: skip
    _write(file_path(row), data)
    db.add(row)
    _undo_with(db, row)
    db.flush()
    db.refresh(row)
    return row


def listing(db: Session, user: User, kind: str | None = None) -> dict[str, Any]:
    """The person's pictures, the newest first, with how many they may keep and how much room they take."""
    model = VisualizerImage
    stmt = select(model).where(model.user_id == user.id).order_by(model.created_at.desc(), model.id)
    rows = list(db.scalars(stmt.where(model.kind == kind) if kind else stmt))
    return {
        "items": [out(r) for r in rows],
        "limit": limit(db, "texture"),
        "textures": sum(r.kind == "texture" for r in rows),
        "bytes": sum(r.bytes for r in rows),
    }


def _names(column: Any, ids: Collection[uuid.UUID]) -> Any:
    """Whether a document names one of these pictures."""
    return or_(*(cast(column, Text).contains(f"asset:{i}") for i in ids))


def readable(db: Session, user: User, image_id: uuid.UUID) -> VisualizerImage:
    """A picture this person may open: their own, or one in a preset somebody shares with them. NotFound else."""
    row = db.get(VisualizerImage, image_id)
    if row is not None and row.user_id != user.id:
        model = VisualizerPreset
        uses = or_(
            model.preview_image_id == row.id,
            (model.requirements["images"].as_integer() > 0) & _names(model.document, [row.id]),
        )
        stmt = select(model.id).where(model.user_id == row.user_id, model.visibility == "server", uses)
        if db.scalar(stmt.limit(1)) is None:
            row = None
    if row is None:
        raise NotFound("Picture not found.")
    return row


def delete(db: Session, user: User, image_id: uuid.UUID) -> None:
    """Delete one of the person's pictures. Conflict while a preset of theirs shows it."""
    row = db.get(VisualizerImage, image_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Picture not found.")
    model = VisualizerPreset
    uses = or_(
        model.preview_image_id == row.id, _names(model.document, [row.id]), _names(model.base, [row.id])
    )
    using = list(db.scalars(select(model.name).where(model.user_id == user.id, uses).order_by(model.name)))
    if using and row.kind == "texture":
        more = f" and {len(using) - 1} more" if len(using) > 1 else ""
        raise Conflict(
            f"“{using[0]}”{more} uses this picture. Take it out of the preset first.",
            details={"reason": "in_use", "presets": len(using)},
        )
    path = file_path(row)
    db.delete(row)
    db.flush()
    _remove_later(db, [path])


# --- pictures and documents ---------------------------------------------------------------------------------------------------


def take_in(
    db: Session, user: User, checked: documents.Checked, *, at: str = "document"
) -> documents.Checked:
    """A checked file with its pictures stored as this person's: what may be kept (``presets.create(checked=…)``)."""
    document = checked.document
    inside = document.get("assets") or []
    if not inside:
        return checked
    names: dict[str, str | None] = {}
    for n, picture in enumerate(inside):
        field = f"{at}.assets.{n}.data"
        try:
            data = base64.b64decode(picture["data"], validate=True)
        except (binascii.Error, ValueError) as exc:  # pragma: no cover: ``documents.check`` looked at it
            raise ValidationFailed({field: ["isn't a picture in base64"]}) from exc
        names[picture["id"]] = str(store(db, user, data, field=field).id)
    kept = documents.replace_assets(document, names)
    kept.pop("assets", None)
    return documents.Checked(
        kept, checked.notes, checked.flashing, checked.motion, documents.requirements(kept)
    )


def _rows(db: Session, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, VisualizerImage]:
    if not ids:
        return {}
    return {r.id: r for r in db.scalars(select(VisualizerImage).where(in_values(VisualizerImage.id, ids)))}


def put_in(
    db: Session, document: Mapping[str, Any], *, most: int | None = None, made: Made | None = None
) -> dict[str, Any]:
    """A copy of a stored document as a file: its pictures inside, made smaller when they are too large together (``most``
    bytes, else what a file may hold). One whose file is gone is left out, and so is any beyond what a file may carry.
    ``made``: what this export made smaller already, for documents that name the same pictures. RateLimited when other
    exports keep the server busy."""
    limits = catalog.catalog().limits
    ids = sorted(documents.asset_ids(document), key=str)
    if not ids:
        return dict(document)
    rows, found = _rows(db, ids), {}
    for ident in ids[: limits["assets"]]:
        with contextlib.suppress(OSError):
            if ident in rows:
                found[ident] = file_path(rows[ident]).read_bytes()
    most = most or limits["asset_bytes"]
    if sum(map(len, found.values())) > most:
        found = _smaller(found, most, {} if made is None else made)
    named: dict[str, str | None] = {str(i): None for i in ids}
    named |= {str(i): f"picture-{n}" for n, i in enumerate(found, 1)}
    copy = documents.replace_assets(document, named)
    copy["assets"] = [{"id": named[str(i)], "name": f"Picture {n}", "mime": MIME,
                       "data": base64.b64encode(data).decode()} for n, (i, data) in enumerate(found.items(), 1)]  # fmt: skip
    if not copy["assets"]:
        copy.pop("assets")
    return copy


def _smaller(found: Mapping[uuid.UUID, bytes], most: int, made: Made) -> dict[uuid.UUID, bytes]:
    """The pictures made smaller step by step until together they fit into ``most`` bytes, or as small as the last step
    makes them. A step that would still be far too large by its number of pixels isn't made, and each step starts from
    the one before, so a picture is read once and never made large again."""
    if not _SHRINKING.acquire(timeout=_SHRINK_WAIT):
        raise RateLimited(30, message="Other exports keep the server busy right now. Try again in a moment.")
    try:
        sides = {i: max(_size(data)) for i, data in found.items()}
        opened: dict[uuid.UUID, Image.Image] = {}
        out: dict[uuid.UUID, bytes] = dict(found)
        for n, (edge, quality) in enumerate(_SMALLER):
            # Bytes go roughly with pixels: a step still twice too large by that measure is left out.
            guess = sum(len(data) * min(1.0, edge / max(1, sides[i])) ** 2 for i, data in found.items())
            if guess > 2 * most and n < len(_SMALLER) - 1:
                continue
            out = {}
            for i, data in found.items():
                if (i, edge) not in made:
                    image = opened.get(i) or opened.setdefault(i, _open(data, "document"))
                    image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                    buffer = io.BytesIO()
                    image.save(buffer, "WEBP", quality=quality, method=4)
                    made[(i, edge)] = buffer.getvalue()
                out[i] = made[(i, edge)]
            if sum(map(len, out.values())) <= most:
                break
        return out
    finally:
        _SHRINKING.release()


def _size(data: bytes) -> tuple[int, int]:
    """Width and height from the header alone (the server wrote these files itself)."""
    with Image.open(io.BytesIO(data)) as probe:
        return probe.size


def copy_to(db: Session, user: User, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID | None]:
    """The pictures under this person's name: their own stay as they are, others' are copied. None for one that is gone."""
    rows = _rows(db, ids)
    found: dict[uuid.UUID, uuid.UUID | None] = {}
    for ident in sorted(ids, key=str):
        row = rows.get(ident)
        if row is None:
            found[ident] = None
        elif row.user_id == user.id:
            found[ident] = row.id
        else:
            there = _same(db, user.id, row.kind, row.sha256)
            if there is None:
                try:
                    data = file_path(row).read_bytes()
                except OSError:
                    found[ident] = None
                    continue
                there = _add(db, user.id, row.kind, row.sha256, data, row.width, row.height)
            found[ident] = there.id
    return found


def for_person(db: Session, user: User, document: Mapping[str, Any]) -> dict[str, Any]:
    """A document whose pictures are this person's (copied when they were somebody else's)."""
    ids = documents.asset_ids(document)
    if not ids:
        return dict(document)
    names = copy_to(db, user, ids)
    return documents.replace_assets(document, {str(k): str(v) if v else None for k, v in names.items()})


def without_missing(
    db: Session, user_id: uuid.UUID, document: Mapping[str, Any]
) -> tuple[dict[str, Any], int]:
    """(the document without pictures this person no longer has, how many those were): for something that comes back from a
    recycle bin, a revision or a backup."""
    ids = documents.asset_ids(document)
    gone = ids - {i for i, row in _rows(db, ids).items() if row.user_id == user_id}
    if not gone:
        return dict(document), 0
    return documents.replace_assets(document, {str(i): None for i in gone}), len(gone)


# --- what nothing uses ------------------------------------------------------------------------------------------------------


@on_used
def _in_presets(db: Session, owners: Collection[uuid.UUID]) -> Iterable[uuid.UUID]:
    """In what presets draw, in what was published of installed ones, and their previews."""
    preset = VisualizerPreset
    found = set(db.scalars(select(preset.preview_image_id).where(
        in_values(preset.user_id, owners), preset.preview_image_id.is_not(None))))  # fmt: skip
    for column in (preset.document, preset.base):
        named = func.regexp_matches(cast(column, Text), _NAMED, "g")
        stmt = select(func.array_to_string(named, "")).where(in_values(preset.user_id, owners))
        found |= {uuid.UUID(i) for i in db.scalars(stmt.where(column.is_not(None)))}
    return {i for i in found if i is not None}


@on_used
def _in_the_vault(db: Session, owners: Collection[uuid.UUID]) -> Iterable[uuid.UUID]:
    """In deleted presets that can come back (their entry lists the pictures) and in earlier versions."""
    bin_, revision = VaultRecycleBin, VaultRevision
    kept = select(bin_.relationships["images"]).where(
        bin_.entity_type == "visualizer_preset", bin_.state == "trashed", in_values(bin_.owner_id, owners)
    )
    found = {uuid.UUID(str(i)) for ids in db.scalars(kept) if isinstance(ids, list) for i in ids}
    named = func.regexp_matches(cast(revision.state, Text), _NAMED, "g")
    earlier = select(func.array_to_string(named, "")).where(
        revision.entity_type == "visualizer_preset", in_values(revision.owner_id, owners)
    )
    previews = select(revision.state["preview_image_id"].as_string()).where(
        revision.entity_type == "visualizer_preset", in_values(revision.owner_id, owners)
    )
    found |= {uuid.UUID(i) for i in db.scalars(earlier)}
    return found | {uuid.UUID(i) for i in db.scalars(previews) if i}


def prune(db: Session, now: datetime | None = None, *, most: int = 2000) -> int:
    """Note which pictures are still used, and delete those nothing used for a day (files after the commit)."""
    now, model = now or utcnow(), VisualizerImage
    seen = func.coalesce(model.attached_at, model.created_at)
    stmt = select(model).where(seen < now - SEEN_EVERY).order_by(seen).limit(most)
    rows = list(db.scalars(stmt.with_for_update(skip_locked=True)))
    if not rows:
        return 0
    owners = {r.user_id for r in rows}
    used = {i for users in list(_users.values()) for i in users(db, owners)}
    gone = []
    for row in rows:
        if row.id in used:
            row.attached_at = now
        elif (row.attached_at or row.created_at) < now - UNUSED_FOR:
            gone.append(row)
    for row in gone:
        db.delete(row)
    db.flush()
    _remove_later(db, [file_path(r) for r in gone])
    return len(gone)


@tick.step("images.prune", order=910, always=True)
def _prune(db: Session, now: datetime) -> int:
    return prune(db, now)
