"""Life chapters (decisions §10, spec 56.11). **Owned by BP (personal).**

A chapter is a stretch of the person's life they name themselves ("University years", "Moving to Lisbon"): a title,
a description, notes, tags, an image, references (playlists, recordings, other chapters…) and approximate dates: a
start and an optional end, each a day, a month or a year (``2015-09`` starts on 1 September 2015; ``2019`` ends on 31
December 2019; no end means ongoing). Chapters are written by the person only: nothing is inferred from listening.
They are private (another person's id answers 404) and reach others only through shares.

A chapter is a period (``chapter:<id>``, :func:`get_chapter` backs the resolver), so soundtracks, statistics and
comparisons work on it; ``GET /timemachine/periods`` lists chapters under ``extra.chapters`` and the timeline shows
them as ``chapter`` markers. Creating one emits ``timemachine.chapter_created`` (ids and days only) and every change
the realtime ``timemachine.memory.updated`` ``{chapter_id, action}``.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import TimeMachineChapter, User
from sonara.services.timemachine import approx, events, images, periods, refs, stats
from sonara.services.timemachine.history import HistoryScope

MAX_CHAPTERS = 500

__all__ = ["MAX_CHAPTERS", "create", "delete", "get_chapter", "list_chapters", "out", "span", "update"]


def get_chapter(db: Session, user: User, chapter_id: uuid.UUID) -> TimeMachineChapter:
    """The person's own life chapter (NotFound for anyone else's or a missing one)."""
    row = db.get(TimeMachineChapter, chapter_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Life chapter not found.")
    return row


def list_chapters(db: Session, user: User, *, tag: str | None = None, first: date | None = None,
                  last: date | None = None) -> list[TimeMachineChapter]:  # fmt: skip
    """The person's chapters, newest start first; ``tag`` and ``first``/``last`` (chapters
    overlapping those days; an ongoing chapter runs to today) narrow them."""
    stmt = select(TimeMachineChapter).where(TimeMachineChapter.user_id == user.id)
    if tag:
        stmt = stmt.where(TimeMachineChapter.tags.contains([refs.clean_tag(tag)]))
    if last is not None:
        stmt = stmt.where(TimeMachineChapter.start_day <= last)
    if first is not None:
        stmt = stmt.where(or_(TimeMachineChapter.end_day.is_(None), TimeMachineChapter.end_day >= first))
    return list(db.scalars(stmt.order_by(TimeMachineChapter.start_day.desc(), TimeMachineChapter.id)))


def _dates(values: dict[str, Any], current: TimeMachineChapter | None) -> dict[str, Any]:
    found: dict[str, Any] = {}
    if "start" in values:
        try:
            start = approx.parse(str(values["start"] or ""))
        except ValueError as exc:
            raise ValidationFailed({"start": [str(exc)]}) from None
        found.update(start_day=start.first, start_precision=start.precision)
    if "end" in values:
        if values["end"] in (None, ""):
            found.update(end_day=None, end_precision=None)
        else:
            try:
                end = approx.parse(str(values["end"]))
            except ValueError as exc:
                raise ValidationFailed({"end": [str(exc)]}) from None
            found.update(end_day=end.last, end_precision=end.precision)
    start_day = found.get("start_day", current.start_day if current is not None else None)
    end_day = found.get("end_day", current.end_day if current is not None else None)
    if start_day is None:
        raise ValidationFailed({"start": ["a life chapter needs a start (2015, 2015-09 or 2015-09-01)"]})
    if end_day is not None and end_day < start_day:
        raise ValidationFailed({"end": ["the end is before the start"]})
    return found


def _image(db: Session, user: User, value: Any) -> uuid.UUID | None:
    if value is None:
        return None
    return images.get(db, user, uuid.UUID(str(value))).id


def create(db: Session, user: User, values: dict[str, Any]) -> TimeMachineChapter:
    """A new chapter from validated input (``title``, ``start`` required; ``end``, ``description``, ``notes``,
    ``tags``, ``image_id``, ``refs`` optional)."""
    count = db.scalar(select(func.count()).select_from(TimeMachineChapter)
                      .where(TimeMachineChapter.user_id == user.id)) or 0  # fmt: skip
    if count >= MAX_CHAPTERS:
        raise ValidationFailed({"title": [f"at most {MAX_CHAPTERS} life chapters"]})
    dates = _dates(values, None)
    row = TimeMachineChapter(id=uuid.uuid4(), user_id=user.id, title=values["title"],
                             description=values.get("description"), notes=values.get("notes"),
                             tags=refs.clean_tags(values.get("tags")), image_id=_image(db, user, values.get("image_id")),
                             start_day=dates["start_day"], start_precision=dates["start_precision"],
                             end_day=dates.get("end_day"), end_precision=dates.get("end_precision"))  # fmt: skip
    db.add(row)
    db.flush()
    if values.get("refs"):
        refs.replace(db, user, "chapter", row.id, values["refs"])
    events.emit(db, user.id, "timemachine.chapter_created",
                {"chapter_id": row.id, "start_day": row.start_day, "end_day": row.end_day})  # fmt: skip
    events.publish(db, user.id, "timemachine.memory.updated", {"chapter_id": row.id, "action": "created"})
    return row


def update(db: Session, user: User, row: TimeMachineChapter, changes: dict[str, Any]) -> TimeMachineChapter:
    """Change some fields (those given; ``end: null`` makes it ongoing, ``image_id: null`` removes the image,
    ``refs`` replaces every reference)."""
    dates = _dates(changes, row)
    for name, value in dates.items():
        setattr(row, name, value)
    if "title" in changes:
        if not changes["title"]:
            raise ValidationFailed({"title": ["a life chapter needs a title"]})
        row.title = changes["title"]
    for name in ("description", "notes"):
        if name in changes:
            setattr(row, name, changes[name] or None)
    if "tags" in changes:
        row.tags = refs.clean_tags(changes["tags"])
    released: list[uuid.UUID | None] = []
    if "image_id" in changes:
        new = _image(db, user, changes["image_id"])
        if new != row.image_id:
            released.append(row.image_id)
            row.image_id = new
    if "refs" in changes:
        refs.replace(db, user, "chapter", row.id, changes["refs"] or [])
        row.updated_at = func.now()  # only the references changed: the row is still newer
    db.flush()
    images.release(db, released)
    events.publish(db, user.id, "timemachine.memory.updated", {"chapter_id": row.id, "action": "updated"})
    return row


def delete(db: Session, user: User, row: TimeMachineChapter) -> None:
    """Delete a chapter, its references and its image when nothing else uses it. Memories and chapters that refer to
    it keep their reference, which reads "This life chapter was deleted"."""
    image_id = row.image_id
    refs.delete_for(db, "chapter", [row.id])
    db.delete(row)
    db.flush()
    images.release(db, [image_id])
    events.publish(db, user.id, "timemachine.memory.updated", {"chapter_id": row.id, "action": "deleted"})


def span(row: TimeMachineChapter) -> dict[str, Any]:
    """The chapter's dates as shown: canonical texts, days, precisions and a label."""
    return {"start": approx.text(row.start_day, row.start_precision),
            "end": approx.text(row.end_day, row.end_precision or "day") if row.end_day else None,
            "start_day": row.start_day, "end_day": row.end_day, "start_precision": row.start_precision,
            "end_precision": row.end_precision, "ongoing": row.end_day is None,
            "label": approx.label(row.start_day, row.end_day, row.start_precision,
                                  end_precision=row.end_precision or "day")}  # fmt: skip


def out(
    db: Session, user: User, rows: list[TimeMachineChapter], *, detail: bool = False
) -> list[dict[str, Any]]:
    """Chapters as their owner sees them (``detail``: with their references)."""
    from sonara.models import TimeMachineImage

    image_rows = {i.id: i for i in db.scalars(select(TimeMachineImage).where(
        TimeMachineImage.id.in_({r.image_id for r in rows if r.image_id})))} if any(r.image_id for r in rows) else {}  # fmt: skip
    counts = refs.counts(db, "chapter", [r.id for r in rows])
    loaded = refs.load(db, user, "chapter", [r.id for r in rows]) if detail else {}
    answer = []
    for row in rows:
        image = image_rows.get(row.image_id) if row.image_id else None
        item: dict[str, Any] = {
            "id": str(row.id), "title": row.title, "description": row.description, **span(row),
            "period": f"chapter:{row.id}", "image": images.out(image) if image is not None else None,
            "notes": row.notes, "tags": list(row.tags or []), "refs_count": counts.get(row.id, 0),
            "created_at": row.created_at, "updated_at": row.updated_at}  # fmt: skip
        if detail:
            item["refs"] = loaded.get(row.id, [])
        answer.append(item)
    return answer


# --- registrations: the chapter: period, GET /timemachine/periods and the timeline -----------------------------------


def _precision(row: TimeMachineChapter) -> str:
    if row.end_day is None or row.end_precision != row.start_precision:
        return "range"
    if approx.text(row.start_day, row.start_precision) == approx.text(row.end_day, row.start_precision):
        return row.start_precision
    return "range"


def _resolve(db: Session, user_id: uuid.UUID, chapter_id: uuid.UUID) -> periods.ResolvedSpan | None:
    row = db.get(TimeMachineChapter, chapter_id)
    if row is None or row.user_id != user_id:
        return None
    return periods.ResolvedSpan(row.start_day, row.end_day, row.title, _precision(row))


def _extra(db: Session, sc: HistoryScope) -> list[dict[str, Any]]:
    rows = db.scalars(select(TimeMachineChapter).where(TimeMachineChapter.user_id == sc.user_id)
                      .order_by(TimeMachineChapter.start_day.desc(), TimeMachineChapter.id))  # fmt: skip
    return [{"spec": f"chapter:{r.id}", "label": r.title, "start_day": r.start_day.isoformat(),
             "end_day": r.end_day.isoformat() if r.end_day else None} for r in rows]  # fmt: skip


def _markers(db: Session, user: User, sc: HistoryScope, first: date, last: date) -> list[stats.Marker]:
    rows = db.scalars(select(TimeMachineChapter).where(
        TimeMachineChapter.user_id == user.id, TimeMachineChapter.start_day <= last,
        or_(TimeMachineChapter.end_day.is_(None), TimeMachineChapter.end_day >= first),
    ).order_by(TimeMachineChapter.start_day))  # fmt: skip
    return [stats.Marker("chapter", r.start_day, r.title, end_day=r.end_day or max(sc.today, r.start_day),
                         id=str(r.id)) for r in rows]  # fmt: skip


periods.register_resolver("chapter", _resolve)
periods.register_extra("chapters", _extra, order=60)
stats.register_marker("chapters", _markers, order=70)
