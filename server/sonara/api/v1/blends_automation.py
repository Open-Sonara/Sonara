"""Sonara Blend (Phase 42), notifications and extensions (builder BA): ``GET/PUT /blends/{id}/notifications``,
``GET/PUT /blends/digest``, ``GET /blends/extensions`` and ``GET /blends/{id}/extensions``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sonara.api.blend_common import BlendUser, blends_router
from sonara.api.deps import DB
from sonara.core.errors import NotFound
from sonara.models import BlendMember, User
from sonara.schemas.blend_automation import BlendDigestIn, BlendNotificationsIn
from sonara.services import notifications
from sonara.services.blend import access, extensions, notify

router = blends_router()


# --- before the routes with an id -----------------------------------------------------------------------------------


@router.get("/digest")
def blends_digest(db: DB, user: BlendUser) -> dict[str, Any]:
    """Whether you get Blend notifications at once or as one per Blend and day or week."""
    return notify.digest_choice(db, user)


@router.put("/digest")
def blends_digest_set(body: BlendDigestIn, db: DB, user: BlendUser) -> dict[str, Any]:
    """Choose (null: the server's default). Invitations, messages, endings, problems and ownership always come at
    once; while digests are off on the server, everything does."""
    notifications.set_frequency(db, user, notify.CATEGORY, body.frequency)
    return notify.digest_choice(db, user)


@router.get("/extensions")
def blends_extensions(db: DB, user: BlendUser) -> dict[str, Any]:
    """What enabled modules offer for Blends. Those of the kind ``taste_profile`` are ``personal``: you turn them on for
    yourself (``modules`` in your Blend preferences; ``on``), everything else is chosen in a Blend's settings."""
    return extensions.listing(db, user)


# --- one Blend ------------------------------------------------------------------------------------------------------


def _mine(db: DB, user: User, blend_id: uuid.UUID) -> BlendMember:
    access.get_blend(db, user, blend_id, "view")
    member = access.member_of(db, blend_id, user)
    if member is None:
        raise NotFound("This Blend doesn't exist or you're not in it.")
    return member


@router.get("/{blend_id}/notifications")
def blend_notifications(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """What you chose to hear about this Blend; nobody else sees it. A kind that is null follows your preferences
    (``defaults``)."""
    return notify.choices(db, _mine(db, user, blend_id))


@router.put("/{blend_id}/notifications")
def blend_notifications_set(
    blend_id: uuid.UUID, body: BlendNotificationsIn, db: DB, user: BlendUser
) -> dict[str, Any]:
    """Mute this Blend, or turn kinds on and off for it (also while it's archived)."""
    member = _mine(db, user, blend_id)
    notify.choose(db, member, muted=body.muted, kinds=body.kinds)
    return notify.choices(db, member)


@router.get("/{blend_id}/extensions")
def blend_extensions(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """The extensions this Blend uses, whether each can be used now, and whether Sonara's own way was used instead for
    the playlist as it is (``failed``). Settings and reasons only for people who may configure the Blend."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    return extensions.used(db, blend, configure=granted.configure)
