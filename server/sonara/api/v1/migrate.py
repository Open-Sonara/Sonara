"""Sonara Migration (Phase 38): the Migration center's overview, the source types (providers), uploaded export files
and connected sources. Plans, jobs, reviews, sync and cutover are in ``migrate_jobs.py``; exports, bundles and reports
in ``migrate_exports.py``. Every route needs ``migration.use`` (``api/migrate_common``), refuses demo guests and is
out of reach of API keys. Connecting a source type this server can't use (a platform Sonara can't read, or a module
source type whose module is off or no longer offers it; ``GET /migration/providers`` says which) answers 501
``not_supported``.

Nothing here contacts a source except ``test``, ``capabilities?refresh=true``, ``libraries`` and ``users``, all
read-only; connecting a source imports nothing.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import File, Query, Response, UploadFile, status
from sqlalchemy import select

from sonara.api.deps import DB
from sonara.api.migrate_common import Limit, MigrationAdmin, Migrator, migration_router, obj, out
from sonara.core.errors import Forbidden
from sonara.models import MigrationCheckpoint
from sonara.schemas.migrate import (
    MigrationCredentialIn,
    MigrationPathMappingsIn,
    MigrationSourceIn,
    MigrationSourcePatch,
)
from sonara.services.migrate import overview, paths, sources, uploads, users
from sonara.services.migrate.adapters import registry

router = migration_router()


def _credential(body: MigrationCredentialIn | None) -> sources.CredentialInput | None:
    if body is None:
        return None
    return sources.CredentialInput(kind=body.kind, secret=body.secret, extra=body.extra, ca_pem=body.ca_pem,
                                   remove_after=body.remove_after, expires_at=body.expires_at)  # fmt: skip


# --- overview and source types ------------------------------------------------------------------------------------


@router.get("/overview")
def migration_overview(db: DB, user: Migrator, everyone: bool = False) -> dict[str, Any]:
    """The Migration center's dashboard (MX): active jobs, recent results, open reviews, connected sources."""
    if everyone and not user.has_permission("migration.manage"):
        raise Forbidden("Only administrators see everyone's migrations.")
    return obj(overview.dashboard(db, user, everyone=everyone))


@router.get("/providers")
def migration_providers(db: DB, user: Migrator) -> dict[str, Any]:
    """Every source type: built in, from modules, and the platforms Sonara can't read (with the reason and an
    alternative); ``available`` false comes with the reason. ``allowed``: whether you may connect it."""
    return {"items": out(registry.listing(db, user))}


@router.get("/module-adapters")
def migration_module_adapters(db: DB, user: Migrator) -> dict[str, Any]:
    """Source types that enabled modules offer (``module:<module id>:<key>``)."""
    return {"items": out([item for item in registry.listing(db, user) if item.module_id])}


# --- uploads ------------------------------------------------------------------------------------------------------


@router.post("/uploads", status_code=status.HTTP_201_CREATED)
def migration_upload(
    db: DB, user: Migrator, file: Annotated[UploadFile, File(description="An export file or archive")]
) -> dict[str, Any]:
    """Upload an export file (streamed to disk, capped at ``migration.max_upload_mb``, hashed and sniffed). The name is
    kept for display only. Expires after ``migration.upload_retention_hours`` unless a job uses it."""
    upload = uploads.receive(db, user, file.filename, file.file)
    return uploads.out(upload)


@router.get("/uploads")
def migration_uploads(db: DB, user: Migrator, limit: Limit = 50) -> dict[str, Any]:
    return {"items": [uploads.out(u) for u in uploads.list_for(db, user, limit=limit)]}


@router.get("/uploads/{upload_id}")
def migration_upload_get(upload_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    return uploads.out(uploads.get_for(db, user, upload_id))


@router.delete("/uploads/{upload_id}", status_code=status.HTTP_204_NO_CONTENT)
def migration_upload_delete(upload_id: uuid.UUID, db: DB, user: Migrator) -> Response:
    """Delete an upload's file now (refused while a job in progress reads it)."""
    uploads.delete(db, user, uploads.get_for(db, user, upload_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- sources ------------------------------------------------------------------------------------------------------


@router.get("/sources")
def migration_sources(db: DB, user: Migrator, everyone: bool = False, include_disconnected: bool = True,
                      limit: Limit = 200) -> dict[str, Any]:  # fmt: skip
    """Your sources (``everyone`` for administrators), newest first. Credentials appear only as ``credential.key_hint``."""
    if everyone and not user.has_permission("migration.manage"):
        raise Forbidden("Only administrators see everyone's sources.")
    rows = sources.list_sources(
        db, user, everyone=everyone, include_disconnected=include_disconnected, limit=limit
    )
    return {"items": [sources.out(db, s, user) for s in rows]}


@router.post("/sources", status_code=status.HTTP_201_CREATED)
def migration_source_create(body: MigrationSourceIn, db: DB, user: Migrator) -> dict[str, Any]:
    """Connect a source. Nothing is imported; personal sources need ``migration.use``, server, folder and storage
    sources ``migration.manage``."""
    source = sources.create(db, user, adapter=body.adapter, name=body.name, scope=body.scope, base_url=body.base_url,
                            account_ref=body.account_ref, settings_=body.settings, upload_ids=body.upload_ids,
                            provider_account_id=body.provider_account_id,
                            storage_location_id=body.storage_location_id, library_root_id=body.library_root_id,
                            credential=_credential(body.credential))  # fmt: skip
    return sources.out(db, source, user)


@router.get("/sources/{source_id}")
def migration_source(source_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    return sources.out(db, sources.get_for(db, user, source_id), user)


@router.patch("/sources/{source_id}")
def migration_source_update(
    source_id: uuid.UUID, body: MigrationSourcePatch, db: DB, user: Migrator
) -> dict[str, Any]:
    source = sources.get_for(db, user, source_id)
    fields = body.model_dump(exclude_unset=True)
    source = sources.update(db, user, source, name=fields.get("name"), settings_=fields.get("settings"),
                            base_url=fields.get("base_url"), account_ref=fields.get("account_ref"),
                            upload_ids=fields.get("upload_ids"), storage_location_id=fields.get("storage_location_id"),
                            library_root_id=fields.get("library_root_id"),
                            credential=_credential(body.credential) if "credential" in fields else None)  # fmt: skip
    return sources.out(db, source, user)


@router.delete("/sources/{source_id}")
def migration_source_disconnect(source_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Disconnect: the credential is deleted and the source kept (``disconnected``) with its history and mappings.
    Never contacts the source. Refused while a job of the source is in progress."""
    source = sources.disconnect(db, user, sources.get_for(db, user, source_id))
    return sources.out(db, source, user)


@router.post("/sources/{source_id}/test")
def migration_source_test(source_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Check the connection (read-only): ``{ok, detail, version, installation_id, account_ref}``."""
    result = sources.test(db, user, sources.get_for(db, user, source_id))
    return obj(result)


@router.get("/sources/{source_id}/capabilities")
def migration_source_capabilities(
    source_id: uuid.UUID, db: DB, user: Migrator, refresh: bool = False
) -> dict[str, Any]:
    """The capability report (§54.7): per category and area, one of full, partial, unsupported, needs_permission,
    needs_export, needs_setup, unknown, with a reason. Stored; ``refresh`` probes the source again."""
    report = sources.capabilities(db, user, sources.get_for(db, user, source_id), refresh=refresh)
    return report.to_json()


@router.get("/sources/{source_id}/libraries")
def migration_source_libraries(source_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """The source's libraries (sections, folders) for the wizard's library step."""
    return {"items": sources.libraries(db, user, sources.get_for(db, user, source_id))}


@router.get("/sources/{source_id}/users")
def migration_source_users(source_id: uuid.UUID, db: DB, user: MigrationAdmin) -> dict[str, Any]:
    """The source's accounts (administrators; for user mapping). Never matched to Sonara accounts automatically."""
    return {"items": out(users.discover(db, user, sources.get_for(db, user, source_id)))}


@router.get("/sources/{source_id}/path-mappings")
def migration_source_path_mappings(source_id: uuid.UUID, db: DB, user: MigrationAdmin) -> dict[str, Any]:
    source = sources.get_for(db, user, source_id)
    return {"items": [_path_mapping(m) for m in sources.path_mappings(db, source)]}


@router.put("/sources/{source_id}/path-mappings")
def migration_source_set_path_mappings(source_id: uuid.UUID, body: MigrationPathMappingsIn, db: DB,
                                       user: MigrationAdmin) -> dict[str, Any]:  # fmt: skip
    """Replace the source's path mappings (the longest matching prefix wins, then the earliest; destinations
    validated inside the root)."""
    source = sources.get_for(db, user, source_id)
    rows = sources.set_path_mappings(db, user, source, [item.model_dump() for item in body.items])
    return {"items": [_path_mapping(m) for m in rows]}


@router.post("/sources/{source_id}/path-mappings/validate")
def migration_source_validate_paths(source_id: uuid.UUID, db: DB, user: MigrationAdmin,
                                    sample: Annotated[int, Query(ge=1, le=5000)] = 500) -> dict[str, Any]:  # fmt: skip
    """Check a sample of the source's paths against the mappings (MA): how many resolve, are missing or ambiguous."""
    return obj(paths.validate(db, sources.get_for(db, user, source_id), sample=sample))


@router.get("/sources/{source_id}/checkpoints")
def migration_source_checkpoints(source_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Where incremental runs resume, per category and source user (no cursor contents)."""
    source = sources.get_for(db, user, source_id)
    rows = db.scalars(select(MigrationCheckpoint).where(MigrationCheckpoint.source_id == source.id)
                      .order_by(MigrationCheckpoint.category, MigrationCheckpoint.source_user_id))  # fmt: skip
    return {"items": [{"category": r.category, "source_user_id": r.source_user_id, "high_water_at": r.high_water_at,
                       "job_id": r.job_id, "updated_at": r.updated_at} for r in rows]}  # fmt: skip


def _path_mapping(row: Any) -> dict[str, Any]:
    return obj({"id": row.id, "position": row.position, "source_prefix": row.source_prefix, "style": row.style,
                "case_insensitive": row.case_insensitive, "unicode_form": row.unicode_form,
                "library_root_id": row.library_root_id, "dest_prefix": row.dest_prefix})  # fmt: skip
