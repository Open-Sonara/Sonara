"""After ``insights.retention.offers`` days what Sonara recommended is kept as sums per day only: how many, and what
became of them. Offers of people who no longer keep a history go without leaving sums."""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, text, tuple_
from sqlalchemy.orm import Session

from sonara.models import RecommendationOffer, User
from sonara.models.recommendation_offers import OFFER_OUTCOMES
from sonara.services.insights import config, scope, tick
from sonara.services.insights.discovery import outcomes

logger = logging.getLogger(__name__)

__all__ = ["BATCH", "sum_up"]

BATCH = 5_000  # offers one run sums up (per person and run; the next tick goes on)
MAX_PEOPLE = 50

_KEY = ("user_id", "day", "surface", "algorithm", "algorithm_version", "providers")
_ADD = text(
    f"INSERT INTO recommendation_offer_days AS d ({', '.join(_KEY)}, {', '.join(OFFER_OUTCOMES)}) "  # noqa: S608 - constants
    f"VALUES ({', '.join(f':{c}' for c in (*_KEY, *OFFER_OUTCOMES))}) ON CONFLICT ({', '.join(_KEY)}) DO UPDATE SET "
    + ", ".join(f"{c} = d.{c} + excluded.{c}" for c in OFFER_OUTCOMES)
)


def sum_up(db: Session, user: User, cutoff: datetime, *, now: datetime | None = None) -> int:
    """Turn a person's offers last made before ``cutoff`` into sums. Returns how many there were."""
    model = RecommendationOffer
    rows = list(db.scalars(select(model).where(model.user_id == user.id, model.last_at < cutoff)
                           .order_by(model.last_at).limit(BATCH).with_for_update(skip_locked=True)))  # fmt: skip
    if not rows:
        return 0
    if user.history_enabled:
        with scope.as_person(db, user):
            found = outcomes.read(
                db, scope.listening_scope(db, user, now=now), cutoff.date(), cutoff.date(), offers=rows
            )
        sums: dict[tuple[Any, ...], dict[str, int]] = defaultdict(lambda: dict.fromkeys(OFFER_OUTCOMES, 0))
        for o in found.offers:
            key: tuple[Any, ...] = (user.id, o.first_day, o.surface, o.algorithm, o.version, o.providers)
            mine = sums[key]
            mine["offered"] += 1
            mine["shown"] += int(bool(o.shown))
            for flag in outcomes.FLAGS:
                mine[flag] += int(getattr(o, flag))
        for key, counts in sums.items():
            db.execute(_ADD, {**dict(zip(_KEY, key, strict=True)), "providers": list(key[-1]), **counts})
    keys = [(r.user_id, r.month, r.surface, r.algorithm, r.recording_key) for r in rows]
    for start in range(0, len(keys), 1000):
        db.execute(delete(model).where(tuple_(
            model.user_id, model.month, model.surface, model.algorithm, model.recording_key,
        ).in_(keys[start : start + 1000])).execution_options(synchronize_session=False))  # fmt: skip
    return len(keys)


@tick.step("offers.retention", every=timedelta(hours=6), order=800, always=True)
def _retention(db: Session, now: datetime) -> int:
    cutoff = now - timedelta(days=config.settings(db).retention.offers)
    people: list[uuid.UUID] = list(db.scalars(
        select(RecommendationOffer.user_id).where(RecommendationOffer.last_at < cutoff).distinct().limit(MAX_PEOPLE)
    ))  # fmt: skip
    done = 0
    for user_id in people:
        user = db.get(User, user_id)
        if user is not None:
            done += sum_up(db, user, cutoff, now=now)
            db.commit()
    return done
