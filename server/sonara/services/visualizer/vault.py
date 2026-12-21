"""Presets and collections in the Vault: earlier versions, the recycle bin, and single ones from a recovery point.

**Earlier versions.** :func:`captured` keeps the state before a change (``vault/revisions``): name, document, who sees it. A
restored version goes through ``presets.update`` or ``collections.update`` like any other change, so it is checked by today's
rules, and what was published of an installed one stays what it is.

**The recycle bin** holds the row. Its pictures stay as long as the entry does (``relationships.images``; ``images.prune``
asks). An installed one whose package was installed again meanwhile comes back as a preset of one's own.

**From a recovery point** the row comes back without the files of its pictures: one that isn't here any more is taken out
of the document, and the answer says so.

Whatever comes back is checked again (:func:`_ready`): documents are other people's data also when they were stored here once.
One that this version can't draw any more doesn't come back halfway: it stays where it is, with a sentence.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, SonaraError
from sonara.models import User, VaultRevision, VisualizerCollection, VisualizerPreset
from sonara.services.vault import revisions
from sonara.services.visualizer import config, documents, images, overrides, presets, refs

__all__ = ["TYPES", "after_bin_restore", "apply", "before_bin_restore", "captured", "relationships", "undo"]

TYPES: dict[str, Any] = {
    "visualizer_preset": VisualizerPreset,
    "visualizer_collection": VisualizerCollection,
}
_DETACHED = {"ref": None, "ref_version": None, "base": None}


def _type_of(table: str) -> str:
    return next(kind for kind, model in TYPES.items() if model.__tablename__ == table)


# --- earlier versions -------------------------------------------------------------------------------------------------------


def captured(
    db: Session, user: User, row: VisualizerPreset | VisualizerCollection, *, summary: str | None = None,
    significant: bool = False,
) -> None:  # fmt: skip
    """Keep what it is now, before it changes. Several quick edits make one revision unless ``significant``."""
    kind = _type_of(row.__tablename__)
    what = "preset" if kind == "visualizer_preset" else "collection"
    revisions.capture(db, entity_type=kind, entity_id=str(row.id), owner_id=row.user_id, actor_id=user.id,
                      source="user", significant=significant, summary=summary or f"Before the {what} changed")  # fmt: skip


def _loaded(model: Any) -> Any:
    def load(db: Session, entity_id: str) -> Any:
        try:
            return db.get(model, uuid.UUID(entity_id))
        except ValueError:
            return None

    return load


def _own_only(user: User) -> ColumnElement[bool]:
    return VaultRevision.owner_id == user.id


def _preset_state(db: Session, row: VisualizerPreset) -> dict[str, Any]:
    del db
    return {"name": row.name, "category": row.category, "document": row.document, "visibility": row.visibility,
            "preview_image_id": str(row.preview_image_id) if row.preview_image_id else None,
            "ref": row.ref, "ref_version": row.ref_version}  # fmt: skip


def _preset_diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What changed, in words and without values: they can be shader text."""
    from sonara.services.visualizer import changes

    old, new = before.get("document") or {}, after.get("document") or {}
    fields: list[dict[str, Any]] = [
        {"field": c["path"], "label": c["label"], "change": c["code"], "before": None, "after": None}
        for c in changes.between(old, new)
    ]
    shown = ("name", "category", "visibility", "ref_version")
    fields += list(revisions.field_diff({k: before.get(k) for k in shown}, {k: after.get(k) for k in shown}))
    return {"fields": fields}


def _restore_preset(
    db: Session, user: User, row: VisualizerPreset, revision: VaultRevision, request: revisions.RestoreRequest
) -> dict[str, Any]:
    del request
    state = revision.state or {}
    owner = db.get(User, row.user_id) or user
    document, gone = images.without_missing(db, row.user_id, state.get("document") or {})
    preview = _their_preview(db, row.user_id, state.get("preview_image_id"))
    changed, notes = presets.update(db, owner, refs.to_row(row.id), version=row.version, document=document,
                                    preview_image_id=preview)  # fmt: skip
    said = [n.message for n in notes]
    if gone:
        said.append(_without(gone))
    return {"entity_id": str(changed.id), "notes": said}


def _without(gone: int) -> str:
    if gone == 1:
        return "A picture it used no longer exists and was left out."
    return f"{gone} pictures it used no longer exist and were left out."


def _their_preview(db: Session, user_id: uuid.UUID, value: Any) -> uuid.UUID | None:
    from sonara.models import VisualizerImage

    try:
        image = db.get(VisualizerImage, uuid.UUID(str(value))) if value else None
    except ValueError:
        return None
    return image.id if image is not None and image.user_id == user_id and image.kind == "preview" else None


def _collection_state(db: Session, row: VisualizerCollection) -> dict[str, Any]:
    del db
    return {"name": row.name, "description": row.description, "config": row.config, "visibility": row.visibility,
            "ref": row.ref, "ref_version": row.ref_version}  # fmt: skip


def _restore_collection(
    db: Session, user: User, row: VisualizerCollection, revision: VaultRevision, request: revisions.RestoreRequest
) -> dict[str, Any]:  # fmt: skip
    from sonara.services.visualizer import collections

    del request
    state = revision.state or {}
    owner = db.get(User, row.user_id) or user
    collections.update(db, owner, row.id, version=row.version, name=state.get("name"), known=True,
                       description=state.get("description"), config=state.get("config"))  # fmt: skip
    return {"entity_id": str(row.id), "notes": []}


# User content, not configuration: nothing in it is a secret, and a homepage in a document is no address with a password
revisions.register(revisions.Kind(
    "visualizer_preset", "Visualizer preset", _loaded(VisualizerPreset), _preset_state, lambda row: row.user_id,
    _own_only, _restore_preset, diff=_preset_diff, scan=False,
    details=lambda state: {"category": state.get("category")},
))  # fmt: skip
revisions.register(revisions.Kind(
    "visualizer_collection", "Visualizer collection", _loaded(VisualizerCollection), _collection_state,
    lambda row: row.user_id, _own_only, _restore_collection, scan=False,
    details=lambda state: {"presets": len((state.get("config") or {}).get("items") or [])},
))  # fmt: skip


# --- the recycle bin --------------------------------------------------------------------------------------------------------


def relationships(db: Session, row: VisualizerPreset | VisualizerCollection) -> dict[str, Any]:
    """What the recycle bin shows about one, and the pictures it still needs."""
    del db
    if isinstance(row, VisualizerCollection):
        return {"presets": len(row.config.get("items") or []), "package": row.ref}
    used = documents.asset_ids(row.document) | (documents.asset_ids(row.base) if row.base else set())
    if row.preview_image_id is not None:
        used.add(row.preview_image_id)
    return {"category": row.category, "package": row.ref, "images": sorted(map(str, used))}


def _fits(db: Session, table: str, owner_id: uuid.UUID) -> None:
    """Conflict when the person has as many as the server allows."""
    from sonara.services.visualizer import collections

    model: Any = TYPES[_type_of(table)]
    is_preset = model is VisualizerPreset
    most = config.settings(db).max_presets if is_preset else collections.MAX
    presets.lock_person(db, owner_id)
    have = db.scalar(select(func.count()).select_from(model).where(model.user_id == owner_id)) or 0
    if have >= most:
        what = "presets" if is_preset else "collections"
        raise Conflict(
            f"You can keep {most} {what}. Delete one you no longer need first.", details={"limit": most, "reason": "limit"}
        )  # fmt: skip


def _detached(db: Session, table: str, row: dict[str, Any]) -> bool:
    """One of a package that is installed again: it comes back as the person's own."""
    model: Any = TYPES[_type_of(table)]
    if not row.get("ref"):
        return False
    taken = select(model.id).where(
        model.user_id == uuid.UUID(str(row["user_id"])), model.ref == row["ref"], model.id != uuid.UUID(str(row["id"]))
    )  # fmt: skip
    if db.scalar(taken.limit(1)) is None:
        return False
    row |= {k: v for k, v in _DETACHED.items() if k in row}
    if "overrides" in row:
        row["overrides"] = None
    return True


def _checked_document(row: dict[str, Any]) -> documents.Checked:
    try:
        return documents.check(row.get("document"))
    except SonaraError as exc:
        fields = list((exc.details or {}).get("fields") or {})[:20]
        raise Conflict("This version of Sonara can't draw this preset any more, so it can't come back.",
                       details={"reason": "invalid_document", "fields": fields}) from exc  # fmt: skip


def _ready(db: Session, snapshot: Any) -> list[str]:
    """A snapshot of one that is gone, made fit to come back. Returns what to say about it."""
    from sonara.services.visualizer import collections

    notes = []
    for row in snapshot.rows("visualizer_presets"):
        owner = uuid.UUID(str(row["user_id"]))
        row["document"], gone = images.without_missing(db, owner, _checked_document(row).document)
        checked = _checked_document(row)
        row |= {"document": checked.document, "flashing": checked.flashing, "motion": checked.motion,
                "requirements": checked.requirements}  # fmt: skip
        if row.get("base"):
            row["base"], _ = images.without_missing(db, owner, row["base"])
            row["overrides"] = overrides.diff(row["base"], row["document"]) or None
        if _their_preview(db, owner, row.get("preview_image_id")) is None:
            row["preview_image_id"] = None
        if gone:
            notes.append(_without(gone))
        if _detached(db, "visualizer_presets", row):
            notes.append("Its package is installed again, so this one came back as a preset of your own.")
    for row in snapshot.rows("visualizer_collections"):
        row["config"] = collections.tolerant(row.get("config")).model_dump(mode="json")
        row["is_rotation_default"] = False
        if _detached(db, "visualizer_collections", row):
            notes.append("Its package is installed again, so this one came back as a collection of your own.")
    return notes


def before_bin_restore(db: Session, entry: Any, snapshot: Any) -> None:
    if entry.owner_id is not None:
        _fits(db, snapshot.root_table, entry.owner_id)
    _ready(db, snapshot)


def after_bin_restore(db: Session, entry: Any, row: Any, actor: User | None) -> None:
    del entry, actor
    _told(db, row)


def _told(db: Session, row: Any) -> None:
    if isinstance(row, VisualizerPreset):
        presets.told(db, row.user_id, "presets", preset_ref=refs.to_row(row.id), version=row.version)
    else:
        presets.told(db, row.user_id, "collections", collection_id=row.id, version=row.version)


# --- single ones from a recovery point --------------------------------------------------------------------------------------

_CONTENT = {
    "visualizer_presets": ("name", "description", "author", "license", "category", "tags", "document", "flashing", "motion",
                           "requirements", "source_format", "source_text"),
    "visualizer_collections": ("name", "description", "config"),
}  # fmt: skip


def apply(
    db: Session, live: Any, snapshot: Any, *, exists_here: bool, action: str, restore_id: uuid.UUID
) -> dict[str, Any]:
    """Put one back (``vault/restore_apply.apply_entity``; doesn't commit). One that is there: ``use_backup`` gives it the
    backup's content, the other choices leave it. Who sees it stays as it is now, and a copy is private."""
    from sonara.services.vault import restore_apply, rowgraph

    table = snapshot.root_table
    model = TYPES[_type_of(table)]
    root = snapshot.rows(table)[0]
    entity_id = uuid.UUID(str(root["id"]))
    if exists_here and action not in ("copy", "use_backup"):
        return {"outcome": "kept_current"}
    try:
        notes = _ready(db, snapshot)
        if not exists_here or action == "copy":
            _fits(db, table, uuid.UUID(str(root["user_id"])))
    except Conflict as exc:
        return {"outcome": "failed", "reason": exc.message}
    said = {"notes": notes} if notes else {}
    if exists_here and action == "use_backup":
        row = db.get(model, entity_id, with_for_update=True, populate_existing=True)
        if row is None:
            return {"outcome": "failed", "reason": "It was deleted while this ran."}
        before = restore_apply.only_rows(rowgraph._connection(db), table, [str(entity_id)])
        safety = rowgraph.store(db, before, owner_kind="restore_safety", owner_id=restore_id,
                                entity_type=_type_of(table), entity_id=str(entity_id))  # fmt: skip
        changed = _content(db, row, root)
        return {"outcome": "replaced", "live_id": str(entity_id), "safety_snapshot_id": str(safety.id),
                "overwritten": len(changed), **said}  # fmt: skip
    copy = action == "copy"
    root["visibility"] = "private"  # who saw it once isn't a backup's to say
    if copy:
        root |= {k: v for k, v in {**_DETACHED, "overrides": None}.items() if k in root}
    fixes = restore_apply.fix_dangling(live, snapshot)
    if not snapshot.rows(table):
        return {"outcome": "skipped", "reason": "What it belongs to (its owner) no longer exists."}
    result = rowgraph.restore(db, snapshot, mode="copy" if copy else "same_ids", conflicts="skip")
    new_id = result.id_map.get(str(entity_id), str(entity_id)) if copy else str(entity_id)
    db.expire_all()
    row = db.get(model, uuid.UUID(new_id))
    if row is None:
        return {"outcome": "failed", "reason": "It couldn't be put back."}
    _told(db, row)
    return {"outcome": "copied" if copy else "restored", "live_id": new_id, "inserted": result.inserted,
            "relinked": result.relinked, **fixes, **said}  # fmt: skip


def _content(db: Session, row: Any, old: dict[str, Any]) -> list[str]:
    """Give one that is there the content of ``old`` (a row of a snapshot). Returns what changed."""
    names = [n for n in _CONTENT[row.__tablename__] if n in old and old[n] != getattr(row, n)]
    for name in names:
        setattr(row, name, old[name])
    if names:
        if isinstance(row, VisualizerPreset) and row.base is not None:
            row.overrides = overrides.diff(row.base, row.document) or None
        row.version += 1  # an open editor learns that it's another one now
        db.flush()
        db.refresh(row)
        _told(db, row)
    return names


def undo(db: Session, snapshot_row: Any) -> dict[str, Any]:
    """Undo :func:`apply` for one that was there: its content as before."""
    from sonara.services.vault import rowgraph

    entity_id = str(snapshot_row.entity_id)
    model = TYPES[snapshot_row.entity_type]
    row = db.get(model, uuid.UUID(entity_id), with_for_update=True, populate_existing=True)
    if row is None:
        return {"entity_id": entity_id, "outcome": "skipped", "reason": "It was deleted since."}
    changed = _content(db, row, rowgraph.load(snapshot_row).rows(model.__tablename__)[0])
    return {"entity_id": entity_id, "changed": len(changed)}
