"""Sonara Blend's taste profiles follow Time Machine (Phase 42): after a person's months were counted again, their
profiles are built from the new counts. Does nothing for people without a profile."""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.timemachine import aggregates


def _after_rebuild(db: Session, user: User) -> None:
    from sonara.services.blend import taste

    taste.mark_stale(db, user.id)
    taste.ensure(db, [user.id])


aggregates.after_rebuild.register("blend_taste", _after_rebuild, order=200)
