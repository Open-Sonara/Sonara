"""The Explorer: browse a recovery point without restoring it, compare points, changes between dates (restore
builder; decisions §11, spec 55.26).

Everything reads the point's local index (:mod:`restore_index`); when it isn't built yet the answer says
``preparing`` and names the ``reindex`` job. Current authorization applies to historical data:

* ``vault.manage`` sees the library and everyone's entities, users and settings groups;
* everyone else sees library items (artists, albums, tracks) their current restrictions allow (explicit content,
  library roots; an item the catalog can't prove allowed is hidden), their own playlists, folders, collections and
  workflows, and, with ``vault.restore``, profiles, library-wide collections and the media list;
* subjects of deletion records (``deletions.hidden_subjects``: deleted users and everything they owned, purged
  items) are never shown, whoever asks.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Forbidden, NotFound
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    MigrationJob,
    User,
    VaultDeletionRecord,
    VaultJob,
    VaultOperation,
    VaultRecoveryPoint,
    VaultRecycleBin,
)
from sonara.services import restrictions as restrictions_service
from sonara.services.vault import restore_index, restore_points
from sonara.services.vault.restore_index import ENTITY_TYPES, KINDS, LIBRARY_KINDS, PERSONAL_KINDS

MANAGER_KINDS = ("users", "settings")
RESTORER_KINDS = ("profiles",)
CHANGES = ("added", "removed", "modified")
MAX_HIDDEN = 200_000

__all__ = ["Viewer", "changes", "compare", "contents", "detail", "point_summary", "section", "viewer"]


@dataclass
class Viewer:
    user: User
    manager: bool
    restorer: bool
    hide_explicit: bool = False
    root_ids: tuple[str, ...] = ()
    hidden: list[tuple[str, str]] = field(default_factory=list)  # (index kind or "*", id)
    hidden_owners: set[str] = field(default_factory=set)
    deleted_setups: list[tuple[str, datetime]] = field(default_factory=list)  # Insights' (owner, until when)

    @property
    def restricted(self) -> bool:
        return not self.manager and (self.hide_explicit or bool(self.root_ids))

    def may_see_kind(self, kind: str) -> bool:
        if kind in MANAGER_KINDS:
            return self.manager
        if kind in RESTORER_KINDS or kind == "media":
            return self.restorer
        return kind in KINDS


_KIND_BY_ENTITY = {v: k for k, v in ENTITY_TYPES.items()} | {
    "recording": "tracks", "track_purge": "tracks", "quality_profile": "profiles", "collection_profile": "profiles",
    "smart_playlist": "playlists", "workflow": "workflows",
}  # fmt: skip


def viewer(db: Session, user: User) -> Viewer:
    """Who is looking: their Vault permissions, current restrictions and the subjects nobody may see."""
    from sonara.services.vault import deletions

    codes = user.permission_codes
    manager = "vault.manage" in codes
    found = Viewer(user=user, manager=manager, restorer=manager or "vault.restore" in codes)
    if not manager:
        limits = restrictions_service.of(user)
        found.hide_explicit = bool(limits.hide_explicit)
        found.root_ids = tuple(str(r) for r in limits.library_root_ids)
    for key, subjects in (deletions.hidden_subjects(db) or {}).items():
        for subject in list(subjects)[:MAX_HIDDEN]:
            entity, _, sid = str(subject).rpartition(":")
            entity = entity or key
            if entity == "user":
                found.hidden_owners.add(sid)
            found.hidden.append((_KIND_BY_ENTITY.get(entity, "*"), sid))
    from sonara.services.insights import vault as insights_vault

    setups = insights_vault.deleted_setups(db)
    found.deleted_setups = setups if manager else [s for s in setups if s[0] == str(user.id)]
    return found


def point_summary(point: VaultRecoveryPoint) -> dict[str, Any]:
    return {"id": point.id, "kind": point.kind, "status": point.status, "created_at": point.created_at,
            "completed_at": point.completed_at, "categories": list(point.categories or []), "note": point.note}  # fmt: skip


# --- SQL over the index --------------------------------------------------------------------------------------------


def _prepare(conn: sqlite3.Connection, who: Viewer) -> None:
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS hidden_ids (kind TEXT NOT NULL, id TEXT NOT NULL)")
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS hidden_owners (id TEXT PRIMARY KEY)")
    conn.execute("DELETE FROM temp.hidden_ids")
    conn.execute("DELETE FROM temp.hidden_owners")
    conn.executemany("INSERT INTO temp.hidden_ids VALUES (?, ?)", who.hidden)
    conn.executemany("INSERT OR IGNORE INTO temp.hidden_owners VALUES (?)", [(o,) for o in who.hidden_owners])
    conn.execute("CREATE INDEX IF NOT EXISTS temp.ix_hidden_ids ON hidden_ids (id)")


def _track_allowed(who: Viewer, alias: str, params: list[Any]) -> str:
    parts = ["1"]
    if who.hide_explicit:
        parts.append(f"{alias}.explicit = 0")
    if who.root_ids:
        parts.append(f"{alias}.root IN ({','.join('?' * len(who.root_ids))})")
        params.extend(who.root_ids)
    return " AND ".join(parts)


def _visible(who: Viewer, kind: str, alias: str, schema: str, params: list[Any]) -> str:
    """The condition that a ``records`` row of ``kind`` (as ``alias`` in ``schema``) may be shown to ``who``."""
    if not who.may_see_kind(kind):
        return "0"
    parts = [f"NOT EXISTS (SELECT 1 FROM temp.hidden_ids h WHERE h.id = {alias}.id AND h.kind IN ({alias}.kind, '*'))",  # noqa: S608
             f"({alias}.owner IS NULL OR {alias}.owner NOT IN (SELECT id FROM temp.hidden_owners))"]  # noqa: S608 - fixed SQL, values bound  # fmt: skip
    if kind == "users":
        parts.append(f"{alias}.id NOT IN (SELECT id FROM temp.hidden_owners)")  # noqa: S608
    if kind in ("dashboards", "reports"):  # Phase 43: what its owner deleted for good since
        for owner, at in who.deleted_setups:
            parts.append(
                f"NOT ({alias}.owner = ? AND julianday(json_extract({alias}.data, '$.created_at')) <= julianday(?))"
            )
            params.extend([owner, at.isoformat()])
    if kind in PERSONAL_KINDS and not who.manager:
        if who.restorer:
            parts.append(f"({alias}.owner = ? OR {alias}.owner IS NULL)")
        else:
            parts.append(f"{alias}.owner = ?")
        params.append(str(who.user.id))
    if kind in LIBRARY_KINDS and who.restricted:
        if kind == "tracks":
            parts.append(_track_allowed(who, alias, params))
        elif kind == "albums":
            cond = _track_allowed(who, "t", params)
            parts.append(f"EXISTS (SELECT 1 FROM {schema}.records t WHERE t.kind = 'tracks' "  # noqa: S608
                         f"AND t.album_id = {alias}.id AND {cond})")  # fmt: skip
        else:
            cond = _track_allowed(who, "t", params)
            parts.append(f"EXISTS (SELECT 1 FROM {schema}.links l JOIN {schema}.records t ON t.kind = 'tracks' "  # noqa: S608
                         f"AND t.id = l.track_id WHERE l.artist_id = {alias}.id AND {cond})")  # fmt: skip
    return " AND ".join(parts)


def _like(q: str) -> str:
    escaped = q.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _keyset(cursor: str | None, alias: str, params: list[Any]) -> str:
    if not cursor:
        return "1"
    sort, rid = decode_cursor(cursor, 2)
    params.extend([str(sort), str(sort), str(rid)])
    return f"({alias}.sort > ? OR ({alias}.sort = ? AND {alias}.id > ?))"


def _item(row: sqlite3.Row, who: Viewer, *, full: bool = False) -> dict[str, Any]:
    data = json.loads(row["data"])
    owner = row["owner"]
    if row["kind"] == "blends" and owner != str(who.user.id):  # only its people know who runs a Blend
        owner = None
        data.pop("owner_id", None)
    item: dict[str, Any] = {"kind": row["kind"], "id": row["id"], "name": row["name"], "owner_id": owner,
                            "deleted": bool(row["deleted"])}  # fmt: skip
    if row["subkind"]:
        item["type"] = row["subkind"]
    for key in ("artists", "album", "duration_ms", "isrc", "mbid", "musicbrainz_id", "entry_count", "scope",
                "enabled", "is_active", "track_count", "year", "explicit"):  # fmt: skip
        if key in data:
            item[key] = data[key]
    if full:
        item["data"] = data
    return item


def _index_or_preparing(
    db: Session, point: VaultRecoveryPoint, user: User
) -> tuple[Path | None, VaultJob | None]:
    return restore_index.ensure(db, point, actor_id=user.id)


def _preparing(point: VaultRecoveryPoint, job: VaultJob | None) -> dict[str, Any]:
    return {"state": "preparing", "point": point_summary(point), "job_id": job.id if job else None,
            "message": "This recovery point's contents are being read. Try again in a moment."}  # fmt: skip


# --- contents ------------------------------------------------------------------------------------------------------


def contents(
    db: Session,
    user: User,
    point_id: uuid.UUID,
    *,
    kind: str | None,
    q: str | None = None,
    owner_id: uuid.UUID | None = None,
    album_id: str | None = None,
    artist_id: str | None = None,
    include_deleted: bool = True,
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """A page of one kind of the point's contents (or only the per-kind counts when ``kind`` is None)."""
    point = restore_points.get_point(db, point_id)
    who = viewer(db, user)
    if kind is not None and kind != "media" and kind not in KINDS:
        raise BadRequest("Unknown kind.", details={"kinds": [*KINDS, "media"]})
    if kind is not None and not who.may_see_kind(kind):
        raise Forbidden("You don't have permission to see this part of the recovery point.")
    path, job = _index_or_preparing(db, point, user)
    if path is None:
        return _preparing(point, job)
    with restore_index.opened(path) as conn:
        _prepare(conn, who)
        info = restore_index.meta(conn)
        counts: dict[str, int] = {}
        for each in KINDS:
            if who.may_see_kind(each):
                params: list[Any] = [each]
                cond = _visible(who, each, "r", "main", params)
                counts[each] = conn.execute(f"SELECT count(*) FROM records r WHERE r.kind = ? AND {cond}",  # noqa: S608
                                            params).fetchone()[0]  # fmt: skip
        if who.restorer:
            counts["media"] = conn.execute("SELECT count(*) FROM files").fetchone()[0]
        answer: dict[str, Any] = {"state": "ready", "point": point_summary(point), "counts": counts,
                                  "has_catalog": bool(info.get("has_catalog")),
                                  "has_database": bool(info.get("has_database")),
                                  "has_config": bool(info.get("has_config")), "items": [], "next_cursor": None}  # fmt: skip
        if kind is None:
            return answer
        if kind == "media":
            answer["items"], answer["next_cursor"] = _media_page(conn, q, cursor, limit)
            return answer
        params = [kind]
        where = ["r.kind = ?", _visible(who, kind, "r", "main", params)]
        if q:
            where.append("r.search LIKE ? ESCAPE '\\'")
            params.append(_like(q[:200]))
        if owner_id is not None:
            where.append("r.owner = ? AND (r.kind <> 'blends' OR r.owner = ?)")
            params.extend([str(owner_id), str(user.id)])
        if album_id:
            where.append("r.album_id = ?")
            params.append(album_id)
        if artist_id:
            if kind == "tracks":
                where.append("r.id IN (SELECT track_id FROM links WHERE artist_id = ?)")
            else:
                where.append("r.artist_id = ?")
            params.append(artist_id)
        if not include_deleted:
            where.append("r.deleted = 0")
        where.append(_keyset(cursor, "r", params))
        params.append(limit)
        rows = conn.execute(f"SELECT * FROM records r WHERE {' AND '.join(where)} ORDER BY r.sort, r.id LIMIT ?",  # noqa: S608
                            params).fetchall()  # fmt: skip
        answer["items"] = [_item(row, who) for row in rows]
        if len(rows) == limit:
            answer["next_cursor"] = encode_cursor([rows[-1]["sort"], rows[-1]["id"]])
        return answer


def _media_page(conn: sqlite3.Connection, q: str | None, cursor: str | None,
                limit: int) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    params: list[Any] = []
    where = ["1"]
    if q:
        where.append("lower(coalesce(f.path, '')) LIKE ? ESCAPE '\\'")
        params.append(_like(q[:200]))
    if cursor:
        t, fid = decode_cursor(cursor, 2)
        where.append("(f.t > ? OR (f.t = ? AND f.id > ?))")
        params += [str(t), str(t), str(fid)]
    params.append(limit)
    rows = conn.execute(f"SELECT f.*, r.name AS track_name FROM files f LEFT JOIN records r ON r.kind = 'tracks' "  # noqa: S608
                        f"AND r.id = f.track WHERE {' AND '.join(where)} ORDER BY f.t, f.id LIMIT ?",
                        params).fetchall()  # fmt: skip
    items = [_file_item(row) | {"track_name": row["track_name"]} for row in rows]
    return items, (encode_cursor([rows[-1]["t"], rows[-1]["id"]]) if len(rows) == limit else None)


def _file_item(row: sqlite3.Row) -> dict[str, Any]:
    """A files row as shown: no object names (they are the destination's), the relative path's file name only."""
    path = row["path"] or ""
    return {"type": row["t"], "id": row["id"], "track_id": row["track"], "library_root_id": row["root"],
            "file_name": path.replace("\\", "/").rsplit("/", 1)[-1] or None, "relative_path": path or None,
            "size": row["size"], "sha256": row["sha256"], "state": row["state"], "point_id": row["point"],
            **json.loads(row["data"] or "{}")}  # fmt: skip


def detail(db: Session, user: User, point_id: uuid.UUID, kind: str, entity_id: str) -> dict[str, Any]:
    """One entity of the point as recorded: its catalog record, and for tracks the media the point holds; 404 when
    the person may not see it."""
    point = restore_points.get_point(db, point_id)
    who = viewer(db, user)
    if kind not in KINDS or not who.may_see_kind(kind):
        raise NotFound("Not found in this recovery point.")
    path, job = _index_or_preparing(db, point, user)
    if path is None:
        return _preparing(point, job)
    with restore_index.opened(path) as conn:
        _prepare(conn, who)
        params: list[Any] = [kind, entity_id]
        cond = _visible(who, kind, "r", "main", params)
        row = conn.execute(
            f"SELECT * FROM records r WHERE r.kind = ? AND r.id = ? AND {cond}",  # noqa: S608
            params,
        ).fetchone()
        if row is None:
            raise NotFound("Not found in this recovery point.")
        item = _item(row, who, full=True)
        if kind == "tracks":
            files = conn.execute("SELECT * FROM files WHERE track = ? ORDER BY t, id LIMIT 50", (entity_id,))
            item["media"] = [_file_item(f) for f in files]
        if kind == "playlists":
            item["data"]["entries"] = playlist_entries(conn, who, item["data"].get("entries") or [])
        item["point"] = point_summary(point)
        item["state"] = "ready"
        return item


def entry_dict(entry: Any) -> dict[str, Any]:
    """A playlist entry of the catalog as an object. The catalog writes entries as ``[track id | null, title,
    artist]`` arrays (``engine_catalog``); older or hand-made catalogs may hold objects (``track_id`` or ``track``)."""
    if isinstance(entry, dict):
        tid = entry.get("track_id") or entry.get("track")
        return {**entry, "track_id": None if tid is None else str(tid)}
    if isinstance(entry, (list, tuple)):
        values = [*entry, None, None, None][:3]
        return {
            "track_id": None if values[0] is None else str(values[0]),
            "title": values[1],
            "artist": values[2],
        }
    return {"track_id": None, "title": None, "artist": None}


def playlist_entries(conn: sqlite3.Connection, who: Viewer, raw: list[Any]) -> list[dict[str, Any]]:
    """A playlist record's entries as objects with ``in_point`` (the point holds the track and the person may see
    it). An entry whose track the point holds but the person may not see now (restrictions, deletion records) is
    ``hidden``: its names are left out."""
    entries = [entry_dict(e) for e in raw]
    ids = list(dict.fromkeys(e["track_id"] for e in entries if e["track_id"]))
    present: set[str] = set()
    visible: set[str] = set()
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        marks = ",".join("?" * len(chunk))
        present.update(r[0] for r in conn.execute(
            f"SELECT r.id FROM records r WHERE r.kind = 'tracks' AND r.id IN ({marks})", chunk))  # noqa: S608  # fmt: skip
        params: list[Any] = ["tracks", *chunk]
        cond = _visible(who, "tracks", "r", "main", params)
        visible.update(r[0] for r in conn.execute(
            f"SELECT r.id FROM records r WHERE r.kind = ? AND r.id IN ({marks}) AND {cond}", params))  # noqa: S608  # fmt: skip
    for entry in entries:
        tid = entry["track_id"]
        entry["in_point"] = tid is not None and tid in visible
        if tid is not None and tid in present and tid not in visible:
            entry.update(hidden=True, title=None, artist=None)
    return entries


# --- compare and changes -------------------------------------------------------------------------------------------


def _ordered(db: Session, a_id: uuid.UUID, b_id: uuid.UUID) -> tuple[VaultRecoveryPoint, VaultRecoveryPoint]:
    a = restore_points.get_point(db, a_id)
    b = restore_points.get_point(db, b_id)
    return (a, b) if a.created_at <= b.created_at else (b, a)


def compare(
    db: Session,
    user: User,
    from_id: uuid.UUID,
    to_id: uuid.UUID,
    *,
    kind: str | None = None,
    change: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """What changed between two points (the older one first): per-kind counts of added, removed and modified
    entities, and a page of one kind and change when asked."""
    if from_id == to_id:
        raise BadRequest("Pick two different recovery points.")
    if (kind is None) != (change is None):
        raise BadRequest("Give both kind and change to list items.")
    if change is not None and change not in CHANGES:
        raise BadRequest("Unknown change.", details={"changes": list(CHANGES)})
    older, newer = _ordered(db, from_id, to_id)
    who = viewer(db, user)
    if kind is not None and (kind not in KINDS or not who.may_see_kind(kind)):
        raise Forbidden("You don't have permission to see this part of the recovery points.")
    path_a, job_a = _index_or_preparing(db, older, user)
    path_b, job_b = _index_or_preparing(db, newer, user)
    answer: dict[str, Any] = {"from": point_summary(older), "to": point_summary(newer)}
    if path_a is None or path_b is None:
        return answer | {"state": "preparing", "job_ids": [j.id for j in (job_a, job_b) if j is not None],
                         "message": "The recovery points' contents are being read. Try again in a moment."}  # fmt: skip
    with restore_index.opened(path_a) as conn:
        conn.execute("ATTACH DATABASE ? AS b", (f"{path_b.resolve().as_uri()}?mode=ro",))
        _prepare(conn, who)
        counts: dict[str, dict[str, int]] = {}
        for each in KINDS:
            if not who.may_see_kind(each):
                continue
            counts[each] = {
                c: conn.execute(*_change_query(who, each, c, count=True)).fetchone()[0] for c in CHANGES
            }
        answer |= {"state": "ready", "counts": counts, "items": [], "next_cursor": None}
        if kind is not None and change is not None:
            sql, params = _change_query(who, kind, change, cursor=cursor, limit=limit)
            rows = conn.execute(sql, params).fetchall()
            answer["items"] = [_item(r, who) | {"change": change} for r in rows]
            if len(rows) == limit:
                answer["next_cursor"] = encode_cursor([rows[-1]["sort"], rows[-1]["id"]])
        return answer


def _change_query(who: Viewer, kind: str, change: str, *, count: bool = False, cursor: str | None = None,
                  limit: int = 50) -> tuple[str, list[Any]]:  # fmt: skip
    params: list[Any] = [kind]
    if change == "added":
        shown, schema = "n", "b"
        base = ("FROM b.records n WHERE n.kind = ? AND NOT EXISTS (SELECT 1 FROM main.records o "
                "WHERE o.kind = n.kind AND o.id = n.id)")  # fmt: skip
    elif change == "removed":
        shown, schema = "o", "main"
        base = ("FROM main.records o WHERE o.kind = ? AND NOT EXISTS (SELECT 1 FROM b.records n "
                "WHERE n.kind = o.kind AND n.id = o.id)")  # fmt: skip
    else:
        shown, schema = "n", "b"
        base = ("FROM b.records n JOIN main.records o ON o.kind = n.kind AND o.id = n.id "
                "WHERE n.kind = ? AND o.digest <> n.digest")  # fmt: skip
    cond = _visible(who, kind, shown, schema, params)
    if count:
        return f"SELECT count(*) {base} AND {cond}", params
    keyset = _keyset(cursor, shown, params)
    params.append(limit)
    return (
        f"SELECT {shown}.* {base} AND {cond} AND {keyset} ORDER BY {shown}.sort, {shown}.id LIMIT ?",
        params,
    )


def _nearest(db: Session, when: datetime) -> VaultRecoveryPoint | None:
    readable = (VaultRecoveryPoint.status.in_(restore_points.READABLE_POINTS),
                VaultRecoveryPoint.kind.notin_(("media", "configuration")))  # fmt: skip
    before = db.scalar(select(VaultRecoveryPoint).where(*readable, VaultRecoveryPoint.created_at <= when)
                       .order_by(VaultRecoveryPoint.created_at.desc()).limit(1))  # fmt: skip
    after = db.scalar(select(VaultRecoveryPoint).where(*readable, VaultRecoveryPoint.created_at > when)
                      .order_by(VaultRecoveryPoint.created_at.asc()).limit(1))  # fmt: skip
    if before is None or after is None:
        return before or after
    return before if when - before.created_at <= after.created_at - when else after


def changes(
    db: Session,
    user: User,
    since: datetime,
    until: datetime,
    *,
    kind: str | None = None,
    change: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """What changed between two dates: the comparison of the recovery points nearest to them (the answer names the
    points used and how far each is from the date asked)."""
    if until <= since:
        raise BadRequest("The end date must be after the start date.")
    first = _nearest(db, since)
    last = _nearest(db, until)
    if first is None or last is None:
        raise NotFound("No recovery points to compare.")
    if first.id == last.id:
        return {"state": "ready", "from": point_summary(first), "to": point_summary(last), "same_point": True,
                "counts": {}, "items": [], "next_cursor": None,
                "message": "The same recovery point is nearest to both dates, so there is nothing to compare."}  # fmt: skip
    answer = compare(db, user, first.id, last.id, kind=kind, change=change, cursor=cursor, limit=limit)
    answer["requested"] = {"from": since, "to": until}
    answer["offset_s"] = {"from": abs((first.created_at - since).total_seconds()),
                          "to": abs((last.created_at - until).total_seconds())}  # fmt: skip
    return answer


def migration_comparison(db: Session, user: User, job: MigrationJob) -> dict[str, Any] | None:
    """The post-migration comparison linked from a migration run (§55.32): the recovery point made before the import
    (its ``migration.import`` protected operation; otherwise the newest point before the run started) and the newest
    point made after the run finished. ``state`` says what's missing: ``no_point_before`` (nothing to compare from),
    ``running`` (the run hasn't finished), ``needs_point`` (no point since it finished) or ``ready``. ``None`` without
    ``vault.use`` or for runs that don't import (rollbacks, export bundles, runs that never started)."""
    if not user.has_permission("vault.use") or job.kind not in ("import", "sync") or job.started_at is None:
        return None
    readable = (VaultRecoveryPoint.status.in_(restore_points.READABLE_POINTS),
                VaultRecoveryPoint.kind.notin_(("media", "configuration")))  # fmt: skip
    until = job.finished_at or datetime.now(UTC)
    before = db.scalar(select(VaultRecoveryPoint).join(VaultOperation, VaultRecoveryPoint.operation_id == VaultOperation.id)
                       .where(*readable, VaultOperation.kind == "migration.import",
                              VaultRecoveryPoint.created_at >= job.created_at, VaultRecoveryPoint.created_at <= until)
                       .order_by(VaultRecoveryPoint.created_at.asc()).limit(1))  # fmt: skip
    protected = before is not None
    if before is None:
        before = db.scalar(select(VaultRecoveryPoint).where(*readable, VaultRecoveryPoint.created_at <= job.started_at)
                           .order_by(VaultRecoveryPoint.created_at.desc()).limit(1))  # fmt: skip
    after = None
    if job.finished_at is not None:
        after = db.scalar(select(VaultRecoveryPoint).where(*readable, VaultRecoveryPoint.created_at >= job.finished_at)
                          .order_by(VaultRecoveryPoint.created_at.desc()).limit(1))  # fmt: skip
    if before is None:
        state = "no_point_before"
    elif job.finished_at is None:
        state = "running"
    elif after is None:
        state = "needs_point"
    else:
        state = "ready"
    return {"state": state, "from_point_id": before.id if before else None,
            "from_created_at": before.created_at if before else None, "from_migration_point": protected,
            "to_point_id": after.id if after else None, "to_created_at": after.created_at if after else None}  # fmt: skip


# --- sections: deleted entities, configuration, operation records ------------------------------------------------


def section(db: Session, user: User, point_id: uuid.UUID, name: str, *, limit: int = 50,
            cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    point = restore_points.get_point(db, point_id)
    who = viewer(db, user)
    if name == "deleted":
        return _deleted(db, who, point, limit, cursor)
    if name == "configuration":
        if not who.manager:
            raise Forbidden("Only Vault managers can see configuration.")
        source = restore_points.open_point(db, point)
        document = restore_points.config_document(db, source)
        if document is None:
            return {"point": point_summary(point), "available": False, "groups": []}
        from sonara.services.migrate.sonara_data import scrub

        # Scrubbed by the engine when written; scrubbed again here so nothing secret-looking is ever answered.
        groups = [{"name": key, "values": scrub(value)} for key, value in sorted(document.items())
                  if key not in ("format", "version")]  # fmt: skip
        return {"point": point_summary(point), "available": True, "groups": groups}
    if name == "operations":
        query = select(VaultOperation).where(or_(VaultOperation.point_id == point.id,
                                                 VaultOperation.created_at >= point.created_at))  # fmt: skip
        if not who.manager:
            query = query.where(VaultOperation.actor_id == user.id)
        rows = db.scalars(query.order_by(VaultOperation.created_at.desc()).limit(limit)).all()
        return {"point": point_summary(point), "items": [
            {"id": r.id, "kind": r.kind, "status": r.status, "summary": r.summary, "origin": r.origin,
             "created_at": r.created_at, "finished_at": r.finished_at, "this_point": r.point_id == point.id}
            for r in rows]}  # fmt: skip
    raise BadRequest("Unknown section.", details={"sections": ["deleted", "configuration", "operations"]})


def _deleted(
    db: Session, who: Viewer, point: VaultRecoveryPoint, limit: int, cursor: str | None
) -> dict[str, Any]:
    """Entities deleted since the point: recycle bin entries (one's own without ``vault.manage``) and, for managers,
    deletion record counts by kind (no subjects: deletion records carry no personal details here)."""
    query = select(VaultRecycleBin).where(VaultRecycleBin.created_at >= point.created_at,
                                          VaultRecycleBin.state == "trashed")  # fmt: skip
    if not who.manager:
        query = query.where(VaultRecycleBin.owner_id == who.user.id)
    hidden = {sid for _, sid in who.hidden}
    rows = [r for r in db.scalars(query.order_by(VaultRecycleBin.created_at.desc()).limit(limit)).all()
            if r.entity_id not in hidden and str(r.owner_id) not in who.hidden_owners]  # fmt: skip
    answer: dict[str, Any] = {"point": point_summary(point), "recycle_bin": [
        {"id": r.id, "entity_type": r.entity_type, "entity_id": r.entity_id, "label": r.label,
         "deleted_at": r.created_at, "restorable": r.restorable, "expires_at": r.expires_at} for r in rows]}  # fmt: skip
    if who.manager:
        counts = db.execute(select(VaultDeletionRecord.kind, func.count()).where(
            VaultDeletionRecord.created_at >= point.created_at).group_by(VaultDeletionRecord.kind)).all()  # fmt: skip
        answer["deletion_records"] = dict(counts)
    return answer
