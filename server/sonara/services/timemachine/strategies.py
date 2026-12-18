"""Historical soundtrack configuration and strategies (decisions §6.2). **Built by BM (mixes).**

:class:`MixConfig` validates a soundtrack's configuration (unknown fields refused, defaults filled, per-field
messages). A strategy turns the configuration and the person's history into ranked :class:`Cand` idates; ``mixes``
filters them (restrictions, availability, owned only, quality, explicit content, recent plays), applies the diversity
caps and the length, mixes in discoveries, forgotten favorites and suggestions when asked, orders and stores them.

Every strategy reads history only through ``history`` (rollups for whole aggregated months, bounded raw reads
otherwise) and is deterministic: candidates come in a stable order (ties broken by recording key) and every random
choice uses the seeded ``random.Random`` of the generation, so the same configuration, seed and data give the same
soundtrack.

* ``most_played`` / ``most_listened``: by plays (then listening time) or by known listening time (warns when most plays
  have no known duration).
* ``historical_favorites``: played recordings that were favorites by the end of the period (only favorites whose date
  is known) or that you rate 4 or 5 today ("Your rating today"), then favorites of then you didn't play
  (``owned_then``).
* ``first_discoveries``: recordings whose first known listen falls in the period, in that order.
* ``forgotten_favorites``: recordings you played then that are forgotten favorites now: Forgotten Favorites' stored
  candidates by score (never ones you dismissed); with thresholds in the configuration (``forgotten``: plays over all
  your history, none for a long time, few recently), those applied to history; with ``rediscovered``: ones that had
  been forgotten and that you played again recently.
* ``representative``: a seeded sample weighted by plays, with diversity caps.
* ``chronological``: plays in the order they happened (repeats kept unless ``include_repeats`` is false), with when.
* ``deep_cuts``: played then, below the period's median plays, by an artist with at least 3 recordings played then.
* ``artist_journey``: one artist (``artist_id``): ``history`` (most played), ``introduction`` (first known listens in
  order), ``favorite_era`` (your peak quarter with them), ``forgotten``, ``then_and_now`` (then, plus suggestions of
  their later releases).
* ``custom``: what you played then, filtered by the configuration, sorted by ``sort``.
* ``on_this_day``: what you played on a date (``day``) in earlier years (``include_nearby``: also within ``window``
  days).
* ``top_artists``: what you played most by the 20 artists you played most then, the artists taking turns.
* ``forgotten_albums``: what you played of albums you played a lot then (``forgotten``: the same thresholds as for
  recordings, for the album as a whole), and nothing of them for a long time; album by album, in the albums' order.
* ``past_genres``: what you played most of the genres you listened to often then and rarely in the last 12 months.
"""

from __future__ import annotations

import math
import random
import statistics as stats_lib
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso
from sonara.models import Artist, Favorite, TimeMachineForgotten, Track, User, UserRating
from sonara.services.timemachine import history, items, periods, registry
from sonara.services.timemachine.history import HistoryScope, RecordingRow
from sonara.services.timemachine.periods import Period
from sonara.services.timemachine.preferences import TimeMachinePreferences

__all__ = [
    "JOURNEYS",
    "MAX_TRACKS",
    "REASONS",
    "AlbumThen",
    "Cand",
    "Context",
    "ForgottenRule",
    "GenreThen",
    "MixConfig",
    "candidates",
    "forgotten_albums",
    "past_genres",
    "validate",
]

MAX_TRACKS = 2000
MAX_SEED = 2**63 - 1
JOURNEYS = ("history", "introduction", "favorite_era", "forgotten", "then_and_now")
RECOMMENDATION_MODES = ("era_discovery", "then_and_now", "historical_library", "extended")
DEEP_CUT_MIN_RECORDINGS = 3
PREVIOUS_FAVORITES_TOP = 20
TOP_ARTISTS = 20
ALBUM_MIN_RECORDINGS = (
    3  # different recordings of an album you must have played: one hit isn't a favorite album
)
PAST_GENRE_SHARE = 0.05  # a genre you listened to often: at least this part of your plays then…
PAST_GENRE_PLAYS = 20  # …and this many plays
PAST_GENRE_LEFT = 0.25  # you rarely do now: less than this part of what it was
RECENT_DAYS = 365

# Why an entry is in a soundtrack (evidence ``reason`` and ``reason_label``).
REASONS: dict[str, str] = {
    "most_played": "Among your most played then",
    "most_listened": "Among what you listened to longest then",
    "historical_favorite": "A favorite of yours then",
    "rated": "Played then; your rating today",
    "first_discovery": "Your first known listen was in this period",
    "forgotten": "You played it a lot, then not for a long time",
    "rediscovered": "Forgotten for a long time, then played again recently",
    "representative": "Picked from what you played then",
    "chronological": "Played at this point",
    "deep_cut": "A less played recording by an artist you played a lot then",
    "artist_history": "Among your most played by this artist",
    "artist_introduction": "Among your first known listens of this artist",
    "artist_peak": "From your busiest quarter with this artist",
    "custom": "Played then",
    "on_this_day": "Played on this date",
    "on_this_day_nearby": "Played a few days from this date",
    "top_artist": "By one of the artists you played most then",
    "forgotten_album": "From an album you played a lot, then not for a long time",
    "past_genre": "Of a genre you listened to often then and rarely now",
    "recommendation": "A suggestion, not something you played",
}


# --- configuration --------------------------------------------------------------------------------------------------


def clean_name(value: str) -> str:
    """A soundtrack name on one line (control characters become spaces); ValueError when blank."""
    cleaned = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in value).strip()
    if not cleaned:
        raise ValueError("a name can't be blank")
    return cleaned[:200]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ForgottenRule(_Strict):
    """Forgotten-favorite thresholds for ``forgotten_favorites`` (and ``include_forgotten``); missing ones come from
    the person's ``forgotten`` preferences. ``rediscovered_days``: with ``rediscovered``, how recent the new plays
    must be (default 90)."""

    min_plays: int | None = Field(default=None, ge=1, le=1000)
    min_days_since: int | None = Field(default=None, ge=30, le=3650)
    max_recent_plays: int | None = Field(default=None, ge=0, le=20)
    recent_days: int | None = Field(default=None, ge=30, le=1825)
    rediscovered_days: int | None = Field(default=None, ge=7, le=365)


class SubstitutionChoice(_Strict):
    mode: Literal["exact", "equivalent", "related_approved"] | None = None
    unavailable: Literal["reference", "skip"] | None = None


class MixConfig(_Strict):
    """A soundtrack's configuration (decisions §6.2). ``periods``: period specs (empty: all your history)."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    periods: list[str] = Field(default_factory=list, max_length=periods.MAX_PERIODS)
    strategy: Literal[
        "most_played", "most_listened", "historical_favorites", "first_discoveries", "forgotten_favorites",
        "representative", "chronological", "deep_cuts", "artist_journey", "custom", "on_this_day",
        "top_artists", "forgotten_albums", "past_genres",
    ]  # fmt: skip
    max_tracks: int = Field(default=50, ge=1, le=MAX_TRACKS)
    target_minutes: int | None = Field(default=None, ge=1, le=6000)
    min_plays: int = Field(default=0, ge=0, le=1_000_000)
    min_listened_minutes: int = Field(default=0, ge=0, le=1_000_000)
    artist_max: int | None = Field(default=None, ge=1, le=MAX_TRACKS)
    album_max: int | None = Field(default=None, ge=1, le=MAX_TRACKS)
    genre_diversity: float = Field(default=0.0, ge=0.0, le=1.0)
    substitution: SubstitutionChoice | None = None
    include_repeats: bool = True
    exclude_recent_days: int = Field(default=0, ge=0, le=3650)
    include_forgotten: bool = False
    include_unavailable: bool | None = None
    include_discoveries: bool = False
    include_recommendations: bool = False
    recommendation_mode: Literal["era_discovery", "then_and_now", "historical_library", "extended"] = (
        "era_discovery"
    )
    chronological: bool = False
    owned_only: bool = False
    quality: Literal["any", "meets_profile"] = "any"
    shuffle: Literal["none", "shuffle", "spread_artists"] = "none"
    explicit: Literal["any", "clean_only"] = "any"
    artist_id: uuid.UUID | None = None
    journey: Literal["history", "introduction", "favorite_era", "forgotten", "then_and_now"] = "history"
    forgotten: ForgottenRule | None = None
    rediscovered: bool = False
    artist_scope: Literal["all", "previous_favorites"] = "all"
    sort: Literal["plays", "listened", "first", "last", "random"] = "plays"
    day: date | None = None
    window: int | None = Field(default=None, ge=0, le=7)
    include_nearby: bool = False
    seed: int | None = Field(default=None, ge=0, le=MAX_SEED)

    @field_validator("periods")
    @classmethod
    def _periods(cls, value: list[str]) -> list[str]:
        out = [v.strip() for v in value if v and v.strip()]
        for spec in out:
            periods.check_syntax(spec)
        return list(dict.fromkeys(out))

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        return None if value is None else clean_name(value)

    @model_validator(mode="after")
    def _together(self) -> MixConfig:
        if self.strategy == "artist_journey" and self.artist_id is None:
            raise ValueError("artist_id: an artist journey needs an artist")
        if (self.chronological or self.strategy == "chronological") and self.shuffle != "none":
            raise ValueError("shuffle: a soundtrack in the order it was played can't be shuffled")
        return self


def validate(raw: dict[str, Any]) -> MixConfig:
    """``raw`` as a :class:`MixConfig`; ValidationFailed with per-field messages."""
    try:
        return MixConfig.model_validate(raw)
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            name = ".".join(str(p) for p in err["loc"]) or "config"
            message = str(err["msg"]).removeprefix("Value error, ")
            if not err["loc"] and ": " in message:
                name, message = message.split(": ", 1)
            fields.setdefault(name, []).append(message)
        raise ValidationFailed(fields) from exc


# --- candidates -----------------------------------------------------------------------------------------------------


@dataclass
class Cand:
    """One candidate entry: a recording key, what it rests on and why it's here."""

    key: str
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    plays: int = 0
    listened_ms: int = 0
    unknown: int = 0
    first_at: datetime | None = None
    last_at: datetime | None = None
    kind: str = "memory"
    kinds: list[str] = field(default_factory=lambda: ["played"])
    reason: str = "most_played"
    extra: dict[str, Any] = field(default_factory=dict)
    played_at: datetime | None = None

    @classmethod
    def of(cls, row: RecordingRow, reason: str, **extra: Any) -> Cand:
        return cls(row.key, row.title, row.artist, row.album, row.plays, row.listened_ms, row.unknown_duration,
                   row.first_at, row.last_at, reason=reason, extra=dict(extra))  # fmt: skip

    def evidence(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kinds": list(self.kinds), "reason": self.reason,
                               "reason_label": self.extra.get("reason_label") or REASONS.get(self.reason)}  # fmt: skip
        if "played" in self.kinds:
            out.update(plays=self.plays, listened_ms=self.listened_ms, unknown_durations=self.unknown,
                       first_at=_iso(self.first_at), last_at=_iso(self.last_at))  # fmt: skip
        out.update({k: v for k, v in self.extra.items() if k != "reason_label" and not k.startswith("_")})
        return out


def _iso(value: datetime | None) -> str | None:
    return utc_iso(value)


@dataclass
class Context:
    """One generation: the person, their scope and preferences, the validated configuration, the resolved periods
    (``spans``: their merged local days, up to today), the seeded random generator, and what the strategy learned
    (warnings, notes, an artist restriction)."""

    db: Session
    user: User
    sc: HistoryScope
    config: MixConfig
    prefs: TimeMachinePreferences
    periods: list[Period]
    spans: list[tuple[date, date]]
    rng: random.Random
    warnings: set[str] = field(default_factory=set)
    notes: list[dict[str, str]] = field(default_factory=list)
    allowed_artists: set[uuid.UUID] | None = None  # only recordings credited to these artists
    first_known: date | None = None

    @property
    def today(self) -> date:
        return self.sc.today

    def note(self, code: str, message: str) -> None:
        if all(n["code"] != code for n in self.notes):
            self.notes.append({"code": code, "message": message})


def _rows(
    ctx: Context, *, keys: list[str] | None = None, order: history.Order = "plays"
) -> list[RecordingRow]:
    """Recordings played (counted) in the context's spans, merged across spans."""
    merged: dict[str, RecordingRow] = {}
    for a, b in ctx.spans:
        for row in history.recordings(ctx.db, ctx.sc, a, b, keys=keys):
            if row.key in merged:
                merged[row.key].merge(row)
            else:
                merged[row.key] = row
    out = list(merged.values())
    out.sort(key=_ORDER[order])
    return out


_FAR = datetime.max.replace(tzinfo=UTC)
_ORDER: dict[str, Any] = {
    "plays": lambda r: (-r.plays, -r.listened_ms, r.key),
    "listened": lambda r: (-r.listened_ms, -r.plays, r.key),
    "first": lambda r: (r.first_at or _FAR, r.key),
    "last": lambda r: (-(r.last_at.timestamp() if r.last_at else 0), r.key),
}


def _covers_all_history(ctx: Context) -> bool:
    return (ctx.first_known is not None and len(ctx.spans) == 1 and ctx.spans[0][0] <= ctx.first_known
            and ctx.spans[0][1] >= ctx.today)  # fmt: skip


def _artists_of(db: Session, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Credited artists (``statistics.credited_artists``) of library tracks."""
    from sonara.services import statistics

    ids = list(dict.fromkeys(track_ids))
    out: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    if not ids:
        return out
    table = Track.__table__
    credited = statistics.credited_artists(select(table.c.id).where(in_values(table.c.id, ids)))
    for track_id, artist_id in db.execute(select(credited.c.track_id, credited.c.artist_id).distinct()):
        out[track_id].add(artist_id)
    return out


def _artist_tracks(db: Session, artist_id: uuid.UUID) -> list[uuid.UUID]:
    from sonara.services import statistics

    credited = statistics.credited_artists()
    return list(db.scalars(select(credited.c.track_id).where(credited.c.artist_id == artist_id).distinct()))


def _local_end(day: date, tz: str) -> datetime:
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=ZoneInfo(tz)).astimezone(UTC)


# --- strategies -----------------------------------------------------------------------------------------------------


def _most_played(ctx: Context) -> Iterator[Cand]:
    for row in _rows(ctx):
        yield Cand.of(row, "most_played")


def _most_listened(ctx: Context) -> Iterator[Cand]:
    rows = _rows(ctx, order="listened")
    events = sum(r.events for r in rows)
    if events and sum(r.unknown_duration for r in rows) * 2 > events:
        ctx.warnings.add("unknown_durations")
        ctx.note("most_listened_unknown", "Most plays in this period don't say how long they lasted, so this list "
                 "leans on the plays that do.")  # fmt: skip
    for row in rows:
        yield Cand.of(row, "most_listened")


def _custom(ctx: Context) -> Iterator[Cand]:
    sort = ctx.config.sort
    rows = _rows(ctx, order="plays" if sort == "random" else sort)
    if sort == "random":
        rows.sort(key=lambda r: r.key)
        ctx.rng.shuffle(rows)
    for row in rows:
        yield Cand.of(row, "custom")


def _discoveries(ctx: Context) -> list[Cand]:
    """Recordings whose first known listen lies in a span, in that order."""
    out: dict[str, Cand] = {}
    for a, b in ctx.spans:
        rows = history.recordings(ctx.db, ctx.sc, a, b)
        known = history.played_before(ctx.db, ctx.sc, [r.key for r in rows], a)
        for row in rows:
            if row.key not in known and row.key not in out:
                out[row.key] = Cand.of(row, "first_discovery")
    return sorted(out.values(), key=lambda c: (c.first_at or _FAR, c.key))


def _first_discoveries(ctx: Context) -> Iterator[Cand]:
    yield from _discoveries(ctx)


def _representative(ctx: Context) -> Iterator[Cand]:
    rows = sorted(_rows(ctx), key=lambda r: r.key)
    # Efraimidis-Spirakis: a weighted sample without replacement (weight = plays), seeded
    keyed = [(ctx.rng.random() ** (1.0 / max(1, r.plays)), r) for r in rows]
    keyed.sort(key=lambda item: (-item[0], item[1].key))
    for _, row in keyed:
        yield Cand.of(row, "representative")


def _chronological(ctx: Context) -> Iterator[Cand]:
    seen: set[str] = set()
    for a, b in ctx.spans:
        for e in history.day_events(ctx.db, ctx.sc, a, b):
            if not e.counted:
                continue
            if not ctx.config.include_repeats:
                if e.key in seen:
                    continue
                seen.add(e.key)
            yield Cand(e.key, e.title_snapshot, e.artist_snapshot, e.album_snapshot, plays=1,
                       listened_ms=e.played_ms if e.duration_known else 0, unknown=0 if e.duration_known else 1,
                       first_at=e.started_at, last_at=e.started_at, reason="chronological",
                       extra={"time_precision": e.time_precision, "event_id": str(e.id)},
                       played_at=e.started_at)  # fmt: skip


def _historical_favorites(ctx: Context) -> Iterator[Cand]:
    db, user = ctx.db, ctx.user
    end = max(b for _, b in ctx.spans)
    cutoff = _local_end(end, ctx.sc.tz)
    favs = dict(db.execute(select(Favorite.entity_id, Favorite.created_at).where(
        Favorite.user_id == user.id, Favorite.entity_type == "track", Favorite.date_known.is_(True),
        Favorite.created_at < cutoff)).all())  # fmt: skip
    rated = dict(db.execute(select(UserRating.track_id, UserRating.rating).where(
        UserRating.user_id == user.id, UserRating.rating >= 4)).all())  # fmt: skip
    rows = _rows(ctx)
    played: set[str] = set()
    for row in rows:
        played.add(row.key)
        if row.track_id is None:
            continue
        fav_at = favs.get(row.track_id)
        rating = rated.get(row.track_id)
        if fav_at is None and rating is None:
            continue
        cand = Cand.of(row, "historical_favorite" if fav_at is not None else "rated")
        if fav_at is not None:
            cand.kinds.append("favorite")
            cand.extra["favorite_since"] = fav_at.astimezone(ZoneInfo(ctx.sc.tz)).date().isoformat()
        if rating is not None:
            cand.kinds.append("rating")
            cand.extra["rating_today"] = rating
        yield cand
    for track_id, fav_at in sorted(favs.items(), key=lambda kv: (-kv[1].timestamp(), str(kv[0]))):
        key = f"t:{track_id}"
        if key in played or ctx.sc.exclusions.excludes_key(key):
            continue
        yield Cand(key, kind="owned_then", kinds=["favorite", "owned"], reason="historical_favorite",
                   extra={"favorite_since": fav_at.astimezone(ZoneInfo(ctx.sc.tz)).date().isoformat()})  # fmt: skip


def _rule(ctx: Context) -> dict[str, int]:
    pref = ctx.prefs.forgotten
    given = ctx.config.forgotten or ForgottenRule()
    return {"min_plays": given.min_plays or pref.min_plays,
            "min_days_since": given.min_days_since or pref.min_days_since,
            "max_recent_plays": given.max_recent_plays if given.max_recent_plays is not None else pref.max_recent_plays,
            "recent_days": given.recent_days or pref.recent_days,
            "rediscovered_days": given.rediscovered_days or 90}  # fmt: skip


def _dismissed(ctx: Context) -> set[str]:
    return set(ctx.db.scalars(select(TimeMachineForgotten.recording_key).where(
        TimeMachineForgotten.user_id == ctx.user.id, TimeMachineForgotten.state == "dismissed")))  # fmt: skip


def _recent_uncertain(ctx: Context, recent_days: int) -> bool:
    """Whether recent listening may be missing (history collection off or paused lately, or the newest play is
    older than the recent window): forgotten favorites are then uncertain."""
    from sonara.services.timemachine import coverage

    if not ctx.user.history_enabled:
        return True
    since = ctx.today - timedelta(days=recent_days)
    for pause in coverage.pauses(ctx.db, ctx.sc):
        end = (datetime.fromisoformat(pause["to"]).astimezone(ZoneInfo(ctx.sc.tz)).date() if pause.get("to")
               else ctx.today)  # fmt: skip
        if end >= since:
            return True
    bounds = history.first_last(ctx.db, ctx.sc)
    return bounds is None or bounds[1] < since


def _forgotten(ctx: Context, *, keys: list[str] | None = None) -> list[Cand]:
    """Forgotten favorites among the recordings played in the spans (``keys``: only these). With the person's own
    thresholds these are Forgotten Favorites' stored candidates (``forgotten.candidates``: scored, dismissed ones
    left out, uncertain ones flagged), so a soundtrack and the Forgotten Favorites page agree; thresholds given in
    the configuration (or ``rediscovered``) are applied to history here."""
    if ctx.config.forgotten is None and not ctx.config.rediscovered:
        stored = _stored_forgotten(ctx, keys)
        if stored is not None:
            return stored
    return _forgotten_by_rule(ctx, keys=keys)


def _stored_forgotten(ctx: Context, keys: list[str] | None) -> list[Cand] | None:
    """The stored candidates played in the spans, by score. Forgotten Favorites is computed now when it never was and
    the history is small (``forgotten.ensure``); None while it has never been computed (its job is queued: the
    thresholds apply meanwhile). Computed and none found: none."""
    from sonara.services.timemachine import forgotten, rediscovery

    forgotten.ensure(ctx.db, ctx.user, ctx.sc)
    if rediscovery.last_run(ctx.db, ctx.user.id, "forgotten") is None:
        return None
    stored = forgotten.candidates(ctx.db, ctx.user, limit=MAX_TRACKS)
    wanted = set(keys) if keys is not None else None
    stored = [s for s in stored if not ctx.sc.exclusions.excludes_key(s.recording_key)
              and (wanted is None or s.recording_key in wanted)]  # fmt: skip
    if not stored:
        return []
    played = {r.key: r for r in _rows(ctx, keys=[s.recording_key for s in stored])}
    out = []
    for s in stored:
        row = played.get(s.recording_key)
        if row is None:
            continue
        if s.uncertain:
            ctx.warnings.add("recent_history_incomplete")
        out.append(Cand.of(row, "forgotten", forgotten_id=str(s.id), score=round(float(s.score), 4),
                           uncertain=bool(s.uncertain)))  # fmt: skip
    return out


def _forgotten_by_rule(ctx: Context, *, keys: list[str] | None = None) -> list[Cand]:
    rule = _rule(ctx)
    rows = _rows(ctx, keys=keys)
    if not rows:
        return []
    dismissed = _dismissed(ctx)
    rows = [r for r in rows if r.key not in dismissed]
    if _recent_uncertain(ctx, rule["recent_days"]):
        ctx.warnings.add("recent_history_incomplete")
    if ctx.config.rediscovered:
        return _rediscovered(ctx, rows, rule)
    wanted = [r.key for r in rows]
    totals = {r.key: r for r in rows} if _covers_all_history(ctx) else history.recording_totals(
        ctx.db, ctx.sc, wanted)  # fmt: skip
    since = ctx.today - timedelta(days=rule["min_days_since"])
    zone = ZoneInfo(ctx.sc.tz)
    keep = []
    for row in rows:
        total = totals.get(row.key)
        if total is None or total.plays < rule["min_plays"] or total.last_at is None:
            continue
        if total.last_at.astimezone(zone).date() > since:
            continue
        keep.append((row, total))
    if rule["recent_days"] > rule["min_days_since"] and keep:
        recent = {r.key: r.plays for r in history.recordings(
            ctx.db, ctx.sc, ctx.today - timedelta(days=rule["recent_days"] - 1), ctx.today,
            keys=[r.key for r, _ in keep])}  # fmt: skip
        keep = [(r, t) for r, t in keep if recent.get(r.key, 0) <= rule["max_recent_plays"]]
    out = []
    for row, total in keep:
        out.append(Cand.of(row, "forgotten", plays_all_time=total.plays,
                           last_known_play=total.last_at.astimezone(zone).date().isoformat()
                           if total.last_at else None))  # fmt: skip
    return out


def _rediscovered(ctx: Context, rows: list[RecordingRow], rule: dict[str, int]) -> list[Cand]:
    recent_lo = ctx.today - timedelta(days=rule["rediscovered_days"] - 1)
    recent = {r.key: r for r in history.recordings(ctx.db, ctx.sc, recent_lo, ctx.today,
                                                   keys=[r.key for r in rows])}  # fmt: skip
    if not recent or ctx.first_known is None or ctx.first_known >= recent_lo:
        return []
    before = {r.key: r for r in history.recordings(ctx.db, ctx.sc, history.month_start(ctx.first_known),
                                                   recent_lo - timedelta(days=1), keys=list(recent))}  # fmt: skip
    zone = ZoneInfo(ctx.sc.tz)
    out = []
    for key, now in recent.items():
        then = before.get(key)
        if then is None or then.plays < rule["min_plays"] or then.last_at is None or now.first_at is None:
            continue
        gap = (now.first_at.astimezone(zone).date() - then.last_at.astimezone(zone).date()).days
        if gap < rule["min_days_since"]:
            continue
        cand = Cand.of(now, "rediscovered", plays_before=then.plays,
                       forgotten_days=gap, last_known_play_before=then.last_at.astimezone(zone).date().isoformat())  # fmt: skip
        out.append(cand)
    out.sort(key=lambda c: (-c.plays, c.key))
    return out


def _forgotten_favorites(ctx: Context) -> Iterator[Cand]:
    yield from _forgotten(ctx)  # by score (stored candidates) or by plays then


def _deep_cuts(ctx: Context) -> Iterator[Cand]:
    rows = [r for r in _rows(ctx) if r.plays > 0]
    if not rows:
        return
    median = stats_lib.median(r.plays for r in rows)
    artists = _artists_of(ctx.db, [r.track_id for r in rows if r.track_id is not None])
    played_by: dict[uuid.UUID, int] = defaultdict(int)
    plays_by: dict[uuid.UUID, int] = defaultdict(int)
    for row in rows:
        if row.track_id is None:
            continue
        for artist in artists.get(row.track_id, ()):
            played_by[artist] += 1
            plays_by[artist] += row.plays
    found = []
    for row in rows:
        if row.track_id is None or row.plays >= median:
            continue
        eligible = [a for a in artists.get(row.track_id, ()) if played_by[a] >= DEEP_CUT_MIN_RECORDINGS]
        if not eligible:
            continue
        lead = max(eligible, key=lambda a: (plays_by[a], str(a)))
        found.append((plays_by[lead], row, lead))
    found.sort(key=lambda item: (-item[0], -item[1].plays, item[1].key))
    for _, row, lead in found:
        yield Cand.of(row, "deep_cut", artist_id=str(lead), median_plays=median)


def _artist_journey(ctx: Context) -> Iterator[Cand]:
    artist_id = ctx.config.artist_id
    assert artist_id is not None
    if ctx.db.get(Artist, artist_id) is None:
        raise NotFound("Artist not found.")
    keys = [f"t:{t}" for t in _artist_tracks(ctx.db, artist_id)]
    if not keys:
        return
    journey = ctx.config.journey
    if journey == "history":
        for row in _rows(ctx, keys=keys):
            yield Cand.of(row, "artist_history")
    elif journey == "introduction":
        totals = history.recording_totals(ctx.db, ctx.sc, keys)
        zone = ZoneInfo(ctx.sc.tz)
        rows = [r for r in totals.values() if r.first_at is not None and r.plays > 0
                and any(a <= r.first_at.astimezone(zone).date() <= b for a, b in ctx.spans)]  # fmt: skip
        rows.sort(key=_ORDER["first"])
        for row in rows:
            yield Cand.of(row, "artist_introduction")
    elif journey == "favorite_era":
        yield from _peak_quarter(ctx, keys)
    elif journey == "forgotten":
        yield from _forgotten(ctx, keys=keys)
    else:
        then = _rows(ctx, keys=keys)
        for row in then[: max(1, ctx.config.max_tracks // 2)]:
            yield Cand.of(row, "artist_history")
        tracks = {uuid.UUID(k[2:]) for k in keys}
        for cand in _recommended(ctx, "then_and_now", limit=ctx.config.max_tracks):
            track_id = cand.extra.get("_track_id")
            if track_id in tracks:
                yield cand


def _peak_quarter(ctx: Context, keys: list[str]) -> Iterator[Cand]:
    """The artist's recordings in your busiest quarter with them (within the spans)."""
    best: tuple[int, date, date] | None = None
    for a, b in ctx.spans:
        for year in range(a.year, b.year + 1):
            ya, yb = max(a, date(year, 1, 1)), min(b, date(year, 12, 31))
            if sum(r.plays for r in history.recordings(ctx.db, ctx.sc, ya, yb, keys=keys)) == 0:
                continue
            for q in range(4):
                qa = max(ya, date(year, 3 * q + 1, 1))
                qb = min(yb, history.month_end(date(year, 3 * q + 3, 1)))
                if qa > qb:
                    continue
                plays = sum(r.plays for r in history.recordings(ctx.db, ctx.sc, qa, qb, keys=keys))
                if plays and (best is None or plays > best[0]):
                    best = (plays, qa, qb)
    if best is None:
        return
    _, qa, qb = best
    for row in history.recordings(ctx.db, ctx.sc, qa, qb, keys=keys):
        yield Cand.of(row, "artist_peak", peak_start=qa.isoformat(), peak_end=qb.isoformat())


def _on_this_day(ctx: Context) -> Iterator[Cand]:
    from sonara.services.timemachine import on_this_day

    day = ctx.config.day or ctx.today
    window = ctx.config.window if ctx.config.window is not None else ctx.prefs.on_this_day_window
    yield from on_this_day.candidates(
        ctx.db, ctx.sc, day, window=window, include_nearby=ctx.config.include_nearby
    )


def _top_artists(ctx: Context) -> Iterator[Cand]:
    """The most played recordings of the most played artists of the spans: first each artist's most played one, then each
    one's second, so no artist is left out of a short list. A duet comes once, with the artist played more."""
    rows = _rows(ctx)
    library = {r.track_id: r for r in rows if r.track_id is not None}
    visible = history.visible_tracks(ctx.db, ctx.sc, list(library))
    tracks = {t: r for t, r in library.items() if t in visible}
    top = history.artists(ctx.db, ctx.sc, ctx.today, ctx.today, limit=TOP_ARTISTS,
                          rows=history.VisibleRows(tracks, 0, 0)).items  # fmt: skip
    credited = _artists_of(ctx.db, tracks)
    queues: list[tuple[int, uuid.UUID, list[RecordingRow]]] = []
    taken: set[uuid.UUID] = set()
    for rank, artist in enumerate(top, start=1):
        theirs = [r for t, r in tracks.items() if t not in taken and artist.id in credited.get(t, ())]
        taken.update(r.track_id for r in theirs if r.track_id is not None)
        queues.append((rank, artist.id, theirs))  # (``rows`` is most played first, and so is this)
    for turn in range(max((len(theirs) for _, _, theirs in queues), default=0)):
        for rank, artist_id, theirs in queues:
            if turn < len(theirs):
                yield Cand.of(theirs[turn], "top_artist", artist_id=str(artist_id), artist_rank=rank)


def _forgotten_albums(ctx: Context) -> Iterator[Cand]:
    """Albums played a lot in the spans and not at all for a long time: what was played of them, in the album's order.
    A single song that stayed is enough for an album not to be forgotten."""
    rule = _rule(ctx)
    found = forgotten_albums(ctx.db, ctx.sc, _rows(ctx), min_plays=rule["min_plays"],
                             min_days_since=rule["min_days_since"], recent_days=rule["recent_days"],
                             max_recent_plays=rule["max_recent_plays"])  # fmt: skip
    if found and _recent_uncertain(ctx, rule["recent_days"]):
        ctx.warnings.add("recent_history_incomplete")
    for album in found:
        for row in album.rows:
            yield Cand.of(row, "forgotten_album", album_id=str(album.id), album_plays=album.plays,
                          last_known_play=album.last_day.isoformat() if album.last_day else None)  # fmt: skip


@dataclass
class AlbumThen:
    """An album of :func:`forgotten_albums`: its plays in the range asked about, ``rows`` (what was played of it, in the
    album's order) and the day it was last played."""

    id: uuid.UUID
    plays: int
    rows: list[RecordingRow]
    last_day: date | None


def forgotten_albums(
    db: Session,
    sc: HistoryScope,
    rows: Iterable[RecordingRow],
    *,
    min_plays: int,
    min_days_since: int,
    recent_days: int,
    max_recent_plays: int,
) -> list[AlbumThen]:
    """The albums among ``rows`` (recordings with their plays in some range) with at least ``min_plays`` plays of at least
    :data:`ALBUM_MIN_RECORDINGS` different recordings, none of them played in the last ``min_days_since`` days and at most
    ``max_recent_plays`` in the last ``recent_days``; most played first. Only what the person may see."""
    library = {r.track_id: r for r in rows if r.track_id is not None and r.plays > 0}
    visible = history.visible_tracks(db, sc, list(library))
    t = Track.__table__
    place: dict[uuid.UUID, tuple[int, int, str]] = {}
    groups: dict[uuid.UUID, list[RecordingRow]] = defaultdict(list)
    if visible:
        stmt = select(t.c.id, t.c.album_id, t.c.disc_number, t.c.track_number).where(
            in_values(t.c.id, sorted(visible)), t.c.album_id.is_not(None)
        )
        for track_id, album_id, disc, number in db.execute(stmt):
            place[track_id] = (disc or 1, number or 10_000, str(track_id))
            groups[album_id].append(library[track_id])
    groups = {a: theirs for a, theirs in groups.items()
              if len(theirs) >= ALBUM_MIN_RECORDINGS and sum(r.plays for r in theirs) >= min_plays}  # fmt: skip
    if not groups:
        return []
    # every track of these albums counts, also one that wasn't played then
    on_album: dict[uuid.UUID, uuid.UUID] = dict(
        db.execute(select(t.c.id, t.c.album_id).where(in_values(t.c.album_id, list(groups)))).all()
    )
    window = max(recent_days, min_days_since)
    since = sc.today - timedelta(days=min_days_since - 1)
    zone = ZoneInfo(sc.tz)
    recent: dict[uuid.UUID, int] = defaultdict(int)
    lately: set[uuid.UUID] = set()
    for row in history.recordings(db, sc, sc.today - timedelta(days=window - 1), sc.today,
                                  keys=[f"t:{i}" for i in on_album]):  # fmt: skip
        if row.track_id is None:
            continue
        album_id = on_album[row.track_id]
        recent[album_id] += row.plays
        if row.last_at is not None and row.last_at.astimezone(zone).date() >= since:
            lately.add(album_id)
    totals = history.recording_totals(db, sc, [f"t:{i}" for i, a in on_album.items() if a not in lately])
    last: dict[uuid.UUID, date] = {}
    for total in totals.values():
        if total.track_id is not None and total.last_at is not None:
            album_id, day = on_album[total.track_id], total.last_at.astimezone(zone).date()
            last[album_id] = max(last.get(album_id, day), day)
    out = [AlbumThen(a, sum(r.plays for r in theirs), sorted(theirs, key=lambda r: place[r.track_id]),  # type: ignore[index]
                     last.get(a))
           for a, theirs in groups.items()
           if a not in lately and (recent[a] <= max_recent_plays or recent_days <= min_days_since)]  # fmt: skip
    out.sort(key=lambda album: (-album.plays, str(album.id)))
    return out


@dataclass(frozen=True)
class GenreThen:
    """A genre of :func:`past_genres`: its part of the plays then and in the last 12 months."""

    id: uuid.UUID
    plays: int
    share: float
    recent_plays: int
    recent_share: float


def past_genres(
    db: Session, sc: HistoryScope, then: Sequence[RecordingRow] | history.VisibleRows
) -> list[GenreThen]:
    """The genres that were at least :data:`PAST_GENRE_SHARE` of ``then`` (with :data:`PAST_GENRE_PLAYS` plays) and are
    less than a quarter of that part in the last 12 months; most played then first. Nothing without enough plays in the
    last 12 months: then it isn't the genre that was left."""
    today = sc.today
    before = {g.id: g for g in history.genres(db, sc, today, today, limit=None, rows=then).items}
    plays = sum(g.plays for g in before.values())
    recent = history.genres(db, sc, today - timedelta(days=RECENT_DAYS - 1), today, limit=None).items
    recent_plays = sum(g.plays for g in recent)
    if not plays or recent_plays < PAST_GENRE_PLAYS:
        return []
    now = {g.id: g.plays for g in recent}
    out = []
    for genre_id, g in before.items():
        share, left = g.plays / plays, now.get(genre_id, 0) / recent_plays
        if share >= PAST_GENRE_SHARE and g.plays >= PAST_GENRE_PLAYS and left < share * PAST_GENRE_LEFT:
            out.append(GenreThen(genre_id, g.plays, round(share, 4), now.get(genre_id, 0), round(left, 4)))
    out.sort(key=lambda g: (-g.plays, str(g.id)))
    return out


def _past_genres(ctx: Context) -> Iterator[Cand]:
    """Recordings of :func:`past_genres`, most played then first. "Then" never reaches into the last 12 months."""
    limit = ctx.today - timedelta(days=RECENT_DAYS)
    ctx.spans = [(a, min(b, limit)) for a, b in ctx.spans if a <= limit]
    if not ctx.spans:
        return
    rows = _rows(ctx)
    split = history.visible_rows(ctx.db, ctx.sc, rows)
    wanted = {g.id: g for g in past_genres(ctx.db, ctx.sc, split)}
    if not wanted:
        ctx.note("no_past_genres", "No genre was a regular part of your listening then and rare in the last 12 "
                 "months.")  # fmt: skip
        return
    of = _genres_of(ctx.db, split.tracks)
    for row in rows:
        mine = (
            [wanted[g] for g in of.get(row.track_id, ()) if g in wanted] if row.track_id is not None else []
        )
        if mine:
            lead = max(mine, key=lambda g: (g.plays, str(g.id)))
            yield Cand.of(row, "past_genre", genre_id=str(lead.id), genre_share_then=lead.share,
                          genre_share_recently=lead.recent_share)  # fmt: skip


def _genres_of(db: Session, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, set[uuid.UUID]]:
    """The genres a play of these tracks counts for (``statistics.effective_genres``)."""
    from sonara.services import statistics

    ids = list(track_ids)
    out: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    if ids:
        table = Track.__table__
        found = statistics.effective_genres(select(table.c.id).where(in_values(table.c.id, ids)))
        for track_id, genre_id in db.execute(select(found.c.track_id, found.c.genre_id)):
            out[track_id].add(genre_id)
    return out


def _recommended(ctx: Context, mode: str, *, limit: int) -> list[Cand]:
    """Suggestions for the periods from nostalgia recommendations (``recommend.for_period``), labeled as
    suggestions."""
    from sonara.services.timemachine import recommend

    out: list[Cand] = []
    for period in ctx.periods:
        for row in recommend.for_period(ctx.db, ctx.user, period, mode, limit=limit):
            out.append(_from_row(row))
    return out


def _from_row(row: items.Row) -> Cand:
    evidence = dict(row.evidence)
    kinds = list(evidence.pop("kinds", None) or ["recommended"])
    reason_label = evidence.pop("reason", None)
    kind = row.kind if row.kind in ("recommendation", "owned_then", "memory") else "recommendation"
    if kind == "memory" and "played" not in kinds:
        kind = "recommendation"
    if kind != "memory" and "played" in kinds:
        kinds = [k for k in kinds if k != "played"]
    if kind == "recommendation" and "recommended" not in kinds:
        kinds.append("recommended")
    extra = {k: v for k, v in evidence.items() if k not in ("plays", "listened_ms")}
    extra["reason_label"] = reason_label or REASONS["recommendation"]
    extra["_track_id"] = row.substitution.track_id if row.substitution else None
    from sonara.services.timemachine import keys as rkeys

    if extra["_track_id"] is None:
        extra["_track_id"] = rkeys.track_id(row.key)
    return Cand(row.key, row.title, row.artist, row.album, kind=kind, kinds=kinds, reason="recommendation",
                extra=extra)  # fmt: skip


STRATEGY_FUNCTIONS: dict[str, Any] = {
    "most_played": _most_played,
    "most_listened": _most_listened,
    "historical_favorites": _historical_favorites,
    "first_discoveries": _first_discoveries,
    "forgotten_favorites": _forgotten_favorites,
    "representative": _representative,
    "chronological": _chronological,
    "deep_cuts": _deep_cuts,
    "artist_journey": _artist_journey,
    "custom": _custom,
    "on_this_day": _on_this_day,
    "top_artists": _top_artists,
    "forgotten_albums": _forgotten_albums,
    "past_genres": _past_genres,
}
assert set(STRATEGY_FUNCTIONS) == set(registry.STRATEGIES)


def previous_favorite_artists(ctx: Context) -> set[uuid.UUID]:
    """The top artists of the spans that aren't among the top artists of the last 12 months."""
    then: set[uuid.UUID] = set()
    for a, b in ctx.spans:
        then.update(e.id for e in history.artists(ctx.db, ctx.sc, a, b, limit=PREVIOUS_FAVORITES_TOP).items)
    recent = {e.id for e in history.artists(ctx.db, ctx.sc, ctx.today - timedelta(days=364), ctx.today,
                                            limit=PREVIOUS_FAVORITES_TOP).items}  # fmt: skip
    return then - recent


def candidates(ctx: Context) -> Iterator[Cand]:
    """The strategy's ranked candidates (lazily: callers stop once they have enough)."""
    if ctx.config.artist_scope == "previous_favorites":
        ctx.allowed_artists = previous_favorite_artists(ctx)
    fn = STRATEGY_FUNCTIONS[ctx.config.strategy]
    return iter(fn(ctx))


def mixins(ctx: Context) -> list[tuple[str, list[Cand]]]:
    """Extra candidates the configuration asks for (discoveries, forgotten favorites, suggestions), each list
    ranked."""
    out: list[tuple[str, list[Cand]]] = []
    strategy = ctx.config.strategy
    if strategy in ("chronological", "on_this_day"):
        return out
    if ctx.config.include_discoveries and strategy != "first_discoveries":
        found = _discoveries(ctx)
        found.sort(key=lambda c: (-c.plays, c.key))
        out.append(("discoveries", found))
    if ctx.config.include_forgotten and strategy != "forgotten_favorites":
        out.append(("forgotten", _forgotten(ctx)))
    if ctx.config.include_recommendations:
        out.append(("recommendations", _recommended(ctx, ctx.config.recommendation_mode,
                                                    limit=max(1, ctx.config.max_tracks // 5))))  # fmt: skip
    return out


def rng(seed: int) -> random.Random:
    """The seeded generator of a generation (variety, not security)."""
    return random.Random(seed)  # noqa: S311 - variety, not security


def seed_for(base: int, *parts: object) -> int:
    """A seed derived from ``base`` and ``parts`` (stable across processes)."""
    import hashlib

    digest = hashlib.sha256(":".join([str(base), *(str(p) for p in parts)]).encode()).digest()
    return int.from_bytes(digest[:8], "big") & MAX_SEED


def default_caps(config: MixConfig) -> tuple[int | None, int | None]:
    """``(artist_max, album_max)``: the configuration's, or for ``representative`` a cap that keeps it varied."""
    if config.strategy == "representative":
        return (config.artist_max or max(2, math.ceil(config.max_tracks / 8)),
                config.album_max or max(2, math.ceil(config.max_tracks / 8)))  # fmt: skip
    return config.artist_max, config.album_max
