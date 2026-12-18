"""What a person's public page shows of their statistics (§58.41, decisions §15). **Owned by IF.**

Everything is off until they turn it on, at three places: the server (``insights.public_sharing``), the profile's visibility,
and each statistic. ``private``: nobody sees it. ``unlisted``: only who has a link to it (``links``, kind ``profile``).
``public``: also everybody who knows the handle (``GET /public/users/{handle}/statistics``, beside what that route always
gave). Each statistic is a card (``card_content``) with a time of its own, counted as others may see it and ending
``delay_days`` ago, or the achievements that are plain counts.

A Blend's numbers aren't offered: they are also its other participants', who were never asked to show them outside.

:func:`page` is what visitors get. The person's preview is the same page with the reasons for what is missing.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from sonara.core import cache
from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import InsightsProfile, PublicProfile, User
from sonara.services import audit, demo
from sonara.services.insights import achievements, card_content, cards, outside, scope
from sonara.services.insights.card_content import CardAsk
from sonara.services.insights.query.schema import Period, problems

__all__ = [
    "STATISTICS",
    "ProfileConfig",
    "Shown",
    "at_handle",
    "config_of",
    "get",
    "get_out",
    "page",
    "preview",
    "update",
]

Statistic = Literal["listening_time", "favorite_artist", "favorite_track", "top_artists", "top_tracks", "genres", "heatmap",
                    "discovery", "taste_profile", "achievements"]  # fmt: skip
#: In the order of the page. Everything but the achievements is a kind of card.
STATISTICS: tuple[Statistic, ...] = get_args(Statistic)
Visibility = Literal["private", "unlisted", "public"]

LABELS: dict[str, tuple[str, str]] = {
    **{k: card_content.KINDS[k] for k in STATISTICS if k != "achievements"},
    "achievements": (
        "Achievements",
        "The ones that are plain counts, like 1,000 plays, with the month they were reached.",
    ),
}
#: What visitors read in place of a statistic that can't be shown; why is only for the person
NOT_YET = "There isn't enough to show here yet."


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Shown(_Strict):
    """One statistic. ``period``, ``delay_days``: other ones than the page's. ``limit``: entries of a ranking."""

    on: bool = False
    period: Period | None = None
    delay_days: int | None = Field(default=None, ge=0, le=365)
    limit: int = Field(default=5, ge=1, le=10)


class ProfileConfig(_Strict):
    """``delay_days``: the last days aren't shown. ``show_name``: with the person's display name (never the login name)."""

    period: Period = Field(default_factory=lambda: Period(preset="last_90"))
    delay_days: int = Field(default=1, ge=0, le=365)
    include_imported: bool = False
    show_name: bool = False
    statistics: dict[Statistic, Shown] = Field(default_factory=dict)

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)

    @property
    def on(self) -> list[Statistic]:
        return [k for k in STATISTICS if (one := self.statistics.get(k)) is not None and one.on]

    def _one(self, key: Statistic) -> Shown:
        return self.statistics.get(key) or Shown()

    def delay_of(self, key: Statistic) -> int:
        own = self._one(key).delay_days
        return self.delay_days if own is None else own

    def ask(self, key: Statistic) -> CardAsk:
        """The card of a statistic."""
        one = self._one(key)
        return CardAsk(kind=key, period=one.period or self.period, limit=one.limit, include_imported=self.include_imported)  # fmt: skip


# --- stored -------------------------------------------------------------------------------------------------------------


def get(db: Session, user: User) -> InsightsProfile | None:
    return db.get(InsightsProfile, user.id)


def config_of(row: InsightsProfile | None) -> ProfileConfig:
    """What is stored. Something that no longer reads shows nothing."""
    try:
        return ProfileConfig.model_validate(row.config or {}) if row is not None else ProfileConfig()
    except ValidationError:
        return ProfileConfig()


def visibility(row: InsightsProfile | None) -> str:
    return row.visibility if row is not None else "private"


def at_handle(db: Session, user: User) -> ProfileConfig | None:
    """What is shown to everybody who knows the handle now (None: nothing)."""
    row = get(db, user)
    return _served(db, user, row) if visibility(row) == "public" else None


def behind_link(db: Session, user: User) -> ProfileConfig | None:
    """What a link to the profile shows now: nothing while it is private."""
    row = get(db, user)
    return _served(db, user, row) if visibility(row) != "private" else None


def _served(db: Session, user: User, row: InsightsProfile | None) -> ProfileConfig | None:
    config = config_of(row)
    return config if config.on and outside.why_not(db, user) is None else None


def read_config(raw: Any) -> ProfileConfig:
    """What somebody sends. ValidationFailed names the place (``statistics.genres.period``)."""
    try:
        config = ProfileConfig.model_validate(raw)
    except ValidationError as exc:
        raise ValidationFailed(problems(exc)) from None
    for name, period in (("period", config.period), *((f"statistics.{k}.period", s.period) for k, s in config.statistics.items())):  # fmt: skip
        if period is not None and period.spec is not None:
            raise ValidationFailed({name: ["Choose a month, a year or dates for something others see."]})
    return config


def update(db: Session, user: User, *, visibility: Visibility, config: ProfileConfig, ip: str | None = None) -> InsightsProfile:  # fmt: skip
    """Store what is shown and to whom. Anything but ``private`` needs a server that allows it."""
    demo.refuse(user, "public_sharing")
    if visibility != "private" and (reason := outside.why_not(db, user)) is not None:
        outside.refuse(reason)
    row = get(db, user)
    if row is None:
        row = InsightsProfile(user_id=user.id)
        db.add(row)
    row.visibility, row.config, row.updated_at = visibility, config.dump(), utcnow()
    db.flush()
    audit.record(db, "insights.profile.update", actor=user, target_type="user", target_id=user.id,
                 details={"visibility": visibility, "statistics": config.on}, ip_address=ip)  # fmt: skip
    return row


def get_out(db: Session, user: User) -> dict[str, Any]:
    """The person's own settings: what there is to turn on, and whether others see it now."""
    row = get(db, user)
    config = config_of(row)
    handle = getattr(db.get(PublicProfile, user.id), "handle", None)
    reason = outside.why_not(db, user)
    return {
        "visibility": visibility(row), "config": config.model_dump(mode="json", by_alias=True, exclude_none=True),
        "statistics": [{"key": k, "label": LABELS[k][0], "description": LABELS[k][1]} for k in STATISTICS],
        "handle": handle, "available": reason is None, "reason": outside.NOTHING[reason] if reason else None,
        "left_out": outside.sentences(db, user, include_imported=config.include_imported),
    }  # fmt: skip


# --- the page -----------------------------------------------------------------------------------------------------------


def page(db: Session, user: User, config: ProfileConfig, *, now: datetime | None = None) -> dict[str, Any]:
    """``{"name", "statistics": [{"key", "label", "content", "pictures", "achievements", "through", "message"}]}`` for
    visitors."""
    return {"name": user.display_name if config.show_name else None,
            "statistics": [_public(one) for one in _statistics(db, user, config, now)]}  # fmt: skip


def preview(db: Session, user: User, config: ProfileConfig, *, now: datetime | None = None) -> dict[str, Any]:
    """The same page for the person themselves, with the reason why something isn't shown, what is left out of every number,
    and what stands in the way of showing it at all."""
    found = _statistics(db, user, config, now)
    reason = outside.why_not(db, user)
    return {
        "name": user.display_name if config.show_name else None,
        "statistics": [{**_public(one), "message": one["reason"]} for one in found],
        "left_out": outside.sentences(db, user, include_imported=config.include_imported),
        "problems": [outside.NOTHING[reason]] if reason else [],
    }  # fmt: skip


def _public(one: dict[str, Any]) -> dict[str, Any]:
    shown = {k: v for k, v in one.items() if k != "reason"}
    return {**shown, "message": NOT_YET if one["reason"] is not None else None}


def _statistics(db: Session, user: User, config: ProfileConfig, now: datetime | None) -> list[dict[str, Any]]:
    out = []
    for key in config.on:
        base: dict[str, Any] = {"key": key, "label": LABELS[key][0], "content": None, "pictures": {}, "achievements": [],
                                "through": None, "reason": None}  # fmt: skip
        delay = config.delay_of(key)
        if key == "achievements":
            found = _achievements(db, user, config, delay, now)
            base |= {"achievements": found, "reason": None if found else "None of them was reached yet."}
        else:
            built = cards.content(db, user, config.ask(key), outside_only=True, delay_days=delay, now=now)
            base |= {"content": built.content, "through": built.last if built.content is not None else None,
                     "pictures": cards.inlined(db, built.pictures), "reason": built.message}  # fmt: skip
        out.append(base)
    return out


def _achievements(db: Session, user: User, config: ProfileConfig, delay_days: int, now: datetime | None) -> list[dict[str, Any]]:  # fmt: skip
    ctx = outside.OutsideContext(
        db, user, include_imported=config.include_imported, delay_days=delay_days, now=now
    )
    key = cache.key(
        "insights-public-achievements",
        outside.state(db, user),
        config.include_imported,
        ctx.today,
        delay_days,
    )

    def count() -> dict[str, Any]:
        with scope.as_person(db, user):
            return {
                "items": [
                    {"title": a.title, "reached": a.reached} for a in achievements.public(db, ctx.history)
                ]
            }

    return list(cards.once(key, cards.DAILY_TTL_S if delay_days else cards.LIVE_TTL_S, count)["items"])
