"""Answers that were kept as they were: in a report's run, a share, a dashboard's snapshot.

:func:`fit` keeps them small. :func:`for_reader` gives them to somebody: whoever reads, also the owner months later, sees no
name their account may not see today (a restricted account, another's private playlist or device). Numbers stay as they were
counted; what was deleted from the library since keeps its name. ``drill`` and cached flags mean something to the owner only:
the same filter asked by somebody else would show their own listening.
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Album, Artist, Composition, Genre, Track, User
from sonara.services.insights import registry
from sonara.services.insights.query import engine, refs
from sonara.services.insights.scope import as_person

__all__ = ["HIDDEN", "MAX_BYTES", "fit", "for_reader", "numbers", "permissions_missing", "size"]

MAX_BYTES = 2 * 1024 * 1024
HIDDEN = "Not visible to you"
_TABLES: dict[str, Any] = {
    "track": Track,
    "album": Album,
    "artist": Artist,
    "genre": Genre,
    "work": Composition,
}


def size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def fit(answers: list[dict[str, Any]], most: int = MAX_BYTES) -> list[dict[str, Any]]:
    """The same answers in at most ``most`` bytes: the longest lists lose their last rows, and say so."""
    out = list(answers)
    sizes = [size(a) for a in out]
    while sum(sizes) > most:
        index = max(
            range(len(out)), key=lambda i: (len((out[i].get("result") or {}).get("rows") or ()), sizes[i])
        )
        result = out[index].get("result")
        rows = (result or {}).get("rows") or []
        if not result or len(rows) <= 1:
            # nothing left to shorten: a module's answer or texts alone
            out[index] = {**out[index], "state": "failed", "result": None, "module": None,
                          "error": {"code": "too_large", "message": "This is too large to be kept.", "details": None}}  # fmt: skip
        else:
            warnings = [w for w in result["warnings"] if w["code"] != "truncated"]
            kept = {
                **result,
                "rows": rows[: len(rows) // 2],
                "warnings": [*warnings, registry.warning("truncated")],
            }
            out[index] = {**out[index], "result": kept}
        sizes[index] = size(out[index])
        if sizes[index] <= 400 and sum(sizes) > most and all(s <= 400 for s in sizes):
            break  # only the frames of the answers are left
    return out


def permissions_missing(reader: User, permissions: Iterable[str]) -> list[str]:
    """What this person lacks to open something that was counted with these permissions."""
    return sorted(p for p in permissions if not reader.has_permission(p))


def _ids(result: Mapping[str, Any]) -> dict[str, set[str]]:
    """The things a result names: ``{entity: ids}``."""
    found: dict[str, set[str]] = {}
    for column in result.get("columns") or ():
        if column.get("entity") is None:
            continue
        ids = {row["keys"][column["key"]]["id"] for row in (*result["rows"], *(result.get("other") or ())) if column["key"] in row["keys"]}  # fmt: skip
        found.setdefault(column["entity"], set()).update(i for i in ids if i is not None and _is_id(i))
    return found


def _is_id(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False  # something that only has a name (a play of an import that isn't in the library)
    return True


def _gone(db: Session, kind: str, ids: Iterable[str]) -> set[str]:
    """Those that aren't in the library at all any more (asked without anybody's restrictions: nothing but whether they exist
    is learned)."""
    model = _TABLES.get(kind)
    wanted = set(ids)
    if model is None or not wanted:
        return set()
    table = model.__table__
    there: set[str] = set()
    listed = sorted(wanted)
    for start in range(0, len(listed), refs.BATCH):
        part = [uuid.UUID(i) for i in listed[start : start + refs.BATCH]]
        there |= {str(i) for i in db.execute(select(table.c.id).where(table.c.id.in_(part))).scalars()}
    return wanted - there


def for_reader(
    db: Session, reader: User, owner_id: uuid.UUID, answers: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """What ``reader`` sees of somebody's kept answers (see the module). Their permissions are the caller's to check."""
    own = reader.id == owner_id
    out = [copy.deepcopy(dict(a)) for a in answers]
    wanted: dict[str, set[str]] = {}
    for answer in out:
        result = answer.get("result")
        if result:
            for kind, ids in _ids(result).items():
                wanted.setdefault(kind, set()).update(ids)
    hidden: set[str] = set()
    with as_person(db, reader):
        ctx = engine.context(db, reader)
        for kind, ids in wanted.items():
            unseen = ids - set(refs.describe(ctx, kind, sorted(ids)))
            if kind in _TABLES or not own:  # the owner's own devices and playlists keep the names they had
                hidden |= unseen - _gone(db, kind, unseen)
    for answer in out:
        result = answer.get("result")
        if result:
            _redact(result, hidden, own)
        if not own:
            answer["missing"] = []
            if answer.get("query") is not None:
                answer["query"] = {k: v for k, v in answer["query"].items() if k != "filters"}
    return out


def _redact(result: dict[str, Any], hidden: set[str], own: bool) -> None:
    for row in (*result["rows"], *(result.get("other") or ())):
        covered = False
        for key in row["keys"].values():
            if key["id"] in hidden:
                key.update(id=None, label=HIDDEN, image=None, detail=None)
                covered = True
        if covered or not own:
            row["drill"] = None
    if not own:
        result["labels"] = {}
        result["query"] = {k: v for k, v in result["query"].items() if k != "filters"}
    elif hidden:
        result["labels"] = {k: v for k, v in result["labels"].items() if k not in hidden}


def numbers(answers: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """The totals behind each widget, for automation: ``{widget: {metric: value, "<metric>_before": …, "<metric>_change": …,
    "<metric>_percent": …, "currency": …}}``. What isn't known is null."""
    out: dict[str, dict[str, Any]] = {}
    for answer in answers:
        result = answer.get("result")
        if not result:
            continue
        found: dict[str, Any] = {}
        for metric, value in result["totals"].items():
            found[metric] = value["value"]
            for name, key in (("before", "previous"), ("change", "change"), ("percent", "percent")):
                if key in value:
                    found[f"{metric}_{name}"] = value[key]
        found["rows"] = result["total_rows"] if result["total_rows"] is not None else len(result["rows"])
        if result.get("currency"):
            found["currency"] = result["currency"]
        out[str(answer["id"])] = found
    return out
