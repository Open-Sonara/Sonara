"""B5 (experience): sharing collection definitions (§51.30). Like Flow's workflow shares: a personal collection shared
with people or roles becomes ``shared``; ``view`` is read-only, ``edit`` collaborative; system collections aren't
shared (managers manage them). Sharing never transfers media, the owner's listening data, priorities or decisions.
Demo guests are refused (``public_sharing``).

What a person it's shared with sees is the definition (name, description, artwork, the artist, release and
recording references with their public catalog ids, monitoring profile, exclusions) and the library-wide state of
those recordings. They need ``collections.use`` to open it; the list says when someone lacks it. People named in a
new share get a notification (category ``collections``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, NotFound
from sonara.models import Collection, CollectionShare, Role, User
from sonara.services.collections import events, history

MAX_SHARES = 100


def _can_use(user: User | None) -> bool:
    return user is not None and (
        user.has_permission("collections.use") or user.has_permission("collections.manage")
    )


def shares(db: Session, user: User, collection: Collection) -> list[dict[str, Any]]:
    """``GET /collections/{id}/shares``: ``[{user_id | role, name, access, can_use}]``."""
    del user
    out: list[dict[str, Any]] = []
    for share in db.scalars(select(CollectionShare).where(CollectionShare.collection_id == collection.id)
                            .order_by(CollectionShare.created_at, CollectionShare.id)):  # fmt: skip
        if share.user_id is not None:
            person = db.get(User, share.user_id)
            out.append({"user_id": str(share.user_id), "role": None, "access": share.access,
                        "name": (person.display_name or person.username) if person else None,
                        "can_use": _can_use(person)})  # fmt: skip
        else:
            role = db.scalar(select(Role).where(Role.code == share.role_code))
            out.append({"user_id": None, "role": share.role_code, "access": share.access,
                        "name": role.name if role else share.role_code, "can_use": None})  # fmt: skip
    return out


def set_shares(
    db: Session, user: User, collection: Collection, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """``PUT /collections/{id}/shares``: replace the shares (``[{user_id | role, access}]``, at most 100)."""
    from sonara.services import demo

    demo.refuse(user, "public_sharing")
    if collection.scope == "system":
        raise Conflict("Collections for everyone aren't shared; people with collections.manage manage them.",
                       details={"scope": "system"})  # fmt: skip
    if collection.state == "archived":
        raise Conflict("Restore the collection before sharing it.", details={"state": "archived"})
    if len(items) > MAX_SHARES:
        raise BadRequest(f"A collection can be shared at most {MAX_SHARES} times.")
    before = {(s.user_id, s.role_code): s.access for s in db.scalars(
        select(CollectionShare).where(CollectionShare.collection_id == collection.id))}  # fmt: skip
    rows: list[CollectionShare] = []
    seen: set[str] = set()
    for item in items:
        level = item.get("access")
        if level not in ("view", "edit"):
            raise BadRequest("Each share is view (read-only) or edit (collaborative).")
        user_id, role = item.get("user_id"), item.get("role")
        if (user_id is None) == (role is None):
            raise BadRequest("Each share names a person or a role.")
        if user_id is not None:
            target = db.get(User, uuid.UUID(str(user_id)))
            if target is None or target.kind != "person" or not target.is_active:
                raise NotFound("A person to share with doesn't exist.")
            if target.id == collection.owner_id:
                continue
            key = f"u:{target.id}"
            row = CollectionShare(collection_id=collection.id, user_id=target.id, access=level)
        else:
            if db.scalar(select(Role.id).where(Role.code == str(role))) is None:
                raise NotFound(f"There's no role {role}.")
            key = f"r:{role}"
            row = CollectionShare(collection_id=collection.id, role_code=str(role), access=level)
        if key not in seen:
            seen.add(key)
            rows.append(row)
    for old in db.scalars(select(CollectionShare).where(CollectionShare.collection_id == collection.id)):
        db.delete(old)
    db.flush()
    db.add_all(rows)
    if rows and collection.scope == "personal":
        collection.scope = "shared"
    elif not rows and collection.scope == "shared":
        collection.scope = "personal"
    db.flush()
    after = {(r.user_id, r.role_code): r.access for r in rows}
    if after != before:
        history.record(db, collection, "shared", actor_id=user.id,
                       details={"people": sum(1 for r in rows if r.user_id), "roles": sum(1 for r in rows if r.role_code),
                                "scope": collection.scope})  # fmt: skip
        events.publish(db, collection, "collection.updated", {"change": "shared", "changed": ["shares"]})
        _notify_new(db, user, collection, [r for r in rows if r.user_id and (r.user_id, None) not in before])
    return shares(db, user, collection)


def share_with_group(
    db: Session, collection: Collection, wanted: Mapping[uuid.UUID, str], managed: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Keep a collection shared with a group that changes (the people in a Sonara Blend): ``wanted`` maps each person
    to ``view`` or ``edit``; ``managed`` are the people earlier calls shared it with. Those of them who aren't wanted
    anymore lose their share. Shares the owner made stay as they are, also for someone in the group. Returns who it is
    shared with through the group now (the next call's ``managed``).

    It also works on archived collections (people who left must lose their access), tells nobody, and adds no more than
    :data:`MAX_SHARES` shares in all. The caller decides who may be in ``wanted``."""
    db.execute(select(Collection.id).where(Collection.id == collection.id).with_for_update())
    rows = list(db.scalars(select(CollectionShare).where(CollectionShare.collection_id == collection.id)
                           .execution_options(populate_existing=True)))  # fmt: skip
    by_person = {r.user_id: r for r in rows if r.user_id is not None}
    before, now = set(managed), set()
    count, changed = len(rows), False
    for user_id in before - set(wanted):
        share = by_person.pop(user_id, None)
        if share is not None:
            db.delete(share)
            count, changed = count - 1, True
    for user_id, level in sorted(wanted.items(), key=lambda item: str(item[0])):
        if user_id == collection.owner_id or collection.scope == "system":
            continue
        share = by_person.get(user_id)
        if share is None:
            if count >= MAX_SHARES:
                continue
            db.add(CollectionShare(collection_id=collection.id, user_id=user_id, access=level))
            count, changed = count + 1, True
        elif user_id not in before:
            continue  # the owner shared it with them
        elif share.access != level:
            share.access, changed = level, True
        now.add(user_id)
    if not changed:
        return now
    if collection.scope != "system":
        collection.scope = "shared" if count else "personal"
    db.flush()
    history.record(db, collection, "shared", details={"people": len(now), "scope": collection.scope})
    events.publish(db, collection, "collection.updated", {"change": "shared", "changed": ["shares"]})
    return now


def _notify_new(db: Session, user: User, collection: Collection, added: list[CollectionShare]) -> None:
    from sonara.services import notifications

    who = user.display_name or user.username
    for share in added:
        assert share.user_id is not None
        notifications.notify(db, share.user_id, "collections", f"{who} shared a collection with you",
                             f"“{collection.name}” ({'you can edit it' if share.access == 'edit' else 'view only'}).",
                             data={"kind": "collection_shared", "collection_id": str(collection.id)},
                             group_key=f"collection-share:{collection.id}", instant=True)  # fmt: skip
