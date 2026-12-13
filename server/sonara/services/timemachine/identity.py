"""Identity and substitution for historical lists (decisions §7.3). **Built by BM (mixes).**

What plays for a recording key of a historical list, by the person's ``substitution.mode`` preference (or the mode
asked for):

* ``exact``: the recording that was played (a ``t:`` key whose track is playable now). The queue and the stream route
  ``/tracks/{id}/stream`` play by track, and Quality picks the file, so the answer says "Same recording, current
  file". Per-event lists (reconstructed sessions, chronological soundtracks) also name the file that was played
  (``listening_events.delivered``, from 1.8.0 on): :func:`played_files` answers whether it still exists and, for people
  with ``quality.use``, gives ``/audio-files/{id}/stream``, which plays exactly that file.
* ``equivalent``: the same recording, any of its files (Quality already falls back within the track).
* ``related_approved``: like ``equivalent``; a recording that can't play is replaced by another version only when the
  person approved that substitution (``timemachine_substitutions``, :func:`approve`). For a library recording the
  approved track must be one of its versions (``versions.views.track_versions``: other recordings of its
  composition, what it was made from, what was made from it); a recording that was never in the library (``x:``,
  ``s:``) or whose track is gone may be replaced by any library recording the person chooses.

Never runs version collapse or ``preferred_version`` (TI11): a nightcore play stays the nightcore recording whatever
the person's version preferences say. "Compatible mastering" isn't offered (no mastering identity is stored). Every
substitution carries its reason; a key nothing can play for answers None (the item stays a reference or is skipped,
per the ``substitution.unavailable`` preference).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, ExternalRecording, TimeMachineSubstitution, Track, User
from sonara.services import restrictions
from sonara.services.timemachine import keys as rkeys
from sonara.services.timemachine import preferences, registry
from sonara.services.timemachine.items import Substitution

__all__ = [
    "REASONS",
    "LibraryTrack",
    "PlayedFile",
    "approve",
    "approved",
    "candidates",
    "library_info",
    "played_files",
    "related_track_ids",
    "remove",
    "resolve",
]

_UNPLAYABLE_STORAGE = ("unavailable", "archived")
REASONS = {
    "exact": "Same recording, current file",
    "equivalent": "Same recording, any available file",
    "related_approved": "A version you approved to play instead",
}
PLAYED_FILE = "The file you played"


@dataclass(frozen=True)
class LibraryTrack:
    """What Time Machine needs to know about a library track now: whether the person may see it (restrictions),
    whether it can play (not deleted, its file available, its storage readable) and what diversity caps and filters
    read."""

    id: uuid.UUID
    title: str
    album_id: uuid.UUID | None
    duration_ms: int | None
    explicit: bool | None
    deleted: bool
    available: bool
    storage: str | None
    visible: bool

    @property
    def playable(self) -> bool:
        return (
            self.visible and not self.deleted and self.available and self.storage not in _UNPLAYABLE_STORAGE
        )


def library_info(db: Session, user: User, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, LibraryTrack]:
    """The tracks among ``track_ids`` that exist (Core reads: the person's own restrictions decide ``visible``,
    whatever the session has)."""
    from sonara.services.storage import media

    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return {}
    table = Track.__table__
    rows = list(db.execute(select(table.c.id, table.c.title, table.c.album_id, table.c.duration_ms,
                                  table.c.explicit, table.c.deleted_at, table.c.available,
                                  table.c.primary_audio_file_id).where(in_values(table.c.id, ids))))  # fmt: skip
    if not rows:
        return {}
    rules = restrictions.of(user)
    found = [r.id for r in rows]
    if rules.active:
        visible = set(db.scalars(select(table.c.id).where(in_values(table.c.id, found),
                                                          restrictions.track_clause(rules, table))))  # fmt: skip
    else:
        visible = set(found)
    storage = media.availability_map(db, [r.primary_audio_file_id for r in rows if r.primary_audio_file_id])
    return {r.id: LibraryTrack(id=r.id, title=r.title, album_id=r.album_id, duration_ms=r.duration_ms,
                               explicit=r.explicit, deleted=r.deleted_at is not None, available=bool(r.available),
                               storage=storage.get(r.primary_audio_file_id) if r.primary_audio_file_id else None,
                               visible=r.id in visible)
            for r in rows}  # fmt: skip


def _mode(db: Session, user: User, mode: str | None) -> str:
    chosen = mode or preferences.get(db, user).substitution.mode
    if chosen not in registry.SUBSTITUTION_MODES:
        raise ValidationFailed({"mode": [f"one of {', '.join(registry.SUBSTITUTION_MODES)}"]})
    return chosen


def resolve(
    db: Session, user: User, keys: Sequence[str], *, mode: str | None = None
) -> dict[str, Substitution | None]:
    """For each recording key, what plays (``mode`` ``exact``/``equivalent``/``related_approved``; default the
    person's ``substitution.mode`` preference): a :class:`Substitution` (the played track, any file of it, or an
    approved related version from ``timemachine_substitutions``), or None when nothing plays (the item stays a
    reference or is skipped, per the ``substitution.unavailable`` preference)."""
    chosen = _mode(db, user, mode)
    wanted = list(dict.fromkeys(keys))
    lib = library_info(db, user, [t for t in (rkeys.track_id(k) for k in wanted) if t is not None])
    out: dict[str, Substitution | None] = {}
    missing: list[str] = []
    own_mode = "exact" if chosen == "exact" else "equivalent"
    for key in wanted:
        track_id = rkeys.track_id(key)
        info = lib.get(track_id) if track_id is not None else None
        if info is not None and info.playable:
            assert track_id is not None
            out[key] = Substitution(own_mode, track_id, REASONS[own_mode])
        else:
            out[key] = None
            if info is None or info.visible:  # never replace a recording the person's restrictions hide
                missing.append(key)
    if chosen == "related_approved" and missing:
        rows = dict(db.execute(select(TimeMachineSubstitution.recording_key, TimeMachineSubstitution.track_id).where(
            TimeMachineSubstitution.user_id == user.id, TimeMachineSubstitution.recording_key.in_(missing))).all())  # fmt: skip
        subs = library_info(db, user, rows.values())
        for key, sub_id in rows.items():
            info = subs.get(sub_id)
            if info is not None and info.playable:
                out[key] = Substitution("related_approved", sub_id,
                                        f"{REASONS['related_approved']}: {info.title}")  # fmt: skip
    return out


# --- the file that was played ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PlayedFile:
    """The file a native play delivered (``listening_events.delivered``, from 1.8.0 on)."""

    audio_file_id: uuid.UUID
    available: bool
    stream_url: str | None

    def out(self) -> dict[str, Any]:
        return {"audio_file_id": str(self.audio_file_id), "available": self.available,
                "stream_url": self.stream_url,
                "note": PLAYED_FILE if self.stream_url else REASONS["exact"]}  # fmt: skip


def played_files(db: Session, user: User, event_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, PlayedFile]:
    """For the person's events among ``event_ids`` that recorded the delivered file: whether that file still exists
    for the event's recording and, with ``quality.use``, the route that plays exactly it (``/audio-files/{id}/stream``;
    without it the stream route picks the file: "Same recording, current file"). Bounded by the events given."""
    if not event_ids:
        return {}
    found = db.execute(text("""SELECT le.id, le.track_id, le.delivered->>'audio_file_id' AS file_id
FROM listening_events le
WHERE le.user_id = :user_id AND le.id = ANY(:ids) AND le.delivered ? 'audio_file_id'"""),
                       {"user_id": user.id, "ids": list(event_ids)}).all()  # fmt: skip
    wanted: dict[uuid.UUID, tuple[uuid.UUID | None, uuid.UUID]] = {}
    for event_id, track_id, file_id in found:
        try:
            wanted[event_id] = (track_id, uuid.UUID(str(file_id)))
        except ValueError:
            continue
    if not wanted:
        return {}
    files = {row.id: row for row in db.execute(select(AudioFile.id, AudioFile.track_id, AudioFile.status).where(
        in_values(AudioFile.id, list({f for _, f in wanted.values()}))))}  # fmt: skip
    pin = user.has_permission("quality.use")
    out: dict[uuid.UUID, PlayedFile] = {}
    for event_id, (track_id, file_id) in wanted.items():
        row = files.get(file_id)
        available = row is not None and row.status == "present" and row.track_id == track_id
        out[event_id] = PlayedFile(file_id, available,
                                   f"/api/v1/audio-files/{file_id}/stream" if available and pin else None)  # fmt: skip
    return out


# --- approved substitutions -----------------------------------------------------------------------------------------


def related_track_ids(db: Session, track: Track) -> dict[uuid.UUID, str]:
    """The versions of ``track`` a person may approve as its substitute: ``{track id: relation}`` (``original``,
    ``version``, ``derived_from``, ``derivative``), from ``versions.views.track_versions``."""
    from sonara.services.versions import views

    found = views.track_versions(db, track)
    out: dict[uuid.UUID, str] = {}
    for entry in found.others:
        out.setdefault(entry.track.id, entry.relation)
    for _, other in found.derived_from:
        out.setdefault(other.id, "derived_from")
    for _, other in found.derivatives:
        out.setdefault(other.id, "derivative")
    if found.original is not None and found.original.id != track.id:
        out.setdefault(found.original.id, "original")
    out.pop(track.id, None)
    return out


def _key(recording_key: str) -> str:
    try:
        rkeys.parse(recording_key)
    except ValueError:
        raise ValidationFailed({"recording_key": ["not a recording key"]}) from None
    return recording_key


def approve(db: Session, user: User, recording_key: str, track_id: uuid.UUID) -> TimeMachineSubstitution:
    """Approve ``track_id`` as what plays for ``recording_key`` when that recording can't (``related_approved``
    mode). For a library recording that still exists, the track must be one of its versions; for a recording that
    was never in the library (or whose track is gone), any library track the person may see. Replaces an earlier
    approval of the same recording. NotFound when the track doesn't exist or the person may not see it."""
    key = _key(recording_key)
    target = library_info(db, user, [track_id]).get(track_id)
    if target is None or not target.visible or target.deleted:
        raise NotFound("Track not found.")
    own = rkeys.track_id(key)
    if own == track_id:
        raise ValidationFailed({"track_id": ["that is the recording itself"]})
    original = db.get(Track, own) if own is not None else None
    if (
        original is not None
        and original.deleted_at is None
        and track_id not in related_track_ids(db, original)
    ):
        raise ValidationFailed(
            {"track_id": ["not a version of this recording (only its versions can be approved)"]}
        )
    db.execute(insert(TimeMachineSubstitution).values(id=uuid.uuid4(), user_id=user.id, recording_key=key,
                                                      track_id=track_id, approved_at=utcnow())
               .on_conflict_do_update(constraint="uq_timemachine_substitutions_user_recording",
                                      set_={"track_id": track_id, "approved_at": utcnow()}))  # fmt: skip
    row = db.scalar(select(TimeMachineSubstitution).where(TimeMachineSubstitution.user_id == user.id,
                                                          TimeMachineSubstitution.recording_key == key)
                    .execution_options(populate_existing=True))  # fmt: skip
    assert row is not None
    return row


def remove(db: Session, user: User, recording_key: str) -> None:
    """Withdraw the approval for ``recording_key`` (NotFound when there is none)."""
    key = _key(recording_key)
    gone = db.execute(delete(TimeMachineSubstitution).where(TimeMachineSubstitution.user_id == user.id,
                                                            TimeMachineSubstitution.recording_key == key)
                      .returning(TimeMachineSubstitution.id)).first()  # fmt: skip
    if gone is None:
        raise NotFound("No approved substitution for that recording.")


def _labels(db: Session, user: User, wanted: Sequence[str]) -> dict[str, dict[str, str | None]]:
    """Title and artist of recording keys as the person's history knows them (rollups, references, tracks)."""
    out: dict[str, dict[str, str | None]] = {}
    if not wanted:
        return out
    for key, title, artist in db.execute(text("""SELECT DISTINCT ON (recording_key) recording_key, title, artist
FROM timemachine_months WHERE user_id = :user_id AND recording_key = ANY(:keys)
ORDER BY recording_key, month DESC"""), {"user_id": user.id, "keys": list(wanted)}):  # fmt: skip
        out[key] = {"title": title, "artist": artist}
    ext = [x for x in (rkeys.external_id(k) for k in wanted if k not in out) if x is not None]
    for row in (
        db.scalars(select(ExternalRecording).where(in_values(ExternalRecording.id, ext))) if ext else []
    ):
        out[f"x:{row.id}"] = {"title": row.title, "artist": ", ".join(row.artists or [])}
    return out


def approved(db: Session, user: User) -> list[dict[str, Any]]:
    """The person's approved substitutions, newest first: ``{id, recording_key, original: {title, artist},
    track (TrackOut), approved_at}`` (substitutes the person's restrictions now hide are left out)."""
    from sonara.api.v1._tracks import track_outs

    rows = list(db.scalars(select(TimeMachineSubstitution).where(TimeMachineSubstitution.user_id == user.id)
                           .order_by(TimeMachineSubstitution.approved_at.desc(), TimeMachineSubstitution.id)))  # fmt: skip
    if not rows:
        return []
    rules = restrictions.of(user)
    stmt = select(Track).where(in_values(Track.id, list({r.track_id for r in rows})))
    if rules.active:
        stmt = stmt.where(restrictions.track_clause(rules, Track))
    tracks = list(db.scalars(stmt))
    outs = {o.id: o for o in track_outs(db, user, tracks)}
    labels = _labels(db, user, [r.recording_key for r in rows])
    result = []
    for row in rows:
        out = outs.get(row.track_id)
        if out is None:
            continue
        result.append({"id": str(row.id), "recording_key": row.recording_key,
                       "original": labels.get(row.recording_key, {"title": None, "artist": None}),
                       "track": out.model_dump(mode="json"), "approved_at": _iso(row.approved_at)})  # fmt: skip
    return result


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def candidates(db: Session, user: User, recording_key: str) -> list[dict[str, Any]]:
    """The versions of a library recording the person may approve (playable, visible): ``{relation, track}``.
    Empty for recordings that were never in the library (approve any library recording for those)."""
    from sonara.api.v1._tracks import track_outs

    key = _key(recording_key)
    own = rkeys.track_id(key)
    original = db.get(Track, own) if own is not None else None
    if original is None:
        return []
    related = related_track_ids(db, original)
    lib = library_info(db, user, related)
    ids = [t for t in related if t in lib and lib[t].playable]
    tracks = {t.id: t for t in db.scalars(select(Track).where(in_values(Track.id, ids)))} if ids else {}
    outs = {o.id: o for o in track_outs(db, user, [tracks[t] for t in ids if t in tracks])}
    return [{"relation": related[t], "track": outs[t].model_dump(mode="json")} for t in ids if t in outs]
