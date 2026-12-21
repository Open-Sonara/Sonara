"""Selective restore of entities: what each restorable type is made of, how it is read from a staging database and
put into the live one under a conflict policy (restore builder; decisions §11, audit-granular §9, VG30/VG31).

An entity is a rowgraph snapshot taken from the staging database (the root row and everything that cascades from it,
minus derived or transient tables), plus, for a recording, its audio file rows and the artist and album rows it needs.
Before anything is written to the live database:

* **dependencies** are resolved: an artist or album already in the library (same id, MusicBrainz id, or normalized
  name and album artist) is used as is (the snapshot's references are remapped to it), else the staged row comes
  along (that row only: nothing else of the artist or album);
* **dangling references** are fixed: a reference to a row that exists neither in the snapshot nor live (a user who
  was deleted, a track that is gone) is cleared when the column allows it, else the row is left out with everything
  that refers to it, so deleted users stay deleted and nothing points nowhere;
* **identity**: a recording that isn't live under its id is matched against the library with
  ``migrate.identity.resolve(db, None, …)`` (the same code Migration uses: MusicBrainz id, ISRC, the file's SHA-256,
  names), so a re-imported recording is recognised.

Conflict policies (``CONFLICT_POLICIES``), for an entity that exists live (same id or identity match):

* ``missing_only``: leave it; only entities that are absent are restored;
* ``keep_current``: keep every live row; add the backup's rows that are missing (a playlist's removed entries come
  back at the end, a recording's deleted ratings come back);
* ``merge``: ``keep_current``, and empty live values (null) are filled from the backup (never ids, references,
  timestamps, states);
* ``use_backup``: the live entity is replaced by the backup's (same ids); live audio file rows stay as they are;
* ``copy``: the backup comes back as a new entity with new ids (rowgraph ``copy`` mode) beside the live one;
* ``ask``: the person chooses one of the above (or ``skip``) per conflicting entity when starting.

A Blend (Phase 42) is the exception: people agreed to take part in it, so a restore never changes who is in one that
still exists, or copies one (``services/blend/vault.py``).

Every policy that changes an existing live entity takes a ``restore_safety`` rowgraph snapshot of it first (owner:
the restore), so :func:`undo` can put it back. Each entity is applied in its own transaction.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.services.vault import rowgraph
from sonara.services.vault.rowgraph import Snapshot, TableData

logger = logging.getLogger("sonara.vault.restore")

POLICY_ACTIONS = ("missing_only", "keep_current", "merge", "use_backup", "copy", "skip")
MAX_ENTITY_ROWS = 100_000
WORKFLOW_REVIEW = "Restored from a recovery point: review it before turning it on."

# derived, cached or transient rows that are recomputed (or mean nothing) after a restore
TRACK_SKIP = ("playback_queue_entries", "duplicate_ignores", "duplicate_members", "discovery_candidates",
              "module_analysis_results", "missing_original_records", "original_candidate_rejections",
              "quality_upgrade_candidates", "quality_watchlist", "recording_matches", "recording_quality_status",
              "recording_similarity_scores", "virtual_tracks", "track_genre_suggestions", "track_recognitions",
              "track_enrichment")  # fmt: skip
ALBUM_SKIP = ("release_edition_stats", "track_releases")
# the columns merge never fills from a backup
_NO_FILL_SUFFIXES = ("_at", "_by_id", "_id")
_NO_FILL = {"id", "status", "state", "available", "enabled", "suspended", "suspended_reason", "deleted_reason",
            "search_text", "search_vector", "title_key", "version", "draft_revision", "current_version",
            "consecutive_failures", "entry_count", "duration_ms_total"}  # fmt: skip


@dataclass(frozen=True)
class Spec:
    """A restorable entity type."""

    type: str
    table: str
    entity_type: str  # vault_snapshots / deletion records / recycle bin naming
    scope: str  # library | personal | config | media
    label_column: str = "name"
    owner_column: str | None = None
    skip: tuple[str, ...] = ()
    identity: bool = False
    owner_sql: str | None = None  # for types without an owner column: whose it is (``:i``: the id)
    copyable: bool = True


SPECS: dict[str, Spec] = {
    "recording": Spec("recording", "tracks", "track", "library", "title", skip=TRACK_SKIP, identity=True),
    "album": Spec("album", "albums", "album", "library", "title", skip=ALBUM_SKIP, identity=True),
    "playlist": Spec("playlist", "playlists", "playlist", "personal", owner_column="owner_id"),
    "playlist_folder": Spec(
        "playlist_folder", "playlist_folders", "playlist_folder", "personal", owner_column="owner_id"
    ),
    "collection": Spec(
        "collection",
        "collections",
        "collection",
        "personal",
        owner_column="owner_id",
        skip=("collection_jobs",),
    ),
    "quality_profile": Spec("quality_profile", "quality_profiles", "quality_profile", "library"),
    "collection_profile": Spec("collection_profile", "collection_profiles", "collection_profile", "library"),
    "workflow": Spec(
        "workflow",
        "flow_workflows",
        "flow_workflow",
        "personal",
        owner_column="owner_id",
        skip=("flow_approvals", "flow_executions", "flow_triggers"),
    ),
    "blend": Spec(
        "blend",
        "blends",
        "blend",
        "personal",
        skip=("blend_jobs", "blend_invitations", "blend_guests"),
        owner_sql="SELECT user_id FROM blend_members WHERE blend_id = CAST(:i AS uuid) AND role = 'owner' "
        "AND status = 'active'",
        copyable=False,
    ),
    "insights_dashboard": Spec(
        "insights_dashboard",
        "insights_dashboards",
        "insights_dashboard",
        "personal",
        owner_column="user_id",
    ),
    "insights_report": Spec(
        "insights_report", "insights_reports", "insights_report", "personal", owner_column="user_id"
    ),
    "visualizer_preset": Spec(
        "visualizer_preset", "visualizer_presets", "visualizer_preset", "personal", owner_column="user_id"
    ),
    "visualizer_collection": Spec(
        "visualizer_collection",
        "visualizer_collections",
        "visualizer_collection",
        "personal",
        owner_column="user_id",
    ),
    "settings": Spec("settings", "", "settings", "config"),
    "audio_file": Spec("audio_file", "audio_files", "audio_file", "media", "relative_path"),
}
DB_TYPES = tuple(t for t, s in SPECS.items() if s.scope in ("library", "personal"))
UNSUPPORTED = {
    "music_video": "Music videos can't be restored from recovery points in this version.",
    "user_preferences": "Personal preferences can't be restored on their own in this version; restore the "
                        "playlists, collections and workflows that hold them.",
    "metadata": "Single metadata values can be restored from the recording's revision history "
                "(Library, the recording's history).",
}  # fmt: skip


# --- snapshot helpers ----------------------------------------------------------------------------------------------


def schema(bind: Connection | Session) -> Any:
    """The live schema of ``bind`` (``rowgraph`` reads ``pg_catalog``)."""
    return rowgraph._Schema(rowgraph._connection(bind), "public")


def _key(row: dict[str, Any], cols: Iterable[str]) -> tuple[str, ...] | None:
    return rowgraph._key(row, list(cols))


def merge(a: Snapshot, b: Snapshot) -> Snapshot:
    """``a`` with ``b``'s tables and referrers added (rows deduplicated by primary key)."""
    for name, data in b.tables.items():
        mine = a.tables.get(name)
        if mine is None:
            a.tables[name] = TableData(list(data.columns), dict(data.types), list(data.primary_key),
                                       [dict(r) for r in data.rows])  # fmt: skip
            continue
        seen = {rowgraph._rowid(r, mine.primary_key) for r in mine.rows}
        for row in data.rows:
            if rowgraph._rowid(row, mine.primary_key) not in seen:
                mine.rows.append(dict(row))
    known = {(r["table"], r.get("constraint"), str(r.get("key"))) for r in a.referrers}
    a.referrers.extend(
        r for r in b.referrers if (r["table"], r.get("constraint"), str(r.get("key"))) not in known
    )
    return a


def only_rows(stage: Connection, table: str, ids: list[str]) -> Snapshot:
    """Rows of ``table`` by id, without what cascades from them and without referrers (dependency rows)."""
    live = schema(stage)
    skip = [t for t in live.columns if t != table]
    snap = rowgraph.capture(stage, table, ids, skip_tables=skip)
    snap.referrers = []
    return snap


def capture(stage: Connection, spec: Spec, entity_id: str) -> Snapshot:
    """An entity's rows in the staging database: the root and its cascade (minus ``spec.skip``); a recording also
    gets its audio file rows (without derived analysis rows)."""
    snap = rowgraph.capture(stage, spec.table, [entity_id], skip_tables=spec.skip, max_rows=MAX_ENTITY_ROWS)
    if spec.type == "recording":
        audio_ids = [str(v) for v in stage.execute(text("SELECT id FROM audio_files WHERE track_id = :t"),
                                                   {"t": entity_id}).scalars()]  # fmt: skip
        if audio_ids:
            snap = merge(snap, only_rows(stage, "audio_files", audio_ids))
    return snap


def remap(live: Any, snap: Snapshot, parent: str, mapping: dict[str, str]) -> int:
    """Point the snapshot's references to ``parent`` rows at other ids (``old → new``). Returns rows changed."""
    if not mapping:
        return 0
    changed = 0
    for fk in live.fks:
        if fk.parent != parent or len(fk.child_cols) != 1 or fk.child not in snap.tables:
            continue
        col = fk.child_cols[0]
        for row in snap.tables[fk.child].rows:
            value = row.get(col)
            if value is not None and str(value) in mapping:
                row[col] = mapping[str(value)]
                changed += 1
    return changed


def drop_rows(live: Any, snap: Snapshot, table: str, rowids: set[tuple[str | None, ...]]) -> int:
    """Remove rows from the snapshot and every snapshot row that (transitively) refers to them through a
    not-null reference; nullable references to them are cleared. Returns rows removed."""
    pending: dict[str, set[tuple[str | None, ...]]] = defaultdict(set)
    pending[table] |= rowids
    removed = 0
    while pending:
        name, ids = pending.popitem()
        data = snap.tables.get(name)
        if data is None or not ids:
            continue
        gone = [r for r in data.rows if rowgraph._rowid(r, data.primary_key) in ids]
        if not gone:
            continue
        data.rows = [r for r in data.rows if rowgraph._rowid(r, data.primary_key) not in ids]
        removed += len(gone)
        for fk in live.fks:
            if fk.parent != name or fk.child not in snap.tables:
                continue
            keys = {k for k in (_key(r, fk.parent_cols) for r in gone) if k is not None}
            child = snap.tables[fk.child]
            nullable = all(not live.columns[fk.child][c].not_null for c in fk.child_cols
                           if c in live.columns[fk.child])  # fmt: skip
            for row in child.rows:
                if _key(row, fk.child_cols) in keys:
                    if nullable:
                        for c in fk.child_cols:
                            row[c] = None
                    else:
                        pending[fk.child].add(rowgraph._rowid(row, child.primary_key))
    return removed


def _live_keys(
    live: Any, table: str, cols: tuple[str, ...], keys: set[tuple[str, ...]]
) -> set[tuple[str, ...]]:
    if not keys or not live.has(table):
        return set()
    found = rowgraph._matching(live, table, list(cols), list(keys))
    return {k for k in (_key(r, cols) for r in found) if k is not None}


def fix_dangling(live: Any, snap: Snapshot) -> dict[str, int]:
    """Clear (nullable) or leave out (not null) snapshot rows whose references point at rows that exist neither in
    the snapshot nor in the live database. Returns ``{"unlinked": n, "left_out": n}``."""
    unlinked = left_out = 0
    for _ in range(20):
        changed = False
        for fk in live.fks:
            data = snap.tables.get(fk.child)
            if data is None or not data.rows or not all(c in data.columns for c in fk.child_cols):
                continue
            needed = {k for k in (_key(r, fk.child_cols) for r in data.rows) if k is not None}
            if not needed:
                continue
            parent = snap.tables.get(fk.parent)
            in_snap = (
                {k for k in (_key(r, fk.parent_cols) for r in parent.rows) if k is not None}
                if parent
                else set()
            )
            missing = needed - in_snap
            absent = missing - _live_keys(live, fk.parent, fk.parent_cols, missing)
            if not absent:
                continue
            nullable = all(c in live.columns[fk.child] and not live.columns[fk.child][c].not_null
                           for c in fk.child_cols)  # fmt: skip
            drop: set[tuple[str | None, ...]] = set()
            for row in data.rows:
                if _key(row, fk.child_cols) in absent:
                    if nullable:
                        for c in fk.child_cols:
                            row[c] = None
                        unlinked += 1
                    else:
                        drop.add(rowgraph._rowid(row, data.primary_key))
            if drop:
                left_out += drop_rows(live, snap, fk.child, drop)
            changed = True
        if not changed:
            break
    return {"unlinked": unlinked, "left_out": left_out}


def split_existing(live: Any, snap: Snapshot) -> dict[str, list[tuple[dict[str, Any], dict[str, Any]]]]:
    """Take out of the snapshot every row whose primary key exists live; returns them as (backup row, live row) per
    table."""
    existing: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for name, data in snap.tables.items():
        pk = tuple(data.primary_key)
        if not data.rows or not pk or not live.has(name):
            continue
        keys = {k for k in (_key(r, pk) for r in data.rows) if k is not None}
        found = {_key(r, pk): r for r in rowgraph._matching(live, name, list(pk), list(keys))} if keys else {}
        if not found:
            continue
        pairs = [(r, found[_key(r, pk)]) for r in data.rows if _key(r, pk) in found]
        data.rows = [r for r in data.rows if _key(r, pk) not in found]
        existing[name] = pairs
    return existing


def fill_nulls(live: Any, pairs: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]]) -> int:
    """``merge``: fill live columns that are null with the backup's value (not ids, references, timestamps or
    states). Returns columns filled."""
    filled = 0
    conn = live.conn
    for name, rows in pairs.items():
        pk = live.primary.get(name)
        if not pk:
            continue
        fk_cols = {c for fk in live.fks if fk.child == name for c in fk.child_cols}
        for backup, current in rows:
            sets: dict[str, Any] = {}
            for column, value in backup.items():
                meta = live.columns[name].get(column)
                if (meta is None or meta.generated or value is None or current.get(column) is not None
                        or column in pk or column in fk_cols or column in _NO_FILL
                        or column.endswith(_NO_FILL_SUFFIXES) or column.startswith("deleted_")):  # fmt: skip
                    continue
                sets[column] = value
            if not sets:
                continue
            params: dict[str, Any] = {}
            parts, where = [], []
            for i, (column, value) in enumerate(sets.items()):
                params[f"v{i}"] = (
                    rowgraph._dumps(value) if isinstance(value, dict | list) else rowgraph._text(value)
                )
                parts.append(f"{rowgraph._ident(column)} = CAST(:v{i} AS {live.type_of(name, column)})")
                where_col = rowgraph._ident(column)
                where.append(f"{where_col} IS NULL")
            for i, column in enumerate(pk):
                params[f"k{i}"] = rowgraph._text(backup[column])
                where.append(f"{rowgraph._ident(column)} = CAST(:k{i} AS {live.type_of(name, column)})")
            sql = f"UPDATE {live.q(name)} SET {', '.join(parts)} WHERE {' AND '.join(where)}"  # noqa: S608
            with conn.begin_nested():
                filled += len(sets) if conn.execute(text(sql), params).rowcount else 0
    return filled


# --- dependencies and identity -------------------------------------------------------------------------------------


@dataclass
class Plan:
    """What restoring one selected entity does (the preview of it, and what the apply step follows)."""

    key: str
    type: str
    id: str
    label: str = ""
    owner_id: str | None = None
    status: str = (
        "missing"  # missing | exists | matches | not_in_point | forbidden | owner_gone | unsupported
    )
    live_id: str | None = None
    match: dict[str, Any] | None = None
    action: str = "restore"
    rows: dict[str, int] = field(default_factory=dict)
    dependencies: list[dict[str, Any]] = field(default_factory=list)
    media: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None

    def out(self) -> dict[str, Any]:
        """For the preview. Who runs a Blend isn't said: they may take part in it without their name."""
        told = {k: v for k, v in self.__dict__.items() if k != "owner_id" or self.type != "blend"}
        return {k: v for k, v in told.items() if v not in (None, {}, [], "")} | {"key": self.key,
                                                                                 "status": self.status}  # fmt: skip


def _row(conn: Connection, table: str, entity_id: str) -> dict[str, Any] | None:
    found = conn.execute(text(f"SELECT to_jsonb(t.*) FROM {rowgraph._ident(table)} t WHERE id = CAST(:i AS uuid)"),  # noqa: S608
                         {"i": entity_id}).scalar()  # fmt: skip
    return dict(found) if found is not None else None


def _match_artist(db: Session, row: dict[str, Any]) -> str | None:
    if row.get("musicbrainz_id"):
        found = db.execute(
            text("SELECT id FROM artists WHERE musicbrainz_id = :m"), {"m": row["musicbrainz_id"]}
        ).scalar()
        if found is not None:
            return str(found)
    if row.get("name_normalized"):
        found = db.execute(text("SELECT id FROM artists WHERE name_normalized = :n ORDER BY musicbrainz_id IS NOT NULL, "
                                "created_at LIMIT 1"), {"n": row["name_normalized"]}).scalar()  # fmt: skip
        if found is not None:
            return str(found)
    return None


def _match_album(db: Session, row: dict[str, Any], artist_id: str | None) -> str | None:
    if row.get("musicbrainz_release_id"):
        found = db.execute(text("SELECT id FROM albums WHERE musicbrainz_release_id = :m"),
                           {"m": row["musicbrainz_release_id"]}).scalar()  # fmt: skip
        if found is not None:
            return str(found)
    if row.get("title_normalized") and artist_id:
        found = db.execute(text("SELECT id FROM albums WHERE album_artist_id = CAST(:a AS uuid) AND title_normalized = :t "
                                "ORDER BY musicbrainz_release_id IS NOT NULL, created_at LIMIT 1"),
                           {"a": artist_id, "t": row["title_normalized"]}).scalar()  # fmt: skip
        if found is not None:
            return str(found)
    return None


def owner_of(bind: Session | Connection, spec: Spec, row: dict[str, Any]) -> str | None:
    """Whose entity a (staged or live) root row is, None when it's nobody's."""
    if spec.owner_sql is not None:
        value = bind.execute(text(spec.owner_sql), {"i": str(row["id"])}).scalar()
    else:
        value = row.get(spec.owner_column) if spec.owner_column else None
    return str(value) if value is not None else None


def row_counts(spec: Spec, snap: Snapshot) -> dict[str, int]:
    """The rows per table a preview shows (a Blend's: not how many votes or exclusions there are)."""
    found = {name: len(data.rows) for name, data in snap.tables.items() if data.rows}
    if spec.type != "blend":
        return found
    from sonara.services.blend import vault as blend_vault

    return blend_vault.counts(found)


def _exists(db: Session, table: str, entity_id: str) -> bool:
    return db.execute(text(f"SELECT 1 FROM {rowgraph._ident(table)} WHERE id = CAST(:i AS uuid)"),  # noqa: S608
                      {"i": entity_id}).scalar() is not None  # fmt: skip


def resolve_artists(db: Session, stage: Connection, live: Any, snap: Snapshot, ids: set[str],
                    plan: Plan | None) -> dict[str, str]:  # fmt: skip
    """Artists the snapshot needs: live ones stay, matching ones are remapped, the rest come from staging."""
    mapping: dict[str, str] = {}
    bring: list[str] = []
    for artist_id in sorted(ids):
        if _exists(db, "artists", artist_id):
            continue
        row = _row(stage, "artists", artist_id)
        if row is None:
            continue
        found = _match_artist(db, row)
        if found is not None:
            mapping[artist_id] = found
            if plan is not None:
                plan.dependencies.append({"type": "artist", "id": artist_id, "label": row.get("name"),
                                          "status": "matched", "live_id": found})  # fmt: skip
        else:
            bring.append(artist_id)
            if plan is not None:
                plan.dependencies.append({"type": "artist", "id": artist_id, "label": row.get("name"),
                                          "status": "restored"})  # fmt: skip
    if bring:
        merge(snap, only_rows(stage, "artists", bring))
    remap(live, snap, "artists", mapping)
    return mapping


def resolve_albums(db: Session, stage: Connection, live: Any, snap: Snapshot, ids: set[str],
                   plan: Plan | None) -> dict[str, str]:  # fmt: skip
    mapping: dict[str, str] = {}
    bring: list[str] = []
    for album_id in sorted(ids):
        if _exists(db, "albums", album_id):
            continue
        row = _row(stage, "albums", album_id)
        if row is None:
            continue
        artist = str(row["album_artist_id"]) if row.get("album_artist_id") else None
        if artist is not None and not _exists(db, "artists", artist):
            artist_row = _row(stage, "artists", artist)
            artist = _match_artist(db, artist_row) if artist_row else None
        found = _match_album(db, row, artist)
        if found is not None:
            mapping[album_id] = found
            if plan is not None:
                plan.dependencies.append({"type": "album", "id": album_id, "label": row.get("title"),
                                          "status": "matched", "live_id": found})  # fmt: skip
        else:
            bring.append(album_id)
            if plan is not None:
                plan.dependencies.append({"type": "album", "id": album_id, "label": row.get("title"),
                                          "status": "restored"})  # fmt: skip
    if bring:
        albums = only_rows(stage, "albums", bring)
        merge(snap, albums)
        resolve_artists(db, stage, live, snap, {str(r["album_artist_id"]) for r in albums.rows("albums")
                                               if r.get("album_artist_id")}, plan)  # fmt: skip
    remap(live, snap, "albums", mapping)
    return mapping


def with_dependencies(db: Session, stage: Connection, live: Any, spec: Spec, snap: Snapshot,
                      plan: Plan | None) -> None:  # fmt: skip
    """Bring or remap the albums and artists a recording or album needs."""
    if spec.type in ("recording", "album"):
        tracks = snap.rows("tracks")
        album_ids = {str(r["album_id"]) for r in tracks if r.get("album_id")}
        if album_ids:
            resolve_albums(db, stage, live, snap, album_ids, plan)
        artist_ids = {str(r["artist_id"]) for t in ("track_artists", "recording_artist_credits")
                      for r in snap.rows(t) if r.get("artist_id")}  # fmt: skip
        artist_ids |= {str(r["album_artist_id"]) for r in snap.rows("albums") if r.get("album_artist_id")}
        if artist_ids:
            resolve_artists(db, stage, live, snap, artist_ids, plan)


def match_recording(db: Session, stage: Connection, track_id: str, sha256: str | None) -> tuple[str | None,
                                                                                                 dict[str, Any] | None]:  # fmt: skip
    """A live recording that is the staged one under another id (``identity.resolve`` without a source)."""
    from sonara.services.migrate import identity
    from sonara.services.migrate.records import TrackRecord

    row = stage.execute(text(
        "SELECT t.title, t.duration_ms, t.isrc, t.musicbrainz_recording_id, al.title AS album, "
        "(SELECT array_agg(a.name ORDER BY ta.position) FROM track_artists ta JOIN artists a ON a.id = ta.artist_id "
        " WHERE ta.track_id = t.id) AS artists FROM tracks t LEFT JOIN albums al ON al.id = t.album_id "
        "WHERE t.id = CAST(:i AS uuid)"), {"i": track_id}).mappings().first()  # fmt: skip
    if row is None:
        return None, None
    record = TrackRecord(source_id=track_id, title=row["title"], artists=list(row["artists"] or []),
                         album=row["album"], duration_ms=row["duration_ms"], isrc=row["isrc"],
                         musicbrainz_recording_id=row["musicbrainz_recording_id"],
                         checksum=f"sha256:{sha256}" if sha256 else None)  # fmt: skip
    found = identity.resolve(db, None, [record], options=identity.match_options(db, None))[0]
    if found.usable() and found.track_id is not None and str(found.track_id) != track_id:
        return str(found.track_id), {
            "method": found.method,
            "state": found.state,
            "confidence": found.confidence,
        }
    return None, None


# --- applying ------------------------------------------------------------------------------------------------------


def safety_snapshot(db: Session, spec: Spec, live_id: str, restore_id: uuid.UUID) -> uuid.UUID:
    """Snapshot the live entity (everything its deletion would take, nothing skipped) before it changes."""
    snap = rowgraph.capture(db, spec.table, [live_id], max_rows=rowgraph.MAX_ROWS)
    row = rowgraph.store(db, snap, owner_kind="restore_safety", owner_id=restore_id, entity_type=spec.entity_type,
                         entity_id=live_id)  # fmt: skip
    return row.id


def _delete_root(db: Session, spec: Spec, entity_id: str) -> None:
    db.execute(
        text(f"DELETE FROM {rowgraph._ident(spec.table)} WHERE id = CAST(:i AS uuid)"),  # noqa: S608
        {"i": entity_id},
    )


def _append_entries(live: Any, snap: Snapshot, playlist_id: str) -> None:
    """Backup-only playlist entries go after the live ones (their old positions may be taken), in their order."""
    from sonara.core.ordering import OrderKeyError, keys_after

    entries = snap.tables.get("playlist_entries")
    rows = [r for r in (entries.rows if entries else []) if str(r.get("playlist_id")) == playlist_id]
    if not rows:
        return
    last = live.conn.execute(text("SELECT max(position) FROM playlist_entries WHERE playlist_id = CAST(:p AS uuid)"),
                             {"p": playlist_id}).scalar()  # fmt: skip
    rows.sort(key=lambda r: str(r.get("position") or ""))
    try:
        keys = keys_after(last, len(rows))
    except OrderKeyError:
        return  # an unusual live key: the conflicting entries are left out instead
    for row, key in zip(rows, keys, strict=True):
        row["position"] = key


def _after_insert(db: Session, spec: Spec, entity_id: str) -> None:
    """Fix-ups after an entity is in: workflows come back disabled and waiting for review (their triggers are
    rebuilt from the current version, so webhook tokens are new); playlists' counters are recomputed; a kept playlist
    of a Blend that doesn't keep it anymore becomes an ordinary one, and a Blend's collection is shared with who is in
    the Blend now."""
    if spec.type == "workflow":
        from sonara.models import FlowWorkflow, FlowWorkflowVersion

        workflow = db.get(FlowWorkflow, uuid.UUID(entity_id))
        if workflow is None:
            return
        workflow.enabled = False
        workflow.suspended, workflow.suspended_reason, workflow.suspended_at = True, WORKFLOW_REVIEW, utcnow()
        version = None
        if workflow.current_version is not None:
            from sqlalchemy import select

            version = db.scalar(select(FlowWorkflowVersion).where(
                FlowWorkflowVersion.workflow_id == workflow.id,
                FlowWorkflowVersion.number == workflow.current_version))  # fmt: skip
        if version is not None:
            from sonara.services.flow import service as flow_service

            flow_service.rebuild_triggers(db, workflow, version.graph)
        db.flush()
    elif spec.type == "playlist":
        db.execute(text("UPDATE playlists p SET entry_count = (SELECT count(*) FROM playlist_entries e "
                        "WHERE e.playlist_id = p.id) WHERE p.id = CAST(:i AS uuid)"), {"i": entity_id})  # fmt: skip
        from sonara.services.blend import vault as blend_vault

        blend_vault.settle_playlists(db)
    elif spec.type == "collection":
        from sonara.services.blend import vault as blend_vault

        blend_vault.after_collection_restore(db, uuid.UUID(entity_id))


def apply_entity(db: Session, stage: Connection, spec: Spec, plan: Plan, action: str,
                 restore_id: uuid.UUID) -> dict[str, Any]:  # fmt: skip
    """Restore one entity into the live database with ``action`` (a policy or ``skip``). Doesn't commit."""
    if action in ("skip", "missing_only") and plan.status in ("exists", "matches"):
        return {"outcome": "kept_current"}
    live = schema(db)
    snap = capture(stage, spec, plan.id)
    if not snap.rows(spec.table):
        return {"outcome": "failed", "reason": "It isn't in the recovery point."}
    if spec.type in ("blend", "collection"):  # Phase 42: what people in a Blend decided since stays decided
        from sonara.services.blend import vault as blend_vault

        there = plan.status == "exists"
        if spec.type == "blend":
            return blend_vault.apply(db, live, snap, exists_here=there, action=action, restore_id=restore_id)
        blend_vault.before_collection_restore(
            db, snap, live=there and action != "copy", copy=action == "copy"
        )
    if spec.type in (
        "insights_dashboard",
        "insights_report",
    ):  # Phase 43: who gets one isn't a backup's to say
        from sonara.services.insights import vault as insights_vault

        return insights_vault.apply(
            db, live, snap, exists_here=plan.status == "exists", action=action, restore_id=restore_id
        )
    if spec.type in ("visualizer_preset", "visualizer_collection"):  # Phase 44: checked again like any file
        from sonara.services.visualizer import vault as visualizer_vault

        return visualizer_vault.apply(
            db, live, snap, exists_here=plan.status == "exists", action=action, restore_id=restore_id
        )
    with_dependencies(db, stage, live, spec, snap, None)
    target_id = plan.id
    result: dict[str, Any] = {}
    backup_root: dict[str, Any] | None = None
    if plan.status == "matches" and plan.live_id and action != "copy":
        target_id = plan.live_id
        root = snap.tables[spec.table]
        backup_root = next((r for r in root.rows if str(r.get("id")) == plan.id), None)
        root.rows = [r for r in root.rows if str(r.get("id")) != plan.id]
        remap(live, snap, spec.table, {plan.id: plan.live_id})
    existing_entity = plan.status in ("exists", "matches") and action != "copy"
    if existing_entity:
        result["safety_snapshot_id"] = str(safety_snapshot(db, spec, target_id, restore_id))
    if action == "use_backup" and existing_entity:
        if plan.status == "exists":
            split_existing(live, _subset(snap, ["audio_files"]))  # live audio rows stay as they are
            _delete_root(db, spec, target_id)
        else:  # matched under another id: the live root takes the backup's values, missing rows are added
            current = _row(rowgraph._connection(db), spec.table, target_id)
            if backup_root is not None and current is not None:
                result["overwritten"] = _overwrite(live, {spec.table: [(backup_root, current)]})
            split_existing(live, snap)
        outcome = "replaced"
    elif existing_entity:
        pairs = split_existing(live, snap)
        if backup_root is not None:
            current = _row(rowgraph._connection(db), spec.table, target_id)
            if current is not None:
                pairs.setdefault(spec.table, []).append((backup_root, current))
        if spec.type == "playlist":
            _append_entries(live, snap, target_id)
        if action == "merge":
            result["filled"] = fill_nulls(live, pairs)
        outcome = "merged" if action == "merge" else "added_missing"
    else:
        if action != "copy":
            split_existing(
                live, _subset(snap, ["audio_files"])
            )  # rows that survived the deletion are re-linked
        outcome = "copied" if action == "copy" else "restored"
    fixes = fix_dangling(live, snap)
    if spec.table in snap.tables and existing_entity is False and not snap.rows(spec.table):
        return {"outcome": "skipped", "reason": "What it belongs to (its owner) no longer exists."}
    mode = "copy" if action == "copy" else "same_ids"
    if mode == "copy" and spec.type == "recording":
        for row in snap.rows("audio_files"):
            row["status"], row["relative_path"] = "missing", _copy_path(db, row)
    restored = rowgraph.restore(db, snap, mode=mode, conflicts="skip")
    new_id = restored.id_map.get(plan.id, target_id) if mode == "copy" else target_id
    _after_insert(db, spec, new_id)
    result.update({"outcome": outcome, "live_id": new_id, "inserted": restored.inserted,
                   "skipped": {k: v for k, v in restored.skipped.items() if v},
                   "conflicts": len(restored.conflicts), "relinked": restored.relinked, **fixes})  # fmt: skip
    if mode == "copy":
        result["id_map"] = {
            k: v for k, v in restored.id_map.items() if k in {r["id"] for r in snap.rows("audio_files")}
        }
    return result


def _subset(snap: Snapshot, tables: list[str]) -> Snapshot:
    """A snapshot sharing ``tables``' data with ``snap`` (changes to their rows show in both)."""
    return Snapshot(
        snap.root_table, snap.root_keys, {t: snap.tables[t] for t in tables if t in snap.tables}, []
    )


def _overwrite(live: Any, pairs: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]]) -> int:
    """``use_backup`` on an identity match: the live root row takes the backup's values (not its id, references,
    timestamps or states)."""
    changed = 0
    for name, rows in pairs.items():
        pk = live.primary.get(name) or ()
        fk_cols = {c for fk in live.fks if fk.child == name for c in fk.child_cols}
        for backup, current in rows:
            sets = {c: v for c, v in backup.items() if c in live.columns[name] and not live.columns[name][c].generated
                    and c not in pk and c not in fk_cols and c not in _NO_FILL and not c.endswith(_NO_FILL_SUFFIXES)
                    and not c.startswith("deleted_") and v != current.get(c)}  # fmt: skip
            if not sets:
                continue
            params: dict[str, Any] = {}
            parts = []
            for i, (column, value) in enumerate(sets.items()):
                params[f"v{i}"] = (
                    None
                    if value is None
                    else (rowgraph._dumps(value) if isinstance(value, dict | list) else rowgraph._text(value))
                )
                parts.append(f"{rowgraph._ident(column)} = CAST(:v{i} AS {live.type_of(name, column)})")
            params["k"] = rowgraph._text(current["id"])
            live.conn.execute(text(f"UPDATE {live.q(name)} SET {', '.join(parts)} "  # noqa: S608
                                   f"WHERE id = CAST(:k AS uuid)"), params)  # fmt: skip
            changed += len(sets)
    return changed


def _copy_path(db: Session, row: dict[str, Any]) -> str:
    """A free relative path for a copied recording's file (numbered like Quality's)."""
    from sonara.models import LibraryRoot
    from sonara.services.quality import assets

    root = db.get(LibraryRoot, uuid.UUID(str(row["library_root_id"])))
    relative = str(row["relative_path"])
    if root is None:
        return relative
    try:
        return assets._free_relative(db, root, relative)
    except Exception:
        return relative


def undo_snapshot(db: Session, spec: Spec, snapshot_row: Any) -> dict[str, Any]:
    """Put one safety snapshot back: the entity as it was before the restore (doesn't commit)."""
    if spec.type == "blend":
        from sonara.services.blend import vault as blend_vault

        return blend_vault.undo(db, snapshot_row)
    if spec.type in ("insights_dashboard", "insights_report"):
        from sonara.services.insights import vault as insights_vault

        return insights_vault.undo(db, snapshot_row)
    if spec.type in ("visualizer_preset", "visualizer_collection"):
        from sonara.services.visualizer import vault as visualizer_vault

        return visualizer_vault.undo(db, snapshot_row)
    snap = rowgraph.load(snapshot_row)
    entity_id = str(snapshot_row.entity_id)
    _delete_root(db, spec, entity_id)
    restored = rowgraph.restore(db, snap, mode="same_ids", conflicts="skip")
    return {"entity_id": entity_id, "inserted": restored.inserted, "relinked": restored.relinked}
