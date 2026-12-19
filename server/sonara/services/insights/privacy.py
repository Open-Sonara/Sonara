"""Deleting what a person listened to (decisions §17): all of it, since a moment, or a :class:`~.selection.Selection`.

One function for every way there is (:func:`delete`): ``DELETE /me/history``, a deletion applied again after a restore
(:func:`again`). In one transaction it deletes the single plays and what summarized months hold of them, mends plays that
went on on another device, corrects statistics and rollups, and tells everything that was made from those plays
(:func:`on_history_deleted`): reports, exports, shares, quizzes, achievements, recommendations, Blends, caches and jobs
that are working on it. :func:`preview` runs the same steps and only counts.

A table that keeps something about a person's listening registers a follower here, and says in ``held.py`` what becomes of
it; ``tests/integration/test_insights_held.py`` fails with the name of a table nobody said anything about.

Deleted plays don't come back: the record in ``vault_deletion_records`` keeps out reports that arrive later
(``play_reports.deleted_since``) and plays a connected service sends again (``migrate/history.py``), and is applied again
after a restore (``vault/deletions.py``).

:func:`delete_analytics` is the other half: everything Insights made or keeps for a person, without the history.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete as delete_rows
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    BlendMember,
    DiscoveryCandidate,
    ImportedPlayStatistic,
    InsightsAchievement,
    InsightsAchievementState,
    InsightsCard,
    InsightsCardDesign,
    InsightsDashboard,
    InsightsExport,
    InsightsExtensionResult,
    InsightsFilter,
    InsightsJob,
    InsightsLedgerEntry,
    InsightsLink,
    InsightsProfile,
    InsightsReport,
    InsightsReportRun,
    InsightsShare,
    Notification,
    ScrobbleAccount,
    ScrobbleItem,
    TimeMachineLedger,
    TimeMachineMilestone,
    TimeMachineState,
    User,
    UserPreferences,
    UserTrackStatistics,
    WidgetToken,
)
from sonara.services.insights import config
from sonara.services.insights.selection import MAX_IDS, Chosen, Selection, resolve
from sonara.services.timemachine import counting, keys, sealing

__all__ = [
    "CONFIRM",
    "CORE",
    "Gone",
    "Outcome",
    "account_deleted",
    "again",
    "analytics_again",
    "analytics_followers",
    "count_or_delete",
    "delete",
    "delete_analytics",
    "followers",
    "on_analytics_deleted",
    "on_history_deleted",
    "preview",
    "preview_analytics",
]

_IDS = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CONFIRM = "More plays would go now than the preview said. Look at it again."


# --- who follows ------------------------------------------------------------------------------------------------------


@dataclass
class Gone:
    """What is being deleted, for the followers. With ``dry_run`` they only count. ``first`` and ``last`` are the starts of
    the first and last deleted plays (None: not known, or there were none); ``tracks`` the library recordings among them.
    ``before`` is set when a deletion is applied again: nothing made after it is touched. ``chosen`` says what was asked
    for."""

    user_id: uuid.UUID
    chosen: Chosen
    dry_run: bool = False
    events: int = 0
    totals: int = 0
    first: datetime | None = None
    last: datetime | None = None
    tracks: set[uuid.UUID] = field(default_factory=set)
    client_event_ids: list[str] = field(default_factory=list)  # of plays that wait to be sent to a service
    before: datetime | None = None

    @property
    def everything(self) -> bool:
        return self.chosen.everything

    @property
    def since(self) -> datetime | None:
        """What was made from these plays was made after this (None: at any time)."""
        if self.chosen.only_time:
            return self.chosen.since
        return None if self.totals else self.first

    @property
    def nothing(self) -> bool:
        """No play goes, so nothing made from plays changes. Deleting everything, or everything since a moment, clears
        what was made since then anyway."""
        plain = self.chosen.only_time and self.chosen.until is None
        return not plain and not self.events and not self.totals


Follower = Callable[[Session, Gone], int]


@dataclass(frozen=True)
class _Follower:
    fn: Follower
    tables: tuple[str, ...]
    one: str
    many: str


_followers: dict[str, _Follower] = {}


def on_history_deleted(name: str, *, tables: Iterable[str], one: str = "", many: str = "") -> Callable[[Follower], Follower]:  # fmt: skip
    """Decorator: ``fn(db, gone) -> count`` deletes or corrects what is kept in ``tables`` about deleted plays, in the
    deleting transaction; with ``gone.dry_run`` it only counts. ``one`` and ``many`` name what is counted in the preview
    ("report run", "report runs"); without them it isn't listed there."""

    def add(fn: Follower) -> Follower:
        _followers[name] = _Follower(fn, tuple(tables), one, many)
        return fn

    return add


def followers() -> dict[str, _Follower]:
    """Every follower by name (the modules that register some are loaded)."""
    from sonara.services.insights.jobs import load_modules

    load_modules()
    return dict(_followers)


def count_or_delete(db: Session, model: Any, *where: Any, dry_run: bool) -> int:
    """How many rows there are; they're deleted unless it's a preview."""
    if dry_run:
        return db.scalar(select(func.count()).select_from(model).where(*where)) or 0
    result = db.execute(delete_rows(model).where(*where).execution_options(synchronize_session=False))
    return int(getattr(result, "rowcount", 0) or 0)


# --- what goes ----------------------------------------------------------------------------------------------------------


@dataclass
class Outcome:
    """What a deletion takes, or would take. ``events`` are all started plays, ``plays`` those that count; ``summarized``
    of them are no longer kept one by one. ``recordings`` is null when there are summarized ones: they aren't compared with
    the others. ``also`` counts what was made from them, ``notes`` says what stays."""

    events: int = 0
    plays: int = 0
    listened_ms: int = 0
    recordings: int | None = 0
    first_day: date | None = None
    last_day: date | None = None
    summarized: int = 0
    imported_totals: int = 0
    also: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)

    def days(self, *found: date | None) -> None:
        known = [d for d in (self.first_day, self.last_day, *found) if d is not None]
        if known:
            self.first_day, self.last_day = min(known), max(known)


_FACTS = f"""le.id, le.track_id, le.external_recording_id, le.title_snapshot, le.artist_snapshot, le.played_ms, {counting.PLAY_SQL} AS counted, le.started_at, le.client_event_id, le.continued_by,
    le.detail->>'continues' AS continues, {keys.SOURCE_KEY_SQL} AS source_key, {counting.CLIENT_SQL} AS client_key,
    coalesce(le.track_id::text, le.external_recording_id::text,
      lower(concat_ws(chr(31), btrim(le.title_snapshot), btrim(le.artist_snapshot)))) AS song,
    {counting.LOCAL_DAY_SQL} AS day"""

_SUMS = """count(*) AS events, count(*) FILTER (WHERE counted) AS plays, coalesce(sum(played_ms), 0) AS listened_ms,
  count(DISTINCT song) AS songs, min(started_at) AS first, max(started_at) AS last, min(day) AS first_day,
  max(day) AS last_day"""


def _state(db: Session, user_id: uuid.UUID) -> TimeMachineState | None:
    return db.get(TimeMachineState, user_id, populate_existing=True)


@dataclass
class _Raw:
    """What went of the single plays."""

    events: int = 0
    plays: int = 0
    listened_ms: int = 0
    songs: int = 0
    first: datetime | None = None
    last: datetime | None = None
    first_day: date | None = None
    last_day: date | None = None
    tracks: set[uuid.UUID] = field(default_factory=set)
    days: list[date] = field(default_factory=list)
    ids: list[uuid.UUID] = field(default_factory=list)
    # (start, recording key) of up to ``MAX_IDS`` of them, for each key the recording has
    played: list[tuple[datetime, str]] = field(default_factory=list)
    links: list[tuple[str, str | None, str | None]] = field(default_factory=list)
    edges: list[tuple[str, str, datetime, datetime]] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)


def _count_raw(db: Session, chosen: Chosen) -> _Raw:
    where, params = chosen.where(db)
    stmt = text(f"SELECT {_SUMS} FROM (SELECT {_FACTS} FROM listening_events le WHERE {where}) gone")  # noqa: S608
    row = db.execute(stmt, {**params, "tz": chosen.tz}).mappings().one()
    return _Raw(**row)


def _keys(track: str | None, external: str | None, title: str | None, artist: str | None) -> set[str]:
    """Every key the recording of a play has: a service that sends it again may find it by another one."""
    names = {f"t:{track}"} if track else set()
    names |= {f"x:{external}"} if external else set()
    return names | {keys.snapshot_key(title, artist)} if title or not names else names


def _delete_raw(db: Session, chosen: Chosen, sealed_before: date | None) -> _Raw:
    """Delete the single plays and say what they were, in one statement: what is corrected afterwards is exactly what
    went."""
    waiting = list(db.scalars(
        select(ScrobbleItem.event_id).join(ScrobbleAccount, ScrobbleAccount.id == ScrobbleItem.account_id)
        .where(ScrobbleAccount.user_id == chosen.user_id, ScrobbleItem.kind == "play").distinct()
    ))  # fmt: skip
    where, params = chosen.where(db)
    near = sealed_before or date(1900, 1, 1)
    stmt = text(f"""WITH gone AS (DELETE FROM listening_events le WHERE {where} RETURNING {_FACTS})
SELECT {_SUMS},
  array_agg(DISTINCT track_id) FILTER (WHERE track_id IS NOT NULL) AS tracks, array_agg(DISTINCT day) AS days,
  (SELECT jsonb_agg(jsonb_build_array(id, started_at, track_id, external_recording_id, title_snapshot, artist_snapshot))
    FROM (SELECT * FROM gone LIMIT :limit) named) AS named,
  jsonb_agg(jsonb_build_array(client_event_id, continues, continued_by))
    FILTER (WHERE continued_by IS NOT NULL OR continues IS NOT NULL) AS links,
  (SELECT jsonb_agg(jsonb_build_array(source_key, client_key, a, b)) FROM (
    SELECT source_key, client_key, min(started_at) AS a, max(started_at) AS b FROM gone
    WHERE day BETWEEN :near AND :near + 4 GROUP BY 1, 2) e) AS edges,
  array_agg(client_event_id) FILTER (WHERE client_event_id = ANY(:waiting)) AS waiting
FROM gone""")  # noqa: S608 - fixed expressions
    row = dict(db.execute(stmt, {**params, "tz": chosen.tz, "limit": MAX_IDS + 1, "near": near, "waiting": waiting})
               .mappings().one())  # fmt: skip
    named = row.pop("named") or ()
    edges = [
        (s, c, datetime.fromisoformat(a), datetime.fromisoformat(b)) for s, c, a, b in row.pop("edges") or ()
    ]
    out = _Raw(edges=edges, **{k: v for k, v in row.items() if v is not None and k != "tracks"})
    out.tracks, out.links = set(row["tracks"] or ()), [(a, b, c) for a, b, c in row["links"] or ()]
    out.ids = [uuid.UUID(n[0]) for n in named]
    if chosen.elsewhere:
        out.played = [(at, key) for _, start, *about in named[:MAX_IDS] for at in [datetime.fromisoformat(start)]
                      for key in _keys(*about)]  # fmt: skip
    db.expire_all()
    return out


def _sealed(db: Session, chosen: Chosen, *, dry_run: bool) -> sealing.Removed:
    """What goes of summarized months: whole days, recordings and sources. On what something was played isn't known
    there, so such a selection takes nothing of them."""
    return sealing.forget(
        db, chosen.user_id, spans=[chosen.whole_days],
        recordings=chosen.recordings, sources=chosen.sources, dry_run=dry_run)  # fmt: skip


def _imports(chosen: Chosen) -> list[uuid.UUID]:
    return [uuid.UUID(s) for s in chosen.sources or () if s not in (keys.NATIVE, keys.IMPORTED)]


def _totals(chosen: Chosen) -> list[Any] | None:
    """Imported play counts that are part of the selection. They are numbers as of a date, without a time or a device:
    they only go with all plays of a recording, of a source or of everything."""
    if not chosen.whole_time or chosen.by_player:
        return None
    model = ImportedPlayStatistic
    where = [model.user_id == chosen.user_id]
    if chosen.before is not None:
        where.append(model.created_at <= chosen.before)
    if chosen.sources is not None:
        where.append(model.source_id.in_(_imports(chosen)))
    if chosen.recordings is not None:
        external = [e for key in chosen.recordings if (e := keys.external_id(key)) is not None]
        where.append(or_(in_values(model.track_id, list(chosen.track_ids)),
                         model.track_id.is_(None) & in_values(model.external_recording_id, external)))  # fmt: skip
    return where


# --- the one way to delete --------------------------------------------------------------------------------------------


def preview(db: Session, user: User, selection: Selection) -> Outcome:
    """What :func:`delete` would take now. Reads only."""
    chosen = resolve(db, user, selection)
    out = Outcome()
    gone = Gone(user_id=user.id, chosen=chosen, dry_run=True)
    state = _state(db, user.id)
    raw = _count_raw(db, chosen)
    removed = sealing.Removed() if chosen.by_player else _sealed(db, chosen, dry_run=True)
    where = _totals(chosen)
    if where is not None:
        out.imported_totals = count_or_delete(db, ImportedPlayStatistic, *where, dry_run=True)
    _told(out, gone, raw, removed)
    _follow(db, gone, out)
    _notes(db, out, chosen, state, removed)
    return out


def delete(db: Session, user: User, selection: Selection, *, confirm: int | None = None) -> Outcome:
    """Delete what was chosen and everything made from it, and record it, so nothing brings it back. ``confirm``: the
    number of plays a preview showed; Conflict when more would go by now. The caller commits."""
    from sonara.services.vault import deletions, protection

    chosen = resolve(db, user, selection)
    what = "Deleting selected listening history" if not selection.plain else (
        "Deleting listening history" + (" since a date" if selection.since is not None else ""))  # fmt: skip
    operation = protection.guard(db, "privacy.delete", actor_id=user.id, origin=protection.current_origin(),
                                 entities=[("user", str(user.id))], summary=what)  # fmt: skip
    sealed_before = state.sealed_before if (state := _state(db, user.id)) is not None else None
    outcome, raw = _carry_out(db, user, chosen)
    if confirm is not None and outcome.events > confirm:
        raise Conflict(CONFIRM, details={"reason": "changed", "events": outcome.events})
    if selection.plain:
        deletions.history_deleted(db, user, since=chosen.since, actor_id=user.id)
    else:
        deletions.selection_deleted(
            db, user, actor_id=user.id,
            subject=chosen.subject(before=utcnow(), sealed_before=sealed_before, ids=raw.ids[:MAX_IDS],
                                   complete=len(raw.ids) <= MAX_IDS, plays=raw.played))  # fmt: skip
    protection.finish(db, operation.id, status="completed")
    return outcome


def again(db: Session, user: User, chosen: Chosen, *, replaced: bool) -> int:
    """Apply a recorded deletion again (``vault/deletions.py``). ``replaced``: the whole database is the backup's; else
    single things came back from one, and summarized months are the ones there are, from which it already went. Returns
    how many rows went."""
    if chosen.before is None:
        raise ValueError("a recorded deletion says when it was")
    outcome, _ = _carry_out(db, user, chosen, sealed=replaced)
    return outcome.events + outcome.imported_totals + sum(int(a["count"]) for a in outcome.also)


def _carry_out(db: Session, user: User, chosen: Chosen, *, sealed: bool = True) -> tuple[Outcome, _Raw]:
    from sonara.services import play_reports
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.privacy import rebuild_track_statistics
    from sonara.services.timemachine import aggregates

    out = Outcome()
    gone = Gone(user_id=user.id, chosen=chosen, before=chosen.before)
    play_reports.lock_person(db, user.id)  # no report of a play arrives in between
    aggregates.lock(db, user.id)  # and no month is counted or summarized
    db.flush()
    state = _state(db, user.id)
    border = state.sealed_before if state is not None else None

    raw = _delete_raw(db, chosen, border)
    removed = sealing.Removed()
    all_of_it = chosen.everything and (chosen.before is None or sealed)
    if sealed and not chosen.by_player:
        removed = _sealed(db, chosen, dry_run=all_of_it)
    if all_of_it:
        aggregates.forget(db, user.id)
    tracks = raw.tracks | removed.tracks
    where = _totals(chosen)
    if where is not None:
        counted = list(db.scalars(select(ImportedPlayStatistic.track_id).where(*where)))
        out.imported_totals = count_or_delete(db, ImportedPlayStatistic, *where, dry_run=False)
        tracks |= {t for t in counted if t is not None}
    changed = play_reports.parts_deleted(db, user.id, raw.links, config.settings(db)) if raw.links else []
    tracks |= {event.track_id for event in changed if event.track_id is not None}
    for edge in raw.edges:
        sealing.session_changed(db, user.id, *edge)

    if chosen.everything and chosen.before is None:
        db.execute(delete_rows(UserTrackStatistics).where(UserTrackStatistics.user_id == user.id))
    else:
        rebuild_track_statistics(db, user.id, tracks)
    if not all_of_it and (raw.days or changed or removed.events):
        spans: list[tuple[date, date]] = [(d, d) for d in raw.days]
        spans += [(d, d) for e in changed for d in [e.started_at.astimezone(UTC).date()]]
        aggregates.invalidate(db, user.id, spans=spans)
        aggregates.clear_changed(db, user.id)
    mark_dirty(db, owner_id=user.id)

    _told(out, gone, raw, removed)
    _follow(db, gone, out)
    _after(db, gone)
    db.flush()
    return out, raw


def _told(out: Outcome, gone: Gone, raw: _Raw, removed: sealing.Removed) -> None:
    out.events = raw.events + removed.events
    out.plays = raw.plays + removed.plays
    out.listened_ms = raw.listened_ms + removed.listened_ms
    out.recordings = raw.songs if not removed.events else None
    out.summarized = removed.events
    out.days(raw.first_day, raw.last_day, removed.first, removed.last)
    gone.events, gone.totals = out.events, out.imported_totals
    gone.tracks, gone.client_event_ids = raw.tracks | removed.tracks, raw.waiting
    zone = ZoneInfo(gone.chosen.tz)
    edges = [m for m in (raw.first, raw.last) if m is not None]
    if removed.first is not None and removed.last is not None:
        edges.append(datetime.combine(removed.first, time.min, tzinfo=zone))
        edges.append(datetime.combine(removed.last, time.max, tzinfo=zone))
    if edges:
        gone.first, gone.last = min(edges).astimezone(UTC), max(edges).astimezone(UTC)


def _follow(db: Session, gone: Gone, out: Outcome) -> None:
    for name, follower in followers().items():
        count = follower.fn(db, gone)
        if follower.one:
            named = follower.one if count == 1 else follower.many
            out.also.append({"code": name, "count": count, "text": f"{count:,} {named}"})


def _after(db: Session, gone: Gone) -> None:
    """Whoever is working on the history now begins again, and nothing stored answers for it any more."""
    from sonara.services.insights import jobs
    from sonara.services.insights.library import snapshots
    from sonara.services.insights.query import engine

    jobs.start_over(db, gone.user_id)
    if gone.events or gone.totals:
        snapshots.plays_deleted(db)  # what the library's numbers say anybody plays
    jobs.forget(db, gone.user_id)
    if not gone.nothing:
        _announced(db, gone)
    engine.forget(gone.user_id)


TOLD_WITHIN = timedelta(days=2)  # what a play reached is announced by then


def _announced(db: Session, gone: Gone) -> None:
    """What was announced of deleted plays is forgotten: of a time, all that was announced of it; else what names the
    chosen music. The rest stays, or it would be announced a second time when it is worked out again."""
    c, model = gone.chosen, InsightsLedgerEntry
    mine = [model.user_id == gone.user_id]
    if gone.before is not None:
        mine.append(model.created_at <= gone.before)
    if c.only_time:
        mine += [model.created_at >= c.since] if c.since is not None else []
        mine += [model.created_at <= c.until + TOLD_WITHIN] if c.until is not None else []
        count_or_delete(db, model, *mine, dry_run=False)
        return
    named = {str(i) for i in (*gone.tracks, *c.track_ids, *c.artists, *c.albums)}
    found = [i for i, subject in db.execute(select(model.id, model.subject_key).where(*mine)) if named & set(_IDS.findall(subject))]  # fmt: skip
    if found:
        count_or_delete(db, model, in_values(model.id, found), dry_run=False)


# --- what stays, in words ----------------------------------------------------------------------------------------------


def _notes(
    db: Session, out: Outcome, chosen: Chosen, state: TimeMachineState | None, removed: sealing.Removed
) -> None:
    def note(code: str, sentence: str, count: int | None = None) -> None:
        out.notes.append({"code": code, "text": sentence, "count": count})

    if state is not None and state.sealed_before is not None:
        edge = state.sealed_before
        zone = ZoneInfo(chosen.tz)
        begins = chosen.since is None or chosen.since.astimezone(zone).date() < edge
        if chosen.by_player and begins:
            kept = _sealed(
                db, replace(chosen, devices=None, clients=None, sessions=None), dry_run=True
            ).events
            if kept:
                note("summarized_stay", f"{kept:,} older plays are summarized: what they were played on and in which "
                     "session isn't kept any more, so they stay. Choose them by time, music or source instead.", kept)  # fmt: skip
        elif begins:
            first, last = chosen.whole_days
            cut = [d for d, at in ((first - timedelta(days=1), chosen.since), (last + timedelta(days=1), chosen.until))
                   if at is not None and d < edge and at.astimezone(zone).time() != time.min]  # fmt: skip
            if cut:
                note("part_of_a_day_stays", "Older plays are summarized per day, so a day that is only partly chosen "
                     "stays: " + " and ".join(str(d) for d in cut) + ".", len(cut))  # fmt: skip
            if removed.blurred:
                note("hours_go", "On days of which only some plays go, the summarized hours and sessions go with them: "
                     "they can't be told apart any more.", removed.blurred)  # fmt: skip
    if _totals(chosen) is None:
        mine = [ImportedPlayStatistic.user_id == chosen.user_id]
        if chosen.recordings is not None:
            mine.append(in_values(ImportedPlayStatistic.track_id, list(chosen.track_ids)))
        if chosen.sources is not None:
            mine.append(ImportedPlayStatistic.source_id.in_(_imports(chosen)))
        totals = count_or_delete(db, ImportedPlayStatistic, *mine, dry_run=True)
        if totals:
            note("totals_stay", f"{totals:,} imported play counts stay: they say how often something was played, not "
                 "when or on what.", totals)  # fmt: skip
    sent = db.scalar(select(func.coalesce(func.sum(ScrobbleAccount.sent_count), 0))
                     .where(ScrobbleAccount.user_id == chosen.user_id))  # fmt: skip
    if sent and out.events:
        note("sent_stay", "Plays that were sent to Last.fm or ListenBrainz stay there: delete them in those services.")  # fmt: skip
    if db.scalar(select(InsightsExport.id).where(InsightsExport.user_id == chosen.user_id).limit(1)):
        note("files_stay", "Files you or others downloaded before can't be taken back.")


# --- the followers of every table that is there already ----------------------------------------------------------------


@on_history_deleted("preference_changes", tables=("preference_changes",),
                    one="change of likes, ratings or playlists", many="changes of likes, ratings and playlists")  # fmt: skip
def _preference_changes(db: Session, gone: Gone) -> int:
    """When something was liked, rated or put into a playlist: of the chosen time, or about the chosen music."""
    from sonara.services import preference_changes

    c = gone.chosen
    if c.by_player or c.sources is not None:
        return 0
    about: dict[str, Collection[uuid.UUID]] | None = None
    if c.recordings is not None:
        about = {"track": c.track_ids, "artist": c.artists, "album": c.albums}
    return preference_changes.history_deleted(db, gone.user_id, since=c.since, until=c.until, before=gone.before,
                                              about=about, dry_run=gone.dry_run)  # fmt: skip


@on_history_deleted("private_sessions", tables=("private_sessions",))
def _private_sessions(db: Session, gone: Gone) -> int:
    from sonara.services import private_sessions

    if gone.chosen.only_time and not gone.dry_run:
        private_sessions.history_deleted(db, gone.user_id, since=gone.chosen.since, until=gone.chosen.until,
                                         now=gone.before)  # fmt: skip
    return 0


@on_history_deleted(
    "video_plays", tables=("video_plays",), one="video you watched", many="videos you watched"
)
def _video_plays(db: Session, gone: Gone) -> int:
    """There is no time per play of a video, only how often and when last: it goes whole or stays."""
    from sonara.services.videos import plays

    c = gone.chosen
    if c.by_player or c.sources is not None:
        return 0
    return plays.forget(db, gone.user_id, since=c.since, until=c.until, before=gone.before,
                        tracks=c.track_ids if c.recordings is not None else None, dry_run=gone.dry_run)  # fmt: skip


@on_history_deleted("scrobbles", tables=("scrobble_queue", "scrobble_accounts"),
                    one="play waiting to be sent to a service", many="plays waiting to be sent to a service")  # fmt: skip
def _scrobbles(db: Session, gone: Gone) -> int:
    from sonara.services import scrobble

    c = gone.chosen
    mine = [ScrobbleItem.kind == "play", ScrobbleItem.account_id.in_(
        select(ScrobbleAccount.id).where(ScrobbleAccount.user_id == gone.user_id))]  # fmt: skip
    if gone.before is not None:
        mine.append(ScrobbleItem.started_at <= gone.before)
    if c.only_time and c.until is None and gone.before is None and not gone.dry_run:
        return scrobble.history_deleted(
            db, gone.user_id, since=c.since
        )  # (and nothing played before is sent later)
    which = []
    if not c.by_player and c.sources is None:
        of_them = [ScrobbleItem.started_at >= c.since] if c.since is not None else []
        of_them += [ScrobbleItem.started_at < c.until] if c.until is not None else []
        of_them += [in_values(ScrobbleItem.track_id, list(c.track_ids))] if c.recordings is not None else []
        return count_or_delete(db, ScrobbleItem, *mine, *of_them, dry_run=gone.dry_run)
    if gone.client_event_ids:
        which.append(in_values(ScrobbleItem.event_id, gone.client_event_ids))
    return count_or_delete(db, ScrobbleItem, *mine, *which, dry_run=gone.dry_run) if which else 0


@on_history_deleted("rewinds", tables=("rewind_reports",), one="Rewind that is made again", many="Rewinds that are made again")  # fmt: skip
def _rewinds(db: Session, gone: Gone) -> int:
    from sonara.services.rewind import report

    if gone.nothing:
        return 0
    c = gone.chosen
    since, until = (c.since, c.until) if c.only_time else (gone.first, gone.last)
    return report.history_deleted(db, gone.user_id, since=since, until=until, before=gone.before,
                                  partly=not c.only_time, dry_run=gone.dry_run)  # fmt: skip


@on_history_deleted("quizzes", tables=("rewind_quizzes",), one="Rewind quiz", many="Rewind quizzes")
def _quizzes(db: Session, gone: Gone) -> int:
    from sonara.services.rewind import quiz

    if gone.nothing:
        return 0
    return quiz.history_deleted(db, gone.user_id, since=gone.since, before=gone.before, dry_run=gone.dry_run)


@on_history_deleted("timemachine_shares", tables=("timemachine_shares",),
                    one="share of Time Machine", many="shares of Time Machine")  # fmt: skip
def _timemachine_shares(db: Session, gone: Gone) -> int:
    from sonara.services.timemachine import shares

    if gone.nothing:
        return 0
    return shares.history_deleted(
        db, gone.user_id, since=gone.since, before=gone.before, dry_run=gone.dry_run
    )


@on_history_deleted("milestones", tables=("timemachine_milestones", "timemachine_forgotten", "timemachine_missing",
                                          "timemachine_runs", "timemachine_comparisons", "timemachine_eras",
                                          "timemachine_era_analyses"),
                    one="milestone, worked out again", many="milestones, worked out again")  # fmt: skip
def _timemachine(db: Session, gone: Gone) -> int:
    """What Time Machine worked out from the history. Memories and life chapters are the person's own and stay."""
    from sonara.services.timemachine import privacy as timemachine_privacy

    if gone.nothing:
        return 0
    if gone.dry_run:
        mine = [TimeMachineMilestone.user_id == gone.user_id]
        if gone.since is not None:
            mine.append(TimeMachineMilestone.occurred_at >= gone.since)
        return count_or_delete(db, TimeMachineMilestone, *mine, dry_run=True)
    since = gone.since if not gone.chosen.everything else None
    return timemachine_privacy.history_deleted(db, gone.user_id, since=since)["milestones"]


@on_history_deleted("blends", tables=("blend_taste_profiles", "blend_compatibility", "blend_influence", "blend_recaps",
                                      "blend_challenges"),
                    one="Blend whose playlist is made again", many="Blends whose playlists are made again")  # fmt: skip
def _blends(db: Session, gone: Gone) -> int:
    from sonara.services.blend import privacy as blend_privacy
    from sonara.services.blend import vault as blend_vault

    if gone.nothing:
        return 0
    count = count_or_delete(db, BlendMember, BlendMember.user_id == gone.user_id, BlendMember.status == "active",
                            dry_run=True)  # fmt: skip
    if not gone.dry_run:
        blend_privacy.history_deleted(db, gone.user_id, since=gone.since)
        if gone.before is not None:
            blend_vault.forget_influence(db, gone.user_id, since=gone.since, before=gone.before)
    return count


# Discover's sections that say nothing about what is played, and Time Machine's notifications that do
DECIDED = ("original_recordings", "alternative_versions")
ABOUT_PLAYS = ("memories_today", "anniversary")


@on_history_deleted("suggestions", tables=("discovery_candidates",),
                    one="suggestion in Discover, worked out again", many="suggestions in Discover, worked out again")  # fmt: skip
def _suggestions(db: Session, gone: Gone) -> int:
    """Discover says why it suggests something ("an artist you play often"): these are worked out again without the deleted
    plays."""
    if gone.nothing:
        return 0
    where = [DiscoveryCandidate.user_id == gone.user_id, DiscoveryCandidate.section.not_in(DECIDED)]
    if gone.before is not None:
        where.append(DiscoveryCandidate.generated_at <= gone.before)
    count = count_or_delete(db, DiscoveryCandidate, *where, dry_run=gone.dry_run)
    if count and not gone.dry_run and gone.before is None:
        from sonara.services.external_discovery import engine as discover

        user = db.get(User, gone.user_id)
        if user is not None and discover.config(db).enabled and discover.preferences(db, user).enabled:
            discover.request(db, user)
    return count


@on_history_deleted("recommendations", tables=("recommendation_offers", "recommendation_offer_days"),
                    one="recommendation made to you", many="recommendations made to you")  # fmt: skip
def _recommendations(db: Session, gone: Gone) -> int:
    """What Sonara recommended in the chosen time, or of the chosen music."""
    from sonara.services.insights.discovery import offers

    c = gone.chosen
    if c.by_player or c.sources is not None:
        return 0
    about = None if c.recordings is None else {*c.recordings, *(f"a:{artist}" for artist in c.artists)}
    return offers.history_deleted(db, gone.user_id, since=c.since, until=c.until, before=gone.before, about=about,
                                  dry_run=gone.dry_run)  # fmt: skip


@on_history_deleted("notices", tables=("notifications", "timemachine_ledger"),
                    one="notification about your listening", many="notifications about your listening")  # fmt: skip
def _notices(db: Session, gone: Gone) -> int:
    """Time Machine's "you played music on this date in three earlier years": those sent since the first deleted play, and one
    that waits for the end of the quiet hours. (Insights' and Rewind's say nothing about what was played.)"""
    if gone.nothing:
        return 0
    when = [Notification.created_at >= gone.since] if gone.since is not None else []
    if gone.before is not None:
        when.append(Notification.created_at <= gone.before)
    count = count_or_delete(db, Notification, Notification.user_id == gone.user_id, Notification.category == "timemachine",
                            Notification.data["event"].astext.in_(ABOUT_PLAYS), *when, dry_run=gone.dry_run)  # fmt: skip
    if not gone.dry_run:
        db.execute(
            update(TimeMachineLedger)
            .where(TimeMachineLedger.user_id == gone.user_id, TimeMachineLedger.kind.in_(ABOUT_PLAYS),
                   TimeMachineLedger.notification.is_not(None))
            .values(due_at=None, notification=None)
        )  # fmt: skip
    return count


# --- Insights' own -------------------------------------------------------------------------------------------------------

ABOUT_OTHER_THINGS = (
    "library",
    "administrative",
)  # exports and runs that say nothing about a person's listening


def _made_since(model: Any, gone: Gone) -> list[Any]:
    """Rows of the person made after the first deleted play: earlier ones can't know of it."""
    where = [model.user_id == gone.user_id]
    if gone.since is not None:
        where.append(model.created_at >= gone.since)
    if gone.before is not None:
        where.append(model.created_at <= gone.before)
    return where


def _time(gone: Gone) -> tuple[datetime | None, datetime | None]:
    """From when to when the deleted plays were: what is asked of things that say which days they were counted from."""
    if gone.chosen.only_time:
        return gone.chosen.since, gone.chosen.until
    return (None, None) if gone.totals else (gone.first, gone.last)


@on_history_deleted("report_runs", tables=("insights_report_runs",), one="finished report that loses these numbers",
                    many="finished reports that lose these numbers")  # fmt: skip
def _report_runs(db: Session, gone: Gone) -> int:
    """Finished reports say what was played, also those that were kept: what they counted from the deleted days goes. One
    that is being made begins again."""
    from sonara.services.insights import outside, report_runs

    if gone.nothing:
        return 0
    first, last = outside.days_around(*_time(gone))
    return report_runs.history_deleted(db, gone.user_id, first=first, last=last, since=gone.since, before=gone.before,
                                       dry_run=gone.dry_run)  # fmt: skip


@on_history_deleted("exports", tables=("insights_exports",), one="file you made in Insights", many="files you made in Insights")  # fmt: skip
def _exports(db: Session, gone: Gone) -> int:
    if gone.nothing:
        return 0
    return _drop_exports(db, *_made_since(InsightsExport, gone), InsightsExport.kind.not_in(ABOUT_OTHER_THINGS),
                         InsightsExport.status.not_in(("queued", "running")), dry_run=gone.dry_run)  # fmt: skip


def _drop_exports(db: Session, *where: Any, dry_run: bool) -> int:
    from sonara.services.insights import exports
    from sonara.worker import dispatch

    ids = list(db.scalars(select(InsightsExport.id).where(*where)))
    if ids and not dry_run:
        db.execute(delete_rows(InsightsExport).where(in_values(InsightsExport.id, ids))
                   .execution_options(synchronize_session=False))  # fmt: skip
        dispatch.after_commit(db, lambda: exports.clear_files(ids))
    return len(ids)


def _frozen(db: Session, gone: Gone, which: str, model: Any) -> int:
    """How many copies with numbers of those days there are (the last follower of these, :func:`_outside`, takes them)."""
    from sonara.services.insights import outside

    if gone.nothing:
        return 0
    since, until = _time(gone)
    where = outside.frozen_from(gone.user_id, since=since, until=until, before=gone.before)[which]
    return count_or_delete(db, model, *where, dry_run=True)


@on_history_deleted("shares", tables=("insights_shares",), one="thing you shared from Insights", many="things you shared from Insights")  # fmt: skip
def _shares(db: Session, gone: Gone) -> int:
    """What was shared is a copy with numbers in it: the share ends and the copy goes. A setup has no numbers."""
    return _frozen(db, gone, "shares", InsightsShare)


@on_history_deleted("links", tables=("insights_links",), one="link with a copy of your statistics", many="links with a copy of your statistics")  # fmt: skip
def _links(db: Session, gone: Gone) -> int:
    """Links that show a copy end. A link that shows what is there now goes on, with what is left."""
    return _frozen(db, gone, "links", InsightsLink)


@on_history_deleted("cards", tables=("insights_cards",), one="card you kept", many="cards you kept")
def _cards(db: Session, gone: Gone) -> int:
    return _frozen(db, gone, "cards", InsightsCard)


@on_history_deleted("achievements", tables=("insights_achievements", "insights_achievement_states"),
                    one="achievement from that time", many="achievements from that time")  # fmt: skip
def _achievements(db: Session, gone: Gone) -> int:
    """What was reached then may rest on the deleted plays: it goes at once, and all of them are worked out again."""
    from sonara.services.insights import outside

    if gone.nothing:
        return 0
    first, last = outside.days_around(*_time(gone))
    mine = [InsightsAchievement.user_id == gone.user_id]
    if first is not None:
        mine.append(InsightsAchievement.reached_on >= first)
    if last is not None:
        mine.append(InsightsAchievement.reached_on <= last)
    return count_or_delete(db, InsightsAchievement, *mine, dry_run=True)


@on_history_deleted("outside", tables=())
def _outside(db: Session, gone: Gone) -> int:
    """Takes back what the followers above have counted: shares, links, what others read of a report, cards, achievements."""
    from sonara.services.insights import outside

    if not gone.nothing and not gone.dry_run:
        since, until = _time(gone)
        outside.history_deleted(db, gone.user_id, since=since, until=until, before=gone.before)
    return 0


@on_history_deleted("extensions", tables=("insights_extension_results",))
def _extension_results(db: Session, gone: Gone) -> int:
    """What modules said about the person goes whole, also an answer that is on its way: they are asked again."""
    from sonara.services.insights import extensions

    return 0 if gone.dry_run else extensions.forget(db, gone.user_id)


@on_history_deleted("checks", tables=("insights_checks",))
def _check_results(db: Session, gone: Gone) -> int:
    """What the checks of the listening data found names days and plays: they run again."""
    from sonara.models import InsightsCheck

    if not gone.dry_run and not gone.nothing:
        where = [InsightsCheck.user_id == gone.user_id]
        if gone.before is not None:
            where.append(InsightsCheck.checked_at <= gone.before)
        count_or_delete(db, InsightsCheck, *where, dry_run=False)
    return 0


# What deleting history goes through itself, without a follower
CORE = ("listening_events", "imported_play_statistics", "user_track_statistics", "listening_hours", "listening_sessions",
        "timemachine_days", "timemachine_months", "timemachine_state", "timemachine_dirty", "insights_jobs",
        "insights_ledger")  # fmt: skip


# --- an account that goes ------------------------------------------------------------------------------------------------


def account_deleted(db: Session, user_id: uuid.UUID, *, plays: bool = True) -> None:
    """Somebody's account is being deleted, in that transaction and before the row goes. Their rows go with it; this is what
    they don't reach: files on the disk, the schedules of their reports, answers that are kept for a while, and what the
    library's numbers say anybody plays (``plays`` False: not worth counting again, for a guest of the demo)."""
    from sonara.services.insights import report_schedule
    from sonara.services.insights.library import snapshots
    from sonara.services.insights.query import engine

    _drop_exports(db, InsightsExport.user_id == user_id, dry_run=False)
    for report_id in db.scalars(select(InsightsReport.id).where(InsightsReport.user_id == user_id)).all():
        report_schedule.remove(db, report_id)
    engine.forget(user_id)
    if plays:
        snapshots.plays_deleted(db)


# --- everything Insights has of somebody -------------------------------------------------------------------------------

AnalyticsFollower = Callable[[Session, uuid.UUID, datetime | None, bool], int]
_analytics: dict[str, tuple[AnalyticsFollower, tuple[str, ...], str, str]] = {}


def on_analytics_deleted(name: str, *, tables: Iterable[str], one: str = "", many: str = "") -> Callable[[AnalyticsFollower], AnalyticsFollower]:  # fmt: skip
    """Decorator: ``fn(db, user_id, before, dry_run) -> count`` deletes what Insights keeps for a person in ``tables``
    ("Delete all my analytics"). ``before`` is set when the deletion is applied again after a restore: only what was there
    then goes."""

    def add(fn: AnalyticsFollower) -> AnalyticsFollower:
        _analytics[name] = (fn, tuple(tables), one, many)
        return fn

    return add


def analytics_followers() -> dict[str, tuple[AnalyticsFollower, tuple[str, ...], str, str]]:
    from sonara.services.insights.jobs import load_modules

    load_modules()
    return dict(_analytics)


# what a person built: it holds no listening, and only goes when they say so
SETUP = (InsightsDashboard, InsightsReport, InsightsFilter, InsightsCardDesign)


@dataclass
class Analytics:
    """What "Delete all my analytics" takes (``also``) and what stays (``notes``)."""

    also: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)


def preview_analytics(db: Session, user: User, *, dashboards: bool = False) -> Analytics:
    return _analytics_gone(db, user, dashboards=dashboards, before=None, dry_run=True)


def delete_analytics(db: Session, user: User, *, dashboards: bool = False) -> Analytics:
    """Delete what Insights worked out, stored and published for a person: finished reports, files, shares, links, cards,
    also those on other websites, the public page, achievements, what was recommended and what became of it, answers of
    modules, stored answers and their Insights preferences. ``dashboards``: also what they built (:data:`SETUP`). The listening history, and the
    sums per day and month that Statistics, Rewind and Time Machine read, stay: ``DELETE /me/history`` is for those."""
    from sonara.services.vault import deletions, protection

    operation = protection.guard(db, "privacy.delete", actor_id=user.id, origin=protection.current_origin(),
                                 entities=[("user", str(user.id))], summary="Deleting Insights data")  # fmt: skip
    out = _analytics_gone(db, user, dashboards=dashboards, before=None, dry_run=False)
    deletions.insights_data_deleted(db, user, dashboards=dashboards, actor_id=user.id)
    protection.finish(db, operation.id, status="completed")
    return out


def analytics_again(db: Session, user: User, *, dashboards: bool, before: datetime, replaced: bool) -> int:
    """Apply a recorded deletion again after a restore. Only when the whole database is the backup's (``replaced``) are
    the preferences the old ones; else they are what the person has chosen since."""
    out = _analytics_gone(db, user, dashboards=dashboards, before=before, dry_run=False, preferences=replaced)
    return sum(a["count"] for a in out.also)


def _analytics_gone(
    db: Session,
    user: User,
    *,
    dashboards: bool,
    before: datetime | None,
    dry_run: bool,
    preferences: bool = True,
) -> Analytics:
    from sonara.services.insights import jobs
    from sonara.services.insights import vault as insights_vault
    from sonara.services.insights.query import engine

    out = Analytics()

    def counted(code: str, count: int, one: str, many: str) -> None:
        out.also.append({"code": code, "count": count, "text": f"{count:,} {one if count == 1 else many}"})

    if not dry_run:  # what is being made now would be stored after this
        for job in db.scalars(select(InsightsJob).where(InsightsJob.user_id == user.id,
                                                        InsightsJob.status.in_(("queued", "running", "waiting")))):  # fmt: skip
            jobs.cancel(db, job)
    for name, (fn, _, one, many) in analytics_followers().items():
        count = fn(db, user.id, before, dry_run)
        if one:
            counted(name, count, one, many)
    setups = 0
    for model in SETUP:
        where = [model.user_id == user.id]
        if before is not None:
            where.append(model.created_at <= before)
        setups += count_or_delete(db, model, *where, dry_run=True)
        if dashboards and not dry_run:
            _drop_setup(db, model, where)
    if dashboards and not dry_run:
        insights_vault.forget_bin(db, user.id, before)
    if dashboards:
        counted("dashboards", setups, "dashboard, report, saved filter or card design",
                "dashboards, reports, saved filters and card designs")  # fmt: skip
    elif setups:
        out.notes.append({"code": "dashboards_stay", "count": setups,
                          "text": "Your dashboards, reports, saved filters and card designs stay: they hold no listening data."})  # fmt: skip
    out.notes.append({"code": "history_stays", "count": None,
                      "text": "Your listening history and the numbers in Statistics, Rewind and Time Machine stay."})  # fmt: skip
    if not dry_run:
        if preferences:
            _forget_preferences(db, user.id)
        engine.forget(user.id)
        db.flush()
    return out


def _drop_setup(db: Session, model: Any, where: list[Any]) -> None:
    """For good, not into the recycle bin: they said everything. Schedules of reports go with them."""
    from sonara.services.insights import report_schedule

    for row in db.scalars(select(model).where(*where)).all():
        if model is InsightsReport:
            report_schedule.remove(db, row.id)
        db.delete(row)
    db.flush()


KEPT_PREFERENCES = (
    "enabled",
    "achievements",
    "record_outcomes",
    "diagnostics",
    "device_names",
    "taste_since",
)


def _forget_preferences(db: Session, user_id: uuid.UUID) -> None:
    """Their Insights preferences go back to the defaults, except for what says what may be kept or used: nobody is
    recorded again because they cleaned up, and a taste that began anew doesn't get its old plays back."""
    from sonara.services.insights import preferences

    row = db.get(UserPreferences, user_id)
    if row is None or preferences.KEY not in (row.preferences or {}):
        return
    current = preferences.get(db, user_id).model_dump(mode="json")
    kept = {k: current[k] for k in KEPT_PREFERENCES if k in current}  # fmt: skip
    row.preferences = {**(row.preferences or {}), preferences.KEY: kept}


def _by(model: Any, user_id: uuid.UUID, before: datetime | None) -> list[Any]:
    where = [model.user_id == user_id]
    if before is not None:
        where.append(model.created_at <= before)
    return where


@on_analytics_deleted(
    "report_runs", tables=("insights_report_runs",), one="finished report", many="finished reports"
)
def _all_runs(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    return count_or_delete(db, InsightsReportRun, *_by(InsightsReportRun, user_id, before), dry_run=dry_run)


@on_analytics_deleted("exports", tables=("insights_exports",), one="file", many="files")
def _all_exports(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    return _drop_exports(db, *_by(InsightsExport, user_id, before), dry_run=dry_run)


@on_analytics_deleted(
    "shares", tables=("insights_shares", "insights_share_recipients"), one="share", many="shares"
)
def _all_shares(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    return count_or_delete(db, InsightsShare, *_by(InsightsShare, user_id, before), dry_run=dry_run)


@on_analytics_deleted("links", tables=("insights_links",), one="public link", many="public links")
def _all_links(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    return count_or_delete(db, InsightsLink, *_by(InsightsLink, user_id, before), dry_run=dry_run)


@on_analytics_deleted("cards", tables=("insights_cards",), one="card", many="cards")
def _all_cards(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    return count_or_delete(db, InsightsCard, *_by(InsightsCard, user_id, before), dry_run=dry_run)


@on_analytics_deleted("embeds", tables=("widget_tokens",), one="card on another website", many="cards on other websites")  # fmt: skip
def _all_embeds(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    """Now Playing widgets aren't statistics: they stay."""
    from sonara.services.insights import embeds

    where = [*_by(WidgetToken, user_id, before), WidgetToken.kind == embeds.KIND]
    return count_or_delete(db, WidgetToken, *where, dry_run=dry_run)


@on_analytics_deleted("profile", tables=("insights_profiles",), one="public page", many="public pages")
def _profile(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    where = [InsightsProfile.user_id == user_id]
    if before is not None:
        where.append(InsightsProfile.updated_at <= before)
    return count_or_delete(db, InsightsProfile, *where, dry_run=dry_run)


@on_analytics_deleted("achievements", tables=("insights_achievements", "insights_achievement_states"),
                      one="achievement", many="achievements")  # fmt: skip
def _all_achievements(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    """They are worked out from the history, so they come back once new plays are counted, unless they are turned off."""
    if not dry_run:
        count_or_delete(
            db, InsightsAchievementState, InsightsAchievementState.user_id == user_id, dry_run=False
        )
    return count_or_delete(
        db, InsightsAchievement, *_by(InsightsAchievement, user_id, before), dry_run=dry_run
    )


@on_analytics_deleted("extensions", tables=("insights_extension_results",), one="answer of a module", many="answers of modules")  # fmt: skip
def _all_extension_results(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    where = [InsightsExtensionResult.user_id == user_id]
    if before is not None:
        where.append(InsightsExtensionResult.computed_at <= before)
    return count_or_delete(db, InsightsExtensionResult, *where, dry_run=dry_run)


@on_analytics_deleted("recommendations", tables=("recommendation_offers", "recommendation_offer_days"),
                      one="recommendation made to you", many="recommendations made to you")  # fmt: skip
def _all_recommendations(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    """What Sonara recommended, with the sums per day of what became of it."""
    from sonara.services.insights.discovery import offers

    return offers.history_deleted(db, user_id, before=before, dry_run=dry_run)


@on_analytics_deleted("ledger", tables=("insights_ledger", "insights_jobs", "insights_checks"))
def _bookkeeping(db: Session, user_id: uuid.UUID, before: datetime | None, dry_run: bool) -> int:
    """What was announced already, finished jobs with their results, what checks found."""
    from sonara.models import InsightsCheck

    if dry_run:
        return 0
    count_or_delete(db, InsightsLedgerEntry, *_by(InsightsLedgerEntry, user_id, before), dry_run=False)
    count_or_delete(db, InsightsJob, *_by(InsightsJob, user_id, before),
                    InsightsJob.status.in_(("completed", "failed", "cancelled")), dry_run=False)  # fmt: skip
    count_or_delete(db, InsightsCheck, InsightsCheck.user_id == user_id, dry_run=False)
    return 0
