"""Sonara Migration (Phase 38): portability helpers (builder MP; §54.44-54.45). This installation's identity for
administrators moving data between servers, and what an uploaded Sonara migration bundle holds (validated, checksums
verified) before anyone connects it as a source.
"""

from __future__ import annotations

import uuid
from typing import Any

from sonara.api.deps import DB
from sonara.api.migrate_common import MigrationAdmin, Migrator, migration_router, obj
from sonara.services.migrate import bundles, instance, uploads

router = migration_router()


@router.get("/instance")
def migration_instance(db: DB, user: MigrationAdmin) -> dict[str, Any]:
    """This installation's id (named in the bundles it exports), its Sonara version and the bundle format."""
    return obj(instance.describe(db))


@router.get("/uploads/{upload_id}/bundle")
def migration_upload_bundle(upload_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """What an uploaded bundle holds: its scope, origin, categories and counts (422 ``unreadable_file`` when it isn't
    a valid bundle: damaged, changed, a newer format version, unsafe paths or over the caps)."""
    upload = uploads.get_for(db, user, upload_id)
    manifest = bundles.read_manifest(uploads.path_of(upload), verify=True)
    return obj({"format_version": manifest.format_version, "sonara_version": manifest.sonara_version,
                "scope": manifest.scope, "exported_at": manifest.exported_at,
                "categories": manifest.categories, "counts": manifest.counts, "accounts": len(manifest.users()),
                "media_files": len(manifest.media), "from_this_server": instance.is_local(db, manifest.instance_id),
                "encrypted": False})  # fmt: skip
