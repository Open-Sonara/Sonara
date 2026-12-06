"""Sonara Migration (Phase 38): media adoption routes (builder MA). Path mapping suggestions from the folders a source
reports, a job's media side (libraries adopted, scans, Sonara Storage copies, files linked) and approving the
replication a migration held back. Everything needs ``migration.use``; suggestions and replication are for
administrators (``migration.manage``; replication also ``storage.manage``). Path validation itself lives in the
foundation's router (``POST /migration/sources/{id}/path-mappings/validate``).
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, is_dataclass
from typing import Annotated, Any

from fastapi import Depends

from sonara.api.deps import DB, require
from sonara.api.migrate_common import MigrationAdmin, Migrator, migration_router, obj
from sonara.models import User
from sonara.services.migrate import engine, estimates, paths, sources
from sonara.services.migrate import media as migrate_media

router = migration_router()

StorageMigrationAdmin = Annotated[
    User, Depends(require("migration.use", "migration.manage", "storage.manage"))
]


def _folders(items: list[Any]) -> list[str]:
    found: list[str] = []
    for item in items:
        data = asdict(item) if is_dataclass(item) and not isinstance(item, type) else dict(item)
        found.extend(str(p) for p in data.get("paths") or [] if p)
    return list(dict.fromkeys(found))


@router.get("/sources/{source_id}/path-mappings/suggestions")
def migration_path_mapping_suggestions(source_id: uuid.UUID, db: DB, user: MigrationAdmin) -> dict[str, Any]:
    """Mapping suggestions for the folders the source reports (its libraries' paths): the library whose folder is the
    same path, ends with the same folder names, or holds a folder of that name; else the prefix and style alone.
    Folders a mapping covers already are left out. Reads the source; writes nothing."""
    source = sources.get_for(db, user, source_id)
    discovered = _folders(sources.libraries(db, user, source))
    return obj({"items": paths.suggest(db, source, discovered), "folders": len(discovered),
                "survey": estimates.survey_facts(db, source)})  # fmt: skip


@router.get("/jobs/{job_id}/media")
def migration_job_media(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """The media side of a job: the libraries it adopted (mode, library, read-only, whether it created it), their
    scans, the Sonara Storage jobs copying files, the files it linked and whether replication waits for approval."""
    return obj(migrate_media.summary(db, engine.get_job(db, user, job_id)))


@router.post("/jobs/{job_id}/media/replicate")
def migration_job_replicate(job_id: uuid.UUID, db: DB, user: StorageMigrationAdmin) -> dict[str, Any]:
    """Approve what the migration held back for its files: ``on_import`` replication rules and stored streaming
    variants (when ``variants_on_import`` is on). Only once the job finished; recorded on the job."""
    return obj(migrate_media.replicate_adopted(db, engine.get_job(db, user, job_id), user))
