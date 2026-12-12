"""Rowgraph snapshots: capture database rows with everything that would be deleted with them, and put them back
(decisions §8). Used by the recycle bin, protected operations, revisions' safety copies and selective restore.

* :func:`capture` takes the root rows (by primary key) and, recursively, every row reachable through ``ON DELETE
  CASCADE`` foreign keys, plus the list of ``SET NULL``/``SET DEFAULT`` referrers (rows outside the snapshot that
  point at it and would lose the link). Foreign keys, columns and keys are read from the **live schema** of the
  connection (``pg_catalog``), not from the ORM, so it works on any database: the live one, a staging database at an
  older revision, a restore test's. Generated columns are skipped. Values are captured with ``to_jsonb`` (``bytea``
  as ``\\x`` hex, arrays as JSON arrays, ``jsonb`` as is) and ``numeric``/``money`` columns as text, so nothing loses
  precision and restoring needs no type mapping.
* :func:`restore` checks primary-key and unique conflicts first (by querying; partial and expression unique indexes
  are enforced by the insert itself, inside a savepoint), then inserts parents before children (rows of
  self-referencing tables parent-first; nullable foreign keys in a cycle between tables are filled in afterwards),
  re-links ``SET NULL`` referrers whose column is still null, and moves identity/serial sequences past restored
  values. ``mode="copy"`` gives every single-column UUID primary key a new id and remaps the snapshot's own foreign
  keys to them (referrers aren't re-linked to a copy). Columns added since the capture get their defaults; columns
  dropped since are ignored; a new ``NOT NULL`` column without a default refuses the restore with a clear message.
* Snapshots serialize to gzip JSON (:meth:`Snapshot.to_bytes`) and are kept in ``vault_snapshots`` (:func:`store`,
  :func:`load`).

Which tables make up an entity (root table, skip tables, label, permission) is decided by the module that uses it.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from sonara.core.ids import uuid7
from sonara.core.timeutil import utcnow

if TYPE_CHECKING:
    from sonara.models import VaultSnapshot

FORMAT = 1
MAX_ROWS = 250_000
_BATCH = 2_000
_AS_TEXT = ("numeric", "money")  # captured as text: JSON numbers would go through floats

__all__ = [
    "FORMAT",
    "MAX_ROWS",
    "Detached",
    "RestoreConflict",
    "RestoreRefused",
    "Result",
    "RowgraphError",
    "Snapshot",
    "SnapshotTooLarge",
    "TableData",
    "capture",
    "detach_missing",
    "load",
    "restore",
    "store",
]


class RowgraphError(Exception):
    """A snapshot couldn't be captured or restored. Messages are safe to show (table and column names only)."""


class SnapshotTooLarge(RowgraphError):
    """More rows than ``max_rows`` would be captured."""


class RestoreRefused(RowgraphError):
    """The live schema can't take the snapshot (a table is gone, a new NOT NULL column has no default)."""


class RestoreConflict(RowgraphError):
    """Rows of the snapshot collide with existing rows (``conflicts="fail"``). ``conflicts`` lists them as
    ``{"table", "constraint", "key": {column: value}}``."""

    def __init__(self, message: str, conflicts: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.conflicts = conflicts


# --- the live schema ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Column:
    name: str
    type: str  # format_type(): "uuid", "timestamp with time zone", "character varying(32)", "text[]"…
    not_null: bool
    has_default: bool
    generated: bool
    identity: str  # "" | "a" (always) | "d" (by default)
    serial: bool  # its default takes the next value of a sequence

    @property
    def numbered(self) -> bool:
        """Filled from a sequence (identity or serial)."""
        return bool(self.identity) or self.serial


@dataclass(frozen=True)
class _ForeignKey:
    name: str
    child: str
    child_cols: tuple[str, ...]
    parent: str
    parent_cols: tuple[str, ...]
    on_delete: str  # a no action, r restrict, c cascade, n set null, d set default


@dataclass(frozen=True)
class _Unique:
    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool


_COLUMNS_SQL = text(
    "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.atthasdef, "
    "a.attgenerated <> '', a.attidentity, COALESCE(pg_get_expr(d.adbin, d.adrelid) LIKE 'nextval(%', false) "
    "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
    "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
    "WHERE n.nspname = :s AND c.relkind IN ('r', 'p') "
    "AND a.attnum > 0 AND NOT a.attisdropped ORDER BY c.relname, a.attnum"
)
_CONSTRAINTS_SQL = text(
    "SELECT con.conname, con.contype, c.relname, "
    "ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(n, i) JOIN pg_attribute a "
    "  ON a.attrelid = con.conrelid AND a.attnum = k.n ORDER BY k.i), "
    "p.relname, "
    "ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(n, i) JOIN pg_attribute a "
    "  ON a.attrelid = con.confrelid AND a.attnum = k.n ORDER BY k.i), "
    "con.confdeltype "
    "FROM pg_constraint con JOIN pg_class c ON c.oid = con.conrelid "
    "JOIN pg_namespace n ON n.oid = c.relnamespace LEFT JOIN pg_class p ON p.oid = con.confrelid "
    "WHERE n.nspname = :s AND con.contype IN ('p', 'f')"
)
_UNIQUES_SQL = text(
    "SELECT i.relname, c.relname, ARRAY(SELECT a.attname::text FROM unnest(x.indkey) WITH ORDINALITY k(n, o) "
    "  JOIN pg_attribute a ON a.attrelid = x.indrelid AND a.attnum = k.n ORDER BY k.o), "
    "x.indnullsnotdistinct FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid "
    "JOIN pg_class c ON c.oid = x.indrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = :s AND x.indisunique AND NOT x.indisprimary AND x.indpred IS NULL "
    "AND x.indexprs IS NULL"
)


class _Schema:
    """Tables, columns, keys and foreign keys of one schema, read from ``pg_catalog``."""

    def __init__(self, conn: Connection, schema: str) -> None:
        self.conn, self.schema = conn, schema
        self.columns: dict[str, dict[str, _Column]] = defaultdict(dict)
        for row in conn.execute(_COLUMNS_SQL, {"s": schema}):
            self.columns[row[0]][row[1]] = _Column(
                row[1], row[2], row[3], row[4], row[5], row[6] or "", row[7]
            )
        self.primary: dict[str, tuple[str, ...]] = {}
        self.primary_name: dict[str, str] = {}
        self.fks: list[_ForeignKey] = []
        for name, kind, table, cols, parent, parent_cols, on_delete in conn.execute(
            _CONSTRAINTS_SQL, {"s": schema}
        ):
            if kind == "p":
                self.primary[table], self.primary_name[table] = tuple(cols), name
            else:
                self.fks.append(_ForeignKey(name, table, tuple(cols), parent, tuple(parent_cols), on_delete))
        self.uniques: dict[str, list[_Unique]] = defaultdict(list)
        for name, table, cols, nulls_not_distinct in conn.execute(_UNIQUES_SQL, {"s": schema}):
            self.uniques[table].append(_Unique(name, tuple(cols), bool(nulls_not_distinct)))

    def has(self, table: str) -> bool:
        return table in self.columns

    def referencing(self, table: str) -> list[_ForeignKey]:
        return [fk for fk in self.fks if fk.parent == table]

    def type_of(self, table: str, column: str) -> str:
        return self.columns[table][column].type

    def q(self, table: str) -> str:
        return f"{_ident(self.schema)}.{_ident(table)}"

    def row_json(self, table: str) -> str:
        """``to_jsonb`` of a row of ``t``, numeric columns as text."""
        numeric = [c for c in self.columns[table].values()
                   if not c.generated and c.type.split("(")[0].split("[")[0] in _AS_TEXT]  # fmt: skip
        expression = "to_jsonb(t.*)"
        for start in range(0, len(numeric), 40):  # jsonb_build_object takes at most 100 arguments
            pairs = ", ".join(f"'{c.name}', t.{_ident(c.name)}::text" for c in numeric[start : start + 40])
            expression += f" || jsonb_build_object({pairs})"
        return f"({expression})::text"


def _connection(bind: Connection | Session) -> Connection:
    return bind.connection() if isinstance(bind, Session) else bind


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _text(value: Any) -> str:
    """A key value as text, the same whether it came from ``to_jsonb`` or from the caller."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True, default=str)
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value)


def _key(row: dict[str, Any], cols: Sequence[str]) -> tuple[str, ...] | None:
    values = [row.get(c) for c in cols]
    if any(v is None for v in values):
        return None
    return tuple(_text(v) for v in values)


def _rowid(row: dict[str, Any], cols: Sequence[str]) -> tuple[str | None, ...]:
    """A row's identity within a table: its primary key, or every column for a table without one (nulls kept)."""
    return tuple(None if row.get(c) is None else _text(row.get(c)) for c in cols)


def _default(value: Any) -> Any:
    if isinstance(value, uuid.UUID | Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, bytes):
        return "\\x" + value.hex()
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def _dumps(value: Any) -> str:
    return json.dumps(value, default=_default, separators=(",", ":"), ensure_ascii=False)


def _matching(live: _Schema, table: str, cols: Sequence[str], keys: Sequence[tuple[str | None, ...]], *,
              nulls_equal: bool = False) -> list[dict[str, Any]]:  # fmt: skip
    """Rows of ``table`` whose ``cols`` equal one of ``keys`` (batched; typed so indexes are used). With
    ``nulls_equal``, nulls match nulls (``NULLS NOT DISTINCT`` unique indexes)."""
    typed = ", ".join(f"{_ident(c)} {live.type_of(table, c)}" for c in cols)
    if nulls_equal:
        on = " AND ".join(f"t.{_ident(c)} IS NOT DISTINCT FROM x.{_ident(c)}" for c in cols)
        sql = text(f"SELECT DISTINCT {live.row_json(table)} FROM {live.q(table)} t "  # noqa: S608 - quoted identifiers
                   f"JOIN jsonb_to_recordset(CAST(:keys AS jsonb)) AS x({typed}) ON {on}")  # fmt: skip
    else:
        match = ", ".join(f"t.{_ident(c)}" for c in cols)
        wanted = ", ".join(f"x.{_ident(c)}" for c in cols)
        sql = text(f"SELECT {live.row_json(table)} FROM {live.q(table)} t WHERE ({match}) IN "  # noqa: S608
                   f"(SELECT {wanted} FROM jsonb_to_recordset(CAST(:keys AS jsonb)) AS x({typed}))")  # fmt: skip
    rows: list[dict[str, Any]] = []
    for start in range(0, len(keys), _BATCH):
        chunk = [dict(zip(cols, k, strict=True)) for k in keys[start : start + _BATCH]]
        rows.extend(json.loads(raw) for (raw,) in live.conn.execute(sql, {"keys": _dumps(chunk)}))
    return rows


# --- snapshots ----------------------------------------------------------------------------------------------------


@dataclass
class TableData:
    columns: list[str]  # captured columns (generated ones excluded), in table order
    types: dict[str, str]
    primary_key: list[str]
    rows: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Snapshot:
    """Rows by table, as JSON values (numeric columns as text). ``referrers`` are rows outside the snapshot whose
    ``SET NULL``/``SET DEFAULT`` foreign key pointed into it: ``{"table", "constraint", "key": {pk: value},
    "columns": [...], "values": [...]}``."""

    root_table: str
    root_keys: list[dict[str, Any]]
    tables: dict[str, TableData]
    referrers: list[dict[str, Any]]
    alembic_revision: str | None = None
    captured_at: str = ""
    format: int = FORMAT

    @property
    def row_count(self) -> int:
        return sum(len(t.rows) for t in self.tables.values())

    def rows(self, table: str) -> list[dict[str, Any]]:
        data = self.tables.get(table)
        return list(data.rows) if data is not None else []

    def counts(self) -> dict[str, int]:
        return {name: len(data.rows) for name, data in self.tables.items()}

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "root_table": self.root_table,
            "root_keys": self.root_keys,
            "alembic_revision": self.alembic_revision,
            "captured_at": self.captured_at,
            "tables": {
                name: {"columns": t.columns, "types": t.types, "primary_key": t.primary_key, "rows": t.rows}
                for name, t in self.tables.items()
            },
            "referrers": self.referrers,
        }

    def to_bytes(self) -> bytes:
        """gzip JSON, deterministic for the same content."""
        return gzip.compress(_dumps(self.to_dict()).encode("utf-8"), compresslevel=6, mtime=0)

    @classmethod
    def from_bytes(cls, data: bytes) -> Snapshot:
        try:
            document = json.loads(gzip.decompress(data).decode("utf-8"))
        except (OSError, EOFError, ValueError) as exc:
            raise RowgraphError("The snapshot is unreadable.") from exc
        if not isinstance(document, dict) or document.get("format") != FORMAT:
            raise RowgraphError("The snapshot was written by another Sonara version and can't be read.")
        tables = {
            name: TableData(
                columns=list(t["columns"]),
                types=dict(t.get("types") or {}),
                primary_key=list(t.get("primary_key") or []),
                rows=list(t["rows"]),
            )
            for name, t in (document.get("tables") or {}).items()
        }
        return cls(
            root_table=document["root_table"],
            root_keys=list(document.get("root_keys") or []),
            tables=tables,
            referrers=list(document.get("referrers") or []),
            alembic_revision=document.get("alembic_revision"),
            captured_at=document.get("captured_at") or "",
        )


def capture(
    bind: Connection | Session,
    table: str,
    pk_values: Iterable[Any],
    *,
    skip_tables: Iterable[str] = (),
    max_rows: int = MAX_ROWS,
    schema: str = "public",
) -> Snapshot:
    """Capture rows of ``table`` by primary key (one value per row, or a tuple for a composite key) and every row
    their deletion would cascade to. ``skip_tables`` are neither captured nor descended into. Raises
    ``SnapshotTooLarge`` past ``max_rows`` rows (referrers included). Read-only; run it in the transaction that is
    about to delete, so the snapshot is exactly what goes."""
    conn = _connection(bind)
    live = _Schema(conn, schema)
    if not live.has(table):
        raise RowgraphError(f"There is no table {table!r}.")
    pk = live.primary.get(table)
    if not pk:
        raise RowgraphError(f"The table {table!r} has no primary key.")
    skipped = set(skip_tables)
    keys: list[tuple[str | None, ...]] = []
    for value in pk_values:
        key = tuple(_text(v) for v in (value if isinstance(value, tuple | list) else (value,)))
        if len(key) != len(pk):
            raise RowgraphError(f"{table!r} has a {len(pk)}-column primary key.")
        keys.append(key)
    keys = list(dict.fromkeys(keys))
    tables: dict[str, TableData] = {}
    seen: dict[str, set[tuple[str | None, ...]]] = defaultdict(set)
    referrers: dict[tuple[str, tuple[str, ...], str], dict[str, Any]] = {}
    total = 0

    def count(n: int) -> None:
        nonlocal total
        total += n
        if total > max_rows:
            raise SnapshotTooLarge(f"More than {max_rows} rows would be captured.")

    def add(name: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        data = tables.get(name)
        if data is None:
            cols = [c.name for c in live.columns[name].values() if not c.generated]
            data = TableData(columns=cols, types={c: live.type_of(name, c) for c in cols},
                             primary_key=list(live.primary.get(name) or cols))  # fmt: skip
            tables[name] = data
        fresh = []
        for row in rows:
            key = _rowid(row, data.primary_key)
            if key in seen[name]:
                continue
            seen[name].add(key)
            fresh.append({c: row.get(c) for c in data.columns})
        data.rows.extend(fresh)
        count(len(fresh))
        return fresh

    frontier = [(table, add(table, _matching(live, table, pk, keys)))]
    while frontier:
        parent, new_rows = frontier.pop()
        if not new_rows:
            continue
        for fk in live.referencing(parent):
            if fk.child in skipped or fk.on_delete not in ("c", "n", "d"):
                continue
            parent_keys: list[tuple[str | None, ...]] = list(
                dict.fromkeys(k for k in (_key(r, fk.parent_cols) for r in new_rows) if k is not None)
            )
            if not parent_keys:
                continue
            child_rows = _matching(live, fk.child, fk.child_cols, parent_keys)
            if fk.on_delete == "c":
                frontier.append((fk.child, add(fk.child, child_rows)))
                continue
            child_pk = live.primary.get(fk.child)
            if not child_pk:
                continue
            for row in child_rows:
                own = _key(row, child_pk)
                if own is None or (fk.child, own, fk.name) in referrers:
                    continue
                referrers[(fk.child, own, fk.name)] = {
                    "table": fk.child,
                    "constraint": fk.name,
                    "key": {c: row.get(c) for c in child_pk},
                    "columns": list(fk.child_cols),
                    "values": [row.get(c) for c in fk.child_cols],
                }
                count(1)
    # a referrer captured itself (deleted with the snapshot) comes back with it
    kept = [r for (t, key, _), r in referrers.items() if key not in seen.get(t, set())]
    return Snapshot(
        root_table=table,
        root_keys=[dict(zip(pk, k, strict=True)) for k in keys],
        tables=tables,
        referrers=kept,
        alembic_revision=_revision(conn, schema),
        captured_at=utcnow().isoformat(),
    )


def _revision(conn: Connection, schema: str) -> str | None:
    found = conn.execute(
        text("SELECT to_regclass(:name)"), {"name": f"{_ident(schema)}.alembic_version"}
    ).scalar()
    if found is None:
        return None
    value = conn.execute(text(f"SELECT version_num FROM {_ident(schema)}.alembic_version LIMIT 1")).scalar()  # noqa: S608
    return str(value) if value is not None else None


# --- restoring ----------------------------------------------------------------------------------------------------


@dataclass
class Result:
    inserted: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    relinked: int = 0
    id_map: dict[str, str] = field(
        default_factory=dict
    )  # copy mode: old id -> new id (single-column UUID keys)
    applied: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "inserted": self.inserted,
            "skipped": self.skipped,
            "conflicts": self.conflicts[:200],
            "conflict_count": len(self.conflicts),
            "relinked": self.relinked,
            "applied": self.applied,
        }


def _plan_columns(live: _Schema, snapshot: Snapshot) -> dict[str, list[str]]:
    plan: dict[str, list[str]] = {}
    for name, data in snapshot.tables.items():
        if not live.has(name):
            raise RestoreRefused(
                f"The table {name!r} no longer exists, so this snapshot can't be restored here."
            )
        columns = live.columns[name]
        for column in columns.values():
            if (column.name not in data.columns and column.not_null and not column.has_default
                    and not column.generated and not column.identity):  # fmt: skip
                raise RestoreRefused(
                    f"{name}.{column.name} was added after this snapshot and has no default, so the snapshot can't "
                    "be restored automatically."
                )
        plan[name] = [c for c in data.columns if c in columns and not columns[c].generated]
    return plan


def _renumber(live: _Schema, snapshot: Snapshot, plan: dict[str, list[str]]) -> None:
    """Copy mode: columns filled from a sequence (identity, serial) are left out, so the copy gets new numbers.
    Refused when a snapshot row refers to such a column (its new value isn't known before the insert)."""
    for name, data in snapshot.tables.items():
        for column in [c for c in plan[name] if live.columns[name][c].numbered]:
            if any(
                fk.parent == name and column in fk.parent_cols and fk.child in snapshot.tables
                for fk in live.fks
            ):
                raise RestoreRefused(f"{name}.{column} is numbered by the database and referred to by other rows, so "
                                     "a copy can't be made; restore the original instead.")  # fmt: skip
            plan[name].remove(column)
            data.columns.remove(column)
            for row in data.rows:
                row.pop(column, None)
            if column in data.primary_key:
                data.primary_key = list(data.columns)


def _remap(live: _Schema, snapshot: Snapshot) -> dict[str, str]:
    """Copy mode: new ids for single-column UUID primary keys; the snapshot's own references follow them."""
    id_map: dict[str, str] = {}
    targets: set[tuple[str, str]] = set()
    for name, data in snapshot.tables.items():
        pk = live.primary.get(name) or ()
        if len(pk) == 1 and pk[0] in live.columns[name] and live.columns[name][pk[0]].type == "uuid":
            targets.add((name, pk[0]))
            for row in data.rows:
                if row.get(pk[0]) is not None:
                    id_map.setdefault(str(row[pk[0]]), str(uuid7()))
    columns: dict[str, set[str]] = defaultdict(set)
    for name, column in targets:
        columns[name].add(column)
    for fk in live.fks:
        if (fk.child in snapshot.tables and len(fk.parent_cols) == 1
                and (fk.parent, fk.parent_cols[0]) in targets):  # fmt: skip
            columns[fk.child].add(fk.child_cols[0])
    for name, cols in columns.items():
        for row in snapshot.tables[name].rows:
            for column in cols:
                value = row.get(column)
                if value is not None and str(value) in id_map:
                    row[column] = id_map[str(value)]
    return id_map


def _conflicts(live: _Schema, snapshot: Snapshot) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for name, data in snapshot.tables.items():
        if not data.rows:
            continue
        checks: list[tuple[str, tuple[str, ...], bool]] = []
        pk = live.primary.get(name)
        if pk:
            checks.append((live.primary_name[name], pk, False))
        checks.extend((u.name, u.columns, u.nulls_not_distinct) for u in live.uniques.get(name, []))
        for constraint, cols, nulls_equal in checks:
            if not all(c in data.columns for c in cols):
                continue
            keys: list[tuple[str | None, ...]]
            if nulls_equal:
                keys = [tuple(None if r.get(c) is None else _text(r.get(c)) for c in cols) for r in data.rows]
            else:
                keys = [k for k in (_key(r, cols) for r in data.rows) if k is not None]
            keys = list(dict.fromkeys(keys))
            if keys:
                for row in _matching(live, name, cols, keys, nulls_equal=nulls_equal):
                    found.append(
                        {"table": name, "constraint": constraint, "key": {c: row.get(c) for c in cols}}
                    )
    return found


def _skipped_rows(
    live: _Schema, snapshot: Snapshot, conflicts: list[dict[str, Any]]
) -> dict[str, set[tuple[str | None, ...]]]:
    """Rows left out in ``skip`` mode: the conflicting ones and every snapshot row that refers to one of them."""
    skipped: dict[str, set[tuple[str | None, ...]]] = defaultdict(set)
    for item in conflicts:
        data = snapshot.tables[item["table"]]
        wanted = {c: (None if v is None else _text(v)) for c, v in item["key"].items()}
        for row in data.rows:
            if all((None if row.get(c) is None else _text(row.get(c))) == v for c, v in wanted.items()):
                skipped[item["table"]].add(_rowid(row, data.primary_key))
    changed = True
    while changed:
        changed = False
        for fk in live.fks:
            parent_data = snapshot.tables.get(fk.parent)
            if fk.child not in snapshot.tables or parent_data is None or not skipped.get(fk.parent):
                continue
            gone = {k for k in (_key(r, fk.parent_cols) for r in parent_data.rows
                                if _rowid(r, parent_data.primary_key) in skipped[fk.parent]) if k is not None}  # fmt: skip
            child = snapshot.tables[fk.child]
            for row in child.rows:
                ref, own = _key(row, fk.child_cols), _rowid(row, child.primary_key)
                if ref is not None and ref in gone and own not in skipped[fk.child]:
                    skipped[fk.child].add(own)
                    changed = True
    return skipped


def _order(live: _Schema, snapshot: Snapshot) -> tuple[list[str], list[_ForeignKey]]:
    """Tables parents first. Foreign keys between snapshot tables that close a cycle are returned to be filled in
    after the inserts (their columns must be nullable)."""
    names = [n for n, data in snapshot.tables.items() if data.rows]
    edges = [fk for fk in live.fks if fk.child in names and fk.parent in names and fk.child != fk.parent]
    deferred: list[_ForeignKey] = []
    order: list[str] = []
    remaining = set(names)
    while remaining:
        blocked = {
            fk.child
            for fk in edges
            if fk.child in remaining and fk.parent in remaining and fk not in deferred
        }
        ready = sorted(remaining - blocked)
        if ready:
            order.extend(ready)
            remaining -= set(ready)
            continue
        candidates = [fk for fk in edges if fk.child in remaining and fk.parent in remaining and fk not in deferred
                      and not any(live.columns[fk.child][c].not_null for c in fk.child_cols)]  # fmt: skip
        if not candidates:
            raise RestoreRefused("The snapshot's tables refer to each other through required columns.")
        deferred.append(min(candidates, key=lambda fk: fk.name))
    return order, deferred


def _self_ordered(live: _Schema, name: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows of a self-referencing table, parents first."""
    self_fks = [fk for fk in live.fks if fk.child == name and fk.parent == name]
    if not self_fks:
        return rows
    present = {
        fk.name: {k for k in (_key(r, fk.parent_cols) for r in rows) if k is not None} for fk in self_fks
    }
    done: set[tuple[str, tuple[str, ...]]] = set()
    pending, ordered = list(rows), []
    while pending:
        rest = []
        for row in pending:
            waiting = False
            for fk in self_fks:
                ref = _key(row, fk.child_cols)
                own = _key(row, fk.parent_cols)
                if ref is not None and ref != own and ref in present[fk.name] and (fk.name, ref) not in done:
                    waiting = True
                    break
            if waiting:
                rest.append(row)
                continue
            ordered.append(row)
            for fk in self_fks:
                own = _key(row, fk.parent_cols)
                if own is not None:
                    done.add((fk.name, own))
        if len(rest) == len(pending):
            raise RestoreRefused(f"Rows of {name!r} refer to each other in a cycle.")
        pending = rest
    return ordered


def _insert(
    live: _Schema, name: str, columns: list[str], rows: list[dict[str, Any]], nulled: set[str]
) -> None:
    overriding = (
        " OVERRIDING SYSTEM VALUE" if any(live.columns[name][c].identity == "a" for c in columns) else ""
    )
    names = ", ".join(_ident(c) for c in columns)
    values = ", ".join("NULL" if c in nulled else f"r.{_ident(c)}" for c in columns)
    sql = text(f"INSERT INTO {live.q(name)} ({names}){overriding} SELECT {values} FROM "  # noqa: S608
               f"jsonb_populate_recordset(NULL::{live.q(name)}, CAST(:rows AS jsonb)) r")  # fmt: skip
    for start in range(0, len(rows), _BATCH):
        chunk = [{c: row.get(c) for c in columns} for row in rows[start : start + _BATCH]]
        live.conn.execute(sql, {"rows": _dumps(chunk)})


def _fill_deferred(live: _Schema, fk: _ForeignKey, rows: list[dict[str, Any]]) -> None:
    pk = live.primary.get(fk.child)
    if not pk:
        raise RestoreRefused(f"{fk.child!r} has no primary key.")
    cols = list(dict.fromkeys([*pk, *fk.child_cols]))
    values = [{c: r.get(c) for c in cols} for r in rows if all(r.get(c) is not None for c in fk.child_cols)]
    if not values:
        return
    typed = ", ".join(f"{_ident(c)} {live.type_of(fk.child, c)}" for c in cols)
    sets = ", ".join(f"{_ident(c)} = x.{_ident(c)}" for c in fk.child_cols)
    where = " AND ".join(f"t.{_ident(c)} = x.{_ident(c)}" for c in pk)
    sql = text(f"UPDATE {live.q(fk.child)} t SET {sets} FROM jsonb_to_recordset(CAST(:rows AS jsonb)) "  # noqa: S608
               f"AS x({typed}) WHERE {where}")  # fmt: skip
    for start in range(0, len(values), _BATCH):
        live.conn.execute(sql, {"rows": _dumps(values[start : start + _BATCH])})


def _relink(live: _Schema, snapshot: Snapshot) -> int:
    count = 0
    for ref in snapshot.referrers:
        table, key, columns, values = ref["table"], ref["key"], ref["columns"], ref["values"]
        if not live.has(table) or not all(c in live.columns[table] for c in [*key, *columns]):
            continue
        params: dict[str, Any] = {}
        sets, where = [], []
        for i, (column, value) in enumerate(zip(columns, values, strict=True)):
            params[f"v{i}"] = _text(value)
            sets.append(f"{_ident(column)} = CAST(:v{i} AS {live.type_of(table, column)})")
            where.append(f"{_ident(column)} IS NULL")
        for i, (column, value) in enumerate(key.items()):
            params[f"k{i}"] = _text(value)
            where.append(f"{_ident(column)} = CAST(:k{i} AS {live.type_of(table, column)})")
        sql = text(f"UPDATE {live.q(table)} SET {', '.join(sets)} WHERE {' AND '.join(where)}")  # noqa: S608
        try:
            with live.conn.begin_nested():
                count += int(live.conn.execute(sql, params).rowcount or 0)
        except Exception:  # noqa: S112 - the row it pointed at wasn't restored, or the link breaks a constraint
            continue
    return count


def _reseed(live: _Schema, plan: dict[str, list[str]], tables: Iterable[str]) -> None:
    for name in tables:
        for column in plan[name]:
            seq = live.conn.execute(text("SELECT pg_get_serial_sequence(:t, :c)"),
                                    {"t": live.q(name), "c": column}).scalar()  # fmt: skip
            if not seq:
                continue
            live.conn.execute(text(
                f"SELECT setval(CAST(:seq AS regclass), m.v, true) FROM (SELECT max({_ident(column)}) AS v "  # noqa: S608
                f"FROM {live.q(name)}) m, {seq} s WHERE m.v IS NOT NULL AND m.v >= s.last_value"
            ), {"seq": seq})  # fmt: skip


def restore(
    bind: Connection | Session,
    snapshot: Snapshot,
    *,
    mode: str = "same_ids",
    conflicts: str = "fail",
    schema: str = "public",
) -> Result:
    """Put a snapshot back (see the module docstring).

    ``mode``: ``same_ids`` (rows come back with their ids; ``SET NULL`` referrers are re-linked) or ``copy`` (new
    ids; nothing outside the snapshot is touched). ``conflicts``: ``fail`` (raise ``RestoreConflict`` before
    inserting anything), ``skip`` (leave conflicting rows, and the snapshot rows that refer to them, out) or
    ``report`` (insert nothing; return the conflicts, a dry run). Runs in a savepoint, so after any error nothing is
    left behind; the caller commits. The snapshot passed in isn't changed."""
    if mode not in ("same_ids", "copy") or conflicts not in ("fail", "skip", "report"):
        raise ValueError("mode is same_ids or copy; conflicts is fail, skip or report")
    conn = _connection(bind)
    live = _Schema(conn, schema)
    working = Snapshot.from_bytes(snapshot.to_bytes())
    plan = _plan_columns(live, working)
    result = Result()
    if mode == "copy":
        _renumber(live, working, plan)
        result.id_map = _remap(live, working)
    result.conflicts = _conflicts(live, working)
    if result.conflicts and conflicts == "fail":
        raise RestoreConflict(
            f"{len(result.conflicts)} row(s) conflict with existing data.", result.conflicts
        )
    if conflicts == "report":
        return result
    skipped = _skipped_rows(live, working, result.conflicts) if result.conflicts else {}
    order, deferred = _order(live, working)
    nulled: dict[str, set[str]] = defaultdict(set)
    for fk in deferred:
        nulled[fk.child].update(fk.child_cols)
    try:
        with conn.begin_nested():
            inserted: dict[str, list[dict[str, Any]]] = {}
            for name in order:
                data = working.tables[name]
                left_out = skipped.get(name, set())
                rows = [r for r in data.rows if _rowid(r, data.primary_key) not in left_out]
                result.skipped[name] = len(data.rows) - len(rows)
                rows = _self_ordered(live, name, rows)
                if rows:
                    _insert(live, name, plan[name], rows, nulled.get(name, set()))
                inserted[name] = rows
                result.inserted[name] = len(rows)
            for fk in deferred:
                _fill_deferred(live, fk, inserted.get(fk.child, []))
            if mode == "same_ids":
                result.relinked = _relink(live, working)
            _reseed(live, plan, [n for n, rows in inserted.items() if rows])
    except RowgraphError:
        raise
    except Exception as exc:
        message = (str(getattr(exc, "orig", None) or exc).strip().splitlines() or ["database error"])[0][:300]
        raise RowgraphError(f"The snapshot couldn't be restored: {message}") from exc
    result.applied = True
    return result


@dataclass
class Detached:
    """What :func:`detach_missing` did: the snapshot to restore, the references it cleared and the ones it couldn't
    (each ``{"table", "constraint", "columns", "parent", "count"}``)."""

    snapshot: Snapshot
    cleared: list[dict[str, Any]] = field(default_factory=list)
    missing: list[dict[str, Any]] = field(default_factory=list)


def _existing(
    live: _Schema, table: str, cols: Sequence[str], keys: Sequence[tuple[str, ...]]
) -> set[tuple[str, ...]]:
    """Which of ``keys`` (values of ``cols``) exist in ``table``."""
    typed = ", ".join(f"{_ident(c)} {live.type_of(table, c)}" for c in cols)
    match = ", ".join(f"t.{_ident(c)}" for c in cols)
    wanted = ", ".join(f"x.{_ident(c)}" for c in cols)
    pairs = ", ".join(f"'{c.replace(chr(39), chr(39) * 2)}', t.{_ident(c)}" for c in cols)
    sql = text(f"SELECT jsonb_build_object({pairs})::text FROM {live.q(table)} t WHERE ({match}) IN "  # noqa: S608
               f"(SELECT {wanted} FROM jsonb_to_recordset(CAST(:keys AS jsonb)) AS x({typed}))")  # fmt: skip
    found: set[tuple[str, ...]] = set()
    for start in range(0, len(keys), _BATCH):
        chunk = [dict(zip(cols, k, strict=True)) for k in keys[start : start + _BATCH]]
        for (raw,) in live.conn.execute(sql, {"keys": _dumps(chunk)}):
            key = _key(json.loads(raw), cols)
            if key is not None:
                found.add(key)
    return found


def detach_missing(bind: Connection | Session, snapshot: Snapshot, *, schema: str = "public") -> Detached:
    """Before restoring an old snapshot: rows it refers to outside itself may be gone since (a recording purged after
    a playlist went to the recycle bin, a folder deleted). Returns a copy of the snapshot whose references to missing
    rows are cleared where the columns may be null (the playlist slot keeps its title and artist snapshot), and lists
    the references that can't be cleared (a required owner, a required parent) as ``missing``: restoring those would
    fail, so the caller refuses with a clear reason. Read-only; the snapshot passed in isn't changed."""
    conn = _connection(bind)
    live = _Schema(conn, schema)
    working = Snapshot.from_bytes(snapshot.to_bytes())
    result = Detached(snapshot=working)
    for name, data in working.tables.items():
        if not data.rows or not live.has(name):
            continue
        for fk in live.fks:
            if fk.child != name or not all(c in data.columns for c in fk.child_cols):
                continue
            inside: set[tuple[str, ...]] = set()
            parent_data = working.tables.get(fk.parent)
            if parent_data is not None:  # rows of the snapshot come back with it
                inside = {k for k in (_key(r, fk.parent_cols) for r in parent_data.rows) if k is not None}
            refs = list(dict.fromkeys(k for k in (_key(r, fk.child_cols) for r in data.rows)
                                      if k is not None and k not in inside))  # fmt: skip
            if not refs:
                continue
            found = _existing(live, fk.parent, fk.parent_cols, refs) if live.has(fk.parent) else set()
            gone = set(refs) - found
            if not gone:
                continue
            count = sum(1 for r in data.rows if _key(r, fk.child_cols) in gone)
            item = {"table": name, "constraint": fk.name, "columns": list(fk.child_cols), "parent": fk.parent,
                    "count": count}  # fmt: skip
            if all(not live.columns[name][c].not_null for c in fk.child_cols):
                for row in data.rows:
                    if _key(row, fk.child_cols) in gone:
                        for column in fk.child_cols:
                            row[column] = None
                result.cleared.append(item)
            else:
                result.missing.append(item)
    return result


# --- vault_snapshots ----------------------------------------------------------------------------------------------


def store(
    db: Session,
    snapshot: Snapshot,
    *,
    owner_kind: str,
    owner_id: uuid.UUID | None,
    entity_type: str,
    entity_id: str,
) -> VaultSnapshot:
    """Save a snapshot as a ``vault_snapshots`` row (gzip JSON with its SHA-256) and return the row (flushed).
    ``owner_kind`` is one of ``SNAPSHOT_OWNERS``: operation, recycle_bin, revision, restore_safety."""
    from sonara.models import VaultSnapshot

    data = snapshot.to_bytes()
    row = VaultSnapshot(
        owner_kind=owner_kind,
        owner_id=owner_id,
        entity_type=entity_type,
        entity_id=str(entity_id),
        format=FORMAT,
        rows=snapshot.row_count,
        size=len(data),
        sha256=hashlib.sha256(data).digest(),
        data=data,
        alembic_revision=snapshot.alembic_revision,
    )
    db.add(row)
    db.flush()
    return row


def load(row: VaultSnapshot) -> Snapshot:
    """The snapshot of a ``vault_snapshots`` row, its SHA-256 checked first."""
    if hashlib.sha256(row.data).digest() != row.sha256:
        raise RowgraphError("The snapshot is damaged (its checksum doesn't match).")
    return Snapshot.from_bytes(row.data)
