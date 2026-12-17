"""The collection core: create, list, get, change, pause, resume, archive, restore and delete collection definitions
(§51.26, §51.49). Nothing here touches media: deleting a collection removes the definition, its requirements and
shares (history rows stay, unlinked); recordings, playlists, favorites and listening history are never affected.

The core calls each builder's seams after a change (no-ops until they're built):

* ``requirements.on_definition_changed(db, collection, created=…)`` — rebuild requirements (B1);
* ``monitoring.check_collection_mode(db, user, collection, mode)`` — may this collection be monitored (B2);
* ``acquire.check_collection_mode(db, user, collection, mode)`` — may it use this acquisition mode (B3);
* ``profiles.get_visible(db, user, profile_id)`` — a profile the user may apply (B2);
* ``lifecycle.on_archived`` / ``on_deleting`` (B5).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, literal, or_, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, Forbidden, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.timeutil import utcnow
from sonara.models import Collection, User
from sonara.models.collections import ACQUISITION_MODES, COLLECTION_STATES, MONITORING_MODES
from sonara.services.collections import access, definitions, events, history
from sonara.services.collections.base import require_enabled, settings

Scope = Literal["all", "mine", "personal", "shared", "system"]
StateFilter = Literal["active", "paused", "archived", "current", "all"]
Sort = Literal["name", "updated", "completion"]
EDITABLE = ("name", "description", "definition", "artwork_url")
MANAGED = ("profile_id", "monitoring", "acquisition_mode")


def completion(collection: Collection) -> float | None:
    """Satisfied / eligible, as a percentage, or None ("Not applicable") when nothing is eligible (§51.13)."""
    if collection.eligible_count <= 0:
        return None
    return round(collection.satisfied_count * 100.0 / collection.eligible_count, 2)


def _profile(db: Session, user: User, profile_id: uuid.UUID | None) -> uuid.UUID | None:
    if profile_id is None:
        return None
    from sonara.services.collections import profiles

    return profiles.get_visible(db, user, profile_id).id


def _check_modes(db: Session, user: User, collection: Collection, monitoring: str | None,
                 acquisition_mode: str | None) -> None:  # fmt: skip
    if monitoring is not None:
        if monitoring not in MONITORING_MODES:
            raise ValidationFailed({"monitoring": [f"one of {', '.join(MONITORING_MODES)}"]})
        if monitoring != "disabled":
            from sonara.services.collections import monitoring as monitoring_service

            monitoring_service.check_collection_mode(db, user, collection, monitoring)
    if acquisition_mode is not None:
        if acquisition_mode not in ACQUISITION_MODES:
            raise ValidationFailed({"acquisition_mode": [f"one of {', '.join(ACQUISITION_MODES)}"]})
        if acquisition_mode != "disabled":
            from sonara.services.collections import acquire

            acquire.check_collection_mode(db, user, collection, acquisition_mode)


def create(db: Session, user: User, *, kind: str, name: str, description: str | None = None,
           scope: str = "personal", definition: dict[str, Any] | None = None, profile_id: uuid.UUID | None = None,
           monitoring: str = "disabled", acquisition_mode: str = "disabled", artwork_url: str | None = None,
           origin: str = "user", needs_review: bool = False, state: str = "active") -> Collection:  # fmt: skip
    """A new collection owned by ``user`` (``scope`` personal) or by the server (``system``, needs
    ``collections.manage``). Sharing turns a personal collection into a shared one (``sharing``)."""
    cfg = require_enabled(db)
    if scope not in ("personal", "system"):
        raise ValidationFailed({"scope": ["personal or system (share a collection to make it shared)"]})
    if scope == "system" and not user.has_permission("collections.manage"):
        raise Forbidden("Only collection managers can create system collections.",
                        details={"missing": ["collections.manage"]})  # fmt: skip
    if state not in COLLECTION_STATES:
        raise ValidationFailed({"state": [f"one of {', '.join(COLLECTION_STATES)}"]})
    if scope == "personal":
        count = (
            db.scalar(select(func.count()).select_from(Collection).where(Collection.owner_id == user.id)) or 0
        )
        if count >= cfg.max_collections_per_user:
            raise Conflict(f"You can have at most {cfg.max_collections_per_user} collections.",
                           details={"limit": "max_collections_per_user"})  # fmt: skip
    title = (name or "").strip()[:200]
    if not title:
        raise ValidationFailed({"name": ["enter a name"]})
    checked = definitions.validate(db, kind, definition)
    collection = Collection(owner_id=None if scope == "system" else user.id, created_by_id=user.id, scope=scope,
                            kind=kind, name=title, description=(description or "").strip()[:5000] or None,
                            artwork_url=artwork_url, definition=checked.definition, monitoring="disabled",
                            acquisition_mode="disabled", state=state, state_changed_at=utcnow(), origin=origin,
                            needs_review=needs_review, **checked.subject)  # fmt: skip
    collection.profile_id = _profile(db, user, profile_id)
    db.add(collection)
    db.flush()
    _check_modes(db, user, collection, monitoring, acquisition_mode)
    collection.monitoring, collection.acquisition_mode = monitoring, acquisition_mode
    db.flush()
    history.record(db, collection, "created", actor_id=user.id, details={"kind": kind, "origin": origin})
    events.emit(db, "collection.created", collection, {"name": collection.name, "kind": kind, "scope": scope,
                                                        "origin": origin})  # fmt: skip
    events.publish(db, collection, "collection.updated", {"change": "created"})
    from sonara.services.collections import requirements

    requirements.on_definition_changed(db, collection, created=True)
    return collection


def _uuid(value: object) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def _when(value: object) -> datetime:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def _ratio(collection: Collection) -> float:
    """The completion ratio the list sorts by (not-applicable collections last)."""
    if collection.eligible_count <= 0:
        return 2.0
    return collection.satisfied_count * 1.0 / collection.eligible_count


@dataclass(slots=True)
class Page:
    items: list[tuple[Collection, str]]
    next_cursor: str | None


def list_page(db: Session, user: User, *, scope: Scope = "all", state: StateFilter = "current", kind: str | None = None,
              q: str | None = None, sort: Sort = "name", limit: int = 50, cursor: str | None = None) -> Page:  # fmt: skip
    """Collections the user can see, with their access level. ``state`` ``current`` means active and paused;
    ``mine`` lists the user's own (personal and shared). Sorted by name, by last change (newest first) or by
    completion (lowest first; not-applicable last); keyset cursors."""
    stmt = select(Collection).where(access.visible(user))
    if scope == "mine":
        stmt = stmt.where(Collection.owner_id == user.id)
    elif scope in ("personal", "shared", "system"):
        stmt = stmt.where(Collection.scope == scope)
    if state == "current":
        stmt = stmt.where(Collection.state.in_(("active", "paused")))
    elif state != "all":
        stmt = stmt.where(Collection.state == state)
    if kind:
        stmt = stmt.where(Collection.kind == kind)
    if q and q.strip():
        needle = q.strip().replace("\\", "").replace("%", "").replace("_", " ")[:100]
        stmt = stmt.where(
            or_(Collection.name.ilike(f"%{needle}%"), Collection.description.ilike(f"%{needle}%"))
        )
    rows: list[Collection]
    if sort == "updated":
        stmt = stmt.order_by(Collection.updated_at.desc(), Collection.id.desc())
        if cursor:
            at, ident = decode_cursor(cursor, 2)
            stmt = stmt.where(tuple_(Collection.updated_at, Collection.id) < tuple_(_when(at), _uuid(ident)))
        rows = list(db.scalars(stmt.limit(limit + 1)))
        last = rows[limit - 1] if len(rows) > limit else None
        nxt = encode_cursor([last.updated_at.isoformat(), str(last.id)]) if last else None
    elif sort == "completion":
        ratio = func.coalesce(
            Collection.satisfied_count * 1.0 / func.nullif(Collection.eligible_count, 0), 2.0
        )
        stmt = stmt.order_by(ratio, Collection.id)
        if cursor:
            value, ident = decode_cursor(cursor, 2)
            stmt = stmt.where(tuple_(ratio, Collection.id) > tuple_(literal(float(value)), _uuid(ident)))
        rows = list(db.scalars(stmt.limit(limit + 1)))
        last = rows[limit - 1] if len(rows) > limit else None
        nxt = encode_cursor([_ratio(last), str(last.id)]) if last else None
    else:
        stmt = stmt.order_by(func.lower(Collection.name), Collection.id)
        if cursor:
            name, ident = decode_cursor(cursor, 2)
            stmt = stmt.where(
                tuple_(func.lower(Collection.name), Collection.id) > tuple_(literal(str(name)), _uuid(ident))
            )
        rows = list(db.scalars(stmt.limit(limit + 1)))
        last = rows[limit - 1] if len(rows) > limit else None
        nxt = encode_cursor([last.name.lower(), str(last.id)]) if last else None
    rows = rows[:limit]
    return Page([(c, access.access(db, user, c) or "view") for c in rows], nxt)


def update(db: Session, user: User, collection: Collection, level: str, fields: dict[str, Any]) -> Collection:
    """Change a collection (only the fields given). The definition, name, description and artwork need ``edit``;
    the profile, monitoring and acquisition mode need ``manage``. Archived collections are restored first."""
    require_enabled(db)
    if collection.state == "archived":
        raise Conflict("Restore the collection before changing it.", details={"state": "archived"})
    if any(k in fields for k in MANAGED) and not access.can_manage(level):
        raise Forbidden("Only the collection's owner or a collection manager can change its monitoring, acquisition "
                        "or profile.", details={"access": level})  # fmt: skip
    changed: list[str] = []
    if "name" in fields and fields["name"] is not None:
        title = str(fields["name"]).strip()[:200]
        if not title:
            raise ValidationFailed({"name": ["enter a name"]})
        if title != collection.name:
            collection.name = title
            changed.append("name")
    if "description" in fields:
        text = (str(fields["description"] or "").strip()[:5000]) or None
        if text != collection.description:
            collection.description = text
            changed.append("description")
    if "artwork_url" in fields and fields["artwork_url"] != collection.artwork_url:
        collection.artwork_url = fields["artwork_url"]
        changed.append("artwork_url")
    definition_changed = False
    if "definition" in fields and fields["definition"] is not None:
        checked = definitions.validate(db, collection.kind, fields["definition"])
        if checked.definition != collection.definition:
            collection.definition = checked.definition
            for column, value in checked.subject.items():
                setattr(collection, column, value)
            changed.append("definition")
            definition_changed = True
    if "profile_id" in fields:
        profile_id = _profile(db, user, fields["profile_id"])
        if profile_id != collection.profile_id:
            collection.profile_id = profile_id
            changed.append("profile_id")
    monitoring = fields.get("monitoring")
    acquisition_mode = fields.get("acquisition_mode")
    _check_modes(db, user, collection, monitoring if monitoring != collection.monitoring else None,
                 acquisition_mode if acquisition_mode != collection.acquisition_mode else None)  # fmt: skip
    if monitoring is not None and monitoring != collection.monitoring:
        collection.monitoring = monitoring
        changed.append("monitoring")
    if acquisition_mode is not None and acquisition_mode != collection.acquisition_mode:
        collection.acquisition_mode = acquisition_mode
        changed.append("acquisition_mode")
    if not changed:
        return collection
    collection.updated_at = utcnow()
    db.flush()
    _changed(db, user, collection, "updated", changed)
    if definition_changed:
        from sonara.services.collections import requirements

        requirements.on_definition_changed(db, collection, created=False)
    elif "profile_id" in changed:
        from sonara.services.collections import completeness, requirements

        # the profile decides the quality wanted (Phase 36): owned recordings are judged again at once
        requirements.satisfy(db, collection)
        completeness.recompute(db, collection)
    return collection


def _changed(db: Session, user: User | None, collection: Collection, action: str, changed: list[str]) -> None:
    history.record(db, collection, action, actor_id=user.id if user else None, details={"changed": changed})
    events.emit(db, "collection.updated", collection, {"name": collection.name, "changed": changed})
    events.publish(db, collection, "collection.updated", {"change": action, "changed": changed})


def _set_state(db: Session, user: User, collection: Collection, state: str, *, allowed_from: tuple[str, ...],
               action: str) -> Collection:  # fmt: skip
    if collection.state == state:
        return collection
    if collection.state not in allowed_from:
        raise Conflict(
            f"A collection that is {collection.state} can't be {action}.", details={"state": collection.state}
        )
    collection.state, collection.state_changed_at = state, utcnow()
    db.flush()
    return collection


def pause(db: Session, user: User, collection: Collection) -> Collection:
    """Pause monitoring and automatic work (requirements stay; nothing is acquired or refreshed for it)."""
    if collection.state == "paused":
        return collection
    _set_state(db, user, collection, "paused", allowed_from=("active",), action="paused")
    _changed(db, user, collection, "paused", ["state"])
    return collection


def resume(db: Session, user: User, collection: Collection) -> Collection:
    if collection.state == "active":
        return collection
    _set_state(db, user, collection, "active", allowed_from=("paused",), action="resumed")
    _changed(db, user, collection, "resumed", ["state"])
    return collection


def archive(db: Session, user: User, collection: Collection) -> Collection:
    """Archive: monitoring stops, nothing is acquired for it, it leaves the default lists. Recordings stay."""
    if collection.state == "archived":
        return collection
    _set_state(db, user, collection, "archived", allowed_from=("active", "paused"), action="archived")
    history.record(db, collection, "archived", actor_id=user.id)
    events.emit(db, "collection.archived", collection, {"name": collection.name})
    events.publish(db, collection, "collection.updated", {"change": "archived", "changed": ["state"]})
    from sonara.services.collections import lifecycle

    lifecycle.on_archived(db, collection)
    return collection


def restore(db: Session, user: User, collection: Collection) -> Collection:
    """Bring an archived collection back (active; monitoring as it was set)."""
    if collection.state != "archived":
        return collection
    require_enabled(db)
    _set_state(db, user, collection, "active", allowed_from=("archived",), action="restored")
    _changed(db, user, collection, "restored", ["state"])
    return collection


def transfer(
    db: Session, collection: Collection, new_owner: User, *, actor: User | None = None
) -> Collection:
    """Give a collection to someone else (Sonara Blend: the Blend it was made for has a new owner). Its recordings,
    shares and history stay; the new owner's own share ends, since they own it now.

    Nothing starts in the new owner's name: monitoring and acquisition are turned off until they choose, and a profile
    of the old owner's doesn't come along. The limit of collections per person isn't applied (nobody asked them), and
    system collections have no owner to change."""
    from sonara.models import CollectionProfile, CollectionShare

    if collection.scope == "system":
        raise Conflict("Collections for everyone don't belong to anyone.", details={"scope": "system"})
    if collection.owner_id == new_owner.id:
        return collection
    from sonara.services.collections import lifecycle, requirements

    lifecycle.on_transferred(db, collection)
    for share in db.scalars(select(CollectionShare).where(CollectionShare.collection_id == collection.id,
                                                          CollectionShare.user_id == new_owner.id)):  # fmt: skip
        db.delete(share)
    db.flush()
    left = db.scalar(
        select(func.count())
        .select_from(CollectionShare)
        .where(CollectionShare.collection_id == collection.id)
    )
    collection.owner_id, collection.created_by_id = new_owner.id, new_owner.id
    collection.scope = "shared" if left else "personal"
    collection.monitoring, collection.acquisition_mode = "disabled", "disabled"
    profile = db.get(CollectionProfile, collection.profile_id) if collection.profile_id else None
    if profile is not None and profile.scope != "system":
        collection.profile_id = None
    collection.updated_at = utcnow()
    db.flush()
    _changed(db, actor, collection, "updated", ["owner", "monitoring", "acquisition_mode"])
    requirements.on_definition_changed(db, collection, created=False)
    return collection


def delete(db: Session, user: User, collection: Collection) -> dict[str, Any]:
    """Delete the definition (its requirements and shares go with it; history stays, unlinked). Media is never
    touched: a cleanup of recordings is a separate, previewed action (``lifecycle``). Returns what was removed."""
    from sonara.models import CollectionRequirement
    from sonara.services.collections import lifecycle
    from sonara.services.vault import recycle

    requirements = db.scalar(select(func.count()).select_from(CollectionRequirement)
                             .where(CollectionRequirement.collection_id == collection.id)) or 0  # fmt: skip
    recycle.bin_delete(
        db, "collection", collection, actor_id=user.id
    )  # Phase 40: restorable until it expires
    lifecycle.on_deleting(db, collection)
    history.record(db, collection, "deleted", actor_id=user.id, details={"kind": collection.kind,
                                                                         "requirements": requirements})  # fmt: skip
    events.publish(db, collection, "collection.updated", {"change": "deleted"})
    name = collection.name
    db.delete(collection)
    db.flush()
    return {"name": name, "requirements_removed": int(requirements), "media_removed": 0}


def stats_out(collection: Collection) -> dict[str, Any]:
    """The cached statistics as the API shows them (the completeness service keeps them current)."""
    return {"eligible": collection.eligible_count, "satisfied": collection.satisfied_count,
            "owned": collection.owned_count, "playable": collection.playable_count,
            "quality_ok": collection.quality_ok_count, "replicated": collection.replicated_count,
            "unverified": collection.unverified_count, "missing": collection.missing_count,
            "excluded": collection.excluded_count, "completion": completion(collection),
            "provisional": collection.provisional, "extra": dict(collection.stats or {}),
            "computed_at": collection.stats_at.isoformat() if collection.stats_at else None}  # fmt: skip


def configured(db: Session) -> dict[str, Any]:
    """What the web app needs to know about the server's Collections switches (no limits or weights)."""
    cfg = settings(db)
    return {"enabled": cfg.enabled, "monitoring_enabled": cfg.monitoring_enabled,
            "auto_acquire_enabled": cfg.auto_acquire_enabled, "enrollment_enabled": cfg.enrollment_enabled,
            "max_collections_per_user": cfg.max_collections_per_user}  # fmt: skip
