"""What a Vault destination's provider offers against deletion, and the honest label for it (owner: policies builder;
spec §55.14, research §3).

Detection only uses calls without side effects (GetBucketVersioning, GetObjectLockConfiguration,
GetBucketLifecycleConfiguration; HeadObject on the connection test's probe). Cloudflare R2, Garage and MEGA S4 don't
offer versioning or Object Lock through the S3 API, so they aren't asked: they are "not available through the S3
API". The result is stored in ``vault_destinations.capabilities``:

```
{"checked_at", "provider": "<flavor>", "versioning": enabled|suspended|disabled|not_available|unknown,
 "object_lock": {"status": enabled|disabled|not_available|unknown, "mode", "default_days"},
 "lifecycle": {"status": configured|none|not_available|unknown, "rules", "noncurrent_expiration"},
 "errors": {call: code}, "store": {local, versioning, provider_sha256, conditional_write},
 "probe_lock": {"mode", "retain_until"} | null}
```

Labels (:func:`immutability`) keep three things apart, exactly as research §3.3 does:

* **provider-enforced**: S3 Object Lock in COMPLIANCE mode on what Sonara writes;
* **provider-enforced, removable by an administrator**: Object Lock in GOVERNANCE mode (whoever may bypass governance
  retention, such as the account owner, can still delete);
* **application-level only**: versioning without Object Lock, and Sonara's own holds (a pinned point,
  ``protected_until``): Sonara won't delete, but anyone with the account's credentials can;
* **none**: nothing keeps deleted data (Garage, MEGA S4, local disks).

Offline or rotated media count only when the administrator declares them (``failure_domain.offline``). Nothing here
ever claims ransomware resistance.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import StorageLocation, StorageProvider, VaultDestination

logger = logging.getLogger("sonara.vault.destinations")

# Providers without versioning or Object Lock in their S3 API (research §3.1): asked nothing about them
NO_S3_LOCK_FLAVORS = frozenset({"r2", "garage"})
NOT_AVAILABLE = "Not available through the S3 API."
IMMUTABILITY_LEVELS = (
    "provider_enforced",
    "provider_enforced_removable",
    "application_only",
    "none",
    "unknown",
)
IMMUTABILITY_LABELS = {
    "provider_enforced": "Provider-enforced (WORM)",
    "provider_enforced_removable": "Provider-enforced, removable by an administrator",
    "application_only": "Application-level only",
    "none": "None",
    "unknown": "Unknown",
}


def _is_mega_s4(provider: StorageProvider) -> bool:
    from urllib.parse import urlparse

    host = (urlparse(provider.endpoint_url or "").hostname or "").lower()
    return host == "mega.io" or host.endswith(".mega.io")


def _not_available(flavor: str, *, lifecycle: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"versioning": "not_available",
            "object_lock": {"status": "not_available", "mode": None, "default_days": None},
            "lifecycle": lifecycle or {"status": "not_available", "rules": 0, "noncurrent_expiration": False},
            "errors": {}, "provider": flavor}  # fmt: skip


def detect(db: Session, destination: VaultDestination, *, store: Any = None) -> dict[str, Any]:
    """Ask the destination's provider what it offers (side-effect-free calls only) and return the
    ``capabilities`` document (not stored: :func:`refresh` stores it)."""
    from sonara.services.vault.store import open_store

    checked = utcnow().isoformat()
    if destination.kind == "builtin":
        result = _not_available("builtin")
        result["store"] = {
            "local": True,
            "versioning": False,
            "provider_sha256": True,
            "conditional_write": True,
        }
        result["checked_at"] = checked
        return result
    location = db.get(StorageLocation, destination.storage_location_id)
    provider = db.get(StorageProvider, location.provider_id) if location is not None else None
    if location is None or provider is None:
        return {"checked_at": checked, "provider": None, "versioning": "unknown",
                "object_lock": {"status": "unknown", "mode": None, "default_days": None},
                "lifecycle": {"status": "unknown", "rules": 0, "noncurrent_expiration": False},
                "errors": {"location": "missing"}, "store": None}  # fmt: skip
    store = store if store is not None else open_store(db, destination)
    caps = getattr(store, "capabilities", None)
    store_caps = caps.to_dict() if caps is not None else None
    if provider.kind != "s3":
        result = _not_available(provider.flavor)
    elif provider.flavor in NO_S3_LOCK_FLAVORS or _is_mega_s4(provider):
        result = _not_available("mega_s4" if _is_mega_s4(provider) else provider.flavor)
        if provider.flavor == "r2":  # R2 has lifecycle rules in its S3 API (and bucket locks outside it)
            status = _protection(store)
            if status is not None:
                result["lifecycle"] = status["lifecycle"]
                result["errors"] = {k: v for k, v in status["errors"].items() if k == "lifecycle"}
    else:
        status = _protection(store)
        if status is None:
            result = {"versioning": "unknown", "object_lock": {"status": "unknown", "mode": None,
                                                               "default_days": None},
                      "lifecycle": {"status": "unknown", "rules": 0, "noncurrent_expiration": False},
                      "errors": {"adapter": "unsupported"}}  # fmt: skip
        else:
            result = status
        result["provider"] = provider.flavor
    result["store"] = store_caps
    result["checked_at"] = checked
    return result


def _protection(store: Any) -> dict[str, Any] | None:
    adapter = getattr(store, "adapter", None)
    inner = getattr(adapter, "inner", adapter)
    method = getattr(inner, "protection_status", None)
    if method is None:
        return None
    try:
        return dict(method())
    except Exception:
        logger.warning("vault destination capability detection failed", exc_info=True)
        return None


def refresh(db: Session, destination: VaultDestination, *, store: Any = None,
            probe_lock: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """Detect and store ``capabilities`` (keeping the probe's lock when not given again)."""
    capabilities = detect(db, destination, store=store)
    previous = destination.capabilities or {}
    capabilities["probe_lock"] = probe_lock if probe_lock is not None else previous.get("probe_lock")
    destination.capabilities = capabilities
    db.flush()
    return capabilities


def object_lock_enabled(destination: VaultDestination) -> bool:
    lock = (destination.capabilities or {}).get("object_lock") or {}
    return isinstance(lock, dict) and lock.get("status") == "enabled"


def write_mode(destination: VaultDestination) -> str:
    """The Object Lock mode Sonara writes with: the bucket's default rule's mode, else GOVERNANCE."""
    lock = (destination.capabilities or {}).get("object_lock") or {}
    mode = lock.get("mode") if isinstance(lock, dict) else None
    return mode if mode in ("GOVERNANCE", "COMPLIANCE") else "GOVERNANCE"


def write_retention(destination: VaultDestination) -> tuple[str, int] | None:
    """The per-object retention (mode, days) written-once objects get on this destination, or None: only when
    ``immutable_days`` is set and the bucket was detected with Object Lock enabled (a bucket without it refuses
    lock headers, so nothing is sent unless detection said so)."""
    if destination.kind != "location" or not destination.immutable_days:
        return None
    if not object_lock_enabled(destination):
        return None
    return write_mode(destination), int(destination.immutable_days)


def immutability(destination: VaultDestination) -> dict[str, Any]:
    """The honest label of what keeps this destination's backups from being deleted: ``level`` (one of
    :data:`IMMUTABILITY_LEVELS`), ``label``, ``detail``, ``offline`` (declared offline or rotated media) and
    ``retain_days`` (what new objects get, None without per-object retention or a default rule)."""
    caps = destination.capabilities or {}
    raw_lock = caps.get("object_lock")
    lock: dict[str, Any] = raw_lock if isinstance(raw_lock, dict) else {}
    versioning = caps.get("versioning")
    offline = bool((destination.failure_domain or {}).get("offline"))
    flavor = caps.get("provider")
    retain_days: int | None = None
    if lock.get("status") == "enabled":
        retain_days = destination.immutable_days or lock.get("default_days")
        mode = write_mode(destination)
        if not retain_days:
            level, detail = (
                "application_only",
                (
                    "Object Lock is on for the bucket, but neither a default retention rule nor this destination's "
                    "immutable days set a retention, so nothing Sonara writes is locked."
                ),
            )
        elif mode == "COMPLIANCE":
            level, detail = (
                "provider_enforced",
                (
                    f"New objects are locked in compliance mode for {retain_days} days: the provider refuses to delete "
                    "them before then, whoever asks."
                ),
            )
        else:
            level, detail = (
                "provider_enforced_removable",
                (
                    f"New objects are locked in governance mode for {retain_days} days: the provider refuses ordinary "
                    "deletes, but an account owner or a credential allowed to bypass governance retention can remove "
                    "them."
                ),
            )
    elif flavor == "r2":
        level, detail = (
            "unknown",
            (
                "Cloudflare R2 bucket locks are set in Cloudflare and can't be read through the S3 API, so Sonara can't "
                "confirm one. They can be removed by the bucket's administrators."
            ),
        )
    elif lock.get("status") == "unknown" or versioning == "unknown":
        level, detail = "unknown", "The provider didn't say whether the bucket has versioning or Object Lock."
    elif versioning == "enabled":
        level, detail = (
            "application_only",
            (
                "Versioning keeps deleted or overwritten objects as older versions, but anyone with the account's "
                "credentials can delete those too."
            ),
        )
    else:
        level, detail = (
            "none",
            (
                "Nothing at the provider keeps deleted backups: Sonara's own holds (pinned points, held points) stop "
                "Sonara from deleting them, not someone with access to the storage."
            ),
        )
    if level in ("none", "application_only", "unknown") and lock.get("status") == "not_available":
        detail = f"{detail} Object Lock: {NOT_AVAILABLE.lower().rstrip('.')}."
    return {"level": level, "label": IMMUTABILITY_LABELS[level], "detail": detail, "offline": offline,
            "retain_days": retain_days if level.startswith("provider_enforced") else None}  # fmt: skip


def counts_as_immutable(destination: VaultDestination) -> bool | None:
    """For 3-2-1-1-0: True when the provider enforces retention on new objects or the destination is declared
    offline; None when that can't be told (R2, unanswered calls); False otherwise. Versioning alone never counts."""
    label = immutability(destination)
    if label["offline"] or label["level"] in ("provider_enforced", "provider_enforced_removable"):
        return True
    if label["level"] == "unknown":
        return None
    return False


APPLICATION_HOLD_LABEL = (
    "Application-level hold: Sonara won't delete this point (pinned or held), but someone with access to the "
    "storage still can."
)


__all__ = [
    "APPLICATION_HOLD_LABEL",
    "IMMUTABILITY_LABELS",
    "IMMUTABILITY_LEVELS",
    "NOT_AVAILABLE",
    "counts_as_immutable",
    "detect",
    "immutability",
    "object_lock_enabled",
    "refresh",
    "write_mode",
    "write_retention",
]
