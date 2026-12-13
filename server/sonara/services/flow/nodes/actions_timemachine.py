"""Sonara Time Machine conditions and actions (Phase 41, decisions §12): check what a person's listening history holds
(a period with data, a recording's or an artist's plays, an era or life chapter on a date, coverage) and act on it (historical
soundtracks, On This Day collections, forgotten favorites, random historical mixes, playlists from a soundtrack, saved
Rewinds, memory reminders, wishlist entries, a search for a missing recording, comparisons, a Time Machine
notification).

Rules on top of the developer guide (``sonara/services/flow/__init__.py``):

* **Personal workflows only** (``scopes``): listening history is private, and Flow's managers can open every
  workflow's runs. Outputs carry ids, day dates, codes and counts, never titles, names or notes.
* **The owner's permission** ``library.stream`` (and ``playlists.create`` to save a soundtrack as a playlist) and
  Time Machine on for the server and for them (``timemachine_disabled`` otherwise; "Person allows Time Machine
  notifications" answers false instead).
* **Dates are the owner's local dates** (``EvalContext.timezone``): "today" in a period, a reminder, a notification's
  "once per day" are theirs, while schedules stay in UTC. Period fields also take ``last-week``, ``last-month`` and
  ``last-year`` (:func:`relative`), computed from that local date when the step runs.
* **Every call goes through the Time Machine service its API route uses** (``services/timemachine``); a feature
  that isn't available on this server fails with ``unavailable``.
* **Jobs**: actions that start a Time Machine job return its id at once, or wait for it ("Wait until it finishes",
  without holding a worker). Saving a soundtrack as a playlist always waits for the soundtrack. A job started here
  keeps the step's origin, so its events obey Flow's recursion limits.
* **Nothing is downloaded**: "Look for a missing recording" asks the wishlist to search the sources (the wishlist's
  "Find a source"); acquiring stays a separate, approved step.
* **Notifications** go through "Send Time Machine notification" (category ``timemachine``): opt-in, the person's quiet
  hours, once per period and key, at most 10 a day from workflows.
* **Test runs simulate** every action; conditions run (they change nothing).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from sonara.models import (
    Artist,
    TimeMachineChapter,
    TimeMachineEra,
    TimeMachineForgotten,
    TimeMachineJob,
    TimeMachineMemory,
    TimeMachineMixSnapshot,
    TimeMachineRef,
    Track,
    User,
    WishlistItem,
)
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import (
    Field,
    NodeResult,
    NodeType,
    Option,
    Port,
    Produced,
    StepError,
    Wait,
    node,
)
from sonara.services.flow.nodes._common import person, quote, service_errors
from sonara.services.timemachine import registry

if TYPE_CHECKING:
    from sonara.services.flow.nodes.base import Category, DryRun, Scope
    from sonara.services.flow.runtime import RunContext
    from sonara.services.timemachine.history import HistoryScope
    from sonara.services.timemachine.periods import Period

GROUP = "Time Machine"
PERMISSION = "library.stream"
SAVE_PERMISSION = "playlists.create"  # saving a soundtrack creates a playlist
SCOPES: tuple[Scope, ...] = ("personal",)
MAX_WAIT_S = 86_400
CHECK_EVERY_S = 60
JOB_DONE = frozenset({"completed"})
JOB_FAILED = frozenset({"failed", "cancelled"})
# coverage states from least to most (``excluded``: the person left the whole period out)
COVERAGE_RANK = {"excluded": -1, "none": 0, "aggregate_only": 1, "partial": 2, "sufficient": 3}
MAX_TRACKS = 2000
MAX_LISTED = 50
# the strategies a workflow may pick (On This Day has its own action; custom mixes need more settings)
STRATEGY_LABELS = {
    "most_played": "Most played",
    "most_listened": "Most listening time",
    "historical_favorites": "Favorites of the time",
    "first_discoveries": "First discoveries",
    "forgotten_favorites": "Forgotten favorites",
    "representative": "Representative",
    "chronological": "Chronological replay",
    "deep_cuts": "Deep cuts",
    "artist_journey": "Artist journey",
}
MIX_STRATEGIES = tuple(s for s in registry.STRATEGIES if s in STRATEGY_LABELS)
RANDOM_STRATEGIES = tuple(s for s in MIX_STRATEGIES if s != "artist_journey")  # a random month has no artist

PERIOD = Field("period", "Period", "text", required=True, default="ago:10y",
               help="A period: year:2015, month:2015-06, season:2015-summer, day:2015-06-12, decade:2010, "
                    "range:2015-01-01..2015-03-31, ago:10y (this time 10 years ago), first-year, era:<id>, "
                    "chapter:<id>, or last-week, last-month or last-year (in your time zone).")  # fmt: skip
RECORDING = Field("recording", "Recording", "text", required=True, default="{{trigger.recording_key}}",
                  help="A recording key from Time Machine (t:…, x:… or s:…) or a track's id.")  # fmt: skip
DAY = Field("date", "Date", "text", placeholder="{{trigger.date}}",
            help="A date (YYYY-MM-DD). Leave empty for today in your time zone.")  # fmt: skip
WAIT = Field("wait", "Wait until it finishes", "boolean", default=False, expressions=False,
             help="Off: continue at once (with the job's id when it runs as a job). On: this step waits for the "
                  "job (without holding a worker) and continues with its result.")  # fmt: skip
WAIT_FOR = Field("wait_timeout", "Give up waiting after", "duration", default=3600, min=60, max=MAX_WAIT_S,
                 expressions=False)  # fmt: skip
MAX_TRACKS_FIELD = Field("max_tracks", "Tracks", "number", default=50, min=1, max=MAX_TRACKS)
SAVE = Field("save", "Save as a playlist", "boolean", default=False, expressions=False,
             help="Saves the soundtrack as a new playlist (waits for it when it runs as a job).")  # fmt: skip
PLAYLIST_NAME = Field("name", "Playlist name", "template", show_if={"field": "save", "equals": True},
                      help="Leave empty for the soundtrack's own name.")  # fmt: skip
CONDITION_PORTS = (Port("true", "True"), Port("false", "False"))
MIX_PRODUCES = (Produced("job_id", "text", "Time Machine job (when it ran as a job)"),
                Produced("status", "text", "Status"), Produced("mix_id", "text", "Soundtrack"),
                Produced("snapshot_id", "text", "Generated list"), Produced("counts", "object", "Counts"),
                Produced("playlist_id", "text", "Saved playlist"))  # fmt: skip
MIX_EMITS = (
    "timemachine.historical_mix_generated",
    "timemachine.historical_recording_missing",
    "playlist.created",
)


# --- helpers ------------------------------------------------------------------------------------------------------


def _owner(ctx: RunContext) -> User:
    """The workflow's owner, with ``library.stream`` and Time Machine on (server and person)."""
    from sonara.services.timemachine import config as tm_config
    from sonara.services.timemachine import preferences

    user = person(ctx, {}, permission=PERMISSION)
    if not tm_config.enabled(ctx.db) or not preferences.enabled_for(ctx.db, user):
        raise StepError("timemachine_disabled", "Time Machine is turned off for this person.", retry=False)
    return user


def _today(ctx: RunContext) -> date:
    return ctx.eval_ctx.local_now().date()


@contextmanager
def _reading() -> Iterator[None]:
    """Time Machine's imported-history scope, service errors as step errors, and features that aren't available on
    this server as ``unavailable``."""
    from sonara.services import imported_history

    with imported_history.using("timemachine"), service_errors():
        try:
            yield
        except NotImplementedError as exc:
            raise StepError("unavailable", "This Time Machine feature isn't available on this server.",
                            retry=False) from exc  # fmt: skip


def _scope(ctx: RunContext, user: User) -> HistoryScope:
    """The owner's history as of their local today (reads only: no state row is created)."""
    from sonara.services.timemachine import history

    return history.with_today(history.scope(ctx.db, user, ensure=False, now=ctx.now), _today(ctx))


def _spec(value: Any, what: str = "a period") -> str:
    spec = expr.to_text(value).strip()
    if not spec:
        raise StepError("config_invalid", f"Give {what}, like year:2015 or ago:10y.", retry=False)
    return spec


def relative(spec: str, today: date) -> str:
    """``last-week``, ``last-month`` and ``last-year`` (the calendar week, month or year before ``today``, the owner's
    local date) as the period spec they name; any other spec unchanged. Schedules run in UTC, so a template can't
    compute "last month" itself without getting the owner's month wrong near midnight."""
    name = spec.strip().lower()
    if name == "last-week":
        year, week, _ = (today - timedelta(days=7)).isocalendar()
        return f"week:{year}-W{week:02d}"
    if name == "last-month":
        last = today.replace(day=1) - timedelta(days=1)
        return f"month:{last.year}-{last.month:02d}"
    if name == "last-year":
        return f"year:{today.year - 1}"
    return spec.strip()


def _period(ctx: RunContext, sc: HistoryScope, value: Any) -> Period:
    from sonara.services.timemachine import periods

    return periods.resolve(ctx.db, sc, relative(_spec(value), _today(ctx)))


def _specs(ctx: RunContext, value: Any) -> list[str]:
    from sonara.services.timemachine import periods

    if isinstance(value, list | tuple):
        raw: Any = [expr.to_text(v) for v in value]
    else:
        raw = expr.to_text(value)
    try:
        specs = periods.split(raw)
    except Exception as exc:  # ValidationFailed: no period, or too many
        raise StepError(
            "config_invalid", "Give one or more periods separated by commas.", retry=False
        ) from exc
    today = _today(ctx)
    return [relative(spec, today) for spec in specs]


def _check_spec(config: dict[str, Any], key: str) -> list[tuple[str | None, str]]:
    """A period written out (not a template) must be valid when the workflow is saved."""
    from sonara.services.timemachine import periods

    value = config.get(key)
    if not isinstance(value, str) or not value.strip() or "{{" in value:
        return []
    problems: list[tuple[str | None, str]] = []
    for spec in value.split(","):
        if not spec.strip():
            continue
        try:
            periods.check_syntax(relative(spec, date(2000, 1, 1)))
        except ValueError as exc:
            problems.append((key, f"{spec.strip()}: {exc}"))
    return problems


def _key(value: Any) -> str:
    """A recording key (``t:``/``x:``/``s:``) from a key, a track id or an entity (``{id}``, ``{recording_key}``)."""
    from sonara.services.timemachine import keys

    if isinstance(value, dict):
        value = value.get("recording_key") or value.get("key") or value.get("id")
    text = expr.to_text(value).strip()
    track_id = as_uuid(text)
    if track_id is not None:
        return f"t:{track_id}"
    try:
        keys.parse(text)
    except ValueError:
        raise StepError("config_invalid", "Give a recording key (t:…, x:… or s:…) or a track's id.",
                        retry=False) from None  # fmt: skip
    return text


def _day(ctx: RunContext, value: Any) -> date:
    text = expr.to_text(value).strip()
    if not text:
        return _today(ctx)
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        raise StepError("config_invalid", f"“{text[:40]}” isn't a date (YYYY-MM-DD).", retry=False) from None


def _int(value: Any, default: int, low: int, high: int) -> int:
    number = expr.to_number(value)
    return max(low, min(high, int(number))) if number is not None else default


def _seconds(value: Any, default: int) -> int:
    from sonara.services.flow import conditions

    parsed = conditions.parse_duration(value)
    return int(parsed) if parsed else default


def _numbers(values: dict[str, Any] | None) -> dict[str, Any]:
    return {
        str(k): v for k, v in (values or {}).items() if isinstance(v, int | float) and not isinstance(v, bool)
    }


def _job(ctx: RunContext, user: User, value: Any) -> TimeMachineJob:
    job = ctx.db.get(TimeMachineJob, as_uuid(value))
    if job is None or job.user_id != user.id:
        raise StepError("not_found", "The Time Machine job is gone.", retry=False)
    return job


def _snapshot(ctx: RunContext, user: User, value: Any) -> TimeMachineMixSnapshot:
    snapshot_id = as_uuid(value)
    if snapshot_id is None:
        raise StepError("config_invalid", "Give a generated soundtrack's id (snapshot_id).", retry=False)
    found = ctx.db.get(TimeMachineMixSnapshot, snapshot_id)
    if found is None or found.user_id != user.id:
        raise StepError("not_found", "That soundtrack doesn't exist any more.", retry=False)
    return found


# --- bases --------------------------------------------------------------------------------------------------------


class _Condition(NodeType):
    """A Time Machine check: continues on "true" or "false" and changes nothing."""

    category: Category = "condition"
    group = GROUP
    permission = PERMISSION
    scopes = SCOPES
    idempotent = True
    dry_run: DryRun = "safe"
    icon = "history"
    outputs = CONDITION_PORTS
    produces: tuple[Produced, ...] = (Produced("result", "boolean", "Result"),)

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        raise NotImplementedError

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        user = _owner(ctx)
        with _reading():
            result, details = self.evaluate(ctx, user, config)
        return NodeResult(port="true" if result else "false", output={"result": result, **details})


class _Action(NodeType):
    category: Category = "action"
    group = GROUP
    permission = PERMISSION
    scopes = SCOPES
    idempotent = False
    dry_run: DryRun = "simulated"
    icon = "history"


class _JobAction(_Action):
    """An action that may start a Time Machine job: continues at once, or waits for it."""

    lease_s = 900

    def wait_for(self, ctx: RunContext, config: dict[str, Any], job: TimeMachineJob,
                 **extra: Any) -> NodeResult:  # fmt: skip
        timeout = _seconds(config.get("wait_timeout"), 3600)
        deadline = ctx.now + timedelta(seconds=max(60, min(timeout, MAX_WAIT_S)))
        return self._check(
            ctx, config, {"job_id": str(job.id), "extra": extra, "deadline": deadline.isoformat()}
        )

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return self._check(ctx, config, data)

    def _check(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        user = _owner(ctx)
        job = _job(ctx, user, data.get("job_id"))
        if job.status in JOB_DONE:
            with _reading():
                return self.job_done(ctx, config, user, job, dict(data.get("extra") or {}))
        if job.status in JOB_FAILED:
            raise StepError("job_failed", f"The Time Machine job ended {job.status}"
                            + (f": {job.error}" if job.error else "."), retry=False)  # fmt: skip
        deadline = expr.parse_date(data.get("deadline")) or ctx.now
        if ctx.now >= deadline:
            raise StepError("timeout", f"The Time Machine job was still {job.status} when the wait ended.",
                            retry=False)  # fmt: skip
        return NodeResult(wait=Wait(min(ctx.now + timedelta(seconds=CHECK_EVERY_S), deadline), data))

    def job_done(self, ctx: RunContext, config: dict[str, Any], user: User, job: TimeMachineJob,
                 extra: dict[str, Any]) -> NodeResult:  # fmt: skip
        return NodeResult(output={"job_id": str(job.id), "status": job.status, "result": _numbers(job.result),
                                  **extra})  # fmt: skip


# --- conditions ---------------------------------------------------------------------------------------------------


@node
class HasData(_Condition):
    type = "condition.timemachine.has_data"
    label = "Has listening history for a period"
    description = "True when your listening history covers the period at least as well as you choose (Time " \
                  "Machine's coverage: plays on most days, some days, or only imported totals)."  # fmt: skip
    fields = (PERIOD, Field("at_least", "At least", "select", default="partial", expressions=False, options=(
        Option("sufficient", "Plays on most days (sufficient)"), Option("partial", "Plays on some days (partial)"),
        Option("aggregate_only", "Imported totals only")),
    ))  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("state", "text", "Coverage"),
                Produced("plays", "number", "Plays"), Produced("start_day", "date", "First day"),
                Produced("end_day", "date", "Last day"))  # fmt: skip

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_spec(config, "period")

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.timemachine import coverage

        sc = _scope(ctx, user)
        period = _period(ctx, sc, config.get("period"))
        found = coverage.for_period(ctx.db, sc, period)
        state = str(found.get("state"))
        wanted = COVERAGE_RANK.get(str(config.get("at_least") or "partial"), 2)
        return COVERAGE_RANK.get(state, 0) >= wanted, {
            "state": state, "plays": int((found.get("counts") or {}).get("plays") or 0),
            "start_day": period.start_day.isoformat(), "end_day": period.end_day.isoformat()}  # fmt: skip


def _totals(ctx: RunContext, user: User, key: str, period: Any) -> tuple[int, Any]:
    """Counted plays of a recording (all time, or in ``period``) and its row (None without plays)."""
    from sonara.services.timemachine import history

    sc = _scope(ctx, user)
    if expr.to_text(period).strip():
        resolved = _period(ctx, sc, period)
        rows = history.recordings(ctx.db, sc, resolved.start_day, resolved.end_day, keys=[key])
        row = rows[0] if rows else None
    else:
        row = history.recording_totals(ctx.db, sc, [key]).get(key)
    return (int(row.plays) if row is not None else 0), row


@node
class PlayThreshold(_Condition):
    type = "condition.timemachine.play_threshold"
    label = "Recording played more than"
    description = "True when the recording has more counted plays in your listening history than the threshold " \
                  "(all time, or in a period). Imported totals without dates aren't counted."  # fmt: skip
    fields = (RECORDING, Field("threshold", "More than (plays)", "number", required=True, default=10, min=0),
              Field("period", "In the period", "text", help="Optional: year:2015, ago:5y… Empty: all time."))  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("plays", "number", "Plays"))

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_spec(config, "period")

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        plays, _ = _totals(ctx, user, _key(config.get("recording")), config.get("period"))
        threshold = _int(config.get("threshold"), 10, 0, 10_000_000)
        return plays > threshold, {"plays": plays}


MAX_ARTIST_RECORDINGS = 10_000


def _artist_plays(ctx: RunContext, user: User, artist_id: uuid.UUID, period: Any) -> int:
    """Counted plays of the recordings credited to an artist (a duet counts for both performers, an edit for the
    original performers: ``statistics.credited_artists``), all time or in ``period``. 0 when the person's
    restrictions or Time Machine exclusions hide the artist."""
    from sonara.services import statistics
    from sonara.services.timemachine import history

    sc = _scope(ctx, user)
    # the owner's library restrictions apply to this select (Flow runs steps under them)
    if (
        artist_id in sc.exclusions.artist_ids
        or ctx.db.scalar(select(Artist.id).where(Artist.id == artist_id)) is None
    ):
        return 0
    credited = statistics.credited_artists()
    track_ids = ctx.db.scalars(select(credited.c.track_id).where(credited.c.artist_id == artist_id).distinct()
                               .limit(MAX_ARTIST_RECORDINGS)).all()  # fmt: skip
    wanted = [f"t:{track_id}" for track_id in track_ids]
    if not wanted:
        return 0
    if expr.to_text(period).strip():
        resolved = _period(ctx, sc, period)
        rows = history.recordings(ctx.db, sc, resolved.start_day, resolved.end_day, keys=wanted)
    else:
        rows = list(history.recording_totals(ctx.db, sc, wanted).values())
    return sum(int(row.plays) for row in rows)


@node
class ArtistPlayed(_Condition):
    type = "condition.timemachine.artist_played"
    label = "Artist played more than"
    description = "True when the artist's recordings (as credited: a duet counts for both performers) have more " \
                  "counted plays in your listening history than the threshold (all time, or in a period). An " \
                  "artist your restrictions or exclusions hide counts as not played."  # fmt: skip
    fields = (Field("artist", "Artist", "text", required=True, default="{{trigger.artist_id}}",
                    help="An artist's id (from the trigger, like a Sonara Watch release's artist)."),
              Field("threshold", "More than (plays)", "number", required=True, default=50, min=0),
              Field("period", "In the period", "text", help="Optional: year:2015, ago:5y… Empty: all time."))  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("plays", "number", "Plays"))

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_spec(config, "period")

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        value = config.get("artist")
        artist_id = as_uuid(value.get("id") if isinstance(value, dict) else expr.to_text(value).strip())
        if artist_id is None:
            raise StepError("config_invalid", "Give an artist's id.", retry=False)
        plays = _artist_plays(ctx, user, artist_id, config.get("period"))
        threshold = _int(config.get("threshold"), 50, 0, 10_000_000)
        return plays > threshold, {"plays": plays}


@node
class NotPlayedRecently(_Condition):
    type = "condition.timemachine.not_played_recently"
    label = "Recording not played in N days"
    description = "True when your listening history has no counted play of the recording in the last N days. " \
                  "False when Time Machine has no listening history for those days at all (it can't tell)."  # fmt: skip
    fields = (RECORDING, Field("days", "Days", "number", required=True, default=365, min=1, max=36500))
    produces = (Produced("result", "boolean", "Result"), Produced("last_played_on", "date", "Last known play"),
                Produced("known", "boolean", "History covers those days"))  # fmt: skip

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.timemachine import coverage, periods

        key = _key(config.get("recording"))
        days = _int(config.get("days"), 365, 1, 36500)
        sc = _scope(ctx, user)
        start = sc.today - timedelta(days=days - 1)
        window = periods.Period(spec=f"range:{start}..{sc.today}", kind="range", start_day=start,
                                end_day=sc.today, label="", precision="range")  # fmt: skip
        _, row = _totals(ctx, user, key, None)
        last = (
            row.last_at.astimezone(_zone(sc)).date() if row is not None and row.last_at is not None else None
        )
        known = str(coverage.for_period(ctx.db, sc, window).get("state")) not in ("none", "excluded")
        recent = last is not None and last >= start
        return known and not recent, {"last_played_on": last.isoformat() if last else None, "known": known}


def _zone(sc: HistoryScope) -> Any:
    from zoneinfo import ZoneInfo

    return ZoneInfo(sc.tz)


@node
class RecordingAvailable(_Condition):
    type = "condition.timemachine.recording_available"
    label = "Historical recording is available"
    description = "True when the recording you played is a track you can play in the library now (not deleted, " \
                  "not hidden by your restrictions, its file available)."  # fmt: skip
    fields = (RECORDING,)
    produces = (Produced("result", "boolean", "Result"), Produced("track_id", "text", "Track"))

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.timemachine import items, keys

        key = _key(config.get("recording"))
        resolved = items.resolve(ctx.db, user, [items.Row(key)])
        item = resolved.items[0] if resolved.items else None
        playable = bool(item is not None and item.playable)
        track_id = keys.track_id(key) if playable else None
        return playable, {"track_id": str(track_id) if track_id else None}


@node
class HasEquivalent(_Condition):
    type = "condition.timemachine.has_equivalent"
    label = "Has a verified equivalent"
    description = "True when something in the library plays for the recording: the same track, another file of " \
                  "it, or (if you choose) a related version you approved."  # fmt: skip
    fields = (RECORDING, Field("mode", "Accept", "select", default="equivalent", expressions=False, options=(
        Option("exact", "Only the track that was played"), Option("equivalent", "Any file of the same recording"),
        Option("related_approved", "Also related versions I approved")),
    ))  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("track_id", "text", "Track that plays"),
                Produced("mode", "text", "How it matches"))  # fmt: skip

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.timemachine import identity

        key = _key(config.get("recording"))
        mode = str(config.get("mode") or "equivalent")
        if mode not in registry.SUBSTITUTION_MODES:
            raise StepError("config_invalid", "Choose how the recording may match.", retry=False)
        found = identity.resolve(ctx.db, user, [key], mode=mode).get(key)
        if found is None:
            return False, {"track_id": None, "mode": None}
        return True, {"track_id": str(found.track_id), "mode": found.mode}


@node
class EraMatches(_Condition):
    type = "condition.timemachine.era_matches"
    label = "Listening era matches"
    description = "True when the date falls in the listening era you choose, or in any of your listening eras " \
                  "(hidden ones don't count)."  # fmt: skip
    fields = (Field("era_id", "Listening era", "text", placeholder="{{trigger.era_ids}}",
                    help="An era's id. Leave empty for any of your eras."), DAY)  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("era_id", "text", "Era"))

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.timemachine import eras

        day = _day(ctx, config.get("date"))
        raw = config.get("era_id")
        if isinstance(raw, list):
            raw = raw[0] if raw else None
        if expr.to_text(raw).strip():
            era_id = as_uuid(raw)
            if era_id is None:
                raise StepError("config_invalid", "The era id isn't valid.", retry=False)
            era = eras.get_era(ctx.db, user, era_id)
            hit = era.status != "hidden" and era.start_day <= day <= era.end_day
            return hit, {"era_id": str(era.id) if hit else None}
        found = ctx.db.scalar(select(TimeMachineEra.id).where(
            TimeMachineEra.user_id == user.id, TimeMachineEra.status != "hidden", TimeMachineEra.start_day <= day,
            TimeMachineEra.end_day >= day).order_by(TimeMachineEra.start_day.desc()).limit(1))  # fmt: skip
        return found is not None, {"era_id": str(found) if found else None}


@node
class ChapterMatches(_Condition):
    type = "condition.timemachine.chapter_matches"
    label = "Life chapter matches"
    description = "True when the date falls in the life chapter you choose, or in any of your life chapters (an " \
                  "ongoing chapter runs to today)."  # fmt: skip
    fields = (
        Field("chapter_id", "Life chapter", "text", help="A chapter's id. Leave empty for any of yours."),
        DAY,
    )
    produces = (Produced("result", "boolean", "Result"), Produced("chapter_id", "text", "Chapter"))

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.timemachine import chapters

        day = _day(ctx, config.get("date"))
        raw = config.get("chapter_id")
        if expr.to_text(raw).strip():
            chapter_id = as_uuid(raw)
            if chapter_id is None:
                raise StepError("config_invalid", "The chapter id isn't valid.", retry=False)
            chapter = chapters.get_chapter(ctx.db, user, chapter_id)
            hit = chapter.start_day <= day <= (chapter.end_day or _today(ctx))
            return hit, {"chapter_id": str(chapter.id) if hit else None}
        found = ctx.db.scalar(select(TimeMachineChapter.id).where(
            TimeMachineChapter.user_id == user.id, TimeMachineChapter.start_day <= day,
            func.coalesce(TimeMachineChapter.end_day, _today(ctx)) >= day,
        ).order_by(TimeMachineChapter.start_day.desc()).limit(1))  # fmt: skip
        return found is not None, {"chapter_id": str(found) if found else None}


@node
class PeriodOlderThan(_Condition):
    type = "condition.timemachine.period_older_than"
    label = "Period is older than"
    description = "True when the whole period ended more than the given number of years before today."
    fields = (PERIOD, Field("years", "Years", "number", required=True, default=5, min=0, max=200))
    produces = (Produced("result", "boolean", "Result"), Produced("start_day", "date", "First day"),
                Produced("end_day", "date", "Last day"))  # fmt: skip

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_spec(config, "period")

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        sc = _scope(ctx, user)
        period = _period(ctx, sc, config.get("period"))
        years = _int(config.get("years"), 5, 0, 200)
        today = sc.today
        try:
            limit = today.replace(year=today.year - years)
        except ValueError:  # 29 February
            limit = today.replace(year=today.year - years, day=28)
        return period.end_day < limit, {"start_day": period.start_day.isoformat(),
                                        "end_day": period.end_day.isoformat()}  # fmt: skip


@node
class CoverageMeets(_Condition):
    type = "condition.timemachine.coverage_meets"
    label = "Coverage meets threshold"
    description = "True when at least the given share of the period's days lies inside your known listening " \
                  "history (the span each source covers) and the period has at least the given number of plays."  # fmt: skip
    fields = (PERIOD, Field("min_percent", "Days inside your history (%)", "number", default=50, min=0, max=100),
              Field("min_plays", "Plays at least", "number", default=0, min=0))  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("percent", "number", "Days inside your history (%)"),
                Produced("plays", "number", "Plays"), Produced("state", "text", "Coverage"))  # fmt: skip

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_spec(config, "period")

    def evaluate(self, ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.timemachine import coverage

        sc = _scope(ctx, user)
        period = _period(ctx, sc, config.get("period"))
        found = coverage.for_period(ctx.db, sc, period)
        days = int(found.get("days") or period.days) or 1
        percent = round(100 * int(found.get("covered_days") or 0) / days, 1)
        plays = int((found.get("counts") or {}).get("plays") or 0)
        ok = percent >= _int(config.get("min_percent"), 50, 0, 100) and plays >= _int(
            config.get("min_plays"), 0, 0, 10_000_000)  # fmt: skip
        return ok, {"percent": percent, "plays": plays, "state": str(found.get("state"))}


@node
class NotificationsAllowed(_Condition):
    type = "condition.timemachine.notifications_allowed"
    label = "Person allows Time Machine notifications"
    description = "True when you turned on Time Machine notifications (they're off until you do) and haven't " \
                  "muted them. Put it before “Send Time Machine notification”."  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.timemachine import notify

        user = person(ctx, {}, permission=PERMISSION)
        allowed = notify.wanted(ctx.db, user.id, None) and notify.reachable(ctx.db, user.id)
        return NodeResult(port="true" if allowed else "false", output={"result": allowed})


# --- actions: soundtracks -----------------------------------------------------------------------------------------


class _MixAction(_JobAction):
    """Generates a soundtrack through ``mixes.generate`` (inline, or a ``mix`` job), optionally saved as a playlist."""

    icon = "disc-3"
    produces = MIX_PRODUCES
    emits = MIX_EMITS

    def mix_config(self, ctx: RunContext, config: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.timemachine import mixes

        user = _owner(ctx)
        if config.get("save"):
            ctx.require(SAVE_PERMISSION)  # before generating anything
        with _reading():
            made = mixes.generate(ctx.db, user, self.mix_config(ctx, config), origin="flow")
            if isinstance(made, TimeMachineJob):
                if config.get("wait") or config.get("save"):
                    return self.wait_for(ctx, config, made)
                return NodeResult(output={"job_id": str(made.id), "status": made.status, "mix_id": None,
                                          "snapshot_id": None, "counts": {}, "playlist_id": None})  # fmt: skip
            return self.made(ctx, config, user, made, job=None)

    def job_done(self, ctx: RunContext, config: dict[str, Any], user: User, job: TimeMachineJob,
                 extra: dict[str, Any]) -> NodeResult:  # fmt: skip
        snapshot = _snapshot(ctx, user, (job.result or {}).get("snapshot_id"))
        return self.made(ctx, config, user, snapshot, job=job)

    def made(self, ctx: RunContext, config: dict[str, Any], user: User, snapshot: TimeMachineMixSnapshot, *,
             job: TimeMachineJob | None) -> NodeResult:  # fmt: skip
        from sonara.services.timemachine import mixes

        out: dict[str, Any] = {"job_id": str(job.id) if job else None, "status": "completed",
                               "mix_id": str(snapshot.mix_id), "snapshot_id": str(snapshot.id),
                               "counts": _numbers(snapshot.counts), "playlist_id": None}  # fmt: skip
        if config.get("save"):
            name = expr.to_text(config.get("name")).strip()[:200] or None
            saved = mixes.save_playlist(ctx.db, user, snapshot.id, name=name)
            out["playlist_id"] = str(saved.get("playlist_id")) if saved.get("playlist_id") else None
            out["counts"] = {
                **out["counts"],
                **_numbers({k: saved.get(k) for k in ("added", "unmatched", "skipped")}),
            }
        return NodeResult(output=out)


@node
class GenerateSoundtrack(_MixAction):
    type = "action.timemachine.generate_soundtrack"
    label = "Generate historical soundtrack"
    description = "Generates a soundtrack from what you played in one or more periods (a strategy such as most " \
                  "played or forgotten favorites), optionally saved as a new playlist."  # fmt: skip
    fields = (
        Field("strategy", "Strategy", "select", default="most_played", expressions=False,
              options=tuple(Option(s, STRATEGY_LABELS[s]) for s in MIX_STRATEGIES)),
        Field("artist", "Artist", "text", placeholder="{{trigger.subject_id}}",
              show_if={"field": "strategy", "equals": "artist_journey"},
              help="The artist whose journey through your listening history this follows (an artist's id)."),
        Field("periods", "Periods", "text", placeholder="ago:10y",
              help="One or more periods separated by commas (year:2015, ago:10y, last-month, era:<id>…). An "
                   "artist journey may leave it empty for your whole history."),
        MAX_TRACKS_FIELD, SAVE, PLAYLIST_NAME, WAIT, WAIT_FOR,
    )  # fmt: skip

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        periods = config.get("periods")
        if config.get("strategy") != "artist_journey" and not (isinstance(periods, str) and periods.strip()):
            return [("periods", "Give one or more periods, like ago:10y or year:2015.")]
        return _check_spec(config, "periods")

    def mix_config(self, ctx: RunContext, config: dict[str, Any]) -> dict[str, Any]:
        strategy = str(config.get("strategy") or "most_played")
        if strategy not in MIX_STRATEGIES:
            raise StepError("config_invalid", "Choose a soundtrack strategy.", retry=False)
        out: dict[str, Any] = {
            "strategy": strategy,
            "max_tracks": _int(config.get("max_tracks"), 50, 1, MAX_TRACKS),
        }
        if strategy == "artist_journey":
            value = config.get("artist")
            artist_id = as_uuid(value.get("id") if isinstance(value, dict) else expr.to_text(value).strip())
            if artist_id is None:
                raise StepError(
                    "config_invalid", "Give the artist for the journey (an artist's id).", retry=False
                )
            out["artist_id"] = str(artist_id)
            if expr.to_text(config.get("periods")).strip():
                out["periods"] = _specs(ctx, config.get("periods"))
        else:
            out["periods"] = _specs(ctx, config.get("periods"))
        return out

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        save = " and save it as a playlist" if config.get("save") else ""
        if str(config.get("strategy")) == "artist_journey":
            return f"Generate an artist journey soundtrack{save}"
        periods = expr.to_text(config.get("periods")).strip() or "?"
        strategy = STRATEGY_LABELS.get(str(config.get("strategy")), "historical").lower()
        return f"Generate a {strategy} soundtrack of {quote(periods)}{save}"


@node
class OnThisDay(_MixAction):
    type = "action.timemachine.on_this_day"
    label = "Generate On This Day collection"
    description = "Generates a soundtrack of what you played on this date in earlier years (exact-date plays " \
                  "first), optionally saved as a new playlist."  # fmt: skip
    fields = (DAY, MAX_TRACKS_FIELD, SAVE, PLAYLIST_NAME, WAIT, WAIT_FOR)

    def mix_config(self, ctx: RunContext, config: dict[str, Any]) -> dict[str, Any]:
        day = _day(ctx, config.get("date"))
        return {"strategy": "on_this_day", "periods": [f"day:{day.isoformat()}"],
                "max_tracks": _int(config.get("max_tracks"), 50, 1, MAX_TRACKS)}  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        day = expr.to_text(config.get("date")).strip() or "today"
        return f"Generate an On This Day collection for {day}" + (
            " and save it" if config.get("save") else ""
        )


@node
class RandomMix(_MixAction):
    type = "action.timemachine.random_mix"
    label = "Generate random historical mix"
    description = "Generates a soundtrack of a random month with enough listening history (the same seed picks " \
                  "the same month), optionally saved as a new playlist."  # fmt: skip
    fields = (
        Field("strategy", "Strategy", "select", default="representative", expressions=False,
              options=tuple(Option(s, STRATEGY_LABELS[s]) for s in RANDOM_STRATEGIES)),
        Field("seed", "Seed", "number", min=0, max=999_999_999, help="Optional: the same seed picks the same month."),
        MAX_TRACKS_FIELD, SAVE, PLAYLIST_NAME, WAIT, WAIT_FOR,
    )  # fmt: skip

    def mix_config(self, ctx: RunContext, config: dict[str, Any]) -> dict[str, Any]:
        strategy = str(config.get("strategy") or "representative")
        if strategy not in RANDOM_STRATEGIES:
            raise StepError("config_invalid", "Choose a soundtrack strategy.", retry=False)
        seed = expr.to_number(config.get("seed"))
        spec = f"random:{int(seed)}" if seed is not None and seed >= 0 else "random"
        return {"strategy": strategy, "periods": [spec],
                "max_tracks": _int(config.get("max_tracks"), 50, 1, MAX_TRACKS)}  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Generate a soundtrack of a random month" + (" and save it" if config.get("save") else "")


@node
class CreatePlaylist(_Action):
    type = "action.timemachine.create_playlist"
    label = "Save soundtrack as playlist"
    description = "Saves a generated soundtrack as a new playlist, in its order (recordings not in the library " \
                  "are kept as unmatched entries where possible)."  # fmt: skip
    icon = "list-music"
    fields = (Field("snapshot_id", "Generated soundtrack", "text", required=True, default="{{trigger.snapshot_id}}"),
              Field("name", "Playlist name", "template", help="Leave empty for the soundtrack's own name."))  # fmt: skip
    produces = (Produced("playlist_id", "text", "Playlist"), Produced("added", "number", "Added"),
                Produced("unmatched", "number", "Unmatched"), Produced("skipped", "number", "Skipped"))  # fmt: skip
    emits = ("playlist.created",)
    idempotent = True  # the playlist is written in the step's transaction

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Save the soundtrack as a playlist"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.timemachine import mixes

        user = _owner(ctx)
        ctx.require(SAVE_PERMISSION)
        snapshot = _snapshot(ctx, user, config.get("snapshot_id"))
        with _reading():
            name = expr.to_text(config.get("name")).strip()[:200] or None
            saved = mixes.save_playlist(ctx.db, user, snapshot.id, name=name)
        return NodeResult(output={"playlist_id": str(saved.get("playlist_id")) if saved.get("playlist_id") else None,
                                  **_numbers({k: saved.get(k) for k in ("added", "unmatched", "skipped")})})  # fmt: skip


# --- actions: forgotten favorites, Rewind, comparisons ------------------------------------------------------------


@node
class DiscoverForgotten(_JobAction):
    type = "action.timemachine.discover_forgotten"
    label = "Find forgotten favorites"
    description = "Looks for recordings you played a lot and haven't played for a long time (your forgotten " \
                  "favorites settings), as a Time Machine job."  # fmt: skip
    icon = "sparkles"
    fields = (Field("limit", "List up to", "number", default=10, min=1, max=MAX_LISTED,
                    help="How many candidates the step lists when it waits for the job."), WAIT, WAIT_FOR)  # fmt: skip
    produces = (Produced("job_id", "text", "Time Machine job"), Produced("status", "text", "Status"),
                Produced("count", "number", "Candidates"),
                Produced("candidates", "list", "Candidates (forgotten_id, recording_key, track_id)"))  # fmt: skip
    emits = ("timemachine.forgotten_favorite_discovered",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Look for forgotten favorites"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.timemachine import jobs

        user = _owner(ctx)
        job = jobs.create(ctx.db, "forgotten", user_id=user.id, job_key=f"forgotten:{user.id}", origin="flow",
                          actor_id=user.id)  # fmt: skip
        if config.get("wait"):
            return self.wait_for(ctx, config, job)
        return NodeResult(
            output={"job_id": str(job.id), "status": job.status, "count": None, "candidates": []}
        )

    def job_done(self, ctx: RunContext, config: dict[str, Any], user: User, job: TimeMachineJob,
                 extra: dict[str, Any]) -> NodeResult:  # fmt: skip
        from sonara.services.timemachine import forgotten

        rows: list[TimeMachineForgotten] = forgotten.candidates(
            ctx.db, user, limit=_int(config.get("limit"), 10, 1, MAX_LISTED))  # fmt: skip
        listed = [{"forgotten_id": str(r.id), "recording_key": r.recording_key,
                   "track_id": str(r.track_id) if r.track_id else None} for r in rows]  # fmt: skip
        return NodeResult(output={"job_id": str(job.id), "status": job.status, "count": len(listed),
                                  "candidates": listed})  # fmt: skip


@node
class SaveRewind(_Action):
    type = "action.timemachine.rewind"
    label = "Generate retrospective Rewind"
    description = "Builds a Rewind of a past period (a year, a season, a decade, an era…) and keeps it under the " \
                  "name you give. It never replaces a Rewind you saved before."  # fmt: skip
    icon = "rewind"
    fields = (PERIOD, Field("name", "Name", "template", help="Leave empty for the period's name, like "
                                                              "“Summer 2015”."))  # fmt: skip
    produces = (Produced("report_id", "text", "Saved Rewind"), Produced("start_day", "date", "First day"),
                Produced("end_day", "date", "Last day"))  # fmt: skip
    idempotent = True  # the report is written in the step's transaction

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_spec(config, "period")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Save a Rewind of {quote(expr.to_text(config.get('period')).strip() or '?')}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.timemachine import rewind

        user = _owner(ctx)
        with _reading():
            period = _period(ctx, _scope(ctx, user), config.get("period"))
            label = expr.to_text(config.get("name")).strip()[:120] or period.label
            report = rewind.save(ctx.db, user, period, label)
        return NodeResult(output={"report_id": str(report.id), "start_day": period.start_day.isoformat(),
                                  "end_day": period.end_day.isoformat()})  # fmt: skip


@node
class ComparePeriods(_Action):
    type = "action.timemachine.compare"
    label = "Generate historical comparison"
    description = "Compares your listening in two to six periods (artists, genres, how often and how widely you " \
                  "listened…), kept with your comparisons in Time Machine."  # fmt: skip
    icon = "git-compare"
    fields = (Field("periods", "Periods", "text", required=True, default="ago:10y, ago:1y",
                    help="Two to six periods separated by commas."),
              Field("dimensions", "Compare", "text", help="Optional: dimensions separated by commas (artists, "
                                                          "genres…). Empty: all."))  # fmt: skip
    produces = (Produced("comparison_id", "text", "Comparison"), Produced("periods", "list", "Periods"))
    dry_run: DryRun = "simulated"

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_spec(config, "periods")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Compare {quote(expr.to_text(config.get('periods')).strip() or '?')}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.timemachine import compare, periods

        user = _owner(ctx)
        specs = _specs(ctx, config.get("periods"))
        if not 2 <= len(specs) <= 6:
            raise StepError("config_invalid", "Compare two to six periods.", retry=False)
        dims = [d.strip() for d in expr.to_text(config.get("dimensions")).split(",") if d.strip()] or None
        with _reading():
            sc = _scope(ctx, user)
            resolved = [periods.resolve(ctx.db, sc, s) for s in specs]
            result = compare.compare(ctx.db, user, resolved, dims)
        found = result.get("id") or result.get("comparison_id")
        return NodeResult(output={"comparison_id": str(found) if found else None,
                                  "periods": [p.spec for p in resolved]})  # fmt: skip


# --- actions: memories and missing recordings ---------------------------------------------------------------------


@node
class MemoryReminder(_Action):
    type = "action.timemachine.memory_reminder"
    label = "Create memory reminder"
    description = "Writes a memory in your Time Machine with a reminder date: on that day you get a reminder " \
                  "(when Time Machine notifications are on)."  # fmt: skip
    icon = "bell-plus"
    fields = (
        Field("title", "Title", "template", help="Your words. A memory needs a title, a note or a recording."),
        Field("note", "Note", "template"),
        Field("about", "About the date", "text", placeholder="{{trigger.date}}",
              help="Optional: the date the memory is about (YYYY-MM-DD)."),
        Field("recording", "About the recording", "text", placeholder="{{trigger.recording_key}}",
              help="Optional: a recording key or a track's id."),
        Field("remind_on", "Remind me on", "text", help="A date (YYYY-MM-DD). Empty: after the days below."),
        Field("remind_after_days", "Or after (days)", "number", default=365, min=0, max=36500),
    )  # fmt: skip
    produces = (Produced("memory_id", "text", "Memory"), Produced("remind_on", "date", "Reminder date"))
    idempotent = True  # the memory is written in the step's transaction

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Write a memory with a reminder on {self._remind_on(ctx, config).isoformat()}"

    def _remind_on(self, ctx: RunContext, config: dict[str, Any]) -> date:
        if expr.to_text(config.get("remind_on")).strip():
            day = _day(ctx, config.get("remind_on"))
        else:
            day = _today(ctx) + timedelta(days=_int(config.get("remind_after_days"), 365, 0, 36500))
        if day < _today(ctx):
            raise StepError("config_invalid", "The reminder date is in the past.", retry=False)
        return day

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.timemachine import events

        user = _owner(ctx)
        remind_on = self._remind_on(ctx, config)
        about = _day(ctx, config.get("about")) if expr.to_text(config.get("about")).strip() else None
        key = _key(config.get("recording")) if expr.to_text(config.get("recording")).strip() else None
        title = expr.to_text(config.get("title")).strip()[:200] or None
        note = expr.to_text(config.get("note")).strip()[:10_000] or None
        if title is None and note is None and key is None:  # the rule of the memories API
            raise StepError("config_invalid", "Give the memory a title, a note or a recording.", retry=False)
        memory = TimeMachineMemory(user_id=user.id, title=title, note=note,
                                   date_start=about, date_end=about, date_precision="day" if about else None,
                                   tags=[], remind_on=remind_on)  # fmt: skip
        ctx.db.add(memory)
        ctx.db.flush()
        if key is not None:
            ctx.db.add(TimeMachineRef(user_id=user.id, owner_kind="memory", owner_id=memory.id, position=0,
                                      ref_kind="recording", ref_key=key, ref_data={}))  # fmt: skip
            ctx.db.flush()
        events.publish(
            ctx.db, user.id, "timemachine.memory.updated", {"memory_id": memory.id, "action": "created"}
        )
        return NodeResult(output={"memory_id": str(memory.id), "remind_on": remind_on.isoformat()})


def _wishlist_target(ctx: RunContext, user: User, key: str) -> tuple[uuid.UUID | None, str, list[str]]:
    """What to put on the wishlist for a recording key: its reference recording (``x:``), or the title and artist
    the listening history knows it by (``t:`` of a track no longer playable, ``s:``). ``in_library`` (Conflict)
    for a track that plays."""
    from sonara.core.errors import Conflict, NotFound
    from sonara.services.timemachine import history, keys

    external = keys.external_id(key)
    if external is not None:
        return external, "", []
    track_id = keys.track_id(key)
    if track_id is not None:
        track = ctx.db.get(Track, track_id)
        if track is not None and track.deleted_at is None and track.available:
            raise Conflict("This recording is in the library.")
    row = history.recording_totals(ctx.db, _scope(ctx, user), [key]).get(key)
    if row is None or not row.title or not row.artist:
        raise NotFound("Time Machine doesn't know this recording's title and artist.")
    return None, row.title, [row.artist]


def _wishlist_entry(ctx: RunContext, user: User, key: str, note: str | None) -> tuple[WishlistItem, bool]:
    """The person's wishlist entry for the recording (an open one is reused), and whether it was added now."""
    from sonara.services.external_discovery import wishlist

    recording_id, title, artists = _wishlist_target(ctx, user, key)
    if recording_id is not None:
        before = ctx.db.scalar(select(WishlistItem.id).where(WishlistItem.user_id == user.id,
                                                             WishlistItem.recording_id == recording_id))  # fmt: skip
        item = wishlist.add(ctx.db, user, recording_id=recording_id, note=note)
        return item, before is None
    existing = ctx.db.scalar(select(WishlistItem).where(
        WishlistItem.user_id == user.id, WishlistItem.recording_id.is_(None),
        func.lower(WishlistItem.title) == title.strip().lower(), WishlistItem.status != "dismissed",
    ).order_by(WishlistItem.created_at).limit(1))  # fmt: skip
    if existing is not None and [a.lower() for a in existing.artists or []][:1] == [
        artists[0].strip().lower()
    ]:
        return existing, False
    return wishlist.add(ctx.db, user, title=title, artists=artists, note=note), True


RECORDING_FROM_HISTORY = Field("recording", "Recording", "text", required=True,
                               default="{{trigger.recording_key}}",
                               help="A recording key from Time Machine (t:…, x:… or s:…): a reference recording, or "
                                    "the title and artist your listening history knows it by.")  # fmt: skip


@node
class AddToWishlist(_Action):
    type = "action.timemachine.add_to_wishlist"
    label = "Add historical recording to wishlist"
    description = "Adds a recording you played that isn't in the library to your wishlist (by its reference " \
                  "recording, or the title and artist your history knows). Nothing is downloaded."  # fmt: skip
    icon = "heart"
    fields = (RECORDING_FROM_HISTORY, Field("note", "Note", "template"))
    produces = (Produced("item_id", "text", "Wishlist entry"), Produced("status", "text", "Its status"),
                Produced("created", "boolean", "Newly added"))  # fmt: skip
    idempotent = True  # the entry is written in the step's transaction (and never added twice)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Add the recording to the wishlist"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        user = _owner(ctx)
        key = _key(config.get("recording"))
        with _reading():
            item, created = _wishlist_entry(ctx, user, key, expr.to_text(config.get("note")).strip() or None)
        return NodeResult(output={"item_id": str(item.id), "status": item.status, "created": created})


@node
class RequestDiscovery(_Action):
    type = "action.timemachine.request_discovery"
    label = "Look for a missing recording"
    description = "Puts a recording you played that isn't in the library on your wishlist and has Sonara look " \
                  "for it among the download sources you may use. Nothing is downloaded: the result waits on " \
                  "the wishlist for you."  # fmt: skip
    icon = "search"
    fields = (RECORDING_FROM_HISTORY,)
    produces = (Produced("item_id", "text", "Wishlist entry"), Produced("status", "text", "Its status"),
                Produced("searching", "boolean", "Search started"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Look for the recording among the download sources (nothing is downloaded)"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.core.errors import Conflict
        from sonara.services import demo
        from sonara.services.external_discovery import wishlist

        user = _owner(ctx)
        key = _key(config.get("recording"))
        with _reading():
            demo.refuse(user, "acquisition")
            item, _ = _wishlist_entry(ctx, user, key, None)
            try:
                item = wishlist.find_source(ctx.db, user, item)
            except Conflict:  # closed, or already on its way: nothing to start
                return NodeResult(output={"item_id": str(item.id), "status": item.status, "searching": False})
        return NodeResult(output={"item_id": str(item.id), "status": item.status, "searching": True})


# --- actions: notifications ---------------------------------------------------------------------------------------

ONCE_PER = (Option("day", "Once a day"), Option("week", "Once a week"), Option("month", "Once a month"),
            Option("year", "Once a year"), Option("run", "Every run"))  # fmt: skip


def _period_key(ctx: RunContext, once_per: str) -> str:
    today = _today(ctx)
    if once_per == "run":
        return ctx.execution.id.hex
    if once_per == "week":
        year, week, _ = today.isocalendar()
        return f"{year}-W{week:02d}"
    if once_per == "month":
        return today.strftime("%Y-%m")
    if once_per == "year":
        return str(today.year)
    return today.isoformat()


@node
class Notify(_Action):
    type = "action.timemachine.notify"
    label = "Send Time Machine notification"
    description = "Sends you a Time Machine notification: only when you turned Time Machine notifications on, held " \
                  "until your quiet hours end, once per period you choose, at most 10 a day from workflows."  # fmt: skip
    icon = "bell"
    fields = (Field("title", "Title", "template", required=True),
              Field("message", "Message", "template"),
              Field("once_per", "Send", "select", default="day", expressions=False, options=ONCE_PER),
              Field("key", "Key", "text", expressions=False,
                    help="Optional: notifications with different keys count separately. Empty: this step."))  # fmt: skip
    produces = (Produced("status", "text", "What happened (sent, held, duplicate, off, unavailable, limited)"),
                Produced("notification_id", "text", "Notification"), Produced("due_at", "date", "Held until"))  # fmt: skip
    idempotent = True  # the notification and its ledger row are written in the step's transaction

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Send the Time Machine notification {quote(expr.to_text(config.get('title')).strip())}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.timemachine import notify

        user = person(ctx, {}, permission=PERMISSION)
        title = expr.to_text(config.get("title")).strip()
        if not title:
            raise StepError("config_invalid", "Give the notification a title.", retry=False)
        once = str(config.get("once_per") or "day")
        key = str(config.get("key") or "").strip()[:60] or ctx.node_id[:60]
        outcome = notify.deliver(
            ctx.db, user.id, "flow", title, expr.to_text(config.get("message")).strip(),
            subject_key=f"{ctx.workflow.id}:{key}", period_key=_period_key(ctx, once if once in
                                                                           {o.value for o in ONCE_PER} else "day"),
            data={"workflow_id": ctx.workflow.id}, now=ctx.now,
        )  # fmt: skip
        return NodeResult(output={
            "status": outcome.status,
            "notification_id": str(outcome.notification_id) if outcome.notification_id else None,
            "due_at": outcome.due_at.isoformat() if outcome.due_at else None})  # fmt: skip
