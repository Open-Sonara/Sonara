"""Reasons for a new playlist that nobody tells a Blend about (decisions §7.7; builder BG), looked for every hour before the
tick starts refreshes:

* **tastes changed** (``refresh.on_taste_change``): a participant's taste, as the Blend may see it, is further than
  :data:`TASTE_MOVED` from what it was for the current playlist (``taste.marks``). Nobody learns whose it was: the
  reason is "Tastes changed".
* **new music** (``refresh.on_new_music``): the library has tracks it didn't have for the current playlist (its
  signature is kept with the snapshot). Music a participant waited for is told at once by whoever brings it in
  (``service.mark_dirty(…, "new_music")``, builder BL).

Joining, leaving, rules and switches mark their Blends themselves. A paused Blend and one without a playlist
aren't looked at, and ``service.mark_dirty`` keeps the interval between automatic refreshes.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Text, cast, func, select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendMember, BlendSnapshot
from sonara.services.blend import config, generate, service, signals, taste, tick
from sonara.services.blend.generate_plan import library_signature
from sonara.services.blend.taste import marks

__all__ = ["TASTE_MOVED", "library_grew", "taste_moved"]

TASTE_MOVED = 0.15  # 0 the same, 1 nothing in common
EVERY = timedelta(hours=1)
ENOUGH = 0.2  # the confidence below which a profile is still finding its shape


def taste_moved(db: Session, blend: Blend) -> bool:
    """Whether someone's taste is another one now than for the current playlist."""
    rows = db.execute(
        select(BlendMember.id, BlendMember.taste_mark).where(
            BlendMember.blend_id == blend.id,
            BlendMember.status == "active",
            BlendMember.taste_mark.is_not(None),
        )
    )
    marked: dict[uuid.UUID, str] = {member_id: mark for member_id, mark in rows if mark}
    if not marked:
        return False
    for member_id, now in taste.for_blend(db, blend, purpose="generation").items():
        before = marked.get(member_id)
        if before is None or now.missing or now.stale or now.confidence < ENOUGH:
            continue  # (a stale profile is being built again: the next look sees it)
        if marks.distance(before, marks.mark(now)) > TASTE_MOVED:
            return True
    return False


def library_grew(made_with: dict[str, Any] | None, library: dict[str, Any]) -> bool:
    """Whether tracks were added to the library since a playlist was made (``coverage.library`` of its snapshot)."""
    if not made_with or not library.get("newest"):
        return False
    before = made_with.get("newest")
    return before is None or datetime.fromisoformat(library["newest"]) > datetime.fromisoformat(before)


def _looked_at(reason: str, switch: str, now: datetime) -> Any:
    """Active Blends with a playlist and with this switch of ``refresh`` on that aren't marked for this reason yet, in an
    order that changes every hour: with very many of them each gets its turn."""
    default = bool(config.Refresh.model_fields[switch].default)
    turn = func.md5(cast(Blend.id, Text) + now.strftime("%Y%m%d%H"))
    return (
        select(Blend)
        .where(Blend.status == "active", Blend.current_snapshot_id.is_not(None),
               ~Blend.dirty_reasons.contains([reason]),
               func.coalesce(Blend.refresh[switch].as_boolean(), default).is_(True))
        .order_by(turn)
        .limit(tick.PER_STEP)
    )  # fmt: skip


@tick.step("generation.taste", every=EVERY, order=150)
def _look_at_tastes(db: Session, now: datetime) -> int:
    moved = [
        b.id for b in db.scalars(_looked_at("taste", "on_taste_change", now)).all() if taste_moved(db, b)
    ]
    return service.mark_dirty(db, moved, "taste", now=now)


@tick.step("generation.new_music", every=EVERY, order=160)
def _look_at_library(db: Session, now: datetime) -> int:
    blends = db.scalars(_looked_at("new_music", "on_new_music", now)).all()
    if not blends:
        return 0
    rows = db.execute(
        select(BlendSnapshot.id, BlendSnapshot.coverage).where(
            BlendSnapshot.id.in_([b.current_snapshot_id for b in blends])
        )
    )
    made_with = {snapshot_id: dict(coverage or {}) for snapshot_id, coverage in rows}
    library = library_signature(db)
    grown = [
        b.id
        for b in blends
        if b.current_snapshot_id is not None
        and library_grew((made_with.get(b.current_snapshot_id) or {}).get("library"), library)
    ]
    return service.mark_dirty(db, grown, "new_music", now=now)


@signals.on("consent_changed", order=100)
def _switches_changed(db: Session, blend: Blend, data: signals.ConsentChanged) -> None:
    """What they shared before doesn't count anymore, not even as a fingerprint."""
    generate.forget_marks(db, [data.member_id])
