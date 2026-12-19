"""Random listening histories and a plain Python count of them, written from the definitions (Phase 43, decisions §3) and
not from Sonara's code: what ``history.py``, the rollups, Statistics, Rewind and Time Machine are held against.

``world(db, seed)`` makes a person in one of :data:`ZONES` with a library, two import sources, two devices and a few
hundred plays; ``expected(events)`` counts them; ``answers(db, scope)`` asks the reader the same questions.
"""

from __future__ import annotations

import random
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from sonara.models import Device, User
from sonara.services.timemachine import history, keys, sessions
from sonara.services.timemachine.history import COUNT_NAMES, Only
from tests.timemachine_helpers import Play, make_external, make_source, make_track, make_user, seed_events

NOW = datetime(2026, 6, 15, 12, tzinfo=UTC)
FIRST, LAST = date(2025, 2, 10), date(2026, 6, 15)
ZONES = ("America/Los_Angeles", "Asia/Kolkata", "Australia/Lord_Howe", "Pacific/Auckland", "America/St_Johns",
         "Europe/London")  # fmt: skip
LENGTH = 200_000
# days on which some of the zones change their clocks
CHANGES = (date(2025, 3, 9), date(2025, 3, 30), date(2025, 4, 6), date(2025, 9, 28), date(2025, 10, 5),
           date(2025, 10, 26), date(2025, 11, 2))  # fmt: skip
PERIODS = (
    (FIRST, LAST), (date(2025, 1, 1), date(2025, 12, 31)), (date(2025, 3, 9), date(2025, 3, 9)),
    (date(2025, 3, 17), date(2025, 11, 2)), (date(2025, 10, 1), date(2025, 10, 31)),
)  # fmt: skip


# --- the plain count ------------------------------------------------------------------------------------------------


@dataclass
class Counted:
    """A play as the definitions read it."""

    play: Play
    tz: str
    continued: bool
    id: uuid.UUID = field(default_factory=uuid.uuid4)

    @property
    def is_play(self) -> bool:
        return self.play.counted and not self.continued

    @property
    def day_only(self) -> bool:
        return not isinstance(self.play.at, datetime)

    @property
    def start(self) -> datetime:
        at = self.play.at
        return at if isinstance(at, datetime) else datetime(at.year, at.month, at.day, tzinfo=UTC)

    @property
    def day(self) -> date:
        at = self.play.at
        return at.astimezone(ZoneInfo(self.tz)).date() if isinstance(at, datetime) else at

    @property
    def hour(self) -> int:
        at = self.play.at
        return at.astimezone(ZoneInfo(self.tz)).hour if isinstance(at, datetime) else -1

    @property
    def unknown(self) -> bool:
        return self.play.played_ms is None

    @property
    def completed(self) -> bool:
        said = self.play.completed
        return (said if said is not None else not self.play.skipped) and self.is_play

    @property
    def skipped(self) -> bool:
        return self.play.skipped and not self.play.counted and self.play.continued_by is None

    @property
    def length(self) -> int:
        return self.play.duration_ms or (LENGTH if self.play.track else 0)

    @property
    def known(self) -> bool:
        """How it ended is known: its end and the track's length are, or it was said to be complete or skipped."""
        if self.play.continued_by is not None:
            return self.completed
        whole = not self.unknown and not self.day_only and self.length > 0
        return self.play.skipped or self.completed or whole

    @property
    def key(self) -> str:
        p = self.play
        if p.track is not None:
            return f"t:{p.track.id}"  # type: ignore[union-attr]
        if p.external is not None:
            return f"x:{p.external.id}"  # type: ignore[union-attr]
        return keys.snapshot_key(p.title, p.artist)

    @property
    def source(self) -> str:
        source = self.play.source
        if source is None:
            return "native"
        return "imported" if isinstance(source, str) else str(source.id)  # type: ignore[union-attr]

    @property
    def client(self) -> str:
        p = self.play
        if p.device_id is not None:
            return f"d:{p.device_id}"
        if p.device_label:
            return f"l:{p.device_label}"
        return f"c:{p.client}" if p.client else ""

    @property
    def quality(self) -> str:
        said = self.play.delivered or {}
        if said.get("transcoded"):
            return "transcoded"
        return {True: "lossless", False: "lossy", None: ""}[said.get("lossless")]

    @property
    def network(self) -> str:
        return (self.play.delivered or {}).get("network", "")

    def counts(self) -> dict[str, int]:
        p = self.play
        covered = p.covered_ms is not None and self.length > 0
        # a part that went on from further back heard that much of the part before it again
        left_at = ((p.detail or {}).get("before") or {}).get("end_position_ms")
        again = max(left_at - p.start_position_ms, 0) if None not in (left_at, p.start_position_ms) else 0
        heard = max(min(p.covered_ms or 0, self.length) - again, 0) if covered else 0
        guessed = self.unknown and self.is_play
        return {
            "events": 1, "plays": int(self.is_play), "listened_ms": p.played_ms or 0,
            "unknown_duration": int(self.unknown), "completed": int(self.completed), "skipped": int(self.skipped),
            "day_precision": int(self.day_only), "minute_precision": int(p.precision == "minute" and not self.day_only),
            "unmatched": int(p.track is None), "known_outcome": int(self.known),
            "known_plays": int(self.known and self.is_play), "wall_ms": p.wall_ms or 0,
            "wall_events": int(p.wall_ms is not None), "covered_ms": heard, "covered_events": int(covered),
            "equivalent_milli": (2000 * heard + self.length) // (2 * self.length) if covered else 0,
            "unknown_plays": int(guessed), "estimate_ms": self.length if guessed else 0,
        }  # fmt: skip


def added(events: Iterable[Counted], group: Callable[[Counted], Any]) -> dict[Any, dict[str, int]]:
    out: dict[Any, dict[str, int]] = defaultdict(lambda: dict.fromkeys(COUNT_NAMES, 0))
    for e in events:
        slot = out[group(e)]
        for name, n in e.counts().items():
            slot[name] += n
    return dict(out)


def run_of(days: set[date]) -> tuple[int, date | None]:
    """(the longest run of days, its first day), the earliest of equally long ones."""
    best: tuple[int, date | None] = (0, None)
    for day in sorted(days):
        if day - timedelta(days=1) in days:
            continue
        n = 1
        while day + timedelta(days=n) in days:
            n += 1
        if n > best[0]:
            best = (n, day)
    return best


def ended(e: Counted) -> datetime:
    return e.start + timedelta(milliseconds=e.play.played_ms or 0)


def split(events: list[Counted], gap: int) -> list[tuple[Any, ...]]:
    """Sessions: plays of one source and client, each starting within the gap after the one before ended."""
    streams: dict[tuple[str, str], list[Counted]] = defaultdict(list)
    for e in sorted(events, key=lambda e: (e.start, e.id)):
        if not e.day_only:
            streams[(e.source, e.client)].append(e)
    found: list[list[Counted]] = []
    for stream in streams.values():
        current: list[Counted] = []
        for e in stream:
            if current and e.start <= ended(current[-1]) + timedelta(minutes=gap):
                current.append(e)
            else:
                current = [e]
                found.append(current)
    out = []
    for s in found:
        out.append((s[0].id, s[0].day, s[0].start, max(ended(e) for e in s), s[0].source, s[0].client, len(s),
                    sum(e.is_play for e in s), sum(e.play.played_ms or 0 for e in s), sum(e.completed for e in s),
                    sum(e.skipped for e in s), len({e.key for e in s})))  # fmt: skip
    return sorted(out, key=lambda s: (s[2], s[0]))


def added_up(found: sessions.PeriodSessions) -> sessions.SessionTotals:
    """What sessions add up to, one by one (those with a play)."""
    rows = [r for r in found.rows if r.plays]
    return sessions.SessionTotals(
        sessions=len(rows), length_ms=sum(r.length_ms for r in rows), plays=sum(r.plays for r in rows),
        listened_ms=sum(r.listened_ms for r in rows), completed=sum(r.completed for r in rows),
        known_plays=sum(r.known_plays for r in rows), skipped=sum(r.skipped for r in rows),
        known_outcome=sum(r.known_outcome for r in rows), missing=found.missing,
        longest=min(rows, key=lambda r: (-r.length_ms, -r.listened_ms, r.started_at), default=None),
    )  # fmt: skip


def listed(found: sessions.PeriodSessions) -> list[tuple[Any, ...]]:
    """The reader's sessions as :func:`split` gives them."""
    return [(r.id, r.day, r.started_at, r.ended_at, r.source_key, r.client_key, r.events, r.plays, r.listened_ms,
             r.completed, r.skipped, r.tracks) for r in found.rows]  # fmt: skip


# --- random histories -----------------------------------------------------------------------------------------------


@dataclass
class World:
    user: User
    tz: str
    events: list[Counted]
    rng: random.Random
    draw: Callable[[], Play]
    sources: list[Any]
    tracks: list[Any]

    def add(self, db: Session, plays: list[Play]) -> None:
        self.events += _seeded(db, self.user, self.tz, plays)


def _seeded(db: Session, user: User, tz: str, plays: list[Play]) -> list[Counted]:
    counted = {p.event_id for p in plays if p.event_id and p.counted}
    out = [Counted(p, tz, p.continued_by is not None and p.continued_by in counted) for p in plays]
    for e, row_id in zip(out, seed_events(db, user, plays), strict=True):
        e.id = row_id
    return out


def world(db: Session, seed: int, events: int = 420) -> World:
    rng = random.Random(seed)
    tz = ZONES[seed % len(ZONES)]
    zone = ZoneInfo(tz)
    user = make_user(db, f"listener{seed}", tz=tz)
    tracks = [make_track(db, f"Song {n}", artist=f"Artist {n % 5}", album=f"Album {n % 4}",
                         featured=["Guest"] if n % 6 == 0 else []) for n in range(12)]  # fmt: skip
    outside = [make_external(db, f"Elsewhere {n}", ["Distant"]) for n in range(2)]
    sources = [make_source(db, user, "Spotify"), make_source(db, user, "Last.fm", "lastfm")]
    phones = [Device(user_id=user.id, name=f"Phone {n}", device_type="mobile") for n in range(2)]
    db.add_all(phones)
    db.commit()
    span = (LAST - FIRST).days

    def moment() -> datetime:
        day = rng.choice(CHANGES) if rng.random() < 0.15 else FIRST + timedelta(days=rng.randrange(span))
        hour = rng.choice((0, 1, 2, 3, 22, 23)) if rng.random() < 0.4 else rng.randrange(24)
        local = datetime(day.year, day.month, day.day, hour, rng.randrange(60), rng.randrange(60), tzinfo=zone,
                         fold=rng.randrange(2))  # fmt: skip
        return local.astimezone(UTC)

    def native(play: Play) -> Play:
        if rng.random() < 0.6:
            play.device_id = rng.choice(phones).id
        elif rng.random() < 0.5:
            play.device_label = rng.choice(("Symfonium", "Old phone"))
        play.client = rng.choice(("web", "desktop", None))
        play.context_type = rng.choice(("album", "playlist", None))
        play.source_kind = rng.choice(("mix", "radio", None))
        if rng.random() < 0.7:
            lossless = rng.random() < 0.5
            play.delivered = {"lossless": lossless, "transcoded": not lossless and rng.random() < 0.5,
                              "network": rng.choice(("local", "remote"))}  # fmt: skip
        if rng.random() < 0.6:
            play.wall_ms = (play.played_ms or 0) + rng.randrange(20_000)
            play.covered_ms = rng.randrange(LENGTH + 5_000)
        return play

    def imported(play: Play) -> Play:
        play.source = rng.choice((*sources, "imported"))
        if rng.random() < 0.35:  # not in the library
            play.track, play.external = None, rng.choice((*outside, None))
            play.title, play.artist = f"Lost {rng.randrange(3)}", rng.choice(("Nobody", "nobody "))
            play.duration_ms = rng.choice((None, LENGTH))
        if rng.random() < 0.4:
            play.played_ms, play.counted, play.skipped, play.completed = None, True, False, False
        at = play.at
        assert isinstance(at, datetime)
        how = rng.random()
        if how < 0.4:
            play.at, play.precision = at.replace(second=0), "minute"
        elif how < 0.75:
            play.at, play.precision = at.date(), "day"
        return play

    def draw() -> Play:
        played = rng.choice((4_000, 25_000, 110_000, 185_000, LENGTH))
        counted = played >= 30_000
        play = Play(moment(), rng.choice(tracks), played_ms=played, counted=counted,
                    skipped=not counted and rng.random() < 0.9, completed=played >= 0.9 * LENGTH)  # fmt: skip
        return native(play) if rng.random() < 0.55 else imported(play)

    plays = [draw() for _ in range(events)]
    for n in range(12):  # went on on another device: one play, with the time of both
        at, track = moment(), rng.choice(tracks)
        first_ms, then_ms = rng.choice((4_000, 90_000)), rng.choice((4_000, 100_000, 190_000))
        plays.append(native(Play(at, track, played_ms=first_ms, counted=first_ms >= 30_000, completed=False,
                                 continued_by=f"went-on-{seed}-{n}")))  # fmt: skip
        plays.append(native(Play(at + timedelta(minutes=2), track, played_ms=then_ms, counted=then_ms >= 30_000,
                                 skipped=then_ms < 30_000, completed=then_ms >= 0.9 * LENGTH,
                                 event_id=f"went-on-{seed}-{n}", start_position_ms=rng.choice((None, first_ms - 3_000)),
                                 detail={"before": {"covered_ms": first_ms, **({"end_position_ms": first_ms}
                                                                              if rng.random() < 0.8 else {})}})))  # fmt: skip
    return World(user, tz, _seeded(db, user, tz, plays), rng, draw, sources, tracks)


# --- the same questions asked of the reader and of the plain count ---------------------------------------------------


def answers(db: Session, sc: history.HistoryScope, only: Only | None = None) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for span in PERIODS:
        out["days", span] = {
            (d.day, d.source_key): d.counts() for d in history.days(db, sc, *span, only=only)
        }
        for by in _GROUPS:
            found = history.hours(db, sc, *span, by=by, only=only)
            assert [g.by for g in found] == sorted(g.by for g in found)
            out[by, span] = {g.by: g.counts() for g in found}
        fewer = history.hours(db, sc, *span, by=("day", "hour"), only=only, names=("plays", "listened_ms"))
        assert [(g.by, g.plays, g.listened_ms) for g in fewer] == [
            (by, c["plays"], c["listened_ms"]) for by, c in sorted(out[("day", "hour"), span].items())
        ]
        rows = history.recordings(db, sc, *span, played_only=False, only=only)
        out["recordings", span] = {r.key: (r.plays, r.events, r.listened_ms, r.unknown_duration, r.skipped, r.completed,
                                           r.known_outcome, r.known_plays, r.covered_ms, r.equivalent_milli, r.first_at,
                                           r.last_at, r.sources) for r in rows}  # fmt: skip
        masks = history.unique_days(db, sc, *span, only=only)
        out["played on", span] = {k: history.days_in([m]) for k, m in masks.items()}
        total = history.totals(db, sc, *span, only=only)
        streaks = history.streaks(db, sc, *span, only=only)
        assert history.played_on(db, sc, *span, only=only) == {
            day for (day, _), c in out["days", span].items() if c["plays"]
        }
        out["totals", span] = (total.counts(), total.recordings, total.unmatched_recordings, total.active_days,
                               history.count_days(masks.values()), streaks.longest, streaks.longest_start)  # fmt: skip
        assert history.recording_count(db, sc, *span, only=only) == total.recordings
    return out


_GROUPS: dict[tuple[str, ...], Callable[[Counted], Any]] = {
    ("weekday", "hour"): lambda e: (e.day.isoweekday(), e.hour),
    ("day", "hour"): lambda e: (e.day, e.hour),
    ("month", "source_key"): lambda e: (e.day.replace(day=1), e.source),
    ("year",): lambda e: (e.day.year,),
    ("client_key",): lambda e: (e.client,),
    ("context_type", "source_kind"): lambda e: (e.play.context_type or "", e.play.source_kind or ""),
    ("quality", "network"): lambda e: (e.quality, e.network),
    (): lambda _e: (),
}


def expected(events: list[Counted]) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for span in PERIODS:
        inside = [e for e in events if span[0] <= e.day <= span[1]]
        out["days", span] = added(inside, lambda e: (e.day, e.source))
        for by, group in _GROUPS.items():
            out[by, span] = added(inside, group)
        by_key: dict[str, list[Counted]] = defaultdict(list)
        for e in inside:
            by_key[e.key].append(e)
        rows = {}
        for key, mine in by_key.items():
            played = [e.start for e in mine if e.is_play]
            n = added(mine, lambda _e: 0)[0]
            rows[key] = (n["plays"], n["events"], n["listened_ms"], n["unknown_duration"], n["skipped"], n["completed"],
                         n["known_outcome"], n["known_plays"], n["covered_ms"], n["equivalent_milli"],
                         min(played, default=None), max(played, default=None),
                         frozenset(e.source for e in mine))  # fmt: skip
        out["recordings", span] = rows
        days = {k: sorted({e.day for e in mine if e.is_play}) for k, mine in by_key.items()}
        out["played on", span] = {k: d for k, d in days.items() if d}
        active = {e.day for e in inside if e.is_play}
        whole = added(inside, lambda _e: 0).get(0, dict.fromkeys(COUNT_NAMES, 0))
        out["totals", span] = (whole, sum(1 for d in days.values() if d),
                               sum(1 for k, d in days.items() if d and not k.startswith("t:")), len(active),
                               len(active), *run_of(active))  # fmt: skip
    return out


def same(got: dict[Any, Any], want: dict[Any, Any], how: str) -> None:
    """Both say the same of everything (else: what differs first)."""
    assert got.keys() == want.keys()
    for name, value in want.items():
        if got[name] == value:
            continue
        differs = [(k, got[name].get(k), value.get(k)) for k in {**got[name], **value}
                   if got[name].get(k) != value.get(k)] if isinstance(value, dict) else [(got[name], value)]  # fmt: skip
        raise AssertionError(f"{how}, {name}: {len(differs)} differ, such as {differs[0]}")
