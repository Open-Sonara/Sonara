"""Hooks: Sonara events delivered to modules and to people's event webhooks (Phase 19).

``emit()`` is called where things happen (a track is discovered, a scan completes, playback starts…). When
nothing subscribes to that event type it returns immediately. Otherwise a delivery row is written in the same
transaction for every target and the worker sends it after commit — the action that caused the event never
waits for a module or webhook. Deliveries are signed, time-limited and retried (30 s, 2 min, 10 min, 1 h); their
outcome is kept (``webhook_deliveries``) and shown to the owner.

Who receives what:
* **Modules** subscribed to an event, enabled, granted ``events:subscribe`` and the event's permission. Events
  about one person's activity (playback, playlists, Rewind, discovery) only reach modules for people who chose
  to share their activity with modules (off by default).
* **Event webhooks** of a person: their own activity, and library/system events their permissions allow
  (:func:`person_may_receive`: the module permission's Sonara permission, and ``quality.use`` for Quality's events).

Phase 38 (Sonara Migration): while a migration's work runs (``flow.context.current_migration``), every event it
causes carries ``payload.migration`` (``{job_id, historical, bulk}``, also on the envelope when delivered) and nothing
reaches modules or webhooks unless the migration's approved policy is ``allow_all`` (never for imported history);
Flow applies the policy in ``flow/intake.record``. Held-back events are counted per type on the job.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import logging
import secrets
import threading
import time
import uuid
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.crypto import decrypt_secret, encrypt_secret
from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Module,
    ModuleEventSubscription,
    ModulePermission,
    User,
    UserPreferences,
    WebhookDelivery,
    WebhookSubscription,
)
from sonara.services.modules.manifest import HOOK_EVENTS
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

VERSION = 1
RETRY_DELAYS = (30, 120, 600, 3600)
DISABLE_AFTER = 5
MAX_SUBSCRIPTIONS = 10
_CACHE_S = 30.0
_cache: tuple[float, set[str]] | None = None
_lock = threading.Lock()
# What a person needs to receive a system event on their webhook.
USER_PERMISSIONS = {"library:read": "library.view", "downloads:read": "acquisition.request",
                    "users:read": "users.manage", "events:subscribe": "system.manage",
                    "playlists:read": "library.view", "playback:read": "library.stream",
                    "statistics:read": "library.stream", "notifications:read": "library.view",
                    "visualizer:read": "library.stream"}  # fmt: skip
# What a person needs for some system events besides the module permission's (event webhooks, personal and shared
# workflows): Sonara Quality's events describe what only quality.use may see. Modules keep their own grants.
EVENT_PERMISSIONS: dict[str, tuple[str, ...]] = {
    event: ("quality.use",) for event in HOOK_EVENTS if event.startswith("quality.")
}
# Phase 37: Sonara Watch's system events are about monitored catalog (collections.use, like monitoring itself); its user
# events reach only the person they're about, so they need nothing more.
EVENT_PERMISSIONS.update(
    {event: ("collections.use",) for event, (scope, _) in HOOK_EVENTS.items()
     if event.startswith("watch.") and scope == "system"}
)  # fmt: skip
# Features that want to know about another feature's event, in the same transaction, whether or not anybody subscribed:
# event type → "module:function" taking (db, event_type, payload, user_id). Quick, and never in the way: one that fails is
# logged and undone. Phase 43: Insights tells open pages about the limits the storage features watch.
OBSERVERS: dict[str, str] = dict.fromkeys(
    ("storage.threshold_reached", "storage.cache_threshold_reached", "storage.bandwidth_threshold_reached",
     "storage.request_threshold_reached", "storage.budget_threshold_reached"),
    "sonara.services.insights.events:forward",
)  # fmt: skip


def _tell_observer(db: Session, event_type: str, payload: dict[str, Any], user_id: uuid.UUID | None) -> None:
    target = OBSERVERS.get(event_type)
    if target is None:
        return
    module, _, name = target.partition(":")
    try:
        with db.begin_nested():
            getattr(importlib.import_module(module), name)(db, event_type, payload, user_id)
    except Exception:
        logger.warning("an observer of a hook event failed", extra={"event": event_type}, exc_info=True)


def person_permissions(event_type: str) -> tuple[str, ...]:
    """The Sonara permissions a person needs to receive a ``system`` event."""
    _, permission = HOOK_EVENTS.get(event_type, ("system", "library:read"))
    return (USER_PERMISSIONS.get(permission, "library.view"), *EVENT_PERMISSIONS.get(event_type, ()))


def person_may_receive(user: User, event_type: str) -> bool:
    """Whether a person's permissions allow a ``system`` event (their webhooks, personal and shared workflows)."""
    return all(user.has_permission(p) for p in person_permissions(event_type))


def forget_targets() -> None:
    """Drop the cache of subscribed event types (after modules or webhooks change)."""
    global _cache
    with _lock:
        _cache = None
    from sonara.services import events
    from sonara.services.flow.nodes import modules as flow_modules

    events.forget_module_listeners()  # which modules' service accounts receive people's events
    flow_modules.forget()  # the workflow triggers and actions modules provide (Sonara Flow)


def _subscribed_types(db: Session) -> set[str]:
    global _cache
    with _lock:
        if _cache is not None and time.monotonic() - _cache[0] < _CACHE_S:
            return _cache[1]
    types = set(db.scalars(
        select(ModuleEventSubscription.event_type).join(Module, Module.id == ModuleEventSubscription.module_id)
        .where(Module.status == "enabled").distinct()
    ))  # fmt: skip
    for row in db.scalars(
        select(WebhookSubscription.event_types).where(WebhookSubscription.enabled.is_(True))
    ):
        types.update(row)
    with _lock:
        _cache = (time.monotonic(), types)
    return types


def shares_activity(db: Session, user_id: uuid.UUID) -> bool:
    prefs = db.get(UserPreferences, user_id)
    return bool(((prefs.preferences or {}).get("modules") or {}).get("share_activity")) if prefs else False


def set_sharing(db: Session, user: User, share: bool) -> bool:
    prefs = db.get(UserPreferences, user.id)
    if prefs is None:
        prefs = UserPreferences(user_id=user.id, preferences={})
        db.add(prefs)
    data = dict(prefs.preferences or {})
    data["modules"] = {**(data.get("modules") or {}), "share_activity": bool(share)}
    prefs.preferences = data
    db.flush()
    from sonara.services import connections, events

    events.forget_module_listeners()
    connections.recheck(db, user.id)  # modules that follow what their players sound like
    return bool(share)


def _module_targets(db: Session, event_type: str, user_id: uuid.UUID | None) -> list[str]:
    scope, permission = HOOK_EVENTS[event_type]
    if scope == "user" and (user_id is None or not shares_activity(db, user_id)):
        return []
    rows = db.execute(
        select(Module.id).join(ModuleEventSubscription, ModuleEventSubscription.module_id == Module.id)
        .where(Module.status == "enabled", ModuleEventSubscription.event_type == event_type)
    ).scalars().all()  # fmt: skip
    out = []
    for module_id in rows:
        granted = set(db.scalars(select(ModulePermission.permission).where(
            ModulePermission.module_id == module_id, ModulePermission.status == "granted")))  # fmt: skip
        if "events:subscribe" in granted and permission in granted:
            out.append(module_id)
    return out


def _webhook_targets(db: Session, event_type: str, user_id: uuid.UUID | None) -> list[uuid.UUID]:
    scope, _ = HOOK_EVENTS[event_type]
    query = select(WebhookSubscription).where(WebhookSubscription.enabled.is_(True),
                                              WebhookSubscription.event_types.contains([event_type]))  # fmt: skip
    if scope == "user":
        if user_id is None:
            return []
        query = query.where(WebhookSubscription.user_id == user_id)
    out = []
    for sub in db.scalars(query):
        owner = db.get(User, sub.user_id)
        if owner is not None and owner.is_active and person_may_receive(owner, event_type):
            out.append(sub.id)
    return out


def wanted(db: Session, event_type: str) -> bool:
    """Whether anything receives ``event_type`` (a Flow workflow, a module or an event webhook).

    For events whose payload costs work to build (a milestone, the genres a track gained): skip that work when
    nobody listens. Both lookups are cached, so this costs no query in the common case. Never raises."""
    try:
        from sonara.services.flow import intake

        return event_type in intake.listened_types(db) or event_type in _subscribed_types(db)
    except Exception:
        logger.warning(
            "could not tell whether an event has listeners", extra={"event": event_type}, exc_info=True
        )
        return False


def preference_changed(
    db: Session, user_id: uuid.UUID, area: str, before: dict[str, Any], after: dict[str, Any]
) -> None:
    """Emit ``user.preference_changed`` with the *names* of the settings that changed (never their values)."""
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    if changed:
        emit(db, "user.preference_changed", {"area": area, "changed": changed[:50]}, user_id=user_id)


def emit(db: Session, event_type: str, payload: dict[str, Any], *, user_id: uuid.UUID | None = None) -> int:
    """Queue ``event_type`` for every subscriber (delivered after the transaction commits). Never raises."""
    if event_type not in HOOK_EVENTS:
        raise ValueError(f"unknown hook event {event_type}")
    # Sonara Flow: an intake row when an enabled workflow listens (one cached set lookup otherwise; never raises).
    from sonara.services.flow import intake
    from sonara.services.flow.context import current_migration, current_origin

    # Phase 38: events a migration causes carry its marker and follow its automation policy (decisions §9); the
    # migration's own events (migration.*) are about the job and always pass.
    migration = current_migration.get()
    if migration is not None and event_type.startswith("migration."):
        migration = None
    held_before = 0
    if migration is not None:
        payload = {**payload, "migration": migration.marker()}
        held_before = migration.suppressed.get(event_type, 0) + migration.deferred.get(event_type, 0)
    intake.record(db, event_type, payload, user_id)
    _tell_observer(db, event_type, payload, user_id)
    try:
        if event_type not in _subscribed_types(db):
            return 0
        if migration is not None and not migration.reaches_outward():
            held = migration.suppressed.get(event_type, 0) + migration.deferred.get(event_type, 0)
            if held == held_before:  # Flow didn't hold it back already: count it once
                migration.count(event_type)
            return 0
        event = {"id": uuid.uuid4().hex, "type": event_type, "version": VERSION, "ts": utcnow().isoformat(),
                 "user_id": str(user_id) if user_id else None, "payload": payload}  # fmt: skip
        origin = current_origin.get()
        if origin is not None:  # caused by a Sonara Flow run
            event["origin"] = {"execution_id": str(origin.execution_id), "workflow_id": str(origin.workflow_id),
                               "correlation_id": str(origin.correlation_id), "depth": origin.depth}  # fmt: skip
        if migration is not None:  # caused by an approved migration whose policy is allow_all
            event["migration"] = migration.marker()
        count = 0
        with db.begin_nested():
            for module_id in _module_targets(db, event_type, user_id):
                delivery = WebhookDelivery(module_id=module_id, event_id=event["id"], event_type=event_type,
                                           payload=event)  # fmt: skip
                db.add(delivery)
                db.flush()
                dispatch.enqueue_after_commit(
                    db, "hooks.deliver", queue="default", delivery_id=str(delivery.id)
                )
                count += 1
            for sub_id in _webhook_targets(db, event_type, user_id):
                delivery = WebhookDelivery(subscription_id=sub_id, event_id=event["id"], event_type=event_type,
                                           payload=event)  # fmt: skip
                db.add(delivery)
                db.flush()
                dispatch.enqueue_after_commit(
                    db, "hooks.deliver", queue="default", delivery_id=str(delivery.id)
                )
                count += 1
        return count
    except Exception:
        logger.warning("could not queue hook deliveries", extra={"event": event_type}, exc_info=True)
        return 0


# --- delivery -------------------------------------------------------------------------------------------------


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return (
        "sha256="
        + hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    )


def _send_webhook(
    db: Session, sub: WebhookSubscription, event: dict[str, Any]
) -> tuple[bool, int | None, str | None, bool]:
    """(delivered, HTTP status, error, worth retrying)."""
    from sonara.services.webhooks import _private_allowed

    owner = db.get(User, sub.user_id)
    private = _private_allowed(db, owner)
    body = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    headers = {"X-Sonara-Event": event["type"], "X-Sonara-Delivery": event["id"], "X-Sonara-Timestamp": timestamp,
               "X-Sonara-Signature": sign(decrypt_secret(sub.secret_encrypted), timestamp, body)}  # fmt: skip
    try:
        response = outbound.post_json(decrypt_secret(sub.url_encrypted), {}, content=body, headers=headers,
                                      allow_private=private, allow_http=private, timeout=10.0)  # fmt: skip
    except outbound.UnsafeDestination as exc:
        return False, None, str(exc), False
    except httpx.HTTPError as exc:
        return False, None, f"could not connect: {exc.__class__.__name__}", True
    if 200 <= response.status_code < 300:
        return True, response.status_code, None, False
    retry = response.status_code == 429 or response.status_code >= 500
    return False, response.status_code, f"HTTP {response.status_code}", retry


def deliver(delivery_id: uuid.UUID) -> str:
    """One delivery attempt (worker). Returns delivered, retrying, failed or skipped."""
    from sonara.db.session import session_scope
    from sonara.services.modules import client

    with session_scope() as db:
        delivery = db.get(WebhookDelivery, delivery_id)
        if delivery is None or delivery.status not in ("pending", "retrying"):
            return "skipped"
        from sonara.services.vault import recovery_mode

        if recovery_mode.is_active(db):
            # Vault recovery mode: nothing goes out until production activation is approved (which releases it);
            # the attempt isn't counted.
            delivery.status, delivery.error = "retrying", recovery_mode.HELD_DELIVERY
            delivery.next_attempt_at = utcnow() + recovery_mode.HELD_RETRY
            return "retrying"
        started = time.monotonic()
        delivery.attempts += 1
        status_code: int | None
        retries = len(RETRY_DELAYS)
        if delivery.module_id is not None:
            module = db.get(Module, delivery.module_id)
            if module is None or module.status != "enabled":
                delivery.status, delivery.error = "skipped", "The module is not enabled."
                return "skipped"
            retries = int((module.manifest.get("hooks") or {}).get("retries", 3))
            timeout = int((module.manifest.get("hooks") or {}).get("timeout_ms", 5000)) / 1000
            try:
                client.call(db, module, "POST", "/hooks", delivery.payload, kind="hook", timeout=timeout)
                ok, status_code, error, retry = True, 200, None, False
            except client.ModuleCallError as exc:
                ok, status_code, error, retry = (
                    False,
                    exc.status,
                    exc.message,
                    exc.code != "refused" or (exc.status or 0) >= 500,
                )
        else:
            sub = db.get(WebhookSubscription, delivery.subscription_id)
            if sub is None or not sub.enabled:
                delivery.status, delivery.error = "skipped", "The webhook is turned off."
                return "skipped"
            ok, status_code, error, retry = _send_webhook(db, sub, delivery.payload)
            sub.last_status, sub.last_error, sub.last_delivery_at = (
                ("ok" if ok else "failed"),
                error,
                utcnow(),
            )
        delivery.duration_ms = int((time.monotonic() - started) * 1000)
        delivery.response_status, delivery.error = status_code, error
        if ok:
            delivery.status, delivery.delivered_at, delivery.next_attempt_at = "delivered", utcnow(), None
            if delivery.subscription_id is not None:
                sub = db.get(WebhookSubscription, delivery.subscription_id)
                if sub is not None:
                    sub.failures = 0
            return "delivered"
        if retry and delivery.attempts <= retries:
            delay = RETRY_DELAYS[min(delivery.attempts - 1, len(RETRY_DELAYS) - 1)]
            delivery.status, delivery.next_attempt_at = "retrying", utcnow() + timedelta(seconds=delay)
            return "retrying"
        delivery.status, delivery.next_attempt_at = "failed", None
        if delivery.subscription_id is not None:
            _count_failure(db, delivery.subscription_id)
        return "failed"


def _count_failure(db: Session, sub_id: uuid.UUID) -> None:
    sub = db.get(WebhookSubscription, sub_id)
    if sub is None:
        return
    sub.failures += 1
    if sub.failures >= DISABLE_AFTER and sub.enabled:
        sub.enabled = False
        forget_targets()
        from sonara.services import notifications

        notifications.notify(db, sub.user_id, category="account", title="An event webhook was turned off",
                             body=f"“{sub.name}” failed {DISABLE_AFTER} deliveries in a row. Check the address and "
                                  "turn it back on.", data={"kind": "event_webhook", "id": str(sub.id)})  # fmt: skip


def retry_due(*, limit: int = 200) -> int:
    """Send deliveries whose retry time has come (scheduled every minute); purge old ones."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        due = list(db.scalars(select(WebhookDelivery.id).where(WebhookDelivery.status == "retrying",
                                                               WebhookDelivery.next_attempt_at <= utcnow())
                              .order_by(WebhookDelivery.next_attempt_at).limit(limit)))  # fmt: skip
        # Pending deliveries whose task was lost (the broker was down) are sent again after five minutes.
        due += list(db.scalars(select(WebhookDelivery.id).where(WebhookDelivery.status == "pending",
                                                                WebhookDelivery.created_at < utcnow() - timedelta(minutes=5))
                               .limit(limit)))  # fmt: skip
        db.execute(delete(WebhookDelivery).where(WebhookDelivery.created_at < utcnow() - timedelta(days=14),
                                                 WebhookDelivery.status.in_(("delivered", "skipped"))))  # fmt: skip
        db.execute(delete(WebhookDelivery).where(WebhookDelivery.created_at < utcnow() - timedelta(days=30)))
    for delivery_id in due:
        dispatch.send_now("hooks.deliver", {"delivery_id": str(delivery_id)}, "default")
    return len(due)


# --- event webhooks -------------------------------------------------------------------------------------------


def allowed_events(user: User) -> list[str]:
    out = []
    for event_type, (scope, _) in HOOK_EVENTS.items():
        if scope == "user" or person_may_receive(user, event_type):
            out.append(event_type)
    return out


def _events(user: User, event_types: list[str]) -> list[str]:
    allowed = set(allowed_events(user))
    unknown = [e for e in event_types if e not in HOOK_EVENTS]
    if unknown:
        raise ValidationFailed({"event_types": [f"unknown events: {', '.join(unknown)}"]})
    refused = [e for e in event_types if e not in allowed]
    if refused:
        raise ValidationFailed({"event_types": [f"not allowed for you: {', '.join(refused)}"]})
    if not event_types:
        raise ValidationFailed({"event_types": ["choose at least one event"]})
    return sorted(set(event_types))


def list_subscriptions(db: Session, user: User) -> list[WebhookSubscription]:
    return list(db.scalars(select(WebhookSubscription).where(WebhookSubscription.user_id == user.id)
                           .order_by(WebhookSubscription.created_at)))  # fmt: skip


def get_subscription(db: Session, user: User, sub_id: uuid.UUID) -> WebhookSubscription:
    sub = db.get(WebhookSubscription, sub_id)
    if sub is None or sub.user_id != user.id:
        raise NotFound("Event webhook not found.")
    return sub


def create_subscription(
    db: Session, user: User, *, name: str, url: str, event_types: list[str]
) -> tuple[WebhookSubscription, str]:
    from sonara.services.webhooks import _ensure_enabled, _validate_url, hint

    _ensure_enabled(db)
    count = db.scalar(select(func.count()).where(WebhookSubscription.user_id == user.id)) or 0
    if count >= MAX_SUBSCRIPTIONS:
        raise Conflict(f"You can have at most {MAX_SUBSCRIPTIONS} event webhooks.")
    clean = _validate_url(db, "generic", url, user)
    secret = secrets.token_urlsafe(32)
    sub = WebhookSubscription(user_id=user.id, name=(name.strip() or "Event webhook")[:100],
                              url_encrypted=encrypt_secret(clean), url_hint=hint("generic", clean),
                              secret_encrypted=encrypt_secret(secret), event_types=_events(user, event_types))  # fmt: skip
    db.add(sub)
    db.flush()
    forget_targets()
    return sub, secret


def update_subscription(
    db: Session, user: User, sub: WebhookSubscription, fields: dict[str, Any]
) -> WebhookSubscription:
    from sonara.services.webhooks import _validate_url, hint

    if fields.get("name"):
        sub.name = str(fields["name"]).strip()[:100]
    if fields.get("url"):
        clean = _validate_url(db, "generic", str(fields["url"]), user)
        sub.url_encrypted, sub.url_hint = encrypt_secret(clean), hint("generic", clean)
    if fields.get("event_types") is not None:
        sub.event_types = _events(user, list(fields["event_types"]))
    if fields.get("enabled") is not None:
        sub.enabled = bool(fields["enabled"])
        if sub.enabled:
            sub.failures = 0
    db.flush()
    forget_targets()
    return sub


def delete_subscription(db: Session, sub: WebhookSubscription) -> None:
    db.delete(sub)
    db.flush()
    forget_targets()


def test_subscription(db: Session, sub: WebhookSubscription) -> tuple[bool, int | None, str | None]:
    event = {"id": uuid.uuid4().hex, "type": "ping", "version": VERSION, "ts": utcnow().isoformat(),
             "user_id": str(sub.user_id), "payload": {"message": f"Your event webhook “{sub.name}” works."}}  # fmt: skip
    ok, status_code, error, _ = _send_webhook(db, sub, event)
    sub.last_status, sub.last_error, sub.last_delivery_at = ("ok" if ok else "failed"), error, utcnow()
    db.flush()
    return ok, status_code, error


def deliveries(db: Session, *, subscription_id: uuid.UUID | None = None, module_id: str | None = None,
               limit: int = 50) -> list[WebhookDelivery]:  # fmt: skip
    query = select(WebhookDelivery)
    query = query.where(WebhookDelivery.subscription_id == subscription_id) if subscription_id else \
        query.where(WebhookDelivery.module_id == module_id)  # fmt: skip
    return list(db.scalars(query.order_by(WebhookDelivery.created_at.desc()).limit(limit)))
