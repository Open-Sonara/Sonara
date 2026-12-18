"""Let what became of recommendations steer the next ones (the preference ``learn_from_outcomes``, off until the person turns
it on; spec §58.15). Two things change, and nothing else:

* An algorithm whose lists were on the person's screen for two weeks or more, with a hundred recordings or more, and from
  which nothing was chosen in the last :data:`DAYS` days, gets half the room: half of its mixes, or half of the recordings
  in its one list. It stays visible, so choosing something from it once gives it its room back.
* A skip says less: it lowers a track's score by :data:`SKIP` instead of 1, and it takes two skips since the track was last
  played through, not one, to keep it out of recommendations for a while.

What the person said themselves always wins: likes, ratings, "not for me", what they told Discover, the artists they follow
and the versions they prefer or excluded count exactly as they do without it. Radio and autoplay have no list that could have
been ignored, so only the second part reaches them.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import RecommendationOffer, User
from sonara.services.insights import config, preferences, scope
from sonara.services.insights.discovery import algorithms, outcomes

logger = logging.getLogger(__name__)

__all__ = ["DAYS", "MIN_DAYS", "MIN_SHOWN", "SKIP", "SKIPS_OUT", "ignored", "on", "room"]

DAYS = 60
MIN_SHOWN = 100  # recordings that were on the screen before an algorithm counts as ignored
MIN_DAYS = 14  # and since when at least
SKIP = 0.4
SKIPS_OUT = 2


def on(db: Session, user: User) -> bool:
    """Whether this person wants it, and Insights is there to turn it off again."""
    mine = preferences.get(db, user)
    return mine.enabled and mine.learn_from_outcomes and config.settings(db).enabled


def room(size: int) -> int:
    """What is left of ``size`` for an algorithm nobody chooses from."""
    return (size + 1) // 2


def ignored(db: Session, user: User) -> frozenset[str]:
    """The algorithms that get less room. Empty while the person doesn't want it, or recommendations aren't remembered."""
    if not on(db, user) or not (preferences.get(db, user).record_outcomes and user.history_enabled):
        return frozenset()
    try:
        with db.begin_nested():
            return _ignored(db, user)
    except Exception:  # the lists are made either way
        logger.warning("could not read what became of recommendations", exc_info=True)
        return frozenset()


def _ignored(db: Session, user: User) -> frozenset[str]:
    now = utcnow()
    model = RecommendationOffer
    seen = db.execute(
        select(model.algorithm)
        .where(model.user_id == user.id, model.shown_at >= now - timedelta(days=DAYS),
               model.surface.notin_(algorithms.NO_LIST))
        .group_by(model.algorithm)
        .having(func.count() >= MIN_SHOWN, func.min(model.shown_at) <= now - timedelta(days=MIN_DAYS))
    )  # fmt: skip
    enough = set(seen.scalars())
    if not enough:
        return frozenset()
    chosen: dict[str, bool] = defaultdict(bool)
    with scope.as_person(db, user):
        sc = scope.listening_scope(db, user, ensure=False, now=now)
        found = outcomes.read(db, sc, (now - timedelta(days=DAYS)).date(), (now + timedelta(days=1)).date())
        for offer in found.offers:
            # a like or a playlist says it was of use as well as a play does
            chosen[offer.algorithm] |= offer.selected or offer.acquired or offer.liked or offer.added
    return frozenset(algorithm for algorithm in enough if not chosen[algorithm])
