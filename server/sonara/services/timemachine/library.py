"""The historical library (decisions §8.2, spec 56.15; owned by BV): what the library held at a moment.

**From recovery points** (``vault.use``, never demo guests: Vault's rules apply here too, TI19). A narrow list of
explorable points (when, what kind, whether it holds a catalog, whether it was opened: never destinations, sizes or
paths, TI5) and their contents read through Vault's Explorer (``restore_explorer.contents/detail`` with its
``viewer()``: current restrictions, own playlists only, deleted people's data never shown). A point's local index is
built **only when the person asks** (:func:`open_point`, TI22): reading it may download its catalog, which counts
against Vault's budgets and transfer windows (the ``reindex`` Vault job enforces them). Until then contents answer
``not_opened`` (or ``preparing`` while the index is being built). A playlist can be made from a point's tracks: catalog
track ids that still exist become those tracks, the others empty slots with the catalog's names. Nothing here starts
a restore.

**Without points** (:func:`around`): an approximation from when tracks were added (``tracks.added_at``) and moved to
the recycle bin (``deleted_at``), labelled as such: tracks removed for good before 1.12 aren't known, and a file's
``added_at`` is when Sonara found it, not when it was bought.

Everything shown is library ownership (evidence ``owned``), never listening.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, distinct, exists, func, or_, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.timeutil import utc_iso
from sonara.models import (
    Album,
    Track,
    TrackArtist,
    User,
    VaultDestination,
    VaultJob,
    VaultPointCopy,
    VaultRecoveryPoint,
)
from sonara.services.timemachine import items, playlists, registry

__all__ = [
    "KINDS",
    "around",
    "check_access",
    "contents",
    "create_playlist",
    "detail",
    "list_points",
    "open_point",
]

KINDS = ("tracks", "albums", "artists", "playlists")
SOURCES = ("tracks", "album", "artist", "playlist")
SKIPPED_POINT_KINDS = ("media", "configuration")  # no catalog of the library
APPROXIMATE = ("Approximate: based on when files were added to Sonara. Tracks removed for good before 1.12 aren't "
               "known.")  # fmt: skip
NOT_OPENED = ("Open this recovery point to see what your library held then. Sonara reads its catalog first, which "
              "may take a moment.")  # fmt: skip
PREPARING = "This recovery point's catalog is being read. Try again in a moment."
MAX_IDS = 10_000


def check_access(user: User) -> None:
    """Recovery points are Sonara Vault's: ``vault.use``, and never demo guests (as on ``/vault``)."""
    from sonara.services import demo

    if not user.has_permission("vault.use"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["vault.use"]})
    demo.refuse(user, "vault")


# --- points ---------------------------------------------------------------------------------------------------------


def _has_catalog(point: VaultRecoveryPoint) -> bool:
    counts = point.counts or {}
    if "catalog" in counts:
        return int(counts.get("catalog") or 0) > 0
    return bool({"database", "catalog"} & set(point.categories or ()))


def _readable_copy() -> Any:
    from sonara.services.vault.restore_points import READABLE_COPIES

    return exists(
        select(VaultPointCopy.id)
        .join(VaultDestination, VaultDestination.id == VaultPointCopy.destination_id)
        .where(VaultPointCopy.point_id == VaultRecoveryPoint.id, VaultPointCopy.state.in_(READABLE_COPIES),
               VaultDestination.enabled.is_(True))
    )  # fmt: skip


def _points_query() -> Any:
    from sonara.services.vault.restore_points import READABLE_POINTS

    return select(VaultRecoveryPoint, _readable_copy()).where(
        VaultRecoveryPoint.status.in_(READABLE_POINTS), VaultRecoveryPoint.kind.notin_(SKIPPED_POINT_KINDS))  # fmt: skip


def _reindex_jobs(db: Session, point_ids: list[uuid.UUID]) -> dict[uuid.UUID, VaultJob]:
    from sonara.models.vault import JOB_ACTIVE

    if not point_ids:
        return {}
    rows = db.scalars(select(VaultJob).where(VaultJob.kind == "reindex", VaultJob.status.in_(JOB_ACTIVE),
                                             VaultJob.point_id.in_(point_ids)))  # fmt: skip
    return {j.point_id: j for j in rows if j.point_id is not None}


def _index(db: Session, point: VaultRecoveryPoint) -> Path | None:
    from sonara.services.vault import restore_index

    return restore_index.find_index(db, point)


def point_out(db: Session, user: User, point: VaultRecoveryPoint, *, readable: bool,
              job: VaultJob | None) -> dict[str, Any]:  # fmt: skip
    """What Time Machine shows of a point: when, what kind, whether it can be explored and whether it was opened."""
    catalog = _has_catalog(point)
    opened = readable and catalog and _index(db, point) is not None
    return {"id": str(point.id), "created_at": utc_iso(point.created_at), "kind": point.kind,
            "has_catalog": catalog, "explorable": catalog and readable, "opened": opened,
            "preparing": job is not None and not opened,
            "job_id": str(job.id) if job is not None and job.created_by_id == user.id and not opened else None}  # fmt: skip


def list_points(db: Session, user: User, *, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
    """Recovery points of the library, newest first (keyset ``cursor``)."""
    check_access(user)
    query = _points_query()
    if cursor:
        created, point_id = decode_cursor(cursor, 2)
        try:
            after = (datetime.fromisoformat(str(created)), uuid.UUID(str(point_id)))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
        query = query.where(tuple_(VaultRecoveryPoint.created_at, VaultRecoveryPoint.id) < tuple_(*after))
    rows = db.execute(query.order_by(VaultRecoveryPoint.created_at.desc(), VaultRecoveryPoint.id.desc())
                      .limit(limit)).all()  # fmt: skip
    jobs = _reindex_jobs(db, [p.id for p, _ in rows])
    out = [point_out(db, user, p, readable=bool(r), job=jobs.get(p.id)) for p, r in rows]
    next_cursor = (encode_cursor([utc_iso(rows[-1][0].created_at), str(rows[-1][0].id)])
                   if len(rows) == limit else None)  # fmt: skip
    warnings = [] if out or cursor else [registry.warning("no_recovery_points")]
    return {"items": out, "next_cursor": next_cursor, "warnings": warnings}


def _point(db: Session, user: User, point_id: uuid.UUID) -> tuple[VaultRecoveryPoint, bool]:
    check_access(user)
    row = db.execute(_points_query().where(VaultRecoveryPoint.id == point_id)).first()
    if row is None:
        raise NotFound("Recovery point not found.")
    point, readable = row
    return point, bool(readable)


def _not_ready(db: Session, user: User, point: VaultRecoveryPoint, readable: bool) -> dict[str, Any] | None:
    """None when the point's index is built; else the ``not_opened`` / ``preparing`` answer (never starts a job)."""
    if not _has_catalog(point) or not readable:
        reason = "no_catalog" if not _has_catalog(point) else "unreadable"
        raise Conflict("This recovery point can't be explored: " + (
            "it holds no catalog of the library." if reason == "no_catalog"
            else "no destination holding it can be read right now."), details={"reason": reason})  # fmt: skip
    if _index(db, point) is not None:
        return None
    job = _reindex_jobs(db, [point.id]).get(point.id)
    out = point_out(db, user, point, readable=readable, job=job)
    if job is not None:
        return {"state": "preparing", "point": out, "job_id": out["job_id"], "message": PREPARING}
    return {"state": "not_opened", "point": out, "job_id": None, "message": NOT_OPENED}


def open_point(db: Session, user: User, point_id: uuid.UUID) -> dict[str, Any]:
    """The person asked to open a point: its index, or the Vault ``reindex`` job that builds it (Vault's budgets and
    transfer windows apply to it). ``state`` ``ready`` or ``preparing``."""
    from sonara.services import audit
    from sonara.services.vault import restore_index

    point, readable = _point(db, user, point_id)
    _not_ready(db, user, point, readable)  # refuses points without a catalog or a readable copy
    path, job = restore_index.ensure(db, point, actor_id=user.id)
    if path is None:
        audit.record(
            db, "timemachine.library.open", actor=user, target_type="vault_point", target_id=point.id
        )
    out = point_out(db, user, point, readable=readable, job=job)
    if path is not None:
        return {"state": "ready", "point": out, "job_id": None, "message": None}
    return {"state": "preparing", "point": out, "job_id": str(job.id) if job is not None else None,
            "message": PREPARING}  # fmt: skip


# --- reading the index ----------------------------------------------------------------------------------------------


def _placeholders(n: int) -> str:
    return ",".join("?" * n)


def _track_facts(conn: sqlite3.Connection, ids: list[str]) -> dict[str, dict[str, Any]]:
    """Title, artists, album, disc and number of the point's track records ``ids``. The catalog keeps artist and
    album ids (``artist_ids`` in credit order, ``album_id``): their names are the point's artist and album records."""
    facts: dict[str, dict[str, Any]] = {}
    unique = list(dict.fromkeys(i for i in ids if i))
    for start in range(0, len(unique), 500):
        chunk = unique[start : start + 500]
        artist_ids: dict[str, list[str]] = {}
        for row in conn.execute(f"SELECT id, name, album_id, data FROM records WHERE kind = 'tracks' "  # noqa: S608
                                f"AND id IN ({_placeholders(len(chunk))})", chunk):  # fmt: skip
            data = json.loads(row["data"] or "{}")
            names = [a["name"] for a in data.get("artists") or [] if isinstance(a, dict) and a.get("name")]
            names += [a for a in data.get("artists") or [] if isinstance(a, str)]
            album = data.get("album")
            title = (
                album.get("title") if isinstance(album, dict) else album if isinstance(album, str) else None
            )
            facts[row["id"]] = {"title": row["name"] or None, "artists": names, "album": title,
                                "album_id": row["album_id"], "disc": data.get("disc"), "number": data.get("number")}  # fmt: skip
            if not names:
                artist_ids[row["id"]] = [str(a) for a in data.get("artist_ids") or [] if a is not None]
        wanted = list({a for found in artist_ids.values() for a in found})
        albums = list(
            {f["album_id"] for i in chunk if (f := facts.get(i)) and not f["album"] and f["album_id"]}
        )
        names_of = _names(conn, "artists", wanted)
        titles = _names(conn, "albums", albums)
        for track_id, found in artist_ids.items():
            facts[track_id]["artists"] = [names_of[a] for a in found if a in names_of]
        for i in chunk:
            f = facts.get(i)
            if f and not f["album"] and f["album_id"] in titles:
                f["album"] = titles[f["album_id"]]
    return facts


def _names(conn: sqlite3.Connection, kind: str, ids: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        found.update((r[0], r[1]) for r in conn.execute(f"SELECT id, name FROM records WHERE kind = ? "  # noqa: S608
                                                         f"AND id IN ({_placeholders(len(chunk))})", [kind, *chunk]))  # fmt: skip
    return found


def _visible_tracks(conn: sqlite3.Connection, who: Any, ids: list[str]) -> set[str]:
    """The point's track records among ``ids`` the person may see (the Explorer's visibility rule)."""
    from sonara.services.vault import restore_explorer

    found: set[str] = set()
    unique = list(dict.fromkeys(i for i in ids if i))
    for start in range(0, len(unique), 500):
        chunk = unique[start : start + 500]
        params: list[Any] = ["tracks", *chunk]
        cond = restore_explorer._visible(who, "tracks", "r", "main", params)
        found.update(r[0] for r in conn.execute(f"SELECT r.id FROM records r WHERE r.kind = ? "  # noqa: S608
                                                 f"AND r.id IN ({_placeholders(len(chunk))}) AND {cond}", params))  # fmt: skip
    return found


def _point_rows(
    point: VaultRecoveryPoint, entries: list[tuple[str | None, dict[str, Any]]]
) -> list[items.Row]:
    """Item rows for the point's tracks (``(track id, facts)``): the library track when it still exists, else a
    reference with the catalog's names. Evidence ``owned`` (the point says the library held it)."""
    day = point.created_at.date().isoformat()
    rows = []
    for track_id, fact in entries:
        try:
            tid = uuid.UUID(track_id) if track_id else None
        except ValueError:
            tid = None
        artist = ", ".join(fact.get("artists") or []) or None
        key = f"t:{tid}" if tid is not None else None
        rows.append(items.Row(
            key=key or _snapshot_key(fact.get("title"), artist), kind="owned_then" if tid else "reference",
            evidence={"kinds": ["owned"], "point_id": str(point.id), "point_date": day},
            title=fact.get("title"), artist=artist, album=fact.get("album")))  # fmt: skip
    return rows


def _snapshot_key(title: str | None, artist: str | None) -> str:
    from sonara.services.timemachine import keys

    return keys.snapshot_key(title, artist)


def _open_index(db: Session, point: VaultRecoveryPoint) -> Path:
    path = _index(db, point)
    if path is None:
        raise Conflict("Open this recovery point first.", details={"reason": "not_opened"})
    return path


# --- contents -------------------------------------------------------------------------------------------------------


def contents(
    db: Session,
    user: User,
    point_id: uuid.UUID,
    *,
    kind: str | None = None,
    q: str | None = None,
    album_id: str | None = None,
    artist_id: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """A page of the point's ``tracks`` (as Time Machine items: playable when the track is still in the library),
    ``albums``, ``artists`` or own ``playlists`` (catalog records, with ``exists_now``), or only the counts. Answers
    ``not_opened`` / ``preparing`` until the point was opened."""
    from sonara.services.vault import restore_explorer, restore_index

    if kind is not None and kind not in KINDS:
        raise BadRequest("Unknown kind.", details={"kinds": list(KINDS)})
    point, readable = _point(db, user, point_id)
    waiting = _not_ready(db, user, point, readable)
    if waiting is not None:
        return waiting
    answer = restore_explorer.contents(db, user, point.id, kind=kind, q=q, album_id=album_id, artist_id=artist_id,
                                       include_deleted=False, cursor=cursor, limit=limit)  # fmt: skip
    if answer.get("state") != "ready":  # the index went away in between
        return _not_ready(db, user, point, readable) or answer
    out: dict[str, Any] = {"state": "ready", "point": point_out(db, user, point, readable=readable, job=None),
                           "counts": {k: v for k, v in (answer.get("counts") or {}).items() if k in KINDS},
                           "items": [], "hidden": 0, "next_cursor": answer.get("next_cursor"), "warnings": []}  # fmt: skip
    found = answer.get("items") or []
    if kind == "tracks" and found:
        with restore_index.opened(_open_index(db, point)) as conn:
            facts = _track_facts(conn, [i["id"] for i in found])
        rows = _point_rows(point, [(i["id"], facts.get(i["id"], {"title": i.get("name")})) for i in found])
        resolved = items.resolve(db, user, rows)
        out["items"] = [item.out() for item in resolved.items]
        out["hidden"] = resolved.hidden
        out["warnings"] = resolved.warnings
    elif kind in ("albums", "artists", "playlists") and found:
        out["items"] = _with_exists_now(db, user, kind, found)
    return out


def _with_exists_now(db: Session, user: User, kind: str, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from sonara.models import Artist, Playlist

    ids = []
    for item in found:
        try:
            ids.append(uuid.UUID(str(item["id"])))
        except ValueError:
            continue
    model: Any = {"albums": Album, "artists": Artist, "playlists": Playlist}[kind]
    query = select(model.id).where(model.id.in_(ids))
    if kind == "playlists":
        query = query.where(Playlist.owner_id == user.id)
    now = {str(i) for i in db.scalars(query)} if ids else set()
    keep = ("id", "name", "deleted", "artists", "album", "year", "entry_count", "type", "track_count")
    return [{**{k: v for k, v in item.items() if k in keep}, "kind": kind, "exists_now": str(item["id"]) in now}
            for item in found]  # fmt: skip


def detail(db: Session, user: User, point_id: uuid.UUID, kind: str, entity_id: str) -> dict[str, Any]:
    """One album, artist, track or own playlist as the point recorded it. A playlist comes with its entries as Time
    Machine items in their order (duplicates kept; entries the person may not see now are left out and counted). No
    file paths or sizes."""
    from sonara.services.vault import restore_explorer, restore_index

    if kind not in KINDS:
        raise NotFound("Not found in this recovery point.")
    point, readable = _point(db, user, point_id)
    waiting = _not_ready(db, user, point, readable)
    if waiting is not None:
        return waiting
    found = restore_explorer.detail(db, user, point.id, kind, entity_id)
    if found.get("state") != "ready":
        return _not_ready(db, user, point, readable) or found
    data = dict(found.get("data") or {})
    for private in ("audio_sha256", "audio_size", "audio_codec", "library_root_id", "owner_id"):
        data.pop(private, None)
    entries = data.pop("entries", None)
    out: dict[str, Any] = {"state": "ready", "point": point_out(db, user, point, readable=readable, job=None),
                           "kind": kind, "id": found.get("id"), "name": found.get("name"),
                           "deleted": bool(found.get("deleted")), "data": data, "items": [], "hidden": 0,
                           "total": 0, "warnings": []}  # fmt: skip
    if kind == "playlists" and isinstance(entries, list):
        shown = [e for e in entries if isinstance(e, dict) and not e.get("hidden")]
        out["hidden"] = len(entries) - len(shown)
        out["total"] = len(entries)
        with restore_index.opened(_open_index(db, point)) as conn:
            facts = _track_facts(conn, [str(e.get("track_id") or "") for e in shown])
        pairs: list[tuple[str | None, dict[str, Any]]] = []
        for e in shown:
            tid = str(e.get("track_id") or "") or None
            fact = dict(facts.get(tid or "", {}))
            fact.setdefault("title", e.get("title"))
            if not fact.get("title"):
                fact["title"] = e.get("title")
            if not fact.get("artists") and e.get("artist"):
                fact["artists"] = [e["artist"]]
            pairs.append((tid, fact))
        resolved = items.resolve(db, user, _point_rows(point, pairs))
        out["items"] = [item.out() for item in resolved.items]
        out["hidden"] += resolved.hidden
        out["warnings"] = [registry.warning("restricted_hidden")] if out["hidden"] else []
    elif kind == "tracks":
        with restore_index.opened(_open_index(db, point)) as conn:
            facts = _track_facts(conn, [str(found.get("id"))])
        resolved = items.resolve(db, user, _point_rows(point, [(str(found.get("id")), facts.get(str(found.get("id")),
                                                                                                    {}))]))  # fmt: skip
        out["items"] = [item.out() for item in resolved.items]
        out["hidden"] = resolved.hidden
    return out


# --- a playlist from a point ----------------------------------------------------------------------------------------


def _source_tracks(conn: sqlite3.Connection, who: Any, user: User, source: str, ids: list[str],
                   entity_id: str | None) -> tuple[list[tuple[str | None, dict[str, Any]]], int, str | None]:  # fmt: skip
    """``([(track id, facts)], hidden, source name)`` in order for a source of the point."""
    from sonara.services.vault import restore_explorer

    if source == "tracks":
        wanted = ids
        name = None
    elif source in ("album", "artist"):
        if not entity_id:
            raise ValidationFailed({"entity_id": ["the album or artist in the recovery point"]})
        kind = "albums" if source == "album" else "artists"
        params: list[Any] = [kind, entity_id]
        cond = restore_explorer._visible(who, kind, "r", "main", params)
        head = conn.execute(f"SELECT r.name FROM records r WHERE r.kind = ? AND r.id = ? AND {cond}",  # noqa: S608
                            params).fetchone()  # fmt: skip
        if head is None:
            raise NotFound("Not found in this recovery point.")
        name = str(head[0])
        # the album's or artist's tracks the library held then (not ones in its recycle bin at the time)
        if source == "album":
            wanted = [r[0] for r in conn.execute("SELECT id FROM records WHERE kind = 'tracks' AND album_id = ? "
                                                 "AND deleted = 0", (entity_id,))]  # fmt: skip
        else:
            wanted = [r[0] for r in conn.execute("SELECT l.track_id FROM links l JOIN records t ON t.kind = 'tracks' "
                                                 "AND t.id = l.track_id WHERE l.artist_id = ? AND t.deleted = 0",
                                                 (entity_id,))]  # fmt: skip
    else:
        if not entity_id:
            raise ValidationFailed({"entity_id": ["the playlist in the recovery point"]})
        params = ["playlists", entity_id]
        cond = restore_explorer._visible(who, "playlists", "r", "main", params)
        head = conn.execute(f"SELECT r.name, r.data FROM records r WHERE r.kind = ? AND r.id = ? AND {cond}",  # noqa: S608
                            params).fetchone()  # fmt: skip
        if head is None:
            raise NotFound("Not found in this recovery point.")
        name = str(head[0])
        entries = [restore_explorer.entry_dict(e) for e in json.loads(head[1] or "{}").get("entries") or []]
        visible = _visible_tracks(conn, who, [str(e.get("track_id") or "") for e in entries])
        present = _present(conn, [str(e.get("track_id") or "") for e in entries])
        facts = _track_facts(conn, list(visible))
        out: list[tuple[str | None, dict[str, Any]]] = []
        hidden = 0
        for e in entries[:MAX_IDS]:
            tid = str(e.get("track_id") or "") or None
            if tid is not None and tid in present and tid not in visible:
                hidden += 1
                continue
            fact = dict(facts.get(tid or "", {}))
            if not fact.get("title"):
                fact["title"] = e.get("title")
            if not fact.get("artists") and e.get("artist"):
                fact["artists"] = [e["artist"]]
            out.append((tid, fact))
        return out, hidden, name
    visible = _visible_tracks(conn, who, wanted)
    facts = _track_facts(conn, list(visible))
    ordered = [t for t in dict.fromkeys(wanted) if t in visible] if source != "tracks" else [
        t for t in wanted if t in visible]  # fmt: skip
    if source in ("album", "artist"):
        ordered.sort(key=lambda t: (str(facts[t].get("album") or ""), _int(facts[t].get("disc")),
                                    _int(facts[t].get("number")), str(facts[t].get("title") or "").casefold()))  # fmt: skip
    present = _present(conn, wanted)  # ids the point doesn't hold at all are left out, not counted as hidden
    hidden = len([t for t in (dict.fromkeys(wanted) if source != "tracks" else wanted)
                  if t in present and t not in visible])  # fmt: skip
    return [(t, facts.get(t, {})) for t in ordered[:MAX_IDS]], hidden, name


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _present(conn: sqlite3.Connection, ids: list[str]) -> set[str]:
    found: set[str] = set()
    unique = list(dict.fromkeys(i for i in ids if i))
    for start in range(0, len(unique), 500):
        chunk = unique[start : start + 500]
        found.update(r[0] for r in conn.execute(f"SELECT id FROM records WHERE kind = 'tracks' "  # noqa: S608
                                                 f"AND id IN ({_placeholders(len(chunk))})", chunk))  # fmt: skip
    return found


def create_playlist(
    db: Session,
    user: User,
    point_id: uuid.UUID,
    *,
    source: str,
    ids: list[str] | None = None,
    entity_id: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """A new private playlist from what the point held: chosen tracks (``source="tracks"``, in the order given), an
    album or artist's tracks, or one of the person's own playlists as it was (order and duplicates kept). A track that
    still exists is added; one gone since becomes an empty slot with the catalog's names; tracks the person may not
    see are left out (``hidden``). Needs the point opened first (409 ``not_opened``)."""
    from sonara.services import audit
    from sonara.services.vault import restore_explorer, restore_index

    if source not in SOURCES:
        raise ValidationFailed({"source": [f"one of {', '.join(SOURCES)}"]})
    if source == "tracks" and not ids:
        raise ValidationFailed({"ids": ["choose at least one track of the recovery point"]})
    point, readable = _point(db, user, point_id)
    if _not_ready(db, user, point, readable) is not None:
        raise Conflict("Open this recovery point first.", details={"reason": "not_opened"})
    who = restore_explorer.viewer(db, user)
    with restore_index.opened(_open_index(db, point)) as conn:
        restore_explorer._prepare(conn, who)
        pairs, hidden, source_name = _source_tracks(
            conn, who, user, source, list(ids or [])[:MAX_IDS], entity_id
        )
    if not pairs:
        raise ValidationFailed({"source": ["nothing in it that you can see"]})
    rows = [{"track_id": tid, "title": fact.get("title"), "artist": ", ".join(fact.get("artists") or []) or None}
            for tid, fact in pairs]  # fmt: skip
    label = playlists.day_label(point.created_at.date())
    title = (name or "").strip() or (
        f"{source_name[:170]} ({label})" if source_name else f"My library on {label}"
    )
    result = playlists.save_playlist(db, user, title[:200], f"Made in Time Machine from the recovery point of {label}.",
                                     rows)  # fmt: skip
    result["hidden"] += hidden
    audit.record(db, "timemachine.library.playlist", actor=user, target_type="playlist",
                 target_id=result["playlist_id"], details={"point_id": str(point.id), "source": source})  # fmt: skip
    return result


# --- around a date (no recovery point) ------------------------------------------------------------------------------


def _alive(instant: datetime) -> Any:
    return and_(Track.added_at < instant, or_(Track.deleted_at.is_(None), Track.deleted_at >= instant))


def around(
    db: Session, user: User, tz: str, day: date, *, limit: int = 50, cursor: str | None = None
) -> dict[str, Any]:
    """The library as the person's local ``day`` ended, approximated from when tracks were added and trashed (see the
    module docstring): counts, a page of the tracks (newest added first, keyset ``cursor``) as ``owned_then`` items,
    how many were added in the 30 days before, and how many of today's tracks came later. People with ``vault.use``
    also get the nearest recovery point (``nearest_point``) to open instead."""
    from sonara.services import restrictions

    instant = datetime.combine(day + timedelta(days=1), time.min, tzinfo=ZoneInfo(tz)).astimezone(UTC)
    rules = restrictions.of(user)
    allowed = [restrictions.track_clause(rules, Track)] if rules.active else []
    alive = [_alive(instant), *allowed]
    tracks = int(db.scalar(select(func.count(Track.id)).where(*alive)) or 0)
    albums = int(db.scalar(select(func.count(distinct(Track.album_id))).where(*alive)) or 0)
    artists = int(db.scalar(select(func.count(distinct(TrackArtist.artist_id)))
                            .join(Track, Track.id == TrackArtist.track_id)
                            .where(*alive, TrackArtist.role == "primary")) or 0)  # fmt: skip
    recent = int(db.scalar(select(func.count(Track.id)).where(*alive, Track.added_at >= instant - timedelta(days=30)))
                 or 0)  # fmt: skip
    later = int(db.scalar(select(func.count(Track.id)).where(Track.added_at >= instant, Track.deleted_at.is_(None),
                                                             *allowed)) or 0)  # fmt: skip
    query = select(Track.id, Track.added_at).where(*alive)
    if cursor:
        added, track_id = decode_cursor(cursor, 2)
        try:
            after = (datetime.fromisoformat(str(added)), uuid.UUID(str(track_id)))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
        query = query.where(tuple_(Track.added_at, Track.id) < tuple_(*after))
    page = db.execute(query.order_by(Track.added_at.desc(), Track.id.desc()).limit(limit)).all()
    rows = [items.Row(key=f"t:{tid}", kind="owned_then",
                      evidence={"kinds": ["owned"], "added_at": utc_iso(added), "approximate": True})
            for tid, added in page]  # fmt: skip
    resolved = items.resolve(db, user, rows)
    warnings = list(resolved.warnings)
    if rules.active and not warnings:
        warnings.append(registry.warning("restricted_hidden"))
    nearest = None
    if user.has_permission("vault.use") and not _demo_guest(user):
        nearest = _nearest_point(db, user, instant)
        if nearest is None:
            warnings.append(registry.warning("no_recovery_points"))
    return {"date": day.isoformat(), "instant": utc_iso(instant), "approximate": True, "label": APPROXIMATE,
            "counts": {"tracks": tracks, "albums": albums, "artists": artists, "added_in_previous_30_days": recent,
                       "added_since": later},
            "items": [item.out() for item in resolved.items],
            "next_cursor": encode_cursor([utc_iso(page[-1][1]), str(page[-1][0])]) if len(page) == limit else None,
            "nearest_point": nearest, "warnings": warnings}  # fmt: skip


def _demo_guest(user: User) -> bool:
    from sonara.services import demo

    return demo.is_guest(user)


def _nearest_point(db: Session, user: User, instant: datetime) -> dict[str, Any] | None:
    """The explorable point nearest to ``instant`` (a library point with a catalog and a readable copy)."""
    candidates = []
    for direction in ("before", "after"):
        query = _points_query()
        if direction == "before":
            query = query.where(VaultRecoveryPoint.created_at <= instant).order_by(
                VaultRecoveryPoint.created_at.desc()
            )
        else:
            query = query.where(VaultRecoveryPoint.created_at > instant).order_by(
                VaultRecoveryPoint.created_at
            )
        for point, readable in db.execute(query.limit(20)).all():
            if readable and _has_catalog(point):
                candidates.append(point)
                break
    if not candidates:
        return None
    best = min(candidates, key=lambda p: abs((p.created_at - instant).total_seconds()))
    job = _reindex_jobs(db, [best.id]).get(best.id)
    return point_out(db, user, best, readable=True, job=job)
