"""Sonara Insights (Phase 43, spec §58): dashboards, reports with their recipients and frozen runs, saved filters,
exports, shares inside the server, links for people without an account, the analytics profile, achievements, the ledger
of things that happen once, stored answers of modules, and jobs.

None of these tables holds listening. Plays and their rollups are in ``listening_events`` and Time Machine's tables;
what is stored here is what a person set up (dashboards, reports, filters) and results frozen on request (report runs,
shares, link snapshots). Whatever names a track, artist, album, genre, playlist, device or storage location inside a JSON
column is an id without a foreign key: definitions are checked softly when they're read (``query/refs.py``) and
rewritten when two entities are merged (``services/insights/merges.py``).

The vocabularies below are the source of truth for services (``services/insights/registry.py`` re-exports them with their
labels); migration 0103 keeps frozen copies. ``docs/DATABASE.md`` ("Insights") describes every table.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    Double,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# --- vocabularies (migration 0103 keeps frozen copies) --------------------------------------------------------------

REPORT_SCOPES = ("personal", "administrative")
RECIPIENT_STATUSES = ("active", "declined")
RUN_STATUSES = ("queued", "running", "ready", "failed", "cancelled")
EXPORT_KINDS = ("history", "query", "report", "comparison", "taste", "library", "administrative")
EXPORT_FORMATS = (
    "csv",
    "json",
    "jsonl",
    "png",
    "svg",
    "pdf",
    "module",
)  # module (0111): one that a module writes
EXPORT_STATUSES = ("queued", "running", "ready", "failed", "cancelled", "expired")
SHARE_KINDS = ("report", "dashboard", "setup", "card")
LINK_KINDS = ("profile", "report", "card", "blend")
LINK_MODES = ("snapshot", "live")
PROFILE_VISIBILITIES = ("private", "unlisted", "public")
ACHIEVEMENT_BASES = ("native", "history")
CARD_KINDS = ("favorite_track", "favorite_artist", "top_tracks", "top_artists", "listening_time", "genres", "heatmap",
              "discovery", "achievement", "taste_profile", "blend")  # fmt: skip
EXTENSION_KINDS = ("metric", "dimension", "report", "widget", "billing", "export")
JOB_KINDS = ("query", "report", "export", "recount", "achievements", "extension", "snapshot", "playlist", "cleanup",
             "validate")  # fmt: skip
JOB_STATUSES = ("queued", "running", "waiting", "completed", "failed", "cancelled")
ACTIVE_JOB_STATUSES = ("queued", "running", "waiting")
JOB_ORIGINS = ("user", "system", "schedule", "flow")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _jsonb(default: str = "'{}'::jsonb") -> Any:
    return mapped_column(JSONB, nullable=False, server_default=text(default))


def _false() -> Any:
    return mapped_column(Boolean, nullable=False, server_default=text("false"))


def _user(*, primary_key: bool = False) -> Any:
    """Whose it is: goes with their account."""
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, primary_key=primary_key)


def _permissions() -> Any:
    """The permissions someone needs to open the row's content (empty: it's only the owner's own listening)."""
    return mapped_column(ARRAY(String(64)), nullable=False, server_default=text("'{}'::character varying[]"))


# --- what people set up ---------------------------------------------------------------------------------------------


class InsightsDashboard(UUIDPrimaryKey, Timestamps, Base):
    """A dashboard: ``config`` is its sections, widgets, period and filters (decisions §14.1), without results.
    ``template_key``: the built-in template it was made from; ``origin``: where an imported one came from;
    ``version`` guards edits (409 when someone saved in between)."""

    __tablename__ = "insights_dashboards"

    user_id: Mapped[uuid.UUID] = _user()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, server_default="")
    icon: Mapped[str | None] = mapped_column(String(40))
    config: Mapped[dict[str, Any]] = _jsonb()
    position: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_default: Mapped[bool] = _false()
    template_key: Mapped[str | None] = mapped_column(String(64))
    origin: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")

    __table_args__ = (
        Index("ix_insights_dashboards_user", "user_id", "position"),
        Index("uq_insights_dashboards_default", "user_id", unique=True, postgresql_where=text("is_default")),
    )


class InsightsReport(UUIDPrimaryKey, Timestamps, Base):
    """A saved report: widgets with one period and comparison (``config``), when it runs (``schedule``: a Sonara Flow
    schedule in its own time zone, null: only on request; the next time is the ``scheduled_tasks`` row with this id) and
    how it is delivered. ``scope`` administrative: it holds numbers that need a permission."""

    __tablename__ = "insights_reports"

    user_id: Mapped[uuid.UUID] = _user()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, server_default="")
    scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default="personal")
    config: Mapped[dict[str, Any]] = _jsonb()
    schedule: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    delivery: Mapped[dict[str, Any]] = _jsonb()
    formats: Mapped[list[str]] = _jsonb("'[]'::jsonb")
    keep_runs: Mapped[int] = mapped_column(Integer, nullable=False, server_default="12")
    last_run_at: Mapped[datetime | None]
    last_error: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))  # {code, message, at}
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")

    __table_args__ = (
        CheckConstraint(_in("scope", REPORT_SCOPES), name="scope"),
        CheckConstraint("keep_runs BETWEEN 1 AND 500", name="keep_runs"),
        Index("ix_insights_reports_user", "user_id", "created_at"),
    )


class InsightsReportRecipient(Base):
    """Someone else who gets a report. Their permissions are checked at every delivery and whenever they open a run;
    ``declined``: they don't want it any more."""

    __tablename__ = "insights_report_recipients"

    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("insights_reports.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = _user(primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    added_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("status", RECIPIENT_STATUSES), name="status"),
        Index("ix_insights_report_recipients_user", "user_id"),
    )


class InsightsReportRun(UUIDPrimaryKey, CreatedAt, Base):
    """One run of a report with its results as they were (``data``, at most 2 MB): it doesn't change when the numbers
    do. ``permissions``: what a reader must hold besides being the owner or a recipient. ``keep``: not deleted with the
    older runs."""

    __tablename__ = "insights_report_runs"

    report_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("insights_reports.id", ondelete="SET NULL")
    )
    user_id: Mapped[uuid.UUID] = _user()
    scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default="personal")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    period: Mapped[dict[str, Any]] = _jsonb()
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    warnings: Mapped[list[dict[str, Any]]] = _jsonb("'[]'::jsonb")
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))  # {code, message}
    origin: Mapped[dict[str, Any]] = _jsonb()
    calculation_version: Mapped[int] = mapped_column(Integer, nullable=False)
    permissions: Mapped[list[str]] = _permissions()
    keep: Mapped[bool] = _false()
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("scope", REPORT_SCOPES), name="scope"),
        CheckConstraint(_in("status", RUN_STATUSES), name="status"),
        Index("ix_insights_report_runs_report", "report_id", "created_at"),
        Index("ix_insights_report_runs_user", "user_id", "created_at"),
    )


class InsightsFilter(UUIDPrimaryKey, Timestamps, Base):
    """A saved filter: a condition tree for one dataset (``query/schema.py`` ``Node``)."""

    __tablename__ = "insights_filters"

    user_id: Mapped[uuid.UUID] = _user()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    dataset: Mapped[str] = mapped_column(String(64), nullable=False)
    tree: Mapped[dict[str, Any]] = _jsonb()

    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_insights_filters_user_name"),)


# --- files and sharing ----------------------------------------------------------------------------------------------


class InsightsExport(UUIDPrimaryKey, CreatedAt, Base):
    """A file made from Insights, kept under ``<data>/exports/insights/<id>/`` until ``expires_at``. ``permissions`` are
    checked again at every download."""

    __tablename__ = "insights_exports"

    user_id: Mapped[uuid.UUID] = _user()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    format: Mapped[str] = mapped_column(String(8), nullable=False)
    params: Mapped[dict[str, Any]] = _jsonb()
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    filename: Mapped[str | None] = mapped_column(String(200))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))  # {code, message}
    permissions: Mapped[list[str]] = _permissions()
    finished_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", EXPORT_KINDS), name="kind"),
        CheckConstraint(_in("format", EXPORT_FORMATS), name="format"),
        CheckConstraint(_in("status", EXPORT_STATUSES), name="status"),
        Index("ix_insights_exports_user", "user_id", "created_at"),
        Index("ix_insights_exports_expires", "expires_at", postgresql_where=text("expires_at IS NOT NULL")),
    )


class InsightsShare(UUIDPrimaryKey, CreatedAt, Base):
    """A frozen copy shown to people of this server: named ones (``insights_share_recipients``) or everybody with a
    role. ``data`` holds only what was shared; each reader's library restrictions are applied when they open it."""

    __tablename__ = "insights_shares"

    user_id: Mapped[uuid.UUID] = _user()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    data: Mapped[dict[str, Any]] = _jsonb()
    permissions: Mapped[list[str]] = _permissions()
    role: Mapped[str | None] = mapped_column(String(40))
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", SHARE_KINDS), name="kind"),
        Index("ix_insights_shares_user", "user_id", "created_at"),
        Index("ix_insights_shares_role", "role", postgresql_where=text("role IS NOT NULL")),
    )


class InsightsShareRecipient(Base):
    """Who a share is for."""

    __tablename__ = "insights_share_recipients"

    share_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("insights_shares.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = _user(primary_key=True)

    __table_args__ = (Index("ix_insights_share_recipients_user", "user_id"),)


class InsightsLink(UUIDPrimaryKey, CreatedAt, Base):
    """A link that works without an account. Only the token's SHA-256 is stored. ``config`` is the allowlist of what it
    shows; ``snapshot``: the frozen content, or (``live``) numbers up to ``delay_days`` ago. Uses are counted without
    addresses, ``last_used_on`` is a day. An instance restore revokes every link."""

    __tablename__ = "insights_links"

    user_id: Mapped[uuid.UUID] = _user()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    config: Mapped[dict[str, Any]] = _jsonb()
    snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="snapshot")
    delay_days: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    last_used_on: Mapped[date | None] = mapped_column(Date)
    uses: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint(_in("kind", LINK_KINDS), name="kind"),
        CheckConstraint(_in("mode", LINK_MODES), name="mode"),
        CheckConstraint("delay_days BETWEEN 0 AND 365", name="delay_days"),
        Index("uq_insights_links_token", "token_hash", unique=True),
        Index("ix_insights_links_user", "user_id", "created_at"),
    )


class InsightsProfile(Base):
    """What a person's public page shows of their statistics: everything off until they turn it on."""

    __tablename__ = "insights_profiles"

    user_id: Mapped[uuid.UUID] = _user(primary_key=True)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, server_default="private")
    config: Mapped[dict[str, Any]] = _jsonb()
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (CheckConstraint(_in("visibility", PROFILE_VISIBILITIES), name="visibility"),)


# --- cards (migration 0112) -----------------------------------------------------------------------------------------


class InsightsCardDesign(UUIDPrimaryKey, Timestamps, Base):
    """How somebody's statistics cards look (``design``: ``render.cards.CardDesign``). ``ref``: the template it came from.
    ``is_default``: the one used when none is chosen (at most one per person)."""

    __tablename__ = "insights_card_designs"

    user_id: Mapped[uuid.UUID] = _user()
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, server_default="")
    design: Mapped[dict[str, Any]] = _jsonb()
    ref: Mapped[str | None] = mapped_column(String(64))
    is_default: Mapped[bool] = _false()

    __table_args__ = (
        Index("ix_insights_card_designs_user", "user_id", "created_at"),
        Index(
            "uq_insights_card_designs_default", "user_id", unique=True, postgresql_where=text("is_default")
        ),
    )


class InsightsCard(UUIDPrimaryKey, CreatedAt, Base):
    """A statistics card somebody kept, as it was when it was made: ``data`` has the question (``ask``), what it says
    (``content``), what that names (``names``, ids), its pictures' ids, what the numbers rest on (``basis``) and what was hidden
    then (``hiding``). The picture is drawn when it's wanted. ``first_day`` to ``last_day``: the days it counted, so deleting
    them deletes it. ``job_key``: the same key gives the same card (a workflow's step that is tried again)."""

    __tablename__ = "insights_cards"

    user_id: Mapped[uuid.UUID] = _user()
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    data: Mapped[dict[str, Any]] = _jsonb()
    design: Mapped[dict[str, Any]] = _jsonb()
    first_day: Mapped[date | None] = mapped_column(Date)
    last_day: Mapped[date | None] = mapped_column(Date)
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    job_key: Mapped[str | None] = mapped_column(String(200))

    __table_args__ = (
        CheckConstraint(_in("kind", CARD_KINDS), name="kind"),
        Index("ix_insights_cards_user", "user_id", "created_at"),
        Index(
            "uq_insights_cards_key",
            "user_id",
            "job_key",
            unique=True,
            postgresql_where=text("job_key IS NOT NULL"),
        ),
    )


# --- things that happened -------------------------------------------------------------------------------------------


class InsightsAchievement(UUIDPrimaryKey, CreatedAt, Base):
    """A milestone a person reached, dated by the play that reached it. ``basis``: ``native`` plays only, or ``history``
    (imported plays count in it)."""

    __tablename__ = "insights_achievements"

    user_id: Mapped[uuid.UUID] = _user()
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_key: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    reached_on: Mapped[date] = mapped_column(Date, nullable=False)
    value: Mapped[float | None] = mapped_column(Double)
    basis: Mapped[str] = mapped_column(String(16), nullable=False, server_default="native")
    data: Mapped[dict[str, Any]] = _jsonb()
    seen_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("basis", ACHIEVEMENT_BASES), name="basis"),
        UniqueConstraint("user_id", "key", "subject_key", name="uq_insights_achievements_user_key_subject"),
        Index("ix_insights_achievements_reached", "user_id", "reached_on"),
    )


class InsightsAchievementState(Base):
    """When somebody's achievements were worked out (migration 0112): ``checked_at`` last of all, ``full_at`` the last time
    everything was (null: do it next). ``data``: what the next time compares with (plays until then, imported plays, the
    most played artist)."""

    __tablename__ = "insights_achievement_states"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    checked_at: Mapped[datetime | None]
    full_at: Mapped[datetime | None]
    data: Mapped[dict[str, Any]] = _jsonb()


class InsightsLedgerEntry(UUIDPrimaryKey, CreatedAt, Base):
    """Things that happen once (``services/insights/ledger.py``): a notification that was sent, an event that was
    announced. ``user_id`` null: about the server."""

    __tablename__ = "insights_ledger"

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    subject_key: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    period_key: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "kind",
            "subject_key",
            "period_key",
            name="uq_insights_ledger_once",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_insights_ledger_created", "created_at"),
    )


class InsightsExtensionResult(UUIDPrimaryKey, Base):
    """What a module last answered for one of its ``insights_extensions``. Modules are asked by jobs only; pages read
    this. Left out of backups: asked again."""

    __tablename__ = "insights_extension_results"

    module_id: Mapped[str] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), nullable=False)
    extension_key: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    params_hash: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))  # {code, message}
    computed_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    expires_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", EXTENSION_KINDS), name="kind"),
        UniqueConstraint(
            "module_id",
            "extension_key",
            "user_id",
            "params_hash",
            name="uq_insights_extension_results_asked",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_insights_extension_results_expires", "expires_at"),
    )


# --- jobs -----------------------------------------------------------------------------------------------------------


class InsightsJob(UUIDPrimaryKey, CreatedAt, Base):
    """A durable Insights job (``services/insights/jobs.py``). Celery (task ``insights.job``, queue ``insights``)
    carries its id; this row is the source of truth. ``user_id``: whose numbers it reads (null: the server's);
    ``permission``: holders see a job about the server. ``attempts`` counts claims, ``failures`` only runs that failed."""

    __tablename__ = "insights_jobs"

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    job_key: Mapped[str | None] = mapped_column(String(200))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    permission: Mapped[str | None] = mapped_column(String(64))
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    step: Mapped[str | None] = mapped_column(String(32))
    progress: Mapped[dict[str, Any]] = _jsonb()
    params: Mapped[dict[str, Any]] = _jsonb()
    result: Mapped[dict[str, Any]] = _jsonb()
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    waiting_for: Mapped[str | None] = mapped_column(String(32))  # slot | retry | a handler's reason
    next_attempt_at: Mapped[datetime | None]
    worker_id: Mapped[str | None] = mapped_column(String(128))
    heartbeat_at: Mapped[datetime | None]
    cancel_requested: Mapped[bool] = _false()
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", JOB_KINDS), name="kind"),
        CheckConstraint(_in("status", JOB_STATUSES), name="status"),
        CheckConstraint(_in("origin", JOB_ORIGINS), name="origin"),
        Index(
            "uq_insights_jobs_active_key",
            "job_key",
            unique=True,
            postgresql_where=text("job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting')"),
        ),
        Index("ix_insights_jobs_status", "status", "next_attempt_at"),
        Index("ix_insights_jobs_user", "user_id", "created_at"),
        Index("ix_insights_jobs_created", "created_at"),
    )
