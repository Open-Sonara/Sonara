"""Durable Blend jobs (``blend_jobs``, decisions §5.3): taste profiles, comparisons, generations, discoveries,
reconstructions, recaps, influence, covers and clean-up. Celery (task ``blend.job`` on queue ``blend``) carries only the
id; the row is the source of truth. Built like Time Machine's jobs, with these differences:

* **No person's scope around a job.** A handler's session is unrestricted. Whatever is read for one participant is read
  inside ``with ctx.as_person(user):`` (their library restrictions and imported-history choice), one person at a time.
* **Failures are counted apart from claims** (``failures``/``attempts``), so a long job handed from worker to worker,
  or one that waits, doesn't use up its tries.
* **Out-of-date generations stop.** ``blends.generation_version`` grows with every request; a ``generate`` job remembers
  the version it started from. When it changed, ``ctx.checkpoint`` and ``ctx.lock_blend`` end the job ``superseded``, and
  whenever a generation ends while a newer version is asked for, exactly one follow-up starts.
* **Jobs whose reading went out of date start over.** :func:`start_over` (somebody deleted their listening history) has a
  running job stop at its next checkpoint or lock, without storing anything more, and queues the same job again from the
  beginning; whoever follows it sees it start over and then its result.

**Writing a handler.** Register it at import time (every module of the package is imported before jobs run)::

    @jobs.handler("generate")
    def run(ctx: JobContext) -> dict[str, Any]:
        tastes = taste.for_blend(ctx.db, ctx.blend, purpose="generation")
        for n, member in enumerate(tastes.values()):
            ...                                       # one unit of work
            ctx.checkpoint(percent=10 + n)            # commit, honour cancel and newer requests
        blend = ctx.lock_blend()                      # last check, then the row stays locked until the job is done
        snapshot = ...                                # write the new playlist
        service.record_generated(ctx.db, blend, snapshot, job=ctx.job)
        return {"snapshot_id": str(snapshot.id)}      # merged into job.result; committed together with the above

``ctx.checkpoint`` commits, refreshes the heartbeat and tells clients (at most every 2 s); it stops the handler when the
job was cancelled, out of date, taken over by another worker or ran longer than 15 minutes (it continues in a new run
from ``ctx.progress``). ``ctx.wait(reason, retry_in=…)`` parks the job, ``ctx.retry(message)`` tries again with backoff
(:data:`MAX_FAILURES` failures at most), ``ctx.fail(message, code=…)`` gives up. A ``SonaraError`` fails the job; other
exceptions count as a failure and retry. A generation that fails leaves the last playlist in place and is reported by
``service.record_failure`` from here: handlers don't.

**Locks** are always taken in this order: the Blend's row, then jobs, members, snapshots. At most
``blend.max_concurrent_jobs`` jobs run at once (advisory locks ``(44, 1..N)``).

**Tests.** ``tests/blend_helpers.run_jobs_inline(dispatched)`` runs queued messages in-process.
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import pkgutil
import threading
import time
import uuid
import zlib
from collections.abc import Callable, Iterable, Iterator
from datetime import date, datetime, timedelta
from typing import Any, NoReturn

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import BlendArchived, BlendRefreshTooSoon, NotFound, SonaraError
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import Blend, BlendGuest, BlendJob, BlendMember, User
from sonara.services.blend import config, refresh, registry
from sonara.worker import dispatch

logger = logging.getLogger("sonara.blend.jobs")

TASK = "blend.job"
QUEUE = "blend"
STALE_AFTER = timedelta(minutes=10)
HEARTBEAT_EVERY_S = 30.0
RUN_BUDGET_S = 900.0  # a run hands a long job on to a new task after this long (tests may lower it)
MAX_FAILURES = 3
RETRY_BASE = timedelta(minutes=1)
RETRY_MAX = timedelta(hours=1)
SLOT_RETRY = timedelta(minutes=1)
KEEP_FINISHED = timedelta(days=30)
LOCK_CLASS = 44
FINAL = ("completed", "failed", "cancelled", "superseded")
OPEN_BLEND = ("active", "paused")
STOPPED_TOO_OFTEN = "The worker stopped too many times."
DISABLED = "Blend is turned off."
CLOSED = "This Blend is archived or has ended."
RUN_WHILE_OFF = ("member_cleanup",)  # removing a former participant's data always runs
# what makes no sense in an archived or ended Blend
STOP_WHEN_CLOSED = ("generate", "discover", "preview", "challenge")
ASKED = ("manual", "flow", "retry")  # someone wants it now: refused with a reason, never postponed
FLOW_ORIGIN = "_flow_origin"  # params key: the Sonara Flow step a job was started from (recursion limits)
NEXT = "_next"  # params key of a running generation: the request the follow-up answers
DIRTY = "_dirty"  # progress key of a running generation: the Blend's dirty state it took over
AGAIN = (
    "_again"  # params key of a running job asked to stop: it is queued again from the beginning (start_over)
)

Handler = Callable[["JobContext"], dict[str, Any] | None]

_handlers: dict[str, Handler] = {}
_loaded = False
_loading = False
_load_lock = threading.RLock()

# The partial unique index on job_key as a literal predicate (bound parameters break ON CONFLICT matching once psycopg
# prepares the statement).
_ACTIVE_KEY = text(
    "job_key IS NOT NULL AND status IN (" + ", ".join(f"'{s}'" for s in registry.ACTIVE_JOB_STATUSES) + ")"
)

__all__ = [
    "LOCK_CLASS",
    "MAX_FAILURES",
    "QUEUE",
    "TASK",
    "JobContext",
    "active",
    "active_generation",
    "as_person",
    "blend_lock_key",
    "cancel",
    "create",
    "create_or_get",
    "handler",
    "handler_for",
    "listing",
    "load_modules",
    "profile_lock_key",
    "prune",
    "reconcile",
    "register",
    "request_refresh",
    "run",
    "start_over",
    "visible",
    "wake",
]


def _signed_crc(value: str) -> int:
    crc = zlib.crc32(value.encode())
    return crc - (1 << 32) if crc >= (1 << 31) else crc


def blend_lock_key(blend_id: uuid.UUID) -> int:
    """Second key of a Blend's advisory lock ``(44, key)``, for work that spans transactions (writing the playlist
    itself locks the Blend's row instead)."""
    return _signed_crc(f"blend:{blend_id}")


def profile_lock_key(user_id: uuid.UUID) -> int:
    """Second key of a person's profile lock ``(44, key)``."""
    return _signed_crc(f"taste:{user_id}")


# --- registration ---------------------------------------------------------------------------------------------------


def register(kind: str, fn: Handler) -> None:
    """Register the handler of a job kind (one per kind; the same function again is harmless)."""
    if kind not in registry.JOB_KINDS:
        raise ValueError(f"unknown Blend job kind {kind!r}")
    current = _handlers.get(kind)
    if current is not None and (current.__module__, current.__qualname__) != (fn.__module__, fn.__qualname__):
        raise ValueError(f"a handler for Blend {kind} jobs is already registered")
    _handlers[kind] = fn


def handler(kind: str) -> Callable[[Handler], Handler]:
    """:func:`register` as a decorator."""

    def decorate(fn: Handler) -> Handler:
        register(kind, fn)
        return fn

    return decorate


def load_modules() -> None:
    """Import every module of the package (``taste`` included) once, so their registrations have run. Who asks meanwhile
    waits for all of them."""
    global _loaded, _loading
    if _loaded:
        return
    with _load_lock:
        if _loaded or _loading:  # loading: a module looks up a handler while it is imported (same thread)
            return
        import sonara.services.blend as package

        _loading = True
        try:
            for info in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
                if not info.name.rsplit(".", 1)[-1].startswith("_"):
                    importlib.import_module(info.name)
            _loaded = True
        finally:
            _loading = False


def handler_for(kind: str) -> Handler | None:
    load_modules()
    return _handlers.get(kind)


# --- people's scopes ------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def as_person(db: Session, user: User) -> Iterator[None]:
    """Read for one participant: their library restrictions, and their imported history as far as they let
    recommendations use it. One person at a time, never around several."""
    from sonara.services import imported_history, restrictions

    with imported_history.using("recommendations"), restrictions.scoped(db, user):
        yield


# --- creating and controlling ---------------------------------------------------------------------------------------


def _enqueue(db: Session, job_id: uuid.UUID) -> None:
    dispatch.enqueue_after_commit(db, TASK, queue=QUEUE, job_id=str(job_id))


def _changed(db: Session, job: BlendJob) -> None:
    from sonara.services.blend import events

    events.job_changed(db, job)


def _with_flow_origin(params: dict[str, Any] | None) -> dict[str, Any]:
    """A job started from a Sonara Flow step keeps the step's origin: its events carry it, so a workflow on
    ``blend.refreshed`` that refreshes a Blend stops at Flow's chain limit."""
    from sonara.services.collections.jobs import flow_origin

    out = dict(params or {})
    raw = flow_origin()
    if raw is not None and FLOW_ORIGIN not in out:
        out[FLOW_ORIGIN] = raw
    return out


def create_or_get(
    db: Session,
    kind: str,
    *,
    blend_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    job_key: str | None = None,
    params: dict[str, Any] | None = None,
    origin: str = "system",
    actor_id: uuid.UUID | None = None,
    priority: int = 0,
    enqueue: bool = True,
) -> tuple[BlendJob, bool]:
    """A new queued job, or the active one holding ``job_key``: ``(job, created)``. Sent to a worker after commit unless
    ``enqueue`` is false. Keys look like ``"<kind>:<id>[:<more>]"``. For a new playlist use
    :func:`request_refresh` instead. ``params`` are never shown to anyone, but they're stored: no names, no taste."""
    if kind not in registry.JOB_KINDS:
        raise ValueError(f"unknown Blend job kind {kind!r}")
    if origin not in registry.JOB_ORIGINS:
        raise ValueError(f"unknown Blend job origin {origin!r}")
    if blend_id is None and user_id is None:
        raise ValueError("a Blend job is about a Blend or a person")
    params = _with_flow_origin(params)
    values = {"kind": kind, "status": "queued", "job_key": job_key, "origin": origin, "blend_id": blend_id,
              "user_id": user_id, "requested_by_id": actor_id, "params": params,
              "priority": max(-100, min(100, priority))}  # fmt: skip
    for _ in range(3):
        stmt = insert(BlendJob).values(id=uuid.uuid4(), **values)
        if job_key is not None:
            stmt = stmt.on_conflict_do_nothing(index_elements=[BlendJob.job_key], index_where=_ACTIVE_KEY)
        inserted = db.execute(stmt.returning(BlendJob.id)).scalar()
        if inserted is not None:
            job = db.get(BlendJob, inserted)
            assert job is not None
            if enqueue:
                _enqueue(db, job.id)
            _changed(db, job)
            return job, True
        assert job_key is not None
        existing = active(db, job_key)
        if existing is not None:
            return existing, False
        # it finished in between: try again
    raise RuntimeError("could not create a Blend job")


def create(db: Session, kind: str, **kwargs: Any) -> BlendJob:
    """Like :func:`create_or_get`, returning only the job."""
    return create_or_get(db, kind, **kwargs)[0]


def active(db: Session, job_key: str) -> BlendJob | None:
    """The active job holding ``job_key``."""
    return db.scalar(
        select(BlendJob)
        .where(BlendJob.job_key == job_key, BlendJob.status.in_(registry.ACTIVE_JOB_STATUSES))
        .execution_options(populate_existing=True)
    )


def generation_key(blend_id: uuid.UUID) -> str:
    return f"generate:{blend_id}"


def active_generation(db: Session, blend_id: uuid.UUID) -> BlendJob | None:
    """The generation that is waiting or running for this Blend."""
    return active(db, generation_key(blend_id))


def visible(db: Session, user: User, job_id: uuid.UUID) -> BlendJob:
    """A job the person may see: of a Blend they're in (not the private kinds), or their own profile's or preview.
    NotFound otherwise."""
    from sonara.services.blend import access

    job = db.get(BlendJob, job_id)
    if job is not None:
        if job.kind in ("profile", "preview") and job.user_id == user.id:
            return job
        if (
            job.blend_id is not None
            and job.kind not in registry.PRIVATE_JOB_KINDS
            and access.member_of(db, job.blend_id, user) is not None
        ):
            return job
    raise NotFound("Job not found.")


def listing(db: Session, blend_id: uuid.UUID, *, limit: int = 20) -> list[BlendJob]:
    """The latest jobs of a Blend as its participants may see them (the private kinds are left out), newest first."""
    return list(
        db.scalars(
            select(BlendJob)
            .where(BlendJob.blend_id == blend_id, BlendJob.kind.not_in(registry.PRIVATE_JOB_KINDS))
            .order_by(BlendJob.created_at.desc(), BlendJob.id.desc())
            .limit(limit)
        )
    )


def _lock_blend(db: Session, blend_id: uuid.UUID | None) -> Blend | None:
    if blend_id is None:
        return None
    db.flush()  # populate_existing would drop changes that aren't written yet
    return db.scalar(
        select(Blend).where(Blend.id == blend_id).with_for_update().execution_options(populate_existing=True)
    )


def _read_people_again(db: Session) -> None:
    """Have the session read memberships, accounts and guests again when they're next used. It keeps what it has loaded, also
    after a commit, and somebody may have turned a switch off, left or been deactivated since. (Nothing may be unwritten.)"""
    for row in list(db.identity_map.values()):
        if isinstance(row, BlendMember | BlendGuest | User):
            db.expire(row)


def _lock_job(db: Session, job_id: uuid.UUID) -> BlendJob | None:
    db.flush()
    return db.scalar(
        select(BlendJob)
        .where(BlendJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def cancel(db: Session, job: BlendJob) -> BlendJob:
    """Cancel a job: at once when it isn't running, else at its next checkpoint. What the generation had taken over
    to answer goes back to the Blend (its next refresh covers it). Whether the caller may is their check."""
    blend = _lock_blend(db, job.blend_id) if job.kind == "generate" else None
    row = _lock_job(db, job.id)
    if row is None or row.status in FINAL:
        return job if row is None else row
    if row.status == "running":
        row.cancel_requested = True
        row.params = {
            k: v for k, v in (row.params or {}).items() if k != AGAIN
        }  # cancelled, not started over
        if blend is not None:  # what was asked for until now is what's being cancelled: no follow-up for it
            row.generation_version = blend.generation_version
            row.params = {k: v for k, v in (row.params or {}).items() if k != NEXT}
        db.flush()
        _changed(db, row)
        return row
    _finish(db, row, "cancelled", blend=blend)
    return row


def start_over(db: Session, blend_ids: Iterable[uuid.UUID], kinds: Iterable[str]) -> int:
    """Have these Blends' active jobs of these kinds start over from the beginning: what they have read may be gone
    (somebody deleted their listening history). A running one stops at its next checkpoint or lock, so it stores nothing
    more, and is queued again as the same job; one that is queued or waits starts from the beginning when it runs. The
    caller holds the Blends' rows (locks in order: the Blends, then jobs), so a job that has locked its Blend for its last
    write has finished before this. Returns how many jobs it touched."""
    ids, wanted = sorted(set(blend_ids)), tuple(kinds)
    if not ids or not wanted:
        return 0
    rows = db.scalars(
        select(BlendJob)
        .where(
            BlendJob.blend_id.in_(ids),
            BlendJob.kind.in_(wanted),
            BlendJob.status.in_(registry.ACTIVE_JOB_STATUSES),
        )
        .order_by(BlendJob.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for row in rows:
        if row.status == "running":
            row.cancel_requested = True
            row.params = {**(row.params or {}), AGAIN: True}
        else:  # nothing it noted on the way may be used
            row.progress = {k: v for k, v in (row.progress or {}).items() if k == DIRTY}
    db.flush()
    return len(rows)


def _again(job: BlendJob, stop: _Stop | None) -> bool:
    """Whether a job that stopped is to start over (:func:`start_over`) rather than end ``cancelled``."""
    if not job.cancel_requested or not (job.params or {}).get(AGAIN):
        return False
    # the job or its Blend is gone, the Blend closed or Blend was turned off: there's nothing to start over for
    return not isinstance(stop, _Gone) and not (isinstance(stop, _Cancelled) and stop.message)


def _start_again(db: Session, job: BlendJob) -> None:
    job.status, job.worker_id, job.cancel_requested, job.step = "queued", None, False, None
    job.params = {k: v for k, v in (job.params or {}).items() if k != AGAIN}
    job.progress = {k: v for k, v in (job.progress or {}).items() if k == DIRTY}
    job.waiting_for, job.next_attempt_at, job.heartbeat_at = None, None, utcnow()
    db.flush()
    _enqueue(db, job.id)
    _changed(db, job)


def wake(db: Session, job: BlendJob) -> bool:
    """Queue a waiting job now. False when it wasn't waiting."""
    if job.status != "waiting":
        return False
    job.status, job.waiting_for, job.next_attempt_at, job.worker_id = "queued", None, None, None
    db.flush()
    _enqueue(db, job.id)
    _changed(db, job)
    return True


# --- asking for a new playlist --------------------------------------------------------------------------------------


def request_refresh(
    db: Session, blend: Blend, trigger: str, *, actor: User | None = None, now: datetime | None = None
) -> BlendJob | None:
    """Ask for a new playlist: the one way to start a generation. Returns the job that will answer, or None when the
    request was noted for later.

    * At most one generation per Blend is active (key ``generate:<blend>``). One that hasn't started yet answers this
      request too. One that is running is out of date when someone asks for a playlist or something important changed
      (``registry.SUPERSEDING``): it stops (``superseded``) and exactly one follow-up starts, however many requests came
      in meanwhile. Lesser changes wait for the next refresh.
    * ``manual``, ``flow`` and ``retry`` start now or raise: BlendArchived, or BlendRefreshTooSoon within the server's
      ``manual_cooldown_minutes`` of the last playlist (``retry`` after a failure is always possible). Asking again
      while a generation somebody asked for is still active returns that one.
    * ``created`` starts now. Every other trigger keeps ``min_interval_hours`` after the last playlist: too early, it's
      noted for then (``next_refresh_at``). For a Blend that is paused, archived or ended, and while Blend is off,
      nothing happens.

    The caller checks that ``actor`` may (``access``, need ``generate``)."""
    from sonara.services.blend import service

    if trigger not in registry.TRIGGERS:
        raise ValueError(f"unknown Blend trigger {trigger!r}")
    now = now or utcnow()
    locked = _lock_blend(db, blend.id)
    limits = config.settings(db)
    if locked is None or not limits.enabled:
        return None
    blend = locked
    asked = trigger in ASKED
    if blend.status not in OPEN_BLEND:
        if asked:
            raise BlendArchived(CLOSED, details={"status": blend.status})
        return None
    current = active_generation(db, blend.id)
    running = current is not None and current.status == "running"
    urgent = (
        running and trigger in registry.SUPERSEDING
    )  # what's being made is out of date, whatever the settings say
    if blend.status == "paused" and not asked and trigger != "created" and not urgent:
        return None
    if current is not None and current.cancel_requested:
        pass  # it ends soon without a playlist; this request becomes its follow-up
    elif asked and current is not None and current.origin in ("user", "flow"):
        if current.status == "waiting" and current.waiting_for == "retry":
            wake(db, current)
        return current
    if asked and not (trigger == "retry" and blend.last_error):
        _cooldown(blend, limits.manual_cooldown_minutes, now)
    postponed = running and not urgent and trigger != "created"
    if not asked and trigger != "created" and not running:
        postponed = service.earliest_automatic(blend, limits, now=now) > now
    if postponed:
        service.note_dirty(blend, trigger, now=now)
        service.plan(blend, limits, now=now)
        db.flush()
        return None
    blend.generation_version += 1
    origin = {"manual": "user", "retry": "user", "flow": "flow"}.get(trigger, "system")
    actor_id = actor.id if actor is not None else None
    if current is not None:
        return _answer_with(db, current, trigger, origin=origin, actor_id=actor_id)
    blend.next_refresh_at = service.next_regular(blend, now)
    stored = trigger if asked else refresh.trigger_of([trigger, *(blend.dirty_reasons or [])])
    job, _ = create_or_get(
        db, "generate", blend_id=blend.id, job_key=generation_key(blend.id), origin=origin, actor_id=actor_id,
        params={"trigger": stored}, priority=10 if asked or trigger == "created" else 0,
    )  # fmt: skip
    return job


def _cooldown(blend: Blend, minutes: int, now: datetime) -> None:
    if blend.last_generated_at is None or minutes <= 0:
        return
    retry_at = blend.last_generated_at + timedelta(minutes=minutes)
    if retry_at > now:
        raise BlendRefreshTooSoon(
            "This Blend just got a new playlist. Try again a little later.",
            details={"retry_at": utc_iso(retry_at)},
        )


def _answer_with(
    db: Session, current: BlendJob, trigger: str, *, origin: str, actor_id: uuid.UUID | None
) -> BlendJob:
    """A generation is active already: one that hasn't started takes the request over; a running one is out of date
    now (its version) and leaves the request to the follow-up."""
    params = dict(current.params or {})
    if current.status == "running":
        before = dict(params.get(NEXT) or {})
        asks = _with_flow_origin({"origin": origin, "actor_id": str(actor_id) if actor_id else None})
        if before and origin == "system":  # who asked for it stays who asked
            asks = {**{k: v for k, v in asks.items() if k == FLOW_ORIGIN and before.get("origin") == "system"},
                    **before}  # fmt: skip
        triggers = [t for t in (before.get("trigger"), trigger) if t]
        params[NEXT] = {**asks, "trigger": refresh.trigger_of(triggers)}
        current.params = params
        db.flush()
        return current
    params["trigger"] = refresh.trigger_of([t for t in (params.get("trigger"), trigger) if t])
    if origin != "system":
        current.origin, current.requested_by_id = origin, actor_id
        current.priority = max(current.priority, 10)
        params = _with_flow_origin(params)
    current.params = params
    db.flush()
    if current.status == "waiting" and current.waiting_for == "retry":
        wake(db, current)
    return current


# --- running --------------------------------------------------------------------------------------------------------


class _Stop(Exception):
    pass


class _Gone(_Stop):
    """The job's row, its Blend or its person was deleted."""


class _Cancelled(_Stop):
    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or "cancelled")
        self.message = message


class _Superseded(_Stop):
    pass


class _HandOff(_Stop):
    pass


class _Lost(_Stop):
    """Another worker took the job over."""


class _Wait(_Stop):
    def __init__(self, waiting_for: str, retry_at: datetime | None) -> None:
        super().__init__(waiting_for)
        self.waiting_for, self.retry_at = waiting_for, retry_at


class _Retry(_Stop):
    def __init__(self, message: str, delay: timedelta | None, code: str = "internal_error") -> None:
        super().__init__(message)
        self.message, self.delay, self.code = message, delay, code


class _Fail(_Stop):
    def __init__(self, message: str, code: str = "generation_failed") -> None:
        super().__init__(message)
        self.message, self.code = message, code


class JobContext:
    """What a handler gets: the session (unrestricted), the job, its Blend and the controls."""

    def __init__(self, db: Session, job: BlendJob, *, worker_id: str) -> None:
        self.db = db
        self.job = job
        self.worker_id = worker_id
        self._started = time.monotonic()

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.job.params or {})

    @property
    def progress(self) -> dict[str, Any]:
        return {k: v for k, v in (self.job.progress or {}).items() if k != DIRTY}

    @property
    def trigger(self) -> str:
        """What a generation answers."""
        return str((self.job.params or {}).get("trigger") or "manual")

    @property
    def dirty_reasons(self) -> list[str]:
        """Everything that had changed since the last playlist when this generation started."""
        taken = (self.job.progress or {}).get(DIRTY) or {}
        return [str(r) for r in taken.get("reasons") or []]

    @property
    def blend(self) -> Blend:
        """The job's Blend, not locked (ValueError for jobs without one)."""
        if self.job.blend_id is None:
            raise ValueError("this job has no Blend")
        blend = self.db.get(Blend, self.job.blend_id)
        if blend is None:
            raise _Gone()
        return blend

    @property
    def user(self) -> User:
        """The person a ``profile`` or ``member_cleanup`` job is about."""
        if self.job.user_id is None:
            raise ValueError("this job has no person")
        user = self.db.get(User, self.job.user_id)
        if user is None:
            raise _Gone()
        return user

    def as_person(self, user: User) -> contextlib.AbstractContextManager[None]:
        """Read for one participant (:func:`as_person`)."""
        return as_person(self.db, user)

    def _check(self) -> None:
        flags = self.db.execute(
            select(BlendJob.cancel_requested, BlendJob.worker_id, BlendJob.generation_version,
                   Blend.generation_version.label("wanted"), Blend.status)
            .outerjoin(Blend, Blend.id == BlendJob.blend_id)
            .where(BlendJob.id == self.job.id)
        ).one_or_none()  # fmt: skip
        if flags is None:
            raise _Gone()
        if flags.worker_id != self.worker_id:
            raise _Lost()
        if flags.cancel_requested:
            raise _Cancelled()
        if self.job.kind in STOP_WHEN_CLOSED and flags.status not in OPEN_BLEND:
            raise _Cancelled(CLOSED)
        if self.job.kind == "generate" and flags.generation_version != flags.wanted:
            raise _Superseded()

    def step(self, step: str) -> None:
        """Enter a named step (committed, published)."""
        self.checkpoint(step=step, publish=True)

    def checkpoint(self, *, step: str | None = None, publish: bool = False, **progress: Any) -> None:
        """Merge ``progress`` (``percent``, counts, where to go on), commit, refresh the heartbeat, tell clients, then
        stop the handler when it should (see the module). Call it between consistent units of work. ``progress`` is
        stored: ids and numbers, no names."""
        from sonara.services.blend import events

        job = self.job
        if progress:
            job.progress = {**(job.progress or {}), **{k: (str(v) if isinstance(v, uuid.UUID | date) else v)
                                                       for k, v in progress.items()}}  # fmt: skip
        if step is not None:
            job.step = step[:32]
        job.heartbeat_at = utcnow()
        self.db.flush()
        if publish:
            events.job_changed(self.db, job)
        else:
            events.job_progress(self.db, job)
        self.db.commit()
        _read_people_again(self.db)
        self._check()
        if time.monotonic() - self._started > RUN_BUDGET_S:
            raise _HandOff()

    def should_stop(self) -> bool:
        """Whether the job was cancelled or is out of date, without raising (inside a long unit of work)."""
        try:
            self._check()
        except _Stop:
            return True
        return False

    def lock_blend(self) -> Blend:
        """Lock the Blend's row for the final write and check once more that this job is still wanted (it ends
        ``superseded`` or ``cancelled`` otherwise). The lock holds until the handler returns and everything is
        committed together, so no newer request and no change of who takes part can slip in between. Don't call
        ``checkpoint`` after it: that commits and lets go."""
        if self.job.blend_id is None:
            raise ValueError("this job has no Blend")
        blend = _lock_blend(self.db, self.job.blend_id)
        if blend is None:
            raise _Gone()
        _read_people_again(self.db)
        self._check()
        return blend

    def wait(self, waiting_for: str, *, retry_in: timedelta | None = None,
             retry_at: datetime | None = None) -> NoReturn:  # fmt: skip
        """Park the job until ``retry_at``/``retry_in`` (None: until :func:`wake`); the work so far is committed."""
        when = retry_at or (utcnow() + retry_in if retry_in is not None else None)
        self.db.flush()
        self.db.commit()
        raise _Wait(waiting_for[:32], when)

    def retry(
        self, message: str, *, delay: timedelta | None = None, code: str = "temporary_problem"
    ) -> NoReturn:
        """Try again later (a failure: :data:`MAX_FAILURES` at most)."""
        raise _Retry(message, delay, code)

    def fail(self, message: str, *, code: str = "generation_failed") -> NoReturn:
        """Fail the job now. ``message`` is shown to the participants: no names, and what to do about it."""
        raise _Fail(message, code)


class _Heartbeat:
    """Keeps the heartbeat fresh while one long unit of work runs (a thread with its own sessions)."""

    def __init__(self, job_id: uuid.UUID, worker: str) -> None:
        self.job_id, self.worker = job_id, worker
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="blend-job-heartbeat", daemon=True)

    def _run(self) -> None:
        from sonara.db.session import session_scope

        while not self._stop.wait(HEARTBEAT_EVERY_S):
            try:
                with session_scope() as db:
                    db.execute(
                        update(BlendJob)
                        .where(BlendJob.id == self.job_id, BlendJob.worker_id == self.worker)
                        .values(heartbeat_at=utcnow())
                    )
            except Exception:
                logger.debug("blend job heartbeat failed", exc_info=True)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()


class _Slot:
    """A job slot: a session-level advisory lock ``(44, n)`` for n in 1..max_concurrent_jobs, held by a connection of
    its own while the job runs."""

    def __init__(self, limit: int) -> None:
        self.limit = max(1, limit)
        self.conn: Any = None
        self.key: int | None = None

    def acquire(self) -> bool:
        from sonara.db.session import get_engine

        self.conn = get_engine().connect()
        for key in range(1, self.limit + 1):
            if self.conn.execute(
                text("SELECT pg_try_advisory_lock(:c, :k)"), {"c": LOCK_CLASS, "k": key}
            ).scalar():
                self.conn.commit()
                self.key = key
                return True
        self.conn.rollback()
        self.conn.close()
        self.conn = None
        return False

    def release(self) -> None:
        if self.conn is None:
            return
        try:
            if self.key is not None:
                self.conn.execute(text("SELECT pg_advisory_unlock(:c, :k)"), {"c": LOCK_CLASS, "k": self.key})
                self.conn.commit()
        except Exception:
            logger.debug("blend job slot release failed", exc_info=True)
        finally:
            self.conn.close()
            self.conn = None


def _worker_name(worker_id: str | None) -> str:
    import os
    import socket

    return (worker_id or f"{socket.gethostname()}:{os.getpid()}")[:100] + f":{uuid.uuid4().hex[:8]}"


def _backoff(failures: int, delay: timedelta | None) -> timedelta:
    if delay is not None:
        return delay
    return min(RETRY_MAX, RETRY_BASE * (1 << min(max(0, failures - 1), 10)))


def run(job_id: uuid.UUID, *, worker_id: str | None = None) -> str:
    """Celery entry point: take a job slot, claim the job, run its handler, record the outcome. Returns the status it
    ended in (``skipped``: it wasn't queued; ``gone``: it was deleted meanwhile; ``lost``: another worker has it)."""
    from sonara.db.session import session_scope

    load_modules()
    worker = _worker_name(worker_id)
    with session_scope() as db:
        limit = config.settings(db).max_concurrent_jobs
    slot = _Slot(limit)
    if not slot.acquire():
        with session_scope() as db:
            parked = db.execute(
                update(BlendJob)
                .where(BlendJob.id == job_id, BlendJob.status == "queued")
                .values(status="waiting", waiting_for="slot", next_attempt_at=utcnow() + SLOT_RETRY)
                .returning(BlendJob.id)
            ).scalar()
            row = db.get(BlendJob, parked) if parked is not None else None
            if row is not None:
                _changed(db, row)
        return "waiting" if parked is not None else "skipped"
    try:
        return _run_claimed(job_id, worker)
    finally:
        slot.release()
        _wake_slot_waiter()


def _claim(db: Session, job_id: uuid.UUID, worker: str) -> BlendJob | None:
    """Mark a queued job running. A generation notes the version it starts from and takes over what had changed in
    the Blend, so whatever changes from now on is told apart."""
    from sonara.services.blend import signals

    seen = db.execute(select(BlendJob.kind, BlendJob.blend_id).where(BlendJob.id == job_id)).one_or_none()
    if seen is None:
        return None
    blend = _lock_blend(db, seen.blend_id) if seen.kind == "generate" else None
    job = _lock_job(db, job_id)
    if job is None or job.status != "queued":
        return None
    now = utcnow()
    first = job.started_at is None
    job.status, job.worker_id, job.heartbeat_at = "running", worker, now
    job.waiting_for, job.next_attempt_at = None, None
    job.started_at = job.started_at or now
    job.attempts += 1
    if blend is not None:
        job.generation_version = blend.generation_version
        _take_dirty(blend, job)
    db.flush()
    if blend is not None and first and blend.status in OPEN_BLEND and config.enabled(db):
        with _inside_flow_origin(job):
            signals.send(db, blend, "generation_started", job_id=job.id,
                         trigger=str((job.params or {}).get("trigger") or "manual"))  # fmt: skip
    _changed(db, job)
    return job


def _parse_time(value: Any) -> datetime | None:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None


def _take_dirty(blend: Blend, job: BlendJob) -> None:
    if not blend.dirty_since and not blend.dirty_reasons:
        return
    taken = (job.progress or {}).get(DIRTY) or {}
    reasons = list(dict.fromkeys([*(taken.get("reasons") or []), *(blend.dirty_reasons or [])]))
    times = [t for t in (_parse_time(taken.get("since")), blend.dirty_since) if t is not None]
    since = utc_iso(min(times)) if times else None
    job.progress = {**(job.progress or {}), DIRTY: {"reasons": reasons, "since": since}}
    blend.dirty_since, blend.dirty_reasons = None, []


def _return_dirty(blend: Blend, job: BlendJob) -> None:
    """The generation didn't make a playlist: what it was to answer is open again."""
    taken = (job.progress or {}).get(DIRTY)
    if not taken:
        return
    times = [t for t in (_parse_time(taken.get("since")), blend.dirty_since) if t is not None]
    blend.dirty_reasons = list(dict.fromkeys([*(taken.get("reasons") or []), *(blend.dirty_reasons or [])]))
    blend.dirty_since = min(times) if times else utcnow()
    job.progress = {k: v for k, v in (job.progress or {}).items() if k != DIRTY}


@contextlib.contextmanager
def _inside_flow_origin(job: BlendJob) -> Iterator[None]:
    from sonara.services.collections.jobs import inside_origin

    with inside_origin((job.params or {}).get(FLOW_ORIGIN)):
        yield


def _run_claimed(job_id: uuid.UUID, worker: str) -> str:
    from sonara.db.session import session_scope

    with session_scope() as db:
        if _claim(db, job_id, worker) is None:
            return "skipped"
    with session_scope() as db, _Heartbeat(job_id, worker):
        job = db.get(BlendJob, job_id)
        if job is None:
            return "gone"
        kind = job.kind
        fn = handler_for(kind)
        ctx = JobContext(db, job, worker_id=worker)
        with _inside_flow_origin(job):
            stop: _Stop | None = None
            result: dict[str, Any] = {}
            try:
                if not config.enabled(db) and kind not in RUN_WHILE_OFF:
                    raise _Cancelled(DISABLED)
                ctx._check()
                if fn is None:
                    raise _Fail(f"Blend {kind.replace('_', ' ')} jobs aren't available in this version.",
                                "not_available")  # fmt: skip
                result = fn(ctx) or {}
                db.flush()
            except _Stop as exc:
                stop = exc
            except SonaraError as exc:
                stop = _Fail(exc.message, exc.code)
            except Exception as exc:
                logger.exception("blend job failed", extra={"job_id": str(job_id), "kind": kind})
                stop = _Retry(f"{type(exc).__name__}: {exc}", None)
            if stop is not None:
                db.rollback()
            return _stopped(db, job_id, stop, worker, result=result)


def _stopped(
    db: Session, job_id: uuid.UUID, stop: _Stop | None, worker: str, *, result: dict[str, Any]
) -> str:
    """Record how a run ended. ``stop`` None: the handler returned; its work is still uncommitted in ``db`` and is
    committed together with the job's end."""
    seen = db.execute(select(BlendJob.kind, BlendJob.blend_id).where(BlendJob.id == job_id)).one_or_none()
    blend = _lock_blend(db, seen.blend_id) if seen is not None and seen.kind == "generate" else None
    job = _lock_job(db, job_id)
    if job is None:  # deleted together with its Blend or person
        db.rollback()
        return "gone"
    if job.worker_id != worker or isinstance(stop, _Lost):  # someone else has it: leave it to them
        db.rollback()
        return "lost"
    if stop is None:
        job.result = {**{k: v for k, v in (job.result or {}).items() if k != "code"}, **result}
        _finish(db, job, "completed", blend=blend)
    elif _again(job, stop):
        _start_again(db, job)
    elif isinstance(stop, _Cancelled | _Gone) or job.cancel_requested:
        _finish(db, job, "cancelled", blend=blend, error=getattr(stop, "message", None))
    elif isinstance(stop, _Superseded):
        _finish(db, job, "superseded", blend=blend)
    elif isinstance(stop, _Fail):
        _finish(db, job, "failed", blend=blend, error=stop.message, code=stop.code)
    elif isinstance(stop, _Retry):
        job.failures += 1
        job.result = {**(job.result or {}), "code": stop.code}
        if job.failures >= MAX_FAILURES:
            _finish(db, job, "failed", blend=blend, error=stop.message, code=stop.code)
        else:
            _park(db, job, "retry", utcnow() + _backoff(job.failures, stop.delay), error=stop.message)
    elif isinstance(stop, _Wait):
        _park(db, job, stop.waiting_for, stop.retry_at)
    elif isinstance(stop, _HandOff):
        job.status, job.worker_id = "queued", None
        db.flush()
        _enqueue(db, job.id)
        _changed(db, job)
    status = job.status
    db.commit()
    return status


def _park(
    db: Session, job: BlendJob, reason: str, until: datetime | None, *, error: str | None = None
) -> None:
    job.status, job.waiting_for, job.next_attempt_at, job.worker_id = "waiting", reason, until, None
    if error is not None:
        job.error = error[:2000]
    db.flush()
    _changed(db, job)


def _finish(db: Session, job: BlendJob, status: str, *, blend: Blend | None, error: str | None = None,
            code: str = "generation_failed") -> None:  # fmt: skip
    """End a job (both rows are locked by the caller, the Blend first). For a generation: what it didn't answer goes
    back to the Blend, a failure is recorded there, and when a newer version was asked for, one follow-up starts."""
    from sonara.services.blend import service

    job.status, job.finished_at, job.worker_id = status, utcnow(), None
    job.waiting_for, job.next_attempt_at = None, None
    job.error = None if status in ("completed", "superseded") or error is None else error[:2000]
    if status == "failed":
        job.result = {**(job.result or {}), "code": code}
    if job.kind == "generate" and blend is not None:
        if status == "completed":
            job.progress = {k: v for k, v in (job.progress or {}).items() if k != DIRTY}
        else:
            _return_dirty(blend, job)
        db.flush()
        if status == "failed":
            service.record_failure(db, blend, code, error or "", job=job)
        _follow_up(db, blend, job)
    db.flush()
    _changed(db, job)


def _follow_up(db: Session, blend: Blend, job: BlendJob) -> None:
    if job.generation_version is None or job.generation_version == blend.generation_version:
        return
    if blend.status not in OPEN_BLEND or not config.enabled(db):
        return
    wanted = (job.params or {}).get(NEXT) or {}
    actor = wanted.get("actor_id")
    params: dict[str, Any] = {
        "trigger": wanted.get("trigger") or refresh.trigger_of(blend.dirty_reasons or []),
        # an explicit empty origin: this follow-up answers the request, not the workflow that started the old run
        FLOW_ORIGIN: wanted.get(FLOW_ORIGIN),
    }
    create_or_get(db, "generate", blend_id=blend.id, job_key=generation_key(blend.id), params=params,
                  origin=str(wanted.get("origin") or "system"), actor_id=uuid.UUID(actor) if actor else None,
                  priority=10)  # fmt: skip


def _wake_slot_waiter() -> None:
    """A slot came free: queue the most important job waiting for one."""
    from sonara.db.session import session_scope

    try:
        with session_scope() as db:
            job = db.scalar(
                select(BlendJob)
                .where(BlendJob.status == "waiting", BlendJob.waiting_for == "slot")
                .order_by(BlendJob.priority.desc(), BlendJob.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is not None:
                wake(db, job)
    except Exception:
        logger.debug("waking a blend job waiting for a slot failed", exc_info=True)


def reconcile(db: Session) -> int:
    """Scheduler tick: give running jobs whose worker stopped sending heartbeats another run (a failure; after
    :data:`MAX_FAILURES` they fail), send lost queued jobs again and queue waiting jobs whose time has come. One
    indexed lookup when nothing is pending. Returns how many it touched."""
    now = utcnow()
    stale_before = now - STALE_AFTER
    stale = or_(BlendJob.heartbeat_at.is_(None), BlendJob.heartbeat_at < stale_before)
    touched = 0
    candidates = db.execute(
        select(BlendJob.id, BlendJob.kind, BlendJob.blend_id)
        .where(BlendJob.status == "running", stale)
        .order_by(BlendJob.created_at)
    ).all()
    for job_id, kind, blend_id in candidates:
        blend = _lock_blend(db, blend_id) if kind == "generate" else None
        job = _lock_job(db, job_id)
        if job is None or job.status != "running" or (job.heartbeat_at and job.heartbeat_at >= stale_before):
            continue
        touched += 1
        if _again(job, None):
            _start_again(db, job)
            continue
        if job.cancel_requested:
            _finish(db, job, "cancelled", blend=blend)
            continue
        job.failures += 1
        if job.failures >= MAX_FAILURES:
            _finish(db, job, "failed", blend=blend, error=STOPPED_TOO_OFTEN, code="worker_stopped")
            continue
        job.status, job.worker_id, job.heartbeat_at = "queued", None, now
        db.flush()
        _enqueue(db, job.id)
    for job in db.scalars(
        select(BlendJob)
        .where(BlendJob.status == "queued", BlendJob.created_at < stale_before, stale)
        .with_for_update(skip_locked=True)
    ):
        job.heartbeat_at = now
        _enqueue(db, job.id)
        touched += 1
    for job in db.scalars(
        select(BlendJob)
        .where(
            BlendJob.status == "waiting",
            BlendJob.next_attempt_at.is_not(None),
            BlendJob.next_attempt_at <= now,
        )
        .with_for_update(skip_locked=True)
    ):
        job.status, job.waiting_for, job.next_attempt_at, job.heartbeat_at = "queued", None, None, now
        _enqueue(db, job.id)
        touched += 1
    db.flush()
    return touched


def prune(db: Session, *, now: datetime | None = None) -> int:
    """Delete jobs that ended more than :data:`KEEP_FINISHED` ago (a step of ``blend.tick``)."""
    result = db.execute(
        delete(BlendJob).where(
            BlendJob.status.in_(FINAL),
            func.coalesce(BlendJob.finished_at, BlendJob.created_at) < (now or utcnow()) - KEEP_FINISHED,
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)
