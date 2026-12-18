"""The stream authorization step (Phase 34, spec §50.21.6-7, §50.21.10).

Every stream request (``/tracks/{id}/stream``, ``/videos/{id}/stream``, and ``/stream-info`` as a dry run) goes
through a :class:`Guard` when :func:`active` (an enabled allowance, a protective action in force, a stream or link
rate limit, abnormal usage detection, or the budget's suspension) or when remote storage is in use (then only the
stream leases are kept, for "pause background work during remote streams"). A local-only server without any of
that never builds one: streaming is exactly as before.

The steps, in order:

1. **Rate limits** per account: stream authorization requests (``storage_protection.stream_requests_per_minute``)
   and temporary links (``signed_urls_per_minute``); 429 ``rate_limited``.
2. **Decisions** (:func:`quota.decide`) for each readable copy and how it would be delivered.
3. **The ordered fallback** when the first copy is refused because an allowance ran out, walking the allowances'
   actions: ``prefer_local`` (a copy on this server or in its cache), ``other_location`` (another location marked
   "may serve as a paid fallback"; never silently another paid provider), ``emergency`` (the emergency bytes),
   ``require_approval`` (refuse and ask administrators), ``block_cloud`` (stop). ``reduce_quality`` and
   ``force_proxy`` already applied below ``low_percent``. Outage failover is unchanged: when the first copy is
   allowed, later copies are tried in order as before, each within its own allowances.
4. **Concurrency leases** (:mod:`~sonara.services.storage.streams`) for ``purpose=stream`` GET requests; 429
   ``stream_limit``.
5. **Reservations** before bytes flow: exact and bounded for files Sonara sends and proxied streams (a
   :class:`~sonara.services.storage.quota.Budget` grows in steps), estimated for direct streaming (the size of what's
   linked, counted once per link lifetime).

Refusals are :class:`~sonara.services.storage.quota.PlaybackDenied` (403 ``quota_exhausted``,
``approval_required``, ``playback_restricted``, ``prefetch_disabled``, ``offline_disabled``, ``video_restricted``;
503 ``cloud_playback_suspended``, ``quota_unavailable``; 429 ``stream_limit``). Their side effects (asking for
approval, notifying administrators, events) are written in a session of their own, since the request's session
rolls back with the error.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import logging
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import anyio
import redis
from sqlalchemy import exists, select
from sqlalchemy.orm import Session
from starlette.responses import Response
from starlette.types import Message, Receive, Scope, Send

from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import StorageLocation, StorageProtectiveAction, StorageProvider, TransferAllowance, User
from sonara.services.storage import protection, quota, streams
from sonara.services.storage.quota import Decision, PlaybackDenied

logger = logging.getLogger("sonara.storage.enforce")

ACTIVE_TTL_S = 10.0
PURPOSES = ("stream", "prefetch", "offline", "sync")


# --- is anything configured? ----------------------------------------------------------------------------------------

_active: tuple[float, bool] | None = None
_active_lock = threading.Lock()


def active(db: Session) -> bool:
    """Whether stream authorization has anything to enforce (cached per process for :data:`ACTIVE_TTL_S`)."""
    global _active
    with _active_lock:
        if _active is not None and time.monotonic() - _active[0] < ACTIVE_TTL_S:
            return _active[1]
    cfg = protection.settings(db)
    in_force = exists().where(
        StorageProtectiveAction.lifted_at.is_(None), StorageProtectiveAction.until > utcnow()
    )
    value = bool(
        cfg.stream_requests_per_minute
        or cfg.signed_urls_per_minute
        or cfg.detection_enabled
        or db.scalar(select(exists().where(TransferAllowance.enabled.is_(True))))
        or db.scalar(select(in_force))
        or protection.budget_suspended(db, anywhere=True)
    )
    with _active_lock:
        _active = (time.monotonic(), value)
    return value


def invalidate() -> None:
    """Forget every per-process cache (after allowances, protective actions or settings change)."""
    global _active
    with _active_lock:
        _active = None
    quota.invalidate()
    protection.invalidate()


# --- request facts --------------------------------------------------------------------------------------------------


def purpose_of(request: Any) -> str:
    """``purpose`` from the query (``stream``, ``prefetch``, ``offline``, ``sync``; the routers validate it). Phase 39:
    a request whose URL can't carry it (``/rest``, Subsonic apps) sets ``request.state.stream_purpose`` instead,
    which comes first."""
    if request is None:
        return "stream"
    value = getattr(getattr(request, "state", None), "stream_purpose", None)
    if value not in PURPOSES:
        value = request.query_params.get("purpose")
    return value if value in PURPOSES else "stream"


def session_key(request: Any, device_id: uuid.UUID | None) -> str | None:
    """What identifies one playing device: the Connect device id, else the sign-in, else the API key, else (Phase 39,
    ``/rest``, which has neither) what the route set on ``request.state.stream_session`` (one app's credential)."""
    if device_id is not None:
        return f"device:{device_id}"
    state = getattr(request, "state", None)
    auth = getattr(state, "auth", None)
    if auth is not None:
        if getattr(auth, "session", None) is not None:
            return f"session:{auth.session.id}"
        if getattr(auth, "api_key", None) is not None:
            return f"key:{auth.api_key.id}"
    stream_session = getattr(state, "stream_session", None)
    return stream_session if isinstance(stream_session, str) and stream_session else None


def network_of(request: Any) -> str:
    """``local`` or ``remote`` from the routing builder's ``core.network.client_network`` (34a); ``unknown`` until
    it's merged. Only ever used to count streams, never to grant anything."""
    try:
        module = importlib.import_module("sonara.core.network")
    except ImportError:
        return "unknown"
    try:
        return str(module.client_network(request))
    except Exception:
        return "unknown"


def _range_start(request: Any) -> tuple[int | None, bool]:
    """The first byte a ``Range`` header asks for, and whether it's open-ended (``bytes=N-``)."""
    header = request.headers.get("range") if request is not None else None
    if not header or not header.strip().lower().startswith("bytes="):
        return None, False
    first = header.split("=", 1)[1].split(",")[0].strip()
    start, _, end = first.partition("-")
    try:
        return (int(start) if start else None), not end.strip()
    except ValueError:
        return None, False


# --- the guard ------------------------------------------------------------------------------------------------------


@dataclass
class _Planned:
    copies: list[Any] = field(default_factory=list)
    decisions: dict[int, Decision] = field(default_factory=dict)


class Guard:
    """The authorization of one stream request. Built by :func:`guard_for`; the stream path asks it which copies
    may play (:meth:`plan`), whether a copy may stream direct (:meth:`direct_ok`), and wraps what's sent
    (:meth:`on_direct`, :meth:`budget`, :meth:`serve_file`)."""

    def __init__(self, db: Session, request: Any, *, user: User, device_id: uuid.UUID | None, asset: Any,
                 track_id: uuid.UUID | None, media_type: str, enforcing: bool, preview: bool = False) -> None:  # fmt: skip
        self.db = db
        self.request = request
        self.user = user
        self.device_id = device_id
        self.asset = asset
        self.track_id = track_id
        self.media_type = media_type
        self.enforcing = enforcing
        self.preview = preview
        self.purpose = purpose_of(request)
        self.settings = protection.settings(db)
        self.session_key = session_key(request, device_id)
        self.method = getattr(request, "method", "GET") if request is not None else "GET"
        self._decisions: dict[tuple[uuid.UUID | None, str, bool], Decision] = {}
        self._planned: _Planned | None = None
        self._lease_done = False
        self.denial: PlaybackDenied | None = None
        self.first: Decision | None = None

    # --- step 1: rate limits ----------------------------------------------------------------------------------

    def begin(self) -> Guard:
        if self.enforcing and self.settings.stream_requests_per_minute:
            RateLimiter(get_redis()).consume(Limit(f"stream-auth:{self.user.id}",
                                                   self.settings.stream_requests_per_minute, 60))  # fmt: skip
        return self

    # --- step 2 and 3: decisions and the ordered fallback -----------------------------------------------------

    def decision(self, location: StorageLocation | None, delivery: str, *, cloud: bool,
                 nbytes: int = 0, emergency: bool = False) -> Decision:  # fmt: skip
        key = (location.id if location is not None else None, delivery, emergency)
        found = self._decisions.get(key)
        if found is None:
            if not self.enforcing:
                found = Decision(delivery=delivery)
            else:
                found = quota.decide(self.db, user=self.user, device_id=self.device_id, track_or_video=self.asset,
                                     location=location, purpose=self.purpose, delivery=delivery, nbytes_hint=nbytes,
                                     cloud=cloud, emergency=emergency)  # fmt: skip
            self._decisions[key] = found
        return found

    def plan(self, found: Sequence[Any], delivery_of: Callable[[Any], str]) -> list[Any]:
        """The copies that may play, best first (``media.Copy``). Raises the refusal when none may."""
        readable = [c for c in found if c.readable and (c.local_path is None or c.local_path.is_file())]
        planned = _Planned()
        self._planned = planned
        if not readable or not self.enforcing:
            planned.copies = list(found)
            return planned.copies
        decided = [(c, self.decision(c.location, delivery_of(c), cloud=c.remote, nbytes=int(c.size or 0)))
                   for c in readable]  # fmt: skip
        first_copy, first = decided[0]
        self.first = first
        # Copies nobody can read stay at the end: the stream path skips them, but they still decide the error when
        # nothing plays (archived rather than unavailable).
        unreadable = [c for c in found if all(c is not r for r in readable)]

        def settle(chosen: list[tuple[Any, Decision]]) -> list[Any]:
            planned.copies = [c for c, _ in chosen] + unreadable
            planned.decisions = {id(c): d for c, d in chosen}
            return planned.copies

        if first.allow:
            return settle([(c, d) for c, d in decided if d.allow])
        if first.code == "cloud_suspended":
            local = [(c, d) for c, d in decided if not c.remote and d.allow]
            if local:
                return settle(local)
            raise self._refuse(
                first, "Cloud playback is suspended right now, and this has no copy on this server."
            )
        if first.code != "quota_exhausted":
            raise self._refuse(first)
        for action in first.actions:
            if action == "prefer_local":
                chosen = [(c, d) for c, d in decided if not c.remote and d.allow]
            elif action == "other_location":
                chosen = [(c, d) for c, d in decided
                          if c.remote and c is not first_copy and c.location.paid_fallback and d.allow]  # fmt: skip
            elif action == "emergency" and first.emergency_available:
                urgent = self.decision(first_copy.location, delivery_of(first_copy), cloud=first_copy.remote,
                                       nbytes=int(first_copy.size or 0), emergency=True)  # fmt: skip
                chosen = [(first_copy, urgent)] if urgent.allow else []
                if chosen:
                    self._notify_emergency(first)
            elif action == "require_approval":
                self._ask_approval(first)
                raise self._refuse(
                    first,
                    code="approval_required",
                    message=f"{first.message} An administrator has been asked to approve more.",
                )
            elif action == "block_cloud":
                break
            else:
                continue
            if chosen:
                return settle(chosen)
        raise self._refuse(first)

    def admits(self, copy: Any) -> bool:
        return self._planned is None or not self.enforcing or id(copy) in self._planned.decisions

    def decision_of(self, copy: Any) -> Decision | None:
        if self._planned is None:
            return None
        return self._planned.decisions.get(id(copy))

    @property
    def quality(self) -> str | None:
        return self.first.quality if self.first is not None and self.first.allow else None

    # --- refusals ---------------------------------------------------------------------------------------------

    def _refuse(
        self, decision: Decision, message: str | None = None, *, code: str | None = None
    ) -> PlaybackDenied:
        reason = code or decision.code or "quota_exhausted"
        details = {**decision.details, "enforcement": decision.enforcement}
        if reason in ("quota_exhausted", "approval_required"):
            details["what_to_do"] = ("Ask an administrator for more, play music stored on this server, or wait until "
                                     f"{decision.details.get('resets_at', 'the allowance resets')}.")  # fmt: skip
            if not self.preview:
                self._exhausted_side_effects(decision)
        error = PlaybackDenied(reason, message or decision.message or "This can't be streamed right now.",
                               details=details)  # fmt: skip
        self.denial = error
        return error

    def _side_session(self, work: Callable[[Session], None]) -> None:
        """Side effects of a refusal, in their own transaction (the request's rolls back with the error)."""
        from sonara.db.session import session_scope

        try:
            with session_scope() as db:
                work(db)
        except Exception:
            logger.warning("stream refusal side effects failed", exc_info=True)

    def _exhausted_side_effects(self, decision: Decision) -> None:
        firsts = [(r, c) for r, c in zip(decision.exhausted, decision.exhausted_counters, strict=False)
                  if quota.once("exhausted", c)]  # fmt: skip
        if not firsts:
            return
        user_id, username = self.user.id, self.user.display_name or self.user.username

        def work(db: Session) -> None:
            from sonara.services import notifications

            for rule, counter in firsts:
                who = "everyone it covers" if counter.subject == quota.POOL else username
                notifications.notify_permission(
                    db, "storage.manage", "system", f"Streaming allowance “{rule.name}” used up",
                    f"The allowance “{rule.name}” ran out for {who} on {utcnow():%Y-%m-%d}; it resets on "
                    f"{counter.period_end:%Y-%m-%d}. Exhaustion actions: "
                    f"{', '.join(rule.actions) or 'none (streams are refused)'}.",
                    data={"kind": "storage_allowance_exhausted", "allowance_id": str(rule.id),
                          "subject": counter.subject}, group_key=f"storage-allowance:{rule.id}")  # fmt: skip
                if counter.subject.startswith("user:"):
                    protection.emit(db, "storage.user_quota_exhausted", {
                        "user_id": str(user_id), "scope": rule.scope, "period": rule.period,
                        "limit_bytes": rule.transfer_bytes, "actions": list(rule.actions)})  # fmt: skip

        self._side_session(work)

    def _ask_approval(self, decision: Decision) -> None:
        if self.preview:
            return
        counters = list(zip(decision.exhausted, decision.exhausted_counters, strict=False))
        username = self.user.display_name or self.user.username

        def work(db: Session) -> None:
            from sonara.services import notifications

            for rule, counter in counters:
                if quota.mark_approval_requested(db, counter):
                    notifications.notify_permission(
                        db, "storage.manage", "system", f"{username} asks for more streaming",
                        f"The allowance “{rule.name}” is used up and asks for approval. Grant more in Settings → "
                        "Storage → Allowances; it ends with the period.",
                        data={"kind": "storage_allowance_approval", "allowance_id": str(rule.id),
                              "subject": counter.subject}, group_key=f"storage-approval:{rule.id}:{counter.subject}")  # fmt: skip

        self._side_session(work)

    def _notify_emergency(self, decision: Decision) -> None:
        if self.preview:
            return
        from sonara.services import notifications

        for rule, counter in zip(decision.exhausted, decision.exhausted_counters, strict=False):
            if quota.once("emergency", counter):
                notifications.notify_permission(
                    self.db, "storage.manage", "system", f"Emergency allowance in use: “{rule.name}”",
                    f"“{rule.name}” ran out and its emergency allowance is now being used until "
                    f"{counter.period_end:%Y-%m-%d}.",
                    data={"kind": "storage_allowance_emergency", "allowance_id": str(rule.id),
                          "subject": counter.subject}, group_key=f"storage-allowance-emergency:{rule.id}")  # fmt: skip

    # --- step 4 and 5: leases and reservations ----------------------------------------------------------------

    def _lease(self, decision: Decision, location: StorageLocation | None, delivery: str) -> None:
        if self._lease_done or self.preview or self.method != "GET" or self.purpose != "stream":
            return
        self._lease_done = True
        try:
            streams.open_stream(user_id=self.user.id, device_id=self.device_id, session_id=self.session_key,
                                track_id=self.track_id, network=network_of(self.request), delivery=delivery,
                                limits=decision.stream_groups, location_id=location.id if location else None,
                                ttl_s=self.settings.stream_lease_s)  # fmt: skip
        except streams.StreamLimit as exc:
            raise PlaybackDenied(
                "stream_limit",
                f"You're already streaming on {exc.active} device{'s' if exc.active != 1 else ''}, the most allowed. "
                "Stop playback on another device and try again.",
                details={"limit": exc.limit, "active": exc.active},
                retry_after_s=self.settings.stream_lease_s,
            ) from None
        except redis.RedisError as exc:
            if decision.stream_groups and decision.enforcement == "strict":
                raise PlaybackDenied("quota_unavailable", "Stream limits can't be checked right now. Try again "
                                     "shortly.", details={"enforcement": "strict"}) from exc  # fmt: skip
            logger.warning("stream lease not recorded: Redis unavailable")

    def _count_request(self, decision: Decision) -> None:
        if not decision.key or self.preview:
            return
        strict = decision.enforcement == "strict"
        result = quota.try_reserve(self.db, decision.key, 0, strict=strict, requests=1)
        if isinstance(result, quota.Refusal):
            self._refused_reservation(decision, result)

    def _refused_reservation(self, decision: Decision, refusal: quota.Refusal) -> None:
        if refusal.reason == "unavailable":
            raise PlaybackDenied("quota_unavailable", "Playback limits can't be checked right now. Try again shortly.",
                                 details={"enforcement": "strict"})  # fmt: skip
        if refusal.reason == "rate":
            raise PlaybackDenied("rate_limited", "Too many stream requests for this allowance. Try again in a minute.",
                                 details={"retry_after_s": 60}, retry_after_s=60)  # fmt: skip
        raise PlaybackDenied("quota_exhausted", decision.message or "The streaming allowance is used up.",
                             details={**decision.details, "enforcement": decision.enforcement})  # fmt: skip

    def _observe(self, *, nbytes: int, signed: bool) -> None:
        if not self.settings.detection_enabled or self.preview:
            return
        start, open_ended = _range_start(self.request)
        protection.observe(self.db, protection.Observation(
            user_id=self.user.id, track_id=self.track_id, session_key=self.session_key, purpose=self.purpose,
            delivery="direct" if signed else "proxied", nbytes=nbytes, signed_url=signed,
            full_file=start is None or (start == 0 and open_ended), seek=bool(start)))  # fmt: skip

    def _admission(self, location: StorageLocation | None, delivery: str, *, cloud: bool,
                   copy: Any = None) -> Decision:  # fmt: skip
        decision = self.decision_of(copy) if copy is not None else None
        if decision is None:
            decision = self._single(location, delivery, cloud=cloud)
        self._lease(decision, location, delivery)
        return decision

    def _single(self, location: StorageLocation | None, delivery: str, *, cloud: bool) -> Decision:
        """The decision for something with one copy (a video, a transcode): the fallback walk without other
        copies (the emergency allowance, asking for approval)."""
        decision = self.decision(location, delivery, cloud=cloud)
        if decision.allow:
            return decision
        if decision.code == "quota_exhausted":
            for action in decision.actions:
                if action == "emergency" and decision.emergency_available:
                    urgent = self.decision(location, delivery, cloud=cloud, emergency=True)
                    if urgent.allow:
                        self._notify_emergency(decision)
                        return urgent
                elif action == "require_approval":
                    self._ask_approval(decision)
                    raise self._refuse(
                        decision,
                        code="approval_required",
                        message=f"{decision.message} An administrator has been asked to approve more.",
                    )
                elif action == "block_cloud":
                    break
        raise self._refuse(decision)

    def direct_ok(self, location: StorageLocation, copy: Any = None) -> bool:
        """Whether a copy that would stream direct still may (no protective or low-allowance ``force_proxy``)."""
        if not self.enforcing:
            return True
        decision = self.decision_of(copy) if copy is not None else None
        if decision is None:
            decision = self.decision(location, "direct", cloud=True)
        return not decision.force_proxy and decision.delivery == "direct"

    def on_direct(self, location: StorageLocation, *, key: str, size: int | None, expires_s: int,
                  copy: Any = None) -> None:  # fmt: skip
        """Before a temporary link is made: the link rate limit, the lease, the request and an estimate of the
        bytes (once per link lifetime and device), recorded even past the limit."""
        decision = self._admission(location, "direct", cloud=True, copy=copy)
        if self.preview:
            return
        if self.enforcing and self.settings.signed_urls_per_minute:
            RateLimiter(get_redis()).consume(Limit(f"signed-url:{self.user.id}", self.settings.signed_urls_per_minute,
                                                   60))  # fmt: skip
        start, _ = _range_start(self.request)
        estimate = max(0, int(size or 0) - int(start or 0))
        if decision.key:
            fresh = _first_link(self.user.id, self.session_key, location.id, key, expires_s)
            result = quota.try_reserve(self.db, decision.key, estimate if fresh else 0, strict=False, requests=1,
                                       record=True)  # fmt: skip
            if isinstance(result, quota.Refusal):
                self._refused_reservation(decision, result)
        self._observe(nbytes=estimate, signed=True)

    def budget(self, location: StorageLocation | None, delivery: str = "proxied", *, cloud: bool = True,
               copy: Any = None) -> StreamBudget | None:  # fmt: skip
        """For bytes Sonara sends (proxied, files, transcodes): the lease, the request, and a growing reservation
        (None when nothing needs counting or slowing down)."""
        decision = self._admission(location, delivery, cloud=cloud, copy=copy)
        if self.preview:
            return None
        self._count_request(decision)
        start, _ = _range_start(self.request)
        self._observe(nbytes=max(0, int(getattr(copy, "size", 0) or 0) - int(start or 0)), signed=False)
        limited = any(c.byte_limit is not None for c in decision.key.counters)
        tracking = self.settings.detection_enabled
        if not limited and not decision.max_rate_kbps and not tracking:
            return None
        step = self.settings.reservation_step_kb * 1024
        return StreamBudget(
            budget=quota.Budget(decision.key, strict=delivery != "direct", step=step) if limited else None,
            rate_kbps=decision.max_rate_kbps,
            user_id=self.user.id if tracking else None,
            decision=decision,
        )

    def serve_file(self, response: Response, location: StorageLocation | None, delivery: str, *, cloud: bool,
                   copy: Any = None) -> Response:  # fmt: skip
        """A file Sonara sends itself (a local or cached copy, a transcode), counted exactly and bounded."""
        stream_budget = self.budget(location, delivery, cloud=cloud, copy=copy)
        if stream_budget is None:
            return response
        if stream_budget.budget is not None:
            try:
                left = stream_budget.budget.available(self.db)
            except quota.QuotaUnavailable:
                stream_budget.close()
                raise PlaybackDenied("quota_unavailable", "Playback limits can't be checked right now. Try again "
                                     "shortly.", details={"enforcement": "strict"}) from None  # fmt: skip
            if left == 0:
                stream_budget.close()
                raise self._refuse(stream_budget.decision, "The streaming allowance is used up.")
        return GuardedResponse(response, stream_budget)

    # --- /stream-info -----------------------------------------------------------------------------------------

    def info(self) -> dict[str, Any]:
        """``prefetch_allowed``, ``quality_hint``, ``enforcement`` and ``remaining`` for ``/stream-info``."""
        first = self.first
        if not self.enforcing:
            return {}
        if first is None:
            return {
                "prefetch_allowed": True,
                "quality_hint": None,
                "enforcement": None,
                "remaining_bytes": None,
            }
        return {"prefetch_allowed": first.prefetch_allowed, "quality_hint": first.quality,
                "enforcement": first.enforcement, "remaining_bytes": first.remaining}  # fmt: skip


def _first_link(
    user_id: uuid.UUID, session: str | None, location_id: uuid.UUID, key: str, expires_s: int
) -> bool:
    """Whether this is the first link to this object for this device within a link's lifetime (estimates count
    once: players ask again for every range and seek)."""
    digest = hashlib.sha256(f"{user_id}|{session}|{location_id}|{key}".encode()).hexdigest()[:32]
    try:
        return bool(get_redis().set(f"{quota.PREFIX}est:{digest}", "1", nx=True, ex=max(30, int(expires_s))))
    except redis.RedisError:
        return True


@dataclass
class StreamBudget:
    """What a response Sonara sends needs while it runs: the byte budget, a rate, the in-flight counter."""

    budget: quota.Budget | None
    rate_kbps: int | None
    user_id: uuid.UUID | None
    decision: Decision
    _opened: bool = False
    _closed: bool = False

    def open(self) -> None:
        if self.user_id is not None and not self._opened:
            self._opened = True
            _in_flight(self.user_id, +1)

    def take(self, nbytes: int) -> int:
        return nbytes if self.budget is None else self.budget.take(nbytes)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.budget is not None:
            self.budget.finish()
        if self.user_id is not None and self._opened:
            _in_flight(self.user_id, -1)

    async def pace(self, sent: int, started: float) -> None:
        """Sleep so that ``sent`` bytes since ``started`` stay under the rate."""
        if not self.rate_kbps:
            return
        due = sent / (self.rate_kbps * 125.0) - (time.monotonic() - started)
        if due > 0:
            await asyncio.sleep(min(due, 5.0))


def _in_flight(user_id: uuid.UUID, delta: int) -> None:
    from sonara.db.session import session_scope

    try:
        with session_scope() as db:
            protection.in_flight(db, user_id, delta)
    except Exception:
        logger.debug("in-flight counter not updated", exc_info=True)


class _Stop(Exception):
    pass


class GuardedResponse(Response):
    """Any response, with its body counted against a :class:`StreamBudget`: slowed to its rate, and cut short when
    the allowance runs out (the client then asks for the rest with a range request, which is refused)."""

    def __init__(self, inner: Response, stream_budget: StreamBudget) -> None:
        self.inner = inner
        self.stream_budget = stream_budget
        self.status_code = inner.status_code
        self.background = None
        # The inner response sends the headers: share its list, so headers set on this one (the media key's ETag,
        # Phase 39's CORS headers and download names) are sent too.
        self.raw_headers = inner.raw_headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        sb = self.stream_budget
        sent = 0
        started = time.monotonic()
        await anyio.to_thread.run_sync(sb.open)

        async def guarded(message: Message) -> None:
            nonlocal sent
            if message["type"] == "http.response.body":
                body = message.get("body", b"")
                if body:
                    granted = await anyio.to_thread.run_sync(sb.take, len(body))
                    if granted < len(body):
                        await send({"type": "http.response.body", "body": body[:granted], "more_body": False})
                        raise _Stop
                    sent += granted
                    await send(message)
                    await sb.pace(sent, started)
                    return
            await send(message)

        try:
            await self.inner(scope, receive, guarded)
        except _Stop:
            logger.info("stream stopped: the allowance ran out")
        finally:
            await anyio.to_thread.run_sync(sb.close)


# --- building guards ------------------------------------------------------------------------------------------------


def guard_for(db: Session, request: Any, *, user: User, device_id: uuid.UUID | None, asset: Any,
              track_id: uuid.UUID | None, media_type: str = "audio", preview: bool = False) -> Guard | None:  # fmt: skip
    """The guard of a stream request, or None when there's nothing to do (a local-only server without allowances,
    protective actions, rate limits or detection streams exactly as before)."""
    from sonara.services.storage import media

    enforcing = active(db)
    if not enforcing and not media.remote_enabled(db):
        return None
    guard = Guard(db, request, user=user, device_id=device_id, asset=asset, track_id=track_id,
                  media_type=media_type, enforcing=enforcing, preview=preview)  # fmt: skip
    return guard.begin()


def proxy_options(db: Session) -> dict[str, int]:
    """The proxied-transfer settings ``proxy.respond`` takes (all 0 by default: unchanged behaviour)."""
    cfg = protection.settings(db)
    return {
        "open_range_cap": cfg.proxy_open_range_cap_mb * 1024 * 1024,
        "min_read": cfg.proxy_min_read_kb * 1024,
    }


def heartbeat_playback(db: Session, user: User, track_id: uuid.UUID, *, final: bool) -> None:
    """A playback report keeps the device's stream lease alive (or ends it with the play). Cheap; never raises. A
    server without leases only notes that something is playing, for its own numbers (Phase 43)."""
    from sonara.services.storage import media, metering

    try:
        if not active(db) and not media.remote_enabled(db):
            if metering.wanted(db):
                streams.seen(user.id, track_id, final=final)
            return
        streams.touch(user.id, track_id, final=final, ttl_s=protection.settings(db).stream_lease_s)
    except Exception:
        logger.debug("stream lease not refreshed", exc_info=True)


# --- the enforcement capabilities, for the pages ----------------------------------------------------------------------


def location_modes(db: Session) -> list[dict[str, Any]]:
    """How allowances can be enforced on each enabled location: strict through Sonara, estimated when streaming
    direct (a signed link works for whoever has it until it expires)."""
    out = []
    for location in db.scalars(select(StorageLocation).where(StorageLocation.enabled.is_(True))
                               .order_by(StorageLocation.name)):  # fmt: skip
        provider = db.get(StorageProvider, location.provider_id)
        local = provider is not None and provider.kind == "local"
        mode = location.streaming_mode
        out.append({
            "id": location.id, "name": location.name, "local": local, "streaming_mode": mode,
            "paid_fallback": location.paid_fallback,
            "enforcement": "strict" if local or mode == "proxied" else ("estimated" if mode == "direct" else "mixed"),
        })  # fmt: skip
    return out


__all__ = [
    "Guard",
    "GuardedResponse",
    "StreamBudget",
    "active",
    "guard_for",
    "heartbeat_playback",
    "invalidate",
    "location_modes",
    "proxy_options",
    "purpose_of",
]
