"""Blend notifications (category ``blend``, decisions §13): the category's rules for ``notifications.notify``
(``notifications.CATEGORY_HOOKS``). Builder BA adds the kinds' texts, the sender and the digest.

A notification's ``data`` is ``{"event": kind, "blend_id": id, …}`` with ids, counts and days only (never ``kind``: the
website routes that to Sonara Flow). ``event`` is one of ``registry.NOTIFICATION_KINDS``.

Whether someone gets one (:func:`wanted`): Blend is on, they're in the Blend (an invitation: they accept invitations),
they didn't mute this Blend, and the kind is on for this Blend or, when nothing was chosen there, in their
preferences. ``blend_members.notify`` is ``{"muted": bool, "kinds": {kind: bool}}``; a kind left out follows the
preferences. Being handed a Blend is always said, also in a muted one.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendMember
from sonara.services.blend import config, preferences, registry

CATEGORY = "blend"
# what a digest may hold back (BA: add the kinds its digest counts; anything here must be in that digest)
DIGEST_KINDS: frozenset[str] = frozenset()

__all__ = ["CATEGORY", "DIGEST_KINDS", "defer_outbound", "send", "summarizes", "wanted"]


def _blend_id(data: dict[str, Any]) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(data.get("blend_id")))
    except ValueError:
        return None


def wanted(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether the person gets this notification (see the module)."""
    data = data or {}
    kind = str(data.get("event") or "")
    if kind not in registry.NOTIFICATION_KINDS or not config.enabled(db):
        return False
    prefs = preferences.get(db, user_id)
    default = bool(getattr(prefs.notify, kind))
    if kind == "invitation":
        return default and prefs.allow_invites
    blend_id = _blend_id(data)
    if blend_id is None:
        return False
    member = db.scalar(
        select(BlendMember).where(
            BlendMember.blend_id == blend_id, BlendMember.user_id == user_id, BlendMember.status == "active"
        )
    )
    if member is None:
        return False
    if kind == "ownership":
        return default
    chosen = member.notify or {}
    if chosen.get("muted") is True:
        return False
    own = (chosen.get("kinds") or {}).get(kind)
    return own if isinstance(own, bool) else default


def summarizes(data: dict[str, Any] | None) -> bool:
    """Whether the Blend digest counts it (only then may it wait for the digest)."""
    return str((data or {}).get("event") or "") in DIGEST_KINDS


def defer_outbound(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether webhooks wait: during the person's Blend quiet hours. Sonara itself shows it at once."""
    return preferences.in_quiet_hours(db, user_id)


def send(
    db: Session,
    blend: Blend,
    kind: str,
    *,
    to: list[uuid.UUID] | None = None,
    subject: str = "",
    period: str = "",
    actor_id: uuid.UUID | None = None,
    data: dict[str, Any] | None = None,
) -> int:
    """Notify people about ``kind`` once per (kind, subject, period), each in their own words (names and tracks as
    they may see them). ``to``: accounts (default: everyone in the Blend but ``actor_id``). Returns how many were
    sent."""
    raise NotImplementedError("BA (automation) builds blend.notify.send")
