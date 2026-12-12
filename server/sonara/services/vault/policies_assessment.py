"""The 3-2-1 assessment of a policy's destinations (owner: policies builder; spec §55.8, decisions §3).

Five checks, each ``met``, ``not_met`` or ``unknown`` with the reason:

* **copies**: the original plus one copy per enabled destination of the policy (destinations on the same storage
  location count once); three wanted;
* **failure_domains**: distinct storage failure domains among them; two wanted. The original and every local
  rollback copy are "this server". Copies with a remote provider are in that provider account's domain (different
  buckets or prefixes on one account are one domain, a declared ``provider_account`` too); other independent copies
  in their declared hardware group. A destination whose role is unknown makes the count unknown unless two domains
  are already certain;
* **offsite**: a copy declared off-site, or at a public cloud provider not declared on-site; one wanted;
* **immutable**: a copy the provider keeps from deletion (S3 Object Lock retention on what Sonara writes) or declared
  offline; versioning alone doesn't count (3-2-1-1-0 only);
* **zero_errors**: the policy's latest verification and latest restore test both passed (3-2-1-1-0 only).

``target`` is the policy's ``protection_target``: ``none`` (reported, nothing required), ``3-2-1`` (copies, failure
domains, off-site) or ``3-2-1-1-0`` (all five). ``met`` is the target's result: ``not_met`` when a required check
isn't met, ``unknown`` when one can't be told, else ``met``; ``None`` without a target.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sonara.models import (
    StorageLocation,
    StorageProvider,
    VaultDestination,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultRestoreTest,
    VaultVerification,
)
from sonara.services.vault import destinations, destinations_capabilities

__all__ = ["CHECKS", "TARGET_CHECKS", "assess", "assess_destinations", "destination_facts"]

CHECKS = ("copies", "failure_domains", "offsite", "immutable", "zero_errors")
TARGET_CHECKS = {
    "none": (),
    "3-2-1": ("copies", "failure_domains", "offsite"),
    "3-2-1-1-0": CHECKS,
}
THIS_SERVER = "this-server"


def destination_facts(db: Session, destination: VaultDestination) -> dict[str, Any]:
    """What the assessment needs to know about one destination: role, storage (copy) key, failure domain (None:
    unknown), off-site (True/False/None), immutable or offline (True/False/None)."""
    role = destinations.classify(db, destination)
    location = (
        db.get(StorageLocation, destination.storage_location_id) if destination.storage_location_id else None
    )
    provider = db.get(StorageProvider, location.provider_id) if location is not None else None
    domain_info = destination.failure_domain or {}
    site = domain_info.get("site")
    storage = "builtin" if destination.kind == "builtin" else f"location:{destination.storage_location_id}"
    domain: str | None
    domain_label: str | None
    if role["role"] == "local_rollback":
        domain, domain_label = THIS_SERVER, "This server"
    elif provider is not None and provider.kind not in ("local",):
        account = str(domain_info.get("provider_account") or "").strip()
        domain = f"account:{account.casefold()}" if account else f"provider:{provider.id}"
        domain_label = account or provider.name
        if role["role"] == "unknown":
            domain = None  # whether that account's storage is independent of this server isn't known
    elif role["role"] == "independent":
        group = str(domain_info.get("hardware_group") or "").strip()
        domain = f"hardware:{group.casefold()}" if group else f"destination:{destination.id}"
        domain_label = group or destination.name
    else:
        domain, domain_label = None, None
    offsite: bool | None
    if site == "offsite":
        offsite = True
    elif site == "onsite" or role["role"] == "local_rollback":
        offsite = False
    elif (provider is not None and provider.kind == "s3" and provider.flavor in destinations.CLOUD_FLAVORS
          and role["role"] == "independent"):  # fmt: skip
        offsite = True
    else:
        offsite = None
    label = destinations_capabilities.immutability(destination)
    return {
        "id": destination.id, "name": destination.name, "enabled": destination.enabled, "health": destination.health,
        "role": role["role"], "role_source": role["source"], "role_reasons": role["reasons"], "storage": storage,
        "domain": domain, "domain_label": domain_label, "offsite": offsite,
        "immutable": destinations_capabilities.counts_as_immutable(destination), "immutability": label["level"],
        "encryption": destination.encryption,
    }  # fmt: skip


def _check(key: str, status: str, reason: str, **extra: Any) -> dict[str, Any]:
    return {"key": key, "status": status, "reason": reason, **extra}


def _errors(db: Session, policy_id: uuid.UUID | None) -> dict[str, Any]:
    if policy_id is None:
        return _check("zero_errors", "unknown", "No policy: nothing verified yet.")
    points = select(VaultRecoveryPoint.id).where(VaultRecoveryPoint.policy_id == policy_id)
    verification = db.scalar(select(VaultVerification).where(VaultVerification.point_id.in_(points),
                                                             VaultVerification.status.in_(("passed", "failed",
                                                                                           "error")))
                             .order_by(VaultVerification.started_at.desc()).limit(1))  # fmt: skip
    test = db.scalar(select(VaultRestoreTest).where(or_(VaultRestoreTest.policy_id == policy_id,
                                                        VaultRestoreTest.point_id.in_(points)),
                                                    VaultRestoreTest.status.in_(("passed", "failed")))
                     .order_by(VaultRestoreTest.created_at.desc()).limit(1))  # fmt: skip
    details = {"verification": verification.status if verification else None,
               "verified_at": verification.finished_at or verification.started_at if verification else None,
               "restore_test": test.status if test else None,
               "restore_tested_at": test.finished_at or test.created_at if test else None}  # fmt: skip
    if verification is not None and verification.status != "passed":
        return _check("zero_errors", "not_met", "The latest verification found errors.", **details)
    if test is not None and test.status != "passed":
        return _check("zero_errors", "not_met", "The latest restore test failed.", **details)
    if verification is None:
        return _check("zero_errors", "unknown", "No verification has run yet.", **details)
    if test is None:
        return _check("zero_errors", "unknown", "No restore test has run yet.", **details)
    return _check("zero_errors", "met", "The latest verification and restore test passed.", **details)


def assess_destinations(
    db: Session,
    destination_rows: list[VaultDestination],
    *,
    target: str = "none",
    policy_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """The assessment of a set of destinations (a policy's, or a proposed set before saving)."""
    facts = [destination_facts(db, d) for d in destination_rows if d.enabled]
    storages = {f["storage"] for f in facts}
    copies = 1 + len(storages)
    checks: list[dict[str, Any]] = []
    checks.append(_check("copies", "met" if copies >= 3 else "not_met",
                         f"{copies} cop{'y' if copies == 1 else 'ies'} including the original"
                         + ("" if copies >= 3 else "; three are wanted") + ".", value=copies, required=3))  # fmt: skip
    domains = {THIS_SERVER} | {f["domain"] for f in facts if f["domain"] is not None}
    unknown_domains = [f["name"] for f in facts if f["domain"] is None]
    if len(domains) >= 2:
        status, reason = "met", f"{len(domains)} independent failure domains."
    elif unknown_domains:
        status, reason = "unknown", (f"Sonara can't tell whether {', '.join(unknown_domains)} fails together with "
                                     "this server; declare its failure domain.")  # fmt: skip
    else:
        status, reason = "not_met", ("Every copy is on this server or in one failure domain (buckets on one provider "
                                     "account count once).")  # fmt: skip
    checks.append(_check("failure_domains", status, reason, value=len(domains), required=2,
                         unknown=unknown_domains))  # fmt: skip
    offsite = [f["name"] for f in facts if f["offsite"] is True]
    unsure = [f["name"] for f in facts if f["offsite"] is None]
    if offsite:
        checks.append(
            _check("offsite", "met", f"Off-site: {', '.join(offsite)}.", value=len(offsite), required=1)
        )
    elif unsure:
        checks.append(_check("offsite", "unknown", f"Declare whether {', '.join(unsure)} is off-site.", value=0,
                             required=1))  # fmt: skip
    else:
        checks.append(_check("offsite", "not_met", "No copy is off-site.", value=0, required=1))
    locked = [f["name"] for f in facts if f["immutable"] is True]
    unclear = [f["name"] for f in facts if f["immutable"] is None]
    if locked:
        checks.append(_check("immutable", "met", f"Immutable or offline: {', '.join(locked)}.", value=len(locked),
                             required=1))  # fmt: skip
    elif unclear:
        checks.append(_check("immutable", "unknown", f"Sonara can't confirm whether {', '.join(unclear)} keeps "
                             "deleted data.", value=0, required=1))  # fmt: skip
    else:
        checks.append(_check("immutable", "not_met", "No copy is immutable (provider-enforced retention) or offline; "
                             "versioning alone doesn't count.", value=0, required=1))  # fmt: skip
    checks.append(_errors(db, policy_id))
    required = TARGET_CHECKS.get(target, ())
    for check in checks:
        check["required_by_target"] = check["key"] in required
    states = [c["status"] for c in checks if c["key"] in required]
    met: str | None
    if not required:
        met = None
    elif "not_met" in states:
        met = "not_met"
    elif "unknown" in states:
        met = "unknown"
    else:
        met = "met"
    return {"target": target, "met": met, "checks": checks, "destinations": facts}


def assess(db: Session, policy: VaultPolicy) -> dict[str, Any]:
    """The policy's 3-2-1 assessment (see the module docstring); BR shows it on the overview."""
    rows = [d for d in (db.get(VaultDestination, i) for i in policy.destination_ids or []) if d is not None]
    return assess_destinations(db, rows, target=policy.protection_target or "none", policy_id=policy.id)
