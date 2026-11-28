"""Webhooks: a user's notifications sent on to Discord or to any service that accepts JSON.

Deliveries run in the worker, are retried on network errors, 429 and 5xx (after 30 s, 2 min and 10 min),
and a webhook that fails five deliveries in a row is turned off and its owner told. Generic webhooks are
signed: ``X-Sonara-Signature: sha256=HMAC(secret, "<timestamp>.<body>")``. Addresses are checked against
server-side request forgery by :mod:`sonara.core.outbound`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.crypto import decrypt_secret, encrypt_secret
from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Notification, User, Webhook
from sonara.services.settings import NotificationSettings, get_group
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

MAX_PER_USER = 10
RETRY_DELAYS = (30, 120, 600)
DISABLE_AFTER = 5
MAX_RETRY_AFTER_S = 600
DISCORD_COLOR = 0x7C5CFF
_DISCORD = re.compile(
    r"^https://(?:(?:canary|ptb)\.)?(?:discord\.com|discordapp\.com)/api/webhooks/\d{5,30}/[A-Za-z0-9_\-]{20,200}/?$"
)


def config(db: Session) -> NotificationSettings:
    return get_group(db, "notifications", NotificationSettings)


def _private_allowed(db: Session, user: User | None) -> bool:
    """Private networks (and plain http) only for administrators, and only when the server allows them."""
    return config(db).allow_private_networks and user is not None and user.has_permission("system.manage")


def _validate_url(db: Session, kind: str, url: str, user: User | None = None) -> str:
    url = url.strip()
    private = _private_allowed(db, user)
    if kind == "discord":
        if not _DISCORD.fullmatch(url):
            raise ValidationFailed(
                {"url": ["paste the webhook URL Discord shows under Integrations → Webhooks"]}
            )
        return url.rstrip("/")
    try:
        outbound.validate_url(url, allow_private=private, allow_http=private)
    except outbound.UnsafeDestination as exc:
        raise ValidationFailed({"url": [str(exc)]}) from exc
    return url


def hint(kind: str, url: str) -> str:
    """A recognisable but harmless form of the address: Discord tokens and query strings are hidden."""
    parts = urlsplit(url)
    if kind == "discord":
        segments = parts.path.split("/")
        webhook_id = segments[3] if len(segments) > 3 else ""
        return f"{parts.hostname}/api/webhooks/{webhook_id}/•••"
    # Tokens often live in the path (…/services/T000/B000/XXXX) or the query: show the first segment only.
    segments = [s for s in parts.path.split("/") if s]
    path = ""
    if segments:
        path = "/" + (segments[0] if len(segments[0]) <= 40 else segments[0][:39] + "…")
        if len(segments) > 1:
            path += "/…"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}{path}{'?…' if parts.query else ''}"[:200]


def _categories(categories: Sequence[str]) -> list[str]:
    from sonara.services.notifications import CATEGORIES

    unknown = [c for c in categories if c not in CATEGORIES]
    if unknown:
        raise ValidationFailed({"categories": [f"unknown categories: {', '.join(unknown)}"]})
    return sorted(set(categories))


def list_for(db: Session, user: User) -> list[Webhook]:
    return list(db.scalars(select(Webhook).where(Webhook.user_id == user.id).order_by(Webhook.created_at)))


def get_own(db: Session, user: User, webhook_id: uuid.UUID) -> Webhook:
    hook = db.get(Webhook, webhook_id)
    if hook is None or hook.user_id != user.id:
        raise NotFound("Webhook not found.")
    return hook


def _ensure_enabled(db: Session) -> None:
    if not config(db).webhooks_enabled:
        raise Forbidden("Webhooks are turned off on this server.")


def create(db: Session, user: User, *, name: str, kind: str, url: str, categories: Sequence[str],
           secret: str | None = None) -> tuple[Webhook, str | None]:  # fmt: skip
    """Add a webhook. Generic webhooks get a signing secret (generated unless given), returned only now."""
    _ensure_enabled(db)
    count = db.scalar(select(func.count()).select_from(Webhook).where(Webhook.user_id == user.id)) or 0
    if count >= MAX_PER_USER:
        raise ValidationFailed({"url": [f"you can have at most {MAX_PER_USER} webhooks"]})
    if kind not in ("discord", "generic"):
        raise ValidationFailed({"kind": ["must be 'discord' or 'generic'"]})
    url = _validate_url(db, kind, url, user)
    plain_secret = None
    if kind == "generic":
        plain_secret = secret or secrets.token_urlsafe(32)
    hook = Webhook(user_id=user.id, name=name.strip()[:100] or "Webhook", kind=kind, url_encrypted=encrypt_secret(url),
                   url_hint=hint(kind, url), secret_encrypted=encrypt_secret(plain_secret) if plain_secret else None,
                   categories=_categories(categories))  # fmt: skip
    db.add(hook)
    db.flush()
    return hook, plain_secret


def update(db: Session, hook: Webhook, fields: dict[str, Any]) -> Webhook:
    if fields.get("name"):
        hook.name = str(fields["name"]).strip()[:100] or hook.name
    if fields.get("url"):
        url = _validate_url(db, hook.kind, str(fields["url"]), db.get(User, hook.user_id))
        hook.url_encrypted, hook.url_hint = encrypt_secret(url), hint(hook.kind, url)
    if "categories" in fields and fields["categories"] is not None:
        hook.categories = _categories(fields["categories"])
    if "enabled" in fields and fields["enabled"] is not None:
        if fields["enabled"] and not hook.enabled:
            _ensure_enabled(db)
            hook.failures, hook.last_status, hook.last_error = 0, None, None
        hook.enabled = bool(fields["enabled"])
    db.flush()
    return hook


def rotate_secret(db: Session, hook: Webhook) -> str:
    if hook.kind != "generic":
        raise ValidationFailed({"kind": ["only generic webhooks are signed"]})
    plain = secrets.token_urlsafe(32)
    hook.secret_encrypted = encrypt_secret(plain)
    db.flush()
    return plain


# --- delivery ----------------------------------------------------------------------------------------------------


def queue(db: Session, user_id: uuid.UUID, notification: Notification) -> int:
    """Schedule delivery of a new notification to the user's matching webhooks (after commit)."""
    if not config(db).webhooks_enabled:
        return 0
    from sonara.services.notifications import out

    payload = out(notification)
    queued = 0
    for hook in db.scalars(select(Webhook).where(Webhook.user_id == user_id, Webhook.enabled.is_(True))):
        if hook.categories and notification.category not in hook.categories:
            continue
        dispatch.enqueue_after_commit(db, "notifications.webhook", queue="default", webhook_id=str(hook.id),
                                      notification=payload)  # fmt: skip
        queued += 1
    return queued


@dataclass(frozen=True, slots=True)
class Outcome:
    ok: bool
    status_code: int | None = None
    error: str | None = None
    retry_after: int | None = None  # seconds; None = don't retry


def _body(hook: Webhook, user: User, notification: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
    from sonara.services.notifications import CATEGORIES

    category = CATEGORIES.get(str(notification.get("category")))
    if hook.kind == "discord":
        embed: dict[str, Any] = {
            "title": str(notification.get("title", ""))[:256],
            "color": DISCORD_COLOR,
            "timestamp": notification.get("updated_at") or notification.get("created_at"),
            "footer": {"text": f"Sonara · {category.label if category else notification.get('category')}"},
        }
        if notification.get("body"):
            embed["description"] = str(notification["body"])[:4000]
        # Never let a title or body ping @everyone, roles or users.
        doc: dict[str, Any] = {"username": "Sonara", "allowed_mentions": {"parse": []}, "embeds": [embed]}
        return json.dumps(doc, ensure_ascii=False).encode("utf-8"), {}
    doc = {"type": "notification", "notification": notification,
           "user": {"id": str(user.id), "username": user.username}}  # fmt: skip
    body = json.dumps(doc, ensure_ascii=False).encode("utf-8")
    timestamp = str(int(utcnow().timestamp()))
    headers = {"X-Sonara-Event": "notification", "X-Sonara-Delivery": str(uuid.uuid4()),
               "X-Sonara-Timestamp": timestamp}  # fmt: skip
    if hook.secret_encrypted:
        key = decrypt_secret(hook.secret_encrypted).encode("utf-8")
        digest = hmac.new(key, timestamp.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
        headers["X-Sonara-Signature"] = f"sha256={digest}"
    return body, headers


def send(db: Session, hook: Webhook, notification: dict[str, Any]) -> Outcome:
    """Make one delivery attempt."""
    user = db.get(User, hook.user_id)
    if user is None:
        return Outcome(False, error="The owner no longer exists.")
    private = _private_allowed(db, user) and hook.kind == "generic"
    try:
        body, headers = _body(hook, user, notification)
        response = outbound.post_json(decrypt_secret(hook.url_encrypted), {}, content=body, headers=headers,
                                      allow_private=private, allow_http=private)  # fmt: skip
    except outbound.UnsafeDestination as exc:
        return Outcome(False, error=str(exc))
    except httpx.HTTPError as exc:
        return Outcome(False, error=f"Couldn't reach it: {type(exc).__name__}", retry_after=0)
    except Exception as exc:  # e.g. the stored URL can't be decrypted after a secret-key change
        return Outcome(False, error=f"{type(exc).__name__}: {exc}"[:500])
    if 200 <= response.status_code < 300:
        return Outcome(True, response.status_code)
    message = f"It answered HTTP {response.status_code}."
    if response.status_code == 429:
        try:
            wait = int(float(response.headers.get("retry-after", "0")))
        except ValueError:
            wait = 0
        return Outcome(False, 429, message, retry_after=max(0, min(wait, MAX_RETRY_AFTER_S)))
    if response.status_code >= 500:
        return Outcome(False, response.status_code, message, retry_after=0)
    return Outcome(False, response.status_code, message)


def record(db: Session, hook: Webhook, outcome: Outcome, *, final: bool, count_failure: bool = True) -> None:
    """Store the result of a delivery; turn the webhook off after repeated final failures."""
    hook.last_sent_at = utcnow()
    if outcome.ok:
        hook.last_status, hook.last_error, hook.failures = "ok", None, 0
        db.flush()
        return
    hook.last_error = outcome.error
    if not final:
        hook.last_status = "retrying"
        db.flush()
        return
    hook.last_status = "failed"
    if not count_failure:
        db.flush()
        return
    hook.failures += 1
    db.flush()
    if hook.failures >= DISABLE_AFTER and hook.enabled:
        hook.enabled = False
        db.flush()
        from sonara.services import notifications

        notifications.notify(
            db, hook.user_id, "account", f"Webhook “{hook.name}” was turned off",
            f"It failed {hook.failures} deliveries in a row ({outcome.error}). Check it and turn it back on in "
            "Settings → Notifications.", data={"webhook_id": str(hook.id)},
        )  # fmt: skip


def deliver(webhook_id: uuid.UUID, notification: dict[str, Any], *, attempt: int) -> str | int:
    """One delivery attempt from the worker. Returns "ok", "failed", "skipped", or seconds to wait before
    retrying."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        hook = db.get(Webhook, webhook_id)
        if hook is None or not hook.enabled or not config(db).webhooks_enabled:
            return "skipped"
        outcome = send(db, hook, notification)
        retryable = outcome.retry_after is not None and attempt < len(RETRY_DELAYS)
        record(db, hook, outcome, final=not retryable)
        if outcome.ok:
            return "ok"
        if retryable:
            return max(RETRY_DELAYS[attempt], outcome.retry_after or 0)
        logger.info("webhook delivery failed", extra={"webhook_id": str(webhook_id), "error": outcome.error})
        return "failed"


def test(db: Session, hook: Webhook, user: User) -> Outcome:
    """Send a test message right away and record the result."""
    _ensure_enabled(db)
    now = utcnow().isoformat()
    sample = {"id": str(uuid.uuid4()), "category": "account", "title": "Test notification from Sonara",
              "body": f"Your webhook “{hook.name}” works.", "data": {"test": True}, "count": 1,
              "read": False, "created_at": now, "updated_at": now}  # fmt: skip
    outcome = send(db, hook, sample)
    record(db, hook, outcome, final=True, count_failure=False)
    return outcome
