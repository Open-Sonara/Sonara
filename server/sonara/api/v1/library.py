from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from sonara.api.deps import DB, ClientIP, require
from sonara.models import User
from sonara.schemas.common import Items
from sonara.schemas.system import BrowseOut, LibraryRootCreateIn, LibraryRootOut, LibraryRootUpdateIn
from sonara.services import library_roots

router = APIRouter(prefix="/library", tags=["library"])
Viewer = Annotated[User, Depends(require("library.view"))]
Manager = Annotated[User, Depends(require("library.manage"))]


@router.get("/roots", response_model=Items[LibraryRootOut])
def list_roots(db: DB, _: Viewer) -> Items[LibraryRootOut]:
    return Items(items=[LibraryRootOut.from_root(r) for r in library_roots.list_roots(db)])


@router.post("/roots", response_model=LibraryRootOut, status_code=status.HTTP_201_CREATED)
def create_root(body: LibraryRootCreateIn, db: DB, user: Manager, ip: ClientIP) -> LibraryRootOut:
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
