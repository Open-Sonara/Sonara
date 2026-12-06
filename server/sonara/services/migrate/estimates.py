"""Storage and cost estimates for previews (builder MA; spec §54.12): local and cloud storage growth, transfer volume,
request counts and estimated cloud cost with ``COST_NOTICE`` (``storage/costs.py``), quotas and allowances, proposed
destructive operations (move deletions). Also MA's approval check (space and quotas at approval time).

How the numbers come about (nothing is written, nothing at the source changes):

* Per library the plan selects (:func:`libraries`): a folder source's files, bytes and sizes from one walk of the
  folder (directory entries only, bounded; partial counts say so), an S3 location's from a bounded listing, any
  other source's from the library its folders map to (path mappings) as Sonara catalogued it. Files a library
  already catalogued are counted as matched.
* Adopting (zero-copy, read-only) adds no storage at all: the files stay where they are. Copy, move and cloud copy
  add the library's bytes to the destination (``local_bytes`` for a folder location, ``cloud_bytes`` for a cloud
  one), and transfer them once (``transfer_bytes``).
* Requests and cost come from Sonara Storage's own estimate (``storage.jobs.migration.estimate_cost``: uploads with
  their multipart parts, two checks per file, the monthly storage, downloads from priced sources), so a migration's
  preview and the storage job it starts agree. Unpriced locations get request counts only, and say so. Every cost is
  an estimate (``COST_NOTICE``).
* ``quotas`` lists each destination's room (quota left, free space) against what the plan needs, and whether
  background work there is restricted right now (budgets, allowances).
* Move mode proposes one destructive operation per library (deleting originals after verification), which approval
  requires ``migration.manage`` and ``confirm_destructive`` for.

:func:`check_space` runs again at approval (``engine.approval_check``) on the preview's destinations: deleted,
turned off or read-only since, no room any more, and whether the person approving may use Sonara Storage
(``storage.manage``) when the plan copies files.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, PathNotAllowed
from sonara.models import AudioFile, LibraryRoot, MigrationJob, StorageLocation, StorageProvider, User
from sonara.services.migrate import adoption
from sonara.services.migrate.adapters import filesystem
from sonara.services.migrate.base import NotSupported, SourceUnreachable
from sonara.services.migrate.engine import PreviewContext, approval_check
from sonara.services.migrate.records import LibraryRecord

MAX_SIZES = 500_000  # sizes kept per library for request counts (beyond: an average)


@dataclass(slots=True)
class StorageEstimate:
    local_bytes: int | None = None
    cloud_bytes: int | None = None
    transfer_bytes: int | None = None
    requests: int | None = None
    cost: dict[str, Any] | None = None  # storage/costs.py estimate shape, with its notice
    cost_notice: str | None = None
    quotas: list[dict[str, Any]] = field(default_factory=list)
    destructive: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class LibraryEstimate:
    """One selected library of the source: what's in it, what Sonara has of it already, what the plan does with it."""

    key: str
    name: str
    kind: str | None
    mode: str
    location_id: uuid.UUID | None = None
    files: int | None = None
    bytes: int | None = None
    sizes: list[int] = field(default_factory=list)
    complete: bool = True
    catalogued: int = 0
    catalogued_bytes: int = 0
    reuses: str | None = None  # the name of the existing library it would reuse
    source_location_id: uuid.UUID | None = None  # where the files are now (S3 sources; reused libraries)
    unresolved: int = 0  # folders of the source no path mapping covers
    problem: str | None = None

    def view(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("sizes")
        return data


def as_library(item: Any) -> LibraryRecord | None:
    if isinstance(item, LibraryRecord):
        return item
    if isinstance(item, dict) and item.get("source_id") is not None:
        return LibraryRecord(source_id=str(item["source_id"]), name=str(item.get("name") or item["source_id"]),
                             kind=item.get("kind"), paths=[str(p) for p in item.get("paths") or []],
                             item_count=item.get("item_count"))  # fmt: skip
    return None


def catalogued(db: Session, root_id: uuid.UUID, sub_path: str | None) -> tuple[int, int]:
    """Present files of a library (or of one folder of it) and their bytes."""
    query = select(func.count(), func.coalesce(func.sum(AudioFile.size_bytes), 0)).where(
        AudioFile.library_root_id == root_id, AudioFile.status == "present")  # fmt: skip
    if sub_path:
        query = query.where(AudioFile.relative_path.startswith(f"{sub_path}/", autoescape=True))
    files, size = db.execute(query).one()
    return int(files or 0), int(size or 0)


def _catalogued_sizes(db: Session, root_id: uuid.UUID, sub_path: str | None) -> list[int]:
    query = select(AudioFile.size_bytes).where(
        AudioFile.library_root_id == root_id, AudioFile.status == "present"
    )
    if sub_path:
        query = query.where(AudioFile.relative_path.startswith(f"{sub_path}/", autoescape=True))
    return [int(s or 0) for s in db.scalars(query.limit(MAX_SIZES))]


def _covering(db: Session, folder: str) -> tuple[LibraryRoot, str | None] | None:
    from sonara.services import library_roots

    try:
        resolved = adoption.folder_of(folder)
    except PathNotAllowed:
        return None
    return library_roots.covering_root(db, Path(resolved))


def libraries(pctx: PreviewContext) -> list[LibraryEstimate]:
    """The libraries the plan selects, with their facts (see the module docstring). Reads the source, writes nothing."""
    db = pctx.db
    settings = adoption.media_settings(pctx.options)
    try:
        found = [r for r in (as_library(i) for i in pctx.adapter.discover_libraries(pctx.adapter_ctx)) if r]
    except NotSupported:
        found = []
    out: list[LibraryEstimate] = []
    mapper = None
    for record in found:
        choice = settings.choice_for(record.source_id, record.kind)
        if choice is None:
            continue
        item = LibraryEstimate(key=record.source_id, name=record.name, kind=record.kind, mode=choice.mode,
                               location_id=choice.location_id)  # fmt: skip
        item.problem = adoption.choice_problem(db, pctx.source, settings, choice)
        if choice.mode in adoption.NO_FILE_MODES:
            out.append(item)
            continue
        if pctx.source.adapter in ("filesystem", "s3"):
            facts = filesystem.library_facts(pctx.adapter, pctx.adapter_ctx, record)
            if facts is not None:
                item.files, item.bytes, sizes, item.complete = facts
                item.sizes = sizes[:MAX_SIZES]
            if pctx.source.adapter == "filesystem" and record.paths:
                covering = _covering(db, record.paths[0])
                if covering is not None:
                    root, sub = covering
                    item.reuses, item.source_location_id = root.name, root.storage_location_id
                    item.catalogued, item.catalogued_bytes = catalogued(db, root.id, sub)
            elif pctx.source.adapter == "s3" and pctx.source.storage_location_id is not None:
                item.source_location_id = pctx.source.storage_location_id
                location = db.get(StorageLocation, pctx.source.storage_location_id)
                root = None
                if location is not None:
                    from sonara.services.storage import locations as storage_locations

                    root = storage_locations.library_root_of(db, location)
                if root is not None:
                    sub = None if record.source_id in (".", "") else record.source_id
                    item.reuses = root.name
                    item.catalogued, item.catalogued_bytes = catalogued(db, root.id, sub)
        else:
            if mapper is None:
                from sonara.services.migrate import paths

                mapper = paths.mapper(db, pctx.source)
            files = size = 0
            sizes_all: list[int] = []
            names: list[str] = []
            for raw in record.paths:
                placed = mapper.resolve_folder(raw)
                if placed is None:
                    item.unresolved += 1
                    continue
                root_id, sub = placed
                root = db.get(LibraryRoot, root_id)
                if root is None:
                    item.unresolved += 1
                    continue
                n, b = catalogued(db, root_id, sub)
                files, size = files + n, size + b
                names.append(root.name)
                item.source_location_id = root.storage_location_id
                if choice.mode in adoption.TRANSFER_MODES:
                    sizes_all.extend(_catalogued_sizes(db, root_id, sub))
            item.files, item.bytes, item.sizes = files, size, sizes_all[:MAX_SIZES]
            item.catalogued, item.catalogued_bytes = files, size
            item.reuses = ", ".join(dict.fromkeys(names)) or None
            item.complete = item.unresolved == 0
            if item.unresolved and not names:
                item.problem = item.problem or ("No path mapping covers this library's folders yet: map them to "
                                                "Sonara's libraries first.")  # fmt: skip
        out.append(item)
    return out


def _sizes_for(item: LibraryEstimate) -> list[int]:
    files, total = int(item.files or 0), int(item.bytes or 0)
    if item.sizes and (len(item.sizes) == files or not files):
        return list(item.sizes)
    if not files:
        return []
    average = total // files
    return [average] * min(files, MAX_SIZES)


def _combine(costs: list[dict[str, Any]]) -> dict[str, Any] | None:
    from sonara.services.storage.jobs.migration import COST_NOTICE

    if not costs:
        return None
    if len(costs) == 1:
        return {**costs[0], "by_destination": costs}
    currencies = {c.get("currency") for c in costs}
    combined: dict[str, Any] = {"currency": currencies.pop() if len(currencies) == 1 else None, "estimated": True,
                                "notice": COST_NOTICE, "by_destination": costs,
                                "notes": [n for c in costs for n in c.get("notes") or []]}  # fmt: skip
    if combined["currency"] is None:
        combined["notes"].append("The destinations are priced in different currencies, so no total is given.")
        return combined
    for key in ("upload", "download", "requests", "one_time", "storage_per_month"):
        combined[key] = round(sum(float(c.get(key) or 0) for c in costs), 6)
    for key in ("requests_class_a", "requests_class_b"):
        combined[key] = sum(int(c.get(key) or 0) for c in costs)
    return combined


def storage_estimate(db: Session, items: list[LibraryEstimate]) -> tuple[StorageEstimate, list[str]]:
    """The storage side of the selected libraries, and plain warnings (unpriced destinations, restrictions)."""
    from sonara.services.storage import costs as storage_costs
    from sonara.services.storage import routing
    from sonara.services.storage.jobs.common import size_text
    from sonara.services.storage.jobs.migration import COST_NOTICE, _upload_requests, estimate_cost

    result = StorageEstimate(local_bytes=0, cloud_bytes=0, transfer_bytes=0, requests=0)
    warnings: list[str] = []
    destinations: dict[uuid.UUID, dict[str, Any]] = {}
    for item in items:
        if item.mode == "move" and not item.problem:
            result.destructive.append({
                "op": "delete_source_files", "library": item.name, "count": item.files, "bytes": item.bytes,
                "text": f"Delete the originals in “{item.name}” once each copy is verified "
                        f"({(item.files or 0):,} files, {size_text(item.bytes)})."})  # fmt: skip
        if item.problem or item.mode not in adoption.TRANSFER_MODES or item.location_id is None:
            continue
        entry = destinations.setdefault(
            item.location_id, {"sizes": [], "files": 0, "bytes": 0, "by_source": {}}
        )
        entry["sizes"].extend(_sizes_for(item))
        entry["files"] += int(item.files or 0)
        entry["bytes"] += int(item.bytes or 0)
        counts = entry["by_source"].setdefault(item.source_location_id, {"items": 0, "bytes": 0})
        counts["items"] += int(item.files or 0)
        counts["bytes"] += int(item.bytes or 0)
    if not destinations:
        return result, warnings
    locations = {loc.id: loc for loc in db.scalars(select(StorageLocation))}
    priced: list[dict[str, Any]] = []
    for location_id, entry in destinations.items():
        location = locations.get(location_id)
        if location is None:
            continue
        provider = db.get(StorageProvider, location.provider_id)
        kind = provider.kind if provider is not None else None
        needed = int(entry["bytes"])
        result.transfer_bytes = int(result.transfer_bytes or 0) + needed
        if kind == "local":
            result.local_bytes = int(result.local_bytes or 0) + needed
        else:
            result.cloud_bytes = int(result.cloud_bytes or 0) + needed
        cost = estimate_cost(db, location, entry["sizes"], entry["by_source"], locations)
        if cost is not None:
            result.requests = (
                int(result.requests or 0) + int(cost["requests_class_a"]) + int(cost["requests_class_b"])
            )
            priced.append({"location_id": str(location.id), "name": location.name, **cost})
        else:
            sizes = entry["sizes"]
            result.requests = int(result.requests or 0) + sum(_upload_requests(location, kind, s) for s in sizes) \
                + 2 * len(sizes)  # fmt: skip
            if kind != "local":
                warnings.append(f"No prices are entered for “{location.name}”, so the cost isn't estimated (add them "
                                "in Settings > Storage).")  # fmt: skip
        free = routing.free_bytes(db, location)
        quota_left = (max(0, int(location.quota_bytes) - int(location.used_bytes or 0))
                      if location.quota_bytes else None)  # fmt: skip
        restricted = storage_costs.background_block_reason(db, location, purpose="migration")
        ok = location.enabled and location.mode == "read_write" and (free is None or needed <= free)
        result.quotas.append({"location_id": str(location.id), "name": location.name, "kind": kind,
                              "quota_bytes": location.quota_bytes, "used_bytes": location.used_bytes,
                              "quota_left": quota_left, "free_bytes": free, "needed": needed,
                              "files": int(entry["files"]), "ok": ok, "restricted": restricted})  # fmt: skip
        if free is not None and needed > free:
            warnings.append(
                f"“{location.name}” has {size_text(free)} free; about {size_text(needed)} are needed."
            )
        if restricted:
            warnings.append(f"Background work on “{location.name}” is restricted right now ({restricted.rstrip('.')}):"
                            " copies wait until it's lifted.")  # fmt: skip
    result.cost = _combine(priced)
    result.cost_notice = COST_NOTICE
    return result, warnings


def estimate_media(pctx: PreviewContext, *, items: list[LibraryEstimate] | None = None) -> StorageEstimate:
    """What the media category would add, transfer and cost (nothing written)."""
    estimate, _warnings = storage_estimate(pctx.db, items if items is not None else libraries(pctx))
    return estimate


def _preview_storage(job: MigrationJob) -> dict[str, Any]:
    categories = (job.preview or {}).get("categories") or {}
    media = categories.get("media") or {}
    return dict((media.get("details") or {}).get("storage") or {})


@approval_check
def check_space(db: Session, job: MigrationJob, user: User) -> list[str]:
    """Approval check (``engine.approval_check``): problems with space, quotas or allowances right now."""
    from sonara.services.storage import routing
    from sonara.services.storage.jobs.common import size_text

    storage = _preview_storage(job)
    quotas = [q for q in storage.get("quotas") or [] if isinstance(q, dict)]
    problems: list[str] = []
    if quotas and not user.has_permission("storage.manage"):
        problems.append("Copying files into Sonara Storage needs the storage.manage permission.")
    for row in quotas:
        location = db.get(StorageLocation, adoption._uuid(row.get("location_id")))
        name = str(row.get("name") or "the destination")
        if location is None:
            problems.append(f"The destination “{name}” was deleted.")
            continue
        if not location.enabled:
            problems.append(f"The destination “{location.name}” is turned off.")
            continue
        if location.mode != "read_write":
            problems.append(f"The destination “{location.name}” is read-only.")
            continue
        needed = int(row.get("needed") or 0)
        free = routing.free_bytes(db, location)
        if free is not None and needed > free:
            problems.append(
                f"“{location.name}” has {size_text(free)} free; about {size_text(needed)} are needed."
            )
    return problems


def survey_facts(db: Session, source: Any) -> dict[str, Any] | None:
    """A folder source's counts for the API (files, bytes, formats, complete); None for other sources."""
    if source.adapter != "filesystem":
        return None
    try:
        folder = filesystem.source_folder(db, source)
    except (PathNotAllowed, SourceUnreachable, Conflict):
        return None
    found = filesystem.survey(folder, db=db)
    return {"files": found.files, "bytes": found.bytes, "formats": dict(found.formats),
            "unsupported": dict(found.unsupported), "complete": found.complete}  # fmt: skip


__all__ = [
    "LibraryEstimate",
    "StorageEstimate",
    "as_library",
    "catalogued",
    "check_space",
    "estimate_media",
    "libraries",
    "storage_estimate",
    "survey_facts",
]
