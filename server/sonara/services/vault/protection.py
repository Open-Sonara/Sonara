"""Protected operations (decisions §10, spec §55.20): before a service destroys or rewrites something it calls
:func:`guard`, which works out what the operation kind requires, records the operation in ``vault_operations`` and
establishes the protection; afterwards the service calls :func:`finish`. Routers, Celery tasks, Sonara Flow, the
Subsonic API and the command line all reach the same service functions, so none of them can skip it.

**The requirement** of a kind (:func:`requirement`): ``required`` when a policy is assigned to the operation kind with
``required`` (``vault_policy_assignments``, ``target_kind='operation'``), else the ``vault.protection`` setting, else
the default (``VAULT_PROTECTION_DEFAULTS``). ``required``: the operation runs only once the protection is
established (``ProtectionBlocked`` otherwise, and nothing is deleted); ``best_effort``: a failure is recorded and the
operation continues; ``off``: the operation is only recorded.

**A failing policy** (:func:`failing_policy`): while the latest backup run of an enabled policy with
``failure.block_protected_operations`` failed, the operations it protects (those its operation assignments name, or,
when it has none, every kind that isn't ``off``) are blocked like a required protection that can't be had
(``ProtectionBlocked``, reason ``policy_failing`` with the policy's id and name; nothing is deleted) until one of its
runs succeeds. An override lets one through.

**What protection means** depends on the kind (``registry.OPERATIONS[kind].protects``) and on what the caller passes:

* ``entities`` (``[(entity type, id)]``): a rowgraph snapshot of those rows and everything their deletion would
  cascade to, taken in the caller's transaction (so it is exactly what goes) and stored with it in
  ``vault_snapshots`` (owner ``operation``). For ``revision`` kinds (playlists) the revisions service captures a
  significant revision instead.
* ``media`` (dicts made with :func:`audio_media`, :func:`file_media`, :func:`location_media`): the current bytes of
  each file stored as a verified object on the operation destination (``vault.operation_destination_id``, default
  the built-in one), reusing an object that already holds the same SHA-256, and grouped in an ``operation`` recovery
  point (files list and manifest written like any point; kept ``operation_points_days`` by retention). An item that
  is ``covered`` by an existing verified copy (Quality's backup of a replaced file) needs no new object; one that
  isn't covered is stored like any other.
* ``database`` kinds (removing a library root, deleting an account, an import, an update): a recovery point holding
  the database on the operation destination no older than ``operation_point_max_age_min``, else a new one.

Media and database points are written in a separate transaction, committed before the operation runs, so a file
deleted afterwards is never left without its committed copy even if the caller's transaction rolls back.

**Where it runs** (``origin``; :func:`current_origin` tells): inside a Celery task, Sonara Flow, a migration or the
command line, protection is established synchronously. Inside a request, rows and up to
:data:`REQUEST_MAX_FILES` files / :data:`REQUEST_MAX_BYTES` are protected synchronously; more files, or a database
point that doesn't exist yet, start a job and raise ``ProtectionPending`` (409 with the operation and job ids). The
same request sent again finds that operation (same kind and the same entities and files) and continues once the job
has finished.

**Overrides**: a ``vault.manage`` holder may proceed without the required protection, either with
``override={"reason": …}`` or by granting it on the blocked operation (``POST /vault/operations/{id}/override``,
:func:`grant_override`) and sending the request again. Overrides are audited and never come from Flow.

:func:`rollback_preview` and :func:`rollback` put an operation's rows (rowgraph, same ids) and files (from their
objects, verified) back.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.errors import (
    BadRequest,
    Conflict,
    Forbidden,
    ProtectionBlocked,
    ProtectionPending,
    SonaraError,
)
from sonara.core.timeutil import utcnow
from sonara.models import (
    User,
    VaultDestination,
    VaultJob,
    VaultObject,
    VaultOperation,
    VaultPointCopy,
    VaultPolicy,
    VaultPolicyAssignment,
    VaultRecoveryPoint,
    VaultSnapshot,
)
from sonara.services.vault import config, jobs, registry

logger = logging.getLogger("sonara.vault.protection")

REQUEST_MAX_FILES = 50
REQUEST_MAX_BYTES = 2 * 1024**3
RETRY_WINDOW = timedelta(hours=1)  # a request sent again reuses the protection its first attempt started
OVERRIDE_WINDOW = timedelta(minutes=30)  # a granted override applies to the operation sent again this long
STALE_AFTER = timedelta(days=2)  # an operation that never reported how it ended (its transaction rolled back)
STALE_AFTER_LONG = timedelta(days=30)  # imports run for days
MAX_SAMPLES = 20
MAX_FAILURES = 20
ROLLBACK_INLINE_FILES = REQUEST_MAX_FILES
ROLLBACK_INLINE_BYTES = REQUEST_MAX_BYTES
DATABASE_CATEGORIES = ["database", "configuration"]

# entity type → table (rowgraph root); types not listed use their own name as the table
ENTITY_TABLES = {
    "track": "tracks",
    "album": "albums",
    "artist": "artists",
    "audio_file": "audio_files",
    "video_file": "video_files",
    "music_video": "music_videos",
    "artwork": "artwork",
    "playlist": "playlists",
    "playlist_folder": "playlist_folders",
    "user": "users",
    "library_root": "library_roots",
    "collection": "collections",
    "collection_profile": "collection_profiles",
    "flow_workflow": "flow_workflows",
    "genre": "genres",
}
# rows that are history or caches, not part of what an operation puts back
SKIP_TABLES = ("flow_executions", "flow_steps", "playlist_activity", "notifications", "audit_logs", "sessions",
               "cache_entries")  # fmt: skip
MEDIA_TYPES = ("audio", "video", "artwork", "file")
CATEGORY_OF = {"audio": "audio", "video": "videos", "artwork": "artwork", "file": "originals"}
# data-dir areas a ``file`` item's path key may start with (``quarantine/inbox/…``)
AREAS = ("data", "quarantine", "inbox", "backups", "downloads", "artwork", "videos")

__all__ = [
    "REQUEST_MAX_BYTES",
    "REQUEST_MAX_FILES",
    "Unavailable",
    "audio_media",
    "current_origin",
    "failing_policy",
    "file_media",
    "finish",
    "grant_override",
    "guard",
    "location_media",
    "operation_destination",
    "requirement",
    "requirements",
    "rollback",
    "rollback_preview",
    "set_requirements",
    "track_entities",
    "video_media",
]


# --- where the caller runs ----------------------------------------------------------------------------------------


def current_origin() -> str:
    """Where the calling code runs: ``flow`` (a workflow step), ``migration`` (a migration's work), ``request`` (an
    API request), ``task`` (a Celery task) or ``system`` (the command line and everything else)."""
    from sonara.core.logging import request_id_var
    from sonara.services.flow.context import current_migration
    from sonara.services.flow.context import current_origin as flow_origin

    if flow_origin.get() is not None:
        return "flow"
    if current_migration.get() is not None:
        return "migration"
    if request_id_var.get() is not None:
        return "request"
    with contextlib.suppress(Exception):
        from celery import current_task

        if current_task is not None and getattr(current_task.request, "id", None):
            return "task"
    return "system"


# --- requirements -------------------------------------------------------------------------------------------------


def requirement(db: Session, kind: str) -> tuple[str, str]:
    """The requirement in force for an operation kind and where it comes from: (``required`` | ``best_effort`` |
    ``off``, ``assignment`` | ``setting`` | ``default``)."""
    registry.operation(kind)
    if kind == "flow.checkpoint":
        return "off", "default"
    assigned = db.scalar(select(VaultPolicyAssignment.id).where(
        VaultPolicyAssignment.target_kind == "operation", VaultPolicyAssignment.target_id == kind,
        VaultPolicyAssignment.required.is_(True)).limit(1))  # fmt: skip
    if assigned is not None:
        return "required", "assignment"
    chosen = config.settings(db).protection.get(kind)
    if chosen:
        return str(chosen), "setting"
    return registry.OPERATIONS[kind].default, "default"


def failing_policy(db: Session, kind: str) -> VaultPolicy | None:
    """The policy that holds operations of ``kind`` back (``failure.block_protected_operations``): an enabled policy
    with that switch on whose latest backup run failed (``state.last_status``: a successful run, complete or
    partial, ends it) and that protects ``kind`` — named by one of its operation assignments, or, when it has none,
    every operation kind whose requirement isn't ``off``. None when no such policy (the first by name otherwise)."""
    if kind == "flow.checkpoint":
        return None
    failing = db.scalars(
        select(VaultPolicy)
        .where(VaultPolicy.enabled.is_(True), VaultPolicy.failure.contains({"block_protected_operations": True}),
               VaultPolicy.state["last_status"].astext == "failed")
        .order_by(VaultPolicy.name)
    ).all()  # fmt: skip
    if not failing:
        return None
    named: dict[uuid.UUID, set[str]] = {}
    for policy_id, target in db.execute(
        select(VaultPolicyAssignment.policy_id, VaultPolicyAssignment.target_id).where(
            VaultPolicyAssignment.policy_id.in_([p.id for p in failing]),
            VaultPolicyAssignment.target_kind == "operation")
    ):  # fmt: skip
        named.setdefault(policy_id, set()).add(str(target))
    in_force: str | None = None
    for policy in failing:
        if policy.id in named:
            if kind in named[policy.id]:
                return policy
            continue
        if in_force is None:
            in_force = requirement(db, kind)[0]
        if in_force != "off":
            return policy
    return None


def requirements(db: Session) -> list[dict[str, Any]]:
    """Every operation kind with its default, the setting, the policies that require it and what is in force."""
    from sonara.models import VaultPolicy

    settings = config.settings(db)
    assigned: dict[str, list[dict[str, Any]]] = {}
    for kind, policy_id, name in db.execute(
        select(VaultPolicyAssignment.target_id, VaultPolicy.id, VaultPolicy.name)
        .join(VaultPolicy, VaultPolicy.id == VaultPolicyAssignment.policy_id)
        .where(VaultPolicyAssignment.target_kind == "operation", VaultPolicyAssignment.required.is_(True))
    ):
        assigned.setdefault(str(kind), []).append({"id": policy_id, "name": name})
    out = []
    for kind, info in registry.OPERATIONS.items():
        value, source = requirement(db, kind)
        out.append({"kind": kind, "label": info.label, "protects": info.protects, "default": info.default,
                    "setting": settings.protection.get(kind), "policies": assigned.get(kind, []),
                    "requirement": value, "source": source,
                    "configurable": kind != "flow.checkpoint"})  # fmt: skip
    return out


def set_requirements(db: Session, changes: dict[str, str | None], *, actor: User) -> list[dict[str, Any]]:
    """Change the ``vault.protection`` setting (``None``: back to the default) and return :func:`requirements`.
    Audited. ``flow.checkpoint`` can't be changed (a workflow's own point is never guarded)."""
    from sonara.core.errors import ValidationFailed
    from sonara.services import audit
    from sonara.services.settings import VaultSettings, get_group, put_group

    unknown = sorted(k for k in changes if k not in registry.OPERATIONS)
    if unknown:
        raise ValidationFailed({"protection": [f"unknown operation kinds: {', '.join(unknown)}"]})
    if "flow.checkpoint" in changes:
        raise ValidationFailed({"protection": ["a workflow's own recovery point is always recorded only"]})
    bad = sorted(k for k, v in changes.items() if v is not None and v not in registry.REQUIREMENTS)
    if bad:
        raise ValidationFailed({"protection": [f"required, best_effort or off ({', '.join(bad)})"]})
    current = get_group(db, "vault", VaultSettings)
    protection = dict(current.protection)
    for kind, value in changes.items():
        if value is None:
            protection.pop(kind, None)
        else:
            protection[kind] = value  # type: ignore[assignment]
    put_group(db, "vault", current.model_copy(update={"protection": protection}), actor=actor)
    config.invalidate()
    from sonara.worker import dispatch

    dispatch.after_commit(db, config.invalidate)
    audit.record(db, "vault.protection.update", actor=actor, target_type="settings", target_id="vault",
                 details={"changes": dict(changes)})  # fmt: skip
    return requirements(db)


# --- what an operation affects ------------------------------------------------------------------------------------


@dataclass
class _Media:
    """A file an operation destroys or rewrites. ``ref`` is what a job needs to find it again (no absolute
    paths); ``local`` is the caller's path to the current bytes (this process only)."""

    type: str
    asset_id: str | None = None
    path_key: str | None = None  # ``file`` items: ``<area>/<relative path>``
    audio_file_id: str | None = None
    video_file_id: str | None = None
    location_id: str | None = None
    key: str | None = None  # the object's key on ``location_id``
    root_id: str | None = None
    relative_path: str | None = None
    track_id: str | None = None
    sha256: bytes | None = None  # trusted while ``stamp`` still matches (or for objects whose ETag matches)
    stamp: tuple[int, int] | None = None  # (size, mtime in whole seconds) the hash belongs to
    etag: str | None = None
    size: int | None = None
    covered: dict[str, Any] | None = None  # an existing verified copy: {"by", "id", "verified", "object_id"}
    journal: dict[str, Any] | None = None  # migration journal: {"migration_job_id", "storage_job_id"}
    local: Path | None = None

    @property
    def asset_key(self) -> str:
        if self.type == "file":
            return f"file:{self.path_key}"
        return f"{self.type}:{self.asset_id or self.audio_file_id or self.video_file_id or self.key}"

    def ref(self) -> dict[str, Any]:
        """The item as job parameters (no absolute paths)."""
        data = {"t": self.type, "id": self.asset_id, "path_key": self.path_key, "audio_file_id": self.audio_file_id,
                "video_file_id": self.video_file_id, "location_id": self.location_id, "key": self.key,
                "root_id": self.root_id, "relative_path": self.relative_path, "track_id": self.track_id,
                "sha256": self.sha256.hex() if self.sha256 else None, "stamp": list(self.stamp) if self.stamp else None,
                "etag": self.etag, "size": self.size, "covered": self.covered, "journal": self.journal}  # fmt: skip
        return {k: v for k, v in data.items() if v is not None}

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> _Media:
        kind = str(raw.get("t") or raw.get("type") or "")
        if kind not in MEDIA_TYPES:
            raise ValueError(f"a protected file's type is one of {', '.join(MEDIA_TYPES)}")
        sha = raw.get("sha256")
        if isinstance(sha, str):
            sha = bytes.fromhex(sha)
        stamp = raw.get("stamp")
        local = raw.get("local")

        def opt(key: str) -> str | None:
            value = raw.get(key)
            return str(value) if value not in (None, "") else None

        item = cls(type=kind, asset_id=opt("id"), path_key=opt("path_key"), audio_file_id=opt("audio_file_id"),
                   video_file_id=opt("video_file_id"), location_id=opt("location_id"), key=opt("key"),
                   root_id=opt("root_id"), relative_path=opt("relative_path"), track_id=opt("track_id"),
                   sha256=sha if isinstance(sha, bytes) and len(sha) == 32 else None,
                   stamp=(int(stamp[0]), int(stamp[1])) if isinstance(stamp, list | tuple) and len(stamp) == 2
                   else None, etag=opt("etag"), size=int(raw["size"]) if raw.get("size") is not None else None,
                   covered=dict(raw["covered"]) if isinstance(raw.get("covered"), dict) else None,
                   journal=dict(raw["journal"]) if isinstance(raw.get("journal"), dict) else None,
                   local=Path(local) if local else None)  # fmt: skip
        if kind == "file" and not item.path_key:
            raise ValueError("a file item needs its path key (file_media)")
        if kind != "file" and not (item.asset_id or item.audio_file_id or item.video_file_id or item.key):
            raise ValueError("a media item needs its asset id")
        return item


def _stamp_of(size: int | None, mtime: datetime | None) -> tuple[int, int] | None:
    if size is None or mtime is None:
        return None
    if mtime.tzinfo is None:
        mtime = mtime.replace(tzinfo=UTC)
    return int(size), int(mtime.timestamp())


def audio_media(db: Session, audio: Any, *, local: Path | None = None, covered: dict[str, Any] | None = None,
                journal: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """A library audio file as a media item: read from its folder library, or through Storage for a remote
    library. ``local``: the current bytes are somewhere else (a staged copy). ``covered``: an existing verified copy
    makes a new object unnecessary."""
    from sonara.core.paths import safe_join
    from sonara.models import LibraryRoot
    from sonara.services.storage import media as storage_media

    root = db.get(LibraryRoot, audio.library_root_id)
    item: dict[str, Any] = {
        "type": "audio", "id": str(audio.id), "audio_file_id": str(audio.id), "root_id": str(audio.library_root_id),
        "relative_path": audio.relative_path, "track_id": str(audio.track_id) if audio.track_id else None,
        "size": audio.size_bytes, "covered": covered, "journal": journal,
    }  # fmt: skip
    if audio.content_hash:
        item["sha256"] = bytes(audio.content_hash)
        item["stamp"] = _stamp_of(audio.size_bytes, audio.mtime)
        item["etag"] = audio.object_etag
    if local is not None:
        item["local"] = local
    elif root is not None and not storage_media.is_remote_root(root):
        item["local"] = safe_join(Path(root.path), audio.relative_path)
    elif root is not None:
        item["location_id"] = str(root.storage_location_id) if root.storage_location_id else None
        item["key"] = audio.relative_path
    return item


def video_media(db: Session, video: Any) -> dict[str, Any]:
    """A music video file (videos folder, a library folder or a storage location) as a media item."""
    from sonara.core.paths import safe_join
    from sonara.services.videos.service import videos_dir

    item: dict[str, Any] = {"type": "video", "id": str(video.id), "video_file_id": str(video.id),
                            "relative_path": video.relative_path,
                            "size": getattr(video, "size_bytes", None)}  # fmt: skip
    if getattr(video, "storage_location_id", None):
        item["location_id"], item["key"] = str(video.storage_location_id), video.relative_path
    else:
        item["local"] = safe_join(videos_dir(), video.relative_path)
    return item


def _area_roots() -> dict[str, Path]:
    from sonara.core.config import get_settings

    s = get_settings()
    return {"data": Path(s.data_dir), "quarantine": s.resolved_quarantine_dir, "inbox": s.resolved_inbox_dir,
            "backups": s.resolved_backup_dir, "downloads": s.resolved_downloads_dir,
            "artwork": s.resolved_artwork_dir, "videos": s.resolved_videos_dir}  # fmt: skip


def path_key(path: Path) -> str:
    """A stable key for a file under one of Sonara's folders (``quarantine/inbox/…``); ``ValueError`` elsewhere."""
    resolved = Path(os.path.realpath(path))
    best: tuple[int, str] | None = None
    for area, base in _area_roots().items():
        base_real = Path(os.path.realpath(base))
        with contextlib.suppress(ValueError):
            relative = resolved.relative_to(base_real)
            depth = len(base_real.parts)
            if best is None or depth > best[0]:
                best = (depth, f"{area}/{relative.as_posix()}")
    if best is None:
        raise ValueError("the file isn't in one of Sonara's folders")
    return best[1]


def path_of(key: str) -> Path:
    """The file a :func:`path_key` names (checked to stay inside its folder)."""
    from sonara.core.paths import safe_join

    area, _, relative = key.partition("/")
    roots = _area_roots()
    if area not in roots or not relative:
        raise ValueError("not a Sonara folder key")
    return safe_join(roots[area], relative)


def _described(db: Session, raw: dict[str, Any]) -> dict[str, Any]:
    """Media items may also be given in the ``vault_protected_assets`` vocabulary (``{"asset_type": "audio",
    "asset_id": <audio_files.id>}``, ``video`` likewise): the file is looked up and described as :func:`audio_media` /
    :func:`video_media` do (``local`` and ``covered`` given with it are kept). Anything else is passed through."""
    if "asset_type" not in raw or raw.get("type") or raw.get("t"):
        return raw
    from sonara.models import AudioFile, VideoFile

    kind, asset_id = str(raw.get("asset_type") or ""), raw.get("asset_id")
    try:
        wanted = uuid.UUID(str(asset_id))
    except ValueError:
        wanted = None
    if kind == "audio" and wanted is not None and (audio := db.get(AudioFile, wanted)) is not None:
        local = raw.get("local")
        return audio_media(db, audio, local=Path(local) if local else None, covered=raw.get("covered"),
                           journal=raw.get("journal"))  # fmt: skip
    if kind == "video" and wanted is not None and (video := db.get(VideoFile, wanted)) is not None:
        return video_media(db, video)
    rest = {k: v for k, v in raw.items() if k not in ("asset_type", "asset_id")}
    return {**rest, "type": kind, "id": str(asset_id) if asset_id is not None else None}


def file_media(path: Path, *, type: str = "file", asset_id: str | None = None) -> dict[str, Any]:
    """A file in one of Sonara's own folders (the inbox quarantine, the duplicates backup folder, the compilations
    archive …) as a media item."""
    key = path_key(path)
    try:
        st = path.stat()
        size: int | None = st.st_size
    except OSError:
        size = None
    return {"type": type, "id": asset_id, "path_key": key, "size": size, "local": path}


def location_media(location_id: uuid.UUID | str, key: str, *, type: str = "audio", asset_id: Any = None,
                   size: int | None = None, sha256: bytes | None = None, etag: str | None = None,
                   root_id: Any = None, relative_path: str | None = None, track_id: Any = None,
                   journal: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """An object on a Sonara Storage location (downloaded through Storage to protect it). ``sha256`` is trusted only
    while the object's ETag still equals ``etag``."""
    return {"type": type, "id": str(asset_id) if asset_id else None, "location_id": str(location_id), "key": key,
            "size": size, "sha256": sha256, "etag": etag, "root_id": str(root_id) if root_id else None,
            "relative_path": relative_path or key, "track_id": str(track_id) if track_id else None,
            "journal": journal}  # fmt: skip


def track_entities(db: Session, track_ids: list[Any], *, files: bool = True) -> list[tuple[str, str]]:
    """The entities to capture before recordings go: the tracks, their audio files (``files``), and the albums and
    artists that are removed after them when nothing else uses them."""
    from sonara.models import AudioFile, Track, TrackArtist

    ids = list(dict.fromkeys(uuid.UUID(str(t)) for t in track_ids if t))
    if not ids:
        return []
    out: list[tuple[str, str]] = [("track", str(t)) for t in ids]
    if files:
        out += [
            ("audio_file", str(a))
            for a in db.scalars(select(AudioFile.id).where(AudioFile.track_id.in_(ids)))
        ]
    out += [("album", str(a)) for a in db.scalars(select(Track.album_id).where(Track.id.in_(ids),
                                                                             Track.album_id.is_not(None)).distinct())]  # fmt: skip
    out += [("artist", str(a)) for a in db.scalars(select(TrackArtist.artist_id)
                                                    .where(TrackArtist.track_id.in_(ids)).distinct())]  # fmt: skip
    return out


def _entities(raw: list[tuple[str, Any]] | None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for entity_type, entity_id in raw or []:
        pair = (str(entity_type), str(entity_id))
        if pair not in out:
            out.append(pair)
    return out


def _fingerprint(kind: str, entities: list[tuple[str, str]], media: list[_Media]) -> str:
    data = {"kind": kind, "entities": sorted(f"{t}:{i}" for t, i in entities),
            "media": sorted(m.asset_key for m in media)}  # fmt: skip
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _affected(entities: list[tuple[str, str]], media: list[_Media], fingerprint: str) -> dict[str, Any]:
    counts: dict[str, int] = {}
    samples: dict[str, list[str]] = {}
    for entity_type, entity_id in entities:
        counts[entity_type] = counts.get(entity_type, 0) + 1
        if len(samples.setdefault(entity_type, [])) < MAX_SAMPLES:
            samples[entity_type].append(entity_id)
    files = {t: sum(1 for m in media if m.type == t) for t in MEDIA_TYPES}
    return {"fingerprint": fingerprint, "entities": counts, "samples": samples,
            "files": {t: n for t, n in files.items() if n}, "media": len(media),
            "bytes": sum(m.size or 0 for m in media)}  # fmt: skip


# --- the separate transaction -------------------------------------------------------------------------------------


@contextlib.contextmanager
def _separate() -> Iterator[Session]:
    """A transaction of its own, committed at the end: what must outlive the caller's transaction (stored objects,
    points, jobs, the record of a blocked operation)."""
    from sonara.db.session import get_sessionmaker

    session = get_sessionmaker()()
    try:
        session.execute(text("SET LOCAL lock_timeout = '10s'"))
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def _visible_user(session: Session, user_id: uuid.UUID | None) -> uuid.UUID | None:
    """``user_id`` when this transaction can reference it (a person created in the caller's uncommitted
    transaction can't be referenced from a separate one)."""
    if user_id is None:
        return None
    return user_id if session.scalar(select(User.id).where(User.id == user_id)) is not None else None


def _operation_row(session: Session, kind: str, *, status: str, requirement_value: str, actor_id: uuid.UUID | None,
                   origin: str, summary: str, affected: dict[str, Any],
                   op_id: uuid.UUID | None = None) -> VaultOperation:  # fmt: skip
    from sonara.services.vault import events

    op = VaultOperation(id=op_id or uuid.uuid4(), kind=kind, status=status, requirement=requirement_value,
                        actor_id=_visible_user(session, actor_id), origin=origin,
                        summary=events.scrub(summary)[:1000], affected=dict(affected))  # fmt: skip
    session.add(op)
    session.flush()
    return op


# --- destination ----------------------------------------------------------------------------------------------------


class _Unavailable(Exception):
    """Protection can't be established (a safe reason; ``details``: what the reason names, kept on the operation and
    sent with ``protection_blocked``)."""

    def __init__(self, reason: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.reason, self.message, self.details = reason, message, dict(details or {})


Unavailable = _Unavailable  # what operation_destination() raises (``reason``, ``message``)


def operation_destination(db: Session) -> VaultDestination:
    """Where operations keep their protection: ``vault.operation_destination_id``, else the built-in one."""
    from sonara.services.vault import bootstrap

    chosen = config.settings(db).operation_destination_id
    if chosen:
        destination = db.get(VaultDestination, uuid.UUID(chosen))
        if destination is None:
            raise _Unavailable(
                "destination_missing", "The destination chosen for operation protection was removed."
            )
    else:
        destination = bootstrap.builtin_destination(db)
        if destination is None:
            bootstrap.ensure(db)
            destination = bootstrap.builtin_destination(db)
        if destination is None:  # pragma: no cover - ensure creates it
            raise _Unavailable("destination_missing", "This server's backup folder isn't set up.")
    if not destination.enabled:
        raise _Unavailable(
            "destination_disabled", f"The backup destination “{destination.name}” is turned off."
        )
    return destination


def _open(db: Session, destination: VaultDestination) -> tuple[Any, Any]:
    from sonara.services.vault import keys
    from sonara.services.vault.store import LocationStore, StoreError, open_store

    try:
        store = open_store(db, destination)
        if isinstance(store, LocationStore):
            blocked = store.blocked_reason("upload")
            if blocked:
                raise _Unavailable(
                    "transfer_blocked", f"Uploads to “{destination.name}” are paused: {blocked}"
                )
        encryption = keys.encryption_for(db, destination)
    except _Unavailable:
        raise
    except (StoreError, SonaraError, Exception) as exc:
        raise _Unavailable("destination_unavailable",
                           f"The backup destination “{destination.name}” can't be used: {_message(exc)}") from exc  # fmt: skip
    return store, encryption


def _message(exc: BaseException) -> str:
    from sonara.services.vault import events

    text_ = getattr(exc, "message", None) or str(exc) or type(exc).__name__
    return events.scrub(str(text_))[:300]


# --- rows ---------------------------------------------------------------------------------------------------------


def _merge(snapshots: list[Any]) -> Any:
    from sonara.services.vault.rowgraph import Snapshot, TableData, _rowid

    first = snapshots[0]
    tables: dict[str, TableData] = {}
    seen: dict[str, set[Any]] = {}
    for snap in snapshots:
        for name, data in snap.tables.items():
            target = tables.get(name)
            if target is None:
                target = tables[name] = TableData(columns=list(data.columns), types=dict(data.types),
                                                  primary_key=list(data.primary_key))  # fmt: skip
                seen[name] = set()
            for row in data.rows:
                key = _rowid(row, target.primary_key)
                if key not in seen[name]:
                    seen[name].add(key)
                    target.rows.append(row)
    referrers: dict[tuple[str, str, str], dict[str, Any]] = {}
    for snap in snapshots:
        for ref in snap.referrers:
            key = (
                str(ref["table"]),
                json.dumps(ref["key"], sort_keys=True, default=str),
                str(ref["constraint"]),
            )
            referrers.setdefault(key, ref)
    kept = []
    for ref in referrers.values():
        data = tables.get(ref["table"])
        if data is not None and _rowid(ref["key"], data.primary_key) in seen.get(ref["table"], set()):
            continue  # captured itself: it comes back with the snapshot
        kept.append(ref)
    return Snapshot(root_table=first.root_table, root_keys=[k for s in snapshots for k in s.root_keys],
                    tables=tables, referrers=kept, alembic_revision=first.alembic_revision,
                    captured_at=first.captured_at)  # fmt: skip


def _snapshot_rows(db: Session, owner_id: uuid.UUID, entities: list[tuple[str, str]]) -> VaultSnapshot:
    """One rowgraph snapshot of every entity (grouped by table), stored in the caller's transaction."""
    from sonara.services.vault import rowgraph

    by_table: dict[str, list[str]] = {}
    for entity_type, entity_id in entities:
        by_table.setdefault(ENTITY_TABLES.get(entity_type, entity_type), []).append(entity_id)
    snapshots = [rowgraph.capture(db, table, ids, skip_tables=SKIP_TABLES) for table, ids in by_table.items()]
    merged = _merge(snapshots)
    if merged.row_count > rowgraph.MAX_ROWS:
        raise rowgraph.SnapshotTooLarge(f"More than {rowgraph.MAX_ROWS} rows would be captured.")
    types = sorted({t for t, _ in entities})
    entity_type = types[0] if len(types) == 1 else "mixed"
    entity_id = entities[0][1] if len(entities) == 1 else f"{len(entities)} entities"
    return rowgraph.store(db, merged, owner_kind="operation", owner_id=owner_id, entity_type=entity_type[:32],
                          entity_id=entity_id)  # fmt: skip


def _capture_revisions(db: Session, op: VaultOperation, entities: list[tuple[str, str]], actor_id: uuid.UUID | None,
                       origin: str, summary: str) -> int:  # fmt: skip
    from sonara.services.vault import revisions

    source = {"flow": "flow", "migration": "migration"}.get(origin, "user" if actor_id else "system")
    captured = 0
    for entity_type, entity_id in entities:
        if entity_type not in registry.REVISION_ENTITIES:
            continue
        owner_id = _owner_of(db, entity_type, entity_id)
        revision = revisions.capture(db, entity_type=entity_type, entity_id=entity_id, owner_id=owner_id,
                                     actor_id=actor_id, source=source, significant=True, summary=summary)  # fmt: skip
        if revision is not None:
            if getattr(revision, "operation_id", None) is None:
                revision.operation_id = op.id
            captured += 1
    return captured


def _owner_of(db: Session, entity_type: str, entity_id: str) -> uuid.UUID | None:
    if entity_type == "playlist":
        from sonara.models import Playlist

        playlist = db.get(Playlist, uuid.UUID(entity_id))
        return playlist.owner_id if playlist is not None else None
    return None


# --- media --------------------------------------------------------------------------------------------------------


def _resolve(db: Session, item: _Media) -> None:
    """Fill in where an item's bytes are from what a job knows (ids and keys)."""
    if item.local is not None or item.location_id:
        return
    if item.type == "file" and item.path_key:
        item.local = path_of(item.path_key)
        return
    if item.audio_file_id:
        from sonara.models import AudioFile

        audio = db.get(AudioFile, uuid.UUID(item.audio_file_id))
        if audio is None:
            raise _Unavailable("file_missing", "A file to protect is no longer in the library.")
        found = _Media.parse(audio_media(db, audio))
        item.local, item.location_id, item.key = found.local, found.location_id, found.key
        return
    if item.video_file_id:
        from sonara.models import VideoFile

        video = db.get(VideoFile, uuid.UUID(item.video_file_id))
        if video is None:
            raise _Unavailable("file_missing", "A video to protect is no longer in the library.")
        found = _Media.parse(video_media(db, video))
        item.local, item.location_id, item.key = found.local, found.location_id, found.key


def _trusted_sha(db: Session, item: _Media) -> bytes | None:
    """The item's known SHA-256 when it still describes the current bytes (same size and modification time, or
    the same ETag for an object), else None (the bytes are hashed)."""
    if item.sha256 is None:
        return None
    if item.local is not None:
        if item.stamp is None:
            return None
        try:
            st = item.local.stat()
        except OSError:
            return None
        return item.sha256 if (st.st_size, int(st.st_mtime)) == item.stamp else None
    if item.location_id and item.key and item.etag:
        from sonara.models import StorageLocation
        from sonara.services.storage import registry as storage_registry

        location = db.get(StorageLocation, uuid.UUID(item.location_id))
        if location is None:
            return None
        try:
            info = storage_registry.adapter_for(db, location).head(item.key)
        except Exception:
            return None
        if info.etag and info.etag == item.etag and (item.size is None or info.size == item.size):
            return item.sha256
    return None


def _materialize(db: Session, item: _Media, work: Path) -> Path:
    """A local file holding the item's current bytes (the file itself, or a download through Storage)."""
    if item.local is not None:
        if not item.local.is_file():
            raise _Unavailable("file_missing", "A file to protect isn't there any more.")
        return item.local
    if item.location_id and item.key:
        from sonara.models import StorageLocation
        from sonara.services.storage import objects
        from sonara.services.storage.base import StorageError

        location = db.get(StorageLocation, uuid.UUID(item.location_id))
        if location is None:
            raise _Unavailable("file_missing", "The storage location of a file to protect was removed.")
        target = work / f"source-{uuid.uuid4().hex}"
        try:
            objects.get_to_file(db, location, item.key, target)
        except StorageError as exc:
            raise _Unavailable(
                "source_unreadable", f"A file to protect couldn't be read: {exc.message}"
            ) from exc
        return target
    raise _Unavailable("file_missing", "A file to protect couldn't be found.")


def _store_one(db: Session, store: Any, destination: VaultDestination, encryption: Any, item: _Media,
               work: Path) -> tuple[VaultObject, bool, int]:  # fmt: skip
    """Store one item's bytes (or reuse an object with the same content). Returns (object, reused, bytes sent)."""
    from sonara.services.vault import repository

    known = _trusted_sha(db, item)
    if known is not None:
        existing = db.scalar(select(VaultObject).where(
            VaultObject.destination_id == destination.id, VaultObject.plaintext_sha256 == known,
            VaultObject.state == "present", VaultObject.verify_ok.is_not(False),
            VaultObject.kind.in_(MEDIA_TYPES)).limit(1))  # fmt: skip
        if existing is not None:
            existing.last_seen_at = utcnow()
            return existing, True, 0
    source = _materialize(db, item, work)
    try:
        put = repository.put_object(db, store, destination, source, item.type, encryption, work_dir=work)
    finally:
        if source.parent == work:
            source.unlink(missing_ok=True)
    return put.object, put.reused, put.uploaded_bytes


def _entry(item: _Media, obj: VaultObject) -> dict[str, Any]:
    return {"op": "add", "t": item.type, "id": item.asset_id or item.audio_file_id or item.video_file_id,
            "track": item.track_id, "root": item.root_id, "location": item.location_id,
            "path": item.path_key if item.type == "file" else (item.relative_path or item.key),
            "size": obj.plaintext_size, "sha256": obj.plaintext_sha256.hex(), "obj": obj.name,
            "stored_size": obj.stored_size, "stored_sha256": (obj.stored_sha256 or b"").hex() or None,
            "backed_up_at": utcnow(), "state": "stored"}  # fmt: skip


def _local_stamp(item: _Media) -> list[int] | None:
    if item.local is None:
        return None
    try:
        st = item.local.stat()
    except OSError:
        return None
    return [int(st.st_size), int(st.st_mtime)]


def _protect_media(pdb: Session, op: VaultOperation, items: list[_Media], *, best_effort: bool,
                   actor_id: uuid.UUID | None) -> dict[str, Any]:  # fmt: skip
    """Store every item (in the separate transaction ``pdb``) and group them in an ``operation`` point. Raises
    ``_Unavailable`` on the first failure unless ``best_effort`` (then failures are counted and listed)."""
    from sonara.services.vault import paths

    covered_only = all(i.covered is not None and i.covered.get("verified") for i in items)
    destination = operation_destination(pdb) if not covered_only else None
    store, encryption = _open(pdb, destination) if destination is not None else (None, None)
    protected: dict[str, str] = {}
    stamps: dict[str, list[int]] = {}
    entries: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    covered = reused = new = 0
    sent = 0
    point: VaultRecoveryPoint | None = None
    with paths.scratch("protect") as work:
        for item in items:
            if item.covered is not None and item.covered.get("verified"):
                covered += 1
                if item.covered.get("object_id"):
                    protected[item.asset_key] = str(item.covered["object_id"])
                continue
            assert destination is not None
            try:
                _resolve(pdb, item)
                stamp = _local_stamp(item)
                obj, was_reused, uploaded = _store_one(pdb, store, destination, encryption, item, work)
            except _Unavailable as exc:
                if not best_effort:
                    raise
                failures.append({"asset": item.asset_key, "reason": exc.reason})
                continue
            except Exception as exc:
                if not best_effort:
                    raise _Unavailable("store_failed", f"A file couldn't be stored: {_message(exc)}") from exc
                failures.append({"asset": item.asset_key, "reason": "store_failed"})
                continue
            protected[item.asset_key] = str(obj.id)
            if stamp is not None:
                stamps[item.asset_key] = stamp
            entries.append(_entry(item, obj))
            reused += int(was_reused)
            new += int(not was_reused)
            sent += uploaded
            if item.journal:
                _journal(pdb, item, obj)
        if entries and destination is not None:
            point = _write_point(pdb, op, destination, store, encryption, entries, actor_id=actor_id, work=work,
                                 uploaded=sent, new=new, reused=reused)  # fmt: skip
    op.protected_objects = {**(op.protected_objects or {}), **protected}
    if point is not None:
        op.point_id = point.id
    op.affected = {**(op.affected or {}), "stamps": stamps}
    return {"stored": new, "reused": reused, "covered": covered, "failed": len(failures),
            "failures": failures[:MAX_FAILURES], "bytes_uploaded": sent}  # fmt: skip


def _journal(pdb: Session, item: _Media, obj: VaultObject) -> None:
    """A Sonara Migration's move: the original's Vault object goes into the migration's journal (``deleted_by_move``
    with ``vault_object_id``, in the category and stage of the storage job's own entry), so its rollback can bring the
    file back."""
    from sonara.models import MigrationJob, MigrationJournalEntry

    job_id = item.journal.get("migration_job_id") if item.journal else None
    if not job_id or pdb.get(MigrationJob, uuid.UUID(str(job_id))) is None:
        return
    storage_job = item.journal.get("storage_job_id") if item.journal else None
    storage_id = uuid.UUID(str(storage_job)) if storage_job else None
    where = pdb.execute(select(MigrationJournalEntry.category, MigrationJournalEntry.stage).where(
        MigrationJournalEntry.job_id == uuid.UUID(str(job_id)),
        MigrationJournalEntry.target_table == "storage_migration_jobs",
        MigrationJournalEntry.storage_job_id == storage_id).limit(1)).first()  # fmt: skip
    pdb.add(MigrationJournalEntry(
        job_id=uuid.UUID(str(job_id)), category=where[0] if where else "media", stage=where[1] if where else None,
        op="deleted_by_move", target_table="video_files" if item.type == "video" else "audio_files",
        target_id=str(item.asset_id or item.audio_file_id or item.video_file_id or item.key)[:200],
        storage_job_id=storage_id, vault_object_id=obj.id,
        before={"location_id": item.location_id, "key": item.key or item.relative_path, "root_id": item.root_id,
                "size": obj.plaintext_size, "sha256": obj.plaintext_sha256.hex()}))  # fmt: skip
    pdb.flush()


def _write_point(pdb: Session, op: VaultOperation, destination: VaultDestination, store: Any, encryption: Any,
                 entries: list[dict[str, Any]], *, actor_id: uuid.UUID | None, work: Path, uploaded: int, new: int,
                 reused: int) -> VaultRecoveryPoint:  # fmt: skip
    """The ``operation`` point grouping the protected files (files list, then the manifest last)."""
    from sonara import __version__
    from sonara.services.migrate.instance import instance_id
    from sonara.services.vault import events, repository

    categories = sorted({CATEGORY_OF[e["t"]] for e in entries})
    now = utcnow()
    settings = config.settings(pdb)
    point = VaultRecoveryPoint(kind="operation", status="creating", categories=categories, operation_id=op.id,
                               created_by_id=_visible_user(pdb, actor_id),
                               note=events.scrub(op.summary or "")[:500] or None,
                               expires_at=now + timedelta(days=settings.operation_points_days))  # fmt: skip
    pdb.add(point)
    pdb.flush()
    if repository.read_header(store) is None:
        repository.init_repository(store, repository_id=destination.repository_id, encrypted=encryption.encrypted,
                                   instance_id=instance_id(pdb),
                                   key_ids=[encryption.key_id] if encryption.key_id else [])  # fmt: skip
    listing = work / f"files-{point.id.hex}.jsonl.gz"
    count, _ = repository.write_jsonl(entries, listing)
    files_row = repository.put_named(pdb, store, destination, repository.point_file_name(point.id, "files", encryption),
                                     listing, "manifest", encryption, work_dir=work)  # fmt: skip
    total = sum(int(e["size"] or 0) for e in entries)
    coverage = {c: {"status": "complete", "count": sum(1 for e in entries if CATEGORY_OF[e["t"]] == c),
                    "bytes": sum(int(e["size"] or 0) for e in entries if CATEGORY_OF[e["t"]] == c)}
                for c in categories}  # fmt: skip
    counts = {"assets": count, "files": count, "bytes_total": total, "bytes_new": uploaded, "new_objects": new,
              "reused_objects": reused}  # fmt: skip
    manifest: dict[str, Any] = {
        "id": point.id, "kind": "operation", "policy": None, "parent": None, "base": None, "created_at": now,
        "status": "complete", "categories": categories, "coverage": coverage, "boundary": {"snapshot_at": now},
        "counts": counts, "key_id": encryption.key_id, "database": None, "catalog": None, "config": None,
        "files": {"object": files_row.name, "entries": count, "sha256": files_row.plaintext_sha256.hex(),
                  "size": files_row.plaintext_size, "stored_size": files_row.stored_size,
                  "stored_sha256": (files_row.stored_sha256 or b"").hex() or None},
        "operation": {"id": op.id, "kind": op.kind}, "instance_id": instance_id(pdb), "sonara_version": __version__,
        "note": point.note,
    }  # fmt: skip
    manifest["completed_at"] = utcnow()
    stored, digest = repository.write_point_manifest(store, manifest, encryption)
    pdb.add(VaultPointCopy(point_id=point.id, destination_id=destination.id, state="stored", manifest_name=stored.name,
                           manifest_sha256=digest, bytes_new=uploaded, objects_new=new))  # fmt: skip
    point.status, point.completed_at, point.counts, point.coverage = (
        "complete",
        manifest["completed_at"],
        counts,
        coverage,
    )
    point.boundary = {"snapshot_at": now.isoformat()}
    point.verification = "uploaded"
    pdb.flush()
    events.emit(pdb, "vault.recovery_point_created", {
        "point_id": point.id, "policy_id": None, "policy_name": None, "kind": "operation", "status": "complete",
        "categories": categories, "instance_complete": False, "destination_ids": [destination.id],
        "operation_id": op.id, "created_at": point.created_at or now})  # fmt: skip
    events.publish(pdb, "vault.point", {"point_id": point.id, "status": point.status,
                                        "verification": point.verification, "policy_id": None})  # fmt: skip
    return point


# --- the database -------------------------------------------------------------------------------------------------


def _recent_database_point(db: Session, destination: VaultDestination) -> VaultRecoveryPoint | None:
    minutes = config.settings(db).operation_point_max_age_min
    since = utcnow() - timedelta(minutes=minutes)
    return db.scalar(
        select(VaultRecoveryPoint)
        .join(VaultPointCopy, VaultPointCopy.point_id == VaultRecoveryPoint.id)
        .where(VaultRecoveryPoint.status == "complete", VaultRecoveryPoint.categories.contains(["database"]),
               VaultRecoveryPoint.created_at >= since, VaultPointCopy.destination_id == destination.id,
               VaultPointCopy.state.in_(("stored", "verified")))
        .order_by(VaultRecoveryPoint.created_at.desc()).limit(1)
    )  # fmt: skip


# --- guard --------------------------------------------------------------------------------------------------------


def _check_override(db: Session, override: dict[str, Any] | None, actor_id: uuid.UUID | None,
                    origin: str) -> dict[str, Any] | None:  # fmt: skip
    if override is None:
        return None
    if origin == "flow":
        raise Forbidden("A workflow can't override protection.", details={"reason": "override_from_flow"})
    reason = str(override.get("reason") or "").strip()
    if not reason:
        raise BadRequest("Give a reason for proceeding without protection.")
    actor = db.get(User, actor_id) if actor_id else None
    if actor is None or not actor.has_permission("vault.manage"):
        raise Forbidden("Only someone with vault.manage may proceed without the required protection.",
                        details={"missing": ["vault.manage"]})  # fmt: skip
    return {"reason": reason[:500], "by": str(actor.id), "at": utcnow().isoformat()}


def _prior(db: Session, kind: str, fingerprint: str, *, durable: bool) -> VaultOperation | None:
    """The newest attempt of the same operation within :data:`RETRY_WINDOW` (a blocked one, or for files and points
    one still being protected or already protected)."""
    statuses = ("protecting", "protected", "blocked") if durable else ("blocked",)
    return db.scalar(
        select(VaultOperation)
        .where(VaultOperation.kind == kind, VaultOperation.affected["fingerprint"].astext == fingerprint,
               VaultOperation.created_at >= utcnow() - RETRY_WINDOW, VaultOperation.status.in_(statuses))
        .order_by(VaultOperation.created_at.desc()).limit(1)
    )  # fmt: skip


def _active_job(db: Session, op_id: uuid.UUID) -> VaultJob | None:
    return db.scalar(select(VaultJob).where(VaultJob.operation_id == op_id, VaultJob.status.in_(registry.JOB_ACTIVE))
                     .order_by(VaultJob.created_at.desc()).limit(1))  # fmt: skip


def _last_job(db: Session, op_id: uuid.UUID) -> VaultJob | None:
    return db.scalar(select(VaultJob).where(VaultJob.operation_id == op_id).order_by(VaultJob.created_at.desc())
                     .limit(1))  # fmt: skip


def _unchanged(prior: VaultOperation, item: _Media) -> bool:
    """Whether a file protected by an earlier attempt still has the size and time it had then."""
    stamp = ((prior.affected or {}).get("stamps") or {}).get(item.asset_key)
    if stamp is None or item.local is None:
        return True
    current = _local_stamp(item)
    return current is None or current == list(stamp)  # gone: nothing left to protect


def guard(
    db: Session,
    kind: str,
    *,
    actor_id: uuid.UUID | None,
    origin: str,
    entities: list[tuple[str, str]] | None = None,
    media: list[dict[str, Any]] | None = None,
    summary: str,
    override: dict[str, Any] | None = None,
) -> VaultOperation:
    """Protect an operation of ``kind`` (``OPERATION_KINDS``) before it runs: snapshot ``entities`` (entity type,
    id), store ``media`` as objects, or make sure a recent point exists, as the settings require. Returns the
    operation (``status="protected"``; ``operation.objects`` maps asset keys to stored objects). Raises
    ``ProtectionBlocked`` when protection is required and can't be had (``override`` lets an admin proceed), or
    ``ProtectionPending`` when a point is being made first (retry with the job)."""
    info = registry.operation(kind)
    if origin not in registry.OPERATION_ORIGINS:
        raise ValueError(f"unknown operation origin {origin!r}")
    ents = _entities(entities)
    items = [_Media.parse(_described(db, m)) for m in media or []]
    fingerprint = _fingerprint(kind, ents, items)
    affected = _affected(ents, items, fingerprint)
    granted = _check_override(db, override, actor_id, origin)
    value, source = requirement(db, kind)
    affected["requirement_source"] = source
    row: dict[str, Any] = {"kind": kind, "requirement_value": value, "actor_id": actor_id, "origin": origin, "summary": summary,
           "affected": affected}  # fmt: skip
    if value == "off":
        affected["protection"] = "not_required"
        return _operation_row(db, status="running", **row)
    best_effort = value == "best_effort"
    needs_database = info.protects == "database"
    needs_rows = bool(ents) and info.protects in ("rows", "media")
    needs_revision = bool(ents) and info.protects == "revision"
    durable = bool(items) or needs_database
    failing = failing_policy(db, kind)

    if granted is not None and (not best_effort or failing is not None):
        # the administrator proceeds without the required protection; rows are still captured when they can be
        op = _operation_row(db, status="protecting", **row)
        _mark_overridden(db, op, granted, "An administrator chose to proceed without the required protection."
                         if failing is None else
                         f"An administrator chose to proceed while backups of “{failing.name}” are failing.")  # fmt: skip
        if needs_rows:
            _rows(db, op, ents, best_effort=True)
        return op

    if failing is not None:
        # nothing runs while the policy's latest backup failed, unless an override was granted on the blocked attempt
        blocked = _prior(db, kind, fingerprint, durable=False)
        reused = None if blocked is None else _reuse(db, blocked, items, row=row, needs_database=needs_database,
                                                     best_effort=best_effort)  # fmt: skip
        if reused is None:
            _block_new(row, _Unavailable(
                "policy_failing", f"The latest backup of “{failing.name}” failed; operations it protects wait until "
                "it has a successful backup again.", {"policy_id": str(failing.id), "policy_name": failing.name}))  # fmt: skip
        if needs_rows:
            _rows(db, reused, ents, best_effort=True)
        return reused

    prior = _prior(db, kind, fingerprint, durable=durable)
    if prior is not None:
        reused = _reuse(db, prior, items, row=row, needs_database=needs_database, best_effort=best_effort)
        if reused is not None:
            if needs_rows:
                _rows(db, reused, ents, best_effort=best_effort or reused.status == "overridden")
            return reused

    if not durable:
        op = _operation_row(db, status="protecting", **row)
        if needs_revision:
            try:
                with db.begin_nested():
                    op.affected = {**op.affected, "revisions": _capture_revisions(db, op, ents, actor_id, origin,
                                                                                    summary)}  # fmt: skip
                    db.flush()
            except Exception as exc:
                _not_protected(db, op, _Unavailable("revision_failed",
                                                    f"The revision couldn't be captured: {_message(exc)}"),
                               best_effort=best_effort)  # fmt: skip
        elif needs_rows:
            _rows(db, op, ents, best_effort=best_effort)
        if op.status == "protecting":
            _established(db, op)
        return op

    # files and points are committed on their own before the operation runs; rows are captured first, in the
    # caller's transaction, so a failure there stops the operation before anything is stored
    op_id = uuid.uuid4()
    snapshot: VaultSnapshot | None = None
    rows_problem: _Unavailable | None = None
    if needs_rows:
        try:
            snapshot = _take_rows(db, op_id, ents)
        except _Unavailable as exc:
            if not best_effort:
                _block_new(row, exc)
            rows_problem = exc
    in_request = origin == "request"
    small = len(items) <= REQUEST_MAX_FILES and sum(m.size or 0 for m in items) <= REQUEST_MAX_BYTES
    with _separate() as pdb:
        op = _operation_row(pdb, status="protecting", op_id=op_id, **row)
        problem: _Unavailable | None = None
        pending: VaultJob | None = None
        result: dict[str, Any] | None = None
        try:
            if needs_database:
                destination = operation_destination(pdb)
                point = _recent_database_point(pdb, destination)
                if point is not None:
                    op.point_id = point.id
                elif in_request:
                    pending = _start_database_point(pdb, op, destination, actor_id)
                else:
                    op.point_id = _make_database_point(pdb, op, destination, actor_id).id
            if items and pending is None and in_request and not small and best_effort:
                # best effort doesn't hold a request up: what fits the request's limits is protected now
                fits, rest = _fit(items)
                result = _protect_media(pdb, op, fits, best_effort=True, actor_id=actor_id)
                result["failed"] += len(rest)
                result["failures"] = (result["failures"] + [{"asset": m.asset_key, "reason": "request_limit"}
                                                            for m in rest])[:MAX_FAILURES]  # fmt: skip
            elif items and pending is None:
                if in_request and not small:
                    pending = jobs.create(pdb, "protect", origin="operation", actor_id=_visible_user(pdb, actor_id),
                                          operation_id=op.id, job_key=f"protect:{op.id}",
                                          params={"operation_id": str(op.id), "best_effort": best_effort,
                                                  "media": [m.ref() for m in items]})  # fmt: skip
                else:
                    result = _protect_media(pdb, op, items, best_effort=best_effort, actor_id=actor_id)
        except _Unavailable as exc:
            problem = exc
        except Exception as exc:  # anything else is a failure to protect, never a silent pass
            logger.warning("protection failed", extra={"kind": kind}, exc_info=True)
            problem = _Unavailable(
                "protection_failed", f"Protection couldn't be established: {_message(exc)}"
            )
        if problem is not None:
            pdb.rollback()  # nothing half-made stays referenced by the operation
            op = pdb.get(VaultOperation, op_id) or _operation_row(
                pdb, status="protecting", op_id=op_id, **row
            )
            if not best_effort:
                _record_block(pdb, op, problem)
                pdb.commit()
                _drop(db, snapshot)
                raise ProtectionBlocked(problem.message, operation_id=op_id, reason=problem.reason)
            op.status, op.error = "running", f"Not protected: {problem.message}"
            op.affected = {**(op.affected or {}), "protection": "failed", "reason": problem.reason}
        elif pending is not None:
            if pending.operation_id is None:
                pending.operation_id = op.id
            op.affected = {**(op.affected or {}), "protection": "pending"}
            pending_id = pending.id
            pdb.commit()
            _drop(db, snapshot)  # the request is sent again; the rows are captured then
            raise ProtectionPending("Sonara is protecting this first; it continues when that's done.",
                                    operation_id=op_id, job_id=pending_id)  # fmt: skip
        else:
            partial = bool(result and result["failed"]) or rows_problem is not None
            op.affected = {**(op.affected or {}), "protection": "partial" if partial else "established",
                           **({"result": result} if result is not None else {})}  # fmt: skip
            if result and result["failed"]:
                op.error = f"Not protected: {result['failed']} file(s) couldn't be stored."
            if rows_problem is not None:
                op.error = f"Not protected: {rows_problem.message}"
            op.status = "protected"
            from sonara.services.vault import alerts

            alerts.resolve(pdb, "protection_blocked", ("operation_kind", kind))
    found = db.get(VaultOperation, op_id, populate_existing=True)
    assert found is not None
    if snapshot is not None:
        _attach_rows(db, found, snapshot)
    return found


def _fit(items: list[_Media]) -> tuple[list[_Media], list[_Media]]:
    """The items that fit a request's limits (in order), and the rest."""
    fits: list[_Media] = []
    total = 0
    for n, item in enumerate(items):
        if len(fits) >= REQUEST_MAX_FILES or total + (item.size or 0) > REQUEST_MAX_BYTES:
            return fits, items[n:]
        fits.append(item)
        total += item.size or 0
    return fits, []


def _take_rows(db: Session, owner_id: uuid.UUID, entities: list[tuple[str, str]]) -> VaultSnapshot:
    """The rows' snapshot, stored in the caller's transaction (they are exactly what the operation is about to
    change). ``_Unavailable`` when they can't be captured."""
    from sonara.services.vault import rowgraph

    try:
        with db.begin_nested():
            return _snapshot_rows(db, owner_id, entities)
    except rowgraph.SnapshotTooLarge as exc:
        raise _Unavailable("too_many_rows", f"Too many rows would be captured: {_message(exc)}") from exc
    except Exception as exc:
        raise _Unavailable("snapshot_failed", f"The rows couldn't be captured: {_message(exc)}") from exc


def _attach_rows(db: Session, op: VaultOperation, snapshot: VaultSnapshot) -> None:
    op.snapshot_ids = [*(op.snapshot_ids or []), snapshot.id]
    op.affected = {**(op.affected or {}), "rows": snapshot.rows}
    db.flush()


def _drop(db: Session, snapshot: VaultSnapshot | None) -> None:
    if snapshot is None:
        return
    with contextlib.suppress(Exception), db.begin_nested():
        db.delete(snapshot)
        db.flush()


def _rows(db: Session, op: VaultOperation, entities: list[tuple[str, str]], *, best_effort: bool) -> None:
    try:
        snapshot = _take_rows(db, op.id, entities)
    except _Unavailable as exc:
        _not_protected(db, op, exc, best_effort=best_effort)
        return
    _attach_rows(db, op, snapshot)


def _established(db: Session, op: VaultOperation) -> None:
    op.status = "protected"
    if (op.affected or {}).get("protection") not in ("partial", "failed"):
        op.affected = {**(op.affected or {}), "protection": "established"}
    db.flush()


def _not_protected(db: Session, op: VaultOperation, problem: _Unavailable, *, best_effort: bool) -> None:
    """A protection step failed for an operation of the caller's transaction: recorded (best effort, or an
    override in force), else the operation is blocked."""
    if best_effort or op.status == "overridden":
        if op.status != "overridden":
            op.status = "running"
        op.error = f"Not protected: {problem.message}"
        op.affected = {**(op.affected or {}), "protection": "overridden" if op.status == "overridden" else "failed",
                       "reason": problem.reason}  # fmt: skip
        db.flush()
        return
    with (
        contextlib.suppress(Exception),
        db.begin_nested(),
    ):  # if the caller keeps its transaction, this attempt ended
        op.status, op.error, op.finished_at = "failed", f"Blocked: {problem.message}", utcnow()
        db.flush()
    _block_new({"kind": op.kind, "requirement_value": op.requirement, "actor_id": op.actor_id, "origin": op.origin,
                "summary": op.summary, "affected": dict(op.affected or {})}, problem)  # fmt: skip


def _block_new(row: dict[str, Any], problem: _Unavailable) -> NoReturn:
    """Record a blocked operation in a transaction of its own (the caller's rolls back) and raise."""
    with _separate() as pdb:
        blocked = _operation_row(pdb, status="protecting", **row)
        blocked_id = blocked.id
        _record_block(pdb, blocked, problem)
    raise ProtectionBlocked(
        problem.message, operation_id=blocked_id, reason=problem.reason, extra=problem.details
    )


def _record_block(pdb: Session, op: VaultOperation, problem: _Unavailable) -> None:
    from sonara.services.vault import alerts, events

    op.status, op.error, op.finished_at = "blocked", problem.message, utcnow()
    op.affected = {
        **(op.affected or {}),
        "protection": "blocked",
        "reason": problem.reason,
        **problem.details,
    }
    pdb.flush()
    label = registry.OPERATIONS[op.kind].label
    alerts.open_alert(pdb, "protection_blocked", ("operation_kind", op.kind),
                      events.scrub(f"{label} was stopped: {problem.message}"),
                      details={"operation_id": op.id, "reason": problem.reason, **problem.details})  # fmt: skip
    events.emit(pdb, "vault.protection_blocked", {
        "operation_id": op.id, "kind": op.kind, "requirement": op.requirement, "reason": problem.reason,
        "origin": op.origin, "actor_id": op.actor_id, "summary": op.summary})  # fmt: skip
    events.notify_admins(pdb, f"{label} was stopped by protection", problem.message, severity="warning",
                         data={"event": "vault.protection_blocked", "operation_id": op.id, "kind": op.kind,
                               "reason": problem.reason},
                         group_key=f"vault-blocked:{op.kind}")  # fmt: skip


def _mark_overridden(db: Session, op: VaultOperation, granted: dict[str, Any], message: str) -> None:
    from sonara.services import audit

    op.status, op.override = "overridden", granted
    op.error = message
    op.affected = {**(op.affected or {}), "protection": "overridden"}
    op.finished_at = None
    db.flush()
    actor = db.get(User, uuid.UUID(granted["by"])) if granted.get("by") else None
    audit.record(db, "vault.operation.override", actor=actor, target_type="vault_operation", target_id=op.id,
                 details={"kind": op.kind, "reason": granted.get("reason")})  # fmt: skip


def _reuse(db: Session, prior: VaultOperation, items: list[_Media], *, row: dict[str, Any], needs_database: bool,
           best_effort: bool) -> VaultOperation | None:  # fmt: skip
    """What an earlier attempt of the same request left: pending → ``ProtectionPending`` again; its job finished →
    the operation is protected; blocked with an override granted since → proceed overridden. None: start afresh."""
    if prior.status == "blocked":
        grant = prior.override or {}
        until = grant.get("granted_until")
        if grant and until and datetime.fromisoformat(until) > utcnow():
            prior.status, prior.finished_at = "overridden", None
            prior.affected = {**(prior.affected or {}), "protection": "overridden"}
            db.flush()
            return prior
        return None
    if prior.status == "protecting":
        job = _active_job(db, prior.id)
        if job is not None:
            raise ProtectionPending("Sonara is still protecting this; it continues when that's done.",
                                    operation_id=prior.id, job_id=job.id)  # fmt: skip
        last = _last_job(db, prior.id)
        if last is None:
            return None
        if last.status != "completed":
            message = "The protection couldn't be completed" + (f": {last.error}" if last.error else ".")
            with _separate() as pdb:
                earlier = pdb.get(VaultOperation, prior.id)
                if earlier is not None and earlier.status == "protecting":
                    if best_effort:
                        earlier.status, earlier.error, earlier.finished_at = "failed", message, utcnow()
                    else:
                        _record_block(pdb, earlier, _Unavailable("protection_failed", message))
            if not best_effort:
                raise ProtectionBlocked(message, operation_id=prior.id, reason="protection_failed")
            op = _operation_row(db, status="running", **row)
            op.error = f"Not protected: {message}"
            op.affected = {**op.affected, "protection": "failed", "reason": "protection_failed"}
            db.flush()
            return op
        if needs_database and prior.point_id is None:
            point = db.scalar(select(VaultRecoveryPoint).where(VaultRecoveryPoint.operation_id == prior.id,
                                                               VaultRecoveryPoint.status == "complete")
                              .limit(1))  # fmt: skip
            if point is None:
                return None
            prior.point_id = point.id
        prior.status = "protected"
        if (prior.affected or {}).get("protection") in (None, "pending"):
            prior.affected = {**(prior.affected or {}), "protection": "established"}
        db.flush()
        return prior
    if prior.status == "protected" and all(_unchanged(prior, m) for m in items):
        return prior
    return None


def _make_database_point(pdb: Session, op: VaultOperation, destination: VaultDestination,
                         actor_id: uuid.UUID | None) -> VaultRecoveryPoint:  # fmt: skip
    from sonara.services.vault import engine

    pdb.commit()  # the point reads the committed database, and the operation row must exist for it
    try:
        point = engine.create_point_sync(pdb, kind="operation", categories=list(DATABASE_CATEGORIES),
                                         destination_ids=[destination.id], origin="operation",
                                         actor_id=_visible_user(pdb, actor_id), operation_id=op.id)  # fmt: skip
    except NotImplementedError as exc:
        raise _Unavailable("engine_unavailable", "Recovery points can't be made by this version.") from exc
    except SonaraError as exc:
        raise _Unavailable("point_failed", f"The recovery point couldn't be made: {exc.message}") from exc
    if point.status != "complete":
        raise _Unavailable("point_failed", "The recovery point couldn't be completed.")
    return point


def _start_database_point(pdb: Session, op: VaultOperation, destination: VaultDestination,
                          actor_id: uuid.UUID | None) -> VaultJob:  # fmt: skip
    from sonara.services.vault import engine

    pdb.flush()
    try:
        return engine.create_point(pdb, policy_id=None, kind="operation", categories=list(DATABASE_CATEGORIES),
                                   destination_ids=[destination.id], origin="operation",
                                   actor_id=_visible_user(pdb, actor_id), operation_id=op.id,
                                   note=op.summary[:200] if op.summary else None)  # fmt: skip
    except NotImplementedError as exc:
        raise _Unavailable("engine_unavailable", "Recovery points can't be made by this version.") from exc
    except SonaraError as exc:
        raise _Unavailable("point_failed", f"The recovery point couldn't be started: {exc.message}") from exc


# --- the protect job ----------------------------------------------------------------------------------------------


def _protect_job(ctx: Any) -> dict[str, Any]:
    """A ``protect`` job: store a large request's files (the request is sent again once it is done)."""
    params = ctx.params
    op = ctx.db.get(VaultOperation, uuid.UUID(str(params.get("operation_id"))))
    if op is None:
        ctx.fail("The operation is gone.")
    items = [_Media.parse(m) for m in params.get("media") or []]
    best_effort = bool(params.get("best_effort"))
    try:
        result = _protect_media(ctx.db, op, items, best_effort=best_effort, actor_id=op.actor_id)
    except _Unavailable as exc:
        ctx.db.rollback()
        op = ctx.db.get(VaultOperation, uuid.UUID(str(params.get("operation_id"))))
        if op is not None and op.status == "protecting":
            _record_block(ctx.db, op, exc)
            ctx.db.commit()
        ctx.fail(exc.message)
    if result["failed"]:
        op.affected = {**(op.affected or {}), "protection": "partial", "result": result}
        op.error = f"{result['failed']} file(s) couldn't be protected."
    else:
        op.affected = {**(op.affected or {}), "protection": "established", "result": result}
    op.status = "protected"
    from sonara.services.vault import alerts

    alerts.resolve(ctx.db, "protection_blocked", ("operation_kind", op.kind))
    return {k: v for k, v in result.items() if k != "failures"}


jobs.register("protect", _protect_job)


# --- finishing ----------------------------------------------------------------------------------------------------


def finish(db: Session, operation_id: uuid.UUID, *, status: str, error: str | None = None) -> None:
    """Record how the protected operation ended (``completed`` or ``failed``) and publish it."""
    from sonara.services.vault import events

    if status not in ("completed", "failed"):
        raise ValueError("an operation ends completed or failed")
    op = db.get(VaultOperation, operation_id)
    if op is None or op.status in ("completed", "failed", "rolled_back", "blocked"):
        return
    op.status, op.finished_at = status, utcnow()
    if error:
        op.error = events.scrub(error)[:1000]
    db.flush()


@contextlib.contextmanager
def protected(db: Session, kind: str, **kwargs: Any) -> Iterator[VaultOperation]:
    """``guard`` … the operation … ``finish``: completed when the block ends normally, failed when it raises (the
    exception goes on)."""
    op = guard(db, kind, **kwargs)
    try:
        yield op
    except BaseException as exc:
        with contextlib.suppress(Exception):
            finish(db, op.id, status="failed", error=_message(exc))
        raise
    finish(db, op.id, status="completed")


def stale(db: Session) -> dict[str, Any]:
    """Maintenance: operations that never said how they ended (their transaction rolled back after the protection
    was committed, or a worker died) are marked failed."""
    now = utcnow()
    rows = list(db.scalars(select(VaultOperation).where(
        VaultOperation.status.in_(("protecting", "protected", "running", "overridden")),
        VaultOperation.created_at < now - STALE_AFTER).limit(5000)))  # fmt: skip
    marked = 0
    for op in rows:
        if op.kind == "migration.import" and op.created_at >= now - STALE_AFTER_LONG:
            continue
        if _active_job(db, op.id) is not None:
            continue
        op.status, op.finished_at = "failed", now
        op.error = (
            op.error or "Sonara has no record of how this operation ended (it was interrupted or undone)."
        )
        marked += 1
    db.flush()
    return {"marked_failed": marked}


# --- overrides ----------------------------------------------------------------------------------------------------


def grant_override(db: Session, op: VaultOperation, *, actor: User, reason: str) -> VaultOperation:
    """Let a blocked operation proceed without its protection when it is sent again within
    :data:`OVERRIDE_WINDOW` (``vault.manage``; audited)."""
    from sonara.services import audit

    if not actor.has_permission("vault.manage"):
        raise Forbidden("Only someone with vault.manage may proceed without the required protection.")
    if op.status != "blocked":
        raise Conflict("Only a blocked operation can be overridden.", details={"status": op.status})
    reason = reason.strip()
    if not reason:
        raise BadRequest("Give a reason for proceeding without protection.")
    now = utcnow()
    op.override = {"reason": reason[:500], "by": str(actor.id), "at": now.isoformat(),
                   "granted_until": (now + OVERRIDE_WINDOW).isoformat()}  # fmt: skip
    db.flush()
    audit.record(db, "vault.operation.override", actor=actor, target_type="vault_operation", target_id=op.id,
                 details={"kind": op.kind, "reason": reason[:500]})  # fmt: skip
    return op


# --- rollback -----------------------------------------------------------------------------------------------------


def _snapshots(db: Session, op: VaultOperation) -> list[VaultSnapshot]:
    ids = list(op.snapshot_ids or [])
    if not ids:
        return []
    return list(
        db.scalars(select(VaultSnapshot).where(VaultSnapshot.id.in_(ids)).order_by(VaultSnapshot.created_at))
    )


def _files(db: Session, op: VaultOperation) -> list[dict[str, Any]]:
    """The files list of the operation's point (from the destination, verified)."""
    from sonara.services.vault import keys, repository
    from sonara.services.vault.store import open_store

    if op.point_id is None:
        return []
    point = db.get(VaultRecoveryPoint, op.point_id)
    if point is None or point.kind != "operation" or point.operation_id != op.id:
        return []
    copy = db.scalar(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id,
                                                  VaultPointCopy.state.in_(("stored", "verified"))).limit(1))  # fmt: skip
    if copy is None:
        return []
    destination = db.get(VaultDestination, copy.destination_id)
    assert destination is not None
    store = open_store(db, destination)
    encryption = keys.encryption_for(db, destination, reading=True)
    manifest = repository.read_point_manifest(store, point.id, encryption)
    files = manifest.get("files") or {}
    if not files.get("object"):
        return []
    listing = repository.cached_jsonl(store, destination.id, files["object"], encryption,
                                      plaintext_sha256=bytes.fromhex(files["sha256"]) if files.get("sha256") else None)  # fmt: skip
    return [dict(e, destination_id=str(destination.id)) for e in repository.read_jsonl(listing)]


def _target(db: Session, entry: dict[str, Any]) -> tuple[str, Any]:
    """Where a file goes back: ("local", Path) | ("location", (location, key)) | ("read_only", None) |
    ("unknown", None)."""
    from sonara.core.paths import safe_join
    from sonara.models import LibraryRoot, StorageLocation
    from sonara.services.storage import media as storage_media

    if entry.get("t") == "file":
        try:
            return "local", path_of(str(entry.get("path")))
        except ValueError:
            return "unknown", None
    if entry.get("root"):
        root = db.get(LibraryRoot, uuid.UUID(str(entry["root"])))
        if root is None:
            return "unknown", None
        if root.read_only:
            return "read_only", None
        if storage_media.is_remote_root(root):
            location = db.get(StorageLocation, root.storage_location_id)
            return ("location", (location, str(entry["path"]))) if location is not None else ("unknown", None)
        return "local", safe_join(Path(root.path), str(entry["path"]))
    if entry.get("location"):
        location = db.get(StorageLocation, uuid.UUID(str(entry["location"])))
        if location is None:
            return "unknown", None
        if location.mode != "read_write":
            return "read_only", None
        return "location", (location, str(entry["path"]))
    return "unknown", None


def _file_state(db: Session, entry: dict[str, Any]) -> str:
    """``restorable`` (nothing there), ``present`` (the same bytes are already back), ``occupied`` (another file:
    it comes back under a numbered name), ``read_only``, ``unknown`` (its library or location is gone)."""
    from sonara.services.storage import registry as storage_registry
    from sonara.services.storage.base import ObjectNotFound

    where, target = _target(db, entry)
    if where in ("read_only", "unknown"):
        return where
    if where == "local":
        assert isinstance(target, Path)
        if not target.exists():
            return "restorable"
        if target.stat().st_size == entry.get("size") and _sha_hex(target) == entry.get("sha256"):
            return "present"
        return "occupied"
    location, key = target
    try:
        info = storage_registry.adapter_for(db, location).head(key)
    except ObjectNotFound:
        return "restorable"
    except Exception:
        return "unknown"
    return "present" if info.size == entry.get("size") else "occupied"


def _sha_hex(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def rollback_preview(db: Session, op: VaultOperation) -> dict[str, Any]:
    """What :func:`rollback` would put back: rows per table and conflicts (rows that exist again are left as they
    are), and each file's state."""
    from sonara.services.vault import rowgraph

    rows: dict[str, int] = {}
    conflicts = 0
    problems: list[str] = []
    for row in _snapshots(db, op):
        try:
            snapshot = rowgraph.load(row)
            result = rowgraph.restore(db, snapshot, mode="same_ids", conflicts="report")
        except rowgraph.RowgraphError as exc:
            problems.append(str(exc))
            continue
        for table, n in snapshot.counts().items():
            rows[table] = rows.get(table, 0) + n
        conflicts += len(result.conflicts)
    try:
        files = _files(db, op)
    except Exception as exc:
        files = []
        problems.append(f"The protected files can't be read: {_message(exc)}")
    states: dict[str, int] = {}
    samples: list[dict[str, Any]] = []
    for entry in files:
        state = _file_state(db, entry)
        states[state] = states.get(state, 0) + 1
        if len(samples) < MAX_SAMPLES:
            samples.append({"type": entry.get("t"), "id": entry.get("id"), "track_id": entry.get("track"),
                            "size": entry.get("size"), "state": state})  # fmt: skip
    notes = []
    if op.kind == "quality.replace":
        notes.append("Replaced files that Sonara Quality backed up come back through Quality's restore.")
    if op.kind == "inbox.rollback":
        notes.append("Files the inbox moved back stay where they are; only the library's records come back.")
    possible = bool(rows) or any(states.get(s) for s in ("restorable", "occupied"))
    return {"operation_id": op.id, "kind": op.kind, "status": op.status, "rows": rows, "row_conflicts": conflicts,
            "files": {"total": len(files), "states": states, "samples": samples,
                      "bytes": sum(int(e.get("size") or 0) for e in files)},
            "possible": possible and op.status not in ("rolled_back",), "problems": problems,
            "notes": notes}  # fmt: skip


def rollback(db: Session, op: VaultOperation, *, actor: User) -> dict[str, Any]:
    """Put the operation's rows back (same ids; rows that exist again are kept) and its files (from their objects,
    verified; a file now in their place keeps it and the copy gets a numbered name; read-only places are never
    written). Large file sets run as a ``rollback`` job (``{"job": …}``)."""
    from sonara.services import audit
    from sonara.services.vault import rowgraph

    if not actor.has_permission("vault.restore"):
        raise Forbidden(
            "Rolling back an operation needs vault.restore.", details={"missing": ["vault.restore"]}
        )
    if op.status == "rolled_back":
        raise Conflict("This operation was already rolled back.")
    if op.status in ("protecting", "blocked"):
        raise Conflict("Nothing was changed by this operation.", details={"status": op.status})
    restored_rows: dict[str, int] = {}
    for row in _snapshots(db, op):
        try:
            result = rowgraph.restore(db, rowgraph.load(row), mode="same_ids", conflicts="skip")
        except rowgraph.RowgraphError as exc:
            raise Conflict(f"The rows couldn't be put back: {exc}") from exc
        for table, n in result.inserted.items():
            restored_rows[table] = restored_rows.get(table, 0) + n
    files = _files(db, op)
    audit.record(db, "vault.operation.rollback", actor=actor, target_type="vault_operation", target_id=op.id,
                 details={"kind": op.kind, "rows": sum(restored_rows.values()), "files": len(files)})  # fmt: skip
    if restored_rows:
        _after_rows(db, op)
    size = sum(int(e.get("size") or 0) for e in files)
    if len(files) > ROLLBACK_INLINE_FILES or size > ROLLBACK_INLINE_BYTES:
        job = jobs.create(db, "rollback", origin="manual", actor_id=actor.id, operation_id=op.id,
                          job_key=f"rollback:{op.id}", params={"operation_id": str(op.id)})  # fmt: skip
        return {"rows": restored_rows, "files": None, "job": job}
    outcome = _restore_files(db, files)
    _settle_rollback(db, op, outcome)
    return {"rows": restored_rows, "files": outcome, "job": None}


def _after_rows(db: Session, op: VaultOperation) -> None:
    """Rows came back: availability and the smart playlists follow."""
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.library.catalog import refresh_availability

    tracks = [uuid.UUID(t) for t in (op.affected or {}).get("samples", {}).get("track", [])]
    if tracks:
        with contextlib.suppress(Exception):
            refresh_availability(db, tracks)
    mark_dirty(db)


def _restore_files(db: Session, files: list[dict[str, Any]]) -> dict[str, Any]:
    from sonara.services.vault import keys, paths, repository
    from sonara.services.vault.store import open_store

    counts = {"restored": 0, "present": 0, "renamed": 0, "skipped": 0, "failed": 0}
    problems: list[dict[str, str]] = []
    stores: dict[str, tuple[Any, Any]] = {}
    with paths.scratch("rollback") as work:
        work = Path(work)
        for entry in files:
            state = _file_state(db, entry)
            if state == "present":
                counts["present"] += 1
                continue
            if state in ("read_only", "unknown"):
                counts["skipped"] += 1
                problems.append({"id": str(entry.get("id")), "reason": state})
                continue
            destination_id = str(entry["destination_id"])
            if destination_id not in stores:
                destination = db.get(VaultDestination, uuid.UUID(destination_id))
                assert destination is not None
                stores[destination_id] = (open_store(db, destination), keys.encryption_for(db, destination,
                                                                                           reading=True))  # fmt: skip
            store, encryption = stores[destination_id]
            staged = work / f"file-{uuid.uuid4().hex}"
            try:
                repository.get_object(store, str(entry["obj"]), staged, encryption,
                                      plaintext_sha256=bytes.fromhex(str(entry["sha256"])),
                                      plaintext_size=int(entry["size"]))  # fmt: skip
                renamed = _place(db, entry, staged, occupied=state == "occupied")
                counts["renamed" if renamed else "restored"] += 1
            except Exception as exc:
                counts["failed"] += 1
                problems.append({"id": str(entry.get("id")), "reason": _message(exc)})
            finally:
                staged.unlink(missing_ok=True)
    return {**counts, "problems": problems[:MAX_FAILURES]}


def _place(db: Session, entry: dict[str, Any], staged: Path, *, occupied: bool) -> bool:
    """Write a verified file to where it was (a numbered name when another file is there now). True: renamed."""
    import shutil

    from sonara.services.storage import objects

    where, target = _target(db, entry)
    if where == "local":
        assert isinstance(target, Path)
        final = _free_path(target) if occupied else target
        final.parent.mkdir(parents=True, exist_ok=True)
        partial = final.with_name(f".{final.name}.{uuid.uuid4().hex}.partial")
        shutil.copyfile(staged, partial)
        if _sha_hex(partial) != entry.get("sha256"):
            partial.unlink(missing_ok=True)
            raise Conflict("The restored file didn't match its checksum.")
        os.replace(partial, final)
        return bool(final != target)
    location, key = target
    final_key = _free_key(key) if occupied else key
    objects.put_file(
        db, location, final_key, staged, sha256=bytes.fromhex(str(entry["sha256"])), if_none_match=True
    )
    return bool(final_key != key)


def _free_path(path: Path) -> Path:
    for n in range(2, 1000):
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise Conflict("No free name was found for the restored file.")


def _free_key(key: str) -> str:
    pure = PurePosixPath(key)
    return str(pure.with_name(f"{pure.stem} (restored {uuid.uuid4().hex[:6]}){pure.suffix}"))


def _settle_rollback(db: Session, op: VaultOperation, outcome: dict[str, Any]) -> None:
    if outcome.get("failed") or outcome.get("skipped"):
        op.error = f"Rolled back partly: {outcome.get('failed', 0)} file(s) failed, {outcome.get('skipped', 0)} " \
                   "couldn't be written back."  # fmt: skip
    else:
        op.status = "rolled_back"
        op.finished_at = op.finished_at or utcnow()
    op.affected = {**(op.affected or {}), "rollback": {k: v for k, v in outcome.items() if k != "problems"}}
    db.flush()


def _rollback_job(ctx: Any) -> dict[str, Any]:
    op = ctx.db.get(VaultOperation, uuid.UUID(str(ctx.params.get("operation_id"))))
    if op is None:
        ctx.fail("The operation is gone.")
    outcome = _restore_files(ctx.db, _files(ctx.db, op))
    _settle_rollback(ctx.db, op, outcome)
    return {k: v for k, v in outcome.items() if k != "problems"}


jobs.register("rollback", _rollback_job)


def _register_maintenance() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("protection.stale", stale, order=60)


_register_maintenance()


def fail_quietly(op_id: uuid.UUID | None, message: str) -> None:
    """Mark an operation failed in a transaction of its own (the caller's is rolling back)."""
    if op_id is None:
        return
    with contextlib.suppress(Exception), _separate() as pdb:
        op = pdb.get(VaultOperation, op_id)
        if op is not None and op.status in ("protecting", "protected", "running", "overridden"):
            from sonara.services.vault import events

            op.status, op.finished_at, op.error = "failed", utcnow(), events.scrub(message)[:1000]


def _never(*_: Any) -> NoReturn:  # pragma: no cover - keeps mypy honest about unreachable helpers
    raise AssertionError
