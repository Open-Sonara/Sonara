"""Sonara Vault rowgraph snapshots (decisions §8): capture rows with everything their deletion cascades to, and
put them back, on Sonara's own tables and on a schema of test tables covering every column type and key shape."""

# ruff: noqa: S608 - the SQL here names a schema the test itself created

from __future__ import annotations

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.models import (
    Playlist,
    PlaylistActivity,
    PlaylistEntry,
    PlaylistMember,
    SmartPlaylist,
    SourceSubscription,
    User,
    VaultSnapshot,
)
from sonara.services.vault import rowgraph

pytestmark = pytest.mark.integration

_DDL = """
CREATE TYPE {s}.mood AS ENUM ('calm', 'loud');
CREATE TABLE {s}.owner (id uuid PRIMARY KEY, name text NOT NULL);
CREATE TABLE {s}.list (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES {s}.owner (id) ON DELETE CASCADE,
    name varchar(100) NOT NULL,
    name_upper text GENERATED ALWAYS AS (upper(name)) STORED,
    price numeric(24, 8),
    ratio double precision,
    raw bytea,
    tags text[] NOT NULL DEFAULT '{{}}',
    ids uuid[],
    data jsonb NOT NULL DEFAULT '{{}}',
    born date,
    at timestamptz NOT NULL DEFAULT now(),
    mood {s}.mood,
    flag boolean NOT NULL DEFAULT false,
    cover_node_id uuid,
    UNIQUE (owner_id, name)
);
CREATE TABLE {s}.node (
    id uuid PRIMARY KEY,
    list_id uuid NOT NULL REFERENCES {s}.list (id) ON DELETE CASCADE,
    parent_id uuid REFERENCES {s}.node (id) ON DELETE CASCADE,
    label text NOT NULL
);
ALTER TABLE {s}.list ADD CONSTRAINT list_cover FOREIGN KEY (cover_node_id) REFERENCES {s}.node (id) ON DELETE SET NULL;
CREATE UNIQUE INDEX node_label ON {s}.node (list_id, label) WHERE label <> '';
CREATE TABLE {s}.entry (
    list_id uuid NOT NULL REFERENCES {s}.list (id) ON DELETE CASCADE,
    pos integer NOT NULL,
    item text NOT NULL,
    PRIMARY KEY (list_id, pos)
);
CREATE TABLE {s}.note (
    id uuid PRIMARY KEY,
    list_id uuid NOT NULL,
    pos integer NOT NULL,
    body text NOT NULL,
    FOREIGN KEY (list_id, pos) REFERENCES {s}.entry (list_id, pos) ON DELETE CASCADE
);
CREATE TABLE {s}.counter (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    list_id uuid NOT NULL REFERENCES {s}.list (id) ON DELETE CASCADE,
    n integer NOT NULL
);
CREATE TABLE {s}.share (
    list_id uuid NOT NULL REFERENCES {s}.list (id) ON DELETE CASCADE,
    slot text,
    UNIQUE NULLS NOT DISTINCT (list_id, slot)
);
CREATE TABLE {s}.ref (
    id uuid PRIMARY KEY,
    list_id uuid REFERENCES {s}.list (id) ON DELETE SET NULL,
    label text NOT NULL
);
CREATE TABLE {s}.audit (id uuid PRIMARY KEY, list_id uuid REFERENCES {s}.list (id) ON DELETE CASCADE)
"""


@pytest.fixture
def rg(migrated_db: str) -> Iterator[tuple[Engine, str]]:
    """A schema of test tables, dropped afterwards."""
    schema = f"rg_{uuid.uuid4().hex[:8]}"
    engine = create_engine(migrated_db, poolclass=NullPool)
    with engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
        for statement in _DDL.format(s=schema).split(";"):
            if statement.strip():
                conn.execute(text(statement))
    try:
        yield engine, schema
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()


def _fill(conn: Connection, s: str) -> dict[str, Any]:
    owner, other_owner = uuid.uuid4(), uuid.uuid4()
    lst, other = uuid.uuid4(), uuid.uuid4()
    root, child, grandchild = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ref = uuid.uuid4()
    conn.execute(
        text(f"INSERT INTO {s}.owner VALUES (:a, 'Ann'), (:b, 'Bob')"), {"a": owner, "b": other_owner}
    )
    conn.execute(
        text(
            f"INSERT INTO {s}.list (id, owner_id, name, price, ratio, raw, tags, ids, data, born, at, mood, flag) "
            "VALUES (:id, :owner, 'Road trip', 1234567890123456.12345678, 0.1, '\\x00ff10'::bytea, "
            "ARRAY['a', 'b,c', 'd\"e'], ARRAY[:owner]::uuid[], "
            "CAST(:data AS jsonb), DATE '2024-02-29', TIMESTAMPTZ '2026-12-11 10:11:12.345678+00', 'loud', true)"
        ),
        {
            "id": lst,
            "owner": owner,
            "data": '{"gain": 0.1, "big": 12345678901234567890, "nested": {"x": [1, 2.5]}}',
        },
    )
    conn.execute(text(f"INSERT INTO {s}.list (id, owner_id, name) VALUES (:id, :owner, 'Other')"),
                 {"id": other, "owner": other_owner})  # fmt: skip
    conn.execute(
        text(
            f"INSERT INTO {s}.node VALUES (:r, :l, NULL, 'root'), (:c, :l, :r, 'child'), (:g, :l, :c, 'grand')"
        ),
        {"r": root, "c": child, "g": grandchild, "l": lst},
    )
    conn.execute(text(f"UPDATE {s}.list SET cover_node_id = :c WHERE id = :l"), {"c": child, "l": lst})
    conn.execute(text(f"INSERT INTO {s}.entry VALUES (:l, 1, 'one'), (:l, 2, 'two')"), {"l": lst})
    conn.execute(text(f"INSERT INTO {s}.note VALUES (:a, :l, 2, 'second'), (:b, :l, 2, 'again')"),
                 {"a": uuid.uuid4(), "b": uuid.uuid4(), "l": lst})  # fmt: skip
    conn.execute(
        text(f"INSERT INTO {s}.counter (list_id, n) VALUES (:l, 1), (:l, 2), (:o, 3)"), {"l": lst, "o": other}
    )
    conn.execute(text(f"INSERT INTO {s}.share VALUES (:l, NULL), (:l, 'x')"), {"l": lst})
    conn.execute(text(f"INSERT INTO {s}.ref VALUES (:r, :l, 'points at the list')"), {"r": ref, "l": lst})
    conn.execute(text(f"INSERT INTO {s}.audit VALUES (:a, :l)"), {"a": uuid.uuid4(), "l": lst})
    return {"owner": owner, "other_owner": other_owner, "list": lst, "other": other, "root": root, "child": child,
            "grandchild": grandchild, "ref": ref}  # fmt: skip


def _dump(conn: Connection, s: str, table: str) -> list[str]:
    return sorted(conn.execute(text(f"SELECT to_jsonb(t.*)::text FROM {s}.{table} t")).scalars())


TABLES = ("owner", "list", "node", "entry", "note", "counter", "share", "ref", "audit")


def _state(conn: Connection, s: str) -> dict[str, list[str]]:
    return {t: _dump(conn, s, t) for t in TABLES}


def test_round_trip_every_column_type_key_shape_and_cascade(rg: tuple[Engine, str]) -> None:
    engine, s = rg
    with engine.begin() as conn:
        ids = _fill(conn, s)
        before = _state(conn, s)
        snap = rowgraph.capture(conn, "list", [ids["list"]], schema=s)
    # four levels of cascades (list → entry → note), composite keys, a self-referencing table, an identity column
    assert snap.counts() == {
        "list": 1,
        "node": 3,
        "entry": 2,
        "note": 2,
        "counter": 2,
        "share": 2,
        "audit": 1,
    }
    assert "name_upper" not in snap.tables["list"].columns  # generated columns are rebuilt, not captured
    assert snap.tables["entry"].primary_key == ["list_id", "pos"]
    row = snap.rows("list")[0]
    assert row["price"] == "1234567890123456.12345678" and row["raw"] == "\\x00ff10"
    assert snap.referrers == [{"table": "ref", "constraint": "ref_list_id_fkey", "key": {"id": str(ids["ref"])},
                               "columns": ["list_id"], "values": [str(ids["list"])]}]  # fmt: skip
    # serialization keeps everything
    again = rowgraph.Snapshot.from_bytes(snap.to_bytes())
    assert again.to_dict() == snap.to_dict() and snap.to_bytes() == again.to_bytes()

    with engine.begin() as conn:
        conn.execute(text(f"DELETE FROM {s}.list WHERE id = :l"), {"l": ids["list"]})
        assert conn.execute(text(f"SELECT list_id FROM {s}.ref")).scalar() is None
    with engine.begin() as conn:
        # parents first even when the snapshot lists children first
        snap.tables["node"].rows.reverse()
        result = rowgraph.restore(conn, snap, schema=s)
        assert result.applied and result.relinked == 1 and not result.conflicts
        assert result.inserted == {
            "audit": 1,
            "counter": 2,
            "entry": 2,
            "list": 1,
            "node": 3,
            "note": 2,
            "share": 2,
        }
    with engine.begin() as conn:
        assert _state(conn, s) == before
        assert conn.execute(
            text(f"SELECT name_upper FROM {s}.list WHERE id = :l"), {"l": ids["list"]}
        ).scalar() == ("ROAD TRIP")
        data = conn.execute(text(f"SELECT data FROM {s}.list WHERE id = :l"), {"l": ids["list"]}).scalar()
        assert data == {"gain": 0.1, "big": 12345678901234567890, "nested": {"x": [1, 2.5]}}
        price = conn.execute(text(f"SELECT price FROM {s}.list WHERE id = :l"), {"l": ids["list"]}).scalar()
        assert price == Decimal("1234567890123456.12345678")
        # the identity sequence moved past the restored ids
        conn.execute(text(f"INSERT INTO {s}.counter (list_id, n) VALUES (:l, 9)"), {"l": ids["list"]})


def test_conflicts_are_found_before_anything_is_inserted(rg: tuple[Engine, str]) -> None:
    engine, s = rg
    with engine.begin() as conn:
        ids = _fill(conn, s)
        snap = rowgraph.capture(conn, "list", [ids["list"]], schema=s)
    # restoring rows that are still there: every key conflicts, nulls-not-distinct unique included
    with engine.begin() as conn:
        report = rowgraph.restore(conn, snap, conflicts="report", schema=s)
        assert not report.applied and not report.inserted
        constraints = {(c["table"], c["constraint"]) for c in report.conflicts}
        assert ("list", "list_pkey") in constraints and ("entry", "entry_pkey") in constraints
        assert ("share", "share_list_id_slot_key") in constraints
    with engine.begin() as conn:
        conn.execute(text(f"DELETE FROM {s}.list WHERE id = :l"), {"l": ids["list"]})
        # someone took the name meanwhile
        conn.execute(text(f"INSERT INTO {s}.list (id, owner_id, name) VALUES (:id, :o, 'Road trip')"),
                     {"id": uuid.uuid4(), "o": ids["owner"]})  # fmt: skip
        before = _state(conn, s)
    with engine.begin() as conn, pytest.raises(rowgraph.RestoreConflict) as raised:
        rowgraph.restore(conn, snap, schema=s)
    assert raised.value.conflicts == [{"table": "list", "constraint": "list_owner_id_name_key",
                                       "key": {"owner_id": str(ids["owner"]), "name": "Road trip"}}]  # fmt: skip
    with engine.begin() as conn:
        assert _state(conn, s) == before
        # skip: the conflicting row and every snapshot row under it stay out
        result = rowgraph.restore(conn, snap, conflicts="skip", schema=s)
        assert result.applied and sum(result.inserted.values()) == 0
        assert result.skipped == {
            "audit": 1,
            "counter": 2,
            "entry": 2,
            "list": 1,
            "node": 3,
            "note": 2,
            "share": 2,
        }
        assert _state(conn, s) == before


def test_copy_mode_gives_new_ids_and_remaps_references(rg: tuple[Engine, str]) -> None:
    engine, s = rg
    with engine.begin() as conn:
        ids = _fill(conn, s)
        snap = rowgraph.capture(conn, "list", [ids["list"]], schema=s)
        with pytest.raises(rowgraph.RestoreConflict):  # the original keeps its (owner, name)
            rowgraph.restore(conn, snap, mode="copy", schema=s)
        conn.execute(text(f"UPDATE {s}.list SET name = 'Road trip (old)' WHERE id = :l"), {"l": ids["list"]})
        result = rowgraph.restore(conn, snap, mode="copy", schema=s)
        assert result.applied and result.relinked == 0
        new_list = result.id_map[str(ids["list"])]
        assert (
            new_list != str(ids["list"]) and len(result.id_map) == 1 + 3 + 2 + 1
        )  # list, nodes, notes, audit
        assert (
            conn.execute(
                text(f"SELECT count(*) FROM {s}.list WHERE owner_id = :o"), {"o": ids["owner"]}
            ).scalar()
            == 2
        )
        new_child = result.id_map[str(ids["child"])]
        row = conn.execute(
            text(f"SELECT cover_node_id FROM {s}.list WHERE id = :l"), {"l": new_list}
        ).scalar()
        assert str(row) == new_child  # a foreign key in a cycle, filled in after the inserts
        parents = dict(conn.execute(text(f"SELECT id::text, parent_id::text FROM {s}.node WHERE list_id = :l"),
                                    {"l": new_list}).all())  # fmt: skip
        assert parents[new_child] == result.id_map[str(ids["root"])]
        assert (
            conn.execute(text(f"SELECT count(*) FROM {s}.entry WHERE list_id = :l"), {"l": new_list}).scalar()
            == 2
        )
        assert (
            conn.execute(
                text(f"SELECT count(*) FROM {s}.counter WHERE list_id = :l"), {"l": new_list}
            ).scalar()
            == 2
        )
        # the referrer still points at the original
        assert str(conn.execute(text(f"SELECT list_id FROM {s}.ref")).scalar()) == str(ids["list"])
        # the caller's snapshot isn't changed
        assert snap.rows("list")[0]["id"] == str(ids["list"])


def test_schema_changes_after_capture(rg: tuple[Engine, str]) -> None:
    engine, s = rg
    with engine.begin() as conn:
        ids = _fill(conn, s)
        snap = rowgraph.capture(conn, "list", [ids["list"]], schema=s)
        conn.execute(text(f"DELETE FROM {s}.list WHERE id = :l"), {"l": ids["list"]})
        conn.execute(text(f"ALTER TABLE {s}.list ADD COLUMN stars integer NOT NULL DEFAULT 7"))
        conn.execute(text(f"ALTER TABLE {s}.list DROP COLUMN ratio"))
    with engine.begin() as conn:
        result = rowgraph.restore(conn, snap, schema=s)
        assert result.inserted["list"] == 1
        assert (
            conn.execute(text(f"SELECT stars FROM {s}.list WHERE id = :l"), {"l": ids["list"]}).scalar() == 7
        )
        conn.execute(text(f"DELETE FROM {s}.list WHERE id = :l"), {"l": ids["list"]})
        conn.execute(text(f"ALTER TABLE {s}.list ADD COLUMN required text NOT NULL DEFAULT 'x'"))
        conn.execute(text(f"ALTER TABLE {s}.list ALTER COLUMN required DROP DEFAULT"))
        with pytest.raises(rowgraph.RestoreRefused, match=r"list\.required was added after this snapshot"):
            rowgraph.restore(conn, snap, schema=s)
        conn.execute(text(f"DROP TABLE {s}.audit"))
        conn.execute(text(f"ALTER TABLE {s}.list DROP COLUMN required"))
        with pytest.raises(rowgraph.RestoreRefused, match="'audit' no longer exists"):
            rowgraph.restore(conn, snap, schema=s)


def test_capture_from_another_connection_and_guards(rg: tuple[Engine, str], migrated_db: str) -> None:
    engine, s = rg
    with engine.begin() as conn:
        ids = _fill(conn, s)
    # a second engine (another database connection, as when capturing from a staging database)
    other = create_engine(migrated_db, poolclass=NullPool)
    try:
        with other.connect() as conn:
            snap = rowgraph.capture(
                conn, "owner", [ids["owner"], ids["owner"]], schema=s, skip_tables=("audit",)
            )
            assert "audit" not in snap.tables and snap.counts()["owner"] == 1 and snap.counts()["list"] == 1
            with pytest.raises(rowgraph.SnapshotTooLarge):
                rowgraph.capture(conn, "owner", [ids["owner"]], schema=s, max_rows=5)
            with pytest.raises(rowgraph.RowgraphError, match="2-column primary key"):
                rowgraph.capture(conn, "entry", [ids["list"]], schema=s)
            entry = rowgraph.capture(conn, "entry", [(ids["list"], 2)], schema=s)
            assert entry.counts() == {"entry": 1, "note": 2}
            assert rowgraph.capture(conn, "list", [uuid.uuid4()], schema=s).row_count == 0
            with pytest.raises(rowgraph.RowgraphError, match="no table"):
                rowgraph.capture(conn, "missing", [1], schema=s)
    finally:
        other.dispose()
    with engine.begin() as conn:
        conn.execute(text(f"DELETE FROM {s}.owner WHERE id = :o"), {"o": ids["owner"]})
        result = rowgraph.restore(conn, snap, schema=s)
        assert result.inserted["owner"] == 1 and result.relinked == 1
    with pytest.raises(ValueError, match="mode is same_ids or copy"):
        rowgraph.restore(engine.connect(), snap, mode="other", schema=s)


def test_playlist_with_entries_members_rules_and_a_set_null_referrer(db: Session) -> None:
    ann = User(username="ann", display_name="Ann", password_hash="x")
    bob = User(username="bob", display_name="Bob", password_hash="x")
    db.add_all([ann, bob])
    db.flush()
    playlist = Playlist(owner_id=ann.id, name="Smart one", kind="smart", position="a", visibility="shared")
    db.add(playlist)
    db.flush()
    db.add_all([
        PlaylistEntry(playlist_id=playlist.id, position="a", title_snapshot="One", added_by_id=bob.id),
        PlaylistEntry(playlist_id=playlist.id, position="b", title_snapshot="Two"),
        PlaylistMember(playlist_id=playlist.id, user_id=bob.id, role="collaborator", can_remove=True),
        SmartPlaylist(playlist_id=playlist.id, rules={"match": "all", "rules": [{"field": "year", "op": "gt",
                                                                                 "value": 1999.5}]}),
        PlaylistActivity(playlist_id=playlist.id, actor_id=bob.id, action="added", details={"count": 2}),
    ])  # fmt: skip
    subscription = SourceSubscription(owner_id=ann.id, name="Feed", provider="spotify", source_kind="playlist",
                                      source_id="abc", source_url="https://example.invalid/p",
                                      playlist_id=playlist.id)  # fmt: skip
    db.add(subscription)
    db.commit()
    playlist_id, subscription_id = playlist.id, subscription.id

    snap = rowgraph.capture(db, "playlists", [playlist_id])
    assert snap.counts() == {"playlists": 1, "playlist_entries": 2, "playlist_members": 1, "smart_playlists": 1,
                             "playlist_activity": 1}  # fmt: skip
    assert [r["table"] for r in snap.referrers] == ["source_subscriptions"]
    assert snap.alembic_revision is not None
    stored = rowgraph.store(db, snap, owner_kind="recycle_bin", owner_id=None, entity_type="playlist",
                            entity_id=str(playlist_id))  # fmt: skip
    db.execute(Playlist.__table__.delete().where(Playlist.id == playlist_id))
    db.commit()
    db.expire_all()
    assert db.get(SourceSubscription, subscription_id).playlist_id is None  # type: ignore[union-attr]

    row = db.scalars(select(VaultSnapshot)).one()
    assert row.rows == 6 and row.size == len(row.data) and row.id == stored.id
    result = rowgraph.restore(db, rowgraph.load(row))
    db.commit()
    db.expire_all()
    assert result.relinked == 1
    restored = db.get(Playlist, playlist_id)
    assert restored is not None and restored.name == "Smart one" and restored.kind == "smart"
    assert db.get(SourceSubscription, subscription_id).playlist_id == playlist_id  # type: ignore[union-attr]
    rules = db.get(SmartPlaylist, playlist_id)
    assert rules is not None and rules.rules["rules"][0]["value"] == 1999.5
    member = db.get(PlaylistMember, (playlist_id, bob.id))
    assert member is not None and member.role == "collaborator" and member.can_remove
    titles = sorted(e.title_snapshot or "" for e in db.scalars(select(PlaylistEntry)))
    assert titles == ["One", "Two"]

    row.data = row.data[:-3] + b"xyz"
    with pytest.raises(rowgraph.RowgraphError, match="damaged"):
        rowgraph.load(row)
