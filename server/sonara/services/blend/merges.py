"""A recording gets another name: what the Blends stored about it follows (decisions §11.3, §11.4; builder BL).

* Two library tracks are merged (``library.duplicates.merge_track_into`` calls :func:`on_track_merge` before the source
  goes): votes, notes, pins, exclusions, discoveries and playlists move to the one that stays.
* Something from outside is in the library now (:func:`arrived`): its ``x:`` key becomes the track's ``t:`` key, so a veto
  or a pin from before counts for the track, as Time Machine does with its plays.
* Two artists, genres or compositions are merged (:func:`on_artist_merge`, :func:`on_genre_merge`,
  :func:`on_composition_merge`).

Tables are found by their columns in the models (:data:`_TABLES`), ids inside JSON where :data:`_JSON` says.

When both names were known, one row stays. **A veto wins** (also an exclusion: the one that lasts longer, and a rejected
discovery stays rejected); of two votes by the same person the later one counts; notes are joined. Raw SQL on purpose,
like ``collections/merges.py``: merges run in bulk.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara.db.base import Base
from sonara.models import blend as models

__all__ = ["arrived", "on_artist_merge", "on_composition_merge", "on_genre_merge", "on_track_merge"]

_SAME = "s.blend_id = d.blend_id AND s.recording_key = :old AND d.recording_key = :new"

_STATEMENTS = (
    # Playlists: twice in one playlist is once now, at the earlier place.
    "UPDATE blend_entries d SET pinned = true FROM blend_entries s WHERE s.snapshot_id = d.snapshot_id"
    " AND s.recording_key IN (:old, :new) AND d.recording_key IN (:old, :new) AND s.id <> d.id AND s.pinned"
    " AND NOT d.pinned AND s.removed_at IS NULL AND d.removed_at IS NULL",
    "DELETE FROM blend_entries d USING blend_entries s WHERE s.snapshot_id = d.snapshot_id"
    " AND s.recording_key IN (:old, :new) AND d.recording_key IN (:old, :new) AND s.recording_key <> d.recording_key"
    " AND s.removed_at IS NULL AND d.removed_at IS NULL AND (s.position, s.id) < (d.position, d.id)",
    # Added by hand or pinned: pinned wins.
    "UPDATE blend_curated d SET kind = 'pinned' FROM blend_curated s WHERE {same} AND s.kind = 'pinned'",
    "DELETE FROM blend_curated s USING blend_curated d WHERE {same}",
    # Suggestions: one open suggestion per recording.
    "DELETE FROM blend_suggestions s USING blend_suggestions d WHERE {same} AND s.status = 'pending'"
    " AND d.status = 'pending'",
    "UPDATE blend_suggestions SET replaces_key = :new WHERE replaces_key = :old",
    # Votes: the later word of the same person on the same thing. A veto is a row of its own, so it is never lost.
    # A vote that counts wins over one that waits for the next tick (held): it was never seen. A newer held one becomes
    # its change for the next tick (``next_value``, as ``feedback.give`` stores it), so nothing shows before then.
    "UPDATE blend_feedback o SET next_value = h.value, updated_at = h.updated_at FROM blend_feedback h"
    " WHERE h.blend_id = o.blend_id AND h.member_id = o.member_id AND h.aspect = o.aspect"
    " AND h.recording_key IN (:old, :new) AND o.recording_key IN (:old, :new) AND h.id <> o.id AND h.held"
    " AND NOT o.held AND h.updated_at > o.updated_at",
    "DELETE FROM blend_feedback h USING blend_feedback o WHERE h.blend_id = o.blend_id AND h.member_id = o.member_id"
    " AND h.aspect = o.aspect AND h.recording_key IN (:old, :new) AND o.recording_key IN (:old, :new) AND h.id <> o.id"
    " AND h.held AND NOT o.held",
    "DELETE FROM blend_feedback d USING blend_feedback s WHERE {same} AND s.member_id = d.member_id"
    " AND s.aspect = d.aspect AND s.updated_at > d.updated_at",
    "DELETE FROM blend_feedback s USING blend_feedback d WHERE {same} AND s.member_id = d.member_id"
    " AND s.aspect = d.aspect",
    # What stays out: whichever lasts longer (no end: always).
    # One that counts wins over one that waits for the next tick or is on its way out.
    "UPDATE blend_exclusions d SET held = d.held AND s.held, withdrawn = d.withdrawn AND s.withdrawn"
    " FROM blend_exclusions s WHERE s.blend_id = d.blend_id AND s.member_id IS NOT DISTINCT FROM d.member_id"
    " AND s.kind = 'recording' AND d.kind = 'recording' AND s.ref_key = :old AND d.ref_key = :new",
    "UPDATE blend_exclusions d SET until = s.until FROM blend_exclusions s WHERE s.blend_id = d.blend_id"
    " AND s.member_id IS NOT DISTINCT FROM d.member_id AND s.kind = 'recording' AND d.kind = 'recording'"
    " AND s.ref_key = :old AND d.ref_key = :new AND d.until IS NOT NULL AND (s.until IS NULL OR s.until > d.until)",
    "DELETE FROM blend_exclusions s USING blend_exclusions d WHERE s.blend_id = d.blend_id"
    " AND s.member_id IS NOT DISTINCT FROM d.member_id AND s.kind = 'recording' AND d.kind = 'recording'"
    " AND s.ref_key = :old AND d.ref_key = :new",
    "UPDATE blend_exclusions SET ref_key = :new, ref_id = CAST(:track AS uuid) WHERE kind = 'recording'"
    " AND ref_key = :old",
    # Notes: both.
    "UPDATE blend_notes d SET text = left(d.text || E'\\n' || s.text, 1000) FROM blend_notes s WHERE {same}"
    " AND s.member_id = d.member_id",
    "DELETE FROM blend_notes s USING blend_notes d WHERE {same} AND s.member_id = d.member_id",
    # Discoveries: rejected stays rejected.
    "UPDATE blend_discoveries d SET status = 'rejected' FROM blend_discoveries s WHERE {same}"
    " AND s.status = 'rejected'",
    "DELETE FROM blend_discoveries s USING blend_discoveries d WHERE {same}",
    # Influence: something certain wins over something inferred.
    "DELETE FROM blend_influence d USING blend_influence s WHERE s.blend_id = d.blend_id"
    " AND s.listener_id = d.listener_id AND s.kind = d.kind AND s.subject_key = :old AND d.subject_key = :new"
    " AND s.certainty = 'confirmed' AND d.certainty = 'inferred'",
    "DELETE FROM blend_influence s USING blend_influence d WHERE s.blend_id = d.blend_id"
    " AND s.listener_id = d.listener_id AND s.kind = d.kind AND s.subject_key = :old AND d.subject_key = :new",
    "UPDATE blend_influence SET subject_key = :new WHERE subject_key = :old",
)
# What happened once has happened once for the one that stays, too (artists and genres are noted by their plain id). Not
# when something from outside arrives: voting looks for a shared favorite under both of its keys.
_LEDGER = (
    "DELETE FROM blend_ledger s USING blend_ledger d WHERE s.blend_id = d.blend_id AND s.kind = d.kind"
    " AND s.period_key = d.period_key AND s.subject_key = :old AND d.subject_key = :new",
    "UPDATE blend_ledger SET subject_key = :new WHERE subject_key = :old",
)
# Every Blend table with a recording in it gets the new name, read from the models: a table added later is followed by
# itself. Only one that may hold a recording once (per Blend, person…) needs statements above that decide which row stays.
_TABLES = [t for t in Base.metadata.sorted_tables if t.name.startswith("blend")]
_KEY = (
    *(s.replace("{same}", _SAME) for s in _STATEMENTS),
    *(f"UPDATE {t.name} SET recording_key = :new{', track_id = CAST(:track AS uuid)' if 'track_id' in t.c else ''}"  # noqa: S608
      " WHERE recording_key = :old" for t in _TABLES if "recording_key" in t.c),
)  # fmt: skip
# Rows that name the source beside a key of their own (a reference recording that is in the library)
_TRACK = tuple(
    f"UPDATE {t.name} SET {name} = :t WHERE {name} = :s"  # noqa: S608
    for t in _TABLES
    for name in ("track_id", "resolved_track_id")
    if name in t.c
)
# JSON that names tracks, artists, genres or compositions by id or key: what a Blend leaves out or asks for (a name that
# is gone would let that music in again), and what recaps, challenges and changes of taste are about.
_JSON = (("blends", "rules"), ("blend_recaps", "data"), ("blend_challenges", "questions"),
         ("blend_challenges", "config"))  # fmt: skip
_LEDGER_JSON = (("blend_ledger", "data"),)
# An artist, genre or composition (``:kind`` as in ``blend_exclusions.kind``)
_SUBJECT = (
    # one that counts wins over one that waits for the next tick or is on its way out, whichever row stays
    "UPDATE blend_exclusions d SET held = d.held AND s.held, withdrawn = d.withdrawn AND s.withdrawn"
    " FROM blend_exclusions s WHERE s.blend_id = d.blend_id AND s.member_id IS NOT DISTINCT FROM d.member_id"
    " AND s.kind = :kind AND d.kind = :kind AND s.ref_id = :s AND d.ref_id = :t",
    "UPDATE blend_exclusions s SET held = d.held, withdrawn = d.withdrawn"
    " FROM blend_exclusions d WHERE s.blend_id = d.blend_id AND s.member_id IS NOT DISTINCT FROM d.member_id"
    " AND s.kind = :kind AND d.kind = :kind AND s.ref_id = :s AND d.ref_id = :t",
    "DELETE FROM blend_exclusions s USING blend_exclusions d WHERE s.blend_id = d.blend_id"
    " AND s.member_id IS NOT DISTINCT FROM d.member_id AND s.kind = :kind AND d.kind = :kind"
    " AND s.ref_id = :s AND d.ref_id = :t AND (d.until IS NULL OR d.until >= s.until)",
    "DELETE FROM blend_exclusions d USING blend_exclusions s WHERE s.blend_id = d.blend_id"
    " AND s.member_id IS NOT DISTINCT FROM d.member_id AND s.kind = :kind AND d.kind = :kind"
    " AND s.ref_id = :s AND d.ref_id = :t",
    "UPDATE blend_exclusions SET ref_id = :t, ref_key = replace(ref_key, CAST(:s AS text), CAST(:t AS text))"
    " WHERE kind = :kind AND ref_id = :s",
)
_INFLUENCE = (
    "DELETE FROM blend_influence s USING blend_influence d WHERE s.blend_id = d.blend_id"
    " AND s.listener_id = d.listener_id AND s.kind = d.kind AND s.{column} = :s"
    " AND d.subject_key = replace(s.subject_key, CAST(:s AS text), CAST(:t AS text)) AND d.id <> s.id",
    "UPDATE blend_influence SET {column} = :t, subject_key = replace(subject_key, CAST(:s AS text), CAST(:t AS text))"
    " WHERE {column} = :s",
)


def _run(db: Session, statements: tuple[str, ...], params: dict[str, object]) -> None:
    for statement in statements:
        db.execute(text(statement), params)


def _name(value: str, old: str, new: str) -> str:
    """An id, or a key that ends with it (``t:…``, ``artist:…``); a recording from outside is a track now."""
    kind, colon, found = value.rpartition(":")
    return value if found != old else f"{'t' if kind == 'x' else kind}{colon}{new}"


def _renamed(value: Any, old: str, new: str) -> Any:
    """JSON with ids replaced, where they are values and where they are the keys of an object. What was said about both is
    put together: numbers are added, lists and objects joined. A list of ids names each once; other lists keep their
    length, because a challenge's answer is a place in its choices."""
    if isinstance(value, str):
        return _name(value, old, new)
    if isinstance(value, list):
        items = [_renamed(item, old, new) for item in value]
        return list(dict.fromkeys(items)) if all(isinstance(item, str) for item in items) else items
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key, item = _name(key, old, new), _renamed(item, old, new)
            out[key] = _joined(out[key], item) if key in out else item
        return out
    return value


def _joined(a: Any, b: Any) -> Any:
    if isinstance(a, dict) and isinstance(b, dict):
        return a | {key: _joined(a[key], item) if key in a else item for key, item in b.items()}
    if isinstance(a, list) and isinstance(b, list):
        return a + [item for item in b if item not in a]
    if isinstance(a, int | float) and isinstance(b, int | float) and not isinstance(a, bool):
        return a + b
    return a


def _rename_json(
    db: Session, source_id: uuid.UUID, target_id: uuid.UUID, tables: tuple[tuple[str, str], ...]
) -> None:
    old, new = str(source_id), str(target_id)
    for table, column in tables:
        rows = db.execute(
            text(f"SELECT id, {column} FROM {table} WHERE strpos({column}::text, :old) > 0 FOR UPDATE"),  # noqa: S608
            {"old": old},
        ).all()
        for row_id, value in rows:
            db.execute(
                text(f"UPDATE {table} SET {column} = CAST(:value AS jsonb) WHERE id = :id"),  # noqa: S608
                {"value": json.dumps(_renamed(value, old, new)), "id": row_id},
            )


def _forget(db: Session) -> None:
    """Blend rows this session loaded before are read again (others stay: the merge's caller still works with them)."""
    for row in list(db.identity_map.values()):
        if type(row).__module__ == models.__name__:
            db.expire(row)


def on_track_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Two tracks are merged into ``target`` (call it before the source is deleted)."""
    if source_id == target_id:
        return
    db.flush()
    _run(db, (*_KEY, *_LEDGER), {"old": f"t:{source_id}", "new": f"t:{target_id}", "track": target_id})
    _run(db, _TRACK, {"s": source_id, "t": target_id})
    _rename_json(db, source_id, target_id, _JSON + _LEDGER_JSON)
    _forget(db)


def arrived(db: Session, external_id: uuid.UUID, track_id: uuid.UUID) -> None:
    """The outside recording ``external_id`` is this track of the library. What is stored keeps saying where it came from
    (``external_recording_id``), and the ledger keeps the key something happened under."""
    db.flush()
    _run(db, _KEY, {"old": f"x:{external_id}", "new": f"t:{track_id}", "track": track_id})
    _rename_json(db, external_id, track_id, _JSON)
    _forget(db)


def _subject(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID, *columns: str) -> None:
    if source_id == target_id:
        return
    db.flush()
    params: dict[str, object] = {"s": source_id, "t": target_id}
    _run(db, _SUBJECT, {**params, "kind": kind})
    for column in columns:
        _run(db, tuple(s.replace("{column}", column) for s in _INFLUENCE), params)
    _run(db, _LEDGER, {"old": str(source_id), "new": str(target_id)})
    _rename_json(db, source_id, target_id, _JSON + _LEDGER_JSON)
    _forget(db)


def on_artist_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Two artists are merged into ``target`` (call it before the source is deleted)."""
    _subject(db, "artist", source_id, target_id, "artist_id")


def on_genre_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Two genres are merged into ``target``: rules about them and what stays out (before the source is deleted)."""
    _subject(db, "genre", source_id, target_id, "genre_id")


def on_composition_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Two compositions are merged into ``target``: songs that stay out in every version do so under the new one."""
    _subject(db, "work", source_id, target_id)
