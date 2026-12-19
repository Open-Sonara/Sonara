"""How plays are measured (Phase 43): what a player may say about a play, and the rules that turn it into a play, a
completed play or a skip. ``services/playback.py`` records with them, ``services/play_upkeep.py`` closes plays left
open and counts history again, Subsonic apps and Sonara Migration use the same thresholds.

Players report a play again and again under one id (``client_event_id``). Beside what every client always sent (when
it started, how much was played, whether it's over), a :class:`PlayReport` carries what newer players measure. Each
field may be missing, and an odd value is clamped or dropped (:meth:`PlayReport.clean`): a play is never lost because
of an optional field.

* **Clocks.** With the client's own time on the report (``client_time``), its clock is compared with the server's and
  ``started_at`` corrected by the difference (kept as ``detail.skew_ms``), see :func:`start_of`.
* **Speed.** ``played_ms`` is media time: at 2x, 30 seconds at the clock are 60 seconds heard. The time a play can have
  lasted and the time it takes the track to play through follow its speed.
* **Overlap.** Two plays of one recording by one person whose times overlap count once (two devices, a play reported
  and scrobbled), whichever arrives first, see :func:`overlaps_counted`. Different recordings at once both count.
* **Continued plays.** A play that moves to another device or goes on after a reload is reported as a new event that
  names the one it ``continues``. The earlier part keeps its listening time and gets ``continued_by``; it's no play,
  completed play or skip of its own. The last part is judged by all parts together (``detail.before``).
"""

from __future__ import annotations

import math
import re
import uuid
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, func, literal, select, text
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import ListeningEvent
from sonara.services.insights import config
from sonara.services.settings import InsightsSettings

SCHEMA_VERSION = 2  # ``features.playback_events``: what this server understands (1: without the fields below)

# What started a track (decisions §11.1), apart from the list it was queued from. Unknown ones become "other".
SOURCE_KINDS = ("mix", "radio", "autoplay", "discover", "related", "artist_page", "search", "blend", "watch",
                "time_machine", "flow", "module", "shared_playlist", "playlist", "import", "library", "history",
                "insights", "other")  # fmt: skip
REPEAT_MODES = ("off", "all", "one")

MAX_MS = 24 * 3600 * 1000  # one play never counts more than a day
MAX_AGE = timedelta(days=30)  # a play reported later than this is refused (players keep unsent plays as long)
AGE_MARGIN = timedelta(days=1)  # sent in time, late at the server
LATE = timedelta(minutes=5)  # a play that ended longer ago is told afterwards (offline): nothing starts now
CLOCK_TOLERANCE = timedelta(seconds=5)  # a difference up to this is the request's way, not the client's clock
CAP_SLACK_MS = 10_000
MIN_SPEED, MAX_SPEED = 0.1, 10.0
OVERLAP_SLACK = timedelta(seconds=2)  # songs that fade into each other, clocks read a moment apart
CONTINUE_WITHIN = timedelta(hours=24)
MAX_PARTS = 50

# Advisory lock namespace: one report per person at a time (29: their milestones, taken after it).
PERSON_LOCK = 28
_CLIENT = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class TooOld(ValidationFailed):
    """The play started longer ago than plays are accepted."""

    def __init__(self) -> None:
        super().__init__({"started_at": ["is outside the accepted range"]})


# --- what a report may say ----------------------------------------------------------------------------------------


def instant(when: datetime) -> str:
    """A moment as events and ``detail`` say it: ISO 8601 in UTC, whatever the database session's time zone is."""
    return when.astimezone(UTC).isoformat()


def whole_number(value: Any, low: int = 0, high: int = MAX_MS) -> int | None:
    """A number within ``low``..``high`` (values beyond are moved to the nearest end); None when it isn't one."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return max(low, min(high, round(value)))


def speed_of(value: Any) -> float | None:
    """A playback speed, or None when it can't be one."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return round(float(value), 3) if MIN_SPEED <= value <= MAX_SPEED else None


def short_text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    return _CONTROL.sub("", value).strip()[:limit] or None


def _moment(value: Any) -> datetime | None:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value if 1970 <= value.year <= 2200 else None


@dataclass(frozen=True, slots=True)
class PlayReport:
    """The optional half of a playback report. ``None`` means the player didn't say."""

    client_time: datetime | None = None  # the client's clock when it sent the report
    ended_at: datetime | None = None  # the client's clock when the play last moved
    client: str | None = None  # "web", "desktop", "subsonic:<app>"
    device_id: uuid.UUID | None = None  # dropped when it isn't one of the person's devices
    source_kind: str | None = None
    source_ref: str | None = None
    wall_ms: int | None = None  # time at the clock while it played (no pauses, no buffering)
    covered_ms: int | None = None  # distinct parts of the track heard
    crossfade_ms: int | None = None  # how long its end kept sounding under the next song
    start_position_ms: int | None = None
    end_position_ms: int | None = None
    speed: float | None = None  # average over the play
    offline: bool | None = None
    shuffle: bool | None = None
    repeat_mode: str | None = None
    continues: str | None = None  # the client event id this play goes on from
    interrupted: bool | None = None  # over here, but it may go on (the page closed, another device took over)
    pauses: int | None = None
    seeks: int | None = None
    schema_version: int | None = None
    assumed: bool | None = None  # nothing was measured: an app said "this was played" (a Subsonic scrobble)

    def clean(self) -> PlayReport:
        """The same report with odd values moved into range or dropped."""

        def flag(value: Any) -> bool | None:
            return value if isinstance(value, bool) else None

        client = self.client.strip() if isinstance(self.client, str) else None
        if client and not client.startswith("subsonic:") and not _CLIENT.match(client):
            client = None
        source = short_text(self.source_kind, 24)
        return replace(
            self,
            client_time=_moment(self.client_time),
            ended_at=_moment(self.ended_at),
            client=short_text(client, 48),
            device_id=self.device_id if isinstance(self.device_id, uuid.UUID) else None,
            source_kind=(source if source in SOURCE_KINDS else "other") if source else None,
            source_ref=short_text(self.source_ref, 96),
            wall_ms=whole_number(self.wall_ms),
            covered_ms=whole_number(self.covered_ms),
            crossfade_ms=whole_number(self.crossfade_ms, 0, 30_000),
            start_position_ms=whole_number(self.start_position_ms),
            end_position_ms=whole_number(self.end_position_ms),
            speed=speed_of(self.speed),
            offline=flag(self.offline),
            shuffle=flag(self.shuffle),
            repeat_mode=self.repeat_mode if self.repeat_mode in REPEAT_MODES else None,
            continues=short_text(self.continues, 64),
            interrupted=flag(self.interrupted),
            pauses=whole_number(self.pauses, 0, 10_000),
            seeks=whole_number(self.seeks, 0, 10_000),
            schema_version=whole_number(self.schema_version, 1, 1000),
            assumed=flag(self.assumed),
        )


EMPTY = PlayReport()
REPORT_FIELDS = tuple(f.name for f in fields(PlayReport) if f.name != "assumed")


# --- thresholds ---------------------------------------------------------------------------------------------------


def play_threshold_ms(duration_ms: int | None, cfg: InsightsSettings) -> int:
    """How much of a track must be heard for a play: ``play_min_seconds``, or ``play_min_percent`` of it when that's
    less."""
    least = cfg.play_min_seconds * 1000
    return min(least, duration_ms * cfg.play_min_percent // 100) if duration_ms else least


def is_complete(heard_ms: int | None, duration_ms: int | None, cfg: InsightsSettings) -> bool:
    """Whether that much of a track is a completed play (``complete_percent``); never without a known duration."""
    return bool(heard_ms is not None and duration_ms and heard_ms * 100 >= duration_ms * cfg.complete_percent)


def counts_as_play(db: Session, played_ms: int, duration_ms: int | None) -> bool:
    return played_ms >= play_threshold_ms(duration_ms, config.settings(db))


# --- clocks and speed ---------------------------------------------------------------------------------------------


def start_of(
    started_at: datetime, report: PlayReport, played_ms: int, now: datetime
) -> tuple[datetime, int | None]:
    """When the play really started, and the client clock's error in ms (None: it goes right, or the client didn't
    send its time).

    ``client_time`` minus now is how far the client's clock is ahead; anything beyond a few seconds is taken off
    ``started_at``. Its age on the client's clock decides whether the play is too old, not the date it claims. Without
    ``client_time`` the date must be plausible as it is (the rule before 1.15)."""
    if report.client_time is None:
        if started_at > now + timedelta(minutes=5) or started_at < now - MAX_AGE:
            raise TooOld
        return started_at, None
    age = report.client_time - started_at
    if age > MAX_AGE + AGE_MARGIN:
        raise TooOld
    skew = report.client_time - now
    wrong = abs(skew) > CLOCK_TOLERANCE
    if age < timedelta(0):  # the clock was set back during the play: at least as long ago as it played
        start = now - timedelta(milliseconds=report.wall_ms if report.wall_ms is not None else played_ms)
    else:
        start = now - age if wrong else min(started_at, now)
    return start, round(skew.total_seconds() * 1000) if wrong else None


def speed_for(report: PlayReport, played_ms: int) -> float | None:
    """The play's average speed: as told, else from its media time and time at the clock."""
    if report.speed is not None:
        return report.speed
    if report.wall_ms is not None and report.wall_ms >= 1000 and played_ms > 0:
        return speed_of(played_ms / report.wall_ms)
    return None


def believable_ms(played_ms: int, *, started_at: datetime, now: datetime, duration_ms: int | None,
                  report: PlayReport, speed: float | None) -> int:  # fmt: skip
    """``played_ms`` as far as it can be true: no more than the time since the start allows at the play's speed. A
    client that doesn't measure (no time at the clock, no coverage) can't have played more than the track either;
    one that does may have heard parts of it again."""
    elapsed = max(0, int((now - started_at).total_seconds() * 1000))
    most = int(elapsed * max(1.0, speed or 1.0)) + CAP_SLACK_MS
    if duration_ms and report.wall_ms is None and report.covered_ms is None:
        most = min(most, duration_ms + 5_000)
    return max(0, min(played_ms, most, MAX_MS))


def end_of(event: ListeningEvent, report: PlayReport, skew_ms: int | None, now: datetime) -> datetime:
    """When the play ended: as the client says (its clock corrected like the start), else the start and the time at
    the clock. A client that tells neither but reported a moment ago ends now; otherwise what it played is all that's
    known."""
    if report.ended_at is not None:
        told = report.ended_at - timedelta(milliseconds=skew_ms or 0)
        if event.started_at <= told <= now:
            return told
    if event.wall_ms is not None:
        return min(now, event.started_at + timedelta(milliseconds=event.wall_ms))
    if event.reported_at is not None and now - event.reported_at <= timedelta(minutes=1):
        return now
    return min(now, event.started_at + timedelta(milliseconds=event.played_ms / (event.speed or 1.0)))


def is_late(started_at: datetime, report: PlayReport, played_ms: int, skew_ms: int | None, now: datetime, *,
            keep_date: bool = False) -> bool:  # fmt: skip
    """Whether the report tells of a play that was over a while ago (it waited on the device), not of what plays now.
    A client that doesn't send its time tells what plays now."""
    if report.client_time is None and not keep_date:
        return False
    if report.ended_at is not None:
        end = report.ended_at - timedelta(milliseconds=skew_ms or 0)
    else:
        end = started_at + timedelta(milliseconds=report.wall_ms if report.wall_ms is not None else played_ms)
    return now - end > LATE


# --- one play at a time -------------------------------------------------------------------------------------------


def lock_person(db: Session, user_id: uuid.UUID) -> None:
    """One report of a person at a time, until the transaction ends. Every change to their events' outcomes takes it
    first, so plays that overlap or continue each other are judged one after the other, never against half of it."""
    db.execute(text("SELECT pg_advisory_xact_lock(:ns, :key)"),
               {"ns": PERSON_LOCK, "key": zlib.crc32(user_id.bytes) & 0x7FFFFFFF})  # fmt: skip


def overlaps_counted(
    db: Session,
    user_id: uuid.UUID,
    track_id: uuid.UUID,
    *,
    started_at: datetime,
    ended_at: datetime | None,
    completed: bool,
    duration_ms: int | None,
    speed: float | None,
    cfg: InsightsSettings,
    exclude: uuid.UUID | None = None,
) -> bool:
    """Whether a counted play of this recording by this person is going on at the same time as one that started at
    ``started_at``. A play takes as long as the track at its speed; one that was heard to the end, until it ended.
    Checked both ways: plays arrive in any order (a phone that was offline). Imported plays without a time of day
    say nothing about when."""
    length = duration_ms or cfg.play_min_seconds * 1000
    slack = slack_of(length)
    end = until(started_at, ended_at, completed, length, speed)
    plan = ListeningEvent.started_at + func.make_interval(
        0, 0, 0, 0, 0, 0, literal(length / 1000.0) / func.coalesce(ListeningEvent.speed, 1.0)
    )
    other_end = case(
        (and_(ListeningEvent.completed.is_(True), ListeningEvent.ended_at.isnot(None)),
         func.least(plan, ListeningEvent.ended_at)),
        else_=plan,
    )  # fmt: skip
    stmt = select(ListeningEvent.id).where(
        ListeningEvent.user_id == user_id,
        ListeningEvent.track_id == track_id,
        ListeningEvent.counted.is_(True),
        ListeningEvent.started_at > started_at - timedelta(milliseconds=length / MIN_SPEED),
        ListeningEvent.started_at < end - slack,
        other_end > started_at + slack,
        func.coalesce(ListeningEvent.time_precision, "second") != "day",
    )
    if exclude is not None:
        stmt = stmt.where(ListeningEvent.id != exclude)
    return db.scalar(stmt.limit(1)) is not None


def slack_of(length_ms: int) -> timedelta:
    """How far two plays may overlap without being the same one (less for very short tracks)."""
    return min(OVERLAP_SLACK, timedelta(milliseconds=length_ms / 20))


def until(started_at: datetime, ended_at: datetime | None, completed: bool, length_ms: int,
          speed: float | None) -> datetime:  # fmt: skip
    """When a play is over for :func:`overlaps_counted`."""
    plan = started_at + timedelta(milliseconds=length_ms / (speed or 1.0))
    return min(plan, ended_at) if completed and ended_at is not None else plan


# --- what a report changes ----------------------------------------------------------------------------------------


def apply(event: ListeningEvent, report: PlayReport, *, played_ms: int, speed: float | None, skew_ms: int | None,
          now: datetime) -> None:  # fmt: skip
    """Put a report's measurements on the event. Reports may overtake each other: totals only grow."""
    event.played_ms = max(event.played_ms, played_ms)
    if report.wall_ms is not None:
        elapsed = max(0, int((now - event.started_at).total_seconds() * 1000)) + CAP_SLACK_MS
        event.wall_ms = max(event.wall_ms or 0, min(report.wall_ms, elapsed))
    if report.covered_ms is not None:
        most = min(event.played_ms, event.duration_ms) if event.duration_ms else event.played_ms
        event.covered_ms = max(event.covered_ms or 0, min(report.covered_ms, most))
    last = event.duration_ms or MAX_MS
    if event.start_position_ms is None and report.start_position_ms is not None:
        event.start_position_ms = min(report.start_position_ms, last)
    if report.end_position_ms is not None:
        event.end_position_ms = min(report.end_position_ms, last)
    if speed is not None:
        event.speed = speed
    for name in ("offline", "shuffle", "repeat_mode", "schema_version"):
        value = getattr(report, name)
        if value is not None:
            setattr(event, name, value)
    if event.source_kind is None and report.source_kind is not None:
        event.source_kind, event.source_ref = report.source_kind, report.source_ref
    detail = detail_of(event)
    for name in ("pauses", "seeks"):
        value = getattr(report, name)
        if value is not None:
            detail[name] = max(int(detail.get(name) or 0), value)
    if report.crossfade_ms is not None:
        # no more than what was left of the song
        left = event.duration_ms - (event.end_position_ms or 0) if event.duration_ms else report.crossfade_ms
        detail["crossfade_ms"] = max(0, min(report.crossfade_ms, left))
    if skew_ms is not None:
        detail["skew_ms"] = skew_ms
    if report.assumed:
        detail["assumed"] = True
    event.detail = detail or None


def mark_closed(event: ListeningEvent, why: str) -> None:
    """Sonara ended the play, not its player: ``sweep`` or ``continued``."""
    event.detail = {**detail_of(event), "closed": why}


def reopen(event: ListeningEvent, *, more: bool) -> bool:
    """A play that Sonara itself ended (:func:`mark_closed`) takes its player's later report (``more``: it has
    something to add). One its player ended stays as it is."""
    detail = detail_of(event)
    if not more or detail.pop("closed", None) is None:
        return False
    event.ended_at = None
    event.detail = detail or None
    return True


# --- outcomes -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tally:
    """What an event adds to the person's statistics of its recording."""

    plays: int = 0
    completed: int = 0
    partial: int = 0
    skips: int = 0
    listened_ms: int = 0

    def __add__(self, other: Tally) -> Tally:
        return Tally(self.plays + other.plays, self.completed + other.completed, self.partial + other.partial,
                     self.skips + other.skips, self.listened_ms + other.listened_ms)  # fmt: skip

    def __sub__(self, other: Tally) -> Tally:
        return Tally(self.plays - other.plays, self.completed - other.completed, self.partial - other.partial,
                     self.skips - other.skips, self.listened_ms - other.listened_ms)  # fmt: skip

    def __bool__(self) -> bool:
        return bool(self.plays or self.completed or self.partial or self.skips or self.listened_ms)


def tally(event: ListeningEvent) -> Tally:
    partial = event.counted and event.ended_at is not None and not event.completed
    return Tally(
        int(event.counted), int(event.completed), int(partial), int(event.skipped), event.played_ms or 0
    )


def detail_of(event: ListeningEvent) -> dict[str, Any]:
    return dict(event.detail or {})


def heard(event: ListeningEvent) -> tuple[int, int]:
    """Media time and distinct parts heard of this play with the parts before it (``detail.before``). Without a
    measured coverage, the time stands for it."""
    before = (event.detail or {}).get("before") or {}
    played = event.played_ms + int(before.get("played_ms") or 0)
    own = event.covered_ms if event.covered_ms is not None else event.played_ms
    covered = own + int(before.get("covered_ms") or 0)
    ended, started = before.get("end_position_ms"), event.start_position_ms
    if ended is not None and started is not None and started < ended:  # it went on from further back
        covered -= min(int(ended) - started, own)
    return played, min(covered, event.duration_ms) if event.duration_ms else covered


def carried(event: ListeningEvent) -> dict[str, Any]:
    """``detail.before`` for the event that continues ``event``."""
    before = (event.detail or {}).get("before") or {}
    played, covered = heard(event)
    document: dict[str, Any] = {"started_at": before.get("started_at") or instant(event.started_at),
                                "played_ms": played, "covered_ms": covered}  # fmt: skip
    if event.end_position_ms is not None:
        document["end_position_ms"] = event.end_position_ms
    if before.get("announced") or (event.detail or {}).get("announced"):
        document["announced"] = True
    return document


def judge(db: Session, event: ListeningEvent, cfg: InsightsSettings) -> None:
    """Set ``counted``, ``completed`` and ``skipped`` from what's known of the play. Once counted, a play stays
    counted, unless it goes on in another event: then that one carries the outcome."""
    if event.continued_by is not None:
        event.counted = event.completed = event.skipped = False
        return
    ended = event.ended_at is not None
    played, covered = heard(event)
    covered += int((event.detail or {}).get("crossfade_ms") or 0)
    enough = played >= play_threshold_ms(event.duration_ms, cfg)
    complete = ended and is_complete(covered, event.duration_ms, cfg)
    if enough and not event.counted and event.track_id is not None:
        event.counted = not overlaps_counted(
            db, event.user_id, event.track_id, started_at=event.started_at, ended_at=event.ended_at,
            completed=complete, duration_ms=event.duration_ms, speed=event.speed, cfg=cfg, exclude=event.id)  # fmt: skip
    event.completed = bool(event.counted and complete)
    event.skipped = ended and not event.counted and not enough


def own_event(db: Session, user_id: uuid.UUID, client_event_id: str) -> ListeningEvent | None:
    """One of the person's events, locked."""
    return db.scalar(
        select(ListeningEvent)
        .where(ListeningEvent.user_id == user_id, ListeningEvent.client_event_id == client_event_id)
        .with_for_update()
    )


def _may_continue(first: ListeningEvent, event: ListeningEvent) -> bool:
    if (first.id == event.id or first.origin is not None or first.track_id != event.track_id
            or first.continued_by not in (None, event.client_event_id)):  # fmt: skip
        return False
    left = first.ended_at or first.reported_at or first.started_at
    return first.started_at <= event.started_at and event.started_at - left <= CONTINUE_WITHIN


def link(db: Session, first: ListeningEvent, event: ListeningEvent, cfg: InsightsSettings) -> Tally:
    """``event`` goes on with ``first``'s play. Returns the change to the statistics (``event`` isn't judged yet)."""
    before = tally(first)
    if first.ended_at is None:
        first.ended_at = first.reported_at or first.started_at
        mark_closed(first, "continued")
    document = carried(first)
    first.continued_by = event.client_event_id
    judge(db, first, cfg)
    db.flush()  # ``event`` is judged by what's in the database: the first part doesn't count there any more
    event.detail = {**detail_of(event), "continues": first.client_event_id, "before": document}
    return tally(first) - before


def continue_from(db: Session, event: ListeningEvent, first_id: str, cfg: InsightsSettings) -> Tally:
    """The report says this play goes on with ``first_id``'s. When that event isn't here (yet), the id is kept for
    when it arrives (:func:`find_successor`); when it can't be continued (another recording, a day later, already
    continued) both stay plays of their own."""
    first = own_event(db, event.user_id, first_id)
    if first is None:
        event.detail = {**detail_of(event), "continues": first_id}
        return Tally()
    return link(db, first, event, cfg) if _may_continue(first, event) else Tally()


def find_successor(db: Session, event: ListeningEvent) -> ListeningEvent | None:
    """An event that arrived before this one and said it continues it."""
    return db.scalar(
        select(ListeningEvent)
        .where(
            ListeningEvent.user_id == event.user_id,
            ListeningEvent.track_id == event.track_id,
            ListeningEvent.started_at >= event.started_at,
            ListeningEvent.started_at <= event.started_at + 2 * CONTINUE_WITHIN,
            ListeningEvent.detail["continues"].astext == event.client_event_id,
        )
        .order_by(ListeningEvent.started_at)
        .limit(1)
        .with_for_update()
    )


def carry_forward(db: Session, event: ListeningEvent, cfg: InsightsSettings) -> Tally:
    """A part that was continued changed (its last report came late): judge what went on from it again."""
    change = Tally()
    for _ in range(MAX_PARTS):
        if event.continued_by is None:
            break
        following = own_event(db, event.user_id, event.continued_by)
        if following is None:
            break
        before = tally(following)
        following.detail = {**detail_of(following), "before": carried(event)}
        judge(db, following, cfg)
        change += tally(following) - before
        event = following
    return change


def last_part(db: Session, event: ListeningEvent) -> ListeningEvent:
    """The event that carries the outcome of this play: itself, unless it went on on another device or after a
    reload."""
    for _ in range(MAX_PARTS):
        following = own_event(db, event.user_id, event.continued_by) if event.continued_by else None
        if following is None:
            break
        event = following
    return event


# --- deleted history ----------------------------------------------------------------------------------------------


def deleted_since(db: Session, user_id: uuid.UUID, started_at: datetime, *, track_id: uuid.UUID,
                  device_id: uuid.UUID | None = None, device_label: str | None = None,
                  client: str | None = None) -> bool:  # fmt: skip
    """Whether the person deleted the history this play belongs to after it started. Its report arrives afterwards (a
    song playing while the history is deleted, a phone that was offline) and must not bring it back."""
    from sonara.services.insights import selection

    gone = selection.deleted(db, user_id, since=started_at)
    if not gone:
        return False
    recording, device = f"t:{track_id}", selection.device_key(user_id, device_id, device_label, client)
    return any(c.covers(started_at, recording=recording, device=device, client=client, source="native")
               for c in gone)  # fmt: skip


def parts_deleted(db: Session, user_id: uuid.UUID, links: Iterable[tuple[str, str | None, str | None]],
                  cfg: InsightsSettings) -> list[ListeningEvent]:  # fmt: skip
    """Parts of plays were deleted: ``links`` names each, the part it went on from and the part that went on from it.
    What is left on both sides goes together again or stands alone, and is judged by what is still there. Returns the
    events that changed."""
    before = {event_id: continues for event_id, continues, _ in links}
    after = {event_id: continued_by for event_id, _, continued_by in links}

    def left(event_id: str | None, way: dict[str, str | None]) -> str | None:
        for _ in range(MAX_PARTS):
            if event_id is None or event_id not in way:
                break
            event_id = way[event_id]
        return event_id

    sides = {(left(event_id, before), left(event_id, after)) for event_id in before}
    changed: dict[uuid.UUID, ListeningEvent] = {}
    for first_id, following_id in sorted(sides, key=str):
        first = own_event(db, user_id, first_id) if first_id else None
        following = own_event(db, user_id, following_id) if following_id else None
        if following is not None:
            following.detail = {
                k: v for k, v in detail_of(following).items() if k not in ("before", "continues")
            }
            following.counted = following.completed = following.skipped = False
        if first is not None:
            first.continued_by = None
        db.flush()
        if first is not None and following is not None and _may_continue(first, following):
            link(db, first, following, cfg)
        elif first is not None:
            judge(db, first, cfg)
        db.flush()
        if following is not None:
            judge(db, following, cfg)
            carry_forward(db, following, cfg)
        for event in (first, following):
            if event is not None:
                changed[event.id] = event
    db.flush()
    return list(changed.values())
