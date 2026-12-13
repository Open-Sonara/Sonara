"""The ten official historical playlists (decisions §6.4). **Built by BM (mixes).**

Presets are code, not smart playlists (TD20, TD21): each is a soundtrack configuration worked out again at every
generation (its periods move with today), made into a dynamic mix with a linked playlist only when the person asks
(``create``; never automatically). Creating one again returns the same mix.

* On This Day (daily): what you played on today's date in earlier years.
* Forgotten Favorites (weekly): Forgotten Favorites' candidates.
* Five Years Ago / Ten Years Ago (daily): most played around this date (``ago:5y``/``ago:10y``).
* My First Discoveries (monthly): first known listens of your first year (``first-year``).
* My Previous Favorite Artists (weekly): most played two to five years ago by the artists that were your top 20 then
  and aren't among your top 20 of the last 12 months (at most 3 recordings per artist).
* Songs I Used to Love (weekly): forgotten favorites with a lower bar (half your minimum plays, at least 3).
* Historical Deep Cuts (weekly): deep cuts over all your history.
* Random Musical Era (weekly): one of your accepted listening eras, picked at random each week (seeded by the week),
  as a representative sample; unavailable until you accept an era.
* Rediscovered Memories (weekly): forgotten favorites you played again in the last 90 days.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.models import TimeMachineEra, TimeMachineJob, TimeMachineMix, User
from sonara.services.timemachine import history, mixes, preferences, strategies
from sonara.services.timemachine.history import HistoryScope

__all__ = ["PRESETS", "Preset", "config", "create", "list_presets"]


@dataclass(frozen=True)
class Preset:
    key: str
    name: str
    description: str
    refresh: str
    strategy: str


PRESETS: tuple[Preset, ...] = (
    Preset("on_this_day", "On This Day", "What you played on today's date in earlier years.", "daily",
           "on_this_day"),
    Preset("forgotten_favorites", "Forgotten Favorites", "Recordings you played a lot and haven't played for a long "
           "time.", "weekly", "forgotten_favorites"),
    Preset("five_years_ago", "Five Years Ago", "What you played most around this date five years ago.", "daily",
           "most_played"),
    Preset("ten_years_ago", "Ten Years Ago", "What you played most around this date ten years ago.", "daily",
           "most_played"),
    Preset("first_discoveries", "My First Discoveries", "The recordings you first listened to in your first year "
           "of known listening.", "monthly", "first_discoveries"),
    Preset("previous_favorite_artists", "My Previous Favorite Artists", "What you played most two to five years ago "
           "by artists who were your favorites then and aren't among your top artists of the last 12 months.",
           "weekly", "most_played"),
    Preset("songs_i_used_to_love", "Songs I Used to Love", "Forgotten favorites with a lower bar: fewer plays then "
           "are enough.", "weekly", "forgotten_favorites"),
    Preset("historical_deep_cuts", "Historical Deep Cuts", "Less played recordings by artists you played a lot, over "
           "all your history.", "weekly", "deep_cuts"),
    Preset("random_era", "Random Musical Era", "One of your listening eras, picked at random each week.", "weekly",
           "representative"),
    Preset("rediscovered_memories", "Rediscovered Memories", "Forgotten favorites you played again in the last 90 "
           "days.", "weekly", "forgotten_favorites"),
)  # fmt: skip
_BY_KEY = {p.key: p for p in PRESETS}
assert len(PRESETS) == 10
NO_ERAS = "Accept a listening era first."
LOCK_CLASS = 41


def get(key: str) -> Preset:
    try:
        return _BY_KEY[key]
    except KeyError:
        raise NotFound("Preset not found.") from None


def _years_back(today: date, years: int) -> date:
    try:
        return today.replace(year=today.year - years)
    except ValueError:  # 29 February
        return date(today.year - years, 2, 28)


def _eras(db: Session, user: User) -> list[TimeMachineEra]:
    return list(db.scalars(select(TimeMachineEra).where(TimeMachineEra.user_id == user.id,
                                                        TimeMachineEra.status == "accepted")
                           .order_by(TimeMachineEra.start_day, TimeMachineEra.id)))  # fmt: skip


def config(
    db: Session, user: User, sc: HistoryScope, key: str, mix: TimeMachineMix | None = None
) -> dict[str, Any]:
    """The preset's soundtrack configuration for today (Conflict when it can't be made now)."""
    preset = get(key)
    base: dict[str, Any] = {"name": preset.name, "strategy": preset.strategy, "max_tracks": 50}
    today = sc.today
    if key == "five_years_ago":
        base["periods"] = ["ago:5y"]
    elif key == "ten_years_ago":
        base["periods"] = ["ago:10y"]
    elif key == "first_discoveries":
        base["periods"] = ["first-year"]
    elif key == "previous_favorite_artists":
        first, last = _years_back(today, 5), _years_back(today, 2)
        base.update(periods=[f"range:{first.isoformat()}..{last.isoformat()}"], artist_scope="previous_favorites",
                    artist_max=3)  # fmt: skip
    elif key == "songs_i_used_to_love":
        base["forgotten"] = {"min_plays": max(3, preferences.get(db, user).forgotten.min_plays // 2)}
    elif key == "rediscovered_memories":
        base.update(rediscovered=True, forgotten={"rediscovered_days": 90})
    elif key == "random_era":
        eras = _eras(db, user)
        if not eras:
            raise Conflict(NO_ERAS)
        year, week, _ = today.isocalendar()
        seed = mix.seed if mix is not None else _seed(user, key)
        era = strategies.rng(strategies.seed_for(seed, "random_era", f"{year}-W{week:02d}")).choice(eras)
        end = min(era.end_day, today)
        base["periods"] = [f"range:{era.start_day.isoformat()}..{max(era.start_day, end).isoformat()}"]
        base["name"] = f"{preset.name}: {era.title}"[:200]
    return base


def _seed(user: User, key: str) -> int:
    return strategies.seed_for(zlib.crc32(f"{user.id}:{key}".encode()), "preset")


def _available(db: Session, user: User, key: str) -> tuple[bool, str | None]:
    if key == "random_era" and not _eras(db, user):
        return False, NO_ERAS
    return True, None


def list_presets(db: Session, user: User) -> list[dict[str, Any]]:
    """The ten presets with whether each can be made now and the person's mix for it (if they made one)."""
    made = {m.preset: m for m in db.scalars(select(TimeMachineMix).where(TimeMachineMix.user_id == user.id,
                                                                          TimeMachineMix.preset.isnot(None))
                                            .order_by(TimeMachineMix.created_at))}  # fmt: skip
    out = []
    for p in PRESETS:
        available, reason = _available(db, user, p.key)
        mix = made.get(p.key)
        out.append({"key": p.key, "name": p.name, "description": p.description, "refresh": p.refresh,
                    "strategy": p.strategy, "available": available, "reason": reason,
                    "mix_id": str(mix.id) if mix else None,
                    "playlist_id": str(mix.playlist_id) if mix and mix.playlist_id else None,
                    "dynamic": bool(mix.dynamic) if mix else False})  # fmt: skip
    return out


def _lock(db: Session, user: User) -> None:
    value = zlib.crc32(f"preset:{user.id}".encode())
    db.execute(text("SELECT pg_advisory_xact_lock(:a, :b)"),
               {"a": LOCK_CLASS, "b": value - (1 << 32) if value >= (1 << 31) else value})  # fmt: skip


def create(db: Session, user: User, key: str, *, playlist: bool = True) -> tuple[TimeMachineMix, bool]:
    """The person's mix for the preset ``key``: made now (generated inline; dynamic with a linked playlist unless
    ``playlist`` is false) or the one they made before (``(mix, created)``; asking for the playlist again links one).
    Conflict when the preset can't be made now."""
    preset = get(key)
    _lock(db, user)
    existing = db.scalar(select(TimeMachineMix).where(TimeMachineMix.user_id == user.id, TimeMachineMix.preset == key)
                         .order_by(TimeMachineMix.created_at).limit(1))  # fmt: skip
    if existing is not None:
        if playlist and not (existing.dynamic and existing.playlist_id):
            mixes.link_playlist(db, user, existing, refresh=existing.refresh or preset.refresh)
        return existing, False
    sc = history.scope(db, user)
    available, reason = _available(db, user, key)
    if not available:
        raise Conflict(reason or "This preset can't be made now.")
    snap = mixes.generate(
        db, user, config(db, user, sc, key), origin="preset", inline=True, seed=_seed(user, key), preset=key
    )
    assert not isinstance(snap, TimeMachineJob)
    mix = db.get(TimeMachineMix, snap.mix_id)
    assert mix is not None
    mix.name = preset.name
    mix.refresh = preset.refresh
    if playlist:
        mixes.link_playlist(db, user, mix, refresh=preset.refresh)
    db.flush()
    return mix, True
