"""What memories and life chapters refer to (``timemachine_refs``, decisions §4, §10): a track, album, artist,
playlist, reconstructed listening session, listening era, life chapter, date range or recording (by recording key).

Writing (:func:`replace`) validates each reference against what the person may see now (library restrictions, their
own playlists, sessions, eras and chapters) and keeps a snapshot of its name in ``ref_data`` (title, artist, album,
a session's day, start, end and gap, an era's or chapter's days). Reading (:func:`load`) shows each reference as it is
now, in order: library tracks and recordings go through ``items.resolve`` (playable or a reference with its reason);
a target that is gone reads from its snapshot and says so (``status: "gone"``); something the person's restrictions
hide now is shown without its name (``status: "hidden"``). References have no foreign keys: the owner's service
deletes them with their owner (:func:`delete_for`).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    ExternalRecording,
    ListeningEvent,
    Playlist,
    TimeMachineChapter,
    TimeMachineEra,
    TimeMachineMonth,
    TimeMachineRef,
    Track,
    User,
)
from sonara.services import restrictions
from sonara.services.timemachine import approx, items, keys, registry

MAX_REFS = 50
MAX_RANGE_DAYS = 100 * 366
GAP_MIN, GAP_MAX = 5, 240
_TEXT = 500

STATUS_LABELS = {
    "track": "No longer in your library",
    "album": "No longer in your library",
    "artist": "No longer in your library",
    "recording": "No longer in your library",
    "playlist": "Deleted, or no longer shared with you",
    "session": "No longer in your history",
    "era": "This listening era was deleted",
    "chapter": "This life chapter was deleted",
}
HIDDEN_LABEL = "Something you can't access now"

MAX_TAGS = 20
TAG_LENGTH = 40

__all__ = ["HIDDEN_LABEL", "MAX_REFS", "MAX_TAGS", "STATUS_LABELS", "clean_tag", "clean_tags", "counts", "delete_for",
           "load", "replace", "share_out"]  # fmt: skip


def clean_tag(value: str) -> str:
    """A tag as stored: lower case, single spaces, at most 40 characters."""
    return " ".join(str(value).split()).lower()[:TAG_LENGTH]


def clean_tags(values: Sequence[str] | None) -> list[str]:
    """Tags as stored (:func:`clean_tag`), empty ones and repeats dropped, in order; ValidationFailed past 20."""
    found = [t for t in dict.fromkeys(clean_tag(v) for v in values or []) if t]
    if len(found) > MAX_TAGS:
        raise ValidationFailed({"tags": [f"at most {MAX_TAGS} tags"]})
    return found


def _cut(value: Any) -> str | None:
    return str(value)[:_TEXT] if value else None


def _bad(index: int, message: str) -> ValidationFailed:
    return ValidationFailed({f"refs.{index}": [message]})


def _uuid(index: int, value: Any) -> uuid.UUID:
    if value is None:
        raise _bad(index, "needs an id")
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise _bad(index, "not an id") from None


def _artist_names(track: Track) -> str:
    return ", ".join(a.name for a in track.display_artists)


def _visible_track(db: Session, user: User, track_id: uuid.UUID) -> Track | None:
    rules = restrictions.of(user)
    stmt = select(Track).where(Track.id == track_id, Track.deleted_at.is_(None))
    if rules.active:
        stmt = stmt.where(restrictions.track_clause(rules, Track))
    return db.scalar(stmt)


def _track_data(track: Track) -> dict[str, Any]:
    return {"title": _cut(track.title), "artist": _cut(_artist_names(track)),
            "album": _cut(track.album.title if track.album is not None else None)}  # fmt: skip


def _recording(db: Session, user: User, index: int, item: dict[str, Any]) -> tuple[Any, ...]:
    key = str(item.get("key") or "")
    try:
        kind, _ = keys.parse(key)
    except ValueError:
        raise _bad(index, "not a recording key (t:, x: or s:)") from None
    if kind == "t":
        track_id = keys.track_id(key)
        assert track_id is not None
        track = _visible_track(db, user, track_id)
        if track is None:
            raise _bad(index, "recording not found")
        return "track", track_id, key, _track_data(track)
    if kind == "x":
        ext_id = keys.external_id(key)
        ext = db.get(ExternalRecording, ext_id) if ext_id is not None else None
        if ext is None:
            raise _bad(index, "recording not found")
        return "recording", None, key, {"title": _cut(ext.title), "artist": _cut(", ".join(ext.artists or [])),
                                        "album": _cut(ext.album)}  # fmt: skip
    # s: a play known only by its title and artist: the rollups name it, else the caller does (checked by its key)
    row = db.execute(select(TimeMachineMonth.title, TimeMachineMonth.artist, TimeMachineMonth.album)
                     .where(TimeMachineMonth.user_id == user.id, TimeMachineMonth.recording_key == key)
                     .limit(1)).first()  # fmt: skip
    if row is not None:
        return "recording", None, key, {"title": _cut(row[0]), "artist": _cut(row[1]), "album": _cut(row[2])}
    title, artist = item.get("title"), item.get("artist")
    if not title or keys.snapshot_key(str(title), str(artist or "")) != key:
        raise _bad(index, "give the recording's title and artist as they were played")
    return (
        "recording",
        None,
        key,
        {"title": _cut(title), "artist": _cut(artist), "album": _cut(item.get("album"))},
    )


def _session(db: Session, user: User, index: int, item: dict[str, Any]) -> tuple[Any, ...]:
    from sonara.services.timemachine import history, preferences, sessions

    event_id = _uuid(index, item.get("id"))
    event = db.execute(select(ListeningEvent.time_precision)
                       .where(ListeningEvent.id == event_id, ListeningEvent.user_id == user.id)).first()  # fmt: skip
    if event is None or event[0] == "day":
        raise _bad(index, "session not found")
    gap = item.get("gap_min")
    if gap is None:
        gap = preferences.get(db, user).session_gap_min
    if not isinstance(gap, int) or not GAP_MIN <= gap <= GAP_MAX:
        raise _bad(index, f"gap_min is {GAP_MIN} to {GAP_MAX} minutes")
    try:
        found = sessions.get(db, history.scope(db, user), event_id, gap_min=gap)
    except NotFound:
        raise _bad(index, "session not found") from None
    data = jsonable_encoder({k: found.get(k) for k in ("day", "start", "end", "approximate", "plays", "listened_ms",
                                                       "unknown_durations")})  # fmt: skip
    # the sources by name, as they read then ("Played in Sonara", an imported source's name)
    data["sources"] = [str(s.get("name") or s.get("key")) if isinstance(s, dict) else str(s)
                       for s in found.get("sources") or []]  # fmt: skip
    data["gap_min"] = gap
    return "session", event_id, None, data


def _one(db: Session, user: User, owner_kind: str, owner_id: uuid.UUID, index: int,
         item: dict[str, Any]) -> tuple[Any, ...]:  # fmt: skip
    """``(ref_kind, ref_id, ref_key, ref_data)`` of one validated reference."""
    kind = item.get("kind")
    if kind not in registry.REF_KINDS:
        raise _bad(index, f"kind is one of {', '.join(registry.REF_KINDS)}")
    if kind == "range":
        try:
            first, last = approx.parse(str(item.get("start") or "")), approx.parse(str(item.get("end") or ""))
        except ValueError as exc:
            raise _bad(index, f"start and end: {exc}") from None
        if last.last < first.first:
            raise _bad(index, "end is before start")
        if (last.last - first.first).days > MAX_RANGE_DAYS:
            raise _bad(index, "a range covers at most 100 years")
        return "range", None, None, {"start": first.first.isoformat(), "end": last.last.isoformat()}
    if kind == "recording":
        return _recording(db, user, index, item)
    if kind == "session":
        return _session(db, user, index, item)
    target = _uuid(index, item.get("id"))
    if kind == "track":
        track = _visible_track(db, user, target)
        if track is None:
            raise _bad(index, "track not found")
        return "track", target, f"t:{target}", _track_data(track)
    if kind == "album":
        with restrictions.scoped(db, user):
            album = db.scalar(select(Album).where(Album.id == target))
            if album is None:
                raise _bad(index, "album not found")
            return (
                "album",
                target,
                None,
                {"title": _cut(album.title), "artist": _cut(album.album_artist.name)},
            )
    if kind == "artist":
        with restrictions.scoped(db, user):
            artist = db.scalar(select(Artist).where(Artist.id == target))
            if artist is None:
                raise _bad(index, "artist not found")
            return "artist", target, None, {"title": _cut(artist.name)}
    if kind == "playlist":
        from sonara.services.playlists import visible_clause

        name = db.scalar(select(Playlist.name).where(Playlist.id == target, visible_clause(user)))
        if name is None:
            raise _bad(index, "playlist not found")
        return "playlist", target, None, {"title": _cut(name)}
    if kind == "era":
        from sonara.services.timemachine import eras

        try:
            era = eras.get_era(db, user, target)
        except NotFound:
            raise _bad(index, "listening era not found") from None
        return "era", target, None, {"title": _cut(era.title), "start_day": era.start_day.isoformat(),
                                     "end_day": era.end_day.isoformat()}  # fmt: skip
    # chapter
    from sonara.services.timemachine import chapters

    if owner_kind == "chapter" and target == owner_id:
        raise _bad(index, "a life chapter can't refer to itself")
    try:
        chapter = chapters.get_chapter(db, user, target)
    except NotFound:
        raise _bad(index, "life chapter not found") from None
    return "chapter", target, None, {"title": _cut(chapter.title), "start_day": chapter.start_day.isoformat(),
                                     "end_day": chapter.end_day.isoformat() if chapter.end_day else None}  # fmt: skip


def replace(db: Session, user: User, owner_kind: str, owner_id: uuid.UUID, wanted: Sequence[dict[str, Any]]
            ) -> int:  # fmt: skip
    """Replace the references of a memory or chapter with ``wanted`` (in order; at most :data:`MAX_REFS`; the same
    target twice is kept once). Raises ValidationFailed (field ``refs.<n>``) for a reference the person can't make.
    Returns how many were stored."""
    if len(wanted) > MAX_REFS:
        raise ValidationFailed({"refs": [f"at most {MAX_REFS} references"]})
    rows: list[TimeMachineRef] = []
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(wanted):
        kind, ref_id, ref_key, data = _one(db, user, owner_kind, owner_id, index, dict(item))
        ident = (kind, str(ref_id or ref_key or f"{data.get('start')}..{data.get('end')}"))
        if ident in seen:
            continue
        seen.add(ident)
        rows.append(TimeMachineRef(user_id=user.id, owner_kind=owner_kind, owner_id=owner_id, position=len(rows),
                                   ref_kind=kind, ref_id=ref_id, ref_key=ref_key, ref_data=data))  # fmt: skip
    delete_for(db, owner_kind, [owner_id])
    db.add_all(rows)
    db.flush()
    return len(rows)


def delete_for(db: Session, owner_kind: str, owner_ids: Iterable[uuid.UUID]) -> int:
    """Delete the references of these owners."""
    ids = list(owner_ids)
    if not ids:
        return 0
    result = db.execute(delete(TimeMachineRef).where(TimeMachineRef.owner_kind == owner_kind,
                                                     in_values(TimeMachineRef.owner_id, ids)))  # fmt: skip
    return int(getattr(result, "rowcount", 0) or 0)


def counts(db: Session, owner_kind: str, owner_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
    ids = list(owner_ids)
    if not ids:
        return {}
    return {owner: int(n) for owner, n in db.execute(
        select(TimeMachineRef.owner_id, func.count()).where(TimeMachineRef.owner_kind == owner_kind,
                                                            in_values(TimeMachineRef.owner_id, ids))
        .group_by(TimeMachineRef.owner_id))}  # fmt: skip


# --- reading --------------------------------------------------------------------------------------------------------


def _visible_ids(
    db: Session, user: User, model: Any, ids: set[uuid.UUID]
) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """``(existing, visible)`` ids of albums or artists (restrictions narrow only the second)."""
    if not ids:
        return set(), set()
    table = model.__table__
    existing = set(db.scalars(select(table.c.id).where(in_values(table.c.id, list(ids)))))
    with restrictions.scoped(db, user):
        visible = (
            set(db.scalars(select(model.id).where(in_values(model.id, list(existing)))))
            if existing
            else set()
        )
    return existing, visible


def _names(
    db: Session, user: User, refs: list[TimeMachineRef]
) -> dict[tuple[str, uuid.UUID], dict[str, Any]]:
    """Current names of the album, artist, playlist, session, era and chapter targets, by (kind, id); targets the
    person's restrictions hide map to ``{"hidden": True}``; missing ones are absent."""
    wanted: dict[str, set[uuid.UUID]] = defaultdict(set)
    for ref in refs:
        if ref.ref_id is not None and ref.ref_kind in (
            "album",
            "artist",
            "playlist",
            "session",
            "era",
            "chapter",
        ):
            wanted[ref.ref_kind].add(ref.ref_id)
    found: dict[tuple[str, uuid.UUID], dict[str, Any]] = {}
    existing, visible = _visible_ids(db, user, Album, wanted["album"])
    for album_id in existing - visible:
        found[("album", album_id)] = {"hidden": True}
    if visible:
        for album in db.scalars(select(Album).where(in_values(Album.id, list(visible)))):
            found[("album", album.id)] = {"title": album.title, "artist": album.album_artist.name}
    existing, visible = _visible_ids(db, user, Artist, wanted["artist"])
    for artist_id in existing - visible:
        found[("artist", artist_id)] = {"hidden": True}
    for artist_id, name in (db.execute(select(Artist.id, Artist.name).where(in_values(Artist.id, list(visible))))
                            if visible else []):  # fmt: skip
        found[("artist", artist_id)] = {"title": name}
    if wanted["playlist"]:
        from sonara.services.playlists import visible_clause

        for pid, name in db.execute(select(Playlist.id, Playlist.name).where(
                in_values(Playlist.id, list(wanted["playlist"])), visible_clause(user))):  # fmt: skip
            found[("playlist", pid)] = {"title": name}
    if wanted["session"]:
        for event_id in db.scalars(select(ListeningEvent.id).where(
                in_values(ListeningEvent.id, list(wanted["session"])), ListeningEvent.user_id == user.id)):  # fmt: skip
            found[("session", event_id)] = {}
    if wanted["era"]:
        for era in db.scalars(select(TimeMachineEra).where(in_values(TimeMachineEra.id, list(wanted["era"])),
                                                           TimeMachineEra.user_id == user.id)):  # fmt: skip
            found[("era", era.id)] = {"title": era.title, "start_day": era.start_day.isoformat(),
                                      "end_day": era.end_day.isoformat()}  # fmt: skip
    if wanted["chapter"]:
        for chapter in db.scalars(select(TimeMachineChapter).where(
                in_values(TimeMachineChapter.id, list(wanted["chapter"])), TimeMachineChapter.user_id == user.id)):  # fmt: skip
            found[("chapter", chapter.id)] = {
                "title": chapter.title, "start_day": chapter.start_day.isoformat(),
                "end_day": chapter.end_day.isoformat() if chapter.end_day else None}  # fmt: skip
    return found


def _session_label(data: dict[str, Any]) -> str:
    day = data.get("day")
    try:
        return f"Listening session on {approx.label(date.fromisoformat(str(day)), None, 'day')}"
    except ValueError:
        return "Listening session"


def _out(ref: TimeMachineRef, current: dict[str, Any] | None, item: items.Item | None, hidden: bool
         ) -> dict[str, Any]:  # fmt: skip
    data = dict(ref.ref_data or {})
    out: dict[str, Any] = {"id": str(ref.id), "position": ref.position, "kind": ref.ref_kind,
                           "target_id": str(ref.ref_id) if ref.ref_id else None, "key": ref.ref_key,
                           "status": "available", "status_label": None, "label": None, "subtitle": None,
                           "from_snapshot": False, "item": None, "data": {}}  # fmt: skip
    if hidden:
        out.update(status="hidden", status_label=HIDDEN_LABEL, target_id=None, key=None)
        return out
    kind = ref.ref_kind
    if kind == "range":
        out["label"] = approx.label(
            date.fromisoformat(data["start"]), date.fromisoformat(data["end"]), "range"
        )
        out["data"] = {"start": data["start"], "end": data["end"]}
        return out
    if kind in ("track", "recording"):
        assert item is not None
        out["item"] = item.out()
        if item.reference is not None:
            gone = item.reference["reason"] == "deleted" and item.track is None
            out.update(status="gone" if gone else "unavailable",
                       status_label=STATUS_LABELS[kind] if gone else item.reference["reason_label"],
                       label=item.reference.get("title") or data.get("title"),
                       subtitle=item.reference.get("artist") or data.get("artist"), from_snapshot=gone)  # fmt: skip
        elif item.track is not None:
            out.update(
                label=item.track.title,
                subtitle=", ".join(a.name for a in item.track.artists) or data.get("artist"),
            )
        return out
    if current is None:
        out.update(status="gone", status_label=STATUS_LABELS[kind], from_snapshot=True)
        current = {}
    if kind == "session":
        out["label"] = _session_label(data)
        out["data"] = {k: data.get(k) for k in ("day", "start", "end", "approximate", "plays", "listened_ms",
                                                "unknown_durations", "sources", "gap_min")}  # fmt: skip
        out["data"]["reconstructed"] = True
        return out
    out["label"] = current.get("title") or data.get("title")
    if kind == "album":
        out["subtitle"] = current.get("artist") or data.get("artist")
    if kind in ("era", "chapter"):
        out["data"] = {"start_day": current.get("start_day", data.get("start_day")),
                       "end_day": current.get("end_day", data.get("end_day")),
                       "period": f"{kind}:{ref.ref_id}" if out["status"] == "available" else None}  # fmt: skip
    return out


def load(db: Session, user: User, owner_kind: str, owner_ids: Iterable[uuid.UUID]
         ) -> dict[uuid.UUID, list[dict[str, Any]]]:  # fmt: skip
    """The references of these owners as they read now, in order (see the module docstring). Every owner id is in
    the answer (an empty list when it has none)."""
    ids = list(dict.fromkeys(owner_ids))
    answer: dict[uuid.UUID, list[dict[str, Any]]] = {owner: [] for owner in ids}
    if not ids:
        return answer
    rows = list(db.scalars(select(TimeMachineRef).where(TimeMachineRef.owner_kind == owner_kind,
                                                        in_values(TimeMachineRef.owner_id, ids))
                           .order_by(TimeMachineRef.owner_id, TimeMachineRef.position)))  # fmt: skip
    record_keys = list(
        dict.fromkeys(r.ref_key for r in rows if r.ref_kind in ("track", "recording") and r.ref_key)
    )
    resolved: dict[str, items.Item] = {}
    if record_keys:
        snap = {r.ref_key: r.ref_data or {} for r in rows if r.ref_key}
        wanted = [items.Row(key, kind="memory", evidence={"kinds": []}, title=snap[key].get("title"),
                            artist=snap[key].get("artist"), album=snap[key].get("album"))
                  for key in record_keys]  # fmt: skip
        resolved = {item.key: item for item in items.resolve(db, user, wanted).items}
    names = _names(db, user, rows)
    for ref in rows:
        if ref.ref_kind in ("track", "recording"):
            item = resolved.get(ref.ref_key or "")
            answer[ref.owner_id].append(_out(ref, None, item, item is None))
            continue
        current = names.get((ref.ref_kind, ref.ref_id)) if ref.ref_id is not None else None
        hidden = bool(current and current.get("hidden"))
        answer[ref.owner_id].append(_out(ref, current, None, hidden))
    return answer


# --- sharing --------------------------------------------------------------------------------------------------------


def share_out(ref: dict[str, Any], redactions: dict[str, bool]) -> dict[str, Any] | None:
    """A reference as a share snapshot carries it (``ref`` from :func:`load`), redacted; None for references the
    owner's restrictions hide. Library tracks keep ``track_id`` (recipients see them through their own restrictions),
    albums ``album_id``, artists ``artist_id``."""
    from sonara.services.timemachine.shares import CHAPTER_LABEL, redact_day

    if ref["status"] == "hidden":
        return None
    kind = ref["kind"]
    out: dict[str, Any] = {"kind": kind, "label": ref["label"], "subtitle": ref["subtitle"],
                           "available": ref["status"] == "available"}  # fmt: skip
    data = ref.get("data") or {}
    if kind in ("track", "recording"):
        item = ref.get("item") or {}
        track = item.get("track") or {}
        if kind == "track" and ref.get("target_id"):
            out["track_id"] = ref["target_id"]
        out["title"], out["artist"] = ref["label"], ref["subtitle"]
        album = track.get("album") if isinstance(track.get("album"), dict) else None
        out["album"] = (album or {}).get("title") or (item.get("reference") or {}).get("album")
        if not redactions.get("durations") and track.get("duration_ms") is not None:
            out["duration_ms"] = track.get("duration_ms")
        del out["label"], out["subtitle"]
    elif kind == "album":
        out["album_id"] = ref["target_id"]
    elif kind == "artist":
        out["artist_id"] = ref["target_id"]
    elif kind == "range":
        out["start"], out["end"] = (
            redact_day(data.get("start"), redactions),
            redact_day(data.get("end"), redactions),
        )
    elif kind in ("era", "chapter"):
        out["start_day"] = redact_day(data.get("start_day"), redactions)
        out["end_day"] = redact_day(data.get("end_day"), redactions)
        if kind == "chapter" and redactions.get("chapter_names"):
            out["label"] = CHAPTER_LABEL
    elif kind == "session":
        out["day"] = redact_day(data.get("day"), redactions)
        if not redactions.get("exact_timestamps"):
            out["start"], out["end"] = data.get("start"), data.get("end")
            out["label"] = ref["label"]
        else:
            out["label"] = "Listening session"
        out["plays"], out["approximate"], out["reconstructed"] = (
            data.get("plays"),
            data.get("approximate"),
            True,
        )
        if not redactions.get("durations"):
            out["listened_ms"] = data.get("listened_ms")
        if not redactions.get("source_names"):
            out["sources"] = data.get("sources")
    return out
