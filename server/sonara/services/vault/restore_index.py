"""A small local index of a recovery point for the Explorer (restore builder; decisions §4, §11).

The point's catalog (gzip JSON lines, one record per line with ``"k"`` = kind) and the files lists of its chain are
read once by the ``reindex`` job into an SQLite file in the manifest cache
(``cache/<destination id>/index-<point id>.v<version>.sqlite``; written as ``.partial`` and renamed when complete). Requests
open it read-only and page with keyset cursors, so browsing a 50,000-track point needs neither the whole catalog in
memory nor any media download.

Catalog records the index understands (other keys are kept in ``data`` and shown in the detail view):

* every record: ``k`` (kind), ``id``; a name in ``name``, ``title`` or ``username``; an owner in ``owner_id``,
  ``owner`` or ``user_id`` (an id or ``{"id": …}``) for personal entities; ``deleted_at`` when trashed.
* tracks: ``album_id`` (or ``album: {"id"}``), ``artist_ids`` or ``artists`` (ids or ``{"id", "name"}``),
  ``explicit``, ``library_root_id`` (or ``root``), ``isrc``, ``mbid``. Library items without ``explicit`` or a
  root are hidden from people whose current restrictions would need them (never shown by guess).
* albums: ``artist_id`` (or ``album_artist_id``).

Kinds (``k`` aliases in :data:`KIND_ALIASES`): artists, albums, tracks, playlists, folders, collections, workflows,
blends, dashboards, reports, visualizer_presets, visualizer_collections, profiles, settings, users; a ``counts`` record goes to ``meta``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import VaultDestination, VaultJob, VaultRecoveryPoint
from sonara.services.vault import jobs, paths, restore_points

logger = logging.getLogger("sonara.vault.restore")

# 2: Blends (Phase 42); 3: Insights' dashboards and reports (Phase 43); 4: the Visualizer's presets and collections (Phase 44)
INDEX_VERSION = 4
BATCH = 1000
KINDS = ("artists", "albums", "tracks", "playlists", "folders", "collections", "workflows", "blends", "dashboards",
         "reports", "visualizer_presets", "visualizer_collections", "profiles", "settings", "users")  # fmt: skip
PERSONAL_KINDS = ("playlists", "folders", "collections", "workflows", "blends", "dashboards", "reports",
                  "visualizer_presets", "visualizer_collections")  # fmt: skip
LIBRARY_KINDS = ("artists", "albums", "tracks")
KIND_ALIASES = {
    "artist": "artists", "artists": "artists",
    "album": "albums", "albums": "albums",
    "track": "tracks", "tracks": "tracks", "recording": "tracks", "recordings": "tracks",
    "playlist": "playlists", "playlists": "playlists",
    "playlist_folder": "folders", "folder": "folders", "folders": "folders", "playlist_folders": "folders",
    "collection": "collections", "collections": "collections",
    "flow_workflow": "workflows", "workflow": "workflows", "workflows": "workflows",
    "blend": "blends", "blends": "blends",
    "insights_dashboard": "dashboards", "dashboards": "dashboards",
    "insights_report": "reports", "reports": "reports",
    "visualizer_preset": "visualizer_presets", "visualizer_presets": "visualizer_presets",
    "visualizer_collection": "visualizer_collections", "visualizer_collections": "visualizer_collections",
    "quality_profile": "profiles", "collection_profile": "profiles", "monitoring_profile": "profiles",
    "profile": "profiles", "profiles": "profiles",
    "settings": "settings", "settings_group": "settings", "setting": "settings",
    "user": "users", "users": "users",
}  # fmt: skip
# the entity type a kind's records are restored and hidden as (deletion records, recycle bin)
ENTITY_TYPES = {"artists": "artist", "albums": "album", "tracks": "track", "playlists": "playlist",
                "folders": "playlist_folder", "collections": "collection", "workflows": "flow_workflow",
                "blends": "blend", "dashboards": "insights_dashboard", "reports": "insights_report",
                "visualizer_presets": "visualizer_preset", "visualizer_collections": "visualizer_collection",
                "settings": "settings", "users": "user"}  # fmt: skip

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE records (
  kind TEXT NOT NULL, id TEXT NOT NULL, sort TEXT NOT NULL, name TEXT NOT NULL, search TEXT NOT NULL,
  subkind TEXT, owner TEXT, album_id TEXT, artist_id TEXT, explicit INTEGER, root TEXT, deleted INTEGER NOT NULL,
  digest TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (kind, id)
) WITHOUT ROWID;
CREATE TABLE links (track_id TEXT NOT NULL, artist_id TEXT NOT NULL, PRIMARY KEY (track_id, artist_id))
  WITHOUT ROWID;
CREATE TABLE files (
  t TEXT NOT NULL, id TEXT NOT NULL, track TEXT, root TEXT, path TEXT, size INTEGER, sha256 TEXT, obj TEXT,
  stored_size INTEGER, stored_sha256 TEXT, state TEXT, point TEXT NOT NULL, destination TEXT NOT NULL,
  data TEXT NOT NULL, PRIMARY KEY (t, id)
) WITHOUT ROWID;
"""
_INDEXES = """
CREATE INDEX ix_records_sort ON records (kind, sort, id);
CREATE INDEX ix_records_owner ON records (kind, owner, sort, id);
CREATE INDEX ix_records_album ON records (album_id) WHERE kind = 'tracks';
CREATE INDEX ix_links_artist ON links (artist_id, track_id);
CREATE INDEX ix_files_track ON files (track);
CREATE INDEX ix_files_sha ON files (sha256);
"""


class IndexUnavailable(Exception):
    """The point has no catalog to index."""


def index_path(destination_id: uuid.UUID | str, point_id: uuid.UUID | str) -> Path:
    return paths.cache_dir(destination_id) / f"index-{uuid.UUID(str(point_id))}.v{INDEX_VERSION}.sqlite"


def find_index(db: Session, point: VaultRecoveryPoint) -> Path | None:
    """The point's built index on any of its readable copies, or None."""
    for _copy, destination in restore_points.readable_copies(db, point):
        path = index_path(destination.id, point.id)
        if path.is_file():
            return path
    return None


def connect(path: Path) -> sqlite3.Connection:
    """Open an index read-only (temporary tables still work)."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@contextlib.contextmanager
def opened(path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


def ensure(db: Session, point: VaultRecoveryPoint, *, actor_id: uuid.UUID | None = None) -> tuple[Path | None,
                                                                                                 VaultJob | None]:  # fmt: skip
    """The point's index when it is built, else the (new or running) ``reindex`` job that builds it."""
    path = find_index(db, point)
    if path is not None:
        return path, None
    copies = restore_points.readable_copies(db, point)
    if not copies:
        from sonara.core.errors import Conflict

        raise Conflict("No destination holding this recovery point can be read right now.",
                       details={"reason": "point_unreadable"})  # fmt: skip
    destination = copies[0][1]
    job, _ = jobs.create_or_get(db, "reindex", job_key=f"reindex:{point.id}:{destination.id}", origin="manual",
                                actor_id=actor_id, point_id=point.id, destination_id=destination.id,
                                params={"point_id": str(point.id), "destination_id": str(destination.id)})  # fmt: skip
    return None, job


# --- reading catalog records ---------------------------------------------------------------------------------------


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("id")
    return None if value is None else str(value)


def _name(record: dict[str, Any]) -> str:
    for key in ("name", "title", "username", "label", "group"):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
    return str(record.get("id") or "")


def _artists(record: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(artist ids, artist names) of a track record."""
    ids: list[str] = []
    names: list[str] = []
    for value in record.get("artist_ids") or []:
        if value is not None:
            ids.append(str(value))
    for value in record.get("artists") or []:
        if isinstance(value, dict):
            if value.get("id") is not None and str(value["id"]) not in ids:
                ids.append(str(value["id"]))
            if isinstance(value.get("name"), str):
                names.append(value["name"])
        elif isinstance(value, str):
            names.append(value)
    if isinstance(record.get("artist"), str):
        names.append(record["artist"])
    return ids, names


def _explicit(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str) and value.lower() in ("explicit", "clean", "true", "false", "notexplicit"):
        return int(value.lower() in ("explicit", "true"))
    if isinstance(value, int):
        return int(value != 0)
    return None


def _digest(record: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"), default=str)
                          .encode("utf-8")).hexdigest()[:32]  # fmt: skip


def record_row(record: dict[str, Any]) -> tuple[Any, ...] | None:
    """The ``records`` row of a catalog record, or None when it isn't one the Explorer lists."""
    kind = KIND_ALIASES.get(str(record.get("k") or ""))
    if kind is None or record.get("id") is None:
        return None
    rid = str(record["id"])
    name = _name(record)
    owner = _text(record.get("owner_id") or record.get("owner") or record.get("user_id"))
    album_id = artist_id = None
    explicit = root = None
    terms = [name]
    if kind == "tracks":
        album = record.get("album")
        album_id = _text(record.get("album_id") or (album if isinstance(album, dict) else None))
        ids, names = _artists(record)
        artist_id = ids[0] if ids else None
        terms += names
        if isinstance(album, str):
            terms.append(album)
        elif isinstance(album, dict) and isinstance(album.get("title"), str):
            terms.append(album["title"])
        explicit = _explicit(record.get("explicit", record.get("explicit_status")))
        root = _text(record.get("library_root_id") or record.get("root_id") or record.get("root"))
    elif kind == "albums":
        artist_id = _text(record.get("artist_id") or record.get("album_artist_id"))
        if isinstance(record.get("artist"), str):
            terms.append(record["artist"])
    subkind = str(record["k"]) if kind == "profiles" else _text(record.get("kind"))
    search = " ".join(t for t in terms if t).casefold()
    data = {k: v for k, v in record.items() if k != "k"}
    return (kind, rid, name.casefold()[:200], name[:500], search[:2000], subkind, owner, album_id, artist_id,
            explicit, root, int(bool(record.get("deleted_at"))), _digest(record),
            json.dumps(data, separators=(",", ":"), default=str))  # fmt: skip


def _insert_records(conn: sqlite3.Connection, records: Iterable[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    batch: list[tuple[Any, ...]] = []
    link_batch: list[tuple[str, str]] = []
    meta: dict[str, Any] = {}

    def flush() -> None:
        conn.executemany("INSERT OR REPLACE INTO records VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
        conn.executemany("INSERT OR IGNORE INTO links VALUES (?,?)", link_batch)
        batch.clear()
        link_batch.clear()

    for record in records:
        if record.get("k") == "counts":
            meta["catalog_counts"] = {k: v for k, v in record.items() if k != "k"}
            continue
        row = record_row(record)
        if row is None:
            continue
        batch.append(row)
        counts[row[0]] = counts.get(row[0], 0) + 1
        if row[0] == "tracks":
            for artist in _artists(record)[0]:
                link_batch.append((row[1], artist))
        if len(batch) >= BATCH:
            flush()
    flush()
    for key, value in meta.items():
        conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value, default=str)))
    return counts


def _file_row(entry: dict[str, Any], point_id: str, destination_id: str) -> tuple[Any, ...]:
    return (str(entry.get("t") or "audio"), str(entry.get("id")), _text(entry.get("track")), _text(entry.get("root")),
            entry.get("path"), entry.get("size"), entry.get("sha256"), entry.get("obj"), entry.get("stored_size"),
            entry.get("stored_sha256"), entry.get("state"), point_id, destination_id,
            json.dumps({k: entry.get(k) for k in ("codec", "container", "sample_rate", "bit_depth", "bitrate",
                                                  "lossless", "duration_ms", "media_version")
                        if entry.get(k) is not None}, default=str))  # fmt: skip


def _insert_files(conn: sqlite3.Connection, entries: Iterable[dict[str, Any]], point_id: str,
                  destination_id: str) -> int:  # fmt: skip
    count = 0
    adds: list[tuple[Any, ...]] = []
    for entry in entries:
        if entry.get("id") is None:
            continue
        if entry.get("op") == "del":
            if adds:
                conn.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", adds)
                adds.clear()
            conn.execute("DELETE FROM files WHERE t = ? AND id = ?", (str(entry.get("t") or "audio"),
                                                                     str(entry["id"])))  # fmt: skip
            continue
        adds.append(_file_row(entry, point_id, destination_id))
        count += 1
        if len(adds) >= BATCH:
            conn.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", adds)
            adds.clear()
    if adds:
        conn.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", adds)
    return count


def build(db: Session, point: VaultRecoveryPoint, destination: VaultDestination) -> Path:
    """Build the point's index on ``destination`` (workers: downloads and decrypts the catalog and files lists)."""
    source = restore_points.open_point(db, point, destination_id=destination.id)
    target = index_path(destination.id, point.id)
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    conn = sqlite3.connect(partial)
    try:
        conn.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + _SCHEMA)
        catalog = restore_points.catalog_file(db, source)
        counts: dict[str, int] = {}
        if catalog is not None:
            counts = _insert_records(conn, restore_points.file_entries(catalog))
        files = 0
        for member in restore_points.chain(db, point):
            member_source = source if member.id == point.id else _open_member(db, member, destination)
            listing = restore_points.files_file(db, member_source)
            if listing is not None:
                files = _insert_files(conn, restore_points.file_entries(listing), str(member.id),
                                      str(member_source.destination.id))  # fmt: skip
        conn.executescript(_INDEXES)
        meta = {"version": INDEX_VERSION, "point_id": str(point.id), "has_catalog": catalog is not None,
                "counts": counts, "files": conn.execute("SELECT count(*) FROM files").fetchone()[0],
                "files_listed": files, "has_database": source.part("database") is not None,
                "has_config": source.part("config") is not None, "categories": list(point.categories or [])}  # fmt: skip
        conn.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)",
                         [(k, json.dumps(v)) for k, v in meta.items()])  # fmt: skip
        conn.commit()
    finally:
        conn.close()
    os.replace(partial, target)
    return target


def _open_member(db: Session, member: VaultRecoveryPoint,
                 destination: VaultDestination) -> restore_points.PointSource:  # fmt: skip
    """A chain member on the same destination when it is there (object names are per destination), else any."""
    try:
        return restore_points.open_point(db, member, destination_id=destination.id)
    except Exception:
        return restore_points.open_point(db, member)


def meta(conn: sqlite3.Connection) -> dict[str, Any]:
    return {row["key"]: json.loads(row["value"]) for row in conn.execute("SELECT key, value FROM meta")}


def remove_for_point(point_id: uuid.UUID | str) -> int:
    """Remove a point's indexes from every destination's cache (the point is gone)."""
    removed = 0
    cache = paths.area("cache")
    if not cache.is_dir():
        return 0
    for folder in cache.iterdir():
        for path in folder.glob(f"index-{point_id}.v*.sqlite*"):
            path.unlink(missing_ok=True)
            removed += 1
    return removed


# --- the reindex job ---------------------------------------------------------------------------------------------


def _reindex(ctx: jobs.JobContext) -> dict[str, Any]:
    db = ctx.db
    params = ctx.params
    point = db.get(VaultRecoveryPoint, uuid.UUID(params["point_id"]))
    destination = db.get(VaultDestination, uuid.UUID(params["destination_id"]))
    if point is None or destination is None or point.status not in restore_points.READABLE_POINTS:
        ctx.fail("The recovery point or its destination is gone.")
    ctx.job.step = "indexing"
    db.commit()
    path = build(db, point, destination)
    with opened(path) as conn:
        info = meta(conn)
    return {"records": sum(info.get("counts", {}).values()), "files": info.get("files", 0)}


def _clean_indexes(db: Session) -> dict[str, Any]:
    """Remove cached indexes of points that no longer exist or can't be read, and those an older version built."""
    from sqlalchemy import select

    cache = paths.area("cache")
    if not cache.is_dir():
        return {"removed": 0}
    live = {str(p) for p in db.scalars(select(VaultRecoveryPoint.id).where(
        VaultRecoveryPoint.status.in_(restore_points.READABLE_POINTS)))}  # fmt: skip
    removed = 0
    for folder in cache.iterdir():
        if not folder.is_dir():
            continue
        for path in folder.glob("index-*.sqlite*"):
            point_id = path.name[len("index-") :].split(".", 1)[0]
            if point_id not in live or f".v{INDEX_VERSION}.sqlite" not in path.name:
                path.unlink(missing_ok=True)
                removed += 1
    return {"removed": removed}


jobs.register("reindex", _reindex)


def _register_maintenance() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("restore.index_cleanup", _clean_indexes, order=880)


_register_maintenance()
