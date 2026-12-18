"""Listening history (builder MH; decisions §10, spec §54.22-54.25): streaming pages of ``ListenRecord`` → identity
→ dedupe → bulk insert into ``listening_events`` with the provenance columns and ``listening_event_sources``
(``on_conflict_do_nothing``), never ``playback.record_event``, no hooks per event, durations never fabricated.
MH registers ``history``.

:func:`client_event_id` is the shared rule for imported events' ``client_event_id`` (decisions §10), implemented here
so every builder (bundles too) computes the same value.

How a batch is written (:func:`write_listens`, at most ``migration.batch_size`` records, in the engine's savepoint):

1. ``SkippedItem`` s (episodes, "now playing" entries…) count as skipped; impossible times (before 1970, more than a
   day ahead) are item failures; a play listed twice in one batch is written once.
2. Plays already imported from this source (their ``client_event_id`` or a provenance row) are skipped: re-running a
   migration never adds a play twice. An earlier unmatched play whose recording now resolves is linked to its track.
3. The rest are resolved through ``identity.resolve`` once per distinct recording (unavailable until identity
   matching is built: every play is then kept unmatched, with its names and a reference recording when references
   are built, never a guessed match). A single close match that nothing corroborates (a Spotify history names no
   lengths) keeps the mapping state ``review``, but when the catalog resolves its reference recording to that same
   library track, the reference records it and the plays are linked at the end of the pass (:func:`_library_has`).
   When a source is kept in sync, plays the person deleted here are left out (:func:`_not_deleted`), and as many plays of
   a recording as a summarized day already counts are taken to be those (:func:`_not_summarized`).
4. :func:`dedupe.find` looks for the same play from another source (or played in Sonara): a one-to-one match gets a
   provenance row on the existing event instead of a new event (``merged``); an ambiguous one is kept separate, and
   with the plan's ``ambiguous: review`` option also put in the review queue. With ``already_contains`` naming
   sources, plays inside the period those sources already cover are never added (only merged).
5. New events are inserted in bulk with ``origin='migration'``, the source and job, the time precision, the device
   label, and the played time only when the source said it (``played_ms`` 0 and ``duration_source='unknown'``
   otherwise). ``counted`` is the source's answer (scrobbles and listens are plays), else Sonara's rule
   (``playback._threshold``) on the played time, else true (a history entry is a play). Nothing is emitted per event;
   the engine emits one ``migration.records_imported`` per batch.

At the end of a person's pass (:func:`finish`) their per-track statistics are rebuilt once for the tracks the job
touched (chunked, ``privacy.rebuild_track_statistics``), stored Rewind reports whose period the imported plays
overlap are marked stale, and their smart playlists refresh.
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from sonara.core.ids import uuid7
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    ListeningEvent,
    ListeningEventSource,
    MigrationJob,
    MigrationJournalEntry,
    MigrationSource,
    TimeMachineMonth,
    TimeMachineState,
    Track,
    User,
)
from sonara.services import play_reports
from sonara.services.insights import config as insights_config
from sonara.services.insights import selection
from sonara.services.migrate import context as mctx
from sonara.services.migrate import dedupe
from sonara.services.migrate.adapters.base import CategoryEstimate
from sonara.services.migrate.adapters.history_common import SkippedItem
from sonara.services.migrate.base import NotSupported, SourceUnreachable, UnreadableFile
from sonara.services.migrate.engine import (
    BatchResult,
    PreviewContext,
    RollbackOutcome,
    StageContext,
    WaitFor,
    register_category,
)
from sonara.services.migrate.records import ListenRecord, TrackRecord
from sonara.services.timemachine import aggregates as timemachine_aggregates
from sonara.services.timemachine import keys as rkeys
from sonara.services.timemachine import sealing

INSERT_CHUNK = 1000
DELETE_CHUNK = 5000
SAMPLE_SIZE = 1000
SAMPLE_PAGES = 5
FUTURE_SLACK = timedelta(days=1)
EARLIEST = datetime(1970, 1, 1, tzinfo=UTC)
MAX_ALREADY_CONTAINS = 20
SNAPSHOT_MAX = 500
DEVICE_MAX = 120


def client_event_id(source_id: uuid.UUID, source_event_id: str) -> str:
    """``mig:`` + the first 40 hex characters of sha256(source id + source event id): the idempotency key of an
    imported listening event (``listening_events.client_event_id``)."""
    digest = hashlib.sha256(f"{source_id}{source_event_id}".encode()).hexdigest()
    return f"mig:{digest[:40]}"


# --- plan options -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HistoryOptions:
    """``plan.categories.history.options`` (documented in docs/API.md): ``dedupe_seconds`` (0-3600; default the
    ``migration.history_dedupe_seconds`` setting), ``ambiguous`` (``separate`` | ``review``), ``already_contains``
    (ids of the person's other migration sources whose history this source also holds) and ``review_unmatched``
    (put plays whose recording isn't in the library in the review queue, one item per recording)."""

    dedupe_seconds: int
    ambiguous: str = "separate"
    already_contains: tuple[uuid.UUID, ...] = ()
    review_unmatched: bool = False


def parse_options(raw: dict[str, Any] | None, default_seconds: int) -> tuple[HistoryOptions, list[str]]:
    """The history options of a plan (tolerant: what doesn't validate falls back to its default, with a warning)."""
    data = dict((raw or {}).get("options") or {}) if isinstance(raw, dict) else {}
    warnings: list[str] = []
    seconds = default_seconds
    if "dedupe_seconds" in data:
        value = data["dedupe_seconds"]
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 3600:
            seconds = value
        else:
            warnings.append(
                "The duplicate tolerance must be 0 to 3,600 seconds; the server's setting is used."
            )
    ambiguous = data.get("ambiguous", "separate")
    if ambiguous not in ("separate", "review"):
        warnings.append("Ambiguous duplicates are kept separate (unknown choice).")
        ambiguous = "separate"
    contains: list[uuid.UUID] = []
    for item in list(data.get("already_contains") or [])[:MAX_ALREADY_CONTAINS]:
        try:
            contains.append(uuid.UUID(str(item)))
        except ValueError:
            warnings.append("An unknown source in “already contains” is ignored.")
    return HistoryOptions(dedupe_seconds=seconds, ambiguous=str(ambiguous), already_contains=tuple(dict.fromkeys(contains)),
                          review_unmatched=bool(data.get("review_unmatched", False))), warnings  # fmt: skip


def _valid_contained(db: Session, source: MigrationSource,
                     wanted: Sequence[uuid.UUID]) -> tuple[list[uuid.UUID], list[str]]:  # fmt: skip
    """The ``already_contains`` sources that exist (and aren't this source). Only the person's own plays from them
    are ever looked at."""
    if not wanted:
        return [], []
    ids = [w for w in wanted if w != source.id]
    known = (
        set(db.scalars(select(MigrationSource.id).where(in_values(MigrationSource.id, ids))))
        if ids
        else set()
    )
    usable: list[uuid.UUID] = []
    warnings: list[str] = []
    for source_id in ids:
        if source_id not in known:
            warnings.append("A source named in “already contains” no longer exists; it's ignored.")
            continue
        usable.append(source_id)
    if len(ids) != len(wanted):
        warnings.append("A source can't already contain itself; that choice is ignored.")
    return usable, warnings


_COVERAGE_CACHE: dict[tuple[uuid.UUID, uuid.UUID, uuid.UUID], tuple[datetime, datetime] | None] = {}


def _coverage(db: Session, job_id: uuid.UUID, user_id: uuid.UUID,
              source_id: uuid.UUID) -> tuple[datetime, datetime] | None:  # fmt: skip
    """The period a source's imported plays of a person cover (first to last), once per job."""
    key = (job_id, user_id, source_id)
    if key not in _COVERAGE_CACHE:
        if len(_COVERAGE_CACHE) > 1000:
            _COVERAGE_CACHE.clear()
        row = db.execute(
            select(func.min(ListeningEvent.started_at), func.max(ListeningEvent.started_at))
            .join(ListeningEventSource, ListeningEventSource.event_id == ListeningEvent.id)
            .where(ListeningEventSource.source_id == source_id, ListeningEvent.user_id == user_id)
        ).one()
        _COVERAGE_CACHE[key] = (row[0], row[1]) if row[0] is not None else None
    return _COVERAGE_CACHE[key]


# --- writing --------------------------------------------------------------------------------------------------------


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _snapshot(value: str | None) -> str | None:
    return value[:SNAPSHOT_MAX] if value else None


def _resolve(ctx: StageContext, tracks: list[TrackRecord]) -> list[Any]:
    """MI's identity resolution, once per distinct recording; ``None`` per record while it isn't built."""
    from sonara.services.migrate import identity

    if not tracks:
        return []
    try:
        return list(identity.resolve(ctx.db, ctx.source, tracks, source_user_id=ctx.scope.source_user_id,
                                     job=ctx.job))  # fmt: skip
    except NotSupported:
        return [None] * len(tracks)


def _reference(db: Session, track: TrackRecord, state: dict[str, bool]) -> uuid.UUID | None:
    """A reference recording for an unmatched play (None while references aren't built)."""
    if state.get("references_unavailable"):
        return None
    from sonara.services.migrate import references

    try:
        return references.reference_recording(db, track)
    except NotSupported:
        state["references_unavailable"] = True
        return None


def _counted(db: Session, record: ListenRecord, played: int | None, duration: int | None) -> bool:
    """Whether the source's entry is a play: as it says, else by the same threshold as Sonara's own plays."""
    if record.counted is not None:
        return bool(record.counted)
    if played is None:
        return True  # a history entry without a played time is a play (the source listed it as one)
    return play_reports.counts_as_play(db, played, duration)


@dataclass(slots=True)
class _Item:
    record: ListenRecord
    cid: str
    started_at: datetime
    key: str  # the recording's source id
    track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    resolved: bool = False
    mapping_id: uuid.UUID | None = None  # the recording's mapping (review decisions go there)

    # dedupe.Listen protocol
    @property
    def title(self) -> str | None:
        return self.record.track.title

    @property
    def artists(self) -> list[str]:
        return list(self.record.track.artists or [])

    @property
    def played_ms(self) -> int | None:
        return self.record.played_ms

    @property
    def time_precision(self) -> str:
        return self.record.time_precision or "second"


def _checked(records: Iterable[Any], result: BatchResult, now: datetime, source_id: uuid.UUID) -> list[_Item]:
    items: list[_Item] = []
    seen: set[str] = set()
    for number, record in enumerate(records, start=1):
        if isinstance(record, SkippedItem):
            result.skipped += 1
            continue
        if not isinstance(record, ListenRecord):
            result.fail(f"#{number}", "Not a listening history record.", type(record).__name__)
            continue
        key = str(record.source_event_id or "")[:255]
        if not key:
            result.fail(f"#{number}", "The play has no id at its source.", "ListenRecord")
            continue
        started = _aware(record.started_at) if isinstance(record.started_at, datetime) else None
        if started is None or started < EARLIEST or started > now + FUTURE_SLACK:
            result.fail(key, "The play's time is impossible (before 1970 or in the future).", "ListenRecord")
            continue
        if record.played_ms is not None and record.played_ms < 0:
            result.fail(key, "The played time is negative.", "ListenRecord")
            continue
        cid = client_event_id(source_id, key)
        if cid in seen:
            result.skipped += 1  # listed twice in one batch (overlapping pages of a source)
            continue
        seen.add(cid)
        items.append(_Item(record=record, cid=cid, started_at=started.astimezone(UTC),
                           key=record.track.source_id or ""))  # fmt: skip
    return items


def _already(db: Session, user_id: uuid.UUID, source_id: uuid.UUID,
             items: list[_Item]) -> dict[str, tuple[uuid.UUID, uuid.UUID | None]]:  # fmt: skip
    """Plays of this batch already imported: client event id -> (event id, track id)."""
    found: dict[str, tuple[uuid.UUID, uuid.UUID | None]] = {}
    cids = [i.cid for i in items]
    for row in db.execute(select(ListeningEvent.client_event_id, ListeningEvent.id, ListeningEvent.track_id)
                          .where(ListeningEvent.user_id == user_id, in_values(ListeningEvent.client_event_id, cids))):  # fmt: skip
        found[row[0]] = (row[1], row[2])
    by_key = {i.record.source_event_id[:255]: i.cid for i in items if i.cid not in found}
    if by_key:
        rows = db.execute(
            select(ListeningEventSource.source_event_id, ListeningEvent.id, ListeningEvent.track_id)
            .join(ListeningEvent, ListeningEvent.id == ListeningEventSource.event_id)
            .where(ListeningEventSource.source_id == source_id, ListeningEvent.user_id == user_id,
                   in_values(ListeningEventSource.source_event_id, list(by_key)))
        )  # fmt: skip
        for row in rows:
            found[by_key[row[0]]] = (row[1], row[2])
    return found


def write_listens(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Insert a batch of ``ListenRecord`` s for ``ctx.scope.user_id`` (see the module docstring)."""
    db, source, job = ctx.db, ctx.source, ctx.job
    result = BatchResult()
    user_id = ctx.user_id
    if user_id is None:
        for number, record in enumerate(records, start=1):
            result.fail(
                _key(record, number), "No Sonara account to import this history into.", "ListenRecord"
            )
        return result
    user = db.get(User, user_id)
    if user is None or not user.history_enabled:
        result.skipped += len(records)
        result.fail("history", "Listening history is turned off for this account; nothing was imported.")
        return result
    options, _ = parse_options(ctx.options, int(ctx.settings.history_dedupe_seconds))
    items = _checked(records, result, utcnow(), source.id)
    if not items:
        return result
    with mctx.historical():
        already = _already(db, user_id, source.id, items)
        fresh = [i for i in items if i.cid not in already]
        relink = [i for i in items if i.cid in already and already[i.cid][1] is None]
        result.skipped += len(items) - len(fresh)
        _match(ctx, fresh + relink, options)
        relinked = _relink(db, user_id, relink, already)
        if relink:  # Phase 41: Time Machine reads these months raw until its rollups are rebuilt
            timemachine_aggregates.invalidate_at(db, user_id, [i.started_at for i in relink], queue_job=False)
        there = len(fresh)
        fresh = _not_summarized(ctx, user_id, _not_deleted(ctx, user_id, fresh, options))
        result.skipped += there - len(fresh)
        result.matched += sum(1 for i in fresh if i.track_id is not None) + relinked
        if not fresh:
            return result
        new, merges, ambiguous = _dedupe(ctx, user_id, fresh, options, result)
        _merge(db, source.id, job.id, merges)
        result.merged += len(merges)
        result.duplicates_prevented += len(merges)
        inserted = _insert(db, user_id, source.id, job.id, new)
        if inserted:
            timemachine_aggregates.invalidate_at(db, user_id, [i.started_at for i in new], queue_job=False)
        result.imported += inserted
        result.skipped += len(new) - inserted
        if ambiguous and options.ambiguous == "review":
            result.review += _review_ambiguous(ctx, user_id, ambiguous)
        if options.review_unmatched:
            result.review += _review_unmatched(ctx, user_id, [i for i in new if i.track_id is None])
    return result


def _key(record: Any, number: int) -> str:
    return str(getattr(record, "source_event_id", "") or f"#{number}")


def _match(ctx: StageContext, items: list[_Item], options: HistoryOptions) -> None:
    """Resolve each distinct recording once; unmatched plays get a reference recording when references exist."""
    del options
    distinct: dict[str, TrackRecord] = {}
    for item in items:
        distinct.setdefault(item.key, item.record.track)
    keys = list(distinct)
    resolutions = _resolve(ctx, [distinct[k] for k in keys])
    by_key: dict[str, Any] = dict(zip(keys, resolutions, strict=False))
    references: dict[str, uuid.UUID | None] = {}
    state: dict[str, bool] = {}
    for item in items:
        resolution = by_key.get(item.key)
        if resolution is not None:
            item.mapping_id = resolution.mapping_id
        if resolution is not None and resolution.usable():
            item.track_id, item.resolved = resolution.track_id, True
            continue
        if resolution is not None and resolution.external_recording_id is not None:
            item.external_recording_id = resolution.external_recording_id
            continue
        if item.key not in references:
            references[item.key] = _reference(ctx.db, item.record.track, state)
            if resolution is not None:
                _library_has(ctx.db, references[item.key], resolution)
        item.external_recording_id = references[item.key]


def _recording(item: _Item) -> str:
    return rkeys.recording_key(item.track_id, item.external_recording_id, _snapshot(item.title),
                               _snapshot(", ".join(item.artists)))  # fmt: skip


def _names(item: _Item) -> set[str]:
    """Every key a play of this recording may have had here: before the library knew the recording, and before the
    reference did."""
    title, artist = _snapshot(item.title), _snapshot(", ".join(item.artists))
    return {_recording(item), rkeys.recording_key(None, item.external_recording_id, title, artist),
            rkeys.recording_key(None, None, title, artist)}  # fmt: skip


def _not_deleted(
    ctx: StageContext, user_id: uuid.UUID, items: list[_Item], options: HistoryOptions
) -> list[_Item]:
    """A source that is kept in sync sends its history again and again: plays the person deleted here don't come back with
    it. An import somebody starts themselves brings what they ask for."""
    if not ctx.sync:
        return items
    gone = ctx.memo.get("deleted")
    if gone is None:
        gone = ctx.memo["deleted"] = selection.deleted(ctx.db, user_id)
    if not gone:
        return items
    source, kept = str(ctx.source.id), []
    for item in items:
        names, day_only = _names(item), item.record.time_precision == "day"
        label = (item.record.device_label or "").strip()[:DEVICE_MAX]
        device = selection.device_key(user_id, None, label, None)
        if not any(c.covers(item.started_at, recording=key, device=device, client=None, source=source, day_only=day_only)
                   or c.same_play(item.started_at, key, within=options.dedupe_seconds, day_only=day_only)
                   for c in gone for key in names):  # fmt: skip
            kept.append(item)
    return kept


def _not_summarized(ctx: StageContext, user_id: uuid.UUID, items: list[_Item]) -> list[_Item]:
    """Plays of days that are summarized (``timemachine/sealing.py``) have no time there to compare with: as many plays of
    a recording on a day as are counted there already are taken to be the same ones."""
    state = ctx.db.get(TimeMachineState, user_id)
    if state is None or state.sealed_before is None:
        return items
    zone = ZoneInfo(state.tz)
    old: dict[tuple[str, date], list[_Item]] = defaultdict(list)
    for item in items:
        at = item.started_at
        day = at.date() if item.record.time_precision == "day" else at.astimezone(zone).date()
        if day < state.sealed_before:
            old[(_recording(item), day)].append(item)
    there = sealing.plays_on(ctx.db, user_id, old)
    taken: dict[tuple[str, date], int] = ctx.memo.setdefault(
        "summarized", {}
    )  # by earlier batches of this run
    same: set[int] = set()
    for pair, plays in old.items():
        free = max(there.get(pair, 0) - taken.get(pair, 0), 0)
        chosen = plays[:free]
        taken[pair] = taken.get(pair, 0) + len(chosen)
        same.update(id(item) for item in chosen)
    return [item for item in items if id(item) not in same]


def _library_has(db: Session, recording_id: uuid.UUID | None, resolution: Any) -> None:
    """A single close match that nothing corroborates (``review`` with one candidate in the automatic band: a
    Spotify history names no lengths): when the reference recording is that library track by the catalog's own
    same-version resolution (``external_discovery.engine.match_local``, which Discover and playlist slots use), the
    reference records it (``local_track_id``), as the scheduled reconcile does for tracks that arrive, and
    :func:`finish` links the plays at the end of the import. The mapping keeps the state ``review``; two close
    candidates, or a reference the catalog resolves elsewhere, leave the plays unmatched."""
    if recording_id is None or resolution.state != "review":
        return
    close = [c for c in resolution.candidates or [] if c.get("state") in ("high_confidence", "review")]
    if len(close) != 1 or close[0].get("state") != "review" or not close[0].get("track_id"):
        return
    from sonara.models import ExternalRecording
    from sonara.services.external_discovery import engine as ext

    rec = db.get(ExternalRecording, recording_id)
    if rec is None or rec.local_track_id is not None:
        return
    found = ext.match_local(db, rec)
    if found is not None and str(found) == str(close[0]["track_id"]):
        rec.local_track_id, rec.matched_at = found, utcnow()


def _relink(db: Session, user_id: uuid.UUID, items: list[_Item],
            already: dict[str, tuple[uuid.UUID, uuid.UUID | None]]) -> int:  # fmt: skip
    """Earlier unmatched plays whose recording now resolves: link them (their statistics are rebuilt at once)."""
    from sonara.services import privacy

    pairs = [(already[i.cid][0], i.track_id) for i in items if i.track_id is not None]
    if not pairs:
        return 0
    for event_id, track_id in pairs:
        db.execute(update(ListeningEvent).where(ListeningEvent.id == event_id, ListeningEvent.track_id.is_(None))
                   .values(track_id=track_id))  # fmt: skip
    privacy.rebuild_track_statistics(db, user_id, {t for _, t in pairs if t is not None})
    return len(pairs)


def _dedupe(ctx: StageContext, user_id: uuid.UUID, items: list[_Item], options: HistoryOptions,
            result: BatchResult) -> tuple[list[_Item], list[tuple[_Item, uuid.UUID]], list[tuple[_Item, list[uuid.UUID]]]]:  # fmt: skip
    """(new plays, merges into existing events, ambiguous plays with their candidates)."""
    matches = {m.index: m for m in dedupe.find(ctx.db, user_id=user_id, source_id=ctx.source.id, records=items,
                                               tolerance_s=options.dedupe_seconds)}  # fmt: skip
    contained, _ = _valid_contained(ctx.db, ctx.source, options.already_contains)
    spans = [s for s in (_coverage(ctx.db, ctx.job.id, user_id, c) for c in contained) if s is not None]
    new: list[_Item] = []
    merges: list[tuple[_Item, uuid.UUID]] = []
    ambiguous: list[tuple[_Item, list[uuid.UUID]]] = []
    for index, item in enumerate(items):
        match = matches.get(index)
        if match is not None and match.event_id is not None:
            merges.append((item, match.event_id))
            continue
        if any(lo <= item.started_at <= hi for lo, hi in spans):
            result.skipped += 1  # inside what an "already contains" source covers: never added twice
            continue
        if match is not None and match.ambiguous:
            ambiguous.append((item, match.candidates))
        new.append(item)
    return new, merges, ambiguous


# Bulk inserts send one array per column and unnest them in the database: one short statement per chunk, whatever
# its size (a VALUES list of 1,000 rows has 20,000 placeholders the driver parses on every call; the ORM's bulk
# path also splits rows by which values are None). Values the whole chunk shares are single parameters.
_EVENT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("id", "uuid"), ("track_id", "uuid"), ("client_event_id", "text"), ("started_at", "timestamptz"),
    ("ended_at", "timestamptz"), ("played_ms", "integer"), ("duration_ms", "integer"), ("counted", "boolean"),
    ("completed", "boolean"), ("skipped", "boolean"), ("time_precision", "text"), ("duration_source", "text"),
    ("device_label", "text"), ("title_snapshot", "text"), ("artist_snapshot", "text"), ("album_snapshot", "text"),
    ("external_recording_id", "uuid"),
)  # fmt: skip
_INSERT_EVENTS = text(  # built from the constants above only
    "INSERT INTO listening_events (" + ", ".join(c for c, _ in _EVENT_COLUMNS)  # noqa: S608
    + ", user_id, created_at, origin, migration_source_id, migration_job_id) "
    "SELECT u.*, CAST(:user_id AS uuid), CAST(:created_at AS timestamptz), 'migration', CAST(:source_id AS uuid), "
    "CAST(:job_id AS uuid) FROM unnest(" + ", ".join(f"CAST(:{c} AS {t}[])" for c, t in _EVENT_COLUMNS) + ") AS u "
    "ON CONFLICT (user_id, client_event_id) DO NOTHING RETURNING id, client_event_id"
)  # fmt: skip
_INSERT_PROVENANCE = text(
    "INSERT INTO listening_event_sources (id, event_id, source_event_id, source_id, job_id) "
    "SELECT u.*, CAST(:source_id AS uuid), CAST(:job_id AS uuid) "
    "FROM unnest(CAST(:id AS uuid[]), CAST(:event_id AS uuid[]), CAST(:source_event_id AS text[])) AS u "
    "ON CONFLICT (source_id, source_event_id) DO NOTHING"
)


def _provenance(
    db: Session, source_id: uuid.UUID, job_id: uuid.UUID, pairs: Sequence[tuple[uuid.UUID, str]]
) -> None:
    """Provenance rows ``(event id, source event id)`` for this source and job (existing ones are left alone)."""
    for start in range(0, len(pairs), INSERT_CHUNK):
        chunk = pairs[start : start + INSERT_CHUNK]
        db.execute(_INSERT_PROVENANCE, {"id": [uuid7() for _ in chunk], "event_id": [e for e, _ in chunk],
                                        "source_event_id": [k[:255] for _, k in chunk], "source_id": source_id,
                                        "job_id": job_id})  # fmt: skip


def _merge(
    db: Session, source_id: uuid.UUID, job_id: uuid.UUID, merges: list[tuple[_Item, uuid.UUID]]
) -> None:
    if merges:
        _provenance(
            db, source_id, job_id, [(event_id, item.record.source_event_id) for item, event_id in merges]
        )


def _durations(db: Session, items: list[_Item]) -> dict[uuid.UUID, int | None]:
    ids = list({i.track_id for i in items if i.track_id is not None})
    if not ids:
        return {}
    return dict(db.execute(select(Track.id, Track.duration_ms).where(in_values(Track.id, ids))).all())


def _insert(
    db: Session, user_id: uuid.UUID, source_id: uuid.UUID, job_id: uuid.UUID, items: list[_Item]
) -> int:
    if not items:
        return 0
    lengths = _durations(db, items)
    now = utcnow()
    cfg = insights_config.settings(db)
    columns: dict[str, list[Any]] = {name: [] for name, _ in _EVENT_COLUMNS}
    keys: dict[str, str] = {}
    for item in items:
        record = item.record
        played = record.played_ms
        duration = record.duration_ms or (lengths.get(item.track_id) if item.track_id else None)
        track = record.track
        unmatched = item.track_id is None
        values = (
            uuid7(), item.track_id, item.cid, item.started_at,
            item.started_at + timedelta(milliseconds=played) if played is not None else None,
            played if played is not None else 0, duration, _counted(db, record, played, duration),
            play_reports.is_complete(played, duration, cfg), bool(record.skipped), record.time_precision or "second",
            "source" if played is not None else "unknown", (record.device_label or "").strip()[:DEVICE_MAX] or None,
            _snapshot(track.title) if unmatched else None,
            _snapshot(", ".join(track.artists or [])) if unmatched else None,
            _snapshot(track.album) if unmatched else None, item.external_recording_id if unmatched else None,
        )  # fmt: skip
        for (name, _), value in zip(_EVENT_COLUMNS, values, strict=True):
            columns[name].append(value)
        keys[item.cid] = record.source_event_id
    inserted = 0
    for start in range(0, len(items), INSERT_CHUNK):
        params: dict[str, Any] = {
            name: values[start : start + INSERT_CHUNK] for name, values in columns.items()
        }
        params.update(user_id=user_id, created_at=now, source_id=source_id, job_id=job_id)
        created = db.execute(_INSERT_EVENTS, params).all()
        if not created:
            continue
        inserted += len(created)
        _provenance(db, source_id, job_id, [(event_id, keys[cid]) for event_id, cid in created])
    return inserted


def _review_ambiguous(
    ctx: StageContext, user_id: uuid.UUID, ambiguous: list[tuple[_Item, list[uuid.UUID]]]
) -> int:
    """``ambiguous_listen`` review items for plays kept separate that might be the same play as an existing one."""
    from sonara.services.migrate import reviews

    if not ambiguous:
        return 0
    events = {r[0]: r[1] for r in ctx.db.execute(select(ListeningEvent.client_event_id, ListeningEvent.id).where(
        ListeningEvent.user_id == user_id, in_values(ListeningEvent.client_event_id, [i.cid for i, _ in ambiguous])))}  # fmt: skip
    # what a person needs to tell the plays apart: when, how long, and where each came from (Sonara itself or an
    # imported source)
    plays = {r.id: r for r in ctx.db.execute(select(
        ListeningEvent.id, ListeningEvent.started_at, ListeningEvent.played_ms, ListeningEvent.duration_ms,
        ListeningEvent.duration_source, ListeningEvent.migration_source_id).where(
        in_values(ListeningEvent.id, list({c for _, cs in ambiguous for c in cs}))))}  # fmt: skip
    names = {r[0]: r[1] for r in ctx.db.execute(select(MigrationSource.id, MigrationSource.name).where(
        in_values(MigrationSource.id, list({p.migration_source_id for p in plays.values()
                                            if p.migration_source_id is not None}))))} if plays else {}  # fmt: skip

    def described(event_id: uuid.UUID) -> dict[str, Any]:
        play = plays.get(event_id)
        if play is None:
            return {"event_id": str(event_id), "started_at": None}
        return {"event_id": str(event_id), "started_at": play.started_at.isoformat(),
                "played_ms": play.played_ms if play.duration_source != "unknown" else None,
                "duration_ms": play.duration_ms,
                "source": names.get(play.migration_source_id) if play.migration_source_id else None,
                "native": play.migration_source_id is None}  # fmt: skip

    added = 0
    for item, candidates in ambiguous:
        event_id = events.get(item.cid)
        if event_id is None:
            continue
        track = item.record.track
        made = reviews.add(ctx.db, job=ctx.job, source_id=ctx.source.id, owner_id=user_id, kind="ambiguous_listen",
                           source_key=item.record.source_event_id[:255], category="history",
                           payload={"event_id": str(event_id), "started_at": item.started_at.isoformat(),
                                    "played_ms": item.record.played_ms, "duration_ms": item.record.duration_ms,
                                    "source": ctx.source.name, "title": track.title,
                                    "artists": list(track.artists or [])[:5],
                                    "source_user_id": ctx.scope.source_user_id,
                                    "candidates": [described(c) for c in candidates[:10]]},
                           actions=["keep_separate", "choose", "dismiss"])  # fmt: skip
        added += int(made is not None)
    return added


def _review_unmatched(ctx: StageContext, user_id: uuid.UUID, items: list[_Item]) -> int:
    """One ``unmatched_recording`` item per recording (an open item is refreshed by later plays, not repeated)."""
    from sonara.services.migrate import reviews

    seen: dict[str, _Item] = {}
    for item in items:
        seen.setdefault(item.key, item)
    added = 0
    for key, first in seen.items():
        track = first.record.track
        # the recording's own mapping: a recording chosen here re-points its plays (MI's identity.correct)
        made = reviews.add(ctx.db, job=ctx.job, source_id=ctx.source.id, owner_id=user_id, kind="unmatched_recording",
                           source_key=key, category="history", mapping_id=first.mapping_id,
                           payload={"title": track.title, "artists": list(track.artists or [])[:5],
                                    "album": track.album, "entity_type": "track",
                                    "source_user_id": ctx.scope.source_user_id},
                           actions=["search", "choose", "skip", "create_wishlist", "dismiss"])  # fmt: skip
        added += int(made is not None)
    return added


# --- after a pass, rollback, review decisions -------------------------------------------------------------------------


def _job_track_ids(db: Session, job_id: uuid.UUID, user_id: uuid.UUID | None = None) -> list[uuid.UUID]:
    stmt = select(ListeningEvent.track_id).where(ListeningEvent.migration_job_id == job_id,
                                                 ListeningEvent.track_id.isnot(None))  # fmt: skip
    if user_id is not None:
        stmt = stmt.where(ListeningEvent.user_id == user_id)
    return [t for t in db.scalars(stmt.distinct()) if t is not None]


def _job_spans(db: Session, job_id: uuid.UUID, user_id: uuid.UUID) -> list[tuple[date, date]]:
    """The months a job's plays of a person fall in, merged into runs: [(first day, last day)]."""
    months = sorted(m.date() if isinstance(m, datetime) else m for m in db.scalars(
        select(func.date_trunc("month", ListeningEvent.started_at)).where(
            ListeningEvent.migration_job_id == job_id, ListeningEvent.user_id == user_id).distinct()))  # fmt: skip
    spans: list[tuple[date, date]] = []
    for first in months:
        last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if spans and (first - spans[-1][1]).days <= 1:
            spans[-1] = (spans[-1][0], last)
        else:
            spans.append((first, last))
    return spans


def after_history_change(db: Session, user_id: uuid.UUID, *, track_ids: Iterable[uuid.UUID] | None,
                         spans: Sequence[tuple[date, date]], commit: bool = False) -> None:  # fmt: skip
    """What follows imported history being added or removed: per-track statistics rebuilt (chunked), stored Rewind
    reports of the periods marked stale, smart playlists refreshed, Time Machine's rollups of the periods marked for
    rebuilding (its ``aggregate`` job is queued)."""
    from sonara.services import privacy
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.rewind import report as rewind_report

    timemachine_aggregates.invalidate(db, user_id, spans=spans)
    privacy.rebuild_track_statistics(
        db, user_id, list(track_ids) if track_ids is not None else None, commit=commit
    )
    if spans:
        rewind_report.mark_stale(db, user_id, spans)
    mark_dirty(db, owner_id=user_id)


def relink(db: Session, user_id: uuid.UUID, *, limit: int = 50_000) -> int:
    """Link a person's unmatched imported plays whose reference recording has since been matched to a library track
    (``external_recordings.local_track_id``), and rebuild those tracks' statistics. Returns how many were linked
    (recordings, of plays that are only left in sums)."""
    from sonara.services import privacy

    rows = db.execute(text(
        "UPDATE listening_events le SET track_id = er.local_track_id "
        "FROM external_recordings er "
        "WHERE le.id IN (SELECT e.id FROM listening_events e JOIN external_recordings x "
        "                ON x.id = e.external_recording_id "
        "                WHERE e.user_id = :user_id AND e.track_id IS NULL AND x.local_track_id IS NOT NULL "
        "                LIMIT :limit) "
        "AND er.id = le.external_recording_id RETURNING le.track_id, le.started_at"
    ), {"user_id": user_id, "limit": limit}).all()  # fmt: skip
    summarized = sealing.matched(db, user_id)  # Phase 43: the same for plays that are only left in sums
    if rows or summarized:
        privacy.rebuild_track_statistics(db, user_id, {r[0] for r in rows} | summarized)
    if rows:
        timemachine_aggregates.invalidate_at(db, user_id, [r[1] for r in rows])
    return len(rows) + len(summarized)


def finish(ctx: StageContext) -> None:
    """After a person's pass: one statistics rebuild for the tracks the job touched, stale Rewind reports, smart
    playlists (see the module docstring)."""
    user_id = ctx.user_id
    if user_id is None:
        return
    relink(ctx.db, user_id)
    after_history_change(ctx.db, user_id, track_ids=_job_track_ids(ctx.db, ctx.job.id, user_id),
                         spans=_job_spans(ctx.db, ctx.job.id, user_id), commit=True)  # fmt: skip
    _COVERAGE_CACHE.clear()


def job_counts(db: Session, job: MigrationJob) -> dict[str, int]:
    """``{events, merged}``: plays a job added, and its provenance links on plays that were already there."""
    events = int(db.scalar(select(func.count()).select_from(ListeningEvent)
                           .where(ListeningEvent.migration_job_id == job.id)) or 0)  # fmt: skip
    merged = int(db.scalar(select(func.count()).select_from(ListeningEventSource)
                           .join(ListeningEvent, ListeningEvent.id == ListeningEventSource.event_id)
                           .where(ListeningEventSource.job_id == job.id,
                                  ListeningEvent.migration_job_id.is_distinct_from(job.id))) or 0)  # fmt: skip
    return {"events": events, "merged": merged}


def remove_job_events(db: Session, job: MigrationJob) -> int:
    """Rollback: delete the events a job inserted (``migration_job_id``) and its provenance rows on merged events.

    A play the job added that another source later merged into is kept and handed to that source (its provenance
    becomes the event's origin), so rolling back one import never removes another's plays. Native plays and other
    sources' events are never deleted. Statistics, stale Rewind marks and smart playlists follow. Idempotent."""
    users = list(
        db.scalars(select(ListeningEvent.user_id).where(ListeningEvent.migration_job_id == job.id).distinct())
    )
    users += [u for u in db.scalars(select(ListeningEvent.user_id)
                                    .join(ListeningEventSource, ListeningEventSource.event_id == ListeningEvent.id)
                                    .where(ListeningEventSource.job_id == job.id).distinct()) if u not in users]  # fmt: skip
    touched = {u: (set(_job_track_ids(db, job.id, u)), _job_spans(db, job.id, u)) for u in users}
    _hand_over(db, job)
    db.execute(delete(ListeningEventSource).where(ListeningEventSource.job_id == job.id))
    removed = 0
    while True:
        ids = list(db.scalars(select(ListeningEvent.id).where(ListeningEvent.migration_job_id == job.id)
                              .limit(DELETE_CHUNK)))  # fmt: skip
        if not ids:
            break
        result = db.execute(delete(ListeningEvent).where(in_values(ListeningEvent.id, ids)))
        removed += int(getattr(result, "rowcount", 0) or 0)
    for user_id, (track_ids, spans) in touched.items():
        after_history_change(db, user_id, track_ids=track_ids, spans=spans)
    return removed


def _hand_over(db: Session, job: MigrationJob) -> None:
    """Events of the job that other sources merged into become those sources' events (the earliest link wins)."""
    rows = db.execute(text(
        "SELECT DISTINCT ON (s.event_id) s.event_id, s.source_id, s.job_id, s.source_event_id "
        "FROM listening_event_sources s JOIN listening_events e ON e.id = s.event_id "
        "WHERE e.migration_job_id = :job AND s.job_id IS DISTINCT FROM :job "
        "ORDER BY s.event_id, s.created_at, s.id"
    ), {"job": job.id}).all()  # fmt: skip
    for event_id, source_id, job_id, source_event_id in rows:
        db.execute(update(ListeningEvent).where(ListeningEvent.id == event_id).values(
            migration_source_id=source_id, migration_job_id=job_id,
            client_event_id=client_event_id(source_id, source_event_id)))  # fmt: skip


def _summarized(db: Session, job: MigrationJob) -> bool:
    """Whether summarized months hold plays of this job's source."""
    return job.source_id is not None and db.scalar(
        select(TimeMachineMonth.user_id).where(TimeMachineMonth.source_key == str(job.source_id), TimeMachineMonth.sealed).limit(1)
    ) is not None  # fmt: skip


def rollback(
    db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
) -> RollbackOutcome:
    """Rollback of the history category: by ``migration_job_id`` (events aren't journaled row by row)."""
    counts = job_counts(db, job)
    notes = [f"{counts['events']:,} imported plays are removed; {counts['merged']:,} plays that were already in "
             "Sonara keep their place and lose only the link to this import."]  # fmt: skip
    if _summarized(db, job):
        notes.append("Plays from months that are summarized since then stay: those months no longer know which import a "
                     "play came from.")  # fmt: skip
    if dry_run:
        return RollbackOutcome(notes=notes)
    remove_job_events(db, job)
    return RollbackOutcome(reverted=[e.id for e in entries], notes=notes)


def merge_events(db: Session, event_id: uuid.UUID, into_event_id: uuid.UUID) -> None:
    """A review decision (``ambiguous_listen`` → choose): ``event_id`` (an imported play kept separate) is the same
    play as ``into_event_id``. Its provenance moves over and the duplicate is deleted; statistics follow."""
    event = db.get(ListeningEvent, event_id)
    into = db.get(ListeningEvent, into_event_id)
    if (
        event is None
        or into is None
        or event.user_id != into.user_id
        or event.origin is None
        or event.id == into.id
    ):
        raise ValueError("those plays can't be merged")
    db.execute(update(ListeningEventSource).where(ListeningEventSource.event_id == event.id)
               .values(event_id=into.id).execution_options(synchronize_session=False))  # fmt: skip
    tracks = {t for t in (event.track_id, into.track_id) if t is not None}
    user_id = event.user_id
    timemachine_aggregates.invalidate_at(db, user_id, [event.started_at])
    db.delete(event)
    db.flush()
    from sonara.services import privacy

    privacy.rebuild_track_statistics(db, user_id, tracks)


# --- preview ---------------------------------------------------------------------------------------------------------


def _sample(pctx: PreviewContext, source_user_id: str) -> tuple[list[ListenRecord], int, bool]:
    """Up to :data:`SAMPLE_SIZE` plays from the start of the source (a few pages at most), how many items were
    skipped, and whether that was everything."""
    out: list[ListenRecord] = []
    skipped = 0
    pages = 0
    complete = False
    iterator = pctx.adapter.iter_records(pctx.adapter_ctx, pctx.category, None, source_user_id=source_user_id)
    try:
        for page in iterator:
            pages += 1
            for record in page.records:
                if isinstance(record, ListenRecord):
                    out.append(record)
                elif isinstance(record, SkippedItem):
                    skipped += 1
            if page.cursor is None:
                complete = True
                break
            if len(out) >= SAMPLE_SIZE or pages >= SAMPLE_PAGES:
                break
    except (WaitFor, SourceUnreachable, UnreadableFile):
        raise _SampleUnavailable from None
    finally:
        close = getattr(iterator, "close", None)
        if close is not None:
            close()
    return out[:SAMPLE_SIZE], skipped, complete and len(out) <= SAMPLE_SIZE


class _SampleUnavailable(Exception):
    pass


def estimate(pctx: PreviewContext) -> CategoryEstimate:
    """Counts from the adapter, then a sample of the first plays checked against what's already in Sonara: plays
    already imported, probable duplicates (merged), ambiguous ones (kept separate), unknown durations."""
    db = pctx.db
    options, warnings = parse_options(pctx.options, int(pctx.settings.history_dedupe_seconds))
    est = pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, dict(pctx.options.get("options") or {}))
    est.category = pctx.category
    est.warnings.extend(w for w in warnings if w not in est.warnings)
    scope = next((u for u in pctx.users if u.user_id is not None), None)
    if scope is None or scope.user_id is None:
        est.warnings.append("No Sonara account is chosen to receive this history.")
        return est
    user = db.get(User, scope.user_id)
    if user is not None and not user.history_enabled:
        est.warnings.append("Listening history is turned off for this account: nothing will be imported until it's "
                            "turned on (Settings, Privacy).")  # fmt: skip
    contained, contained_warnings = _valid_contained(db, pctx.source, options.already_contains)
    est.warnings.extend(contained_warnings)
    try:
        records, skipped, complete = _sample(pctx, scope.source_user_id)
    except _SampleUnavailable:
        est.warnings.append("The source couldn't be read for a sample just now, so probable duplicates aren't "
                            "counted in this preview.")  # fmt: skip
        records, skipped, complete = [], 0, False
    sample: dict[str, Any] = {"records": len(records), "skipped": skipped, "complete": complete,
                              "dedupe_seconds": options.dedupe_seconds, "ambiguous": options.ambiguous,
                              "already_contains": [str(c) for c in contained]}  # fmt: skip
    if records:
        now = utcnow()
        check = BatchResult()
        items = _checked(records, check, now, pctx.source.id)
        already = _already(db, scope.user_id, pctx.source.id, items)
        fresh = [i for i in items if i.cid not in already]
        matches = dedupe.find(db, user_id=scope.user_id, source_id=pctx.source.id, records=fresh,
                              tolerance_s=options.dedupe_seconds)  # fmt: skip
        summary = dedupe.summarize(matches)
        sample.update({"already_imported": len(items) - len(fresh), "invalid": check.failed,
                       "unknown_duration": sum(1 for r in records if r.played_ms is None),
                       "day_precision": sum(1 for r in records if r.time_precision == "day"), **summary})  # fmt: skip
        sample["identity"] = _identity_sample(pctx, records)
        if complete:
            est.duplicates = summary["probable_duplicates"] + sample["already_imported"]
            if est.records is None:
                est.records = len(records)
        label = "all" if complete else f"the first {len(records):,}"
        if summary["probable_duplicates"] or summary["ambiguous"]:
            est.warnings.append(f"In {label} plays: {summary['probable_duplicates']:,} are probably plays already in "
                                f"Sonara from another source or played here (they're merged), "
                                f"{summary['ambiguous']:,} could match more than one (kept separate"
                                f"{', and listed for review' if options.ambiguous == 'review' else ''}).")  # fmt: skip
        if sample["already_imported"]:
            est.warnings.append(f"In {label} plays: {sample['already_imported']:,} were imported before and are "
                                "skipped.")  # fmt: skip
        if sample["unknown_duration"]:
            est.warnings.append("This source doesn't say how long each play lasted: those plays count as plays but "
                                "add no listening time.")  # fmt: skip
    est.details = {**est.details, "sample": sample}
    return est


def _identity_sample(pctx: PreviewContext, records: list[ListenRecord]) -> dict[str, int] | None:
    from sonara.services.migrate import identity

    distinct: dict[str, TrackRecord] = {}
    for record in records:
        distinct.setdefault(record.track.source_id or "", record.track)
    try:
        return dict(identity.estimate(pctx.db, pctx.source, list(distinct.values())))
    except NotSupported:
        return None


register_category("history", estimate=estimate, apply=write_listens, finish=finish, rollback=rollback)


__all__ = ["HistoryOptions", "after_history_change", "client_event_id", "estimate", "finish", "job_counts",
           "merge_events", "parse_options", "relink", "remove_job_events", "rollback", "write_listens"]  # fmt: skip
