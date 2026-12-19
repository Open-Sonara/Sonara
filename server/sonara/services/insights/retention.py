"""How long detailed data is kept (decisions §17; ``insights.retention``): what goes when, what that means, and the daily
job that does it (``cleanup``). Nothing goes by default except what was only ever kept for a while.

What each limit is about, and who carries it out:

======================  ==============================================================  ==========================
``play_details``        pauses, seeks, clock corrections and devices of plays           here
``raw_plays``           single plays, whose months are summarized first                 here (``timemachine/sealing.py``)
``sessions``            the sessions of summarized plays                                here
``transfers``           whose traffic it was; the server's totals per day stay          here (``storage/metering.py``)
``report_runs``         finished reports, the newest of each and kept ones stay         ``report_runs.py``, hourly
``exports``             files people made                                                ``exports.py``, hourly
``offers``              recommendations shown                                           ``discovery/retention.py``
``metrics``             the server's measurements                                       ``tasks_metrics.py``, daily
``acquisition``         steps of downloads                                              ``tasks_metrics.py``, daily
======================  ==============================================================  ==========================

The job works in small transactions, one person and one month or a few thousand plays at a time, so nobody's playback
waits for it, and goes on where it was stopped. A month whose sums don't agree with its plays isn't summarized: the sums
are put right, "Data quality" says so, and the next day looks again. It also runs while Insights is off: these are
promises about what is deleted.

:func:`preview` counts what a limit would take, for the whole server, before it is saved; :func:`mine` says what is kept
of one person's history.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.base import Base
from sonara.models import TimeMachineState, User
from sonara.services.insights import config, jobs, tick
from sonara.services.settings import InsightsRetention
from sonara.services.timemachine import aggregates, history, sealing
from sonara.services.timemachine.counting import LOCAL_DAY_SQL

__all__ = ["JOB_KEY", "PERMISSION", "RULES", "Found", "Rule", "mine", "preview", "start"]

JOB_KEY = "cleanup"
PERMISSION = "system.manage"
PLAYS_AT_ONCE = 5_000
MONTHS_PER_PERSON = 24  # in one run: a long history is summarized over several days
CLEARED = ("pauses", "seeks", "skew_ms")  # of a play's ``detail``; the rest says which parts belong together


@dataclass(frozen=True)
class Rule:
    """``after``: what no longer works for that time. ``one``/``many`` name what is counted, ``goes`` what happens to it."""

    key: str
    label: str
    one: str
    many: str
    goes: str
    after: tuple[str, ...] = ()
    stays: str = ""


RULES: dict[str, Rule] = {rule.key: rule for rule in (
    Rule("raw_plays", "Single plays", "play", "plays", "would be summarized",
         ("the list of single plays", "which songs a listening session had, and in which order",
          "which song was played at what hour, on which device or from which list",
          "how often one playlist or Blend was played",
          "counting again with other rules for what a play is",
          "deleting plays by device, app or session",
          "what became of one recommendation (the sums per day stay)",
          "undoing the import they came with, and taking them along to another Sonara server"),
         "Plays, listening time, skips and first plays per day, song, artist and album stay, and so do the hours, devices "
         "and lists per day. Every number stays what it is."),
    Rule("play_details", "Details of plays", "play", "plays", "would lose its details",
         ("pauses, jumps and clock corrections of a play", "on which device it was played (the app is kept)",
          "telling the sessions of two devices with the same app apart"),
         "The plays and all numbers stay."),
    Rule("sessions", "Listening sessions", "session of summarized plays", "sessions of summarized plays", "would go",
         ("how often and how long you listened in one go",), "Sessions of single plays are worked out from them."),
    Rule("transfers", "Traffic per person", "row of traffic", "rows of traffic", "would lose whose it was",
         ("traffic per person and device",), "The server's totals per day stay."),
    Rule("report_runs", "Finished reports", "finished report", "finished reports", "would go", (),
         "The newest of each report and those you kept stay."),
    Rule("exports", "Exported files", "file", "files", "would go", (), "They can be made again."),
    Rule("offers", "Recommendations shown", "recommendation shown", "recommendations shown", "would go", (),
         "Sums per day stay."),
    Rule("metrics", "Server measurements", "measurement", "measurements", "would go"),
    Rule("acquisition", "Steps of downloads", "step of a download", "steps of downloads", "would go"),
)}  # fmt: skip


# --- what a limit takes ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Found:
    """``before``: what is older goes (None: there is no limit, nothing goes). ``count`` None: not counted here."""

    rule: Rule
    days: int | None
    before: date | None
    count: int | None
    people: int | None
    text: str


def border(key: str, days: int, today: date) -> date:
    """The first day that is kept. Single plays and their sessions go by whole months."""
    return sealing.border(today, days) if key in ("raw_plays", "sessions") else today - timedelta(days=days)


def preview(db: Session, limits: InsightsRetention, *, today: date | None = None) -> list[Found]:
    """What the next run would take with these limits, of everybody together. Reads only."""
    today = today or utcnow().date()
    out = []
    for key, rule in RULES.items():
        days = getattr(limits, key)
        before = border(key, days, today) if days is not None else None
        if before is None:
            out.append(Found(rule, None, None, 0, 0, "Kept for good."))
            continue
        count, people = _COUNTS[key](db, before)
        out.append(Found(rule, days, before, count, people, _sentence(rule, key, count, people, before)))
    return out


def _sentence(rule: Rule, key: str, count: int | None, people: int | None, before: date) -> str:
    when = f"{before:%B %Y}" if key in ("raw_plays", "sessions") else f"{before.day} {before:%B %Y}"
    if count is None:
        return f"Everything from before {when} goes."
    if count == 0:
        return f"Nothing is from before {when}."
    what = f"{count:,} {rule.one if count == 1 else rule.many} from before {when}"
    if people and people > 1:
        what += f", of {people:,} people,"
    goes = rule.goes if count == 1 else rule.goes.replace("lose its", "lose their").replace("whose it was", "whose they were")  # fmt: skip
    after = f" These things no longer work for that time: {', '.join(rule.after)}." if rule.after else ""
    return f"{what} {goes}.{after}{' ' + rule.stays if rule.stays else ''}"


Count = Callable[[Session, date], tuple[int | None, int | None]]
_WITH_DETAILS = ("(le.device_id IS NOT NULL OR le.device_label IS NOT NULL OR le.detail ?| "
                 f"array[{', '.join(repr(n) for n in CLEARED)}])")  # fmt: skip


def _edge(day: date) -> datetime:
    """No play of a day before ``day``, in whatever time zone, started later than this."""
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC)


def _plays(condition: str) -> Count:
    day = LOCAL_DAY_SQL.replace(":tz", "coalesce(s.tz, 'UTC')")

    def count(db: Session, before: date) -> tuple[int, int]:
        row = db.execute(text(f"""SELECT count(*), count(DISTINCT le.user_id) FROM listening_events le
  LEFT JOIN timemachine_state s ON s.user_id = le.user_id
  WHERE le.started_at < :edge AND {day} < :before AND {condition}"""), {"edge": _edge(before), "before": before}).one()  # fmt: skip  # noqa: S608
        return int(row[0]), int(row[1])

    return count


def _rows(table: str, when: str, where: str = "TRUE", person: str | None = None) -> Count:
    """Counts the rows of a table, when this server has it (another part of Insights may bring it)."""

    def count(db: Session, before: date) -> tuple[int | None, int | None]:
        if table not in Base.metadata.tables:
            return None, None
        people = f"count(DISTINCT {person})" if person else "NULL::bigint"
        row = db.execute(text(f"SELECT count(*), {people} FROM {table} WHERE {when} < :before AND {where}"),  # noqa: S608
                         {"before": before}).one()  # fmt: skip
        return int(row[0]), None if row[1] is None else int(row[1])

    return count


_COUNTS: Mapping[str, Count] = {
    "raw_plays": _plays("TRUE"),
    "play_details": _plays(_WITH_DETAILS),
    "sessions": _rows("listening_sessions", "day", "sealed", "user_id"),
    "transfers": _rows("transfer_usage_records", "day", "(user_id IS NOT NULL OR device_id IS NOT NULL)", "user_id"),
    "report_runs": _rows("insights_report_runs", "created_at",
                         "NOT keep AND status NOT IN ('queued', 'running') AND (report_id IS NULL OR id NOT IN ("
                         "SELECT DISTINCT ON (report_id) id FROM insights_report_runs WHERE status = 'ready' AND "
                         "report_id IS NOT NULL ORDER BY report_id, created_at DESC, id DESC))", "user_id"),
    "exports": _rows("insights_exports", "created_at", "status = 'ready'", "user_id"),
    "offers": _rows("recommendation_offers", "last_at", "TRUE", "user_id"),
    "metrics": _rows("server_metric_days", "day"),
    "acquisition": _rows("acquisition_log", "at"),
}  # fmt: skip


def mine(db: Session, user: User) -> dict[str, Any]:
    """What is kept of one person's history: from when on single plays, and since when their details."""
    state = db.get(TimeMachineState, user.id)
    sealed = state.sealed_before if state is not None else None
    days = config.settings(db).retention.play_details
    return {"summarized_before": sealed,
            "details_before": border("play_details", days, utcnow().date()) if days is not None else None}  # fmt: skip


# --- doing it --------------------------------------------------------------------------------------------------------------

HERE = ("play_details", "raw_plays", "sessions", "transfers")


def start(db: Session, *, origin: str = "schedule", actor_id: uuid.UUID | None = None) -> tuple[Any, bool]:
    """The job that does it, or the one that is doing it."""
    return jobs.create_or_get(
        db, "cleanup", permission=PERMISSION, job_key=JOB_KEY, origin=origin, actor_id=actor_id
    )


@tick.step("retention", every=timedelta(days=1), order=800, always=True)
def _daily(db: Session, now: datetime) -> int:
    limits = config.settings(db).retention
    if all(getattr(limits, key) is None for key in HERE):
        return 0
    return int(start(db)[1])


@dataclass
class _Done:
    counts: dict[str, int] = field(default_factory=dict)

    def add(self, key: str, count: int) -> None:
        self.counts[key] = self.counts.get(key, 0) + count


@jobs.handler("cleanup", while_off=True)
def _cleanup(ctx: jobs.JobContext) -> dict[str, Any]:
    """Each limit for each person, in the order that has the least to do: details first, so that what is summarized
    doesn't keep them either."""
    db, today = ctx.db, utcnow().date()
    limits = config.settings(db).retention
    done = _Done({k: int(v) for k, v in (ctx.progress.get("counts") or {}).items()})
    finished = list(ctx.progress.get("done") or ())
    for key in HERE:
        days = getattr(limits, key)
        if key in finished or days is None:
            continue
        ctx.step(key)
        before = border(key, days, today)
        if key == "transfers":
            from sonara.services.storage import metering

            done.add(key, metering.forget_before(db, before))
        else:
            _everybody(ctx, key, before, done)
        finished.append(key)
        ctx.checkpoint(done=list(finished), after=None, counts=dict(done.counts))
    return {f"{key}_count": count for key, count in done.counts.items()}


def _everybody(ctx: jobs.JobContext, key: str, before: date, done: _Done) -> None:
    db = ctx.db
    work = {"play_details": _clear_details, "raw_plays": _summarize, "sessions": _drop_sessions}[key]
    after = ctx.progress.get("after")
    while True:
        stmt = select(User.id).order_by(User.id).limit(200)
        if after:
            stmt = stmt.where(User.id > uuid.UUID(str(after)))
        ids = list(db.scalars(stmt))
        if not ids:
            return
        for user_id in ids:
            user = db.get(User, user_id)
            if user is not None:
                work(ctx, user, before, done)
            after = user_id
            ctx.checkpoint(after=user_id, counts=dict(done.counts))


def _zone(db: Session, user_id: uuid.UUID) -> str:
    tz = db.scalar(select(TimeMachineState.tz).where(TimeMachineState.user_id == user_id))
    return tz or "UTC"


def _clear_details(ctx: jobs.JobContext, user: User, before: date, done: _Done) -> None:
    """Which device it was and how the play went, of plays before a day. The app stays (``client``), and so do the
    parts that belong together."""
    from sonara.services import play_reports

    db, user_id = ctx.db, user.id
    ZoneInfo(tz := _zone(db, user_id))
    last: tuple[datetime, uuid.UUID] = (datetime(1, 1, 1, tzinfo=UTC), uuid.UUID(int=0))
    while True:
        play_reports.lock_person(db, user_id)
        rows = db.execute(
            text(f"""WITH named AS (SELECT le.id, le.started_at FROM listening_events le
    WHERE le.user_id = :u AND le.started_at < :edge AND (le.started_at, le.id) > (:at, :id)
      AND {LOCAL_DAY_SQL} < :before AND {_WITH_DETAILS} ORDER BY le.started_at, le.id LIMIT :n)
  UPDATE listening_events le SET device_id = NULL, device_label = NULL,
    detail = nullif(le.detail - CAST(:cleared AS text[]), '{{}}'::jsonb)
  FROM named WHERE le.id = named.id RETURNING named.started_at, named.id"""),  # noqa: S608 - fixed expressions
            {"u": user_id, "tz": tz, "edge": _edge(before), "before": before, "at": last[0], "id": last[1],
             "cleared": list(CLEARED), "n": PLAYS_AT_ONCE},
        ).all()  # fmt: skip
        if not rows:
            break
        last = max((at, event_id) for at, event_id in rows)
        aggregates.invalidate_at(db, user_id, [at for at, _ in rows])
        done.add("play_details", len(rows))
        db.expire_all()
        ctx.checkpoint(counts=dict(done.counts))
    if sealing.clients_cleared(db, user_id, before):
        db.flush()


def _summarize(ctx: jobs.JobContext, user: User, before: date, done: _Done) -> None:
    """Month after month, each in a transaction of its own (``sealing.seal``). What became of a recommendation is read from the
    plays that followed it, so those of the month are added up first (``insights.retention.offers`` may keep them longer)."""
    from sonara.services.insights import integrity
    from sonara.services.insights.discovery import retention as offers

    db = ctx.db
    for _ in range(MONTHS_PER_PERSON):
        month = sealing.first_open_month(db, user.id, before)
        if month is None:
            break
        while offers.sum_up(db, user, _edge(history.month_end(month))):
            ctx.checkpoint(counts=dict(done.counts))
        result = sealing.seal(db, user, month)
        if result.status == "waiting":
            aggregates.queue_once(db, user.id)  # counted first; tomorrow's run goes on
            break
        if result.status == "refused":
            integrity.refused(db, user.id, month, result.reason or "")
            break
        done.add("raw_plays", result.plays)
        ctx.checkpoint(counts=dict(done.counts))


def _drop_sessions(ctx: jobs.JobContext, user: User, before: date, done: _Done) -> None:
    done.add("sessions", sealing.sessions_cleared(ctx.db, user.id, before))
