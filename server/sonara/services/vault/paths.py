"""Where Sonara Vault keeps files on this machine, all under ``<SONARA_BACKUP_DIR>/vault/`` (never the system temp
directory, which may be small or in memory):

* ``repo/`` — the built-in local destination's repository;
* ``work/`` — temporary files of jobs (spools, encrypted partials, extracted archives), ``work/<job id>/`` per job;
* ``cache/<destination id>/`` — downloaded manifests and catalogs;
* ``drills/<id>/`` — restore-test media; ``staging/<id>/`` — selective-restore staging.

Every id-derived path goes through ``sonara.core.paths.safe_join``.
"""

from __future__ import annotations

import contextlib
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path

from sonara.core.config import get_settings
from sonara.core.paths import safe_join

AREAS = ("repo", "work", "cache", "drills", "staging")


def root() -> Path:
    """``<SONARA_BACKUP_DIR>/vault`` (created on demand)."""
    path = get_settings().resolved_backup_dir / "vault"
    path.mkdir(parents=True, exist_ok=True)
    return path


def area(name: str) -> Path:
    if name not in AREAS:
        raise ValueError(f"unknown vault area {name!r}")
    path = root() / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def repo_dir() -> Path:
    """The built-in destination's repository root."""
    return area("repo")


def work_dir() -> Path:
    return area("work")


def job_work_dir(job_id: uuid.UUID | str) -> Path:
    """``work/<job id>/`` (created): a job's spools and partial files. Removed when the job finishes."""
    path = safe_join(work_dir(), str(uuid.UUID(str(job_id))))
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_dir(destination_id: uuid.UUID | str) -> Path:
    path = safe_join(area("cache"), str(uuid.UUID(str(destination_id))))
    path.mkdir(parents=True, exist_ok=True)
    return path


def drill_dir(test_id: uuid.UUID | str) -> Path:
    path = safe_join(area("drills"), str(uuid.UUID(str(test_id))))
    path.mkdir(parents=True, exist_ok=True)
    return path


def staging_dir(restore_id: uuid.UUID | str) -> Path:
    path = safe_join(area("staging"), str(uuid.UUID(str(restore_id))))
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextlib.contextmanager
def scratch(prefix: str = "tmp") -> Iterator[Path]:
    """A fresh directory under ``work/`` removed afterwards (for work that has no job id)."""
    path = safe_join(work_dir(), f"{prefix}-{uuid.uuid4().hex}")
    path.mkdir(parents=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def remove(path: Path) -> None:
    """Remove a directory inside ``work/``, ``cache/``, ``drills/`` or ``staging/`` (never the repository)."""
    target = path.resolve()
    allowed = [area(name).resolve() for name in ("work", "cache", "drills", "staging")]
    if not any(base in target.parents for base in allowed):
        raise ValueError("refusing to remove a path outside the Vault work areas")
    shutil.rmtree(target, ignore_errors=True)
