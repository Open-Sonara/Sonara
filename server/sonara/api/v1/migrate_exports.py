"""Sonara Migration (Phase 38): exports of your own data (and, for administrators, server data) and Sonara migration
bundles (builder MP; §54.43-54.44). Exports run as async jobs with expiring downloads; they never contain credentials
or restricted third-party content. ``GET /me/export`` stays the synchronous personal JSON.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Response, status
from fastapi.responses import FileResponse

from sonara.api.deps import DB
from sonara.api.migrate_common import Limit, Migrator, migration_router, obj, out
from sonara.core.errors import Forbidden
from sonara.schemas.migrate import MigrationBundleIn, MigrationExportIn
from sonara.services.migrate import bundles, exports, views

router = migration_router()


@router.get("/exports")
def migration_exports(db: DB, user: Migrator, everyone: bool = False, limit: Limit = 50) -> dict[str, Any]:
    if everyone and not user.has_permission("migration.manage"):
        raise Forbidden("Only administrators see everyone's exports.")
    return {
        "items": [out(exports.out(e)) for e in exports.list_exports(db, user, everyone=everyone, limit=limit)]
    }


@router.post("/exports", status_code=status.HTTP_202_ACCEPTED)
def migration_export_create(body: MigrationExportIn, db: DB, user: Migrator) -> dict[str, Any]:
    """Queue an export (``server`` scope needs ``migration.manage``)."""
    export = exports.create_export(db, user, scope=body.scope, format=body.format, categories=body.categories,
                                   options=body.options)  # fmt: skip
    return obj(exports.out(export))


@router.get("/exports/{export_id}")
def migration_export(export_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    return obj(exports.out(exports.get_for(db, user, export_id)))


@router.get("/exports/{export_id}/download", response_class=FileResponse)
def migration_export_download(export_id: uuid.UUID, db: DB, user: Migrator) -> FileResponse:
    export = exports.get_for(db, user, export_id)
    path = exports.download_path(db, user, export)
    return FileResponse(path, filename=export.filename or path.name)


@router.delete("/exports/{export_id}", status_code=status.HTTP_204_NO_CONTENT)
def migration_export_delete(export_id: uuid.UUID, db: DB, user: Migrator) -> Response:
    exports.delete(db, user, exports.get_for(db, user, export_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/bundles", status_code=status.HTTP_202_ACCEPTED)
def migration_bundle_create(body: MigrationBundleIn, db: DB, user: Migrator) -> dict[str, Any]:
    """Queue a Sonara migration bundle (an ``export_bundle`` job; the download appears in exports when ready). Import
    a bundle by connecting a ``sonara_bundle`` source with the uploaded file."""
    job = bundles.request_export(db, user, categories=body.categories, scope=body.scope, options=body.options)
    return obj(views.job_view(db, job).to_json())
