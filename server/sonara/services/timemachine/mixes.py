"""Historical soundtracks (decisions §6.2 to 6.4). **Built by BM (mixes).**

A *mix* is a definition (strategy, validated configuration, base seed, periods); each generation stores a frozen
*snapshot* (configuration with every default filled, the seed used, the algorithm and data versions, coverage and
counts) and its ordered *entries* (recording key, the labels of then, entry kind, evidence, when it was played for
chronological ones, and what plays instead with its reason). Generation is deterministic: the same configuration,
seed and data (``data_version``) give the same entries (seeded ``random.Random``, stable sorts with recording-key
tie-breaks).

**Selecting.** The strategy (``strategies``) ranks candidates lazily; they are checked in chunks: the person's
restrictions (hidden ones are counted, never named), the artist scope, ``min_plays``/``min_listened_minutes``,
``exclude_recent_days``, what plays now (``identity.resolve`` with the configuration's or the person's substitution
mode; a recording nothing can play is a reference, or skipped when ``include_unavailable`` is false or
``owned_only``), ``quality`` (``meets_profile``: the playing track's Quality assessment is ``preferred`` or
``acceptable``), ``explicit`` (``clean_only`` leaves out recordings marked explicit), then the diversity caps
(``artist_max``, ``album_max``, ``genre_diversity``: at most ``ceil(max_tracks * (1 - diversity))`` per genre) and
the length (``max_tracks``, ``target_minutes`` over known durations). Chronological replays keep repeats and their
order, so the caps don't apply to them. Discoveries, forgotten favorites and suggestions asked for are each given a
fifth of the places (at least one), spread evenly through the list, and labeled; places they can't fill go back to
the strategy. Then ``chronological`` sorts by when, ``shuffle`` shuffles (seeded) and ``spread_artists`` keeps the
same artist apart.

**Inline or a job.** Generation runs inline when its reads are small (at most :data:`INLINE_RAW_MONTHS` months
that aren't aggregated yet; chronological replays read lazily); otherwise :func:`generate` returns the queued
``mix`` job, whose result names the snapshot. Every generation emits ``timemachine.historical_mix_generated`` (ids
and counts) and the realtime ``timemachine.mix.ready``.

**Saving and dynamic playlists.** :func:`save_playlist` makes a new playlist from a snapshot (one ``playlist.created``
hook); it never changes afterwards (``snapshot.saved_playlist_id`` records it). A *dynamic* mix links one playlist
(``mix.playlist_id``) that :func:`refresh_dynamic` replaces on the mix's cadence through the playlist service (a Vault
revision first, Vault protection for ``playlist.replace``), shown as "Updated by Time Machine". Turning ``dynamic``
off freezes the playlist; deleting a mix keeps every playlist.
"""

from __future__ import annotations

import itertools
import math
import random
import secrets
import uuid
from collections import Counter, deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, insert, select, text, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import (
    ExternalRecording,
    Playlist,
    PlaylistEntry,
    RecordingQualityStatus,
    TimeMachineJob,
    TimeMachineMix,
    TimeMachineMixEntry,
    TimeMachineMixSnapshot,
    User,
)
from sonara.services import audit
from sonara.services import playlists as playlist_service
from sonara.services.timemachine import (
    coverage,
    events,
    history,
    identity,
    items,
    jobs,
    overview,
    periods,
    preferences,
    registry,
    shares,
    strategies,
)
from sonara.services.timemachine import keys as rkeys
from sonara.services.timemachine.history import HistoryScope
from sonara.services.timemachine.items import Substitution
from sonara.services.timemachine.periods import Period
from sonara.services.timemachine.strategies import Cand, Context, MixConfig

__all__ = [
    "ALGORITHM",
    "INLINE_RAW_MONTHS",
    "KEEP_SNAPSHOTS",
    "delete_mix",
    "detail",
    "due_for_refresh",
    "generate",
    "get_mix",
    "get_snapshot",
    "latest_snapshot",
    "link_playlist",
    "list_mixes",
    "list_snapshots",
    "mix_out",
    "refresh_dynamic",
    "regenerate",
    "save_playlist",
    "share_snapshot",
    "snapshot_by_number",
    "snapshot_detail",
    "snapshot_summary",
    "suggestions",
    "update_mix",
]

ALGORITHM = registry.ALGORITHM_VERSIONS["mixes"]
INLINE_RAW_MONTHS = 6  # more months read from raw events than this: a ``mix`` job
CHRONOLOGICAL_INLINE_DAYS = 92  # a chronological replay without repeats reads every play of its span
KEEP_SNAPSHOTS = 30  # snapshots kept per mix (newest; saved ones always)
CHUNK = 200
MIX_IN_SHARE = 5  # each mix-in gets max_tracks // 5 places (at least one)
UPDATED_BY = "Updated by Time Machine"
_STATES = ("sufficient", "partial", "aggregate_only", "none", "excluded")  # best to worst
_CADENCE_DAYS = {"daily": 1, "weekly": 7}


# --- ownership ------------------------------------------------------------------------------------------------------


def get_mix(db: Session, user: User, mix_id: uuid.UUID, *, lock: bool = False) -> TimeMachineMix:
    """The person's own mix (NotFound for anyone else's)."""
    stmt = select(TimeMachineMix).where(TimeMachineMix.id == mix_id, TimeMachineMix.user_id == user.id)
    if lock:
        stmt = stmt.with_for_update()
    mix = db.scalar(stmt)
    if mix is None:
        raise NotFound("Soundtrack not found.")
    return mix


def get_snapshot(db: Session, user: User, snapshot_id: uuid.UUID) -> TimeMachineMixSnapshot:
    snap = db.scalar(select(TimeMachineMixSnapshot).where(TimeMachineMixSnapshot.id == snapshot_id,
                                                          TimeMachineMixSnapshot.user_id == user.id))  # fmt: skip
    if snap is None:
        raise NotFound("Snapshot not found.")
    return snap


def latest_snapshot(db: Session, mix: TimeMachineMix) -> TimeMachineMixSnapshot | None:
    return db.scalar(select(TimeMachineMixSnapshot).where(TimeMachineMixSnapshot.mix_id == mix.id)
                     .order_by(TimeMachineMixSnapshot.number.desc()).limit(1))  # fmt: skip


# --- generation -----------------------------------------------------------------------------------------------------


def _new_seed() -> int:
    return secrets.randbits(63)


def _resolve(db: Session, sc: HistoryScope, cfg: MixConfig) -> list[Period]:
    if cfg.strategy == "on_this_day":
        return []
    if not cfg.periods:
        if cfg.strategy == "artist_journey" and cfg.journey == "then_and_now" and cfg.artist_id is not None:
            return _then_and_now_periods(db, sc, cfg.artist_id)
        return []
    return periods.resolve_many(db, sc, cfg.periods)


THEN_AND_NOW_RECENT_DAYS = 90


def _then_and_now_periods(db: Session, sc: HistoryScope, artist_id: uuid.UUID) -> list[Period]:
    """An artist journey's "then and now" without periods: "then" is your earliest year with the artist (their
    recordings' first counted plays, from the rollups) and "now" the last 90 days. Worked out at each generation, so
    a refresh moves "now" along. Nothing when you haven't played them."""
    keys = [f"t:{t}" for t in strategies._artist_tracks(db, artist_id)]
    firsts = [r.first_at for r in history.recording_totals(db, sc, keys).values() if r.plays and r.first_at]
    if not firsts:
        return []
    then = periods.resolve(db, sc, f"year:{min(firsts).astimezone(ZoneInfo(sc.tz)).year}")
    recent = sc.today - timedelta(days=THEN_AND_NOW_RECENT_DAYS - 1)
    now = periods.resolve(db, sc, f"range:{recent.isoformat()}..{sc.today.isoformat()}")
    return [then, replace(now, label=f"The last {THEN_AND_NOW_RECENT_DAYS} days")]


def _spans(sc: HistoryScope, resolved: Sequence[Period], first_known: date | None) -> list[tuple[date, date]]:
    """The local days to read: the periods' (up to today, merged), or all the person's history."""
    if not resolved:
        return [(first_known, sc.today)] if first_known is not None and first_known <= sc.today else []
    raw = sorted((p.start_day, min(p.end_day, sc.today)) for p in resolved if p.start_day <= sc.today)
    out: list[tuple[date, date]] = []
    for a, b in raw:
        if out and a <= out[-1][1] + timedelta(days=1):
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _small(db: Session, sc: HistoryScope, cfg: MixConfig, resolved: Sequence[Period]) -> bool:
    """Whether generation reads little enough to run inline."""
    if cfg.strategy == "on_this_day":
        return True
    bounds = history.first_last(db, sc)
    if bounds is None:
        return True  # no history: nothing to read
    spans = [(max(a, bounds[0]), min(b, bounds[1])) for a, b in _spans(sc, resolved, bounds[0])]
    spans = [(a, b) for a, b in spans if a <= b]  # days outside the person's history hold nothing to read
    if cfg.strategy == "chronological":
        return cfg.include_repeats or sum((b - a).days + 1 for a, b in spans) <= CHRONOLOGICAL_INLINE_DAYS
    raw = {m for a, b in spans for m in history.months_between(a, b) if not sc.month_rollup(m)}
    return len(raw) <= INLINE_RAW_MONTHS


def _frozen(cfg: MixConfig, prefs: preferences.TimeMachinePreferences, resolved: Sequence[Period],
            day: date | None) -> dict[str, Any]:  # fmt: skip
    """The configuration as generated: every default filled (substitution, unavailable recordings, caps, the
    date of On This Day) and the periods as resolved."""
    out = cfg.model_dump(mode="json")
    sub = cfg.substitution
    out["substitution"] = {"mode": (sub.mode if sub and sub.mode else prefs.substitution.mode),
                           "unavailable": (sub.unavailable if sub and sub.unavailable else
                                           prefs.substitution.unavailable)}  # fmt: skip
    if out["include_unavailable"] is None:
        out["include_unavailable"] = out["substitution"]["unavailable"] == "reference"
    out["artist_max"], out["album_max"] = strategies.default_caps(cfg)
    if cfg.strategy == "on_this_day":
        chosen = day or cfg.day
        out["day"] = chosen.isoformat() if chosen else None
        out["window"] = cfg.window if cfg.window is not None else prefs.on_this_day_window
    out["resolved_periods"] = [p.out() for p in resolved]
    return out


@dataclass
class _Pick:
    cand: Cand
    sub: Substitution | None
    playing: uuid.UUID | None
    duration_ms: int | None
    source: str = "strategy"


@dataclass
class _Info:
    lib: dict[uuid.UUID, identity.LibraryTrack]
    subs: dict[str, Substitution | None]
    artists: dict[uuid.UUID, set[uuid.UUID]]
    genres: dict[uuid.UUID, set[uuid.UUID]]
    quality: set[uuid.UUID]
    ext_explicit: dict[uuid.UUID, bool | None]
    recent: set[str]


class _Source:
    """A candidate iterator that can take back what a full list didn't use."""

    def __init__(self, it: Iterable[Cand]) -> None:
        self._it = iter(it)
        self._back: deque[Cand] = deque()

    def take(self, n: int) -> list[Cand]:
        out = [self._back.popleft() for _ in range(min(n, len(self._back)))]
        out.extend(itertools.islice(self._it, n - len(out)))
        return out

    def give_back(self, cands: Sequence[Cand]) -> None:
        self._back.extendleft(reversed(cands))


class _Picker:
    """Checks candidates against the configuration (see the module docstring) and keeps the chosen ones."""

    def __init__(self, ctx: Context, mode: str, include_unavailable: bool) -> None:
        cfg = ctx.config
        self.ctx = ctx
        self.mode = mode
        self.include_unavailable = include_unavailable and not cfg.owned_only
        self.artist_max, self.album_max = strategies.default_caps(cfg)
        self.genre_max = (max(1, math.ceil(cfg.max_tracks * (1 - cfg.genre_diversity)))
                          if cfg.genre_diversity > 0 else None)  # fmt: skip
        self.replay = cfg.strategy == "chronological"
        self.keys: set[str] = set()
        self.per_artist: Counter[str] = Counter()
        self.per_album: Counter[str] = Counter()
        self.per_genre: Counter[uuid.UUID] = Counter()
        self.total_ms = 0
        self.target_ms = cfg.target_minutes * 60_000 if cfg.target_minutes else None
        self.full = False
        self.counts: Counter[str] = Counter()
        # caps the configuration didn't set (representative's) keep the list varied but never leave it short
        self.soft_caps = (
            cfg.artist_max is None and cfg.album_max is None and bool(self.artist_max or self.album_max)
        )
        self.capped: list[tuple[_Pick, _Info]] = []

    # enrichment, one chunk at a time
    def _info(self, chunk: Sequence[Cand]) -> _Info:
        from sonara.services import statistics

        ctx, cfg, db = self.ctx, self.ctx.config, self.ctx.db
        keys_ = list(dict.fromkeys(c.key for c in chunk))
        subs = identity.resolve(db, ctx.user, keys_, mode=self.mode)
        own = [t for t in (rkeys.track_id(k) for k in keys_) if t is not None]
        playing = [s.track_id for s in subs.values() if s is not None]
        ids = list(dict.fromkeys([*own, *playing]))
        lib = identity.library_info(db, ctx.user, ids)
        artists: dict[uuid.UUID, set[uuid.UUID]] = {}
        if self.artist_max or ctx.allowed_artists is not None:
            artists = dict(strategies._artists_of(db, ids))
        genres: dict[uuid.UUID, set[uuid.UUID]] = {}
        if self.genre_max and ids:
            from sonara.models import Track

            table = Track.__table__
            eff = statistics.effective_genres(select(table.c.id).where(in_values(table.c.id, ids)))
            for track_id, genre_id in db.execute(select(eff.c.track_id, eff.c.genre_id)):
                genres.setdefault(track_id, set()).add(genre_id)
        quality: set[uuid.UUID] = set()
        if cfg.quality == "meets_profile" and playing:
            quality = set(db.scalars(select(RecordingQualityStatus.track_id).where(
                in_values(RecordingQualityStatus.track_id, playing),
                RecordingQualityStatus.compliance.in_(("preferred", "acceptable")))))  # fmt: skip
        ext_explicit: dict[uuid.UUID, bool | None] = {}
        ext = [x for x in (rkeys.external_id(k) for k in keys_) if x is not None]
        if cfg.explicit == "clean_only" and ext:
            ext_explicit = dict(db.execute(select(ExternalRecording.id, ExternalRecording.explicit).where(
                in_values(ExternalRecording.id, ext))).all())  # fmt: skip
        recent: set[str] = set()
        if cfg.exclude_recent_days:
            first = ctx.today - timedelta(days=cfg.exclude_recent_days - 1)
            recent = {r.key for r in history.recordings(db, ctx.sc, first, ctx.today, keys=keys_)}
        return _Info(lib, subs, artists, genres, quality, ext_explicit, recent)

    def _artist_keys(self, cand: Cand, track: uuid.UUID | None, info: _Info) -> set[str]:
        if track is not None and info.artists.get(track):
            return {str(a) for a in info.artists[track]}
        return {"name:" + cand.artist.casefold()} if cand.artist else set()

    def _album_key(self, cand: Cand, track: uuid.UUID | None, info: _Info) -> str | None:
        lib = info.lib.get(track) if track is not None else None
        if lib is not None and lib.album_id is not None:
            return str(lib.album_id)
        return "name:" + cand.album.casefold() if cand.album else None

    def _check(self, cand: Cand, info: _Info) -> _Pick | None:
        ctx, cfg = self.ctx, self.ctx.config
        if not self.replay and cand.key in self.keys:
            return None
        self.counts["candidates"] += 1
        own = rkeys.track_id(cand.key)
        own_info = info.lib.get(own) if own is not None else None
        if own_info is not None and not own_info.visible:
            self.counts["hidden"] += 1
            return None
        if ctx.sc.exclusions.excludes_key(cand.key):
            self.counts["filtered"] += 1
            return None
        sub = info.subs.get(cand.key)
        playing = sub.track_id if sub is not None else None
        track = playing or own
        if ctx.allowed_artists is not None and not (info.artists.get(track, set()) if track else set()) & \
                ctx.allowed_artists:  # fmt: skip
            self.counts["filtered"] += 1
            return None
        if not self.replay and "played" in cand.kinds and (
                cand.plays < cfg.min_plays or cand.listened_ms < cfg.min_listened_minutes * 60_000):  # fmt: skip
            self.counts["filtered"] += 1
            return None
        if cand.key in info.recent:
            self.counts["filtered"] += 1
            return None
        if sub is None and not self.include_unavailable:
            self.counts["skipped"] += 1
            return None
        if cfg.quality == "meets_profile" and (playing is None or playing not in info.quality):
            self.counts["filtered"] += 1
            return None
        if cfg.explicit == "clean_only":
            lib = info.lib.get(track) if track is not None else None
            ext = rkeys.external_id(cand.key)
            explicit = lib.explicit if lib is not None else info.ext_explicit.get(ext) if ext else None
            if explicit is True:
                self.counts["filtered"] += 1
                return None
        lib_playing = info.lib.get(playing) if playing is not None else None
        pick = _Pick(cand, sub, playing, lib_playing.duration_ms if lib_playing else None)
        if not self.replay and self._capped(cand, track, info):
            self.counts["filtered"] += 1
            if self.soft_caps:
                self.capped.append((pick, info))
            return None
        return pick

    def _capped(self, cand: Cand, track: uuid.UUID | None, info: _Info) -> bool:
        if self.artist_max and any(
            self.per_artist[a] >= self.artist_max for a in self._artist_keys(cand, track, info)
        ):
            return True
        album = self._album_key(cand, track, info)
        if self.album_max and album is not None and self.per_album[album] >= self.album_max:
            return True
        return bool(self.genre_max and track is not None
                    and any(self.per_genre[g] >= self.genre_max for g in info.genres.get(track, ())))  # fmt: skip

    def relax(self, quota: int) -> list[_Pick]:
        """Fill up to ``quota`` from candidates only the default caps held back (in their order)."""
        taken: list[_Pick] = []
        for pick, info in self.capped:
            if len(taken) >= quota or self.full:
                break
            if pick.cand.key in self.keys:
                continue
            self.counts["filtered"] -= 1
            taken.append(pick)
            self._add(pick, info)
        return taken

    def _add(self, pick: _Pick, info: _Info) -> None:
        track = pick.playing or rkeys.track_id(pick.cand.key)
        self.keys.add(pick.cand.key)
        for a in self._artist_keys(pick.cand, track, info):
            self.per_artist[a] += 1
        album = self._album_key(pick.cand, track, info)
        if album is not None:
            self.per_album[album] += 1
        for g in info.genres.get(track, ()) if track is not None else ():
            self.per_genre[g] += 1
        self.total_ms += pick.duration_ms or 0
        if self.target_ms is not None and self.total_ms >= self.target_ms:
            self.full = True

    def fill(self, source: _Source, quota: int, *, label: str = "strategy") -> list[_Pick]:
        taken: list[_Pick] = []
        while len(taken) < quota and not self.full:
            chunk = source.take(CHUNK)
            if not chunk:
                break
            info = self._info(chunk)
            for i, cand in enumerate(chunk):
                if len(taken) >= quota or self.full:
                    source.give_back(chunk[i:])
                    break
                pick = self._check(cand, info)
                if pick is not None:
                    pick.source = label
                    taken.append(pick)
                    self._add(pick, info)
        return taken


def _spread(picks: list[_Pick], positions_for: int) -> list[int]:
    """Positions (0-based, increasing, distinct) spreading ``len(picks)`` entries evenly through a list of
    ``positions_for`` entries in all."""
    n = len(picks)
    return [((j + 1) * positions_for) // (n + 1) for j in range(n)]


def _interleave(main: list[_Pick], extra: list[_Pick]) -> list[_Pick]:
    total = len(main) + len(extra)
    slots = set(_spread(extra, total))
    out: list[_Pick] = []
    mi, ei = iter(main), iter(extra)
    for pos in range(total):
        out.append(next(ei) if pos in slots else next(mi))
    return out


def _artist_of(pick: _Pick) -> str:
    return (pick.cand.artist or "").casefold() or pick.cand.key


def _spread_artists(picks: list[_Pick], rng: random.Random) -> list[_Pick]:
    """A seeded order that keeps the same artist apart where it can (most remaining first, never twice running
    unless nothing else is left)."""
    shuffled = list(picks)
    rng.shuffle(shuffled)
    buckets: dict[str, deque[_Pick]] = {}
    for p in shuffled:
        buckets.setdefault(_artist_of(p), deque()).append(p)
    order = list(buckets)
    out: list[_Pick] = []
    last: str | None = None
    while len(out) < len(picks):
        options = [a for a in order if buckets[a] and a != last] or [a for a in order if buckets[a]]
        best = max(options, key=lambda a: (len(buckets[a]), -order.index(a)))
        out.append(buckets[best].popleft())
        last = best
    return out


def _when(pick: _Pick) -> tuple[int, float, str]:
    at = pick.cand.played_at or pick.cand.first_at
    return (0, at.timestamp(), pick.cand.key) if at is not None else (1, 0.0, pick.cand.key)


def _select(
    ctx: Context, mode: str, include_unavailable: bool, seed: int
) -> tuple[list[_Pick], Counter[str]]:
    cfg = ctx.config
    picker = _Picker(ctx, mode, include_unavailable)
    main = _Source(strategies.candidates(ctx))
    mixins = [(name, cands) for name, cands in strategies.mixins(ctx) if cands]
    share = max(1, cfg.max_tracks // MIX_IN_SHARE)
    quota = max(0, cfg.max_tracks - share * len(mixins)) if mixins else cfg.max_tracks
    chosen = picker.fill(main, quota)
    extra: list[_Pick] = []
    lists = []
    for name, cands in mixins:
        lists.append(
            picker.fill(_Source(cands), min(share, cfg.max_tracks - len(chosen) - len(extra)), label=name)
        )
        extra = [p for group in itertools.zip_longest(*lists) for p in group if p is not None]
    left = cfg.max_tracks - len(chosen) - len(extra)
    if left > 0:
        chosen.extend(picker.fill(main, left))
    left = cfg.max_tracks - len(chosen) - len(extra)
    if left > 0 and picker.soft_caps:
        chosen.extend(picker.relax(left))
    picks = _interleave(chosen, extra) if extra else chosen
    if cfg.chronological and cfg.strategy != "chronological":
        picks.sort(key=_when)
    if cfg.shuffle == "shuffle":
        strategies.rng(strategies.seed_for(seed, "shuffle")).shuffle(picks)
    elif cfg.shuffle == "spread_artists":
        picks = _spread_artists(picks, strategies.rng(strategies.seed_for(seed, "spread")))
    return picks, picker.counts


def _row(pick: _Pick) -> items.Row:
    cand = pick.cand
    evidence = cand.evidence()
    if pick.source != "strategy":
        evidence["mixed_in"] = pick.source
    return items.Row(cand.key, kind=cand.kind, evidence=evidence, title=cand.title, artist=cand.artist,
                     album=cand.album, substitution=pick.sub, played_at=cand.played_at)  # fmt: skip


_LABELS = text("""SELECT t.id, t.title, al.title AS album,
  (SELECT string_agg(a.name, ', ' ORDER BY CASE ta.role WHEN 'primary' THEN 0 ELSE 1 END, ta.position)
   FROM track_artists ta JOIN artists a ON a.id = ta.artist_id
   WHERE ta.track_id = t.id AND ta.role IN ('primary', 'featured')) AS artists
FROM tracks t LEFT JOIN albums al ON al.id = t.album_id WHERE t.id = ANY(:ids)""")


def _labels(
    db: Session, track_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, str | None, str | None]]:
    """Title, display artists and album of library tracks now (stored with entries so they outlive the track)."""
    if not track_ids:
        return {}
    return {r.id: (r.title, r.artists, r.album) for r in db.execute(_LABELS, {"ids": list(track_ids)})}


def _cut(value: str | None) -> str | None:
    return value[:500] if value else value


def _worst(states: Iterable[str]) -> str:
    found = [s for s in states if s in _STATES]
    return max(found, key=_STATES.index) if found else "none"


def _coverage(db: Session, sc: HistoryScope, ctx: Context, resolved: Sequence[Period], picks: Sequence[_Pick],
              hidden: int) -> dict[str, Any]:  # fmt: skip
    per: list[dict[str, Any]] = []
    codes: set[str] = set(ctx.warnings)
    if ctx.config.strategy == "on_this_day":
        plays = sum(p.cand.plays for p in picks)
        state = "sufficient" if plays >= registry.MIN_PLAYS else "partial" if plays else "none"
    else:
        targets = list(resolved)
        if not targets and ctx.first_known is not None:
            targets = [Period("all", "range", ctx.first_known, sc.today, "All your listening", "range")]
        for p in targets:
            cov = coverage.for_period(db, sc, p)
            codes.update(w["code"] for w in cov["warnings"])
            per.append({"spec": p.spec, "label": p.label, "start_day": p.start_day.isoformat(),
                        "end_day": p.end_day.isoformat(), "state": cov["state"],
                        "warnings": [w["code"] for w in cov["warnings"]]})  # fmt: skip
        state = _worst(c["state"] for c in per) if per else "none"
    if hidden:
        codes.add("restricted_hidden")
    return {"state": state, "periods": per, "warnings": [registry.warning(c) for c in registry.WARNINGS if c in codes],
            "notes": list(ctx.notes)}  # fmt: skip


def _generate(db: Session, user: User, sc: HistoryScope, mix: TimeMachineMix, cfg: MixConfig,
              resolved: Sequence[Period], *, seed: int) -> TimeMachineMixSnapshot:  # fmt: skip
    prefs = preferences.get(db, user)
    bounds = history.first_last(db, sc)
    first_known = bounds[0] if bounds is not None else None
    day = (cfg.day or sc.today) if cfg.strategy == "on_this_day" else None
    if day is not None and cfg.day is None:
        cfg = cfg.model_copy(update={"day": day})
    frozen = _frozen(cfg, prefs, resolved, day)
    ctx = Context(db, user, sc, cfg, prefs, list(resolved), _spans(sc, resolved, first_known), strategies.rng(seed),
                  first_known=first_known)  # fmt: skip
    picks, counts = _select(ctx, frozen["substitution"]["mode"], bool(frozen["include_unavailable"]), seed)
    resolved_items = items.resolve(db, user, [_row(p) for p in picks], unavailable="reference")
    own = [t for t in (rkeys.track_id(i.key) for i in resolved_items.items) if t is not None]
    labels = _labels(db, list(dict.fromkeys(own)))
    rows: list[dict[str, Any]] = []
    for position, item in enumerate(resolved_items.items):
        track_id = rkeys.track_id(item.key)
        title, artist, album = labels.get(track_id, (None, None, None)) if track_id is not None else (
            None, None, None)  # fmt: skip
        ref = item.reference or {}
        rows.append({"position": position, "recording_key": item.key, "track_id": track_id,
                     "external_recording_id": rkeys.external_id(item.key),
                     "title": _cut(title or ref.get("title")), "artist": _cut(artist or ref.get("artist")),
                     "album": _cut(album or ref.get("album")), "kind": item.kind, "evidence": item.evidence,
                     "played_at": item.played_at, "substitution": item.substitution})  # fmt: skip
    hidden = counts["hidden"] + resolved_items.hidden
    kinds = Counter(r["kind"] for r in rows)
    summary = {
        "entries": len(rows), "memories": kinds["memory"], "references": kinds["reference"],
        "recommendations": kinds["recommendation"], "owned_then": kinds["owned_then"],
        "playable": sum(1 for i in resolved_items.items if i.playable),
        "substituted": sum(1 for r in rows if r["substitution"] and r["substitution"]["mode"] == "related_approved"),
        "hidden": hidden, "skipped": counts["skipped"], "filtered": counts["filtered"],
        "candidates": counts["candidates"], "known_ms": sum(p.duration_ms or 0 for p in picks),
    }  # fmt: skip
    cov = _coverage(db, sc, ctx, resolved, picks, hidden)
    number = (db.scalar(select(func.max(TimeMachineMixSnapshot.number))
                        .where(TimeMachineMixSnapshot.mix_id == mix.id)) or 0) + 1  # fmt: skip
    snap = TimeMachineMixSnapshot(mix_id=mix.id, user_id=user.id, number=number, generated_at=utcnow(),
                                  config=frozen, seed=seed, algorithm_version=ALGORITHM,
                                  data_version=sc.data_version, coverage=cov, counts=summary)  # fmt: skip
    db.add(snap)
    db.flush()
    if rows:
        db.execute(insert(TimeMachineMixEntry), [{"snapshot_id": snap.id, **r} for r in rows])
    mix.algorithm_version = ALGORITHM
    mix.updated_at = utcnow()
    db.flush()
    _prune(db, mix)
    events.emit(db, user.id, "timemachine.historical_mix_generated",
                {"mix_id": mix.id, "snapshot_id": snap.id, "strategy": cfg.strategy, "entries": len(rows),
                 "references": summary["references"], "origin": mix.origin})  # fmt: skip
    events.publish(db, user.id, "timemachine.mix.ready", {"mix_id": mix.id, "snapshot_id": snap.id})
    return snap


def _prune(db: Session, mix: TimeMachineMix) -> None:
    """Keep the newest :data:`KEEP_SNAPSHOTS` snapshots of a mix, and every snapshot saved as a playlist."""
    keep = select(TimeMachineMixSnapshot.id).where(TimeMachineMixSnapshot.mix_id == mix.id).order_by(
        TimeMachineMixSnapshot.number.desc()).limit(KEEP_SNAPSHOTS)  # fmt: skip
    db.execute(delete(TimeMachineMixSnapshot).where(
        TimeMachineMixSnapshot.mix_id == mix.id, TimeMachineMixSnapshot.saved_playlist_id.is_(None),
        TimeMachineMixSnapshot.id.notin_(keep)))  # fmt: skip


def _default_name(db: Session, sc: HistoryScope, cfg: MixConfig, resolved: Sequence[Period]) -> str:
    names = {"most_played": "Most played", "most_listened": "Listened to most", "historical_favorites": "Favorites",
             "first_discoveries": "First discoveries", "forgotten_favorites": "Forgotten favorites",
             "representative": "The sound", "chronological": "As it happened", "deep_cuts": "Deep cuts",
             "artist_journey": "Artist journey", "custom": "Soundtrack", "on_this_day": "On this day",
             "top_artists": "Your artists", "forgotten_albums": "Forgotten albums",
             "past_genres": "Genres you used to play"}  # fmt: skip
    base = names[cfg.strategy]
    if cfg.strategy == "on_this_day":
        day = cfg.day or sc.today
        return f"{base}: {day.strftime('%B')} {day.day}"
    if cfg.strategy == "artist_journey" and cfg.artist_id is not None:
        from sonara.models import Artist

        artist = db.get(Artist, cfg.artist_id)
        if artist is not None:
            base = f"{base}: {artist.name}"
    label = ", ".join(p.label for p in resolved) if resolved else "all your listening"
    return f"{base}: {label}"[:200] if cfg.strategy != "artist_journey" else base[:200]


def generate(
    db: Session,
    user: User,
    config: dict[str, Any],
    *,
    mix_id: uuid.UUID | None = None,
    origin: str = "user",
    inline: bool | None = None,
    seed: int | None = None,
    preset: str | None = None,
) -> TimeMachineMixSnapshot | TimeMachineJob:
    """Validate ``config`` (§6.2 fields with defaults; ValidationFailed per field), then generate a new snapshot of
    the mix ``mix_id`` (the person's own, else NotFound; ``config`` becomes its configuration) or of a new mix
    (``origin`` ``user``/``flow``/``preset``/``on_this_day``). Small work runs inline and returns the snapshot; larger
    work returns the queued ``mix`` job (its result names the snapshot). ``inline`` forces either; ``seed`` overrides
    the configuration's and the mix's."""
    if origin not in registry.MIX_ORIGINS:
        raise ValueError(f"unknown mix origin {origin!r}")
    cfg = strategies.validate(config)
    sc = history.scope(db, user)
    resolved = _resolve(db, sc, cfg)
    if mix_id is not None:
        mix = get_mix(db, user, mix_id, lock=True)
        mix.config = cfg.model_dump(mode="json")
        mix.strategy = cfg.strategy
        mix.period = list(cfg.periods)
        if cfg.name:
            mix.name = cfg.name
    else:
        mix = TimeMachineMix(user_id=user.id, name=cfg.name or _default_name(db, sc, cfg, resolved),
                             strategy=cfg.strategy, config=cfg.model_dump(mode="json"),
                             seed=cfg.seed if cfg.seed is not None else _new_seed(), period=list(cfg.periods),
                             origin=origin, preset=preset, dynamic=False, algorithm_version=ALGORITHM)  # fmt: skip
        db.add(mix)
        db.flush()
    use = seed if seed is not None else cfg.seed if cfg.seed is not None else mix.seed
    if seed is not None:
        mix.seed = seed
    if inline is None:
        inline = _small(db, sc, cfg, resolved)
    if inline:
        return _generate(db, user, sc, mix, cfg, resolved, seed=use)
    job, _ = jobs.create_or_get(db, "mix", user_id=user.id, job_key=f"mix:{user.id}:{mix.id}",
                                params={"mix_id": str(mix.id), "seed": use},
                                origin="flow" if origin == "flow" else "user", actor_id=user.id)  # fmt: skip
    return job


def _mix_job(ctx: jobs.JobContext) -> dict[str, Any]:
    db, user = ctx.db, ctx.user
    try:
        mix = get_mix(db, user, uuid.UUID(str(ctx.params["mix_id"])), lock=True)
    except NotFound:
        ctx.fail("The soundtrack was deleted.")
    sc = history.scope(db, user)
    cfg = _config_for(db, user, sc, mix)
    ctx.step("generating")
    snap = _generate(
        db, user, sc, mix, cfg, _resolve(db, sc, cfg), seed=int(ctx.params.get("seed", mix.seed))
    )
    if ctx.params.get("refresh_playlist") and mix.dynamic:
        _replace(db, user, mix, snap, source="user")
    return {"mix_id": str(mix.id), "snapshot_id": str(snap.id), "number": snap.number}


jobs.register("mix", _mix_job)


def _config_for(db: Session, user: User, sc: HistoryScope, mix: TimeMachineMix) -> MixConfig:
    """The mix's configuration for a new generation (a preset's is worked out again: its periods move with
    today)."""
    if mix.preset:
        from sonara.services.timemachine import presets

        return strategies.validate(presets.config(db, user, sc, mix.preset, mix))
    return strategies.validate(mix.config)


def regenerate(db: Session, user: User, mix_id: uuid.UUID, *, seed: int | None = None
               ) -> TimeMachineMixSnapshot | TimeMachineJob:  # fmt: skip
    """A new snapshot of the person's mix with its configuration and current data: ``seed`` given, else the
    configuration's, else a new one (so random strategies vary). A dynamic mix's playlist follows."""
    mix = get_mix(db, user, mix_id, lock=True)
    sc = history.scope(db, user)
    cfg = _config_for(db, user, sc, mix)
    use = seed if seed is not None else cfg.seed if cfg.seed is not None else _new_seed()
    mix.seed = use
    resolved = _resolve(db, sc, cfg)
    if _small(db, sc, cfg, resolved):
        snap = _generate(db, user, sc, mix, cfg, resolved, seed=use)
        if mix.dynamic:
            _replace(db, user, mix, snap, source="user")
        return snap
    job, _ = jobs.create_or_get(db, "mix", user_id=user.id, job_key=f"mix:{user.id}:{mix.id}",
                                params={"mix_id": str(mix.id), "seed": use, "refresh_playlist": mix.dynamic},
                                origin="user", actor_id=user.id)  # fmt: skip
    return job


# --- saving and dynamic playlists -----------------------------------------------------------------------------------


@dataclass
class _Planned:
    entries: list[playlist_service.BulkEntry] = field(default_factory=list)
    added: int = 0
    unmatched: int = 0
    hidden: int = 0
    skipped: list[dict[str, Any]] = field(default_factory=list)


def _entries(db: Session, snap: TimeMachineMixSnapshot) -> list[TimeMachineMixEntry]:
    return list(db.scalars(select(TimeMachineMixEntry).where(TimeMachineMixEntry.snapshot_id == snap.id)
                           .order_by(TimeMachineMixEntry.position)))  # fmt: skip


def _sub_track(entry: TimeMachineMixEntry) -> uuid.UUID | None:
    if not entry.substitution:
        return None
    try:
        return uuid.UUID(str(entry.substitution.get("track_id")))
    except ValueError:
        return None


def _plan(db: Session, user: User, snap: TimeMachineMixSnapshot) -> _Planned:
    """The playlist entries a snapshot becomes, in order (duplicates kept): what plays for each (its substitute when
    that still exists, else its own track, even when unavailable now), an empty slot waiting for the external
    recording of a recording never in the library, and the rest listed as skipped."""
    entries = _entries(db, snap)
    ids = {t for e in entries for t in (e.track_id, _sub_track(e)) if t is not None}
    lib = identity.library_info(db, user, ids)
    ext_ids = [e.external_recording_id for e in entries if e.external_recording_id is not None]
    known_ext = set(db.scalars(select(ExternalRecording.id).where(in_values(ExternalRecording.id, ext_ids)))) \
        if ext_ids else set()  # fmt: skip
    out = _Planned()
    for e in entries:
        sub = _sub_track(e)
        if sub is not None and sub in lib and lib[sub].playable:
            out.entries.append(playlist_service.BulkEntry(track_id=sub))
            out.added += 1
        elif e.track_id is not None and e.track_id in lib:
            if not lib[e.track_id].visible:
                out.hidden += 1
                continue
            out.entries.append(
                playlist_service.BulkEntry(track_id=e.track_id, title=e.title, artist=e.artist)
            )
            out.added += 1
        elif e.external_recording_id is not None and e.external_recording_id in known_ext:
            out.entries.append(playlist_service.BulkEntry(track_id=None, title=e.title, artist=e.artist,
                                                          external_recording_id=e.external_recording_id))  # fmt: skip
            out.unmatched += 1
        else:
            out.skipped.append({"position": e.position, "recording_key": e.recording_key, "title": e.title,
                                "artist": e.artist, "reason": "not_in_library"})  # fmt: skip
    return out


def _description(mix: TimeMachineMix, snap: TimeMachineMixSnapshot, *, dynamic: bool) -> str:
    when = snap.generated_at.astimezone(UTC).date().isoformat()
    if dynamic:
        return f"{UPDATED_BY} ({mix.refresh or 'weekly'}). Last updated {when}."
    return f"Saved from Time Machine: {mix.name} (generated {when})."


def save_playlist(
    db: Session, user: User, snapshot_id: uuid.UUID, *, name: str | None = None
) -> dict[str, Any]:
    """Save a snapshot as a new playlist (``create_playlist`` + ``bulk_add_entries`` + ``_recount``; one
    ``playlist.created`` hook): order and duplicates kept, references with an external recording become unmatched
    slots, snapshot-only references are listed as skipped. Returns ``{playlist_id, added, unmatched, skipped,
    hidden}``. NotFound for another person's snapshot. The playlist never changes when the mix is generated again."""
    snap = get_snapshot(db, user, snapshot_id)
    mix = db.get(TimeMachineMix, snap.mix_id)
    assert mix is not None
    plan = _plan(db, user, snap)
    playlist = playlist_service.create_playlist(db, user, name=(name or mix.name)[:200],
                                                description=_description(mix, snap, dynamic=False))  # fmt: skip
    if plan.entries:
        playlist_service.bulk_add_entries(db, playlist, plan.entries[: playlist_service.MAX_ENTRIES],
                                          added_by_id=user.id)  # fmt: skip
        playlist_service.record_activity(db, playlist, user, "tracks_added",
                                         {"count": len(plan.entries), "source": "timemachine"})  # fmt: skip
    playlist_service._recount(db, playlist)
    snap.saved_playlist_id = playlist.id
    db.flush()
    return {"playlist_id": str(playlist.id), "added": plan.added, "unmatched": plan.unmatched,
            "skipped": plan.skipped, "hidden": plan.hidden}  # fmt: skip


def _same(db: Session, playlist: Playlist, planned: Sequence[playlist_service.BulkEntry]) -> bool:
    have = db.execute(select(PlaylistEntry.track_id, PlaylistEntry.external_recording_id).where(
        PlaylistEntry.playlist_id == playlist.id).order_by(PlaylistEntry.position)).all()  # fmt: skip
    return [tuple(r) for r in have] == [(e.track_id, e.external_recording_id) for e in planned]


def _replace(
    db: Session, user: User, mix: TimeMachineMix, snap: TimeMachineMixSnapshot, *, source: str
) -> bool:
    """Replace the linked playlist's entries with the snapshot's (a Vault revision of the old ones first, Vault
    protection for ``playlist.replace``; nothing when they're the same). A linked playlist that's gone ends the
    mix's dynamic refreshes. Returns whether the playlist changed."""
    from sonara.services.vault import protection, revisions_playlists

    playlist = db.scalar(select(Playlist).where(Playlist.id == mix.playlist_id, Playlist.owner_id == user.id)
                         .with_for_update(of=Playlist)) if mix.playlist_id else None  # fmt: skip
    if playlist is None:
        mix.dynamic = False
        mix.playlist_id = None
        db.flush()
        return False
    plan = _plan(db, user, snap)
    if _same(db, playlist, plan.entries):
        return False
    actor = user if source == "user" else None
    operation = None
    if playlist.entry_count:
        operation = protection.guard(db, "playlist.replace", actor_id=actor.id if actor else None,
                                     origin=protection.current_origin(),
                                     entities=[("playlist", str(playlist.id))],
                                     summary="Time Machine updating a soundtrack's playlist")  # fmt: skip
    with revisions_playlists.replacing(db, playlist, actor, "Before Time Machine updated it", source=source):
        db.execute(delete(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id))
        db.flush()
        if plan.entries:
            playlist_service.bulk_add_entries(db, playlist, plan.entries[: playlist_service.MAX_ENTRIES],
                                              added_by_id=None)  # fmt: skip
        playlist.description = _description(mix, snap, dynamic=True)
        playlist_service.record_activity(db, playlist, None, "timemachine_updated",
                                         {"count": len(plan.entries), "mix_id": str(mix.id)})  # fmt: skip
        playlist_service._touch(db, playlist)
    if operation is not None:
        protection.finish(db, operation.id, status="completed")
    return True


def link_playlist(db: Session, user: User, mix: TimeMachineMix, *, refresh: str | None = None) -> Playlist:
    """Make ``mix`` dynamic with a linked playlist (created from its latest snapshot, generated first when it has
    none), refreshed ``refresh`` (default daily for On This Day, else weekly)."""
    refresh = refresh or mix.refresh or ("daily" if mix.strategy == "on_this_day" else "weekly")
    if refresh not in registry.MIX_REFRESH:
        raise ValidationFailed({"refresh": [f"one of {', '.join(registry.MIX_REFRESH)}"]})
    mix.refresh = refresh
    mix.dynamic = True
    existing = db.scalar(select(Playlist).where(Playlist.id == mix.playlist_id, Playlist.owner_id == user.id)
                         ) if mix.playlist_id else None  # fmt: skip
    if existing is not None:
        return existing
    snap = latest_snapshot(db, mix)
    if snap is None:
        sc = history.scope(db, user)
        cfg = _config_for(db, user, sc, mix)
        snap = _generate(db, user, sc, mix, cfg, _resolve(db, sc, cfg), seed=mix.seed)
    plan = _plan(db, user, snap)
    playlist = playlist_service.create_playlist(db, user, name=mix.name[:200],
                                                description=_description(mix, snap, dynamic=True))  # fmt: skip
    if plan.entries:
        playlist_service.bulk_add_entries(db, playlist, plan.entries[: playlist_service.MAX_ENTRIES],
                                          added_by_id=None)  # fmt: skip
        playlist_service.record_activity(db, playlist, None, "timemachine_updated",
                                         {"count": len(plan.entries), "mix_id": str(mix.id)})  # fmt: skip
    playlist_service._recount(db, playlist)
    mix.playlist_id = playlist.id
    db.flush()
    return playlist


def _cadence_key(refresh: str | None, today: date) -> str:
    if refresh == "daily":
        return today.isoformat()
    if refresh == "monthly":
        return f"{today:%Y-%m}"
    year, week, _ = today.isocalendar()
    return f"{year}-W{week:02d}"


def refresh_dynamic(db: Session, user: User, mix_id: uuid.UUID) -> TimeMachineMixSnapshot:
    """Regenerate a dynamic mix and replace its linked playlist's entries through the playlist service (a Vault
    revision is captured; nothing changes when the entries are the same). Called by the daily job on the mix's
    cadence; always inline. The seed follows the cadence (the same day, week or month gives the same list).
    NotFound for another person's mix, Conflict for a mix that isn't dynamic. A linked playlist that was deleted
    ends the refreshes (``dynamic`` false)."""
    mix = get_mix(db, user, mix_id, lock=True)
    if not mix.dynamic:
        raise Conflict("This soundtrack isn't dynamic.")
    sc = history.scope(db, user)
    cfg = _config_for(db, user, sc, mix)
    seed = (
        cfg.seed
        if cfg.seed is not None
        else strategies.seed_for(mix.seed, _cadence_key(mix.refresh, sc.today))
    )
    snap = _generate(db, user, sc, mix, cfg, _resolve(db, sc, cfg), seed=seed)
    _replace(db, user, mix, snap, source="system")
    return snap


def due_for_refresh(db: Session, user: User, *, today: date | None = None) -> list[TimeMachineMix]:
    """The person's dynamic mixes due a refresh on their local ``today``: ``daily`` when the last generation was on
    an earlier day, ``weekly`` after 7 days, ``monthly`` in a new month; the longest unrefreshed first (never
    generated ones before all). None when automation is off (preference ``automated``)."""
    prefs = preferences.get(db, user)
    if not prefs.automated:
        return []
    zone = ZoneInfo(preferences.zone_name(db, user))
    today = today or utcnow().astimezone(zone).date()
    last = (select(TimeMachineMixSnapshot.mix_id, func.max(TimeMachineMixSnapshot.generated_at).label("at"))
            .where(TimeMachineMixSnapshot.user_id == user.id).group_by(TimeMachineMixSnapshot.mix_id).subquery())  # fmt: skip
    rows = db.execute(select(TimeMachineMix, last.c.at).outerjoin(last, last.c.mix_id == TimeMachineMix.id).where(
        TimeMachineMix.user_id == user.id, TimeMachineMix.dynamic.is_(True)).order_by(
        last.c.at.asc().nulls_first(), TimeMachineMix.created_at, TimeMachineMix.id)).all()  # fmt: skip
    out = []
    for mix, at in rows:
        if at is None:
            out.append(mix)
            continue
        then = at.astimezone(zone).date()
        if mix.refresh == "monthly":
            due = (then.year, then.month) < (today.year, today.month)
        else:
            due = (today - then).days >= _CADENCE_DAYS.get(mix.refresh or "weekly", 7)
        if due:
            out.append(mix)
    return out


# --- reading --------------------------------------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return utc_iso(value)


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


def snapshot_summary(snap: TimeMachineMixSnapshot) -> dict[str, Any]:
    return {"id": str(snap.id), "mix_id": str(snap.mix_id), "number": snap.number,
            "generated_at": _iso(snap.generated_at), "config": snap.config, "seed": str(snap.seed),
            "algorithm_version": snap.algorithm_version, "data_version": snap.data_version,
            "coverage": snap.coverage, "counts": snap.counts,
            "saved_playlist_id": str(snap.saved_playlist_id) if snap.saved_playlist_id else None}  # fmt: skip


def mix_out(mix: TimeMachineMix, latest: TimeMachineMixSnapshot | None, snapshots: int) -> dict[str, Any]:
    return {"id": str(mix.id), "name": mix.name, "strategy": mix.strategy, "config": mix.config,
            "seed": str(mix.seed), "periods": list(mix.period or []), "origin": mix.origin, "preset": mix.preset,
            "dynamic": mix.dynamic, "refresh": mix.refresh,
            "playlist_id": str(mix.playlist_id) if mix.playlist_id else None,
            "algorithm_version": mix.algorithm_version, "outdated": mix.algorithm_version != ALGORITHM,
            "created_at": _iso(mix.created_at), "updated_at": _iso(mix.updated_at), "snapshots": snapshots,
            "latest": snapshot_summary(latest) if latest is not None else None}  # fmt: skip


def list_mixes(db: Session, user: User, *, origin: str | None = None, preset: str | None = None,
               dynamic: bool | None = None, limit: int = 50,
               after: tuple[datetime, uuid.UUID] | None = None) -> list[tuple[TimeMachineMix, dict[str, Any]]]:  # fmt: skip
    """The person's mixes, newest first, with their latest snapshot."""
    stmt = select(TimeMachineMix).where(TimeMachineMix.user_id == user.id)
    if origin is not None:
        stmt = stmt.where(TimeMachineMix.origin == origin)
    if preset is not None:
        stmt = stmt.where(TimeMachineMix.preset == preset)
    if dynamic is not None:
        stmt = stmt.where(TimeMachineMix.dynamic.is_(dynamic))
    if after is not None:
        stmt = stmt.where(tuple_(TimeMachineMix.created_at, TimeMachineMix.id) < tuple_(*after))
    mixes = list(
        db.scalars(stmt.order_by(TimeMachineMix.created_at.desc(), TimeMachineMix.id.desc()).limit(limit))
    )
    if not mixes:
        return []
    ids = [m.id for m in mixes]
    counts = dict(db.execute(select(TimeMachineMixSnapshot.mix_id, func.count()).where(
        TimeMachineMixSnapshot.mix_id.in_(ids)).group_by(TimeMachineMixSnapshot.mix_id)).all())  # fmt: skip
    newest = select(TimeMachineMixSnapshot.mix_id, func.max(TimeMachineMixSnapshot.number).label("n")).where(
        TimeMachineMixSnapshot.mix_id.in_(ids)).group_by(TimeMachineMixSnapshot.mix_id).subquery()  # fmt: skip
    latest = {s.mix_id: s for s in db.scalars(select(TimeMachineMixSnapshot).join(
        newest, (newest.c.mix_id == TimeMachineMixSnapshot.mix_id) & (newest.c.n == TimeMachineMixSnapshot.number)))}  # fmt: skip
    return [(m, mix_out(m, latest.get(m.id), counts.get(m.id, 0))) for m in mixes]


def entry_items(db: Session, user: User, snap: TimeMachineMixSnapshot, *, limit: int | None = None,
                offset: int = 0) -> dict[str, Any]:  # fmt: skip
    """A snapshot's entries as items as they are now (``{items, total, hidden}``): what plays (the substitution
    chosen then, while it exists), or a reference with its reason; entries the person's restrictions hide now are
    left out and counted."""
    stmt = select(TimeMachineMixEntry).where(TimeMachineMixEntry.snapshot_id == snap.id).order_by(
        TimeMachineMixEntry.position).offset(offset)  # fmt: skip
    if limit is not None:
        stmt = stmt.limit(limit)
    entries = list(db.scalars(stmt))
    total = db.scalar(select(func.count()).where(TimeMachineMixEntry.snapshot_id == snap.id)) or 0
    wanted = {e.position: (_sub_track(e) or e.track_id) for e in entries}
    lib = identity.library_info(db, user, [t for t in wanted.values() if t is not None])
    rows, positions, hidden = [], [], 0
    for e in entries:
        target = wanted[e.position]
        if target is not None and target in lib and not lib[target].visible:
            hidden += 1
            continue
        sub = None
        if e.substitution and _sub_track(e) is not None:
            sub = Substitution(str(e.substitution.get("mode")), _sub_track(e),  # type: ignore[arg-type]
                               str(e.substitution.get("reason") or ""))  # fmt: skip
        rows.append(items.Row(e.recording_key, kind="memory" if e.kind == "reference" else e.kind,
                              evidence=dict(e.evidence or {}), title=e.title, artist=e.artist, album=e.album,
                              substitution=sub, played_at=_utc(e.played_at)))  # fmt: skip
        positions.append(e.position)
    resolved = items.resolve(db, user, rows, unavailable="reference")
    out = []
    for item, position in zip(resolved.items, positions, strict=True):
        item.position = position
        out.append(item.out())
    return {"items": out, "total": total, "hidden": hidden + resolved.hidden}


def snapshot_detail(db: Session, user: User, snap: TimeMachineMixSnapshot, *, limit: int | None = None,
                    offset: int = 0) -> dict[str, Any]:  # fmt: skip
    return {**snapshot_summary(snap), **entry_items(db, user, snap, limit=limit, offset=offset)}


def snapshot_by_number(db: Session, user: User, mix_id: uuid.UUID, number: int) -> TimeMachineMixSnapshot:
    mix = get_mix(db, user, mix_id)
    snap = db.scalar(select(TimeMachineMixSnapshot).where(TimeMachineMixSnapshot.mix_id == mix.id,
                                                          TimeMachineMixSnapshot.number == number))  # fmt: skip
    if snap is None:
        raise NotFound("Snapshot not found.")
    return snap


def detail(db: Session, user: User, mix_id: uuid.UUID, snap: TimeMachineMixSnapshot | None = None, *,
           limit: int | None = None, offset: int = 0, with_items: bool = True) -> dict[str, Any]:  # fmt: skip
    """``{mix, snapshot}``: the person's mix and a snapshot of it (default the latest) with its items (unless
    ``with_items`` is false: ``snapshot`` is then left out)."""
    mix = get_mix(db, user, mix_id)
    latest = latest_snapshot(db, mix)
    count = db.scalar(select(func.count()).where(TimeMachineMixSnapshot.mix_id == mix.id)) or 0
    out: dict[str, Any] = {"mix": mix_out(mix, latest, count)}
    if with_items:
        shown = snap or latest
        out["snapshot"] = snapshot_detail(db, user, shown, limit=limit, offset=offset) if shown else None
    return out


def list_snapshots(db: Session, user: User, mix_id: uuid.UUID) -> list[dict[str, Any]]:
    """The mix's snapshots, newest first (without items)."""
    mix = get_mix(db, user, mix_id)
    rows = db.scalars(select(TimeMachineMixSnapshot).where(TimeMachineMixSnapshot.mix_id == mix.id)
                      .order_by(TimeMachineMixSnapshot.number.desc()))  # fmt: skip
    return [snapshot_summary(s) for s in rows]


_UNSET: Any = object()


def update_mix(db: Session, user: User, mix_id: uuid.UUID, *, name: Any = _UNSET, dynamic: Any = _UNSET,
               refresh: Any = _UNSET) -> TimeMachineMix:  # fmt: skip
    """Rename a mix, make it dynamic (a linked playlist, :func:`link_playlist`) or freeze it (the playlist stays as
    it is), or change its cadence."""
    mix = get_mix(db, user, mix_id, lock=True)
    if name is not _UNSET:
        try:
            cleaned = strategies.clean_name(str(name or ""))
        except ValueError as exc:
            raise ValidationFailed({"name": [str(exc)]}) from None
        mix.name = cleaned
        mix.config = {**mix.config, "name": cleaned}
    if refresh is not _UNSET:
        if refresh not in registry.MIX_REFRESH:
            raise ValidationFailed({"refresh": [f"one of {', '.join(registry.MIX_REFRESH)}"]})
        mix.refresh = refresh
    if dynamic is not _UNSET:
        if dynamic:
            link_playlist(db, user, mix, refresh=mix.refresh)
        else:
            mix.dynamic = False
    db.flush()
    return mix


def delete_mix(db: Session, user: User, mix_id: uuid.UUID) -> None:
    """Delete a mix and its snapshots; every playlist made from it stays."""
    mix = get_mix(db, user, mix_id, lock=True)
    audit.record(db, "timemachine.mix.delete", actor=user, target_type="timemachine_mix", target_id=mix.id,
                 details={"strategy": mix.strategy, "origin": mix.origin, "preset": mix.preset})  # fmt: skip
    db.delete(mix)
    db.flush()


# --- suggested soundtracks (overview) -------------------------------------------------------------------------------

_SUGGESTIONS = (
    ("ago:1y", "most_played", "A year ago", "What you played most around this time last year."),
    ("ago:5y", "most_played", "Five years ago", "What you played most around this time five years ago."),
    ("ago:10y", "most_played", "Ten years ago", "What you played most around this time ten years ago."),
    ("first-year", "first_discoveries", "Your first year", "The recordings you first listened to in your first "
     "year with Sonara's history."),
)  # fmt: skip
MAX_SUGGESTIONS = 4


def suggestions(db: Session, user: User, sc: HistoryScope) -> list[dict[str, Any]]:
    """Ready-made soundtrack configurations for periods with ``sufficient`` coverage (generated only when chosen)."""
    found: list[dict[str, Any]] = []
    specs = list(_SUGGESTIONS)
    per_year: Counter[int] = Counter()
    for month, plays in coverage.month_plays(db, sc).items():
        if month.year < sc.today.year:
            per_year[month.year] += plays
    if per_year:
        year = max(per_year, key=lambda y: (per_year[y], y))
        specs.append((f"year:{year}", "representative", f"The sound of {year}",
                      f"A sample of what you played in {year}, weighted by plays."))  # fmt: skip
    for spec, strategy, name, description in specs:
        if len(found) >= MAX_SUGGESTIONS:
            break
        try:
            period = periods.resolve(db, sc, spec)
        except (ValidationFailed, NotFound):
            continue
        if period.start_day > sc.today:
            continue
        cov = coverage.for_period(db, sc, period)
        if cov["state"] != "sufficient":
            continue
        found.append({"key": spec, "name": name, "description": description, "period": period.out(),
                      "plays": cov["counts"]["plays"],
                      "config": {"name": f"{name}: {period.label}"[:200], "strategy": strategy, "periods": [spec],
                                 "max_tracks": 50}})  # fmt: skip
    return found


def _suggested_block(db: Session, user: User, sc: HistoryScope) -> dict[str, Any] | None:
    found = suggestions(db, user, sc)
    return {"items": found} if found else None


overview.register("suggested_soundtracks", _suggested_block, order=30)


# --- sharing --------------------------------------------------------------------------------------------------------


def _month(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        value = value.astimezone(UTC)
    text_ = value.isoformat() if isinstance(value, datetime | date) else str(value)
    return text_[:7]


def _redact_evidence(evidence: dict[str, Any], redactions: dict[str, bool]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("kinds", "reason_label", "plays", "years", "nearby", "mixed_in"):
        if key in evidence:
            out[key] = evidence[key]
    if not redactions.get("durations"):
        for key in ("listened_ms", "unknown_durations"):
            if key in evidence:
                out[key] = evidence[key]
    for key in ("first_at", "last_at", "favorite_since"):
        if evidence.get(key):
            out[key] = _month(evidence[key]) if redactions.get("exact_timestamps") else evidence[key]
    return out


def _share_label(label: str, spec: str, redactions: dict[str, bool]) -> str:
    return "A life chapter" if redactions.get("chapter_names") and spec.startswith("chapter:") else label


def share_snapshot(db: Session, owner: User, snap: TimeMachineMixSnapshot, redactions: dict[str, bool],
                   *, kind: str = "mix_snapshot") -> dict[str, Any]:  # fmt: skip
    """A snapshot as it would be shared: names and labels as stored, library track ids (recipients see tracks
    through their own restrictions), no likes or ratings, redactions applied (``exact_timestamps`` → months,
    ``durations`` removed, ``chapter_names`` → "A life chapter")."""
    mix = db.get(TimeMachineMix, snap.mix_id)
    assert mix is not None
    entries = _entries(db, snap)
    lib = identity.library_info(db, owner, [e.track_id for e in entries if e.track_id is not None])
    out_entries: list[dict[str, Any]] = []
    for e in entries:
        if e.track_id is not None and e.track_id in lib and not lib[e.track_id].visible:
            continue
        played_at = e.played_at
        out_entries.append({"position": len(out_entries), "kind": e.kind,
                            "track_id": str(e.track_id) if e.track_id else None, "title": e.title,
                            "artist": e.artist, "album": e.album,
                            "played_at": (_month(played_at) if redactions.get("exact_timestamps") else _iso(played_at))
                            if played_at else None,
                            "evidence": _redact_evidence(e.evidence or {}, redactions)})  # fmt: skip
    cfg = snap.config or {}
    resolved = cfg.get("resolved_periods") or []
    return {"kind": kind, "name": mix.name, "strategy": mix.strategy, "number": snap.number,
            "generated_at": _month(snap.generated_at) if redactions.get("exact_timestamps") else _iso(
                snap.generated_at),
            "day": cfg.get("day"),
            "periods": [{"label": _share_label(p.get("label", ""), p.get("spec", ""), redactions),
                         "start_day": p.get("start_day"), "end_day": p.get("end_day")} for p in resolved],
            "coverage": {"state": (snap.coverage or {}).get("state"),
                         "warnings": [w.get("code") for w in (snap.coverage or {}).get("warnings", [])]},
            "entries": out_entries}  # fmt: skip


def _share_mix_snapshot(db: Session, owner: User, subject_id: uuid.UUID | None,
                        redactions: dict[str, bool]) -> dict[str, Any]:  # fmt: skip
    if subject_id is None:
        raise ValidationFailed({"subject_id": ["choose a soundtrack snapshot"]})
    return share_snapshot(db, owner, get_snapshot(db, owner, subject_id), redactions)


shares.register_subject("mix_snapshot", _share_mix_snapshot)
