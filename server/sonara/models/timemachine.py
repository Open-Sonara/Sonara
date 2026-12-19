"""Sonara Time Machine (Phase 41, spec §56): rollups of listening history, their state and dirty months, Time Machine
jobs, results of analysis (listening eras, milestones, forgotten favorites, comparison caches), historical mixes with
their snapshots and entries, approved substitutions, personal content (life chapters, memories, their references and
images), exclusions, in-instance shares and the notification ledger.

Listening history itself stays in ``listening_events`` and ``imported_play_statistics``; everything here is derived
from it or written by the person. Rollups (``timemachine_days``, ``timemachine_months``, ``listening_hours``,
``listening_sessions``; Statistics, Rewind and Insights read them too) can be thrown away and rebuilt at any time, so they keep track and external recording ids without foreign keys: readers treat a missing track as
unavailable. Every table belongs to one person (``user_id`` cascades) except ``timemachine_mix_entries``, which belongs
to its snapshot, and system jobs (``timemachine_jobs.user_id`` null). The vocabularies below are the source of truth
for services (``services/timemachine/registry.py`` re-exports them); migration 0089 keeps frozen copies.
``docs/DATABASE.md`` ("Time Machine") describes every table.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# --- vocabularies (migration 0089 keeps frozen copies) --------------------------------------------------------------

STATE_STATUSES = ("empty", "building", "ready")
JOB_KINDS = (
    "aggregate",
    "eras",
    "mix",
    "forgotten",
    "milestones",
    "missing",
    "rewind",
    "daily",
    "delete_data",
)
JOB_STATUSES = ("queued", "running", "waiting", "completed", "failed", "cancelled")
ACTIVE_JOB_STATUSES = ("queued", "running", "waiting")
JOB_ORIGINS = ("user", "system", "flow", "import")
ERA_ORIGINS = ("detected", "user")
ERA_STATUSES = ("proposed", "accepted", "hidden")
MILESTONE_KINDS = (
    "first_event", "plays_100", "plays_1000", "plays_10000", "plays_100000", "first_favorite", "first_playlist",
    "first_artist", "first_genre", "top_day", "longest_session",
)  # fmt: skip
MILESTONE_SUBJECT_KINDS = (
    "track",
    "artist",
    "album",
    "genre",
    "playlist",
    "favorite",
    "day",
    "session",
    "total",
)
TIME_PRECISIONS = ("second", "minute", "day")
FORGOTTEN_STATES = ("candidate", "surfaced", "rediscovered", "dismissed")
MIX_STRATEGIES = (
    "most_played", "most_listened", "historical_favorites", "first_discoveries", "forgotten_favorites",
    "representative", "chronological", "deep_cuts", "artist_journey", "custom", "on_this_day",
    "top_artists", "forgotten_albums", "past_genres",
)  # fmt: skip
MIX_ORIGINS = ("user", "flow", "preset", "on_this_day")
MIX_REFRESH = ("daily", "weekly", "monthly")
ENTRY_KINDS = ("memory", "owned_then", "recommendation", "reference")
CHAPTER_PRECISIONS = ("day", "month", "year")
MEMORY_PRECISIONS = ("day", "month", "year", "range")
REF_OWNER_KINDS = ("memory", "chapter")
REF_KINDS = ("track", "album", "artist", "playlist", "session", "era", "chapter", "range", "recording")
EXCLUSION_KINDS = ("track", "artist", "album", "recording", "range")
EXCLUSION_REASONS = ("hidden", "excluded", "missing_ignored")
SHARE_SUBJECT_KINDS = (
    "mix_snapshot",
    "era",
    "memory",
    "artist_journey",
    "comparison",
    "rewind",
    "on_this_day",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _null_or_in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IS NULL OR {_in(column, values)}"


def _user() -> Any:
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)


def _jsonb(default: str = "'{}'::jsonb") -> Any:
    return mapped_column(JSONB, nullable=False, server_default=text(default))


def _false() -> Any:
    return mapped_column(Boolean, nullable=False, server_default=text("false"))


def _count() -> Any:
    return mapped_column(Integer, nullable=False, server_default="0")


def _big() -> Any:
    return mapped_column(BigInteger, nullable=False, server_default="0")


def _tags() -> Any:
    return mapped_column(ARRAY(Text), nullable=False, server_default=text("'{}'::text[]"))


# --- rollups (derived; rebuilt any time) ----------------------------------------------------------------------------


class TimeMachineDay(Base):
    """Per person, local day and source: counts of listening events. ``day`` is the local date in the person's
    preference time zone (``timemachine_state.tz``); day-precision events keep their stored date. ``source_key`` is
    ``native``, a ``migration_source_id`` or ``imported`` (source gone). Imported totals never land here."""

    __tablename__ = "timemachine_days"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    source_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    # Phase 43 (migration 0114): plays that are no longer kept one by one; never rebuilt (``timemachine/sealing.py``)
    sealed: Mapped[bool] = mapped_column(Boolean, primary_key=True, server_default=text("false"))
    events: Mapped[int] = _count()
    plays: Mapped[int] = _count()  # counted events
    listened_ms: Mapped[int] = _big()  # known durations only
    unknown_duration: Mapped[int] = _count()
    completed: Mapped[int] = _count()
    skipped: Mapped[int] = _count()
    day_precision: Mapped[int] = _count()
    minute_precision: Mapped[int] = _count()
    unmatched: Mapped[int] = _count()  # events without a library track
    first_at: Mapped[datetime] = mapped_column(nullable=False)  # first and last event (counted or not)
    last_at: Mapped[datetime] = mapped_column(nullable=False)
    # Phase 43 (migration 0104)
    known_outcome: Mapped[int] = _count()  # starts whose end and length are known (a skip rate's denominator)
    known_plays: Mapped[int] = _count()  # counted ones among them (a completion rate's denominator)
    wall_ms: Mapped[int] = _big()  # time at the clock, of the ``wall_events`` events that recorded it
    wall_events: Mapped[int] = _count()
    covered_ms: Mapped[int] = (
        _big()
    )  # distinct parts heard, of the ``covered_events`` events that recorded it
    covered_events: Mapped[int] = _count()
    equivalent_milli: Mapped[int] = (
        _big()
    )  # their share of the track each, added up, in thousandths of a full play
    unknown_plays: Mapped[int] = _count()  # plays whose source gave no listening time
    estimate_ms: Mapped[int] = _big()  # the lengths of their tracks (an estimate, never in ``listened_ms``)


class TimeMachineMonth(Base):
    """Per person, local month (its 1st), source and recording key: counts of listening events. ``recording_key`` is
    ``t:<track id>``, ``x:<external recording id>`` or ``s:<32 hex>`` (normalized snapshot title and artist).
    ``track_id`` and ``external_recording_id`` have no foreign keys: the rollup survives deletes."""

    __tablename__ = "timemachine_months"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    source_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    recording_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    # migration 0114: as in TimeMachineDay; ``by_day`` (sealed rows only) is what it counted on each day of the month:
    # ``{"14": {"plays": 1, "events": 1, …, "t": [plays, completed, partial, skipped]}}``
    sealed: Mapped[bool] = mapped_column(Boolean, primary_key=True, server_default=text("false"))
    by_day: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    track_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    external_recording_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str | None] = mapped_column(String(500))
    artist: Mapped[str | None] = mapped_column(String(500))
    album: Mapped[str | None] = mapped_column(String(500))
    plays: Mapped[int] = _count()
    events: Mapped[int] = _count()
    listened_ms: Mapped[int] = _big()
    unknown_duration: Mapped[int] = _count()
    skipped: Mapped[int] = _count()
    first_at: Mapped[datetime | None]  # first and last counted play (null when only uncounted events)
    last_at: Mapped[datetime | None]
    # Phase 43 (migration 0104)
    completed: Mapped[int] = _count()
    day_mask: Mapped[int] = _count()  # bit n set: a counted play on day n + 1 of the month
    known_outcome: Mapped[int] = _count()  # as in TimeMachineDay
    known_plays: Mapped[int] = _count()
    wall_ms: Mapped[int] = _big()
    wall_events: Mapped[int] = _count()
    covered_ms: Mapped[int] = _big()
    covered_events: Mapped[int] = _count()
    equivalent_milli: Mapped[int] = _big()

    __table_args__ = (
        Index("ix_timemachine_months_user_recording", "user_id", "recording_key"),
        Index(
            "ix_timemachine_months_user_track",
            "user_id",
            "track_id",
            postgresql_where=text("track_id IS NOT NULL"),
        ),
    )


class ListeningHour(Base):
    """Phase 43 (migration 0104): per person, local day, hour and what the play says about itself: counts of listening
    events. ``hour`` is -1 for plays known only to the day. ``client_key`` is ``d:<device id>``, ``l:<label>`` or
    ``c:<client>``; ``quality`` ``lossless``, ``lossy`` or ``transcoded``; ``""`` wherever it wasn't recorded. Built
    and rebuilt with the month's other rollups."""

    __tablename__ = "listening_hours"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    hour: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    source_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    client_key: Mapped[str] = mapped_column(String(130), primary_key=True, server_default="")
    context_type: Mapped[str] = mapped_column(String(16), primary_key=True, server_default="")
    source_kind: Mapped[str] = mapped_column(String(24), primary_key=True, server_default="")
    quality: Mapped[str] = mapped_column(String(12), primary_key=True, server_default="")
    network: Mapped[str] = mapped_column(String(8), primary_key=True, server_default="")
    sealed: Mapped[bool] = mapped_column(Boolean, primary_key=True, server_default=text("false"))  # 0114
    events: Mapped[int] = _count()
    plays: Mapped[int] = _count()
    listened_ms: Mapped[int] = _big()
    unknown_duration: Mapped[int] = _count()
    completed: Mapped[int] = _count()
    skipped: Mapped[int] = _count()
    minute_precision: Mapped[int] = _count()
    unmatched: Mapped[int] = _count()
    known_outcome: Mapped[int] = _count()
    known_plays: Mapped[int] = _count()
    wall_ms: Mapped[int] = _big()
    wall_events: Mapped[int] = _count()
    covered_ms: Mapped[int] = _big()
    covered_events: Mapped[int] = _count()
    equivalent_milli: Mapped[int] = _big()
    unknown_plays: Mapped[int] = _count()
    estimate_ms: Mapped[int] = _big()

    __table_args__ = (CheckConstraint("hour BETWEEN -1 AND 23", name="hour"),)


class ListeningSession(Base):
    """Phase 43 (migration 0104): a reconstructed listening session (``services/timemachine/sessions.py``): plays of one
    source and client with at most ``gap_min`` minutes between them, on the local day of its first event. Stored for
    the days before ``timemachine_state.sessions_through``; later ones are put together when they're read."""

    __tablename__ = "listening_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    first_event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    started_at: Mapped[datetime] = mapped_column(nullable=False)
    ended_at: Mapped[datetime] = mapped_column(nullable=False)
    source_key: Mapped[str] = mapped_column(String(40), nullable=False)
    client_key: Mapped[str] = mapped_column(String(130), nullable=False, server_default="")
    gap_min: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    events: Mapped[int] = _count()
    plays: Mapped[int] = _count()
    listened_ms: Mapped[int] = _big()
    unknown_duration: Mapped[int] = _count()
    completed: Mapped[int] = _count()
    skipped: Mapped[int] = _count()
    minute_precision: Mapped[int] = _count()
    known_outcome: Mapped[int] = _count()
    known_plays: Mapped[int] = _count()
    tracks: Mapped[int] = _count()  # distinct recordings, played or only started
    truncated: Mapped[bool] = _false()  # it goes on beyond the longest a session is shown
    sealed: Mapped[bool] = _false()  # 0114: its plays are no longer kept one by one

    __table_args__ = (Index("ix_listening_sessions_user_day", "user_id", "day"),)


class TimeMachineState(Timestamps, Base):
    """One row per person with listening history (from Phase 43 on whether they use Time Machine or not): the time zone
    and algorithm the rollups were built with, the watermark (months before ``complete_through`` are aggregated unless
    dirty), ``data_version`` (bumped on every rebuilt month; part of every cache key), the coverage summary,
    history-collection pauses recorded from 1.13 and the local date of the last daily run. Stored sessions were split
    with ``session_gap_min`` and began before ``sessions_through`` (null: none). ``followed_version``: the data version Time
    Machine's own computations (milestones, forgotten favorites, eras) were last told about."""

    __tablename__ = "timemachine_state"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    tz: Mapped[str] = mapped_column(String(64), nullable=False, server_default="UTC")
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    complete_through: Mapped[date | None] = mapped_column(Date)
    data_version: Mapped[int] = _big()
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="empty")
    coverage: Mapped[dict[str, Any]] = _jsonb()
    pauses: Mapped[list[dict[str, Any]]] = _jsonb("'[]'::jsonb")
    last_built_at: Mapped[datetime | None]
    last_daily_on: Mapped[date | None] = mapped_column(Date)
    session_gap_min: Mapped[int | None] = mapped_column(SmallInteger)
    sessions_through: Mapped[date | None] = mapped_column(Date)
    followed_version: Mapped[int | None] = mapped_column(BigInteger)
    # migration 0114: plays of the months before ``sealed_before`` are kept as sums only; ``sealed_open``: when
    # the last play before it ended, per source and device, ``[{"source_key", "client_key", "ended"}]``: a session may go on
    sealed_before: Mapped[date | None] = mapped_column(Date)
    sealed_open: Mapped[list[dict[str, Any]]] = _jsonb("'[]'::jsonb")

    __table_args__ = (CheckConstraint(_in("status", STATE_STATUSES), name="status"),)


class TimeMachineDirty(Base):
    """A month whose rollups no longer match the events (reads use raw events for it until it is rebuilt)."""

    __tablename__ = "timemachine_dirty"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    marked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


# --- jobs -----------------------------------------------------------------------------------------------------------


class TimeMachineJob(UUIDPrimaryKey, Base):
    """A durable Time Machine job. Celery (task ``timemachine.job``, queue ``timemachine``) carries its id; this row is
    the source of truth. ``job_key`` deduplicates active jobs; ``progress`` holds counts and the resume cursor."""

    __tablename__ = "timemachine_jobs"

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    job_key: Mapped[str | None] = mapped_column(String(200))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    step: Mapped[str | None] = mapped_column(String(32))
    progress: Mapped[dict[str, Any]] = _jsonb()
    params: Mapped[dict[str, Any]] = _jsonb()
    result: Mapped[dict[str, Any]] = _jsonb()
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    waiting_for: Mapped[str | None] = mapped_column(String(32))  # slot | retry | a handler's reason
    next_attempt_at: Mapped[datetime | None]
    worker_id: Mapped[str | None] = mapped_column(String(128))
    heartbeat_at: Mapped[datetime | None]
    cancel_requested: Mapped[bool] = _false()
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", JOB_KINDS), name="kind"),
        CheckConstraint(_in("status", JOB_STATUSES), name="status"),
        CheckConstraint(_in("origin", JOB_ORIGINS), name="origin"),
        Index(
            "uq_timemachine_jobs_active_key",
            "job_key",
            unique=True,
            postgresql_where=text("job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting')"),
        ),
        Index("ix_timemachine_jobs_status", "status", "next_attempt_at"),
        Index("ix_timemachine_jobs_user", "user_id", "created_at"),
        Index("ix_timemachine_jobs_created", "created_at"),
    )


# --- results of analysis (derived) ----------------------------------------------------------------------------------


class TimeMachineEraAnalysis(UUIDPrimaryKey, CreatedAt, Base):
    """One run of listening-era detection: its parameters, the data it saw and the window features it measured."""

    __tablename__ = "timemachine_era_analyses"

    user_id: Mapped[uuid.UUID] = _user()
    params: Mapped[dict[str, Any]] = _jsonb()
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False)
    data_version: Mapped[int] = _big()
    result: Mapped[dict[str, Any]] = _jsonb()

    __table_args__ = (Index("ix_timemachine_era_analyses_user", "user_id", "created_at"),)


class TimeMachineEra(UUIDPrimaryKey, Timestamps, Base):
    """A listening era: detected (``proposed`` until accepted) or created by the person. Re-analysis never replaces
    an edited or user era."""

    __tablename__ = "timemachine_eras"

    user_id: Mapped[uuid.UUID] = _user()
    start_day: Mapped[date] = mapped_column(Date, nullable=False)
    end_day: Mapped[date] = mapped_column(Date, nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="detected")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="proposed")
    user_edited: Mapped[bool] = _false()
    signals: Mapped[dict[str, Any]] = _jsonb()
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("timemachine_era_analyses.id", ondelete="SET NULL")
    )
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint(_in("origin", ERA_ORIGINS), name="origin"),
        CheckConstraint(_in("status", ERA_STATUSES), name="status"),
        CheckConstraint("end_day >= start_day", name="days"),
        Index("ix_timemachine_eras_user_start", "user_id", "start_day"),
    )


class TimeMachineMilestone(UUIDPrimaryKey, CreatedAt, Base):
    """A first-known or counted milestone with its provenance. ``subject_key`` is unique per kind (an artist id for
    ``first_artist``, a genre for ``first_genre``, ``total`` for play counts)."""

    __tablename__ = "timemachine_milestones"

    user_id: Mapped[uuid.UUID] = _user()
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_key: Mapped[str] = mapped_column(String(120), nullable=False)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    label: Mapped[str | None] = mapped_column(String(500))
    occurred_at: Mapped[datetime] = mapped_column(nullable=False)
    precision: Mapped[str] = mapped_column(String(8), nullable=False, server_default="second")
    source_key: Mapped[str | None] = mapped_column(String(40))
    evidence: Mapped[dict[str, Any]] = _jsonb()
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    notified_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", MILESTONE_KINDS), name="kind"),
        CheckConstraint(_in("subject_kind", MILESTONE_SUBJECT_KINDS), name="subject_kind"),
        CheckConstraint(_in("precision", TIME_PRECISIONS), name="precision"),
        UniqueConstraint(
            "user_id", "kind", "subject_key", name="uq_timemachine_milestones_user_kind_subject"
        ),
        Index("ix_timemachine_milestones_user_occurred", "user_id", "occurred_at"),
    )


class TimeMachineForgotten(UUIDPrimaryKey, Base):
    """A forgotten-favorite candidate and its state. Dismissed rows survive recomputation."""

    __tablename__ = "timemachine_forgotten"

    user_id: Mapped[uuid.UUID] = _user()
    recording_key: Mapped[str] = mapped_column(String(80), nullable=False)
    track_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    external_recording_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str | None] = mapped_column(String(500))
    artist: Mapped[str | None] = mapped_column(String(500))
    score: Mapped[float] = mapped_column(REAL, nullable=False, server_default="0")
    evidence: Mapped[dict[str, Any]] = _jsonb()
    uncertain: Mapped[bool] = _false()
    uncertain_reason: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="candidate")
    surfaced_at: Mapped[datetime | None]
    rediscovered_at: Mapped[datetime | None]
    dismissed_at: Mapped[datetime | None]
    computed_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint(_in("state", FORGOTTEN_STATES), name="state"),
        UniqueConstraint("user_id", "recording_key", name="uq_timemachine_forgotten_user_recording"),
        Index("ix_timemachine_forgotten_user_state", "user_id", "state", "score"),
    )


class TimeMachineComparison(UUIDPrimaryKey, CreatedAt, Base):
    """A cached taste comparison (``cache_key`` = sha256 of parameters, time zone, data version and algorithm)."""

    __tablename__ = "timemachine_comparisons"

    user_id: Mapped[uuid.UUID] = _user()
    cache_key: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[dict[str, Any]] = _jsonb()
    expires_at: Mapped[datetime] = mapped_column(nullable=False)

    __table_args__ = (
        UniqueConstraint("user_id", "cache_key", name="uq_timemachine_comparisons_user_key"),
        Index("ix_timemachine_comparisons_expires", "expires_at"),
    )


# --- mixes ----------------------------------------------------------------------------------------------------------


class TimeMachineMix(UUIDPrimaryKey, Timestamps, Base):
    """A historical soundtrack definition: strategy, validated configuration, seed and periods. ``playlist_id`` is
    the playlist a dynamic mix keeps current; playlists saved from a snapshot are recorded on the snapshot
    (``saved_playlist_id``)."""

    __tablename__ = "timemachine_mixes"

    user_id: Mapped[uuid.UUID] = _user()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    config: Mapped[dict[str, Any]] = _jsonb()
    seed: Mapped[int] = _big()
    period: Mapped[list[Any]] = _jsonb("'[]'::jsonb")
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    preset: Mapped[str | None] = mapped_column(String(40))
    dynamic: Mapped[bool] = _false()
    refresh: Mapped[str | None] = mapped_column(String(16))
    playlist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("playlists.id", ondelete="SET NULL"))
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint(_in("strategy", MIX_STRATEGIES), name="strategy"),
        CheckConstraint(_in("origin", MIX_ORIGINS), name="origin"),
        CheckConstraint(_null_or_in("refresh", MIX_REFRESH), name="refresh"),
        Index("ix_timemachine_mixes_user", "user_id", "created_at"),
        Index(
            "ix_timemachine_mixes_playlist", "playlist_id", postgresql_where=text("playlist_id IS NOT NULL")
        ),
    )


class TimeMachineMixSnapshot(UUIDPrimaryKey, Base):
    """One generation of a mix, frozen: configuration, seed, algorithm and data version, coverage and counts."""

    __tablename__ = "timemachine_mix_snapshots"

    mix_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("timemachine_mixes.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = _user()
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    config: Mapped[dict[str, Any]] = _jsonb()
    seed: Mapped[int] = _big()
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    data_version: Mapped[int] = _big()
    coverage: Mapped[dict[str, Any]] = _jsonb()
    counts: Mapped[dict[str, Any]] = _jsonb()
    saved_playlist_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playlists.id", ondelete="SET NULL")
    )

    __table_args__ = (
        UniqueConstraint("mix_id", "number", name="uq_timemachine_mix_snapshots_mix_number"),
        Index("ix_timemachine_mix_snapshots_user", "user_id", "generated_at"),
    )


class TimeMachineMixEntry(Base):
    """One position of a mix snapshot (duplicates allowed). Owned through its snapshot (no ``user_id``)."""

    __tablename__ = "timemachine_mix_entries"

    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("timemachine_mix_snapshots.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    recording_key: Mapped[str] = mapped_column(String(80), nullable=False)
    track_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    external_recording_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str | None] = mapped_column(String(500))
    artist: Mapped[str | None] = mapped_column(String(500))
    album: Mapped[str | None] = mapped_column(String(500))
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence: Mapped[dict[str, Any]] = _jsonb()
    played_at: Mapped[datetime | None]
    substitution: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (CheckConstraint(_in("kind", ENTRY_KINDS), name="kind"),)


class TimeMachineSubstitution(UUIDPrimaryKey, Base):
    """A related version the person approved for a recording (``related_approved`` substitution)."""

    __tablename__ = "timemachine_substitutions"

    user_id: Mapped[uuid.UUID] = _user()
    recording_key: Mapped[str] = mapped_column(String(80), nullable=False)
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("user_id", "recording_key", name="uq_timemachine_substitutions_user_recording"),
        Index("ix_timemachine_substitutions_track", "track_id"),
    )


# --- personal content -----------------------------------------------------------------------------------------------


class TimeMachineImage(UUIDPrimaryKey, CreatedAt, Base):
    """An image the person attached to a chapter or memory, stored under
    ``paths.data_dir()/timemachine/images/<user id>/`` and served to its owner only."""

    __tablename__ = "timemachine_images"

    user_id: Mapped[uuid.UUID] = _user()
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    rel_path: Mapped[str] = mapped_column(String(500), nullable=False)
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)

    __table_args__ = (Index("ix_timemachine_images_user", "user_id", "created_at"),)


class TimeMachineChapter(UUIDPrimaryKey, Timestamps, Base):
    """A life chapter the person wrote (``end_day`` null while ongoing). Private; visible to others only through
    shares."""

    __tablename__ = "timemachine_chapters"

    user_id: Mapped[uuid.UUID] = _user()
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    start_day: Mapped[date] = mapped_column(Date, nullable=False)
    end_day: Mapped[date | None] = mapped_column(Date)
    start_precision: Mapped[str] = mapped_column(String(8), nullable=False, server_default="day")
    end_precision: Mapped[str | None] = mapped_column(String(8))
    image_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("timemachine_images.id", ondelete="SET NULL")
    )
    notes: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = _tags()

    __table_args__ = (
        CheckConstraint(_in("start_precision", CHAPTER_PRECISIONS), name="start_precision"),
        CheckConstraint(_null_or_in("end_precision", CHAPTER_PRECISIONS), name="end_precision"),
        CheckConstraint("end_day IS NULL OR end_day >= start_day", name="days"),
        Index("ix_timemachine_chapters_user_start", "user_id", "start_day"),
    )


class TimeMachineMemory(UUIDPrimaryKey, Timestamps, Base):
    """A memory the person wrote, with an optional approximate date and a reminder date. Generated summaries are
    never stored here."""

    __tablename__ = "timemachine_memories"

    user_id: Mapped[uuid.UUID] = _user()
    title: Mapped[str | None] = mapped_column(String(200))
    note: Mapped[str | None] = mapped_column(Text)
    image_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("timemachine_images.id", ondelete="SET NULL")
    )
    date_start: Mapped[date | None] = mapped_column(Date)
    date_end: Mapped[date | None] = mapped_column(Date)
    date_precision: Mapped[str | None] = mapped_column(String(8))
    tags: Mapped[list[str]] = _tags()
    remind_on: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (
        CheckConstraint(_null_or_in("date_precision", MEMORY_PRECISIONS), name="date_precision"),
        CheckConstraint("date_end IS NULL OR date_start IS NULL OR date_end >= date_start", name="dates"),
        Index("ix_timemachine_memories_user_date", "user_id", "date_start"),
        Index("ix_timemachine_memories_remind", "remind_on", postgresql_where=text("remind_on IS NOT NULL")),
    )


class TimeMachineRef(UUIDPrimaryKey, Base):
    """A reference from a memory or chapter to a track, album, artist, playlist, session, era, chapter, date range or
    recording. No foreign keys: ``ref_data`` keeps snapshot text so a deleted target still reads; the owner's service
    deletes refs with their owner."""

    __tablename__ = "timemachine_refs"

    user_id: Mapped[uuid.UUID] = _user()
    owner_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    ref_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ref_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ref_key: Mapped[str | None] = mapped_column(String(120))
    ref_data: Mapped[dict[str, Any]] = _jsonb()

    __table_args__ = (
        CheckConstraint(_in("owner_kind", REF_OWNER_KINDS), name="owner_kind"),
        CheckConstraint(_in("ref_kind", REF_KINDS), name="ref_kind"),
        Index("ix_timemachine_refs_owner", "owner_kind", "owner_id", "position"),
        Index("ix_timemachine_refs_user", "user_id"),
    )


class TimeMachineExclusion(UUIDPrimaryKey, CreatedAt, Base):
    """Something the person keeps out of Time Machine, applied at read time by every experience: a track, artist or
    album (``ref_id``), a recording (``ref_key``, a recording key) or a date range. ``label`` keeps what it was called
    when it was excluded, so the list reads after the target is gone."""

    __tablename__ = "timemachine_exclusions"

    user_id: Mapped[uuid.UUID] = _user()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ref_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ref_key: Mapped[str | None] = mapped_column(String(120))
    range_start: Mapped[date | None] = mapped_column(Date)
    range_end: Mapped[date | None] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(40), nullable=False, server_default="excluded")
    label: Mapped[str | None] = mapped_column(
        String(500)
    )  # what it was called when excluded (migration 0091)

    __table_args__ = (
        CheckConstraint(_in("kind", EXCLUSION_KINDS), name="kind"),
        CheckConstraint(_in("reason", EXCLUSION_REASONS), name="reason"),
        CheckConstraint(
            "(kind = 'range' AND range_start IS NOT NULL AND range_end IS NOT NULL AND range_end >= range_start)"
            " OR (kind <> 'range' AND (ref_id IS NOT NULL OR ref_key IS NOT NULL))",
            name="target",
        ),
        Index("ix_timemachine_exclusions_user", "user_id", "kind"),
    )


class TimeMachineShare(UUIDPrimaryKey, CreatedAt, Base):
    """An in-instance share of a frozen, redacted snapshot with one person or one role. Revoking removes access."""

    __tablename__ = "timemachine_shares"

    user_id: Mapped[uuid.UUID] = _user()
    subject_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    recipient_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    recipient_role: Mapped[str | None] = mapped_column(String(40))
    redactions: Mapped[dict[str, Any]] = _jsonb()
    snapshot: Mapped[dict[str, Any]] = _jsonb()
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("subject_kind", SHARE_SUBJECT_KINDS), name="subject_kind"),
        CheckConstraint("(recipient_user_id IS NULL) <> (recipient_role IS NULL)", name="recipient"),
        Index("ix_timemachine_shares_recipient", "recipient_user_id"),
        Index("ix_timemachine_shares_user", "user_id", "created_at"),
    )


class TimeMachineLedger(UUIDPrimaryKey, CreatedAt, Base):
    """Memory notifications and anniversaries already sent or held (``due_at`` during quiet hours): one row per kind,
    subject and period, so nothing fires twice. ``notification`` (migration 0092) holds a notification's title, body
    and data while it waits for the end of the person's quiet hours; it is cleared when it is sent or dropped."""

    __tablename__ = "timemachine_ledger"

    user_id: Mapped[uuid.UUID] = _user()
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_key: Mapped[str] = mapped_column(String(120), nullable=False)
    period_key: Mapped[str] = mapped_column(String(32), nullable=False)
    due_at: Mapped[datetime | None]
    sent_at: Mapped[datetime | None]
    notification: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "kind",
            "subject_key",
            "period_key",
            name="uq_timemachine_ledger_user_kind_subject_period",
        ),
        Index(
            "ix_timemachine_ledger_due",
            "due_at",
            postgresql_where=text("sent_at IS NULL AND due_at IS NOT NULL"),
        ),
    )
