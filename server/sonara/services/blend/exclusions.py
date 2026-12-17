"""What stays out of a Blend's playlist (decisions §9.2, spec §57.15; builder BV): recordings, songs (every version),
artists, genres with their subgenres, languages, version types and explicit music, always or until a day.

* **A person's own** (``member_id``): for their say in this Blend. Others can't see that it exists: it is never listed to
  them, a refusal only says that something is left out, and it starts and ends to count with the tick (``held``,
  ``withdrawn``), like an anonymous vote. It shapes the next playlists and doesn't touch the current one.
* **The Blend's** (``member_id`` null): set by people who may configure the Blend, seen by everyone in it, acts at once on
  the current playlist.

``voting.blocked`` applies both. The tick deletes those whose last day is over (``exclusions.expire``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    Blend,
    BlendExclusion,
    BlendMember,
    Composition,
    Genre,
    User,
)
from sonara.services import restrictions
from sonara.services.blend import curation, items, recordings, registry, service, voting
from sonara.services.blend.naming import People

__all__ = ["KIND_LABELS", "MAX_PER_PERSON", "Shown", "add", "publish", "remove", "shown"]

MAX_PER_PERSON = 500  # and as many of the Blend's own
MAX_DAYS = 3660
KIND_LABELS = {"recording": "Track", "work": "Song, in every version", "artist": "Artist",
               "genre": "Genre, with its subgenres", "language": "Language", "version_type": "Kind of version",
               "explicit": "Explicit music"}  # fmt: skip
assert tuple(KIND_LABELS) == tuple(registry.EXCLUSION_KINDS)


@dataclass(frozen=True)
class _Ref:
    key: str
    id: uuid.UUID | None
    label: str


def add(
    db: Session,
    blend: Blend,
    member: BlendMember | None,
    user: User,
    kind: str,
    ref: str | None,
    *,
    until: date | None = None,
    now: datetime | None = None,
) -> BlendExclusion:
    """Leave something out: for ``member``, or for everyone (None: the Blend's own rule; the caller checked
    ``configure``). ``ref``: a recording key, a song (its id, or the key of one of its recordings), an artist's or genre's
    id, a language code or a version type; nothing for ``explicit``. The same thing again changes its last day."""
    now = now or utcnow()
    _check_until(blend, until, now)
    found = _ref(db, blend, user, kind, (ref or "").strip())
    whose = (
        BlendExclusion.member_id == member.id if member is not None else BlendExclusion.member_id.is_(None)
    )
    row = db.scalar(
        select(BlendExclusion).where(BlendExclusion.blend_id == blend.id, whose, BlendExclusion.kind == kind,
                                     BlendExclusion.ref_key == found.key)
    )  # fmt: skip
    if row is None:
        count = db.scalar(
            select(func.count()).select_from(BlendExclusion).where(BlendExclusion.blend_id == blend.id, whose)
        )
        if int(count or 0) >= MAX_PER_PERSON:
            raise ValidationFailed({"kind": [f"at most {MAX_PER_PERSON} things can be left out"]})
        row = BlendExclusion(blend_id=blend.id, member_id=member.id if member is not None else None, kind=kind,
                             ref_id=found.id, ref_key=found.key, label=found.label[:300], until=until,
                             anonymous=member is not None, held=member is not None)  # fmt: skip
        db.add(row)
    else:
        row.until, row.label, row.withdrawn = until, found.label[:300], False
    db.flush()
    _follow(db, blend, member, now)
    return row


def remove(
    db: Session, blend: Blend, member: BlendMember, exclusion_id: uuid.UUID, *, configure: bool, now: datetime | None = None
) -> None:  # fmt: skip
    """Take one back: the person's own, or with ``configure`` the Blend's. NotFound for anybody else's, as if there were
    none."""
    row = db.scalar(
        select(BlendExclusion).where(BlendExclusion.id == exclusion_id, BlendExclusion.blend_id == blend.id)
    )
    mine = row is not None and row.member_id == member.id and not row.withdrawn
    if row is None or not (mine or (row.member_id is None and configure)):
        raise NotFound("That isn't left out here.")
    if row.member_id is not None and not row.held:
        row.withdrawn = True
        db.flush()
        voting.hold(db, blend)
        return
    unseen = row.held
    db.delete(row)
    db.flush()
    if not unseen:
        _follow(db, blend, None, now or utcnow())


def _follow(db: Session, blend: Blend, member: BlendMember | None, now: datetime) -> None:
    if member is not None:
        voting.hold(db, blend)
        return
    service.mark_dirty(db, [blend.id], "feedback", now=now)
    curation.apply(db, blend)


def publish(db: Session, blend: Blend) -> bool:
    """Let people's new exclusions count and drop the ones they took back (the tick). Whether there were any."""
    rows = db.scalars(
        select(BlendExclusion)
        .where(BlendExclusion.blend_id == blend.id,
               BlendExclusion.held.is_(True) | BlendExclusion.withdrawn.is_(True))
        .with_for_update()
    ).all()  # fmt: skip
    for row in rows:
        if row.withdrawn:
            db.delete(row)
        row.held = False
    db.flush()
    return bool(rows)


def _check_until(blend: Blend, until: date | None, now: datetime) -> None:
    if until is None:
        return
    today = now.astimezone(ZoneInfo(blend.timezone)).date()
    if until < today:
        raise ValidationFailed({"until": ["this day is over"]})
    if until > today + timedelta(days=MAX_DAYS):
        raise ValidationFailed({"until": ["at most ten years from now; leave it empty for always"]})


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _ref(db: Session, blend: Blend, user: User, kind: str, ref: str) -> _Ref:
    """What ``ref`` names, as the person may see it (NotFound for what they can't)."""
    from sonara.services.metadata import categories
    from sonara.services.versions import service as versions

    if kind not in KIND_LABELS:
        raise ValidationFailed({"kind": [f"one of {', '.join(KIND_LABELS)}"]})
    if kind == "explicit":
        return _Ref("explicit", None, KIND_LABELS["explicit"])
    if not ref:
        raise ValidationFailed({"ref": ["say what to leave out"]})
    if kind == "recording":
        row = recordings.find(db, user, blend, ref, library=True)
        label = f"{row.title or 'Unknown track'}{f' by {row.artist}' if row.artist else ''}"
        return _Ref(row.recording_key, row.track_id or row.external_recording_id, label)
    if kind == "work":
        return _work(db, blend, user, ref)
    if kind == "language":
        code = categories.normalize_language(ref)
        if code is None:
            raise ValidationFailed({"ref": ["not a language code such as en, ja or zxx"]})
        return _Ref(code, None, code)
    if kind == "version_type":
        known = versions.types_map(db).get(ref.lower())
        if known is None:
            raise ValidationFailed({"ref": ["not a version type of this server"]})
        return _Ref(known.slug, None, known.name)
    named = Artist if kind == "artist" else Genre
    ref_id = _uuid(ref)
    with restrictions.scoped(db, user):
        name = db.scalar(select(named.name).where(named.id == ref_id)) if ref_id is not None else None
    if ref_id is None or name is None:
        raise NotFound(f"This {kind} doesn't exist.")
    return _Ref(str(ref_id), ref_id, name)


def _work(db: Session, blend: Blend, user: User, ref: str) -> _Ref:
    """A song: from one of its recordings (which the person can see), or its id when they can see a recording of it."""
    work_id = _uuid(ref)
    if work_id is None:
        row = recordings.find(db, user, blend, ref, library=True)
        works = recordings.traits(db, [row.recording_key])[row.recording_key].works
        if not works:
            raise ValidationFailed({"ref": ["Sonara doesn't know other versions of this track yet; "
                                            "leave out the track itself"]})  # fmt: skip
        work_id = min(works, key=str)
    song = db.get(Composition, work_id)
    if song is None or song.id not in _songs(db, user, [song.id]):
        raise NotFound("This song doesn't exist.")
    return _Ref(str(song.id), song.id, song.title)


def _songs(db: Session, user: User, work_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """Those of these songs ``user`` can see a recording of (with an unrestricted library: all of them)."""
    from sonara.models import RecordingRelationship, Track

    ids = list(work_ids)
    if not restrictions.of(user).active:
        return set(ids)
    with restrictions.scoped(db, user):
        return {
            i
            for i in db.scalars(
                select(RecordingRelationship.composition_id)
                .join(Track, Track.id == RecordingRelationship.track_id)
                .where(
                    RecordingRelationship.composition_id.in_(ids), RecordingRelationship.status == "confirmed"
                )
            )
            if i is not None
        }


# --- showing them -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Shown:
    """An exclusion for the person asking. ``scope``: ``me`` or ``blend``. ``label``: a name, or the code of a language
    (the website writes those in the reader's language). ``pending``: counts with the next update."""

    id: uuid.UUID
    kind: str
    scope: Literal["me", "blend"]
    ref: str | None
    label: str
    until: date | None
    pending: bool
    created_at: datetime

    def out(self) -> dict[str, Any]:
        from sonara.core.timeutil import utc_iso

        return {
            "id": str(self.id), "kind": self.kind, "kind_label": KIND_LABELS[self.kind], "for": self.scope,
            "ref": self.ref, "label": self.label, "until": self.until.isoformat() if self.until else None,
            "pending": self.pending, "created_at": utc_iso(self.created_at),
        }  # fmt: skip


def shown(db: Session, blend: Blend, member: BlendMember, user: User) -> tuple[list[Shown], int]:
    """The Blend's exclusions and the person's own, the newest first, and how many of the Blend's are about music the
    person may not see (the names saved with them aren't covered by library restrictions)."""
    rows = list(
        db.scalars(
            select(BlendExclusion)
            .where(BlendExclusion.blend_id == blend.id, BlendExclusion.withdrawn.is_(False),
                   BlendExclusion.member_id.is_(None) | (BlendExclusion.member_id == member.id))
            .order_by(BlendExclusion.created_at.desc(), BlendExclusion.id)
        )
    )  # fmt: skip
    seen = _seen(db, blend, user, rows)
    out = [
        Shown(row.id, row.kind, "blend" if row.member_id is None else "me",
              None if row.kind == "explicit" else row.ref_key, row.label or KIND_LABELS[row.kind],
              row.until, row.held, row.created_at)
        for row in rows
        if row.id in seen
    ]  # fmt: skip
    return out, len(rows) - len(out)


def _seen(db: Session, blend: Blend, user: User, rows: list[BlendExclusion]) -> set[uuid.UUID]:
    if not restrictions.of(user).active:
        return {row.id for row in rows}
    artists = {row.ref_id for row in rows if row.kind == "artist" and row.ref_id is not None}
    with restrictions.scoped(db, user):
        artists = set(db.scalars(select(Artist.id).where(Artist.id.in_(artists)))) if artists else set()
    songs = _songs(db, user, [row.ref_id for row in rows if row.kind == "work" and row.ref_id is not None])
    tracks = [items.EntryRow(key=row.ref_key, title=row.label) for row in rows if row.kind == "recording"]
    visible = {i.row.key for i in items.resolve(db, user, blend, tracks, people=People()).items}
    allowed = {"artist": artists, "work": songs}
    return {
        row.id
        for row in rows
        if (row.kind == "recording" and row.ref_key in visible)
        or (row.kind in allowed and row.ref_id in allowed[row.kind])
        or row.kind not in ("recording", "artist", "work")
    }
