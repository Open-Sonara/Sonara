"""The look a Blend shares (Phase 44, spec §59.33): a preset, a collection or where colors come from, for everybody in it.

**Who sets it**: whoever may change the Blend's settings (``configure``: the owner, and administrators while the owner lets
them), in an open Blend, as with the Blend's other settings. **What it is**: a rule's action with only ``preset``,
``collection``, ``palette`` and ``colors``, of what everybody here can see (built-in presets, and presets and collections
shared with the server). **Who sees it**: every member who plays from the Blend (its context, or the playlist they keep it
in), when none of their own rules says what to show; it comes before their rotation, the presets of their devices and the
default (``picking``). **Who chose it** is said as the Blend says people (``blend.naming``): "you", their name, "a
participant" for somebody who isn't named, "a former participant". Everybody can turn it off for themselves, and on again.

People who aren't in the Blend get 404 here, as everywhere in Blends.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import (
    Blend,
    BlendMember,
    User,
    VisualizerBlendTheme,
    VisualizerBlendThemeOff,
    VisualizerCollection,
)
from sonara.services.blend import access, config, naming
from sonara.services.visualizer import collections, preferences, presets, rules

__all__ = ["Shared", "Using", "clear", "for_moment", "look", "put", "set_off", "who_set"]

_ALLOWED = frozenset({"preset", "collection", "palette", "colors"})
ENDED = ("archived", "expired")  # a Blend's look is shared while it's open (also while it's paused)


@dataclass(slots=True)
class Shared:
    """What a member sees of it. ``action`` None: the Blend shares nothing. ``problem``: why it can't be shown to them
    (``missing``: its preset or collection is gone or no longer shared; ``category``: they switched off its kind; ``ended``:
    the Blend is archived or has ended, and its look comes back when it's restored).
    ``set_by``: as ``naming.attribution`` (None: nobody is recorded). ``can_change``: they may set it."""

    action: dict[str, Any] | None
    then: str | None
    preset: presets.Brief | None
    collection: str | None
    problem: str | None
    set_by: dict[str, Any] | None
    updated_at: datetime | None
    off: bool
    can_change: bool


def _plain(action: rules.Action) -> dict[str, Any]:
    return action.model_dump(mode="json", exclude_none=True, exclude_defaults=True)


def _read(row: VisualizerBlendTheme | None) -> rules.Action | None:
    if row is None:
        return None
    try:
        return rules.read_action(row.action)
    except ValidationFailed:  # written by an older or newer server: as if nothing were shared
        return None


def who_set(db: Session, blend: Blend, viewer: User, member_id: uuid.UUID | None) -> dict[str, Any] | None:
    """``{member_id, name, color, you}`` as the Blend names people to this viewer (``naming.attribution``: no id for
    somebody who isn't named)."""
    return naming.attribution(naming.people(db, blend, viewer), member_id)


def _off(db: Session, blend_id: uuid.UUID, user: User) -> bool:
    model = VisualizerBlendThemeOff
    return (
        db.scalar(select(model.blend_id).where(model.blend_id == blend_id, model.user_id == user.id))
        is not None
    )


def look(db: Session, user: User, blend_id: uuid.UUID) -> Shared:
    """NotFound for somebody who isn't in the Blend."""
    blend, granted = access.get_blend(db, user, blend_id)
    row = db.get(VisualizerBlendTheme, blend.id)
    action, off = _read(row), _off(db, blend.id, user)
    if row is None or action is None:
        return Shared(None, None, None, None, None, None, None, off, granted.configure)
    brief = presets.brief(db, user, [action.preset]).get(action.preset) if action.preset else None
    title = None
    if action.collection is not None:
        model = VisualizerCollection
        title = db.scalar(select(model.name).where(model.id == action.collection, collections.visible(user)))
    problem = None
    if blend.status in ENDED:
        problem = "ended"
    elif (action.preset and brief is None) or (action.collection and title is None):
        problem = "missing"
    elif brief is not None and brief.category in preferences.get(db, user).disabled_categories:
        problem = "category"
    return Shared(
        _plain(action), rules.then(action, brief.name if brief else None, title), brief, title, problem,
        who_set(db, blend, user, row.set_by_member_id), row.updated_at, off, granted.configure,
    )  # fmt: skip


def _check(db: Session, user: User, raw: Mapping[str, Any]) -> rules.Action:
    """A preset, a collection or colors, of what everybody can see. ValidationFailed with the field else."""
    extra = sorted(set(raw) - _ALLOWED)
    if extra:
        raise ValidationFailed(
            {f"action.{k}": ["a Blend shares a preset, a collection or colors, nothing else"] for k in extra}
        )
    action = rules.read_action(dict(raw))
    if action.preset is not None:
        found = presets.readable(db, user, action.preset, field="action.preset")
        if found.row is not None and found.row.visibility != "server":
            raise ValidationFailed({"action.preset": ["is only yours: share it with the server first, so everybody in "
                                                       "the Blend can see it"]})  # fmt: skip
    if action.collection is not None:
        seen = collections.find(db, user, action.collection)
        if seen is None:
            raise ValidationFailed({"action.collection": ["there is no such collection"]})
        if seen.row.visibility != "server":
            raise ValidationFailed({"action.collection": ["is only yours: share it with the server first, so everybody "
                                                           "in the Blend can see it"]})  # fmt: skip
    return action


def _tell(db: Session, blend: Blend) -> None:
    """Everybody's pages and players ask again. The event names no Blend: keys with ``visualizer:read`` get it too, and they
    don't follow what happens in people's Blends (the ``blend`` channel is for sessions only)."""
    for user_id in access.user_ids(db, blend.id):
        presets.told(db, user_id, "rules")


def put(db: Session, user: User, blend_id: uuid.UUID, *, action: Mapping[str, Any]) -> Blend:
    """Share this look, or another one. Forbidden for somebody who may not change the Blend's settings, BlendArchived
    while it's archived or ended."""
    blend, granted = access.get_blend(db, user, blend_id, "configure", lock=True)
    plain = _plain(_check(db, user, action))
    row = db.get(VisualizerBlendTheme, blend.id)
    if row is None:
        db.add(VisualizerBlendTheme(blend_id=blend.id, action=plain, set_by_member_id=granted.member_id))
    else:
        row.action, row.set_by_member_id = plain, granted.member_id
    db.flush()
    _tell(db, blend)
    return blend


def clear(db: Session, user: User, blend_id: uuid.UUID) -> Blend:
    """Share nothing any more. NotFound when nothing is shared."""
    blend, _ = access.get_blend(db, user, blend_id, "configure", lock=True)
    row = db.get(VisualizerBlendTheme, blend.id)
    if row is None:
        raise NotFound("This Blend shares no look.")
    db.delete(row)
    db.flush()
    _tell(db, blend)
    return blend


def set_off(db: Session, user: User, blend_id: uuid.UUID, *, off: bool) -> None:
    """Turn the shared look off for yourself, or on again (also in an archived Blend: it's your own choice)."""
    blend, _ = access.get_blend(db, user, blend_id)
    there = db.get(VisualizerBlendThemeOff, (blend.id, user.id))
    if off and there is None:
        db.add(VisualizerBlendThemeOff(blend_id=blend.id, user_id=user.id))
    elif not off and there is not None:
        db.delete(there)
    db.flush()
    presets.told(db, user.id, "rules")


# --- while a song plays ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Using:
    """The look of the Blend a song is played from, for one member."""

    blend: Blend
    action: rules.Action
    set_by: dict[str, Any] | None


def _blends_of(db: Session, user: User, context: tuple[str, str]) -> list[uuid.UUID]:
    """The Blends a song is played from that this person is in: the Blend itself, or the playlist they keep it in."""
    kind, value = context
    try:
        ident = uuid.UUID(value)
    except ValueError:
        return []
    mine = (BlendMember.user_id == user.id, BlendMember.status == "active")
    if kind == "blend":
        found = db.scalar(select(BlendMember.blend_id).where(BlendMember.blend_id == ident, *mine))
        return [found] if found is not None else []
    if kind == "playlist":
        return list(db.scalars(select(BlendMember.blend_id).where(BlendMember.playlist_id == ident, *mine)))
    return []


def for_moment(db: Session, user: User, context: tuple[str, str] | None) -> Using | None:
    """What a Blend shares with this person now, unless they turned it off. None: nothing."""
    if context is None or not user.is_active or not config.enabled(db):
        return None
    for blend_id in _blends_of(db, user, context):
        row = db.get(VisualizerBlendTheme, blend_id)
        action = _read(row)
        if row is None or action is None or _off(db, blend_id, user):
            continue
        blend = db.get(Blend, blend_id)
        if blend is not None and blend.status not in ENDED:
            return Using(blend, action, who_set(db, blend, user, row.set_by_member_id))
    return None
