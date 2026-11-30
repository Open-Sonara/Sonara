from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import select

from sonara.api.deps import DB, ClientIP, require
from sonara.core.errors import NotFound
from sonara.models import LibraryScan, User
from sonara.schemas.common import Items
from sonara.schemas.library import LibraryStatsOut, ScanOut, ScanRequest
from sonara.schemas.system import BrowseOut, LibraryRootCreateIn, LibraryRootOut, LibraryRootUpdateIn
from sonara.services import audit, library_roots
from sonara.services.library import browse as catalog_browse
from sonara.services.library import scanner

router = APIRouter(prefix="/library", tags=["library"])
Viewer = Annotated[User, Depends(require("library.view"))]
Manager = Annotated[User, Depends(require("library.manage"))]
Scanner = Annotated[User, Depends(require("library.scan"))]


@router.get("/roots", response_model=Items[LibraryRootOut])
def list_roots(db: DB, _: Viewer) -> Items[LibraryRootOut]:
    return Items(items=[LibraryRootOut.from_root(r) for r in library_roots.list_roots(db)])


@router.post("/roots", response_model=LibraryRootOut, status_code=status.HTTP_201_CREATED)
def create_root(body: LibraryRootCreateIn, db: DB, user: Manager, ip: ClientIP) -> LibraryRootOut:
    if body.storage_location_id is not None:  # Phase 31: a library on a remote storage location
        root = library_roots.create_remote_root(
            db,
            actor=user,
            name=body.name,
            location_id=body.storage_location_id,
            read_only=body.read_only,
            managed=body.managed,
            enabled=body.enabled,
            excluded_patterns=body.excluded_patterns,
            ip_address=ip,
        )
    else:
        assert body.path is not None
        root = library_roots.create_root(
            db,
            actor=user,
            name=body.name,
            path=body.path,
            read_only=body.read_only,
            managed=body.managed,
            enabled=body.enabled,
            excluded_patterns=body.excluded_patterns,
            create=body.create,
            ip_address=ip,
        )
    if root.enabled:
        scanner.request_scan(db, root_id=root.id, kind="incremental", trigger="root_added", requested_by=user)
    db.refresh(root)
    return LibraryRootOut.from_root(root)


@router.patch("/roots/{root_id}", response_model=LibraryRootOut)
def update_root(
    root_id: uuid.UUID, body: LibraryRootUpdateIn, db: DB, user: Manager, ip: ClientIP
) -> LibraryRootOut:
    root = library_roots.update_root(
        db,
        library_roots.get_root(db, root_id),
        actor=user,
        name=body.name,
        read_only=body.read_only,
        managed=body.managed,
        enabled=body.enabled,
        excluded_patterns=body.excluded_patterns,
        ip_address=ip,
    )
    db.refresh(root)
    return LibraryRootOut.from_root(root)


@router.delete("/roots/{root_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_root(root_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> Response:
    library_roots.delete_root(db, library_roots.get_root(db, root_id), actor=user, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/browse", response_model=BrowseOut)
def browse(_: Manager, path: Annotated[str | None, Query(max_length=4096)] = None) -> BrowseOut:
    return BrowseOut.from_result(library_roots.browse(path))


@router.get("/stats", response_model=LibraryStatsOut)
def stats(db: DB, _: Viewer) -> LibraryStatsOut:
    return LibraryStatsOut.from_stats(catalog_browse.library_stats(db))


@router.post("/scan", response_model=ScanOut, status_code=status.HTTP_202_ACCEPTED)
def start_scan(body: ScanRequest, db: DB, user: Scanner, ip: ClientIP) -> ScanOut:
    if body.root_id is not None:
        library_roots.get_root(db, body.root_id)
    scan, created = scanner.request_scan(
        db, root_id=body.root_id, kind=body.kind, trigger="manual", requested_by=user
    )
    if created:
        audit.record(
            db,
            "library.scan",
            actor=user,
            target_type="library_scan",
            target_id=scan.id,
            ip_address=ip,
            details={"kind": body.kind, "root_id": str(body.root_id) if body.root_id else None},
        )
    db.flush()
    db.refresh(scan)
    return ScanOut.from_scan(scan)


@router.get("/scans", response_model=Items[ScanOut])
def list_scans(db: DB, _: Scanner, limit: Annotated[int, Query(ge=1, le=100)] = 20) -> Items[ScanOut]:
    rows = db.scalars(select(LibraryScan).order_by(LibraryScan.created_at.desc()).limit(limit))
    return Items(items=[ScanOut.from_scan(s) for s in rows])


@router.get("/scans/{scan_id}", response_model=ScanOut)
def get_scan(scan_id: uuid.UUID, db: DB, _: Scanner) -> ScanOut:
    scan = db.get(LibraryScan, scan_id)
    if scan is None:
        raise NotFound("Scan not found.")
    return ScanOut.from_scan(scan)


@router.post("/scans/{scan_id}/cancel", response_model=ScanOut)
def cancel_scan(scan_id: uuid.UUID, db: DB, _: Scanner) -> ScanOut:
    scan = db.get(LibraryScan, scan_id)
    if scan is None:
        raise NotFound("Scan not found.")
    scanner.cancel_scan(db, scan)
    return ScanOut.from_scan(scan)
