"""A Blend's cover (decisions §11.5; builder BL): job kind ``artwork`` (key ``artwork:<blend id>``).

``blends.artwork`` says what kind of cover it is (``config.ArtworkConfig``) and ``blends.artwork_id`` is the picture:

* ``auto``: the website's mosaic of the playlist's covers, made in the browser for each person. No picture here.
* ``generated``: one of the built-in layouts (``cover.LAYOUTS``), or a module's cover when the Blend uses such an extension.
* ``template``: a design (``blend_artwork_designs``): a ``blend_artwork`` template somebody saved and the Blend got a copy of.
* ``uploaded``: a picture somebody sent. Nothing here ever draws over it.

**One picture for everybody.** A generated cover is the same file for all participants, so it only shows what all of them may
see: albums and artists that no participant's library restrictions hide (:func:`_for_everyone`), and the initials and colors
of people who share attribution and aren't anonymous. Everyone else is only counted ("+2"). When someone leaves or turns that
off, the old picture goes at once, before the new one is drawn (:func:`_forget`).

**Drawn when it changes.** ``artwork.inputs_hash`` is what the cover was drawn from; :func:`refresh` compares and starts a job only
when the cover would look different. Pictures that nothing uses anymore are deleted with their files: ids lead to a picture
without asking who wants it (``GET /artwork/{id}``), so an old cover with someone's initials mustn't stay.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import io
import itertools
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageOps
from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.paths import safe_join
from sonara.db.base import Base
from sonara.models import (
    Album,
    Artist,
    Artwork,
    Blend,
    BlendArtworkDesign,
    BlendEntry,
    BlendJob,
    Genre,
    Playlist,
    Track,
    TrackArtist,
    TrackGenre,
    User,
)
from sonara.services.blend import access, config, cover, jobs, naming, registry, service, signals
from sonara.services.library import artwork as images
from sonara.worker import dispatch

logger = logging.getLogger("sonara.blend.artwork")

__all__ = [
    "LAYOUT_LABELS",
    "MAX_DESIGNS",
    "check",
    "choose",
    "delete_design",
    "design_of",
    "design_out",
    "designs",
    "discard",
    "drawing",
    "preview",
    "refresh",
    "save_design",
    "state",
    "upload",
]

DRAWN = ("generated", "template")
LAYOUT_LABELS: dict[str, registry.Label] = {
    "mosaic": registry.Label("Album covers", "Up to four covers from the playlist."),
    "initials": registry.Label("Initials", "The initials of everyone who shares their name in the Blend."),
    "artists": registry.Label("Artists", "Up to four artists from the playlist."),
    "gradient": registry.Label("Colors", "The colors of the playlist's covers and the name."),
}
assert set(LAYOUT_LABELS) == set(cover.LAYOUTS)
MAX_DESIGNS = 50  # of one person
LOOK_AT = 60  # albums and artists of the playlist, from the top, until enough of them are for everyone
STORED_AS = "blend_artwork"  # a content type no storage rule knows: these pictures stay in the artwork folder
MAX_EDGE = 1600  # of an uploaded picture
ROUNDS = 4  # how often a job starts over when the Blend changes while it draws


# --- what a cover is made from --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """A cover to draw. ``digest`` covers everything it depends on, also what a module is asked with."""

    drawing: cover.Drawing
    digest: str
    ask_module: bool


def design_of(db: Session, blend: Blend, settings: config.ArtworkConfig | None = None) -> cover.Design | None:
    """What the Blend's cover is drawn by (None: it isn't drawn)."""
    settings = settings or config.load(blend).artwork
    if settings.mode not in DRAWN:
        return None
    if settings.mode == "template":
        row = _copy(db, blend.id, settings.template_id)
        if row is not None:
            with contextlib.suppress(ValueError):  # made by a newer Sonara: the layout instead
                return cover.Design.model_validate(row.design)
    return cover.LAYOUTS[settings.layout]


def _copy(db: Session, blend_id: uuid.UUID, design_id: uuid.UUID | None) -> BlendArtworkDesign | None:
    """The Blend's own copy of a design."""
    row = db.get(BlendArtworkDesign, design_id) if design_id is not None else None
    return row if row is not None and row.blend_id == blend_id else None


def _people(db: Session, blend: Blend) -> tuple[tuple[tuple[str, int], ...], int]:
    """Who can be shown by their initials, and how many more take part (viewers don't)."""
    there = [p for p in naming.people(db, blend).present.values() if p.role != "viewer"]
    named = [(cover.initials(p.name), p.color) for p in there if p.name]
    return tuple(named), len(there) - len(named)


def _for_everyone(db: Session, blend: Blend, model: type[Album] | type[Artist], ids: list[uuid.UUID]) -> set[uuid.UUID]:  # fmt: skip
    """Those of these albums or artists that every participant may see."""
    from sonara.services import restrictions

    left = set(ids)
    users = select(User).where(
        User.id.in_([m.user_id for m in access.members(db, blend.id) if m.user_id is not None])
    )
    for user in db.scalars(users).all():
        if not left:
            break
        if restrictions.of(user).active:
            with jobs.as_person(db, user):
                left &= set(db.scalars(select(model.id).where(model.id.in_(left))))
    return left


def _pictures(db: Session, blend: Blend, model: type[Album] | type[Artist]) -> list[Artwork]:
    """The covers of the playlist's albums, or the pictures of its artists, from its first track on."""
    first = func.min(BlendEntry.position).label("first")
    query = (
        select(model.id, model.artwork_id, first)
        .select_from(BlendEntry)
        .join(Track, Track.id == BlendEntry.track_id)
        .where(
            BlendEntry.snapshot_id == blend.current_snapshot_id,
            BlendEntry.removed_at.is_(None),
            model.artwork_id.is_not(None),
        )
        .group_by(model.id, model.artwork_id)
        .order_by(first, model.id)
        .limit(LOOK_AT)
    )
    if model is Album:
        query = query.join(Album, Album.id == Track.album_id)
    else:
        query = query.join(TrackArtist, (TrackArtist.track_id == Track.id) & (TrackArtist.role == "primary")).join(
            Artist, Artist.id == TrackArtist.artist_id
        )  # fmt: skip
    rows = db.execute(query).all()
    allowed = _for_everyone(db, blend, model, [row[0] for row in rows])
    ids = list(dict.fromkeys(row[1] for row in rows if row[0] in allowed))[: cover.MAX_TILES]
    found = {a.id: a for a in db.scalars(select(Artwork).where(Artwork.id.in_(ids)))}
    return [found[i] for i in ids if i in found]


def _genre(db: Session, blend: Blend) -> str | None:
    """The genre most of the playlist's tracks have."""
    count = func.count(BlendEntry.track_id.distinct()).label(
        "tracks"
    )  # several sources may name the same genre
    return db.scalar(
        select(Genre.name)
        .select_from(BlendEntry)
        .join(TrackGenre, TrackGenre.track_id == BlendEntry.track_id)
        .join(Genre, Genre.id == TrackGenre.genre_id)
        .where(BlendEntry.snapshot_id == blend.current_snapshot_id, BlendEntry.removed_at.is_(None))
        .group_by(Genre.id, Genre.name)
        .order_by(count.desc(), Genre.name)
        .limit(1)
    )


def _parts(db: Session, blend: Blend, design: cover.Design) -> cover.Parts:
    """What the Blend has for this design: only what it needs is read."""
    needs = {*design.sources, design.gradient.source}
    covers = _pictures(db, blend, Album) if "covers" in needs else []
    artists = _pictures(db, blend, Artist) if "artists" in needs else []
    people, others = _people(db, blend) if needs & {"initials", "participants"} else ((), 0)
    vivid = [str((a.dominant_colors or {}).get("vivid") or "") for a in covers[:3]]
    return cover.Parts(
        title=blend.name,
        covers=[a.sha256.hex() for a in covers],
        artists=[a.sha256.hex() for a in artists],
        people=people,
        others=others,
        cover_colors=[c for c in vivid if len(c) == 7],
        genre=_genre(db, blend) if needs & {"genre", "covers"} else None,
    )


def drawing(db: Session, blend: Blend) -> Plan | None:
    """What the cover should look like now (None: it isn't drawn). Reads only what the design needs."""
    settings = config.load(blend)
    design = design_of(db, blend, settings.artwork)
    if design is None:
        return None
    drawn = cover.compose(design, _parts(db, blend, design), show_title=settings.artwork.show_title)
    chosen = (
        _cover_extensions(db, blend) if settings.artwork.mode == "generated" else []
    )  # a design is drawn as it is
    digest = drawn.digest()
    if chosen:  # a module may draw it: once for each playlist
        more = json.dumps([digest, chosen, str(blend.current_snapshot_id)], sort_keys=True)
        digest = hashlib.sha256(more.encode()).hexdigest()
    return Plan(drawn, digest, bool(chosen))


def _cover_extensions(db: Session, blend: Blend) -> list[dict[str, Any]]:
    """The Blend's choices of cover extensions (kind ``artwork``) that can be asked now. Others (a strategy, a rule…)
    don't draw covers, so they don't make it drawn again with each playlist."""
    if not config.load(blend).rules.extensions:
        return []
    from sonara.services.blend import extensions

    return [
        choice.model_dump(mode="json")
        for choice, extension, problem in extensions.chosen(db, blend)
        if extension is not None and extension.kind == "artwork" and problem is None
    ]


PREVIEW_EDGE = 480  # pixels of a preview's side


def preview(
    db: Session,
    blend: Blend,
    *,
    actor: User,
    layout: str | None = None,
    show_title: bool | None = None,
    design_id: uuid.UUID | None = None,
) -> bytes:
    """A small PNG of what Sonara would draw with these choices, before they're saved (``configure`` was checked): one of
    ``actor``'s designs, a built-in ``layout``, else what the Blend has chosen. It's the picture everybody would get (only
    what every participant may see, initials only of people with a visible name). Nothing is stored, and no module is
    asked: a module's cover is drawn by the job."""
    settings = config.load(blend).artwork
    if design_id is not None:
        try:
            design = cover.Design.model_validate(_own(db, actor, design_id).design)
        except ValueError as exc:  # made by a newer Sonara
            raise ValidationFailed(
                {"design_id": ["This design can't be drawn by this version of Sonara."]}
            ) from exc
    elif layout is not None:
        if layout not in cover.LAYOUTS:
            raise ValidationFailed({"layout": [f"one of {', '.join(cover.LAYOUTS)}"]})
        design = cover.LAYOUTS[layout]
    else:
        design = design_of(db, blend, settings) or cover.LAYOUTS[settings.layout]
    title = settings.show_title if show_title is None else show_title
    drawn = cover.compose(design, _parts(db, blend, design), show_title=title)
    image = Image.open(io.BytesIO(cover.draw(drawn, functools.partial(_open, db))))
    image.thumbnail((PREVIEW_EDGE, PREVIEW_EDGE))
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()


# --- drawing it -----------------------------------------------------------------------------------------------------


def refresh(db: Session, blend: Blend, *, force: bool = False) -> BlendJob | None:
    """Draw the cover again if what it shows changed (a job; None: nothing to do, or the cover is an upload or the
    automatic mosaic)."""
    from sonara.services.vault import recovery_mode

    settings = config.load(blend).artwork
    if settings.mode not in DRAWN:
        return None
    if not force and blend.artwork_id is not None and settings.inputs_hash is not None:
        plan = drawing(db, blend)
        if plan is not None and plan.digest == settings.inputs_hash:
            return None
    job, _ = jobs.create_or_get(
        db,
        "artwork",
        blend_id=blend.id,
        job_key=f"artwork:{blend.id}",
        params={"force": True} if force else None,
        enqueue=not recovery_mode.is_active(db),  # after a whole server came back: once it's in use again
    )
    if force and not job.params.get("force"):
        job.params = {**job.params, "force": True}
    return job


@jobs.handler("artwork")
def run(ctx: jobs.JobContext) -> dict[str, Any]:
    force = bool(ctx.params.get("force"))
    for attempt in itertools.count():
        if attempt == ROUNDS:
            ctx.retry("The Blend kept changing while its cover was drawn.")
        ctx.checkpoint()  # nothing is locked while pictures are read or a module draws
        blend = ctx.blend
        ctx.db.refresh(blend)
        plan = drawing(ctx.db, blend)
        if plan is None:
            return {"drawn": False}
        drawn = blend.artwork_id is not None and config.load(blend).artwork.inputs_hash == plan.digest
        if drawn and not force:
            return {"drawn": False}
        data, warnings = _make(ctx, blend, plan)
        blend = ctx.lock_blend()
        now = drawing(ctx.db, blend)
        if now is None:
            return {"drawn": False}
        if now.digest == plan.digest:  # still what it should show
            row = images.store_image(ctx.db, data, source="generated", content_type=STORED_AS)
            _put(ctx.db, blend, row.id, inputs_hash=plan.digest)
            return {"drawn": True, "warnings": warnings}
    raise AssertionError  # count() doesn't end


def _make(ctx: jobs.JobContext, blend: Blend, plan: Plan) -> tuple[bytes, list[str]]:
    """The picture: a module's, when the Blend uses such an extension and it answers, else Sonara's own."""
    warnings: list[str] = []
    if plan.ask_module:
        from sonara.services.blend import extensions

        ctx.checkpoint()
        for answer in extensions.run(
            ctx.db, blend, "artwork", {"size": cover.SIZE, "colors": list(plan.drawing.colors)}
        ):
            if answer.data is not None:
                return bytes(answer.data), warnings
            if answer.warning:
                warnings.append(answer.warning)
    return cover.draw(plan.drawing, functools.partial(_open, ctx.db)), warnings


def _open(db: Session, sha256: str) -> Image.Image | None:
    """A picture of the library by its content (None: its file is missing or broken)."""
    row = db.scalar(select(Artwork).where(Artwork.sha256 == bytes.fromhex(sha256)))
    if row is None:
        return None
    try:
        path, _ = images.resolve_file(row, 512, db=db)
        return images.open_image(path.read_bytes())[0]
    except (OSError, images.InvalidImage):
        logger.info("a picture for a Blend cover can't be read", extra={"artwork_id": str(row.id)})
        return None


# --- keeping it -----------------------------------------------------------------------------------------------------


def _put(db: Session, blend: Blend, artwork_id: uuid.UUID | None, *, inputs_hash: str | None = None) -> None:
    """Make this the Blend's cover, tell its participants' pages, and delete the one before."""
    before = blend.artwork_id
    blend.artwork = {**(blend.artwork or {}), "inputs_hash": inputs_hash}
    blend.artwork_id = artwork_id
    db.flush()
    if before != artwork_id:
        signals.send(db, blend, "updated", fields=("cover",))
        discard(db, before)


def _uses(artwork_id: uuid.UUID) -> list[Any]:
    """Whether anything shows this picture: one condition for every column that points at ``artwork``."""
    return [
        exists(select(column.table.c[column.name]).where(column == artwork_id))
        for table in Base.metadata.tables.values()
        for column in table.columns
        if any(key.column.table is Artwork.__table__ for key in column.foreign_keys)
    ]


def discard(db: Session, artwork_id: uuid.UUID | None) -> bool:
    """Delete a cover that a Blend had, with its files, unless something else shows it too."""
    row = db.get(Artwork, artwork_id) if artwork_id is not None else None
    if row is None or row.source not in ("generated", "user") or row.storage_location_id is not None:
        return False
    if any(db.scalar(select(use)) for use in _uses(row.id)):
        return False
    folder = images.artwork_dir()
    names = [
        row.storage_path,
        *(images.thumbnail_relative_path(row.storage_path, s) for s in row.thumbnail_sizes),
    ]
    paths = [safe_join(folder, name) for name in names]

    def remove() -> None:
        for path in paths:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    db.delete(row)
    db.flush()
    dispatch.after_commit(db, remove)
    return True


def _forget(db: Session, blend: Blend) -> None:
    """Someone who may be on the cover isn't to be seen there anymore: it goes now, not when the new one is drawn. Kept
    playlists that show it go back to the covers of their tracks."""
    settings = config.load(blend).artwork
    if blend.artwork_id is None or settings.mode not in DRAWN:
        return
    plan = drawing(db, blend)
    if plan is None or plan.digest == settings.inputs_hash:
        return
    design = plan.drawing.design
    if "initials" not in design.sources and design.gradient.source != "participants":
        return
    db.execute(
        update(Playlist)
        .where(Playlist.kind == "blend", Playlist.artwork_id == blend.artwork_id)
        .values(artwork_id=None)
    )
    _put(db, blend, None)


# --- choosing one ---------------------------------------------------------------------------------------------------


def check(db: Session, blend: Blend | None, settings: config.ArtworkConfig) -> None:
    """ValidationFailed for a cover the Blend (None: a new one) can't have: an upload that isn't there, a design that isn't
    its own. Called whenever its settings change (``service.update_settings``, ``service.create``)."""
    if settings.mode == "uploaded":
        row = db.get(Artwork, blend.artwork_id) if blend is not None and blend.artwork_id else None
        if row is None or row.source != "user":
            raise ValidationFailed({"artwork.mode": ["Upload a picture to use one."]})
    if settings.mode == "template" and (blend is None or _copy(db, blend.id, settings.template_id) is None):
        raise ValidationFailed({"artwork.template_id": ["Choose one of your designs for this Blend first."]})


def choose(
    db: Session,
    blend: Blend,
    *,
    actor: User,
    granted: access.Access,
    mode: str | None = None,
    layout: str | None = None,
    show_title: bool | None = None,
    design_id: uuid.UUID | None = None,
) -> None:
    """Change what the cover is (the Blend's row is locked, ``granted.configure`` was checked). ``design_id``: one of the
    person's own designs; the Blend gets a copy, so changing or deleting theirs later doesn't change its cover."""
    changes: dict[str, Any] = {}
    if design_id is not None:
        if mode not in (None, "template"):
            raise ValidationFailed({"design_id": ["A design goes with the mode template."]})
        mode, changes["template_id"] = "template", str(_adopt(db, blend, actor, design_id).id)
    for name, value in (("mode", mode), ("layout", layout), ("show_title", show_title)):
        if value is not None:
            changes[name] = value
    if changes:
        service.update_settings(db, blend, {"artwork": changes}, actor=actor, granted=granted)


def _adopt(db: Session, blend: Blend, actor: User, design_id: uuid.UUID) -> BlendArtworkDesign:
    """The Blend's copy of somebody's design (it has at most one; the same again changes nothing)."""
    mine = _own(db, actor, design_id)
    there = db.scalar(select(BlendArtworkDesign).where(BlendArtworkDesign.blend_id == blend.id))
    if there is not None:
        if (there.name, there.description, there.design) == (mine.name, mine.description, mine.design):
            return there
        db.delete(there)
        db.flush()
    row = BlendArtworkDesign(
        blend_id=blend.id, name=mine.name, description=mine.description, design=mine.design, ref=mine.ref
    )
    db.add(row)
    db.flush()
    return row


def upload(db: Session, blend: Blend, data: bytes, *, actor: User, granted: access.Access) -> None:
    """Use a picture somebody sent as the cover. It is drawn again here: turned upright, at most 1600 pixels, without
    what cameras write into files (where it was taken)."""
    try:
        image = ImageOps.exif_transpose(images.open_image(data)[0])
    except images.InvalidImage as exc:
        raise ValidationFailed(
            {"file": ["Choose a JPEG, PNG, WebP or GIF picture of at least 16 pixels and at most 20 MB."]}
        ) from exc
    image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
    clear = "A" in image.getbands() or "transparency" in image.info
    out = io.BytesIO()
    if clear:
        Image.frombytes("RGBA", image.size, image.convert("RGBA").tobytes()).save(out, "PNG", optimize=True)
    else:
        Image.frombytes("RGB", image.size, image.convert("RGB").tobytes()).save(out, "JPEG", quality=90)
    row = images.store_image(db, out.getvalue(), source="user", content_type=STORED_AS)
    before = blend.artwork_id
    if before == row.id and config.load(blend).artwork.mode == "uploaded":
        return
    if row.source != "user":  # the same picture is in the library already
        raise Conflict("This picture is a cover in your library already. Upload a different one.")
    blend.artwork_id = row.id
    blend.artwork = {**(blend.artwork or {}), "inputs_hash": None}
    db.flush()
    if not service.update_settings(
        db, blend, {"artwork": {"mode": "uploaded"}}, actor=actor, granted=granted
    ):
        signals.send(db, blend, "updated", actor_id=actor.id, fields=("cover",))  # another upload
    discard(db, before)


# --- people's designs -----------------------------------------------------------------------------------------------


def designs(db: Session, user: User) -> list[BlendArtworkDesign]:
    """The person's own designs, by name."""
    return list(
        db.scalars(
            select(BlendArtworkDesign)
            .where(BlendArtworkDesign.user_id == user.id)
            .order_by(func.lower(BlendArtworkDesign.name), BlendArtworkDesign.id)
        )
    )


def _own(db: Session, user: User, design_id: uuid.UUID) -> BlendArtworkDesign:
    row = db.get(BlendArtworkDesign, design_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Design not found.")
    return row


def save_design(
    db: Session, user: User, content: Any, *, name: str | None = None, ref: str | None = None
) -> BlendArtworkDesign:
    """Keep a cover design (a ``blend_artwork`` file, or the content of a template of that kind) for the person's
    Blends. ``ref``: the template it came from."""
    own_name, description, design = cover.parse(content)
    count = db.scalar(
        select(func.count()).select_from(BlendArtworkDesign).where(BlendArtworkDesign.user_id == user.id)
    )
    if (count or 0) >= MAX_DESIGNS:
        raise Conflict(f"You can keep up to {MAX_DESIGNS} cover designs. Delete one you don't need.")
    row = BlendArtworkDesign(
        user_id=user.id, name=(name or own_name)[:100], description=description, ref=ref,
        design=design.model_dump(mode="json"),
    )  # fmt: skip
    db.add(row)
    db.flush()
    return row


def delete_design(db: Session, user: User, design_id: uuid.UUID) -> None:
    """Blends that use it have their own copy."""
    db.delete(_own(db, user, design_id))
    db.flush()


def design_out(row: BlendArtworkDesign) -> dict[str, Any]:
    try:
        content = cover.portable(row.name, row.description, cover.Design.model_validate(row.design))
    except ValueError:  # a newer Sonara wrote it
        content = None
    return {"id": str(row.id), "name": row.name, "description": row.description, "template_id": row.ref,
            "content": content, "created_at": row.created_at}  # fmt: skip


def state(db: Session, blend: Blend) -> dict[str, Any]:
    """For the cover's page: what it is and whether it's being drawn. ``title_drawn``: whether the name can be written on
    it (the font has Latin and Cyrillic letters)."""
    settings = config.load(blend).artwork
    job = jobs.active(db, f"artwork:{blend.id}")
    copy = _copy(db, blend.id, settings.template_id) if settings.mode == "template" else None
    last = db.scalar(
        select(BlendJob)
        .where(BlendJob.blend_id == blend.id, BlendJob.kind == "artwork")
        .order_by(BlendJob.created_at.desc(), BlendJob.id.desc())
        .limit(1)
    )
    failed = job is None and last is not None and last.status == "failed" and blend.artwork_id is None
    return {
        "mode": settings.mode,
        "layout": settings.layout,
        "show_title": settings.show_title,
        "design": {"name": copy.name, "description": copy.description} if copy is not None else None,
        "state": "drawing" if job is not None else "failed" if failed else "ready",
        "title_drawn": bool(cover.drawable(blend.name)),
        "layouts": [
            {"id": k, "label": v.label, "description": v.description} for k, v in LAYOUT_LABELS.items()
        ],
    }


# --- when it changes ------------------------------------------------------------------------------------------------


@signals.on("member_left", "member_removed", "consent_changed", order=60)
def _fewer(db: Session, blend: Blend, data: signals.Signal) -> None:
    _forget(db, blend)
    refresh(db, blend)


@signals.on("member_joined", "generated", "playlist_changed", "restored", order=60)
def _changed(db: Session, blend: Blend, data: signals.Signal) -> None:
    refresh(db, blend)


@signals.on("updated", order=60)
def _updated(db: Session, blend: Blend, data: signals.Updated) -> None:
    if (
        "artwork" in data.fields
        and config.load(blend).artwork.mode == "auto"
        and blend.artwork_id is not None
    ):
        _put(db, blend, None)
    if {"artwork", "name", "rules"} & set(data.fields):
        refresh(db, blend)


@signals.on("deleted", order=60)
def _deleted(db: Session, blend: Blend, data: signals.Deleted) -> None:
    """A drawn cover goes with the Blend (one that comes back from the recycle bin draws its own again); an upload comes
    back with it."""
    before = blend.artwork_id
    row = db.get(Artwork, before) if before is not None else None
    if row is not None and row.source == "generated":
        blend.artwork_id = None
        db.flush()
        discard(db, before)
