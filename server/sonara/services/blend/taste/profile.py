"""Building taste profiles (decisions §6.1, §6.2; builder BT): job kind ``profile`` (``blend_jobs.user_id``, key
``profile:<user id>``), one stored row per variant in use (``gate.variants_in_use``)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy.orm import Session

from sonara.models import BlendGuest, User
from sonara.services.blend.taste.document import TasteProfile


def ensure(db: Session, user_ids: Iterable[uuid.UUID]) -> int:
    """Queue a ``profile`` job for everyone here whose profiles in use are missing or stale (at most one active per
    person). Returns how many of them aren't up to date yet: a job that needs them waits
    (``ctx.wait("profiles", retry_in=…)``) or goes on without, with the warning ``for_blend`` gives."""
    raise NotImplementedError("BT (taste) builds blend.taste.ensure")


def mark_stale(db: Session, user_id: uuid.UUID) -> None:
    """Something their profile rests on changed (plays were counted, a like, an import, history was deleted): cheap, the
    hourly step of ``blend.tick`` rebuilds what really changed. Does nothing for people without profiles."""
    raise NotImplementedError("BT (taste) builds blend.taste.mark_stale")


def drop_unused(db: Session, user_id: uuid.UUID) -> int:
    """Delete the person's profiles no membership reads anymore (they left, or turned switches off). Returns how
    many."""
    raise NotImplementedError("BT (taste) builds blend.taste.drop_unused")


def from_guest(db: Session, guest: BlendGuest) -> TasteProfile:
    """A guest's taste from what they entered (``document.GuestInput`` in ``guest.taste``): everything in ``chosen``,
    ``affinities`` (likes and ratings) and ``likes``/``dislikes``; basis ``chosen``. Called by the gate, which applies the
    guest's switches like anyone's."""
    raise NotImplementedError("BT (taste) builds blend.taste.from_guest")


def own(db: Session, user: User) -> TasteProfile | None:
    """The person's own full profile, for ``GET /blends/taste`` only (None: not built yet)."""
    raise NotImplementedError("BT (taste) builds blend.taste.profile.own")
