"""Recovery points as people see them (``/vault/recovery-points``, ``/vault/backups``; decisions §7): lists with
filters, details, the sanitised manifest, pinning and notes, and the **preview** of a backup before it runs.

What leaves the server here never holds object names, key ids, absolute paths or URLs. Without ``vault.manage`` (the
``vault.restore`` holders) a point shows its coverage and status but nothing about its destinations.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import exists, or_, select, text, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, NotFound
from sonara.models import (
    LibraryRoot,
    VaultDestination,
    VaultJob,
    VaultObject,
    VaultPointCopy,
    VaultPolicy,
    VaultProtectedAsset,
    VaultRecoveryPoint,
)
from sonara.services.vault import engine_chain, engine_media, registry

logger = logging.getLogger("sonara.vault.engine")

_PREVIEW_BATCH = 2000
# Fields of a manifest part that may be shown (never ``object`` names or stored-object hashes).
_PART_FIELDS = ("sha256", "size", "format", "format_version", "alembic_revision", "tables", "rows", "members",
                "excluded", "nulled", "entries", "lines")  # fmt: skip
_MANIFEST_FIELDS = ("id", "kind", "parent", "base", "created_at", "completed_at", "status", "categories", "coverage",
                    "boundary", "counts", "instance_id", "sonara_version", "note", "origin", "operation_id",
                    "compression")  # fmt: skip

__all__ = ["get_point", "list_points", "manifest", "point_out", "preview", "set_note", "set_pinned"]


# --- points -----------------------------------------------------------------------------------------------------------


def get_point(db: Session, point_id: uuid.UUID) -> VaultRecoveryPoint:
    point = db.get(VaultRecoveryPoint, point_id)
    if point is None:
        raise NotFound("Recovery point not found.")
    return point


def _coverage_for(coverage: dict[str, Any], manager: bool) -> dict[str, Any]:
    if manager:
        return coverage
    return {k: v for k, v in coverage.items() if k not in ("destinations", "budget")}


def _copies(db: Session, point_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict[str, Any]]]:
    out: dict[uuid.UUID, list[dict[str, Any]]] = {}
    if not point_ids:
        return out
    rows = db.execute(
        select(VaultPointCopy, VaultDestination.name, VaultDestination.kind, VaultDestination.encryption)
        .join(VaultDestination, VaultDestination.id == VaultPointCopy.destination_id)
        .where(VaultPointCopy.point_id.in_(point_ids))
        .order_by(VaultPointCopy.created_at)
    )
    for copy, name, kind, encryption in rows:
        out.setdefault(copy.point_id, []).append({
            "destination_id": copy.destination_id, "destination_name": name, "destination_kind": kind,
            "encrypted": encryption != "none", "state": copy.state, "verify_level": copy.verify_level,
            "verified_at": copy.verified_at, "bytes_new": copy.bytes_new, "objects_new": copy.objects_new,
            "retain_until": copy.retain_until, "error": copy.error, "created_at": copy.created_at,
        })  # fmt: skip
    return out


def point_out(
    db: Session,
    point: VaultRecoveryPoint,
    *,
    manager: bool,
    copies: list[dict[str, Any]] | None = None,
    policy_name: str | None = None,
) -> dict[str, Any]:
    """A point for the API: everything without object names; destinations only for ``vault.manage``."""
    if policy_name is None and point.policy_id is not None:
        policy_name = db.scalar(select(VaultPolicy.name).where(VaultPolicy.id == point.policy_id))
    if manager and copies is None:
        copies = _copies(db, [point.id]).get(point.id, [])
    return {
        "id": point.id, "kind": point.kind, "status": point.status, "policy_id": point.policy_id,
        "policy_name": policy_name, "parent_id": point.parent_id, "base_id": point.base_id,
        "categories": list(point.categories or []), "coverage": _coverage_for(point.coverage or {}, manager),
        "instance_complete": point.instance_complete, "boundary": point.boundary or {}, "counts": point.counts or {},
        "pinned": point.pinned, "protected_until": point.protected_until, "operation_id": point.operation_id,
        "verification": point.verification, "verified_at": point.verified_at,
        "restore_tested_at": point.restore_tested_at, "legacy": point.legacy_backup_id is not None,
        "note": point.note, "error": point.error if manager else None, "created_by_id": point.created_by_id,
        "created_at": point.created_at, "completed_at": point.completed_at, "expires_at": point.expires_at,
        "copies": copies if manager else None,
    }  # fmt: skip


def list_points(
    db: Session,
    *,
    manager: bool,
    policy_id: uuid.UUID | None = None,
    destination_id: uuid.UUID | None = None,
    kind: str | None = None,
    status: str | None = None,
    verification: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 50,
    after: tuple[datetime, uuid.UUID] | None = None,
) -> list[dict[str, Any]]:
    """Points newest first (``deleted`` ones only when asked for by status). ``destination_id`` needs
    ``vault.manage``."""
    if kind is not None and kind not in registry.POINT_KINDS:
        raise BadRequest("Unknown recovery point kind.", details={"kinds": list(registry.POINT_KINDS)})
    if status is not None and status not in registry.POINT_STATUSES:
        raise BadRequest(
            "Unknown recovery point status.", details={"statuses": list(registry.POINT_STATUSES)}
        )
    if verification is not None and verification not in registry.VERIFICATION_STATES:
        raise BadRequest("Unknown verification state.",
                         details={"states": list(registry.VERIFICATION_STATES)})  # fmt: skip
    if destination_id is not None and not manager:
        raise BadRequest("Filtering by destination needs the Vault manage permission.")
    stmt = select(VaultRecoveryPoint, VaultPolicy.name).outerjoin(
        VaultPolicy, VaultPolicy.id == VaultRecoveryPoint.policy_id
    )
    stmt = stmt.where(VaultRecoveryPoint.status == status) if status else stmt.where(
        VaultRecoveryPoint.status != "deleted")  # fmt: skip
    if policy_id is not None:
        stmt = stmt.where(VaultRecoveryPoint.policy_id == policy_id)
    if kind is not None:
        stmt = stmt.where(VaultRecoveryPoint.kind == kind)
    if verification is not None:
        stmt = stmt.where(VaultRecoveryPoint.verification == verification)
    if since is not None:
        stmt = stmt.where(VaultRecoveryPoint.created_at >= since)
    if until is not None:
        stmt = stmt.where(VaultRecoveryPoint.created_at < until)
    if destination_id is not None:
        stmt = stmt.where(exists().where(VaultPointCopy.point_id == VaultRecoveryPoint.id,
                                         VaultPointCopy.destination_id == destination_id))  # fmt: skip
    if after is not None:
        stmt = stmt.where(tuple_(VaultRecoveryPoint.created_at, VaultRecoveryPoint.id) < tuple_(*after))
    rows = db.execute(
        stmt.order_by(VaultRecoveryPoint.created_at.desc(), VaultRecoveryPoint.id.desc()).limit(limit)
    )
    found = [(point, name) for point, name in rows]
    copies = _copies(db, [p.id for p, _ in found]) if manager else {}
    return [point_out(db, p, manager=manager, copies=copies.get(p.id, []) if manager else None, policy_name=name)
            for p, name in found]  # fmt: skip


def set_pinned(db: Session, point: VaultRecoveryPoint, pinned: bool) -> VaultRecoveryPoint:
    """Pin (retention never removes it) or unpin a point."""
    if point.status in ("deleted", "expired"):
        raise Conflict("This recovery point is gone.", details={"reason": "point_gone"})
    if point.status == "creating":
        raise Conflict("This recovery point is still being created.", details={"reason": "point_creating"})
    point.pinned = pinned
    db.flush()
    _publish(db, point)
    return point


def set_note(db: Session, point: VaultRecoveryPoint, note: str | None) -> VaultRecoveryPoint:
    if point.status == "deleted":
        raise Conflict("This recovery point is gone.", details={"reason": "point_gone"})
    point.note = (note or "").strip()[:2000] or None
    db.flush()
    _publish(db, point)
    return point


def _publish(db: Session, point: VaultRecoveryPoint) -> None:
    from sonara.services.vault import engine

    engine.publish_point(db, point)


def manifest(
    db: Session, point: VaultRecoveryPoint, *, manager: bool, destination_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """The point's manifest read from a stored copy (the one asked for, else the first readable), sanitised: no
    object names, stored-object hashes, key ids or destination details (those only as ``destination`` for
    ``vault.manage``)."""
    from sonara.services.vault import keys, repository
    from sonara.services.vault.store import StoreError, open_store

    if point.legacy_backup_id is not None or point.kind == "legacy":
        raise Conflict("Backups from earlier versions have no manifest.", details={"reason": "legacy"})
    if destination_id is not None and not manager:
        raise BadRequest("Choosing a destination needs the Vault manage permission.")
    stmt = select(VaultPointCopy).where(VaultPointCopy.point_id == point.id,
                                        VaultPointCopy.state.in_(("stored", "verified")))  # fmt: skip
    if destination_id is not None:
        stmt = stmt.where(VaultPointCopy.destination_id == destination_id)
    copies = list(db.scalars(stmt.order_by(VaultPointCopy.created_at)))
    if not copies:
        raise NotFound("No stored copy of this recovery point.")
    problem = "unreadable"
    for copy in copies:
        destination = db.get(VaultDestination, copy.destination_id)
        if destination is None:
            continue
        try:
            store = open_store(db, destination)
            raw = repository.read_point_manifest(
                store, point.id, keys.encryption_for(db, destination, reading=True)
            )
        except keys.KeyUnavailable:
            problem = "key_unavailable"
            continue
        except (StoreError, repository.RepositoryError, ValueError):
            logger.info("a point manifest couldn't be read", extra={"point_id": str(point.id)}, exc_info=True)
            problem = "unreadable"
            continue
        clean = sanitise(raw, manager=manager)
        if manager:
            clean["destination"] = {"id": destination.id, "name": destination.name,
                                    "encrypted": destination.encryption != "none"}  # fmt: skip
        return clean
    raise Conflict("The recovery point's manifest can't be read right now.", details={"reason": problem})


def sanitise(raw: dict[str, Any], *, manager: bool) -> dict[str, Any]:
    out: dict[str, Any] = {k: raw.get(k) for k in _MANIFEST_FIELDS if k in raw}
    policy = raw.get("policy")
    out["policy"] = {"id": policy.get("id"), "name": policy.get("name")} if isinstance(policy, dict) else None
    out["coverage"] = _coverage_for(dict(raw.get("coverage") or {}), manager)
    out["encrypted"] = bool(raw.get("key_id"))
    for part in ("database", "files", "catalog", "config"):
        value = raw.get(part)
        out[part] = {k: value[k] for k in _PART_FIELDS if k in value} if isinstance(value, dict) else None
    out["secret_key"] = {"stored": bool(raw.get("secret_key"))}
    cleaned: dict[str, Any] = json.loads(json.dumps(out, default=str))
    return cleaned


# --- backups (jobs of kind ``backup``) ------------------------------------------------------------------------------


def backup_detail(db: Session, job: VaultJob) -> dict[str, Any]:
    """A backup job and its point (once it exists)."""
    point = db.get(VaultRecoveryPoint, job.id)
    return {"job": job, "point": point_out(db, point, manager=True) if point is not None else None}


# --- preview --------------------------------------------------------------------------------------------------------


def preview(
    db: Session,
    *,
    policy_id: uuid.UUID | None,
    kind: str | None,
    categories: list[str] | None,
    destination_ids: list[uuid.UUID] | None,
) -> dict[str, Any]:
    """What a backup would hold and move, before it runs: categories, the database's size, assets and bytes per media
    category, and per destination the bytes new after dedupe (assets the destination already protects, or whose
    known SHA-256 it already stores, cost nothing; files whose content isn't known yet are counted as "to hash" and
    as new), the estimated transfer time at the ``backups`` bandwidth limit and the estimated monthly storage cost
    (estimates), and warnings."""
    from sonara.services.vault import engine, paths

    policy = db.get(VaultPolicy, policy_id) if policy_id is not None else None
    if policy_id is not None and policy is None:
        raise NotFound("Backup policy not found.")
    kind = kind or (policy.backup_type if policy is not None else "metadata")
    if kind not in engine.RUNNABLE_KINDS:
        raise BadRequest(f"Unknown recovery point kind {kind!r}.")
    wanted = categories or (
        list(policy.categories or []) if policy is not None else list(registry.CATEGORIES)
    )
    chosen = engine.effective_categories(kind, wanted)
    destinations = engine.resolve_destinations(db, destination_ids or None, policy)
    media_cats = [c for c in chosen if registry.CATEGORIES[c].media]
    plan = engine_chain.plan_chain(db, policy=policy, kind=kind, media_categories=set(media_cats),
                                   destination_ids=[d.id for d in destinations])  # fmt: skip
    database = None
    if "database" in chosen:
        database = {"bytes": int(db.scalar(text("SELECT pg_database_size(current_database())")) or 0),
                    "tables": int(db.scalar(text("SELECT count(*) FROM information_schema.tables WHERE "
                                                 "table_schema = 'public' AND table_type = 'BASE TABLE'")) or 0)}  # fmt: skip
    roots = None
    if policy is not None and policy.library_root_ids:
        roots = frozenset(str(r) for r in policy.library_root_ids)
    selection = engine_media.Selection(frozenset(media_cats), roots)
    per_dest: dict[uuid.UUID, dict[str, Any]] = {
        d.id: {"new_bytes": 0, "new_assets": 0, "reused_bytes": 0, "unchanged_assets": 0, "to_hash_assets": 0,
               "to_hash_bytes": 0} for d in destinations
    }  # fmt: skip
    summary: dict[str, Any] = {"categories": {}, "excluded_roots": []}
    if selection.any:
        with paths.scratch("preview") as scratch:
            listing = scratch / engine_media.LISTING
            with db.begin_nested():
                summary = engine_media.write_listing(db, listing, selection)
            for batch in _batches(listing):
                for destination in destinations:
                    _dedupe(db, destination.id, batch, per_dest[destination.id])
    warnings: list[dict[str, Any]] = []
    db_bytes = int((database or {}).get("bytes") or 0)
    out_dests = []
    for destination in destinations:
        info = per_dest[destination.id]
        transfer = info["new_bytes"] + db_bytes
        entry: dict[str, Any] = {
            "id": destination.id, "name": destination.name, "kind": destination.kind,
            "encrypted": destination.encryption != "none", **info, "transfer_bytes": transfer,
            "estimated_duration_s": _duration(db, transfer), "estimated_monthly_cost": _monthly_cost(
                db, destination, transfer), "warnings": [],
        }  # fmt: skip
        if destination.kind == "location" and destination.encryption == "none":
            entry["warnings"].append("no_encryption")
        if destination.kind == "builtin" and _same_disk(db):
            entry["warnings"].append("same_disk")
        if (
            destination.quota_bytes is not None
            and destination.stored_bytes + transfer > destination.quota_bytes
        ):
            entry["warnings"].append("quota")
        budget = _budget(db, policy_id, destination.id, transfer)
        if budget:
            entry["warnings"].append("budget")
            entry["budget"] = budget
        out_dests.append(entry)
        warnings.extend({"code": code, "destination_id": destination.id} for code in entry["warnings"])
    if all(d.kind == "builtin" for d in destinations):
        warnings.append({"code": "one_place"})
    if summary.get("excluded_roots"):
        warnings.append({"code": "roots_excluded"})
    return {
        "kind": kind, "planned_kind": plan.kind, "full_reason": plan.reason, "policy_id": policy_id,
        "categories": chosen, "database": database, "configuration": "configuration" in chosen,
        "media": summary.get("categories") or {}, "excluded_roots": summary.get("excluded_roots") or [],
        "assets": sum(int(c.get("assets") or 0) for c in (summary.get("categories") or {}).values()),
        "bytes": sum(int(c.get("bytes") or 0) for c in (summary.get("categories") or {}).values()) + db_bytes,
        "destinations": out_dests, "warnings": warnings, "estimate": True,
    }  # fmt: skip


def _batches(listing: Path) -> Any:
    batch: list[dict[str, Any]] = []
    with open(listing, encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                batch.append(json.loads(line))
                if len(batch) >= _PREVIEW_BATCH:
                    yield batch
                    batch = []
    if batch:
        yield batch


def _dedupe(
    db: Session, destination_id: uuid.UUID, batch: list[dict[str, Any]], into: dict[str, Any]
) -> None:
    """Counts one listing batch against one destination (the engine's batched lookups, without hashing)."""
    ids = {uuid.UUID(a["id"]) for a in batch if a.get("t") != "file" and a.get("id")}
    files = {a["path"] for a in batch if a.get("t") == "file"}
    protected: dict[str, Any] = {}
    if ids or files:
        rows = db.execute(
            select(VaultProtectedAsset.asset_type, VaultProtectedAsset.asset_id, VaultProtectedAsset.path_key,
                   VaultProtectedAsset.plaintext_sha256, VaultProtectedAsset.size)
            .join(VaultObject, VaultObject.id == VaultProtectedAsset.object_id)
            .where(VaultProtectedAsset.destination_id == destination_id, VaultObject.state == "present",
                   or_(VaultProtectedAsset.asset_id.in_(ids), VaultProtectedAsset.path_key.in_(files)))
        )  # fmt: skip
        for row in rows:
            key = f"file:{row.path_key}" if row.asset_type == "file" else f"{row.asset_type}:{row.asset_id}"
            protected[key] = row
    shas = {bytes.fromhex(a["sha"]) for a in batch if a.get("sha")}
    present: set[bytes] = set()
    if shas:
        present = set(db.scalars(select(VaultObject.plaintext_sha256).where(
            VaultObject.destination_id == destination_id, VaultObject.state == "present",
            VaultObject.plaintext_sha256.in_(list(shas)))))  # fmt: skip
    for asset in batch:
        size = int(asset.get("size") or 0)
        known = protected.get(engine_media.item_key(asset))
        sha = bytes.fromhex(asset["sha"]) if asset.get("sha") else None
        if known is not None and int(known.size) == size and (sha is None or sha == known.plaintext_sha256):
            into["unchanged_assets"] += 1
        elif sha is not None and sha in present:
            into["reused_bytes"] += size
        else:
            into["new_bytes"] += size
            into["new_assets"] += 1
            if sha is None:
                into["to_hash_assets"] += 1
                into["to_hash_bytes"] += size


def _duration(db: Session, nbytes: int) -> int | None:
    from sonara.services.storage import background

    try:
        return background.duration_s(db, "backups", nbytes)
    except Exception:
        logger.debug("the backups bandwidth limit couldn't be read", exc_info=True)
        return None


def _monthly_cost(db: Session, destination: VaultDestination, transfer: int) -> dict[str, Any] | None:
    """Storage per month after this run, plus this run's ingress, at the location's prices (an estimate)."""
    if destination.kind != "location" or destination.storage_location_id is None:
        return None
    from sonara.models import StorageLocation
    from sonara.services.storage import costs, pricing

    location = db.get(StorageLocation, destination.storage_location_id)
    if location is None:
        return None
    try:
        prices = costs.effective_pricing(db, location)
    except Exception:
        logger.debug("a location's prices couldn't be read", exc_info=True)
        return None
    if not pricing.priced(prices):
        return None
    unit = pricing.unit_bytes(prices)
    stored = destination.stored_bytes + transfer
    amount = stored / unit * pricing.unit_price(prices, "storage") + transfer / unit * pricing.unit_price(
        prices, "ingress")  # fmt: skip
    return {"amount": round(amount, 4), "currency": prices.get("currency") or "USD", "estimate": True,
            "notice": costs.BUDGET_NOTICE}  # fmt: skip


def _same_disk(db: Session) -> bool:
    """Whether this server's backup folder shares a disk with a local library folder (losing the disk loses both)."""
    from sonara.services.storage.media import is_remote_root
    from sonara.services.vault import paths

    try:
        device = os.stat(paths.repo_dir()).st_dev
    except OSError:
        return False
    for root in db.scalars(select(LibraryRoot).where(LibraryRoot.enabled.is_(True))):
        if is_remote_root(root):
            continue
        try:
            if os.stat(root.path).st_dev == device:
                return True
        except OSError:
            continue
    return False


def _budget(db: Session, policy_id: uuid.UUID | None, destination_id: uuid.UUID, size: int) -> str | None:
    from sonara.services.vault import budgets

    try:
        return budgets.check_object(db, policy_id=policy_id, destination_id=destination_id, size=size,
                                    direction="upload")  # fmt: skip
    except NotImplementedError:
        return None
