"""How every number is calculated (``GET /insights/methodology``): the definitions of ``registry.py`` with this server's
and this person's own values in them, and since when the thresholds for plays are what they are.

A change of the thresholds counts for new plays only, so a period can hold plays counted in two ways.
:func:`remember` keeps what they were, and until when."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import User
from sonara.services.insights import config, jobs, registry
from sonara.services.settings import InsightsSettings, InsightsThresholds, get_group, put_group
from sonara.services.timemachine import preferences as timemachine_preferences

__all__ = ["THRESHOLDS", "out", "remember"]

THRESHOLDS = ("play_min_seconds", "play_min_percent", "complete_percent")
KEPT = 50


def remember(db: Session, before: Any, after: Any) -> bool:
    """The ``insights`` settings were saved: keep the thresholds that were in force until today. Returns whether they
    changed."""
    if not isinstance(before, InsightsSettings) or not isinstance(after, InsightsSettings):
        return False
    old = {name: getattr(before, name) for name in THRESHOLDS}
    if old == {name: getattr(after, name) for name in THRESHOLDS}:
        return False
    today = utcnow().date().isoformat()
    kept = list(get_group(db, "insights_thresholds", InsightsThresholds).before)
    if (
        not kept or kept[-1]["until"] != today
    ):  # tried out several values today: what counts is what was there before
        kept.append({"until": today, **old})
        put_group(db, "insights_thresholds", InsightsThresholds(before=kept[-KEPT:]))
    return True


def out(db: Session, user: User) -> dict[str, Any]:
    jobs.load_modules()  # builders define their terms where they calculate them
    settings = config.settings(db)
    now = {name: getattr(settings, name) for name in THRESHOLDS}
    gap = timemachine_preferences.get(db, user).session_gap_min
    values = {**now, "session_gap_min": gap}
    found = [d.out(values) for d in registry.DEFINITIONS.values()]
    order = list(registry.GROUPS)
    found.sort(key=lambda d: order.index(d["group"]))
    return {
        "calculation_version": registry.CALCULATION_VERSION,
        "minimum_plays": registry.MIN_PLAYS,
        "groups": [{"id": key, "label": label} for key, label in registry.GROUPS.items()],
        "definitions": found,
        "units": [label.out(key) for key, label in registry.UNITS.items()],
        "bases": [label.out(key) for key, label in registry.BASES.items()],
        "thresholds": now,
        "thresholds_before": get_group(db, "insights_thresholds", InsightsThresholds).before,
    }
