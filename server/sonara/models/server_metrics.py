"""What the server counts about itself (Phase 43, Sonara Insights): daily totals, sizes and the download log.

None of it names a person's listening, a track title or a file: dimensions are codes and ids. See
``services/metrics.py``, ``services/storage/sizes.py``, ``services/library/snapshots.py`` and
``services/acquisition_log.py``, which are the only writers.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, UUIDPrimaryKey

STORAGE_CATEGORIES = (
    "audio", "audio_held", "video", "artwork", "replica", "variant", "media_cache", "transcode_cache", "staging",
    "quality_backup", "vault", "backup", "export", "database",
)  # fmt: skip
SIZE_BASES = ("counted", "walked", "reported")
ACQUISITION_EVENTS = ("requested", "started", "failed", "completed", "skipped", "retried", "cancelled")
ACQUISITION_BASES = ("recorded", "backfilled")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class ServerMetricDay(Base):
    """A metric's total of a UTC day and up to three dimensions (empty text: the metric has no such dimension).

    ``count`` is how often it happened, ``sum_ms`` and ``max_ms`` the time it took where time is measured (for
    ``streams`` and ``queue_depth``: the sampled values, see ``services/metrics.py``)."""

    __tablename__ = "server_metric_days"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    metric: Mapped[str] = mapped_column(String(24), primary_key=True)
    d1: Mapped[str] = mapped_column(String(160), primary_key=True, server_default="")
    d2: Mapped[str] = mapped_column(String(160), primary_key=True, server_default="")
    d3: Mapped[str] = mapped_column(String(160), primary_key=True, server_default="")
    count: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    sum_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    max_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")

    __table_args__ = (Index("ix_server_metric_days_metric_day", "metric", "day"),)


class StorageCategoryDay(UUIDPrimaryKey, Base):
    """How much space one kind of data took on a day, per storage location (null: the server's own folders).

    ``bytes`` is null when it couldn't be measured that day (a folder too large to walk in time, a location that
    didn't answer); ``basis`` says how it's known: ``counted`` from the sizes in the database, ``walked`` by adding
    up a folder, ``reported`` by PostgreSQL or a provider. ``unsized``: how many of the objects have no known size (the
    bytes are then at least that much). ``location_id`` has no foreign key, so the totals of past
    days stay right after a location is removed."""

    __tablename__ = "storage_category_days"

    day: Mapped[date] = mapped_column(Date, nullable=False)
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    location_id: Mapped[uuid.UUID | None]
    bytes: Mapped[int | None] = mapped_column(BigInteger)
    objects: Mapped[int | None] = mapped_column(BigInteger)
    unsized: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    basis: Mapped[str] = mapped_column(String(12), nullable=False)
    measured_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("day", "category", "location_id", name="uq_storage_category_days_dims",
                         postgresql_nulls_not_distinct=True),
        CheckConstraint(_in("category", STORAGE_CATEGORIES), name="category"),
        CheckConstraint(_in("basis", SIZE_BASES), name="basis"),
    )  # fmt: skip


class LibrarySnapshot(UUIDPrimaryKey, Base):
    """The library's totals on a day: the whole library (``root_id`` null) or one library folder.

    ``data`` has one key per section (``totals``, ``files``…); sections are written apart and merged, so a job can
    add its own (the library health numbers) without touching the others."""

    __tablename__ = "library_snapshots"

    day: Mapped[date] = mapped_column(Date, nullable=False)
    root_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("library_roots.id", ondelete="CASCADE"))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    computed_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("day", "root_id", name="uq_library_snapshots_day_root", postgresql_nulls_not_distinct=True),
        Index("ix_library_snapshots_root", "root_id", postgresql_where=text("root_id IS NOT NULL")),
    )  # fmt: skip


class AcquisitionLog(UUIDPrimaryKey, Base):
    """What happened to downloads, one row per step, kept after the download list is cleared (append-only).

    ``job_id`` ties the steps of one request together (no foreign key: the job may be gone). There's no link, title,
    server path or error text here, only codes, ids and numbers. ``basis`` ``backfilled``: written once from what the
    server still knew when the log began."""

    __tablename__ = "acquisition_log"

    at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    event: Mapped[str] = mapped_column(String(12), nullable=False)
    job_id: Mapped[uuid.UUID | None]
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    module_id: Mapped[str | None] = mapped_column(String(100))
    media: Mapped[str] = mapped_column(String(8), nullable=False, server_default="audio")
    failure_kind: Mapped[str | None] = mapped_column(String(16))
    attempt: Mapped[int | None] = mapped_column(SmallInteger)
    seconds: Mapped[int | None] = mapped_column(Integer)
    bytes: Mapped[int | None] = mapped_column(BigInteger)
    origin_kind: Mapped[str] = mapped_column(String(24), nullable=False, server_default="person")
    automatic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    requester_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    recording_key: Mapped[str | None] = mapped_column(String(80))
    quality: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    basis: Mapped[str] = mapped_column(String(12), nullable=False, server_default="recorded")

    __table_args__ = (
        CheckConstraint(_in("event", ACQUISITION_EVENTS), name="event"),
        CheckConstraint(_in("basis", ACQUISITION_BASES), name="basis"),
        Index("ix_acquisition_log_at", "at"),
        Index("ix_acquisition_log_job", "job_id", postgresql_where=text("job_id IS NOT NULL")),
        Index("ix_acquisition_log_requester", "requester_id", "at",
              postgresql_where=text("requester_id IS NOT NULL")),
        Index("ix_acquisition_log_track", "track_id", postgresql_where=text("track_id IS NOT NULL")),
    )  # fmt: skip
