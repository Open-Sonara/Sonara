"""Deletion records (owner: recycle builder, decisions §12): permanent deletions are recorded (and written to every
destination as ``deletions/<id>.json``) so a restore of an older point doesn't bring them back.

* :func:`record` writes the row. Once the transaction commits, the record is appended to
  ``<config dir>/vault/deletions.jsonl`` (append-only, one JSON document per line) and the Celery task
  ``vault.deletions`` writes ``deletions/<id>.json[.age]`` to every enabled destination (:func:`mirror`;
  ``mirrored_at`` is set once every enabled destination holds it). The daily maintenance step ``deletions.mirror``
  retries what failed, completes the journal and gives a destination added later every record.
* :func:`reapply` runs after a restore: records newer than the point (from the database, the journal and the
  destinations, whichever survived the restore) are put back into the table and applied again. Idempotent.
* :func:`hidden_subjects` — what the Explorer and restores leave out.
* :func:`purged_files` / :func:`is_purged` — the scanner's check: a file a purge left in place (a read-only library,
  say) is never catalogued again.
* Hooks for the services that delete personal data: :func:`user_deleted` (``accounts.delete_user``),
  :func:`history_deleted` and :func:`selection_deleted` (``insights/privacy.py``: all of the listening history, since a
  moment, or selected plays), :func:`insights_data_deleted` ("Delete all my analytics"), :func:`watch_data_deleted`
  (``privacy.delete_watch_data``),
  :func:`timemachine_data_deleted` (``DELETE /timemachine/data``). People who leave a Blend or change what they share
  with one are recorded by ``services/blend/vault.py``.
  Demo guests and module service accounts are never recorded (VG4).
* :func:`explain` — the privacy page (``GET /vault/privacy``): which recovery points still hold deleted data and
  until when. It never claims that data left a backup that still exists.

Subjects never hold secrets, names or absolute paths:

* ``user`` ``{user_id}``; ``listening_history`` ``{user_id, since, before}`` (``since`` null: everything);
  ``listening_selection`` ``{user_id, since, until, before, tracks, recordings, devices, …, ids}`` (keys, hashes and
  moments only: ``insights/selection.py``); ``insights_data`` ``{user_id, dashboards, before}``;
  ``watch_data`` ``{user_id, scope, before}``; ``timemachine_data`` ``{user_id, before}``;
* ``blend_membership`` ``{blend_id, user_id, before}`` (they left, or were removed) and ``blend_data``
  ``{blend_id, user_id, before}`` (they changed what they share: an older state asks them again);
* ``entity_purge`` ``{entity_type, entity_id}`` (a recycle bin entry purged or expired);
* ``track_purge`` ``{track_id, files: [file]}``, ``file_purge`` ``{track_id, ...file}`` where a file is
  ``{audio_file_id, root_id, relative_path, size, sha256, mtime, etag, left_in_place}``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

from sqlalchemy import delete, event, func, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.paths import safe_join
from sonara.core.timeutil import utcnow
from sonara.models import (
    User,
    VaultDeletionRecord,
    VaultDestination,
    VaultPointCopy,
    VaultRecoveryPoint,
    VaultRecycleBin,
)
from sonara.models.vault import DELETION_KINDS
from sonara.services.vault import maintenance
from sonara.worker import dispatch

logger = logging.getLogger("sonara.vault.deletions")

JOURNAL_NAME = "deletions.jsonl"
MIRROR_TASK = "vault.deletions"
RECORDED_USER_KINDS = ("person",)  # demo guests and module service accounts are never recorded (VG4)
_JOURNAL_KEY = "vault_deletions_journal"
_NAME = re.compile(r"^deletions/([0-9a-f-]{36})\.json(\.age)?$")
_LIVE_POINT = ("complete", "partial")
_LIVE_COPY = ("stored", "verified")
_FORMAT = "sonara-vault-deletion"

__all__ = [
    "JOURNAL_NAME",
    "backup_text",
    "explain",
    "hidden_subjects",
    "history_deleted",
    "insights_data_deleted",
    "is_purged",
    "journal_path",
    "mirror",
    "points_summary",
    "public_subject",
    "purged_files",
    "read_journal",
    "reapply",
    "record",
    "selection_deleted",
    "timemachine_data_deleted",
    "user_deleted",
    "watch_data_deleted",
]


# --- recording ----------------------------------------------------------------------------------------------------


def _check_subject(value: Any, depth: int = 0) -> None:
    """Subjects are written to destinations and the journal: no absolute paths (``relative_path`` values are
    relative to their library root)."""
    if depth > 6:
        raise ValueError("a deletion record subject is nested too deeply")
    if isinstance(value, dict):
        for item in value.values():
            _check_subject(item, depth + 1)
    elif isinstance(value, list | tuple):
        for item in value:
            _check_subject(item, depth + 1)
    elif (
        isinstance(value, str)
        and value
        and (
            PurePosixPath(value).is_absolute()
            or PureWindowsPath(value).is_absolute()
            or value.startswith("\\\\")
        )
    ):
        raise ValueError("a deletion record subject never holds an absolute path")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def document(row: VaultDeletionRecord) -> dict[str, Any]:
    """The record as written to the journal and to destinations."""
    return {"id": str(row.id), "kind": row.kind, "subject": row.subject,
            "actor_id": str(row.actor_id) if row.actor_id else None, "reason": row.reason,
            "created_at": _iso(row.created_at)}  # fmt: skip


def record(
    db: Session, *, kind: str, subject: dict[str, Any], actor_id: uuid.UUID | None, reason: str | None = None
) -> VaultDeletionRecord:
    """Record a permanent deletion of ``kind`` (``DELETION_KINDS``); ``subject`` identifies it without secrets or
    absolute paths (ids, a content hash, a relative path)."""
    if kind not in DELETION_KINDS:
        raise ValueError(f"unknown deletion record kind {kind!r}")
    _check_subject(subject)
    row = VaultDeletionRecord(id=uuid.uuid4(), kind=kind, subject=json.loads(json.dumps(subject, default=str)),
                              actor_id=actor_id, reason=(reason or "").strip()[:500] or None, created_at=utcnow())  # fmt: skip
    db.add(row)
    db.flush()
    pending: list[tuple[VaultDeletionRecord, dict[str, Any]]] = db.info.setdefault(_JOURNAL_KEY, [])
    if not pending:
        dispatch.after_commit(db, lambda: _append_journal(_committed(db.info.pop(_JOURNAL_KEY, None) or [])))
        dispatch.enqueue_after_commit(db, MIRROR_TASK, queue="vault")
    pending.append((row, document(row)))
    return row


def _committed(pending: list[tuple[VaultDeletionRecord, dict[str, Any]]]) -> list[dict[str, Any]]:
    """The documents of records that were committed: a record made inside a savepoint that rolled back was expunged
    (transient again) and never reaches the journal."""
    return [doc for row, doc in pending if not sa_inspect(row).transient]


@event.listens_for(Session, "after_rollback")
def _drop_unwritten(session: Session) -> None:
    session.info.pop(_JOURNAL_KEY, None)


# --- the journal (<config dir>/vault/deletions.jsonl) -------------------------------------------------------------


def journal_path() -> Path:
    """``<config dir>/vault/deletions.jsonl`` (its folder created on demand)."""
    folder = safe_join(get_settings().resolved_config_dir, "vault")
    folder.mkdir(parents=True, exist_ok=True)
    return safe_join(folder, JOURNAL_NAME)


def _append_journal(documents: list[dict[str, Any]]) -> None:
    if not documents:
        return
    try:
        lines = "".join(json.dumps(d, sort_keys=True, separators=(",", ":")) + "\n" for d in documents)
        with journal_path().open("a", encoding="utf-8") as fh:
            fh.write(lines)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        logger.warning(
            "deletion records not appended to the journal (maintenance adds them later)", exc_info=True
        )


def read_journal() -> Iterator[dict[str, Any]]:
    """Every readable record of the journal (a damaged line is skipped)."""
    try:
        path = journal_path()
        if not path.is_file():
            return
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and _uuid(item.get("id")) and item.get("kind") in DELETION_KINDS:
                    yield item
    except OSError:
        logger.warning("the deletion record journal is unreadable", exc_info=True)


# --- mirroring to destinations ------------------------------------------------------------------------------------


def _destinations(db: Session) -> list[VaultDestination]:
    return list(db.scalars(select(VaultDestination).where(VaultDestination.enabled.is_(True))
                           .order_by(VaultDestination.created_at)))  # fmt: skip


def _held(store: Any) -> set[str]:
    held: set[str] = set()
    for item in store.list("deletions/"):
        match = _NAME.fullmatch(item.name)
        if match:
            held.add(match.group(1))
    return held


def mirror(db: Session, *, full: bool = False) -> dict[str, Any]:
    """Write records to every enabled destination: those not yet mirrored, or (``full``) every record a destination
    doesn't hold yet (a destination added later, a repository emptied by hand). Sets ``mirrored_at`` on records every
    enabled destination now holds. Returns counts. A destination that fails is skipped (tried again next time)."""
    from sonara.services.vault import keys, repository, store

    destinations = _destinations(db)
    stmt = select(VaultDeletionRecord).order_by(VaultDeletionRecord.created_at)
    if not full:
        stmt = stmt.where(VaultDeletionRecord.mirrored_at.is_(None)).limit(5000)
    rows = list(db.scalars(stmt))
    if not rows or not destinations:
        return {"records": len(rows), "destinations": len(destinations), "written": 0, "failed": 0}
    complete = {str(row.id) for row in rows}
    written = failed = 0
    for destination in destinations:
        try:
            target = store.open_store(db, destination)
            encryption = keys.encryption_for(db, destination)
            held = _held(target) if full else set()
            for row in rows:
                if str(row.id) in held:
                    continue
                repository.write_deletion_record(target, document(row), encryption)
                written += 1
        except Exception as exc:  # one destination failing never stops the others
            failed += 1
            complete.clear()
            logger.warning("deletion records not written to a destination",
                           extra={"destination_id": str(destination.id), "error": type(exc).__name__})  # fmt: skip
    now = utcnow()
    for row in rows:
        if str(row.id) in complete and row.mirrored_at is None:
            row.mirrored_at = now
    db.flush()
    return {"records": len(rows), "destinations": len(destinations), "written": written, "failed": failed}


def mirror_pending() -> dict[str, Any]:
    """The ``vault.deletions`` task: mirror new records (own transaction)."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        return mirror(db)


def _complete_journal(db: Session) -> int:
    known = {item["id"] for item in read_journal()}
    missing = [document(row) for row in db.scalars(select(VaultDeletionRecord).order_by(VaultDeletionRecord.created_at))
               if str(row.id) not in known]  # fmt: skip
    _append_journal(missing)
    return len(missing)


def _maintain(db: Session) -> dict[str, Any]:
    result = mirror(db, full=True)
    result["journal_added"] = _complete_journal(db)
    return result


maintenance.register("deletions.mirror", _maintain, order=35)


# --- re-applying after a restore ----------------------------------------------------------------------------------


def _destination_documents(db: Session, known: set[str]) -> Iterator[dict[str, Any]]:
    """Records on the destinations that neither the table nor the journal has (best effort per destination)."""
    from sonara.services.vault import crypto, keys, store

    for destination in _destinations(db):
        try:
            target = store.open_store(db, destination)
            encryption = keys.encryption_for(db, destination, reading=True)
            for item in target.list("deletions/"):
                match = _NAME.fullmatch(item.name)
                if not match or match.group(1) in known or bool(match.group(2)) != encryption.encrypted:
                    continue
                try:
                    data = target.get_bytes(item.name)  # (many chosen plays make a long record)
                    if encryption.encrypted:
                        data = crypto.decrypt_bytes(data, encryption.readers() or [])
                    found = json.loads(data)
                except (crypto.CryptoError, ValueError, store.StoreError):
                    logger.warning("a deletion record on a destination is unreadable")
                    continue
                if (
                    isinstance(found, dict)
                    and found.get("format") == _FORMAT
                    and found.get("kind") in DELETION_KINDS
                ):
                    known.add(match.group(1))
                    yield found
        except Exception as exc:
            logger.warning("deletion records not read from a destination",
                           extra={"destination_id": str(destination.id), "error": type(exc).__name__})  # fmt: skip


def _gather(db: Session, since: datetime) -> list[dict[str, Any]]:
    documents: dict[str, dict[str, Any]] = {
        str(row.id): document(row)
        for row in db.scalars(select(VaultDeletionRecord).where(VaultDeletionRecord.created_at > since))
    }
    every = {str(i) for i in db.scalars(select(VaultDeletionRecord.id))}
    for item in read_journal():
        every.add(item["id"])
        created = _time(item.get("created_at"))
        if created is not None and created > since:
            documents.setdefault(item["id"], item)
    for item in _destination_documents(db, set(every)):
        created = _time(item.get("created_at"))
        if created is not None and created > since:
            documents.setdefault(str(item["id"]), item)
    return sorted(documents.values(), key=lambda d: (d.get("created_at") or "", d["id"]))


def _reinsert(db: Session, documents: list[dict[str, Any]]) -> int:
    """Put records the restore took away back into the table (same ids), so later restores know them too."""
    have = set(db.scalars(select(VaultDeletionRecord.id).where(
        VaultDeletionRecord.id.in_([uuid.UUID(d["id"]) for d in documents])))) if documents else set()  # fmt: skip
    missing = [d for d in documents if uuid.UUID(str(d["id"])) not in have]
    if not missing:
        return 0
    actors = {a for a in (_uuid(d.get("actor_id")) for d in missing) if a}
    existing = set(db.scalars(select(User.id).where(User.id.in_(actors)))) if actors else set()
    for item in missing:
        actor = _uuid(item.get("actor_id"))
        db.execute(insert(VaultDeletionRecord).values(
            id=uuid.UUID(str(item["id"])), kind=item["kind"], subject=item.get("subject") or {},
            actor_id=actor if actor in existing else None, reason=item.get("reason"),
            created_at=_time(item.get("created_at")) or utcnow(), mirrored_at=utcnow(),
        ).on_conflict_do_nothing(index_elements=[VaultDeletionRecord.id]))  # fmt: skip
    return len(missing)


def reapply(db: Session, *, since: datetime, replaced: bool = True) -> dict[str, Any]:
    """After a restore, delete again what was permanently deleted since ``since``; returns counts per kind. ``replaced``:
    the whole database is the backup's (False: single things were restored into the one there is).

    Reads the records newer than ``since`` from the table, the journal and every enabled destination (a full
    restore replaces the table), puts missing ones back, then applies each again: the account is deleted again
    (unless it's the last active administrator: reported in ``skipped``, never deleted), listening events stored
    before the deletion go again (statistics rebuilt), Watch data from before the deletion goes again, purged
    tracks, files and entities are deleted again (rows only: files on disk are never deleted here) and their recycle
    bin entries marked purged. Applying twice changes nothing the second time.

    Returns ``{"records": n, "reinserted": n, "applied": {kind: records that changed something}, "rows": {kind:
    rows deleted}, "skipped": [{"kind", "id", "reason"}]}``."""
    since = _time(since) or since
    documents = _gather(db, since)
    reinserted = _reinsert(db, documents)
    applied: Counter[str] = Counter()
    rows: Counter[str] = Counter()
    skipped: list[dict[str, Any]] = []
    for item in documents:
        changed = _apply(db, item, skipped, replaced=replaced)
        if changed:
            applied[item["kind"]] += 1
            rows[item["kind"]] += changed
    db.flush()
    return {"records": len(documents), "reinserted": reinserted, "applied": dict(applied), "rows": dict(rows),
            "skipped": skipped}  # fmt: skip


def _apply(db: Session, item: dict[str, Any], skipped: list[dict[str, Any]], *, replaced: bool = True) -> int:
    kind = item.get("kind")
    subject = item.get("subject") or {}
    at = _time(subject.get("before")) or _time(item.get("created_at")) or utcnow()
    if kind == "user":
        return _apply_user(db, _uuid(subject.get("user_id")), item, skipped)
    if kind in ("listening_history", "listening_selection"):
        return _apply_history(db, subject, at, replaced=replaced)
    if kind == "insights_data":
        from sonara.services.insights import privacy as insights_privacy

        user_id = _uuid(subject.get("user_id"))
        owner = db.get(User, user_id) if user_id else None
        if owner is None:
            return 0
        return insights_privacy.analytics_again(
            db, owner, dashboards=subject.get("dashboards") is True, before=at, replaced=replaced
        )
    if kind == "watch_data":
        user_id = _uuid(subject.get("user_id"))
        if user_id is None or db.get(User, user_id) is None:
            return 0
        from sonara.services.watch import privacy as watch_privacy

        scope: Literal["history", "all"] = "all" if subject.get("scope") == "all" else "history"
        counts = watch_privacy.delete(db, user_id, scope=scope, before=at)
        return sum(int(v) for v in counts.values())
    if kind == "timemachine_data":
        user_id = _uuid(subject.get("user_id"))
        if user_id is None or db.get(User, user_id) is None:
            return 0
        from sonara.services.timemachine import privacy as timemachine_privacy

        return sum(timemachine_privacy.delete_all(db, user_id, before=at).values())
    if kind in ("blend_membership", "blend_data"):
        from sonara.services.blend import vault as blend_vault

        return blend_vault.reapply(db, kind, subject, at)
    if kind in ("entity_purge", "track_purge", "file_purge"):
        from sonara.services.vault import recycle_purge

        return recycle_purge.reapply_purge(db, kind, subject)
    return 0


def _apply_user(
    db: Session, user_id: uuid.UUID | None, item: dict[str, Any], skipped: list[dict[str, Any]]
) -> int:
    user = db.get(User, user_id) if user_id else None
    if user is None:
        return 0
    from sonara.services.accounts import _active_admin_count
    from sonara.services.permissions import ADMIN_ROLE

    if ADMIN_ROLE in user.role_codes and user.is_active and _active_admin_count(db, excluding=user.id) == 0:
        skipped.append({"kind": "user", "id": item["id"], "reason": "last_administrator"})
        return 0
    from sonara.services.blend import vault as blend_vault
    from sonara.services.migrate import cleanup as migrate_cleanup
    from sonara.services.timemachine import images as timemachine_images

    blend_vault.user_gone(db, user.id)  # Phase 42: their Blends go to someone who is in them
    forget_bin(db, user.id)
    migrate_cleanup.on_user_deleted(db, user, None)
    timemachine_images.on_user_deleted(db, user.id)
    from sonara.services.blend import members as blend_members

    blend_members.on_user_deleted(db, user)  # Phase 42: as when the account was deleted the first time
    from sonara.services.storage import metering

    metering.forget(db, [user.id])  # Phase 43: so is their traffic
    from sonara.services.insights import privacy as insights_privacy

    insights_privacy.account_deleted(db, user.id)
    db.delete(user)
    db.flush()
    return 1


def _apply_history(db: Session, subject: dict[str, Any], before: datetime, *, replaced: bool) -> int:
    """Listening history (all of it, since a moment, or a selection): as it was deleted the first time, and nothing that
    came after it (``insights/privacy.py``)."""
    from sonara.services.insights import privacy as insights_privacy
    from sonara.services.insights import selection

    chosen = selection.from_subject({**subject, "before": before.isoformat()})
    user = db.get(User, chosen.user_id) if chosen is not None else None
    if chosen is None or user is None:
        return 0
    return insights_privacy.again(db, user, chosen, replaced=replaced)


# --- what restores and the Explorer leave out ---------------------------------------------------------------------


def hidden_subjects(db: Session) -> dict[str, set[str]]:
    """Subjects a restore must leave out: kind → set of subject keys.

    Keys: ``user``, ``listening_history`` and ``watch_data`` → user ids; ``track`` → purged track ids;
    ``audio_file`` → purged audio file ids; ``file`` → ``"<root id>:<relative path>"`` of purged files; any recycle
    bin entity type (``playlist``, ``collection``…) → ids of purged or expired entries."""
    hidden: dict[str, set[str]] = defaultdict(set)
    for kind, subject in db.execute(select(VaultDeletionRecord.kind, VaultDeletionRecord.subject)):
        subject = subject or {}
        if kind in ("user", "listening_history", "watch_data"):
            if subject.get("user_id"):
                hidden[kind].add(str(subject["user_id"]))
        elif kind == "entity_purge":
            if subject.get("entity_type") and subject.get("entity_id"):
                hidden[str(subject["entity_type"])].add(str(subject["entity_id"]))
        elif kind in ("track_purge", "file_purge"):
            if subject.get("track_id"):
                hidden["track"].add(str(subject["track_id"]))
            files = subject.get("files") if kind == "track_purge" else [subject]
            for file in files or []:
                if file.get("audio_file_id"):
                    hidden["audio_file"].add(str(file["audio_file_id"]))
                if file.get("root_id") and file.get("relative_path"):
                    hidden["file"].add(f"{file['root_id']}:{file['relative_path']}")
    return dict(hidden)


def public_subject(kind: str, subject: dict[str, Any] | None) -> dict[str, Any]:
    """A record's subject for the administrators' list. Who is in a Blend is nobody's business there: such a record
    only says which Blend it is about. Nor is what somebody listened to: a record of chosen plays names the recordings,
    artists, devices and times they wanted gone, so it only says whose they were and when that was."""
    subject = dict(subject or {})
    if kind in ("blend_membership", "blend_data"):
        subject.pop("user_id", None)
    if kind == "listening_selection":
        return {key: subject[key] for key in ("user_id", "before") if key in subject}
    return subject


# --- the scanner's check ------------------------------------------------------------------------------------------


def purged_files(db: Session, root_id: uuid.UUID) -> dict[str, list[dict[str, Any]]]:
    """Files purged from a library root: relative path → what the purged file looked like (size, SHA-256, mtime,
    ETag). A file found there that matches is never catalogued again."""
    key = str(root_id)
    found: dict[str, list[dict[str, Any]]] = defaultdict(list)
    rows = db.execute(select(VaultDeletionRecord.kind, VaultDeletionRecord.subject)
                      .where(VaultDeletionRecord.kind.in_(("track_purge", "file_purge"))))  # fmt: skip
    for kind, subject in rows:
        files = (subject or {}).get("files") if kind == "track_purge" else [subject or {}]
        for file in files or []:
            if str(file.get("root_id")) == key and file.get("relative_path"):
                found[str(file["relative_path"])].append(file)
    return dict(found)


def is_purged(found: Any, facts: Iterable[dict[str, Any]]) -> bool:
    """Whether a file found by a scan (``FoundFile``/``RemoteObject``) is one a purge left: the same size and the
    same ETag, modification time or (local files) SHA-256."""
    size = getattr(found, "size", None)
    mtime = getattr(found, "mtime", None)
    etag = getattr(found, "etag", None)
    path = getattr(found, "path", None)
    digest: str | None = None
    for fact in facts:
        if fact.get("size") is not None and fact.get("size") != size:
            continue
        if etag and fact.get("etag") and etag == fact.get("etag"):
            return True
        recorded = _time(fact.get("mtime"))
        if isinstance(mtime, datetime) and recorded is not None:
            current = mtime if mtime.tzinfo else mtime.replace(tzinfo=UTC)
            if abs((current - recorded).total_seconds()) < 1:
                return True
        if fact.get("sha256") and isinstance(path, Path):
            if digest is None:
                try:
                    from sonara.services.storage.objects import sha256_file

                    digest = sha256_file(path).hex()
                except OSError:
                    return False
            if digest == fact.get("sha256"):
                return True
    return False


# --- hooks for services that delete personal data -----------------------------------------------------------------


def _recorded(user: User | None) -> bool:
    return user is not None and user.kind in RECORDED_USER_KINDS


def forget_bin(
    db: Session,
    user_id: uuid.UUID,
    *,
    types: tuple[str, ...] = (),
    before: datetime | None = None,
    why: str = "The account it belonged to was deleted.",
) -> int:
    """A deleted account's own recycle bin entries go with it (their snapshots hold the person's data). ``types``, ``before``:
    only entries of these kinds, only those made by then."""
    from sonara.models import VaultSnapshot

    where = [VaultRecycleBin.owner_id == user_id, VaultRecycleBin.state.in_(("trashed", "expired"))]
    if types:
        where.append(VaultRecycleBin.entity_type.in_(types))
    if before is not None:
        where.append(VaultRecycleBin.created_at <= before)
    entries = list(db.scalars(select(VaultRecycleBin).where(*where)))
    now = utcnow()
    snapshot_ids = [e.snapshot_id for e in entries if e.snapshot_id]
    for entry in entries:
        entry.state, entry.purged_at, entry.restorable, entry.snapshot_id = "purged", now, False, None
        entry.blocker = why
    db.flush()
    if snapshot_ids:
        db.execute(delete(VaultSnapshot).where(VaultSnapshot.id.in_(snapshot_ids)))
    return len(entries)


def user_deleted(db: Session, user: User, *, actor_id: uuid.UUID | None) -> VaultDeletionRecord | None:
    """``accounts.delete_user``, before the row goes: record it (people only) and purge the person's own recycle
    bin entries. Returns the record (None for demo guests and module accounts)."""
    if not _recorded(user):
        return None
    forget_bin(db, user.id)
    return record(db, kind="user", subject={"user_id": str(user.id)}, actor_id=actor_id,
                  reason="account deleted")  # fmt: skip


def history_deleted(
    db: Session, user: User, *, since: datetime | None, actor_id: uuid.UUID | None
) -> VaultDeletionRecord | None:
    """``privacy.delete_history``: record that the person's listening history (from ``since``, or all of it) was
    deleted, so a restore doesn't bring it back."""
    if not _recorded(user):
        return None
    return record(db, kind="listening_history", actor_id=actor_id, reason="listening history deleted",
                  subject={"user_id": str(user.id), "since": _iso(_time(since)), "before": _iso(utcnow())})  # fmt: skip


def selection_deleted(
    db: Session, user: User, *, subject: dict[str, Any], actor_id: uuid.UUID | None
) -> VaultDeletionRecord | None:
    """``insights.privacy.delete``: record which plays the person chose and deleted (``Chosen.subject``), so neither a
    restore nor a report that arrives later brings them back."""
    if not _recorded(user):
        return None
    return record(db, kind="listening_selection", actor_id=actor_id, reason="selected plays deleted",
                  subject=subject)  # fmt: skip


def insights_data_deleted(
    db: Session, user: User, *, dashboards: bool, actor_id: uuid.UUID | None
) -> VaultDeletionRecord | None:
    """``insights.privacy.delete_analytics``: record that the person deleted what Insights kept for them."""
    if not _recorded(user):
        return None
    return record(db, kind="insights_data", actor_id=actor_id, reason="Insights data deleted",
                  subject={"user_id": str(user.id), "dashboards": dashboards, "before": _iso(utcnow())})  # fmt: skip


def watch_data_deleted(
    db: Session, user: User, *, scope: str, actor_id: uuid.UUID | None
) -> VaultDeletionRecord | None:
    """``privacy.delete_watch_data``: record that the person's Watch data (``history`` or ``all``) was deleted."""
    if not _recorded(user):
        return None
    return record(db, kind="watch_data", actor_id=actor_id, reason="Watch data deleted",
                  subject={"user_id": str(user.id), "scope": scope, "before": _iso(utcnow())})  # fmt: skip


def timemachine_data_deleted(
    db: Session, user: User, *, actor_id: uuid.UUID | None
) -> VaultDeletionRecord | None:
    """``DELETE /timemachine/data``: record that all of the person's Time Machine data was deleted (memories, life
    chapters, images, soundtracks…), so a restore deletes what it brings back again (rows made before then)."""
    if not _recorded(user):
        return None
    return record(db, kind="timemachine_data", actor_id=actor_id, reason="Time Machine data deleted",
                  subject={"user_id": str(user.id), "before": _iso(utcnow())})  # fmt: skip


# --- explaining it (the privacy page and purge previews) ----------------------------------------------------------


def points_summary(db: Session, *, before: datetime | None = None) -> dict[str, Any]:
    """The recovery points whose database could still hold data deleted at ``before`` (None: now): those made
    earlier that still exist. ``expires_by`` is the latest retention expiry when every one has one (None otherwise:
    ``open_ended`` counts the pinned ones and those without an expiry date); ``locked_until`` is the latest
    provider lock (object lock, immutable retention) on a stored copy, which nothing can shorten."""
    stmt = select(VaultRecoveryPoint).where(VaultRecoveryPoint.status.in_(_LIVE_POINT),
                                            VaultRecoveryPoint.categories.contains(["database"]))  # fmt: skip
    if before is not None:
        stmt = stmt.where(VaultRecoveryPoint.created_at <= before)
    points = list(db.scalars(stmt))
    if not points:
        return {"count": 0, "oldest_at": None, "newest_at": None, "expires_by": None, "open_ended": 0, "pinned": 0,
                "protected_until": None, "locked_until": None, "destinations": []}  # fmt: skip
    open_ended = [p for p in points if p.pinned or p.expires_at is None]
    protected = [p.protected_until for p in points if p.protected_until]
    expiries = [p.expires_at for p in points if p.expires_at]
    copies = db.execute(
        select(VaultPointCopy.destination_id, VaultDestination.name, func.max(VaultPointCopy.retain_until))
        .join(VaultDestination, VaultDestination.id == VaultPointCopy.destination_id)
        .where(VaultPointCopy.point_id.in_([p.id for p in points]), VaultPointCopy.state.in_(_LIVE_COPY))
        .group_by(VaultPointCopy.destination_id, VaultDestination.name)
    ).all()
    destinations = [{"id": str(d), "name": name, "locked_until": _iso(until)} for d, name, until in copies]
    locks = [until for _, _, until in copies if until]
    expires_by = max([*expiries, *protected]) if expiries and not open_ended else None
    return {"count": len(points), "oldest_at": _iso(min(p.created_at for p in points)),
            "newest_at": _iso(max(p.created_at for p in points)), "expires_by": _iso(expires_by),
            "open_ended": len(open_ended), "pinned": sum(1 for p in points if p.pinned),
            "protected_until": _iso(max(protected)) if protected else None,
            "locked_until": _iso(max(locks)) if locks else None, "destinations": destinations}  # fmt: skip


def _day(value: str | None) -> str:
    parsed = _time(value)
    return parsed.strftime("%Y-%m-%d") if parsed else "an unknown date"


def backup_text(summary: dict[str, Any]) -> str:
    """Plain words about the copies recovery points still hold (a :func:`points_summary`)."""
    count = int(summary.get("count") or 0)
    if count == 0:
        return "No recovery point made before the deletion holds a copy."
    points = "recovery point" if count == 1 else "recovery points"
    parts = [f"{count} {points} made before the deletion still {'holds' if count == 1 else 'hold'} a copy."]
    if summary.get("expires_by"):
        parts.append(f"Retention removes {'it' if count == 1 else 'them'} by {_day(summary['expires_by'])}.")
    else:
        open_ended = int(summary.get("open_ended") or 0)
        parts.append(f"{open_ended} of them {'is' if open_ended == 1 else 'are'} pinned or {'has' if open_ended == 1 else 'have'} "
                     "no expiry date yet, so they stay until someone deletes them or retention removes them.")  # fmt: skip
    if summary.get("locked_until"):
        parts.append(f"Copies on locked storage can't be removed before {_day(summary['locked_until'])}, not even by "
                     "an administrator.")  # fmt: skip
    parts.append("Restoring one of these points doesn't bring it back: Sonara records the deletion and applies it "
                 "again after every restore.")  # fmt: skip
    return " ".join(parts)


# What a deletion can't reach, on the privacy page and in the preview of one
DOWNLOADED = ("Files that were downloaded, sent by email or saved by a module before can't be taken back: an export of "
              "Insights, your personal data, a picture of a card. Deleting here removes Sonara's own copies.")  # fmt: skip


def retention_text(summary: dict[str, Any], *, what: str, done: bool) -> str:
    """What deleting ``what`` leaves in backups. ``done``: the deletion already happened (else: it would)."""
    lead = "was deleted from Sonara" if done else "is deleted from Sonara right away"
    return f"{what[:1].upper()}{what[1:]} {lead}. {backup_text(summary)}"


def explain(db: Session, user: User, *, own: bool = True) -> dict[str, Any]:
    """The privacy page for ``user``: their recorded deletions (listening history, all or selected, Insights data, Watch
    data, Time Machine data, Blends they left) with the recovery points that still hold the deleted data, and what
    deleting their history or account, or leaving a Blend, would leave in backups now. ``own`` false: somebody else
    looks."""
    now = points_summary(db)
    records = list(db.scalars(
        select(VaultDeletionRecord)
        .where(VaultDeletionRecord.kind.in_(("listening_history", "listening_selection", "insights_data", "watch_data",
                                             "timemachine_data", "blend_membership")),
               VaultDeletionRecord.subject["user_id"].astext == str(user.id))
        .order_by(VaultDeletionRecord.created_at.desc()).limit(50)
    ))  # fmt: skip
    deletions = []
    for row in records:
        summary = points_summary(db, before=row.created_at)
        subject = row.subject or {} if own else public_subject(row.kind, row.subject)
        what = {"watch_data": "your Watch data", "timemachine_data": "your Time Machine data",
                "blend_membership": "what you shared, voted and wrote in a Blend you left",
                "listening_selection": "the listening you chose", "insights_data": "what Insights kept about you"
                }.get(row.kind, "your listening history")  # fmt: skip
        deletions.append({"id": str(row.id), "kind": row.kind, "created_at": _iso(row.created_at),
                          "scope": subject.get("scope"), "since": subject.get("since"), "points": summary,
                          "text": retention_text(summary, what=what, done=True)})  # fmt: skip
    return {
        "user_id": str(user.id),
        "points": now,
        "deletions": deletions,
        "history_deletion": retention_text(now, what="your listening history", done=False),
        "selection_deletion": retention_text(now, what="the listening you choose", done=False),
        "insights_deletion": retention_text(now, what="what Insights keeps about you", done=False),
        "downloaded_files": DOWNLOADED,
        "watch_deletion": retention_text(now, what="your Watch data", done=False),
        "timemachine_deletion": retention_text(now, what="your Time Machine data", done=False),
        "blend_deletion": retention_text(
            now, what="what you shared, voted and wrote in a Blend you leave", done=False
        ),
        "account_deletion": retention_text(now, what="the account and its data", done=False)
        + " The server's own daily totals (traffic and downloads) stay, without whose they were.",
        "reapplied": True,
    }


def mark_bin_purged(db: Session, entry_ids: list[uuid.UUID]) -> None:
    """Bin entries whose subject a re-applied record deleted again: purged, snapshot dropped."""
    if not entry_ids:
        return
    from sonara.models import VaultSnapshot

    snapshots = [s for s in db.scalars(select(VaultRecycleBin.snapshot_id).where(
        VaultRecycleBin.id.in_(entry_ids), VaultRecycleBin.snapshot_id.isnot(None))) if s]  # fmt: skip
    db.execute(update(VaultRecycleBin).where(VaultRecycleBin.id.in_(entry_ids))
               .values(state="purged", purged_at=utcnow(), restorable=False, snapshot_id=None)
               .execution_options(synchronize_session=False))  # fmt: skip
    if snapshots:
        db.execute(delete(VaultSnapshot).where(VaultSnapshot.id.in_(snapshots)))
