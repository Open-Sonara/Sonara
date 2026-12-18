"""Rows for the tests of Insights' infrastructure pages (Phase 43): storage places, traffic, sizes, counters, downloads and
workflows, inserted directly and committed. Nothing here contacts the internet.

Everything that must never appear in an answer carries :data:`SECRET`: paths, buckets, prefixes, addresses, devices'
names."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import (
    AcquisitionLog,
    FlowExecution,
    FlowStep,
    FlowWorkflow,
    ServerMetricDay,
    StorageCategoryDay,
    StorageLocation,
    StorageProvider,
    StorageUsageRecord,
    TransferUsageRecord,
    User,
)

SECRET = "hush"
MB = 1_000_000
GIB = 1024**3
D = date(2026, 3, 18)  # insights_helpers.NOW's day, a Wednesday


def day(back: int) -> date:
    return D - timedelta(days=back)


def _save(db: Session, *rows: Any) -> None:
    db.add_all(rows)
    db.commit()


def provider(db: Session, name: str = "Cloud", *, flavor: str = "generic", **more: Any) -> StorageProvider:
    row = StorageProvider(name=name, kind=more.pop("kind", "s3"), flavor=flavor,
                          endpoint_url=f"https://{SECRET}.example.test", region=f"{SECRET}-1", **more)  # fmt: skip
    _save(db, row)
    return row


def location(db: Session, at: StorageProvider, name: str = "Music bucket", **more: Any) -> StorageLocation:
    row = StorageLocation(provider_id=at.id, name=name, bucket=f"{SECRET}-bucket", prefix=f"{SECRET}/prefix",
                          enabled=True, **more)  # fmt: skip
    if at.kind == "local":
        row.bucket, row.prefix, row.base_path = None, "", f"/{SECRET}/music"
    _save(db, row)
    return row


def sent(db: Session, on: date, *, at: StorageLocation | None = None, user: User | None = None, device: Any = None,
         media: str = "audio", purpose: str = "interactive", delivery: str = "proxied", network: str | None = "remote",
         exact: int = 0, estimated: int = 0, requests: int = 0, links: int = 0) -> None:  # fmt: skip
    _save(db, TransferUsageRecord(
        day=on, location_id=at.id if at else None, user_id=user.id if user else None, device_id=device,
        media_type=media, traffic_class=purpose, delivery=delivery, network=network, exact_bytes=exact,
        estimated_bytes=estimated, requests=requests, presigns=links,
    ))  # fmt: skip


def size(db: Session, on: date, category: str, size_bytes: int | None, *, at: StorageLocation | None = None,
         files: int | None = 1) -> None:  # fmt: skip
    _save(db, StorageCategoryDay(
        day=on, category=category, location_id=at.id if at else None, bytes=size_bytes,
        objects=files if size_bytes is not None else None, basis="counted",
        measured_at=datetime.combine(on, time(4), UTC),
    ))  # fmt: skip


def usage(db: Session, on: date, at: StorageLocation, **counters: int) -> None:
    _save(db, StorageUsageRecord(day=on, location_id=at.id, **counters))


def metric(db: Session, on: date, name: str, *dims: str, n: int = 1, ms: int = 0, top: int = 0) -> None:
    d1, d2, d3 = (*dims, "", "", "")[:3]
    _save(db, ServerMetricDay(day=on, metric=name, d1=d1, d2=d2, d3=d3, count=n, sum_ms=ms, max_ms=top))


def step(db: Session, on: date, event: str, *, user: User | None = None, hour: int = 12, **more: Any) -> None:
    """One step of a download (``acquisition_log``)."""
    _save(db, AcquisitionLog(
        at=datetime.combine(on, time(hour), UTC), event=event, job_id=more.pop("job_id", uuid.uuid4()),
        provider=more.pop("provider", "youtube"), requester_id=user.id if user else None, **more,
    ))  # fmt: skip


def workflow(db: Session, owner: User | None, name: str, **more: Any) -> FlowWorkflow:
    row = FlowWorkflow(owner_id=owner.id if owner else None, scope="personal" if owner else "system", name=name,
                       draft={}, **more)  # fmt: skip
    _save(db, row)
    return row


def run_of(db: Session, of: FlowWorkflow, at: datetime, state: str = "completed", *, ms: int = 1000,
           steps: tuple[tuple[str, str, str | None], ...] = (), **more: Any) -> FlowExecution:  # fmt: skip
    """A run that ended at ``at``. ``steps``: (node type, state, error code)."""
    row = FlowExecution(
        workflow_id=of.id, state=state, trigger_kind=more.pop("trigger", "schedule"), trigger_label=f"{SECRET} song",
        correlation_id=uuid.uuid4(), started_at=at - timedelta(milliseconds=ms), finished_at=at, running_ms=ms, **more,
    )  # fmt: skip
    db.add(row)
    db.flush()
    for index, (node, ended, code) in enumerate(steps):
        db.add(FlowStep(
            execution_id=row.id, node_id=f"n{index}", node_type=node, state=ended,
            error={"code": code, "message": f"{SECRET} message"} if code else None,
            started_at=at - timedelta(milliseconds=ms), finished_at=at,
        ))  # fmt: skip
    db.commit()
    return row
