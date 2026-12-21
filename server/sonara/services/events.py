"""Real-time events for the public API (WebSocket ``/api/v1/ws`` and server-sent events ``/api/v1/events``).

Every event is ``{ id, type, version, ts, seq, session_id, payload }``. ``seq`` increases per user, so clients
can tell order and ask for what they missed: the last ``REPLAY`` events of each user are kept for a day.
Events are published from any process (API or worker) through Redis; API processes deliver them to the
connected clients of that user. Playback position is never streamed: clients compute it from
``position_ms``, ``updated_at`` and whether it is playing.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

import redis

from sonara.core.config import get_settings
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow

logger = logging.getLogger(__name__)

VERSION = 1
REPLAY = 200
REPLAY_TTL_S = 86400
RECHECK = (
    "_recheck"  # not an event: open connections ask again whether they may stay (services/connections.py)
)
TYPES = (
    "playback.started", "playback.paused", "playback.resumed", "playback.stopped", "playback.seeked",
    "playback.track_changed", "playback.completed", "playback.queue_updated", "playback.device_changed",
    # what others may see of it changed: a private session began or ended, or what the person hides (never to modules)
    "playback.visibility_changed",
    "library.track_added", "library.track_removed", "playlist.updated",
    "download.progress", "download.completed", "download.failed",
    "workspace.updated",
    # Phase 35 (Sonara Collections): throttled progress snapshots of scans, previews and completions, completeness
    # changes (batched per run), review queue and monitoring changes; never one event per requirement
    "collection.progress", "collection.updated", "collection.review_changed", "collection.monitoring_changed",
    # Phase 36 (Sonara Quality): throttled job progress, job state changes, status changes of recordings (batched),
    # candidates and the review queue, backups (services/quality/events.py)
    "quality.progress", "quality.job_updated", "quality.status_changed", "quality.candidates_changed",
    "quality.review_changed", "quality.backup_updated",
    # Phase 37 (Sonara Watch): hints to refetch, to the people concerned only (services/watch/events.py)
    "watch.progress", "watch.release_changed", "watch.discoveries_changed", "watch.reminder_due",
    "watch.monitoring_changed", "watch.radar_updated",
    # Phase 38 (Sonara Migration): throttled job progress (one per job every 2 s), job and stage state changes,
    # review queue changes, uploads that are ready; to the job's owner and migration managers only
    # (services/migrate/events.py)
    "migration.progress", "migration.job_updated", "migration.stage_updated", "migration.review_changed",
    "migration.upload_ready", "migration.source_updated",
    # Phase 40 (Sonara Vault): job state and throttled progress (one per job every 2 s), points, alerts, restores
    # and recycle bin entries; to vault.manage holders, personal restores and bin entries to their owner too
    # (services/vault/events.py)
    "vault.job", "vault.point", "vault.alert", "vault.restore", "vault.bin",
    # Phase 41 (Sonara Time Machine): job state and throttled progress (one per job every 2 s), rollups rebuilt,
    # soundtracks ready, listening eras detected, memories changed; to the owner only (services/timemachine/events.py)
    "timemachine.job.updated", "timemachine.job.progress", "timemachine.coverage.updated", "timemachine.mix.ready",
    "timemachine.era.detected", "timemachine.memory.updated",
    # Phase 42 (Sonara Blend): what changed in a Blend, as ids, version and status; to the people in it (an
    # invitation: to the invited person); votes at most every 5 s per Blend (services/blend/events.py)
    "blend.created", "blend.updated", "blend.deleted", "blend.member.joined", "blend.member.left",
    "blend.playlist.updated", "blend.track.suggested", "blend.track.approved", "blend.feedback.updated",
    "blend.compatibility.updated", "blend.discovery.created", "blend.snapshot.created", "blend.generation.started",
    "blend.generation.completed", "blend.generation.failed", "blend.invitation.updated", "blend.job.updated",
    # Phase 43 (Sonara Insights): newer numbers (at most every 5 minutes), reports, files, dashboards and jobs, to the
    # person they are for; a limit of the server that was reached, to who may see its numbers
    # (services/insights/events.py)
    "insights.updated", "insights.aggregation_completed", "insights.milestone_reached", "insights.dashboard_updated",
    "insights.report_started", "insights.report_completed", "insights.report_failed", "insights.export_completed",
    "insights.threshold_reached", "insights.job_updated",
    # Phase 44 (Sonara Visualizer): a picture started, stopped or changed on one of a person's devices, their settings and
    # presets changed, a display came or went, stored analysis is ready; to that person only
    # (services/visualizer/events.py). What moves with the music goes over /ws/visualizer, never through here
    "visualizer.started", "visualizer.stopped", "visualizer.preset.changed", "visualizer.palette.changed",
    "visualizer.settings.updated", "visualizer.session.updated", "visualizer.companion.connected",
    "visualizer.companion.disconnected", "visualizer.error", "visualizer.analysis.ready",
)  # fmt: skip
# The scope an API key needs per channel. SESSION_ONLY: no key scope grants it (signed-in sessions only).
SESSION_ONLY = "session"
CHANNEL_SCOPES = {"playback": "playback:read", "library": "library:read", "playlist": "playlists:read",
                  "download": "downloads:read", "workspace": "library:read", "collection": "library:read",
                  "quality": "library:read", "watch": "library:read",
                  # Phase 38: API keys never reach Sonara Migration, its events included
                  "migration": SESSION_ONLY,
                  # Phase 40: nor Sonara Vault
                  "vault": SESSION_ONLY,
                  # Phase 41: nor Sonara Time Machine (personal history)
                  "timemachine": SESSION_ONLY,
                  # Phase 42: nor Sonara Blend's (keys read Blends, they don't follow people)
                  "blend": SESSION_ONLY,
                  # Phase 43: nor Sonara Insights (keys ask questions, they don't follow people)
                  "insights": SESSION_ONLY,
                  # Phase 44: what the picture does, for displays and hardware people build themselves
                  "visualizer": "visualizer:read"}  # fmt: skip
_CHANNEL = "events:"
_SEQ = "events:seq:"
_LOG = "events:log:"


def channel_of(event_type: str) -> str:
    return event_type.split(".", 1)[0]


def publish(user_id: uuid.UUID, event_type: str, payload: dict[str, Any], *,
            session_id: str | None = None, to_modules: bool = True) -> dict[str, Any] | None:  # fmt: skip
    """Record and broadcast an event for one user. Never raises: events are best-effort."""
    if to_modules:
        _to_modules(user_id, event_type, payload, session_id)
    try:
        client = get_redis()
        seq = int(client.incr(_SEQ + str(user_id)))
        event = {"id": uuid.uuid4().hex, "type": event_type, "version": VERSION, "ts": utcnow().isoformat(),
                 "seq": seq, "session_id": session_id, "payload": payload}  # fmt: skip
        raw = json.dumps(event, default=str)
        pipe = client.pipeline()
        pipe.lpush(_LOG + str(user_id), raw)
        pipe.ltrim(_LOG + str(user_id), 0, REPLAY - 1)
        pipe.expire(_LOG + str(user_id), REPLAY_TTL_S)
        pipe.expire(_SEQ + str(user_id), 30 * 86400)
        pipe.publish(_CHANNEL + str(user_id), raw)
        pipe.execute()
        return event
    except Exception:
        logger.debug("could not publish an event", extra={"type": event_type}, exc_info=True)
        return None


def recheck(user_id: uuid.UUID) -> None:
    """Every open connection of this account, in every process, looks at its rights again now. It isn't an event: it has no
    number and nobody is sent it."""
    try:
        get_redis().publish(_CHANNEL + str(user_id), json.dumps({"type": RECHECK}))
    except redis.RedisError:
        logger.warning("could not tell open connections to look at their rights; they do within a minute")


def current_seq(user_id: uuid.UUID) -> int:
    try:
        value = get_redis().get(_SEQ + str(user_id))
    except redis.RedisError:
        return 0
    return int(value) if value else 0


def since(user_id: uuid.UUID, seq: int) -> tuple[list[dict[str, Any]], bool]:
    """(events after ``seq`` oldest first, complete?) — incomplete when older events were already dropped."""
    try:
        raw = get_redis().lrange(_LOG + str(user_id), 0, REPLAY - 1)
    except redis.RedisError:
        return [], False
    events = []
    for item in raw:
        with contextlib.suppress(ValueError):
            events.append(json.loads(item))
    events.sort(key=lambda e: e.get("seq", 0))
    missed = [e for e in events if e.get("seq", 0) > seq]
    complete = not events or events[0].get("seq", 0) <= seq + 1 or seq >= current_seq(user_id)
    return missed, complete


# --- delivery within an API process ----------------------------------------------------------------------------


@dataclass(eq=False)
class Subscriber:
    user_id: uuid.UUID
    loop: asyncio.AbstractEventLoop
    channels: set[str]
    filter: Any = None  # callable(event) -> event | None, for public subscriptions
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=lambda: asyncio.Queue(maxsize=256))
    dropped: bool = False

    def offer(self, event: dict[str, Any]) -> None:
        about_rights = event.get("type") == RECHECK
        if not about_rights and channel_of(str(event.get("type", ""))) not in self.channels:
            return
        if self.filter is not None and not about_rights:
            event = self.filter(event)
            if event is None:
                return

        def put() -> None:
            try:
                self.queue.put_nowait(event)
            except asyncio.QueueFull:
                self.dropped = True  # the client will be told to resync

        with contextlib.suppress(RuntimeError):
            self.loop.call_soon_threadsafe(put)


class Bus:
    def __init__(self) -> None:
        self._subs: dict[uuid.UUID, set[Subscriber]] = {}
        self._lock = threading.Lock()
        self._listener: threading.Thread | None = None

    def add(self, sub: Subscriber) -> None:
        with self._lock:
            self._subs.setdefault(sub.user_id, set()).add(sub)
            if self._listener is None or not self._listener.is_alive():
                self._listener = threading.Thread(target=self._listen, name="events-listener", daemon=True)
                self._listener.start()

    def remove(self, sub: Subscriber) -> None:
        with self._lock:
            subs = self._subs.get(sub.user_id)
            if subs is not None:
                subs.discard(sub)
                if not subs:
                    del self._subs[sub.user_id]

    def count(self, user_id: uuid.UUID) -> int:
        with self._lock:
            return len(self._subs.get(user_id, ()))

    def deliver(self, user_id: uuid.UUID, event: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subs.get(user_id, ()))
        for sub in targets:
            sub.offer(event)

    def _listen(self) -> None:
        settings = get_settings()
        while True:
            try:
                client = redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2,
                                              health_check_interval=30)  # fmt: skip
                pubsub = client.pubsub(ignore_subscribe_messages=True)
                pubsub.psubscribe(_CHANNEL + "*")
                while True:
                    message = pubsub.get_message(timeout=1.0)
                    if not message or message.get("type") != "pmessage":
                        continue
                    channel = str(message.get("channel", ""))
                    if channel.startswith((_SEQ, _LOG)):
                        continue
                    try:
                        user_id = uuid.UUID(channel.removeprefix(_CHANNEL))
                        event = json.loads(message.get("data") or "")
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        self.deliver(user_id, event)
            except Exception:
                logger.warning("event listener lost Redis; reconnecting", exc_info=True)
                threading.Event().wait(2)


bus = Bus()


# --- helpers for services ----------------------------------------------------------------------------------------


def after_commit(db: Any, user_ids: list[uuid.UUID], event_type: str, payload: dict[str, Any], *,
                 to_modules: bool = True) -> None:  # fmt: skip
    """Publish to these users once the surrounding transaction commits (nothing is announced on rollback)."""
    from sonara.worker.dispatch import after_commit as on_commit

    targets = list(dict.fromkeys(user_ids))

    def send() -> None:
        for user_id in targets:
            publish(user_id, event_type, payload, to_modules=to_modules)

    on_commit(db, send)


def library_users(db: Any) -> list[uuid.UUID]:
    """Everyone who can see the library (library events go to all of them), and the service accounts of enabled
    modules granted ``library:read``."""
    from sqlalchemy import select

    from sonara.models import Permission, Role, RolePermission, User, UserRole

    people = list(db.scalars(
        select(UserRole.user_id).join(Role, Role.id == UserRole.role_id)
        .join(RolePermission, RolePermission.role_id == Role.id)
        .join(Permission, Permission.code == RolePermission.permission_code)
        .join(User, User.id == UserRole.user_id)
        .where(Permission.code == "library.view", User.is_active.is_(True), User.kind == "person").distinct()
    ))  # fmt: skip
    return people + _granted_accounts(db, "library:read")


# --- modules' service accounts (Phase 27) -----------------------------------------------------------------------
# A module's service account can open /ws and /events with its service key. It receives what its grants cover:
# library events (library:read) like everyone who sees the library, its own downloads (downloads:read), and — only
# for people who share their activity with modules — their playback (playback:read) and playlist (playlists:read)
# events, each a copy carrying the person's ``user_id``.
MODULE_CHANNELS = {"playback": "playback:read", "playlist": "playlists:read"}
_MODULE_CACHE_S = 30.0
_module_cache: dict[str, tuple[float, Any]] = {}
_module_lock = threading.Lock()


def _granted_accounts(db: Any, permission: str) -> list[uuid.UUID]:
    """Active service accounts of enabled modules granted a module permission."""
    from sqlalchemy import select

    from sonara.models import Module, ModulePermission, User

    return list(db.scalars(
        select(Module.service_user_id).join(ModulePermission, ModulePermission.module_id == Module.id)
        .join(User, User.id == Module.service_user_id)
        .where(Module.status == "enabled", ModulePermission.permission == permission,
               ModulePermission.status == "granted", User.is_active.is_(True))
    ))  # fmt: skip


def _cached(key: str, load: Any) -> Any:
    import time

    now = time.monotonic()
    with _module_lock:
        hit = _module_cache.get(key)
        if hit is not None and now - hit[0] < _MODULE_CACHE_S:
            return hit[1]
    value = load()
    with _module_lock:
        _module_cache[key] = (now, value)
    return value


def forget_module_listeners() -> None:
    """Forget which modules listen (after modules are enabled, disabled or their grants change)."""
    with _module_lock:
        _module_cache.clear()


def _to_modules(user_id: uuid.UUID, event_type: str, payload: dict[str, Any], session_id: str | None) -> None:
    permission = MODULE_CHANNELS.get(channel_of(event_type))
    if permission is None:
        return
    try:
        from sonara.db.session import session_scope

        def accounts() -> list[uuid.UUID]:
            with session_scope() as db:
                return _granted_accounts(db, permission)

        targets = [t for t in _cached(f"accounts:{permission}", accounts) if t != user_id]
        if not targets:
            return

        def sharing() -> bool:
            from sonara.services import hooks

            with session_scope() as db:
                return hooks.shares_activity(db, user_id)

        if not _cached(f"shares:{user_id}", sharing):
            return
        for target in targets:
            publish(
                target,
                event_type,
                {**payload, "user_id": str(user_id)},
                session_id=session_id,
                to_modules=False,
            )
    except Exception:
        logger.debug("could not pass an event on to modules", extra={"type": event_type}, exc_info=True)


def playback_changes(previous: dict[str, Any] | None, current: dict[str, Any]) -> list[str]:
    """Which playback events a new state report means, compared with the previous one."""
    from datetime import datetime

    if not current.get("track_id"):
        return ["playback.stopped"] if previous and previous.get("track_id") else []
    if not previous or not previous.get("track_id"):
        return ["playback.started"] if current.get("playing") else []
    out = []
    if previous.get("device_id") != current.get("device_id"):
        out.append("playback.device_changed")
    if previous.get("track_id") != current.get("track_id"):
        duration = previous.get("duration_ms") or 0
        if duration and (previous.get("position_ms") or 0) >= duration * 0.9:
            out.append("playback.completed")
        out.append("playback.track_changed")
    else:
        if previous.get("playing") and not current.get("playing"):
            out.append("playback.paused")
        elif not previous.get("playing") and current.get("playing"):
            out.append("playback.resumed")
        try:
            elapsed = (
                datetime.fromisoformat(str(current["updated_at"]))
                - datetime.fromisoformat(str(previous["updated_at"]))
            ).total_seconds() * 1000
        except (KeyError, ValueError):
            elapsed = 0
        expected = (previous.get("position_ms") or 0) + (elapsed if previous.get("playing") else 0)
        if abs((current.get("position_ms") or 0) - expected) > 3000:
            out.append("playback.seeked")
    if current.get("queue_version") is not None and previous.get("queue_version") != current.get(
        "queue_version"
    ):
        out.append("playback.queue_updated")
    return out
