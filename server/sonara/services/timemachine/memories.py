"""Memories (decisions §10, spec 56.20). **Owned by BP (personal).**

A memory is something the person writes down: an optional title and note, an image, tags, an approximate or exact
date (a day, a month, a year or a range of days) and references to what it is about (recordings, albums, artists,
playlists, reconstructed sessions, listening eras, life chapters, date ranges). ``remind_on`` asks for a reminder on
that day (sent by the daily job of the automation area). Only people write memories: summaries Time Machine
generates are never stored here, and nothing is inferred from listening (no places, people or feelings).

Private: another person's id answers 404. A memory can be shared as a frozen, redacted snapshot (share subject
``memory``). The overview shows how many there are, the next reminder and memories dated today in earlier years; the
timeline shows dated memories as ``memory`` markers. Changes publish the realtime ``timemachine.memory.updated``
``{memory_id, action}``.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Date, and_, cast, exists, extract, func, or_, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.timeutil import utc_iso
from sonara.models import TimeMachineChapter, TimeMachineImage, TimeMachineMemory, TimeMachineRef, User
from sonara.services.timemachine import approx, events, images, overview, preferences, refs, shares, stats
from sonara.services.timemachine.history import HistoryScope

MAX_MEMORIES = 10_000
UNTITLED = "A memory"

__all__ = ["MAX_MEMORIES", "create", "date_out", "delete", "get_memory", "list_memories", "out", "update"]


def get_memory(db: Session, user: User, memory_id: uuid.UUID) -> TimeMachineMemory:
    """The person's own memory (NotFound for anyone else's or a missing one)."""
    row = db.get(TimeMachineMemory, memory_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Memory not found.")
    return row


def _local_today(db: Session, user: User) -> date:
    from sonara.core.timeutil import utcnow

    return utcnow().astimezone(preferences.zone(db, user)).date()


def _sort_day() -> Any:
    return func.coalesce(TimeMachineMemory.date_start, cast(TimeMachineMemory.created_at, Date))


def list_memories(
    db: Session,
    user: User,
    *,
    tag: str | None = None,
    first: date | None = None,
    last: date | None = None,
    ref_kind: str | None = None,
    ref_id: uuid.UUID | None = None,
    ref_key: str | None = None,
    q: str | None = None,
    reminders: bool = False,
    order: str = "date",
    limit: int = 50,
    cursor: str | None = None,
) -> tuple[list[TimeMachineMemory], str | None]:
    """The person's memories, by date (``order="date"``: the memory's date, else the day it was written; newest
    first) or by when they were written (``created``). Filters: ``tag``; ``first``/``last`` (dated memories
    overlapping those days); a reference (``ref_kind`` with ``ref_id`` or ``ref_key``); ``q`` (in the title or note);
    ``reminders`` (a reminder today or later). Returns ``(rows, next_cursor)``."""
    sort_day = _sort_day()
    stmt = select(TimeMachineMemory, sort_day).where(TimeMachineMemory.user_id == user.id)
    if tag:
        stmt = stmt.where(TimeMachineMemory.tags.contains([refs.clean_tag(tag)]))
    if first is not None:
        stmt = stmt.where(func.coalesce(TimeMachineMemory.date_end, TimeMachineMemory.date_start) >= first)
    if last is not None:
        stmt = stmt.where(TimeMachineMemory.date_start <= last)
    if ref_kind is not None or ref_id is not None or ref_key is not None:
        conditions = [TimeMachineRef.owner_kind == "memory", TimeMachineRef.owner_id == TimeMachineMemory.id]
        if ref_kind is not None:
            conditions.append(TimeMachineRef.ref_kind == ref_kind)
        if ref_id is not None:
            conditions.append(TimeMachineRef.ref_id == ref_id)
        if ref_key is not None:
            conditions.append(TimeMachineRef.ref_key == ref_key)
        stmt = stmt.where(exists().where(*conditions))
    if q:
        pattern = "%" + q.strip().replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
        stmt = stmt.where(or_(TimeMachineMemory.title.ilike(pattern), TimeMachineMemory.note.ilike(pattern)))
    if reminders:
        stmt = stmt.where(TimeMachineMemory.remind_on >= _local_today(db, user))
    if order == "created":
        if cursor:
            created, row_id = decode_cursor(cursor, 2)
            try:
                after = (datetime.fromisoformat(str(created)), uuid.UUID(str(row_id)))
            except ValueError as exc:
                raise BadRequest("Invalid cursor.") from exc
            stmt = stmt.where(tuple_(TimeMachineMemory.created_at, TimeMachineMemory.id) < tuple_(*after))
        stmt = stmt.order_by(TimeMachineMemory.created_at.desc(), TimeMachineMemory.id.desc())
    elif order == "date":
        if cursor:
            day, created, row_id = decode_cursor(cursor, 3)
            try:
                after3 = (
                    date.fromisoformat(str(day)),
                    datetime.fromisoformat(str(created)),
                    uuid.UUID(str(row_id)),
                )
            except ValueError as exc:
                raise BadRequest("Invalid cursor.") from exc
            stmt = stmt.where(
                tuple_(sort_day, TimeMachineMemory.created_at, TimeMachineMemory.id) < tuple_(*after3)
            )
        stmt = stmt.order_by(
            sort_day.desc(), TimeMachineMemory.created_at.desc(), TimeMachineMemory.id.desc()
        )
    else:
        raise BadRequest("order is date or created.")
    found = db.execute(stmt.limit(limit)).all()
    rows = [r[0] for r in found]
    next_cursor = None
    if len(found) == limit and found:
        last_row, last_day = found[-1]
        values = [utc_iso(last_row.created_at), str(last_row.id)]
        next_cursor = encode_cursor(values if order == "created" else [last_day.isoformat(), *values])
    return rows, next_cursor


def _date(values: dict[str, Any]) -> dict[str, Any]:
    """``date_start``, ``date_end``, ``date_precision`` from ``date`` (one approximate date), or ``date_from`` and
    ``date_to`` (a range of days; each end may be a month or a year, read as its first or last day)."""
    if values.get("date"):
        try:
            one = approx.parse(str(values["date"]))
        except ValueError as exc:
            raise ValidationFailed({"date": [str(exc)]}) from None
        return {"date_start": one.first, "date_end": one.last, "date_precision": one.precision}
    if values.get("date_from") or values.get("date_to"):
        try:
            start = approx.parse(str(values.get("date_from") or ""))
            end = approx.parse(str(values.get("date_to") or values.get("date_from") or ""))
        except ValueError as exc:
            raise ValidationFailed({"date_from": [str(exc)]}) from None
        if end.last < start.first:
            raise ValidationFailed({"date_to": ["the end is before the start"]})
        return {"date_start": start.first, "date_end": end.last, "date_precision": "range"}
    return {"date_start": None, "date_end": None, "date_precision": None}


def _remind_on(db: Session, user: User, value: Any) -> date | None:
    if value is None:
        return None
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError:
        raise ValidationFailed({"remind_on": ["a day (YYYY-MM-DD)"]}) from None
    if day < _local_today(db, user):
        raise ValidationFailed({"remind_on": ["a reminder is for today or a later day"]})
    return day


def _image(db: Session, user: User, value: Any) -> uuid.UUID | None:
    if value is None:
        return None
    return images.get(db, user, uuid.UUID(str(value))).id


def _check_not_empty(row: TimeMachineMemory, has_refs: bool) -> None:
    if not (row.title or row.note or row.image_id or has_refs):
        raise ValidationFailed(
            {"title": ["a memory needs a title, a note, an image or something it refers to"]}
        )


def create(db: Session, user: User, values: dict[str, Any]) -> TimeMachineMemory:
    """A new memory from validated input (``title``, ``note``, ``image_id``, ``date`` or ``date_from``/``date_to``,
    ``tags``, ``remind_on``, ``refs``; at least one of title, note, image or references)."""
    count = db.scalar(select(func.count()).select_from(TimeMachineMemory)
                      .where(TimeMachineMemory.user_id == user.id)) or 0  # fmt: skip
    if count >= MAX_MEMORIES:
        raise ValidationFailed({"title": [f"at most {MAX_MEMORIES} memories"]})
    row = TimeMachineMemory(id=uuid.uuid4(), user_id=user.id, title=values.get("title") or None,
                            note=values.get("note") or None, image_id=_image(db, user, values.get("image_id")),
                            tags=refs.clean_tags(values.get("tags")),
                            remind_on=_remind_on(db, user, values.get("remind_on")), **_date(values))  # fmt: skip
    _check_not_empty(row, bool(values.get("refs")))
    db.add(row)
    db.flush()
    if values.get("refs"):
        refs.replace(db, user, "memory", row.id, values["refs"])
    events.publish(db, user.id, "timemachine.memory.updated", {"memory_id": row.id, "action": "created"})
    return row


def update(db: Session, user: User, row: TimeMachineMemory, changes: dict[str, Any]) -> TimeMachineMemory:
    """Change the fields given (``date: null`` without ``date_from`` removes the date, ``image_id: null`` the image,
    ``remind_on: null`` the reminder; ``refs`` replaces every reference)."""
    for name in ("title", "note"):
        if name in changes:
            setattr(row, name, changes[name] or None)
    if any(k in changes for k in ("date", "date_from", "date_to")):
        for name, value in _date(changes).items():
            setattr(row, name, value)
    if "tags" in changes:
        row.tags = refs.clean_tags(changes["tags"])
    if "remind_on" in changes:
        given = changes["remind_on"]
        if (given.isoformat() if isinstance(given, date) else given) != (
            row.remind_on.isoformat() if row.remind_on else None
        ):  # an unchanged past reminder may stay
            row.remind_on = _remind_on(db, user, given)
    released: list[uuid.UUID | None] = []
    if "image_id" in changes:
        new = _image(db, user, changes["image_id"])
        if new != row.image_id:
            released.append(row.image_id)
            row.image_id = new
    if "refs" in changes:
        refs.replace(db, user, "memory", row.id, changes["refs"] or [])
        row.updated_at = func.now()
    has_refs = bool(refs.counts(db, "memory", [row.id]).get(row.id)) if "refs" not in changes else bool(
        changes["refs"])  # fmt: skip
    _check_not_empty(row, has_refs)
    db.flush()
    images.release(db, released)
    events.publish(db, user.id, "timemachine.memory.updated", {"memory_id": row.id, "action": "updated"})
    return row


def delete(db: Session, user: User, row: TimeMachineMemory) -> None:
    """Delete a memory, its references, its image when nothing else uses it, and end its shares."""
    image_id = row.image_id
    refs.delete_for(db, "memory", [row.id])
    shares.revoke_subject(db, user.id, "memory", row.id)
    db.delete(row)
    db.flush()
    images.release(db, [image_id])
    events.publish(db, user.id, "timemachine.memory.updated", {"memory_id": row.id, "action": "deleted"})


def date_out(row: TimeMachineMemory) -> dict[str, Any] | None:
    """``{start, end, precision, text, label}`` of a dated memory (None when undated)."""
    if row.date_start is None:
        return None
    precision = row.date_precision or "day"
    end = row.date_end or row.date_start
    text = (f"{row.date_start.isoformat()}..{end.isoformat()}" if precision == "range"
            else approx.text(row.date_start, precision))  # fmt: skip
    return {"start": row.date_start, "end": end, "precision": precision, "text": text,
            "label": approx.label(row.date_start, end, precision)}  # fmt: skip


def out(
    db: Session, user: User, rows: list[TimeMachineMemory], *, detail: bool = False
) -> list[dict[str, Any]]:
    """Memories as their owner sees them (``detail``: with their references as they read now)."""
    wanted = {r.image_id for r in rows if r.image_id}
    image_rows = {i.id: i for i in db.scalars(select(TimeMachineImage).where(TimeMachineImage.id.in_(wanted)))
                  } if wanted else {}  # fmt: skip
    counts = refs.counts(db, "memory", [r.id for r in rows])
    loaded = refs.load(db, user, "memory", [r.id for r in rows]) if detail else {}
    answer = []
    for row in rows:
        image = image_rows.get(row.image_id) if row.image_id else None
        item: dict[str, Any] = {
            "id": str(row.id), "title": row.title, "note": row.note, "written_by": "you",
            "image": images.out(image) if image is not None else None, "date": date_out(row),
            "tags": list(row.tags or []), "remind_on": row.remind_on, "refs_count": counts.get(row.id, 0),
            "created_at": row.created_at, "updated_at": row.updated_at}  # fmt: skip
        if detail:
            item["refs"] = loaded.get(row.id, [])
        answer.append(item)
    return answer


# --- sharing, the overview and the timeline -------------------------------------------------------------------------


def _shared_date(row: TimeMachineMemory, redactions: dict[str, bool]) -> dict[str, Any] | None:
    found = date_out(row)
    if found is None:
        return None
    start, end, precision = row.date_start, row.date_end or row.date_start, found["precision"]
    assert start is not None
    assert end is not None
    if redactions.get("exact_timestamps") and precision in ("day", "range"):
        same = (start.year, start.month) == (end.year, end.month)
        precision = "month" if same else "range"
        text = (
            approx.text(start, "month")
            if same
            else f"{approx.text(start, 'month')}..{approx.text(end, 'month')}"
        )
        label = approx.label(start, None, "month") if same else (
            f"{approx.label(start, None, 'month')} to {approx.label(end, None, 'month')}")  # fmt: skip
        return {"precision": precision, "text": text, "label": label}
    return {"precision": precision, "text": found["text"], "label": found["label"]}


def _share(
    db: Session, user: User, subject_id: uuid.UUID | None, redactions: dict[str, bool]
) -> dict[str, Any]:
    """The ``memory`` share subject: title, date, references (and the note and tags unless ``notes`` is on)."""
    if subject_id is None:
        raise NotFound("Memory not found.")
    row = get_memory(db, user, subject_id)
    loaded = refs.load(db, user, "memory", [row.id])[row.id]
    snapshot: dict[str, Any] = {"kind": "memory", "title": row.title or UNTITLED, "written_by": "owner",
                                "date": _shared_date(row, redactions),
                                "refs": [r for r in (refs.share_out(x, redactions) for x in loaded) if r]}  # fmt: skip
    if not redactions.get("notes"):
        snapshot["note"] = row.note
        snapshot["tags"] = list(row.tags or [])
    return snapshot


def _overview(db: Session, user: User, sc: HistoryScope) -> dict[str, Any] | None:
    count = db.scalar(select(func.count()).select_from(TimeMachineMemory)
                      .where(TimeMachineMemory.user_id == user.id)) or 0  # fmt: skip
    chapters = db.scalar(select(func.count()).select_from(TimeMachineChapter)
                         .where(TimeMachineChapter.user_id == user.id)) or 0  # fmt: skip
    if not count and not chapters:
        return None
    upcoming = db.scalar(select(TimeMachineMemory).where(TimeMachineMemory.user_id == user.id,
                                                         TimeMachineMemory.remind_on >= sc.today)
                         .order_by(TimeMachineMemory.remind_on, TimeMachineMemory.id).limit(1))  # fmt: skip
    today = sc.today
    same_day = and_(extract("month", TimeMachineMemory.date_start) == today.month,
                    extract("day", TimeMachineMemory.date_start) == today.day)  # fmt: skip
    leap = today.month == 2 and today.day == 28 and not _leap(today.year)
    if leap:  # 29 February memories show on 28 February in other years
        same_day = or_(same_day, and_(extract("month", TimeMachineMemory.date_start) == 2,
                                      extract("day", TimeMachineMemory.date_start) == 29))  # fmt: skip
    dated = list(db.scalars(select(TimeMachineMemory).where(
        TimeMachineMemory.user_id == user.id, TimeMachineMemory.date_precision == "day", same_day,
        TimeMachineMemory.date_start < today,
    ).order_by(TimeMachineMemory.date_start.desc(), TimeMachineMemory.id).limit(3)))  # fmt: skip
    return {
        "memories": count, "chapters": chapters,
        "next_reminder": {"memory_id": str(upcoming.id), "remind_on": upcoming.remind_on,
                          "title": upcoming.title or UNTITLED} if upcoming is not None else None,
        "on_this_day": [{"memory_id": str(m.id), "title": m.title or UNTITLED, "date": date_out(m),
                         "years_ago": today.year - m.date_start.year} for m in dated if m.date_start is not None],
    }  # fmt: skip


def _leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def _markers(db: Session, user: User, sc: HistoryScope, first: date, last: date) -> list[stats.Marker]:
    rows = db.scalars(select(TimeMachineMemory).where(
        TimeMachineMemory.user_id == user.id, TimeMachineMemory.date_start <= last,
        func.coalesce(TimeMachineMemory.date_end, TimeMachineMemory.date_start) >= first,
    ).order_by(TimeMachineMemory.date_start).limit(500))  # fmt: skip
    return [stats.Marker("memory", m.date_start, m.title or UNTITLED, id=str(m.id),
                         end_day=m.date_end if m.date_end and m.date_end != m.date_start else None)
            for m in rows if m.date_start is not None]  # fmt: skip


shares.register_subject("memory", _share)
overview.register("memories", _overview, order=80)
stats.register_marker("memories", _markers, order=75)
