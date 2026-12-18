"""What the Insights pages open with (``GET /insights/status``), what can be asked (``GET /insights/datasets``) and a
person's preferences in one piece: Insights' own, and the three it shares with the rest of Sonara (the gap that ends a
listening session and the first day of the week are Time Machine's, the time zone is the person's)."""

from __future__ import annotations

from typing import Any, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.models import User, UserPreferences
from sonara.services.insights import compare, config, preferences, registry, report_schedule
from sonara.services.insights.preferences import DefaultPeriod
from sonara.services.insights.query import engine, periods, schema
from sonara.services.insights.query.context import Context
from sonara.services.timemachine import aggregates
from sonara.services.timemachine import preferences as timemachine_preferences

__all__ = ["preferences_out", "refuse_key", "status", "update_preferences", "vocabulary"]

SHARED = ("session_gap_min", "week_starts")


def refuse_key(ctx: Context) -> None:
    """What starts something needs a signed-in person."""
    if ctx.via_key:
        raise Forbidden("API keys can't start jobs. Sign in instead.", details={"api_key": True})


def status(ctx: Context) -> dict[str, Any]:
    """``history.counted_through``: months before this day are read from the rollups; ``counting`` while they are being
    built (answers are right meanwhile, only slower)."""
    db, user = ctx.db, ctx.user
    prefs = preferences.get(db, user)
    settings = config.settings(db)
    first, last = ctx.known or (None, None)
    return {
        "enabled": True,
        "recording": user.history_enabled,
        "today": ctx.today,
        "timezone": ctx.tz,
        "timezone_chosen": _timezone(db, user) is not None,
        "week_starts": ctx.week_starts,
        "default_period": prefs.default_period,
        "history": {
            "first_day": first,
            "last_day": last,
            "counted_through": ctx.history.complete_through,
            "counting": ctx.history.status != "ready",
        },
        "features": {
            "diversity_score": prefs.diversity_score,
            "achievements": prefs.achievements,
            "public_sharing": settings.public_sharing,
        },
        "can_create": user.has_permission("insights.use"),
    }


def vocabulary(ctx: Context) -> dict[str, Any]:
    settings = config.settings(ctx.db)
    return {
        "datasets": engine.available(ctx),
        "periods": [{"id": key, "label": periods.PRESET_LABELS[key]} for key in schema.PRESETS],
        "units": [label.out(key) for key, label in registry.UNITS.items()],
        "widget_types": [kind.out(code) for code, kind in registry.WIDGET_TYPES.items()],
        "comparison": [{"key": s.key, "title": s.title} for s in compare.sections(ctx)],
        "limits": {
            "metrics": schema.MAX_METRICS,
            "dimensions": schema.MAX_DIMENSIONS,
            "rows": schema.MAX_LIMIT,
            "dashboards": settings.max_dashboards,
            "reports": settings.max_reports,
        },
    }


# --- preferences ------------------------------------------------------------------------------------------------------


def _timezone(db: Session, user: User) -> str | None:
    row = db.get(UserPreferences, user.id)
    return row.timezone if row is not None else None


def preferences_out(db: Session, user: User) -> dict[str, Any]:
    shared = timemachine_preferences.get(db, user)
    return {
        **preferences.get(db, user).model_dump(mode="json"),
        **{name: getattr(shared, name) for name in SHARED},
        "timezone": _timezone(db, user),
        "available": config.enabled(db),
        "default_periods": [{"id": p, "label": periods.PRESET_LABELS[p]} for p in get_args(DefaultPeriod)],
    }


def update_preferences(db: Session, user: User, changes: dict[str, Any]) -> None:
    """Store some of them, each where it belongs. None for ``timezone`` goes back to UTC; for anything else it changes
    nothing. ValidationFailed names the fields."""
    if "timezone" in changes:
        _set_timezone(db, user, changes["timezone"])
    given = {k: v for k, v in changes.items() if v is not None and k != "timezone"}
    shared = {k: v for k, v in given.items() if k in SHARED}
    own = {k: v for k, v in given.items() if k not in SHARED}
    if shared:
        timemachine_preferences.update(db, user, shared)
    if own:
        preferences.update(db, user, own)


def _set_timezone(db: Session, user: User, name: str | None) -> None:
    if name is not None:
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValidationFailed({"timezone": ["isn't a time zone, like Europe/Berlin"]}) from None
    row = db.get(UserPreferences, user.id)
    if row is None:
        row = UserPreferences(user_id=user.id)
        db.add(row)
        db.flush()
    if row.timezone == name:
        return
    aggregates.invalidate(db, user.id, everything=True)  # days are the person's days: count them again
    row.timezone = name
    db.flush()
    report_schedule.sync_person(db, user.id)  # reports without a time zone of their own run by the person's
