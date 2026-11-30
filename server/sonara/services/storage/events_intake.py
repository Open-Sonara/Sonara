"""Provider event notifications (contract §11): ``POST /api/v1/storage/locations/{id}/events?token=…``.

A bucket that sends notifications (MinIO, Ceph, Amazon S3 through SNS or a webhook bridge) tells Sonara when objects
are created or removed, so a library on that bucket picks up changes without waiting for the next scan.

* **Authentication**: the secret token in the address (``POST …/events-token`` makes one and shows it once). Only
  its hash is stored and compared in constant time. Unknown locations and wrong tokens get the same ``401``, and
  repeated failures from one address are slowed down (``429``).
* **Formats**: the S3 event JSON (``Records[].eventName`` ``ObjectCreated:*`` / ``ObjectRemoved:*``, MinIO's
  ``s3:``-prefixed names too; ``s3.object.key`` URL-encoded) and the SNS envelope: a ``SubscriptionConfirmation`` is
  confirmed only when its ``SubscribeURL`` is ``https://sns.<region>.amazonaws.com/…`` (fetched through
  ``core.outbound``), and a ``Notification`` is unwrapped. Test events are accepted and ignored.
* **What happens**: each distinct key inside the location's prefix queues ``library.scan_object(root_id, key)``
  (the scanner checks the object with ``head()``, so a removal marks a file missing only when the object is really
  gone). Keys outside the prefix, other buckets, folder markers and Sonara's own test objects are ignored. Bodies are
  limited to :data:`MAX_BODY_BYTES`, keys per request to :data:`MAX_KEYS`, requests per location per minute to
  :data:`PER_LOCATION_PER_MINUTE`.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote_plus, urlsplit

from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, SonaraError, Unauthenticated
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.models import StorageLocation
from sonara.services.storage import locations
from sonara.services.storage.base import TEST_PREFIX, InvalidKey, validate_key

logger = logging.getLogger("sonara.storage.events")

MAX_BODY_BYTES = 1024 * 1024
MAX_KEYS = 1000
PER_LOCATION_PER_MINUTE = 600
FAILURES_PER_ADDRESS = 20  # wrong tokens per client address per 10 minutes
SCAN_TASK = "library.scan_object"
_SNS_HOST = re.compile(r"^sns\.[a-z]{2}(?:-[a-z]+)+-\d\.amazonaws\.com(?:\.cn)?$")
_EVENT_KINDS = ("ObjectCreated:", "ObjectRemoved:")


class PayloadTooLarge(SonaraError):
    status_code, code = 413, "payload_too_large"


@dataclass
class IntakeResult:
    queued: int = 0
    ignored: int = 0
    confirmed: bool = False
    keys: list[str] = field(default_factory=list)

    def out(self) -> dict[str, Any]:
        result: dict[str, Any] = {"queued": self.queued, "ignored": self.ignored}
        if self.confirmed:
            result["confirmed"] = True
        return result


def _limiter() -> RateLimiter:
    return RateLimiter(get_redis())


def _failure_limit(ip_address: str | None) -> Limit:
    return Limit(f"storage-events-fail:{ip_address or 'unknown'}", FAILURES_PER_ADDRESS, 600)


def authenticate(
    db: Session, location_id: uuid.UUID, token: str | None, *, ip_address: str | None
) -> StorageLocation:
    """The location whose event token this is, or ``401`` (the same for unknown locations and wrong tokens)."""
    limiter = _limiter()
    limiter.check(_failure_limit(ip_address))
    location = db.get(StorageLocation, location_id)
    if location is None or not locations.verify_events_token(location, token):
        limiter.hit(_failure_limit(ip_address))
        raise Unauthenticated("This event address isn't valid. Make a new one in the location's settings.")
    limiter.consume(Limit(f"storage-events:{location.id}", PER_LOCATION_PER_MINUTE, 60))
    return location


def parse(body: bytes) -> dict[str, Any]:
    if len(body) > MAX_BODY_BYTES:
        raise PayloadTooLarge("An event notification can be at most 1 MB.")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BadRequest("The notification isn't JSON.") from exc
    if not isinstance(data, dict):
        raise BadRequest("The notification isn't a JSON object.")
    return data


def _sns_subscribe_url(value: Any) -> str:
    url = str(value or "")
    parts = urlsplit(url)
    if parts.scheme != "https" or not _SNS_HOST.match(parts.hostname or "") or parts.port not in (None, 443) \
            or parts.username or parts.password:  # fmt: skip
        raise BadRequest(
            "Only Amazon SNS subscription addresses (https://sns.<region>.amazonaws.com/) are confirmed."
        )
    return url


def confirm_subscription(url: str) -> None:
    """Visit an SNS ``SubscribeURL`` (already checked by :func:`_sns_subscribe_url`) through ``core.outbound``."""
    from sonara.core import outbound

    try:
        _final, response = outbound.fetch(url, allow_private=False, allow_http=False, timeout=10.0,
                                          max_bytes=64 * 1024, max_redirects=0)  # fmt: skip
    except Exception as exc:
        logger.info("SNS subscription not confirmed", extra={"error": type(exc).__name__})
        raise BadRequest("The subscription couldn't be confirmed with Amazon SNS.") from exc
    if response.status_code != 200:
        raise BadRequest("Amazon SNS didn't accept the subscription confirmation.")


def _records(data: dict[str, Any]) -> list[dict[str, Any]]:
    records = data.get("Records")
    if records is None:
        return []
    if not isinstance(records, list):
        raise BadRequest("The notification's Records aren't a list.")
    return [r for r in records if isinstance(r, dict)]


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _relative_key(location: StorageLocation, record: dict[str, Any]) -> str | None:
    """The record's object key relative to the location, or None when it doesn't concern the location's files."""
    name = str(record.get("eventName") or "").removeprefix("s3:")
    if not name.startswith(_EVENT_KINDS):
        return None
    s3 = _mapping(record.get("s3"))
    bucket = _mapping(s3.get("bucket")).get("name")
    if bucket and location.bucket and bucket != location.bucket:
        return None
    raw = _mapping(s3.get("object")).get("key")
    if not isinstance(raw, str) or not raw:
        return None
    key = unquote_plus(raw)
    prefix = location.prefix or ""
    if not key.startswith(prefix):
        return None
    relative = key[len(prefix) :]
    if not relative or relative.endswith("/") or relative.startswith(TEST_PREFIX):
        return None
    try:
        return validate_key(relative, prefix=prefix)
    except InvalidKey:
        return None


def handle(db: Session, location: StorageLocation, data: dict[str, Any]) -> IntakeResult:
    """Apply one notification body: confirm an SNS subscription, or queue a single-object scan per changed key."""
    from sonara.worker import dispatch

    result = IntakeResult()
    kind = data.get("Type")
    if kind == "SubscriptionConfirmation":
        confirm_subscription(_sns_subscribe_url(data.get("SubscribeURL")))
        result.confirmed = True
        return result
    if kind == "UnsubscribeConfirmation":
        return result
    if kind == "Notification":
        message = data.get("Message")
        if not isinstance(message, str) or len(message) > MAX_BODY_BYTES:
            raise BadRequest("The SNS notification has no message.")
        data = parse(message.encode("utf-8"))
    records = _records(data)
    if not records:  # e.g. s3:TestEvent when notifications are set up
        return result
    root = locations.library_root_of(db, location)
    seen: set[str] = set()
    for record in records[:MAX_KEYS]:
        key = _relative_key(location, record)
        if key is None or root is None or key in seen:
            result.ignored += 1
            continue
        seen.add(key)
        dispatch.enqueue_after_commit(db, SCAN_TASK, queue="default", root_id=str(root.id), key=key)
        result.queued += 1
        result.keys.append(key)
    result.ignored += max(0, len(records) - MAX_KEYS)
    return result


def receive(
    db: Session, location_id: uuid.UUID, token: str | None, body: bytes, *, ip_address: str | None
) -> dict[str, Any]:
    """The whole intake for one request (after the body was read within :data:`MAX_BODY_BYTES`)."""
    location = authenticate(db, location_id, token, ip_address=ip_address)
    result = handle(db, location, parse(body))
    if result.queued or result.confirmed:
        logger.info("storage events received",
                    extra={"location_id": str(location.id), "queued": result.queued, "confirmed": result.confirmed})  # fmt: skip
    return result.out()


__all__ = [
    "MAX_BODY_BYTES",
    "SCAN_TASK",
    "IntakeResult",
    "PayloadTooLarge",
    "authenticate",
    "handle",
    "parse",
    "receive",
]
