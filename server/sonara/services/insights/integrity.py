"""Whether a person's numbers are right (spec 58.54): checks that look, put right what can be counted again, and say what
they found, and how much is known about the plays in the first place. Nothing is ever taken out of the history here: what
looks wrong is listed, and the person decides.

A job per person (``validate``: "Check again", and by itself every :data:`EVERY`) runs :data:`CHECKS` one after the other
and keeps the last result of each in ``insights_checks``. Pages read those rows; :func:`coverage` is read from the sums per
hour, so it is there at once. "Recalculate" (``recount``) judges every native play again by today's rules and
counts all months anew; summarized months (``timemachine/sealing.py``) keep their sums.
"""

from __future__ import annotations

import random
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    InsightsCheck,
    TimeMachineDirty,
    TimeMachineMonth,
    TimeMachineState,
    User,
    UserTrackStatistics,
)
from sonara.services.insights import jobs, scope, tick
from sonara.services.timemachine import aggregates, counting, history, keys, sealing
from sonara.services.timemachine.exclusions import ExclusionSet
from sonara.services.timemachine.history import month_start

__all__ = ["CHECKS", "FIELDS", "Check", "Found", "coverage", "recount", "refused", "results", "validate"]

EVERY = timedelta(days=7)
PER_TICK = 20  # people whose check is started by one tick
MONTHS = 3  # counted again per run, beside the last complete one
TRACKS = 200  # whose statistics are counted again per run
SHOWN = 20  # days, months or plays named in a result
DAY_MS = 86_400_000
PLAYS_PER_HOUR = 60  # of one person in Sonara; more than one song a minute isn't listening
SAME_PLAY_S = 120  # two sources telling of the same song within this time
SKEW_MS = 300_000


@dataclass
class Found:
    looked_at: int = 0
    found: int = 0
    repaired: int = 0
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Check:
    """``good`` and ``bad`` are what the page says (``{found}``, ``{looked_at}``, ``{repaired}``), ``good_one`` and
    ``bad_one`` when it is about one; ``means`` what it is about and what can be done."""

    key: str
    label: str
    good: str
    bad: str
    means: str
    run: Callable[[Session, User, TimeMachineState | None], Found]
    bad_one: str
    good_one: str = ""

    def says(self, found: int, looked_at: int, repaired: int) -> str:
        if not looked_at:
            return "There was nothing to look at."
        words = (self.bad_one if found == 1 else self.bad) if found else (
            self.good_one if looked_at == 1 and self.good_one else self.good)  # fmt: skip
        return words.format(found=f"{found:,}", looked_at=f"{looked_at:,}", repaired=f"{repaired:,}")


# --- the checks ----------------------------------------------------------------------------------------------------------


def _sums(db: Session, user: User, state: TimeMachineState | None) -> Found:
    """Some months counted again from their single plays (``sealing.recounted``): the last complete one and a few at random."""
    if state is None or state.complete_through is None:
        return Found()
    first_open = state.sealed_before or date(1900, 1, 1)
    waiting = select(TimeMachineDirty.month).where(TimeMachineDirty.user_id == user.id)
    months = list(db.scalars(
        select(TimeMachineMonth.month).where(TimeMachineMonth.user_id == user.id, TimeMachineMonth.month >= first_open,
                                             TimeMachineMonth.month < month_start(state.complete_through),
                                             TimeMachineMonth.sealed.is_(False), TimeMachineMonth.month.not_in(waiting))
        .distinct().order_by(TimeMachineMonth.month)
    ))  # fmt: skip
    chosen = sorted({*months[-1:], *random.sample(months, min(MONTHS, len(months)))})
    wrong, looked = [], 0
    for month in chosen:
        outcome = sealing.recounted(db, user, month)
        looked += outcome.status != "waiting"
        if outcome.status == "corrected":
            wrong.append(month.isoformat()[:7])
    return Found(looked, len(wrong), len(wrong), {"months": wrong} if wrong else {})


def _statistics(db: Session, user: User, state: TimeMachineState | None) -> Found:
    """Play counts per song, counted again for some songs (``privacy.rebuild_track_statistics``)."""
    from sonara.services.privacy import rebuild_track_statistics

    table = UserTrackStatistics
    ids = list(db.scalars(select(table.track_id).where(table.user_id == user.id).order_by(func.random()).limit(TRACKS)))  # fmt: skip

    def counted() -> dict[uuid.UUID, tuple[int, ...]]:
        db.expire_all()
        rows = db.execute(select(table.track_id, table.play_count, table.complete_count, table.partial_count,
                                 table.skip_count, table.total_listened_ms)
                          .where(table.user_id == user.id, in_values(table.track_id, ids)))  # fmt: skip
        return {r[0]: tuple(r[1:]) for r in rows}

    if not ids:
        return Found()
    before = counted()
    rebuild_track_statistics(db, user.id, ids)
    after = counted()
    wrong = [t for t in ids if before.get(t) != after.get(t)]
    return Found(
        len(ids), len(wrong), len(wrong), {"tracks": [str(t) for t in wrong[:SHOWN]]} if wrong else {}
    )


def _long_days(db: Session, user: User, state: TimeMachineState | None) -> Found:
    """Days with more than 24 hours of listening at the clock, where that is known, else of music."""
    sc = _everything(db, user)
    bounds = history.first_last(db, sc)
    if bounds is None:
        return Found()
    spent: dict[date, int] = defaultdict(int)
    for row in history.days(db, sc, *bounds):
        spent[row.day] += row.wall_ms if row.wall_events == row.events else row.listened_ms
    wrong = sorted((day for day, ms in spent.items() if ms > DAY_MS), reverse=True)
    return Found(len(spent), len(wrong), 0, {"days": [d.isoformat() for d in wrong[:SHOWN]]} if wrong else {})


def _everything(db: Session, user: User) -> history.HistoryScope:
    """Every play there is: what a person left out of their statistics is checked too."""
    return replace(history.statistics_scope(db, user, ensure=False), sources=history.SourceFilter(),
                   exclusions=ExclusionSet())  # fmt: skip


_IMPOSSIBLE = {
    "in the future": "le.started_at > now() + interval '1 day'",
    "ended before it began": "le.ended_at < le.started_at",
    "longer than the time it took": (
        "le.origin IS NULL AND le.wall_ms IS NOT NULL AND le.speed IS NOT NULL AND le.played_ms > 60000 "
        "AND le.played_ms > le.wall_ms * greatest(le.speed, 1) * 1.5 + 60000"),
    "counted although it went on elsewhere": "le.counted AND le.continued_by IS NOT NULL AND le.completed",
}  # fmt: skip


def _impossible(db: Session, user: User, state: TimeMachineState | None) -> Found:
    counts = ", ".join(f"count(*) FILTER (WHERE {sql}) AS c{n}" for n, sql in enumerate(_IMPOSSIBLE.values()))
    anything = " OR ".join(f"({sql})" for sql in _IMPOSSIBLE.values())
    row = db.execute(text(f"SELECT count(*) AS n, count(*) FILTER (WHERE {anything}) AS wrong, {counts} "  # noqa: S608
                          "FROM listening_events le WHERE le.user_id = :u"), {"u": user.id}).mappings().one()  # fmt: skip
    why = {name: row[f"c{n}"] for n, name in enumerate(_IMPOSSIBLE) if row[f"c{n}"]}
    return Found(row["n"], row["wrong"], 0, {"why": why} if why else {})


def _loose(db: Session, user: User, state: TimeMachineState | None) -> Found:
    """Parts of plays whose other part isn't there (any more): the play was never counted."""
    row = db.execute(text("""SELECT count(*) AS n, count(*) FILTER (WHERE NOT EXISTS (
    SELECT 1 FROM listening_events o WHERE o.user_id = le.user_id AND o.client_event_id = le.continued_by)) AS wrong
  FROM listening_events le WHERE le.user_id = :u AND le.continued_by IS NOT NULL"""), {"u": user.id}).one()  # fmt: skip
    return Found(row.n, row.wrong)


def _twice(db: Session, user: User, state: TimeMachineState | None) -> Found:
    """The same song at the same time from two sources: an import that came twice, or a service that also got Sonara's own
    plays. The exact second only: plays known to the day can't be told apart."""
    row = db.execute(text(f"""SELECT count(*) AS n, count(*) FILTER (WHERE same) AS wrong,
  array_agg(DISTINCT to_char(started_at, 'YYYY-MM')) FILTER (WHERE same) AS months FROM (
  SELECT started_at, source_key <> lag(source_key) OVER w
      AND started_at - lag(started_at) OVER w <= make_interval(secs => :within) AS same
  FROM (SELECT le.started_at, le.track_id, {keys.SOURCE_KEY_SQL} AS source_key FROM listening_events le
        WHERE le.user_id = :u AND le.track_id IS NOT NULL AND {counting.PLAY_SQL}
          AND le.time_precision IS DISTINCT FROM 'day') e
  WINDOW w AS (PARTITION BY track_id ORDER BY started_at, source_key)) p"""),  # noqa: S608
                     {"u": user.id, "within": SAME_PLAY_S}).one()  # fmt: skip
    return Found(
        row.n, row.wrong, 0, {"months": sorted(row.months, reverse=True)[:SHOWN]} if row.wrong else {}
    )


def _bursts(db: Session, user: User, state: TimeMachineState | None) -> Found:
    """Hours with more counted plays in Sonara than anybody can hear: a client that repeats itself, or somebody who makes
    plays up. They stay and they count; whoever looks at the numbers should know."""
    sc = _everything(db, user)
    bounds = history.first_last(db, sc)
    if bounds is None:
        return Found()
    rows = [g for g in history.hours(db, sc, *bounds, by=("day", "hour", "source_key"))
            if g.by[2] == keys.NATIVE and g.by[1] != counting.NO_HOUR]  # fmt: skip
    wrong = [g for g in reversed(rows) if g.plays > PLAYS_PER_HOUR]
    hours = [{"day": g.by[0].isoformat(), "hour": g.by[1], "plays": g.plays} for g in wrong[:SHOWN]]
    return Found(len(rows), len(wrong), 0, {"hours": hours} if hours else {})


def _clocks(db: Session, user: User, state: TimeMachineState | None) -> Found:
    """Plays that came from a player whose clock was wrong: their times were put right when they arrived."""
    row = db.execute(text("""SELECT count(*) AS n, count(*) FILTER (WHERE abs(skew) >= :limit) AS wrong,
  percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(skew)) AS median, max(abs(skew)) AS most FROM (
  SELECT (le.detail->>'skew_ms')::bigint AS skew FROM listening_events le
  WHERE le.user_id = :u AND jsonb_typeof(le.detail->'skew_ms') = 'number') e"""),
                     {"u": user.id, "limit": SKEW_MS}).one()  # fmt: skip
    known = {"median_ms": round(row.median), "most_ms": int(row.most)} if row.n else {}
    return Found(row.n, row.wrong, row.wrong, known)


CHECKS: dict[str, Check] = {c.key: c for c in (
    Check("sums", "Sums per month", "{looked_at} months were counted again and agree with the plays.",
          "{found} of {looked_at} months didn't agree with the plays and were counted again.",
          "Numbers are read from sums per day and month. Some months are counted again from the single plays each time.",
          _sums, "1 of {looked_at} months didn't agree with the plays and was counted again.",
          "1 month was counted again and agrees with the plays."),
    Check("statistics", "Play counts of songs", "The play counts of {looked_at} songs agree with the plays.",
          "The play counts of {found} of {looked_at} songs were wrong and were put right.",
          "Play counts and last plays in lists and smart playlists.", _statistics,
          "The play count of 1 of {looked_at} songs was wrong and was put right.",
          "The play count of 1 song agrees with the plays."),
    Check("long_days", "Days with more than 24 hours", "No day has more than 24 hours of listening.",
          "{found} days have more than 24 hours of listening.",
          "Several devices at once, or the same plays from two sources. Nothing is taken out: look at these days and "
          "delete or leave out what doesn't belong there.", _long_days, "1 day has more than 24 hours of listening."),
    Check("impossible", "Plays that can't be", "All plays are possible.", "{found} plays can't have happened as they were reported.",
          "Plays in the future, or longer than the time they took. They count as they are.", _impossible,
          "1 play can't have happened as it was reported."),
    Check("loose", "Plays without their other part", "Every play that went on elsewhere is complete.",
          "{found} parts of plays are missing the part that went on.",
          "A song that went on on another device counts once, with its last part. Without that part it doesn't count.",
          _loose, "1 part of a play is missing the part that went on."),
    Check("twice", "The same play from two sources", "No play came twice.", "{found} plays also came from another source.",
          "An import can bring plays Sonara knows already. Leave a source out in the settings of imported history, or "
          "undo the import.", _twice, "1 play also came from another source."),
    Check("bursts", "More plays than anybody can hear", "No hour has more than 60 plays.",
          "{found} hours have more than 60 plays.",
          "An app that repeats itself, or plays that were made up. They still count: nothing is dropped silently.",
          _bursts, "1 hour has more than 60 plays."),
    Check("clocks", "Players with a wrong clock", "No player's clock was off by more than 5 minutes.",
          "{found} plays came from a player whose clock was off by more than 5 minutes; their times were put right.",
          "The time of a play is the server's as far as the player's clock can be compared with it.", _clocks,
          "1 play came from a player whose clock was off by more than 5 minutes; its time was put right."),
)}  # fmt: skip


# --- keeping what they found ---------------------------------------------------------------------------------------------


def _keep(db: Session, user_id: uuid.UUID, key: str, found: Found) -> None:
    now = utcnow()
    values = {"looked_at": found.looked_at, "found": found.found, "repaired": found.repaired,
              "details": found.details, "checked_at": now}  # fmt: skip
    stmt = insert(InsightsCheck).values(id=uuid.uuid4(), user_id=user_id, check_key=key,
                                        found_at=now if found.found else None, **values)  # fmt: skip
    since = func.coalesce(InsightsCheck.found_at, now) if found.found else None
    db.execute(
        stmt.on_conflict_do_update(constraint="uq_insights_checks_key", set_={**values, "found_at": since})
    )


def refused(db: Session, user_id: uuid.UUID, month: date, reason: str) -> None:
    """A month wasn't summarized, because its sums didn't agree with its plays (``retention.py``): the page says so. They
    were counted again at once."""
    _keep(db, user_id, "sums", Found(1, 1, int(reason == "rollups"), {"months": [month.isoformat()[:7]], "kept": True}))  # fmt: skip


def _drill(key: str, details: dict[str, Any]) -> dict[str, Any] | None:
    """The filter of the dataset ``history`` that opens what was found."""
    if key in ("long_days", "bursts"):
        days = sorted({*details.get("days", ()), *(h["day"] for h in details.get("hours", ()))})
        return {"any": [{"field": "day", "op": "eq", "value": day} for day in days]} if days else None
    if key == "statistics" and details.get("tracks"):
        return {"any": [{"field": "track", "op": "eq", "value": t} for t in details["tracks"]]}
    return None


def results(db: Session, user: User) -> list[dict[str, Any]]:
    """Every check with what it last found (``checked_at`` None: it hasn't run yet)."""
    rows = {r.check_key: r for r in db.scalars(select(InsightsCheck).where(InsightsCheck.user_id == user.id))}
    out = []
    for check in CHECKS.values():
        row = rows.get(check.key)
        said = check.says(row.found, row.looked_at, row.repaired) if row is not None else None
        out.append({
            "key": check.key, "label": check.label, "means": check.means, "text": said,
            "state": "unchecked" if row is None else "good" if not row.found else
                     "repaired" if row.repaired >= row.found else "found",
            "looked_at": row.looked_at if row else None, "found": row.found if row else None,
            "repaired": row.repaired if row else None, "details": dict(row.details) if row else {},
            "drill": _drill(check.key, row.details) if row else None,
            "checked_at": row.checked_at if row else None, "found_at": row.found_at if row else None,
        })  # fmt: skip
    return out


# --- the jobs --------------------------------------------------------------------------------------------------------------


def validate(db: Session, user: User, *, origin: str = "user") -> tuple[Any, bool]:
    """Check this person's numbers now, or the job that is doing it."""
    return jobs.create_or_get(db, "validate", user_id=user.id, job_key=f"validate:{user.id}", origin=origin,
                              actor_id=user.id if origin == "user" else None)  # fmt: skip


def recount(db: Session, user: User) -> tuple[Any, bool]:
    """Judge this person's plays again by today's rules and count everything anew, or the job that is doing it."""
    return jobs.create_or_get(db, "recount", user_id=user.id, job_key=f"recount:{user.id}", origin="user", actor_id=user.id)  # fmt: skip


@jobs.handler("validate")
def _validate(ctx: jobs.JobContext) -> dict[str, Any]:
    found = int(ctx.progress.get("found") or 0)
    done = list(ctx.progress.get("done") or ())
    for n, check in enumerate(CHECKS.values()):
        if check.key in done:
            continue
        user = ctx.user
        state = ctx.db.get(TimeMachineState, user.id, populate_existing=True)
        outcome = check.run(ctx.db, user, state)
        _keep(ctx.db, user.id, check.key, outcome)
        found += int(outcome.found > 0)
        done.append(check.key)
        ctx.checkpoint(done=list(done), found=found, percent=round(100 * (n + 1) / len(CHECKS)))
    return {"checks": len(done), "found": found}


@jobs.handler("recount")
def _recount(ctx: jobs.JobContext) -> dict[str, Any]:
    """Outcomes first (``playback.recount``, safe to run again), then every month that still has single plays."""
    from sonara.services import playback

    user_id = ctx.user.id

    def progress(so_far: Any) -> bool:
        ctx.checkpoint(events=so_far.events, changed=so_far.changed)
        return True

    ctx.step("plays")
    outcome = playback.recount(ctx.db, [user_id], on_batch=progress)
    ctx.step("sums")
    aggregates.request_full_rebuild(ctx.db, user_id, actor_id=user_id)
    return {"events": outcome.events, "changed": outcome.changed}


@tick.step("validate", every=timedelta(hours=1), order=700)
def _due(db: Session, now: datetime) -> int:
    """Everybody with a history is checked once a week, a few at a time."""
    last = (
        select(func.max(InsightsCheck.checked_at)).where(InsightsCheck.user_id == TimeMachineState.user_id)
        .correlate(TimeMachineState).scalar_subquery()
    )  # fmt: skip
    due = select(User).join(TimeMachineState, TimeMachineState.user_id == User.id).where(
        User.is_active.is_(True), TimeMachineState.complete_through.is_not(None),
        or_(last.is_(None), last < now - EVERY)).order_by(last.asc().nulls_first(), User.id).limit(PER_TICK)  # fmt: skip
    from sonara.services.insights import preferences

    started = 0
    for user in db.scalars(due).all():
        if preferences.get(db, user).enabled:
            started += int(validate(db, user, origin="schedule")[1])
    return started


# --- what is known -------------------------------------------------------------------------------------------------------------

# What a play can say about itself: the label, and the dimension of ``history.hours`` that is empty when it doesn't
FIELDS: dict[str, tuple[str, str | None]] = {
    "time": ("Time of day", "hour"),
    "duration": ("How long it was heard", None),  # counted with every play: ``unknown_duration``
    "matched": ("Song in your library", None),  # ``unmatched``
    "device": ("Device or app", "client_key"),
    "list": ("Album, playlist or artist it was played from", "context_type"),
    "source": ("What started it", "source_kind"),
    "quality": ("Sound quality", "quality"),
    "network": ("At home or away", "network"),
}


def coverage(db: Session, user: User, *, months: int = 24) -> dict[str, Any]:
    """Of how many plays each thing is known: in all, and per month for the last ``months`` with plays. ``since``: the
    first month in which any play said it. Imported history counts as far as the person lets Statistics use it."""
    with scope.as_person(db, user):
        sc = scope.listening_scope(db, user)
        bounds = history.first_last(db, sc)
        if bounds is None:
            return {"total": 0, "fields": [{"key": key, "label": label, "known": 0, "total": 0, "since": None, "months": []}
                                           for key, (label, _) in FIELDS.items()]}  # fmt: skip
        first, last = bounds
        groups = {dimension: history.hours(db, sc, first, last, by=("month", dimension))
                  for _, dimension in FIELDS.values() if dimension is not None}  # fmt: skip
    total: dict[date, int] = defaultdict(int)
    known: dict[str, dict[date, int]] = {key: defaultdict(int) for key in FIELDS}
    for group in groups["hour"]:
        month = group.by[0]
        total[month] += group.events
        known["duration"][month] += group.events - group.unknown_duration
        known["matched"][month] += group.events - group.unmatched
    for key, (_, dimension) in FIELDS.items():
        if dimension is None:
            continue
        for group in groups[dimension]:
            if group.by[1] not in ("", counting.NO_HOUR):
                known[key][group.by[0]] += group.events
    recent = sorted(total)[-months:]
    return {"total": sum(total.values()), "fields": [
        {"key": key, "label": label, "known": sum(known[key].values()), "total": sum(total.values()),
         "since": min((m for m, n in known[key].items() if n), default=None),
         "months": [{"month": m, "known": known[key][m], "total": total[m]} for m in recent]}
        for key, (label, _) in FIELDS.items()]}  # fmt: skip
