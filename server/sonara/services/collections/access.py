"""Who may see and change a collection (§51.30, §51.48).

Access levels, strongest first: ``owner``, ``manage``, ``edit``, ``view``.

* **Personal** collections: only their owner (with ``collections.use``; an owner who lost it can still view).
  Personal collections stay private: nobody else sees them, managers included.
* **Shared** collections (a personal collection with shares): the owner; the people and roles it's shared with get
  ``view`` (read-only) or ``edit`` (collaborative) and need ``collections.use``; ``collections.manage`` manages them.
* **System** collections (administrator-managed, no owner): everyone with ``collections.use`` views them;
  ``collections.manage`` manages them.

``edit`` changes the definition and requirements. ``manage`` (owner or manager) also changes monitoring, the
acquisition mode, the profile, sharing, and archives or deletes. Acting on a collection never grants anything else:
acquisition still needs ``acquisition.request`` and goes through the acquisition engine's own checks.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound
from sonara.models import Collection, CollectionShare, User

Level = Literal["owner", "manage", "edit", "view"]
Need = Literal["view", "edit", "manage"]
_RANK = {"view": 1, "edit": 2, "manage": 3, "owner": 4}


def access(db: Session, user: User, collection: Collection) -> Level | None:
    """The user's access to a collection, or None (they can't see it)."""
    uses = user.has_permission("collections.use")
    manages = user.has_permission("collections.manage")
    if collection.scope == "system":
        if manages:
            return "manage"
        return "view" if uses else None
    if collection.owner_id == user.id:
        return "owner" if uses else "view"
    if collection.scope == "personal":
        return None
    if manages:
        return "manage"
    if not uses:
        return None
    rows = db.scalars(select(CollectionShare.access).where(
        CollectionShare.collection_id == collection.id,
        or_(CollectionShare.user_id == user.id, CollectionShare.role_code.in_(user.role_codes))))  # fmt: skip
    best = max(rows, key=lambda a: _RANK.get(a, 0), default=None)
    return best if best in ("view", "edit") else None  # type: ignore[return-value]


def can_view(level: str | None) -> bool:
    return level is not None


def can_edit(level: str | None) -> bool:
    return level in ("owner", "manage", "edit")


def can_manage(level: str | None) -> bool:
    return level in ("owner", "manage")


def allows(level: str | None, need: Need) -> bool:
    return {"view": can_view, "edit": can_edit, "manage": can_manage}[need](level)


def get_collection(
    db: Session, user: User, collection_id: uuid.UUID, need: Need = "view"
) -> tuple[Collection, Level]:
    """The collection and the user's level; 404 when they can't see it, 403 when they can see but not do ``need``."""
    collection = db.get(Collection, collection_id)
    level = access(db, user, collection) if collection is not None else None
    if collection is None or level is None:
        raise NotFound("Collection not found.")
    if not allows(level, need):
        raise Forbidden("You can't do that with this collection.", details={"access": level})
    return collection, level


def visible(user: User) -> Any:
    """A WHERE clause for the collections the user can see (listing)."""
    clauses: list[Any] = [Collection.owner_id == user.id]
    if user.has_permission("collections.use") or user.has_permission("collections.manage"):
        clauses.append(Collection.scope == "system")
    if user.has_permission("collections.manage"):
        clauses.append(Collection.scope == "shared")
    elif user.has_permission("collections.use"):
        shared = select(CollectionShare.collection_id).where(
            or_(CollectionShare.user_id == user.id, CollectionShare.role_code.in_(user.role_codes)))  # fmt: skip
        clauses.append((Collection.scope == "shared") & Collection.id.in_(shared))
    return or_(*clauses)


def visible_user_ids(db: Session, collection: Collection) -> list[uuid.UUID]:
    """People who get a collection's real-time events: the owner and the people it's shared with by name (role shares
    and system collections reach people through a refetch, not a push)."""
    ids: list[uuid.UUID] = [collection.owner_id] if collection.owner_id else []
    if collection.scope == "shared":
        shared = select(CollectionShare.user_id).where(
            CollectionShare.collection_id == collection.id, CollectionShare.user_id.isnot(None)
        )
        ids += [uid for uid in db.scalars(shared) if uid is not None]
    return list(dict.fromkeys(ids))
