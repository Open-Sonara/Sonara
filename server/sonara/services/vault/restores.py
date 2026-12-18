"""Selective and full restores (owner: restore builder, decisions §10, §11): the preview (what would change, conflicts),
then the ``restore`` job (staging database, rowgraph into live with the conflict policy, media from objects, a
``restore_safety`` snapshot of everything it overwrites), and undoing a restore from those snapshots.

A preview is a ``vault_restores`` row (``state="preview"``) whose ``preview`` is worked out by a ``restore`` job
(``params.phase="preview"``: the point's index and, for database entities, its staging database), so nothing heavy
runs in a request; it expires an hour after it is ready. :func:`start` turns it into a run (``phase="apply"``):
entity by entity, each in its own transaction and checkpointed, so a restart resumes and a cancel leaves whole
entities only. The run ends with ``deletions.reapply(since=<point time>)``: what was permanently deleted after the
point stays deleted.

Selection: ``{"items": [{"type", "id"}], "options": {"include_tracks": bool}}`` with types from
``restore_apply.SPECS`` (``recording``, ``album``, ``playlist``, ``playlist_folder``, ``collection``,
``quality_profile``, ``collection_profile``, ``workflow``, ``blend``, ``settings`` (id: the settings group),
``audio_file``).
Target: ``{"library_root_id": …}`` puts restored media into that library instead of the original one.

Permissions are checked when the preview is made, when it is worked out (per entity: owners from the point) and
again when it is applied: personal entities (playlists, folders, collections, workflows, Blends) need ``vault.use`` and to be
the owner (or ``vault.manage``); library entities (recordings, albums, profiles, media) ``vault.restore``;
settings ``vault.manage``.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound, SonaraError
from sonara.core.pagination import encode_cursor
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    LibraryRoot,
    User,
    VaultJob,
    VaultRecoveryPoint,
    VaultRestore,
    VaultSnapshot,
)
from sonara.services.vault import events, jobs, registry, restore_apply, restore_index, restore_points
from sonara.services.vault.restore_apply import SPECS, UNSUPPORTED, Plan, Spec

logger = logging.getLogger("sonara.vault.restore")

__all__ = ["cancel", "get", "list_restores", "preview", "restore_out", "start", "undo"]

PREVIEW_TTL = timedelta(hours=1)
MAX_ITEMS = 500
ACTIONS = {"missing_only": "skip", "keep_current": "add_missing_rows", "merge": "merge", "use_backup": "replace",
           "copy": "copy", "ask": "ask"}  # fmt: skip
NOT_COPYABLE = "It can't be copied: the people in it agreed to take part in this one only."
_SCRUBBED = ("***", "[redacted]", "<redacted>", "redacted", "[scrubbed]", "<secret>")
SETTINGS_REFUSED = ("service_keys", "vault_recovery", "setup", "instance", "update_state")


# --- permissions ---------------------------------------------------------------------------------------------------


def _codes(user: User) -> set[str]:
    return set(user.permission_codes)


def _manager(user: User) -> bool:
    return "vault.manage" in _codes(user)


def _restorer(user: User) -> bool:
    return bool({"vault.manage", "vault.restore"} & _codes(user))


def _may_type(user: User, spec: Spec) -> bool:
    if spec.scope == "config":
        return _manager(user)
    if spec.scope in ("library", "media"):
        return _restorer(user)
    return "vault.use" in _codes(user)


def _visible(db: Session, user: User, restore_id: uuid.UUID) -> VaultRestore:
    """One's own, or anyone's with ``vault.manage``, except a restore of a Blend: who started it runs the Blend, and may
    take part in it without their name."""
    restore = db.get(VaultRestore, restore_id)
    if restore is None:
        raise NotFound("Restore not found.")
    about_blend = any(i.get("type") == "blend" for i in (restore.selection or {}).get("items") or [])
    if restore.requested_by_id != user.id and (about_blend or not _manager(user)):
        raise NotFound("Restore not found.")
    return restore


# --- preview -------------------------------------------------------------------------------------------------------


def _selection(raw: dict[str, Any], user: User) -> dict[str, Any]:
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list) or not items:
        raise BadRequest("Select at least one thing to restore.")
    if len(items) > MAX_ITEMS:
        raise BadRequest(f"Select at most {MAX_ITEMS} things per restore.")
    clean: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("type"), str)
            or item.get("id") in (None, "")
        ):
            raise BadRequest("Each selected item needs a type and an id.")
        kind, entity_id = item["type"], str(item["id"])[:200]
        if kind not in SPECS and kind not in UNSUPPORTED:
            raise BadRequest("Unknown type.", details={"type": kind, "types": [*SPECS, *UNSUPPORTED]})
        if kind in SPECS:
            spec = SPECS[kind]
            if spec.scope != "config":
                try:
                    entity_id = str(uuid.UUID(entity_id))
                except ValueError:
                    raise BadRequest("Invalid id.", details={"type": kind}) from None
            if not _may_type(user, spec):
                raise Forbidden("You don't have permission to restore this.", details={"type": kind})
        key = f"{kind}:{entity_id}"
        if key not in seen:
            seen.add(key)
            clean.append({"type": kind, "id": entity_id})
    found = raw.get("options")
    options: dict[str, Any] = found if isinstance(found, dict) else {}
    return {"items": clean, "options": {"include_tracks": bool(options.get("include_tracks"))}}


def _target(db: Session, user: User, raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {}
    if set(raw) - {"library_root_id"}:
        raise BadRequest("A restore can only be pointed at another library (library_root_id).")
    if not _restorer(user):
        raise Forbidden("You don't have permission to restore into another library.")
    try:
        root_id = uuid.UUID(str(raw.get("library_root_id")))
    except ValueError:
        raise BadRequest("Invalid library.") from None
    root = db.get(LibraryRoot, root_id)
    if root is None:
        raise NotFound("Library not found.")
    if root.read_only or not root.enabled:
        raise Conflict("That library is read-only or disabled, so nothing can be restored into it.",
                       details={"reason": "read_only_root"})  # fmt: skip
    return {"library_root_id": str(root.id)}


def preview(
    db: Session,
    *,
    actor: User,
    point_id: uuid.UUID | None,
    source: str,
    selection: dict[str, Any],
    conflict_policy: str,
    target: dict[str, Any] | None = None,
) -> VaultRestore:
    """Create a ``vault_restores`` row (``state="preview"``) for ``selection`` from ``source`` (``RESTORE_SOURCES``:
    ``point``, ``revision``, ``recycle_bin``) and work out its preview; ``conflict_policy`` is one of
    ``CONFLICT_POLICIES``; ``target`` names somewhere other than the original (a library root, a user). Permission
    checks per selected entity happen here."""
    if source not in registry.RESTORE_SOURCES:
        raise BadRequest("Unknown restore source.")
    if source != "point":
        raise BadRequest("Revisions and recycle bin entries are restored from their own pages.",
                         details={"reason": "source_not_supported"})  # fmt: skip
    if conflict_policy not in registry.CONFLICT_POLICIES:
        raise BadRequest("Unknown conflict policy.", details={"policies": list(registry.CONFLICT_POLICIES)})
    if point_id is None:
        raise BadRequest("Pick a recovery point.")
    point = restore_points.get_point(db, point_id)
    clean = _selection(selection, actor)
    restore = VaultRestore(kind="selective", state="preview", point_id=point.id, source=source, selection=clean,
                           conflict_policy=conflict_policy, target=_target(db, actor, target),
                           preview={"state": "preparing"}, requested_by_id=actor.id,
                           expires_at=utcnow() + PREVIEW_TTL * 6)  # fmt: skip
    db.add(restore)
    db.flush()
    job, _ = jobs.create_or_get(db, "restore", job_key=f"restore-preview:{restore.id}", origin="manual",
                                actor_id=actor.id, point_id=point.id, restore_id=restore.id,
                                params={"phase": "preview"})  # fmt: skip
    restore.job_id = job.id
    db.flush()
    _publish(db, restore)
    return restore


def _owner_ok(user: User, spec: Spec, owner: str | None) -> bool:
    if spec.scope != "personal" or _manager(user):
        return True
    if owner is None:  # a library-wide collection; a Blend nobody runs
        return _restorer(user) and spec.owner_sql is None
    return owner == str(user.id)


def _user_exists(db: Session, user_id: str) -> bool:
    return (
        db.execute(text("SELECT 1 FROM users WHERE id = CAST(:u AS uuid)"), {"u": user_id}).scalar()
        is not None
    )


def _deleted_for_good(db: Session, owner_id: str | None, row: dict[str, Any]) -> bool:
    """Whether its owner deleted all their dashboards and reports after this one was made (Phase 43)."""
    from sonara.services.insights import vault as insights_vault

    made = datetime.fromisoformat(str(row["created_at"]))
    return any(owner == owner_id and made <= at for owner, at in insights_vault.deleted_setups(db))


def plan_entity(db: Session, stage: Connection | None, user: User, item: dict[str, str], *, details: bool,
                hidden: dict[str, set[str]] | None = None) -> Plan:  # fmt: skip
    """What restoring one selected database entity would do now (status, live match, rows, dependencies)."""
    kind, entity_id = item["type"], item["id"]
    plan = Plan(key=f"{kind}:{entity_id}", type=kind, id=entity_id)
    spec = SPECS[kind]
    if stage is None:
        plan.status, plan.reason = (
            "unsupported",
            "Restoring this needs a staging database, which isn't available.",
        )
        return plan
    row = restore_apply._row(stage, spec.table, entity_id)
    if row is None:
        plan.status, plan.reason = "not_in_point", "It isn't in this recovery point."
        return plan
    plan.label = str(row.get(spec.label_column) or "")[:300]
    plan.owner_id = restore_apply.owner_of(stage, spec, row)
    if spec.owner_sql is not None and restore_apply._exists(db, spec.table, entity_id):
        plan.owner_id = restore_apply.owner_of(db, spec, row)  # a Blend may have been handed over since
    if hidden and (entity_id in hidden.get(spec.entity_type, set()) or f"{spec.entity_type}:{entity_id}"
                   in hidden.get(spec.entity_type, set()) or (plan.owner_id and plan.owner_id in hidden.get("user", set()))):  # fmt: skip
        plan.status, plan.reason = "not_in_point", "It was permanently deleted after this recovery point."
        return plan
    if spec.type in ("insights_dashboard", "insights_report") and _deleted_for_good(db, plan.owner_id, row):
        plan.status, plan.reason = "not_in_point", "It was permanently deleted after this recovery point."
        return plan
    if not _owner_ok(user, spec, plan.owner_id):
        plan.status, plan.reason, plan.label = "forbidden", "You can only restore your own.", ""
        return plan
    if plan.owner_id is not None and not _user_exists(db, plan.owner_id):
        plan.status, plan.reason = "owner_gone", "Its owner no longer exists."
        return plan
    if restore_apply._exists(db, spec.table, entity_id):
        plan.status, plan.live_id = "exists", entity_id
    elif kind == "recording":
        sha = stage.execute(text("SELECT encode(content_hash, 'hex') FROM audio_files WHERE track_id = CAST(:t AS uuid) "
                                 "AND content_hash IS NOT NULL LIMIT 1"), {"t": entity_id}).scalar()  # fmt: skip
        live_id, match = restore_apply.match_recording(db, stage, entity_id, sha)
        if live_id is not None:
            plan.status, plan.live_id, plan.match = "matches", live_id, match
    elif kind == "album":
        artist = str(row["album_artist_id"]) if row.get("album_artist_id") else None
        if artist and not restore_apply._exists(db, "artists", artist):
            artist_row = restore_apply._row(stage, "artists", artist)
            artist = restore_apply._match_artist(db, artist_row) if artist_row else None
        found = restore_apply._match_album(db, row, artist)
        if found is not None:
            plan.status, plan.live_id, plan.match = "matches", found, {"method": "metadata"}
    if details:
        snap = restore_apply.capture(stage, spec, entity_id)
        restore_apply.with_dependencies(db, stage, restore_apply.schema(db), spec, snap, plan)
        plan.rows = restore_apply.row_counts(spec, snap)
        if kind == "playlist":
            track_ids = {str(r["track_id"]) for r in snap.rows("playlist_entries") if r.get("track_id")}
            missing = [t for t in sorted(track_ids) if not restore_apply._exists(db, "tracks", t)]
            if missing:
                plan.dependencies.append({"type": "recording", "status": "missing", "count": len(missing),
                                          "ids": missing[:MAX_ITEMS]})  # fmt: skip
    return plan


def _media_plan(db: Session, conn: Any, audio_ids: list[tuple[str, bytes | None, bool]]) -> dict[str, Any]:
    """Media a plan would download: per audio file, whether the point holds it and its object can be read."""
    from sonara.services.vault import restore_media

    files = available = 0
    size = 0
    reasons: dict[str, int] = {}
    for audio_id, sha, present in audio_ids:
        if present:
            continue
        files += 1
        entry = restore_media.find_entry(conn, audio_id, sha) if conn is not None else None
        reason = "not_in_point" if entry is None else restore_media.available(db, entry)
        if reason is None and entry is not None:
            available += 1
            size += int(entry["size"] or 0)
        elif reason is not None:
            reasons[reason] = reasons.get(reason, 0) + 1
    out: dict[str, Any] = {"files": files, "available": available, "bytes": size}
    if reasons:
        out["unavailable"] = reasons
        out["reconcile"] = restore_media.RECONCILE_LINK
    return out


def _compute_preview(ctx: jobs.JobContext, restore: VaultRestore, actor: User) -> dict[str, Any]:
    from sonara.services.vault import deletions, restore_staging

    db = ctx.db
    point = restore_points.get_point(db, restore.point_id) if restore.point_id else None
    if point is None:
        raise NotFound("Recovery point not found.")
    items = list((restore.selection or {}).get("items") or [])
    options = (restore.selection or {}).get("options") or {}
    needs_stage = any(i["type"] in restore_apply.DB_TYPES for i in items)
    plans: list[Plan] = []
    staging: dict[str, Any] = {"needed": needs_stage}
    hidden = deletions.hidden_subjects(db) or {}
    _step(ctx, "index")
    index_path = restore_index.find_index(db, point)
    if index_path is None and any(i["type"] in ("recording", "album", "audio_file") for i in items):
        copies = restore_points.readable_copies(db, point)
        if copies:
            index_path = restore_index.build(db, point, copies[0][1])
    stage_name: str | None = None
    if needs_stage:
        _step(ctx, "staging")
        try:
            stage_row = restore_staging.ensure(db, point, folder=ctx.work_dir, job=ctx.job)
            stage_name = stage_row.database_name
            staging |= {"available": True, "database": "ready"}
        except Conflict as exc:
            staging |= {"available": False, "reason": (exc.details or {}).get("reason", "staging_unavailable"),
                        "message": exc.message}  # fmt: skip
    _step(ctx, "planning")
    conn = restore_index.connect(index_path) if index_path is not None else None
    try:
        if stage_name is not None:
            with restore_staging.engine_for(stage_name) as engine, engine.connect() as stage:
                plans = _plan_all(db, stage, actor, items, options, hidden, conn)
        else:
            plans = _plan_all(db, None, actor, items, options, hidden, conn)
    finally:
        if conn is not None:
            conn.close()
    policy = restore.conflict_policy
    for plan in plans:
        if plan.status in ("exists", "matches") and policy == "copy" and not SPECS[plan.type].copyable:
            plan.action, plan.reason = "skip", NOT_COPYABLE
        elif plan.status in ("exists", "matches"):
            plan.action = ACTIONS[policy]
        elif plan.status == "missing":
            plan.action = "restore"
        else:
            plan.action = "none"
    conflicts = [p.key for p in plans if p.status in ("exists", "matches")]
    media_bytes = sum(int(p.media.get("bytes") or 0) for p in plans)
    database_bytes = 0
    if needs_stage and staging.get("available"):
        source = restore_points.open_point(db, point)
        database_bytes = int((source.part("database") or {}).get("stored_size") or 0)
    restore.estimate = {"estimate": True, "media_bytes": media_bytes, "database_bytes": database_bytes,
                        "download_bytes": media_bytes + database_bytes, "cost": None,
                        "note": "Byte counts are estimates from the recovery point; transfer cost isn't estimated."}  # fmt: skip
    return {"state": "ready", "point": _point(point), "staging": staging, "items": [p.out() for p in plans],
            "conflicts": conflicts, "needs_decisions": policy == "ask" and bool(conflicts),
            "unsupported": [p.out() for p in plans if p.status == "unsupported"],
            "totals": {"entities": len(plans), "restorable": sum(1 for p in plans if p.action not in ("none", "skip")),
                       "rows": sum(sum(p.rows.values()) for p in plans), "media_files": sum(
                           int(p.media.get("files") or 0) for p in plans), "media_bytes": media_bytes}}  # fmt: skip


def _plan_all(db: Session, stage: Connection | None, actor: User, items: list[dict[str, str]],
              options: dict[str, Any], hidden: dict[str, set[str]], conn: Any) -> list[Plan]:  # fmt: skip
    plans: list[Plan] = []
    extra: list[dict[str, str]] = []
    for item in items:
        plans.append(_plan_item(db, stage, actor, item, hidden, conn, details=True))
        if options.get("include_tracks") and item["type"] == "playlist" and _restorer(actor):
            for dep in plans[-1].dependencies:
                if dep.get("type") == "recording" and dep.get("status") == "missing":
                    extra.extend({"type": "recording", "id": t} for t in dep.get("ids", []))
    known = {p.key for p in plans}
    for item in extra[: max(0, MAX_ITEMS - len(plans))]:
        if f"recording:{item['id']}" not in known:
            known.add(f"recording:{item['id']}")
            plans.append(_plan_item(db, stage, actor, item, hidden, conn, details=True))
    return plans


def _plan_item(db: Session, stage: Connection | None, actor: User, item: dict[str, str], hidden: dict[str, set[str]],
               conn: Any, *, details: bool) -> Plan:  # fmt: skip
    kind = item["type"]
    if kind in UNSUPPORTED:
        return Plan(key=f"{kind}:{item['id']}", type=kind, id=item["id"], status="unsupported",
                    reason=UNSUPPORTED[kind])  # fmt: skip
    spec = SPECS[kind]
    if spec.scope == "config":
        return _settings_plan(db, actor, item)
    if spec.scope == "media":
        return _audio_plan(db, actor, item, conn)
    plan = plan_entity(db, stage, actor, item, details=details, hidden=hidden)
    if kind == "recording" and stage is not None and plan.status not in ("not_in_point", "forbidden", "owner_gone",
                                                                          "unsupported"):  # fmt: skip
        rows = stage.execute(text("SELECT id, content_hash FROM audio_files WHERE track_id = CAST(:t AS uuid)"),
                             {"t": item["id"]}).all()  # fmt: skip
        audio = [
            (str(r[0]), bytes(r[1]) if r[1] is not None else None, _audio_present(db, str(r[0])))
            for r in rows
        ]
        plan.media = _media_plan(db, conn, audio)
    return plan


def _audio_present(db: Session, audio_id: str) -> bool:
    from sonara.services.vault import restore_media

    audio = db.get(AudioFile, uuid.UUID(audio_id))
    return audio is not None and audio.status == "present" and not restore_media._missing_on_disk(db, audio)


def _audio_plan(db: Session, actor: User, item: dict[str, str], conn: Any) -> Plan:
    plan = Plan(key=f"audio_file:{item['id']}", type="audio_file", id=item["id"])
    audio = db.get(AudioFile, uuid.UUID(item["id"]))
    if conn is None:
        plan.status, plan.reason = "not_in_point", "This recovery point holds no media."
        return plan
    from sonara.services.vault import restore_media

    entry = restore_media.find_entry(conn, item["id"], audio.content_hash if audio is not None else None)
    if entry is None:
        plan.status, plan.reason = "not_in_point", "This recovery point doesn't hold this file."
        return plan
    plan.label = str(entry["path"] or "").replace("\\", "/").rsplit("/", 1)[-1]
    if audio is None:
        plan.status, plan.reason = "unsupported", ("This file's catalog entry is gone: restore its recording, or "
                                                   "pick a library to restore the file into.")  # fmt: skip
        return plan
    present = _audio_present(db, item["id"])
    plan.status = "exists" if present else "missing"
    plan.live_id = item["id"]
    plan.media = _media_plan(db, conn, [(item["id"], audio.content_hash, present)])
    return plan


def _settings_document(db: Session, point: VaultRecoveryPoint) -> dict[str, Any] | None:
    source = restore_points.open_point(db, point)
    return restore_points.config_document(db, source)


def settings_values(document: dict[str, Any] | None, group: str) -> dict[str, Any] | None:
    """A settings group's values in a configuration snapshot (``settings``/``settings_groups``/top level)."""
    if not document:
        return None
    for holder in (document.get("settings"), document.get("settings_groups"), document):
        if isinstance(holder, dict) and isinstance(holder.get(group), dict):
            return dict(holder[group])
    return None


def _settings_plan(db: Session, actor: User, item: dict[str, str]) -> Plan:
    from sonara.models import SystemSetting
    from sonara.services import settings as settings_service

    group = item["id"]
    plan = Plan(key=f"settings:{group}", type="settings", id=group, label=group)
    if group not in settings_service.GROUPS or group in SETTINGS_REFUSED:
        plan.status, plan.reason = "unsupported", "This settings group can't be restored."
        return plan
    plan.status = "exists" if db.get(SystemSetting, group) is not None else "missing"
    plan.live_id = group
    return plan


def _point(point: VaultRecoveryPoint) -> dict[str, Any]:
    return {"id": str(point.id), "kind": point.kind, "created_at": point.created_at.isoformat(),
            "status": point.status}  # fmt: skip


# --- start, cancel, undo -------------------------------------------------------------------------------------------


def start(
    db: Session, *, actor: User, restore_id: uuid.UUID, decisions: dict[str, Any] | None = None
) -> VaultJob:
    """Start a previewed restore (``decisions`` answer per-conflict questions for ``ask``) and return its job."""
    restore = _visible(db, actor, restore_id)
    _expire_if_due(db, restore)
    if restore.state == "expired":
        raise Conflict("This preview has expired; preview the restore again.", details={"reason": "expired"})
    if restore.state != "preview":
        raise Conflict("This restore has already been started.", details={"reason": "already_started"})
    state = (restore.preview or {}).get("state")
    if state != "ready":
        raise Conflict("The preview isn't ready yet." if state == "preparing" else "The preview failed.",
                       details={"reason": "preview_not_ready"})  # fmt: skip
    clean: dict[str, str] = {}
    conflicts = list((restore.preview or {}).get("conflicts") or [])
    for key, value in (decisions or {}).items():
        if key not in conflicts:
            raise BadRequest("A decision names something that isn't a conflict.", details={"key": key})
        if value not in restore_apply.POLICY_ACTIONS:
            raise BadRequest(
                "Unknown decision.", details={"key": key, "choices": list(restore_apply.POLICY_ACTIONS)}
            )
        if value == "copy" and not SPECS[key.split(":", 1)[0]].copyable:
            raise BadRequest(NOT_COPYABLE, details={"key": key, "reason": "not_copyable"})
        clean[key] = value
    if restore.conflict_policy == "ask":
        undecided = [k for k in conflicts if k not in clean]
        if undecided:
            raise BadRequest(
                "Decide what to do with each conflict first.", details={"undecided": undecided[:50]}
            )
    restore.decisions = clean
    restore.state = "ready"
    job, _ = jobs.create_or_get(db, "restore", job_key=f"restore:{restore.id}", origin="manual", actor_id=actor.id,
                                point_id=restore.point_id, restore_id=restore.id, params={"phase": "apply"})  # fmt: skip
    restore.job_id = job.id
    restore.results = {"entities": {}}
    db.flush()
    _publish(db, restore)
    return job


def cancel(db: Session, *, actor: User, restore_id: uuid.UUID) -> VaultRestore:
    """Cancel a preview or a run (a run stops between entities: whole entities only)."""
    restore = _visible(db, actor, restore_id)
    if restore.state in ("completed", "partial", "failed", "cancelled", "expired"):
        return restore
    job = db.get(VaultJob, restore.job_id) if restore.job_id else None
    if job is not None:
        jobs.cancel(db, job)
    if job is None or job.status == "cancelled":
        _finish(db, restore, "cancelled")
    db.flush()
    return restore


def undo(db: Session, *, actor: User, restore_id: uuid.UUID) -> VaultJob:
    """Put back everything the restore overwrote, from its ``restore_safety`` snapshots (a ``restore`` job,
    ``phase="undo"``). Entities the restore added are left in place and listed."""
    restore = _visible(db, actor, restore_id)
    sync_state(db, restore)
    if restore.state not in ("completed", "partial", "failed", "cancelled"):
        raise Conflict("Only a finished restore can be undone.", details={"reason": "not_finished"})
    if (restore.results or {}).get("undone_at"):
        raise Conflict("This restore has already been undone.", details={"reason": "already_undone"})
    found = db.scalar(select(VaultSnapshot.id).where(VaultSnapshot.owner_kind == "restore_safety",
                                                     VaultSnapshot.owner_id == restore.id).limit(1))  # fmt: skip
    if found is None:
        raise Conflict("This restore didn't change anything that existed, so there is nothing to put back.",
                       details={"reason": "nothing_to_undo"})  # fmt: skip
    job, _ = jobs.create_or_get(db, "restore", job_key=f"restore-undo:{restore.id}", origin="manual",
                                actor_id=actor.id, point_id=restore.point_id, restore_id=restore.id,
                                params={"phase": "undo"})  # fmt: skip
    return job


# --- reading -------------------------------------------------------------------------------------------------------


def _expire_if_due(db: Session, restore: VaultRestore) -> None:
    if restore.state == "preview" and restore.expires_at is not None and restore.expires_at <= utcnow():
        restore.state = "expired"
        db.flush()


def sync_state(db: Session, restore: VaultRestore) -> None:
    """A run whose job ended without the handler recording it (a crash, cancelled while queued, failed after
    retries) gets the matching state."""
    _expire_if_due(db, restore)
    if restore.state not in ("ready", "running") or restore.job_id is None:
        if (
            restore.state == "preview"
            and (restore.preview or {}).get("state") == "preparing"
            and restore.job_id
        ):
            job = db.get(VaultJob, restore.job_id)
            if job is not None and job.status in ("failed", "cancelled"):
                restore.preview = {"state": "failed", "error": job.error or "The preview stopped."}
                db.flush()
        return
    job = db.get(VaultJob, restore.job_id)
    if job is None or job.status not in jobs.FINAL:
        return
    if job.status == "cancelled":
        _finish(db, restore, "cancelled")
    elif job.status == "failed":
        _failed(db, restore, job.error or "The restore stopped.")
    db.flush()


def get(db: Session, user: User, restore_id: uuid.UUID) -> VaultRestore:
    restore = _visible(db, user, restore_id)
    sync_state(db, restore)
    return restore


def list_restores(db: Session, user: User, *, cursor: tuple[datetime, uuid.UUID] | None, limit: int,
                  state: str | None = None) -> tuple[list[VaultRestore], str | None]:  # fmt: skip
    query = select(VaultRestore)
    own = VaultRestore.requested_by_id == user.id
    about_blend = VaultRestore.selection.contains({"items": [{"type": "blend"}]})
    query = query.where(or_(own, ~about_blend) if _manager(user) else own)  # as _visible
    if state:
        query = query.where(VaultRestore.state == state)
    if cursor is not None:
        created, row_id = cursor
        query = query.where((VaultRestore.created_at < created)
                            | ((VaultRestore.created_at == created) & (VaultRestore.id < row_id)))  # fmt: skip
    rows = list(
        db.scalars(query.order_by(VaultRestore.created_at.desc(), VaultRestore.id.desc()).limit(limit))
    )
    for row in rows:
        sync_state(db, row)
    following = (
        encode_cursor([rows[-1].created_at.isoformat(), str(rows[-1].id)]) if len(rows) == limit else None
    )
    return rows, following


def restore_out(db: Session, restore: VaultRestore) -> dict[str, Any]:
    job = db.get(VaultJob, restore.job_id) if restore.job_id else None
    return {"id": restore.id, "kind": restore.kind, "state": restore.state, "point_id": restore.point_id,
            "source": restore.source, "selection": restore.selection, "conflict_policy": restore.conflict_policy,
            "decisions": restore.decisions, "target": restore.target, "preview": restore.preview,
            "results": restore.results, "estimate": restore.estimate, "requested_by_id": restore.requested_by_id,
            "job_id": restore.job_id, "job_status": job.status if job else None,
            "job_step": job.step if job else None, "created_at": restore.created_at,
            "expires_at": restore.expires_at, "started_at": restore.started_at,
            "finished_at": restore.finished_at, "duration_s": restore.duration_s}  # fmt: skip


# --- the restore job -----------------------------------------------------------------------------------------------


def _step(ctx: jobs.JobContext, name: str) -> None:
    """Name the step the job is in (committed, published) without the hand-off and cancel checks of
    ``checkpoint``: those run between entities only, so every run makes progress."""
    ctx.job.step = name[:32]
    ctx.job.heartbeat_at = utcnow()
    ctx.db.flush()
    events.job_changed(ctx.db, ctx.job)
    ctx.db.commit()


def _publish(db: Session, restore: VaultRestore) -> None:
    events.publish(db, "vault.restore", {"restore_id": restore.id, "state": restore.state, "kind": restore.kind,
                                         "source": restore.source},
                   user_ids=[restore.requested_by_id] if restore.requested_by_id else None)  # fmt: skip


def _counts(results: dict[str, Any]) -> tuple[int, int, int]:
    restored = skipped = failed = 0
    for value in (results.get("entities") or {}).values():
        outcome = value.get("outcome")
        if outcome == "failed":
            failed += 1
        elif outcome in ("skipped", "kept_current", "not_restored"):
            skipped += 1
        else:
            restored += 1
    return restored, skipped, failed


def _finish(db: Session, restore: VaultRestore, state: str) -> None:
    now = utcnow()
    restore.state, restore.finished_at = state, now
    if restore.started_at is not None:
        restore.duration_s = round((now - restore.started_at).total_seconds(), 3)
    db.flush()
    _publish(db, restore)


def _failed(db: Session, restore: VaultRestore, error: str) -> None:
    _finish(db, restore, "failed")
    restore.results = {**(restore.results or {}), "error": events.scrub(error)[:500]}
    events.emit(db, "vault.restore_failed", {"restore_id": restore.id, "job_id": restore.job_id,
                                             "point_id": restore.point_id, "kind": restore.kind,
                                             "source": restore.source, "error": events.scrub(error)[:500],
                                             "requested_by_id": restore.requested_by_id})  # fmt: skip
    if restore.requested_by_id:
        events.notify_user(db, restore.requested_by_id, "Restore failed", events.scrub(error)[:300],
                           severity="warning", data={"restore_id": restore.id, "event": "vault.restore_failed"})  # fmt: skip


def _run(ctx: jobs.JobContext) -> dict[str, Any]:
    db = ctx.db
    restore = db.get(VaultRestore, ctx.job.restore_id) if ctx.job.restore_id else None
    if restore is None:
        ctx.fail("The restore is gone.")
    actor = db.get(User, restore.requested_by_id) if restore.requested_by_id else None
    if actor is None or not actor.is_active:
        _failed(db, restore, "The person who asked for this restore no longer has access.")
        db.commit()
        ctx.fail("The person who asked for this restore no longer has access.")
    phase = ctx.params.get("phase")
    try:
        if phase == "preview":
            restore.preview = _compute_preview(ctx, restore, actor)
            restore.expires_at = utcnow() + PREVIEW_TTL
            db.flush()
            _publish(db, restore)
            return {"phase": "preview"}
        if phase == "undo":
            return _undo(ctx, restore)
        return _apply(ctx, restore, actor)
    except jobs._Cancelled:
        db.rollback()
        restore = db.get(VaultRestore, restore.id, populate_existing=True) or restore
        if phase == "preview":
            restore.preview = {"state": "failed", "error": "The preview was cancelled."}
            restore.state = "cancelled"
            db.flush()
        elif phase == "apply":
            _finish(db, restore, "cancelled")
        db.commit()
        raise
    except SonaraError as exc:
        db.rollback()
        restore = db.get(VaultRestore, restore.id, populate_existing=True) or restore
        if phase == "preview":
            restore.preview = {"state": "failed", "error": exc.message,
                               "reason": (exc.details or {}).get("reason")}  # fmt: skip
            db.flush()
            _publish(db, restore)
        elif phase == "apply":
            _failed(db, restore, exc.message)
        db.commit()
        raise


def _apply(ctx: jobs.JobContext, restore: VaultRestore, actor: User) -> dict[str, Any]:
    from sonara.services.vault import deletions, restore_media, restore_staging

    db = ctx.db
    if restore.state in ("completed", "partial", "failed", "cancelled"):
        return {"phase": "apply", "state": restore.state}
    point = restore_points.get_point(db, restore.point_id) if restore.point_id else None
    if point is None:
        raise NotFound("Recovery point not found.")
    if restore.state != "running":
        restore.state = "running"
        restore.started_at = restore.started_at or utcnow()
        db.flush()
        _publish(db, restore)
        _step(ctx, "starting")
    started = time.monotonic()
    plans = [i for i in (restore.preview or {}).get("items") or [] if i.get("status") not in ("unsupported",)]
    items = [{"type": i["type"], "id": i["id"]} for i in plans]
    results: dict[str, Any] = dict(restore.results or {})
    done: dict[str, Any] = dict(results.get("entities") or {})
    hidden = deletions.hidden_subjects(db) or {}
    needs_stage = any(
        i["type"] in restore_apply.DB_TYPES and f"{i['type']}:{i['id']}" not in done for i in items
    )
    stage_name: str | None = None
    if needs_stage:
        _step(ctx, "staging")
        try:
            stage_name = restore_staging.ensure(db, point, folder=ctx.work_dir, job=ctx.job).database_name
        except Conflict as exc:
            results["staging"] = {"available": False, "message": exc.message}
    index_path = restore_index.find_index(db, point)
    if index_path is None and any(i["type"] in ("recording", "album", "audio_file") for i in items):
        copies = restore_points.readable_copies(db, point)
        if copies:
            index_path = restore_index.build(db, point, copies[0][1])
    conn = restore_index.connect(index_path) if index_path is not None else None
    target_root = None
    if (restore.target or {}).get("library_root_id"):
        target_root = db.get(LibraryRoot, uuid.UUID(restore.target["library_root_id"]))
    sources = restore_media.Sources(db)
    touched: list[uuid.UUID] = []
    _step(ctx, "restoring")
    try:
        engine_cm = restore_staging.engine_for(stage_name) if stage_name else None
        engine = engine_cm.__enter__() if engine_cm is not None else None
        try:
            stage = engine.connect() if engine is not None else None
            try:
                for item in items:
                    key = f"{item['type']}:{item['id']}"
                    if key in done:
                        continue
                    if stage_name is not None:
                        stage_row = restore_staging.current(db, point.id)
                        if stage_row is not None:
                            restore_staging.touch(db, stage_row)
                    outcome = _apply_one(ctx, restore, actor, item, stage, conn, sources, target_root, hidden,
                                         touched, point)  # fmt: skip
                    done[key] = outcome
                    results["entities"] = done
                    restore.results = dict(results)
                    db.flush()
                    ctx.checkpoint(done=len(done), total=len(items))
            finally:
                if stage is not None:
                    stage.close()
        finally:
            if engine_cm is not None:
                engine_cm.__exit__(None, None, None)
    finally:
        if conn is not None:
            conn.close()
    _step(ctx, "reapplying")
    results["reapplied"] = deletions.reapply(db, since=point.created_at, replaced=False) or {}
    if touched:
        from sonara.services.library import catalog

        catalog.refresh_availability(db, list(dict.fromkeys(touched)))
    restored, skipped, failed = _counts(results)
    restore.results = dict(results)
    state = "completed" if failed == 0 and (restored > 0 or skipped == 0) else "partial"
    if failed and restored == 0:
        state = "failed" if skipped == 0 else "partial"
    _finish(db, restore, state)
    run_s = round(time.monotonic() - started, 3)
    if state == "failed":
        _failed(db, restore, "Nothing could be restored.")
    else:
        events.emit(db, "vault.restore_completed", {"restore_id": restore.id, "job_id": restore.job_id,
                                                    "point_id": restore.point_id, "kind": restore.kind,
                                                    "source": restore.source, "status": state, "restored": restored,
                                                    "skipped": skipped, "failed": failed,
                                                    "duration_s": restore.duration_s,
                                                    "requested_by_id": restore.requested_by_id})  # fmt: skip
        if restore.requested_by_id:
            events.notify_user(db, restore.requested_by_id, "Restore finished",
                               f"{restored} restored, {skipped} left as they were, {failed} failed.",
                               severity="info" if state == "completed" else "warning",
                               data={"restore_id": restore.id, "event": "vault.restore_completed"})  # fmt: skip
    return {"phase": "apply", "state": state, "restored": restored, "skipped": skipped, "failed": failed,
            "run_s": run_s}  # fmt: skip


def _apply_one(ctx: jobs.JobContext, restore: VaultRestore, actor: User, item: dict[str, str],
               stage: Connection | None, conn: Any, sources: Any, target_root: LibraryRoot | None,
               hidden: dict[str, set[str]], touched: list[uuid.UUID], point: VaultRecoveryPoint) -> dict[str, Any]:  # fmt: skip
    from sonara.services.vault import restore_media
    from sonara.services.vault.rowgraph import RowgraphError

    db = ctx.db
    kind = item["type"]
    spec = SPECS[kind]
    key = f"{kind}:{item['id']}"
    if spec.scope == "config":
        return _apply_settings(db, restore, actor, item, point)
    if spec.scope == "media":
        if not _restorer(actor):
            return {"outcome": "not_restored", "reason": "forbidden"}
        audio = db.get(AudioFile, uuid.UUID(item["id"]))
        if audio is None or conn is None:
            return {"outcome": "not_restored", "reason": "not_in_point"}
        result = restore_media.restore_file(
            db, sources, conn, audio, work_dir=ctx.work_dir, target_root=target_root
        )
        if audio.track_id is not None:
            touched.append(audio.track_id)
        outcome = result.get("outcome")
        mapped = {"restored": "restored", "already_present": "kept_current", "failed": "failed"}
        return {"outcome": mapped.get(str(outcome), "not_restored"), "media": [result]}
    plan = plan_entity(db, stage, actor, item, details=False, hidden=hidden)
    if plan.status in ("not_in_point", "forbidden", "owner_gone", "unsupported"):
        return {"outcome": "not_restored", "reason": plan.reason, "status": plan.status}
    policy = restore.conflict_policy
    action = (restore.decisions or {}).get(key, "skip") if policy == "ask" else policy
    if plan.status == "missing":
        action = "copy" if action == "copy" and spec.copyable else "use_backup"
    assert stage is not None
    try:
        result = restore_apply.apply_entity(db, stage, spec, plan, action, restore.id)
        db.commit()
    except (RowgraphError, SonaraError) as exc:
        db.rollback()
        message = exc.message if isinstance(exc, SonaraError) else str(exc)
        return {"outcome": "failed", "reason": events.scrub(message)[:300]}
    if kind in ("recording", "album") and result.get("outcome") not in ("kept_current", "skipped", "failed"):
        if kind == "recording":
            track_ids = [uuid.UUID(str(result["live_id"]))]
        else:
            track_ids = [uuid.UUID(str(r)) for r in db.execute(text(
                "SELECT id FROM tracks WHERE album_id = CAST(:a AS uuid)"), {"a": result["live_id"]}).scalars()]  # fmt: skip
        media: list[dict[str, Any]] = []
        for track_id in track_ids:
            touched.append(track_id)
            for audio in restore_media.files_for(db, track_id):
                if conn is None:
                    media.append(
                        {"audio_file_id": str(audio.id), "outcome": "unavailable", "reason": "not_in_point"}
                    )
                    continue
                media.append(restore_media.restore_file(db, sources, conn, audio, work_dir=ctx.work_dir,
                                                        target_root=target_root))  # fmt: skip
        if media:
            result["media"] = media[:200]
            result["media_counts"] = {o: sum(1 for m in media if m.get("outcome") == o)
                                      for o in {str(m.get("outcome")) for m in media}}  # fmt: skip
    result.pop("id_map", None)
    return result


def _apply_settings(db: Session, restore: VaultRestore, actor: User, item: dict[str, str],
                    point: VaultRecoveryPoint) -> dict[str, Any]:  # fmt: skip
    """A settings group from the point's configuration snapshot: values the snapshot scrubbed (secrets) keep their
    current value; keys this version doesn't know are dropped by validation."""
    from sonara.models import SystemSetting
    from sonara.services import settings as settings_service

    group = item["id"]
    if not _manager(actor):
        return {"outcome": "not_restored", "reason": "forbidden"}
    if group not in settings_service.GROUPS or group in SETTINGS_REFUSED:
        return {"outcome": "not_restored", "reason": "unsupported"}
    values = settings_values(_settings_document(db, point), group)
    if values is None:
        return {"outcome": "not_restored", "reason": "not_in_point"}
    row = db.get(SystemSetting, group)
    policy = restore.conflict_policy
    action = (restore.decisions or {}).get(f"settings:{group}", "skip") if policy == "ask" else policy
    if row is not None and action in ("missing_only", "keep_current", "skip"):
        return {"outcome": "kept_current"}
    current = dict(row.value) if row is not None else {}
    merged = dict(current)
    kept_secret = 0
    for name, value in values.items():
        if isinstance(value, str) and value.strip().lower() in _SCRUBBED:
            kept_secret += 1
            continue
        if action == "merge" and current.get(name) not in (None, "", [], {}):
            continue
        merged[name] = value
    from sonara.services.vault import rowgraph

    if row is not None:
        snap = rowgraph.capture(db, "system_settings", [group])
        safety = rowgraph.store(db, snap, owner_kind="restore_safety", owner_id=restore.id, entity_type="settings",
                                entity_id=group)  # fmt: skip
        safety_id: str | None = str(safety.id)
    else:
        safety_id = None
    try:
        settings_service.put_group(db, group, merged, actor=actor)
    except Exception as exc:  # validation of old values against this version's schema
        db.rollback()
        return {
            "outcome": "failed",
            "reason": events.scrub(str(exc).splitlines()[0] if str(exc) else "invalid")[:300],
        }
    db.commit()
    return {"outcome": "replaced" if row is not None else "restored", "kept_secrets": kept_secret,
            "safety_snapshot_id": safety_id}  # fmt: skip


def _undo(ctx: jobs.JobContext, restore: VaultRestore) -> dict[str, Any]:
    db = ctx.db
    rows = list(db.scalars(select(VaultSnapshot).where(VaultSnapshot.owner_kind == "restore_safety",
                                                       VaultSnapshot.owner_id == restore.id)
                           .order_by(VaultSnapshot.created_at.desc())))  # fmt: skip
    by_entity = {s.entity_type: s for s in SPECS.values()}
    undone: list[dict[str, Any]] = []
    for row in rows:
        if row.entity_type == "settings":
            from sonara.services.vault import rowgraph

            db.execute(text("DELETE FROM system_settings WHERE key = :k"), {"k": row.entity_id})
            rowgraph.restore(db, rowgraph.load(row), mode="same_ids", conflicts="skip")
            undone.append({"entity_type": "settings", "entity_id": row.entity_id})
        else:
            spec = by_entity.get(row.entity_type)
            if spec is None:
                continue
            undone.append({"entity_type": row.entity_type} | restore_apply.undo_snapshot(db, spec, row))
        db.commit()
        ctx.checkpoint(undone=len(undone))
    restore.results = {**(restore.results or {}), "undone_at": utcnow().isoformat(), "undo": undone[:200]}
    db.flush()
    _publish(db, restore)
    return {"phase": "undo", "undone": len(undone)}


jobs.register("restore", _run)
