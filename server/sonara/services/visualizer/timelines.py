"""Timelines: what a picture does at which place of one recording (Phase 44, spec §59.26, decisions §9). ``timeline_documents``
says what may be in one, ``recordings`` which song it belongs to.

**Who sees what**: their own, and what others share (``visibility`` ``server``) for a recording they can play too. Only the
owner changes one; anybody who sees one can copy it. ``version`` guards edits like with presets.

**The song.** A timeline is linked to a track (``track_id``) and remembers what it was made for (``recording``: length, file,
ISRC, MusicBrainz id). It isn't played by itself while ``needs_check``: the file behind the song was replaced or merged and
its length changed by more than a second, or an import was only probably the same recording. The length is compared when
somebody looks, so nothing has to watch the library. Whoever looked at the timing says so (``timing_checked``), and it
belongs to the song as it is now. Without a track (deleted for good, or never found) it stays, and works again when the same
recording is back.

**What plays** (:func:`for_tracks`): the person's own newest one that is on and needs no look. Those others share are named
beside it, for the person to choose.

**Installed ones** (``ref``) are refreshed by a new version of their package until somebody changes what is in them: then
they're the person's own, and a note says so.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, String, and_, cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session, defer, selectinload

from sonara.core.errors import BadRequest, Conflict, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.models import AudioFile, Track, User, VisualizerPreset, VisualizerTimeline
from sonara.services.library.text import fold
from sonara.services.visualizer import catalog, envelope, presets, recordings, refs, templates
from sonara.services.visualizer import timeline_documents as documents
from sonara.services.visualizer.documents import Note
from sonara.services.visualizer.merges import TIMING_MS

MAX_TIMELINES = 500  # per person
MAX_TRACKS = 50  # asked for at once
CHANGED = "Somebody saved this timeline in the meantime. Load it again, or save yours as a copy."
NOT_YOURS = "This timeline isn't yours to change. Save it as a copy first."

__all__ = [
    "MAX_TIMELINES",
    "MAX_TRACKS",
    "File",
    "Found",
    "Imported",
    "Playable",
    "Proposal",
    "check_package",
    "copy",
    "create",
    "delete",
    "export",
    "facts",
    "for_tracks",
    "get",
    "import_file",
    "install_package",
    "installed",
    "listing",
    "preset_names",
    "proposals",
    "remove_package",
    "update",
    "visible",
]

T = VisualizerTimeline


@dataclass(slots=True)
class Found:
    """A timeline, with the song as this person can see it (None: in the bin, hidden from them, or not linked) and who
    shares it when it isn't theirs."""

    row: VisualizerTimeline
    track: Track | None = None
    owner: str | None = None

    @property
    def off_ms(self) -> int | None:
        """How much longer the song is now than what the timeline was made for."""
        return recordings.off(self.row.recording, self.track) if self.track is not None else None

    @property
    def needs_check(self) -> bool:
        off = self.off_ms
        return self.row.needs_check or (off is not None and abs(off) > TIMING_MS)

    @property
    def track_state(self) -> str:
        """``linked``, ``unavailable`` (it is, but not for this person now) or ``none``."""
        return "linked" if self.track is not None else "unavailable" if self.row.track_id else "none"

    @property
    def document(self) -> dict[str, Any]:
        """The whole document, as the engine reads it."""
        return {**self.row.document, "recording": _recording(self.row.recording)}


def _recording(known: Mapping[str, Any]) -> dict[str, Any]:
    """What a document says of its recording."""
    said = {"title": known.get("title", ""), "artist": known.get("artist", ""),
            "duration": round((known.get("duration_ms") or 0) / 1000, 3)}  # fmt: skip
    return {**said, **{k: known[k] for k in ("isrc", "mbid") if known.get(k)}}


# --- who sees what --------------------------------------------------------------------------------------------------------


def _here() -> ColumnElement[bool]:
    """SQL: the recording is in the library for whoever asks, as the linked track or as another one."""
    alive = Track.deleted_at.is_(None)
    known = T.recording
    file = select(AudioFile.id).where(AudioFile.content_hash == func.decode(known["sha256"].astext, "hex"))
    return or_(
        exists(select(Track.id).where(Track.id == T.track_id, alive)),
        exists(select(Track.id).where(Track.isrc == known["isrc"].astext, alive)),
        exists(select(Track.id).where(
            Track.musicbrainz_recording_id == cast(known["mbid"].astext, PG_UUID(as_uuid=True)), alive)),
        exists(select(Track.id).where(Track.primary_audio_file_id.in_(file), alive)),
    )  # fmt: skip


def visible(user: User) -> ColumnElement[bool]:
    """SQL: the timelines this person may see. In a session with their restrictions, as every request has."""
    return or_(T.user_id == user.id, and_(T.visibility == "server", _here()))


def _with_songs(db: Session, user: User, rows: Sequence[VisualizerTimeline]) -> list[Found]:
    ids = {r.track_id for r in rows if r.track_id is not None}
    others = {r.user_id for r in rows if r.user_id != user.id}
    tracks, owners = {}, {}
    if ids:
        stmt = select(Track).where(in_values(Track.id, ids), Track.deleted_at.is_(None))
        tracks = {t.id: t for t in db.scalars(stmt.options(selectinload(Track.artist_links))).unique()}
    if others:
        owners = dict(
            db.execute(select(User.id, User.display_name).where(User.id.in_(others))).tuples().all()
        )
    return [Found(r, tracks.get(r.track_id) if r.track_id else None, owners.get(r.user_id)) for r in rows]


def get(db: Session, user: User, timeline_id: uuid.UUID) -> Found:
    """One timeline. NotFound for one that doesn't exist or that this person may not see."""
    row = db.scalar(select(T).where(T.id == timeline_id, visible(user)))
    if row is None:
        raise NotFound("Timeline not found.")
    return _with_songs(db, user, [row])[0]


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped.lower()}%"


def listing(db: Session, user: User, *, q: str = "", origin: str | None = None, track_id: uuid.UUID | None = None,
            limit: int = 30, cursor: str | None = None) -> tuple[list[Found], str | None]:  # fmt: skip
    """(timelines, cursor of the next page), the one changed last first. ``origin``: ``mine`` or ``shared``."""
    where = [visible(user)]
    if origin == "mine":
        where.append(T.user_id == user.id)
    elif origin == "shared":
        where.append(T.user_id != user.id)
    if track_id is not None:
        where.append(T.track_id == track_id)
    if q.strip():
        words = (T.name, T.recording["title"].astext, T.recording["artist"].astext)
        where.append(or_(*(func.lower(cast(w, String)).like(_like(q.strip()), escape="\\") for w in words)))
    if cursor:
        when, last = decode_cursor(cursor, 2)
        try:
            place = (datetime.fromisoformat(str(when)), uuid.UUID(str(last)))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
        where.append(or_(T.updated_at < place[0], and_(T.updated_at == place[0], T.id < place[1])))
    rows = list(
        db.scalars(select(T).where(*where).order_by(T.updated_at.desc(), T.id.desc()).limit(limit + 1))
    )
    more = len(rows) > limit
    rows = rows[:limit]
    following = encode_cursor([rows[-1].updated_at.isoformat(), str(rows[-1].id)]) if more else None
    return _with_songs(db, user, rows), following


# --- which one plays ------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Playable:
    """The timelines there are for one song. ``plays``: the one that runs by itself."""

    track_id: uuid.UUID
    plays: uuid.UUID | None = None
    timelines: list[Found] = field(default_factory=list)


def _songs(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, tuple[Track, dict[str, Any]]]:
    """The songs this person can play, each with what tells its recording."""
    stmt = select(Track, AudioFile.content_hash).outerjoin(
        AudioFile, AudioFile.id == Track.primary_audio_file_id
    )
    found = {}
    for track, digest in db.execute(
        stmt.where(in_values(Track.id, ids), Track.deleted_at.is_(None))
    ).unique():
        known = {"duration_ms": track.duration_ms, "isrc": track.isrc.upper() if track.isrc else None,
                 "mbid": str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None,
                 "sha256": digest.hex() if digest else None}  # fmt: skip
        found[track.id] = (track, known)
    return found


def for_tracks(db: Session, user: User, ids: Sequence[uuid.UUID]) -> list[Playable]:
    """For each song (at most :data:`MAX_TRACKS`, in the order asked; those this person can't see are left out) the timelines
    of its recording: their own first, then shared ones, the newest first."""
    wanted = list(dict.fromkeys(ids))[:MAX_TRACKS]
    songs = _songs(db, wanted)
    if not songs:
        return []
    names: dict[str, set[str]] = {k: {str(known[k]) for _, known in songs.values() if known[k]} for k in ("isrc", "mbid", "sha256")}  # fmt: skip
    same = [T.track_id.in_(list(songs)), *(T.recording[k].astext.in_(v) for k, v in names.items() if v)]
    stmt = select(T).where(or_(*same), or_(T.user_id == user.id, T.visibility == "server"))
    order = (T.user_id != user.id, T.enabled.desc(), T.updated_at.desc(), T.id)
    rows = list(db.scalars(stmt.options(defer(T.document)).order_by(*order).limit(500)))
    owners = {f.row.id: f.owner for f in _with_songs(db, user, rows)}
    out = []
    for track_id in wanted:
        if track_id not in songs:
            continue
        track, known = songs[track_id]
        # seen as belonging to the song that was asked for: linked to it, or the same recording under another id
        mine = [r for r in rows if r.track_id == track_id or recordings.same(r.recording or {}, known)]
        found = [Found(r, track, owners[r.id]) for r in mine]
        playing = [f for f in found if f.row.user_id == user.id and f.row.enabled and not f.needs_check]
        playing.sort(
            key=lambda f: f.row.track_id != track_id
        )  # one made for this very track before all others
        out.append(Playable(track_id, playing[0].row.id if playing else None, found))
    return out


# --- making and changing ----------------------------------------------------------------------------------------------------


def _track(db: Session, track_id: uuid.UUID) -> Track:
    """A song named in a body."""
    from sonara.services.library import browse

    try:
        return browse.get_track(db, track_id)
    except NotFound as exc:
        raise ValidationFailed({"track_id": ["there is no such song"]}) from exc


def _told(db: Session, row: VisualizerTimeline) -> None:
    presets.told(db, row.user_id, "timelines", timeline_id=str(row.id), version=row.version)


def _add(db: Session, user: User, row: VisualizerTimeline) -> VisualizerTimeline:
    presets.lock_person(db, user.id)
    have = db.scalar(select(func.count()).select_from(T).where(T.user_id == user.id)) or 0
    if have >= MAX_TIMELINES:
        raise Conflict(f"You can keep {MAX_TIMELINES} timelines. Delete one you no longer need.",
                       details={"limit": MAX_TIMELINES})  # fmt: skip
    db.add(row)
    db.flush()
    _told(db, row)
    return row


def _named(document: dict[str, Any], name: str | None) -> dict[str, Any]:
    """The document under another name, checked with the rest of it."""
    if name is None:
        return document
    meta = document.get("meta")
    return {**document, "meta": {**(meta if isinstance(meta, dict) else {}), "name": name}}


def _fill(row: VisualizerTimeline, checked: documents.Checked) -> None:
    row.document, row.name = checked.document, checked.name


def preset_names(db: Session, user: User, document: Mapping[str, Any]) -> dict[str, str | None]:
    """The presets a timeline names, and what they're called (None: this person can't see it, or it's gone)."""
    named = documents.preset_refs(document)
    known = presets.brief(db, user, named)
    return {ref: known[ref].name if ref in known else None for ref in named}


def _unseen(db: Session, user: User, row: VisualizerTimeline) -> list[Note]:
    """What its owner should know about its presets: those that are gone, and those others can't see while it's shared."""
    names = preset_names(db, user, row.document)
    notes = [Note("tracks", "missing_preset", "It names a preset that isn't there any more: nothing changes at that place.")
             for name in names.values() if name is None][:1]  # fmt: skip
    ids = [i for i in map(refs.preset_id, names) if i is not None]
    if row.visibility == "server" and ids:
        private = db.scalars(select(VisualizerPreset.name).where(
            in_values(VisualizerPreset.id, ids), VisualizerPreset.visibility != "server", VisualizerPreset.user_id == user.id))  # fmt: skip
        notes += [Note("tracks", "private_preset", f"Others can't see your preset “{name}”: share it too, or it's skipped for them.")
                  for name in private]  # fmt: skip
    return notes


def create(db: Session, user: User, track_id: uuid.UUID, *, document: dict[str, Any] | None = None, name: str | None = None,
           enabled: bool = True, visibility: str = "private") -> tuple[Found, list[Note]]:  # fmt: skip
    """A new timeline for a song; without a document an empty one named like the song."""
    track = _track(db, track_id)
    given = document if document is not None else documents.empty(track.title)
    checked = documents.check(_named(given, name), name=track.title[:100])
    row = T(user_id=user.id, track_id=track.id, recording=recordings.identity(db, track), origin="own", enabled=enabled,
            visibility=visibility)  # fmt: skip
    _fill(row, checked)
    _add(db, user, row)
    return Found(row, track), [*checked.notes, *_unseen(db, user, row)]


def _own(db: Session, user: User, timeline_id: uuid.UUID) -> VisualizerTimeline:
    """The person's own, locked. Conflict for a shared one: it can be copied."""
    row = get(db, user, timeline_id).row
    if row.user_id != user.id:
        raise Conflict(NOT_YOURS, details={"reason": "not_yours"})
    db.refresh(row, with_for_update=True)
    return row


def _has_times(document: Mapping[str, Any]) -> bool:
    return bool(document.get("markers")) or any(t.get("keys") for t in document.get("tracks") or ())


def _link(db: Session, row: VisualizerTimeline, track: Track) -> None:
    """Somebody says which song it's for. When that one has another length than what it was made for, the old length stays
    beside it until they looked at the timing: it says by how much the times are off."""
    off = recordings.off(row.recording, track)
    fits = not _has_times(row.document) or (off is not None and abs(off) <= TIMING_MS)
    row.track_id = track.id
    row.needs_check = not fits
    if fits:
        row.recording = recordings.identity(db, track)


def update(db: Session, user: User, timeline_id: uuid.UUID, *, version: int, document: dict[str, Any] | None = None,
           name: str | None = None, enabled: bool | None = None, visibility: str | None = None,
           track_id: uuid.UUID | None = None, timing_checked: bool = False) -> tuple[Found, list[Note]]:  # fmt: skip
    """Change what is given. ``version``: the one it was made from. ``track_id``: another song it's for. ``timing_checked``:
    the person looked, the times fit the song as it is now."""
    row = _own(db, user, timeline_id)
    if row.version != version:
        raise Conflict(CHANGED, details={"current_version": row.version, "reason": "version"})
    notes: list[Note] = []
    if document is not None or name is not None:
        before = row.document
        checked = documents.check(_named(document if document is not None else before, name), name=row.name)
        _fill(row, checked)
        notes += checked.notes
        parts = ("markers", "tracks")
        if row.ref is not None and any(before.get(k) != row.document[k] for k in parts):
            row.ref, row.ref_version, row.origin = None, None, "copy"
            notes.append(Note("", "detached", "You changed what is in it, so it's yours now: updates of the package leave it alone."))  # fmt: skip
    if track_id is not None:
        _link(db, row, _track(db, track_id))
    if timing_checked:
        if row.track_id is None:
            raise ValidationFailed({"timing_checked": ["it isn't linked to a song: choose one first"]})
        row.recording = recordings.identity(db, _track(db, row.track_id))
        row.needs_check = False
    if enabled is not None:
        row.enabled = enabled
    if visibility is not None:
        row.visibility = visibility
    row.version += 1
    db.flush()
    db.refresh(row)
    _told(db, row)
    return _with_songs(db, user, [row])[0], [*notes, *_unseen(db, user, row)]


def delete(db: Session, user: User, timeline_id: uuid.UUID) -> None:
    row = _own(db, user, timeline_id)
    db.delete(row)
    db.flush()
    presets.told(db, user.id, "timelines", timeline_id=str(timeline_id))


def copy(db: Session, user: User, timeline_id: uuid.UUID, *, name: str | None = None) -> Found:
    """The person's own copy of one they can see. Its presets are named as they are: one they can't see is skipped."""
    found = get(db, user, timeline_id)
    row = found.row
    if name is None:
        most = catalog.catalog().limits["name"]
        name = f"{row.name[: most - 7].rstrip()} (copy)" if row.user_id == user.id else row.name
    checked = documents.check(_named(deepcopy(row.document), name))
    made = T(user_id=user.id, track_id=row.track_id, recording=dict(row.recording), origin="copy",
             needs_check=row.needs_check, enabled=row.user_id != user.id)  # fmt: skip
    _fill(made, checked)
    _add(db, user, made)
    return Found(made, found.track)


# --- files ----------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class File:
    name: str
    data: bytes


def export(db: Session, user: User, timeline_id: uuid.UUID) -> File:
    """A timeline as a file: its document, what tells the recording, and the names of its presets (they aren't in it). No
    lyrics, no sound, and nothing about the person."""
    found = get(db, user, timeline_id)
    document = found.document
    sha = found.row.recording.get("sha256")
    if sha:
        document["recording"]["sha256"] = sha
    names = {
        ref: {"name": name} for ref, name in preset_names(db, user, document).items() if name is not None
    }
    if names:
        document["presets"] = names
    plain = re.sub(r"[^a-z0-9]+", "-", fold(found.row.name)).strip("-")[:60].strip("-") or "timeline"
    text = json.dumps(document, ensure_ascii=False, indent=2)
    return File(f"{plain}.sonara-timeline.json", (text + "\n").encode())


@dataclass(slots=True)
class Imported:
    found: Found
    match: recordings.Match
    notes: list[Note]


def _presets_here(
    db: Session, user: User, raw: Mapping[str, Any], checked: documents.Checked
) -> documents.Checked:
    """A file's presets as this person has them: a built-in one there is, or one of a row they can see. One from another
    server is found by its name when there is exactly one; else its keys go, and a note says so."""
    said = raw.get("presets")
    labels = said if isinstance(said, dict) else {}
    document, notes = checked.document, list(checked.notes)
    gone: list[str] = []
    for ref, here in preset_names(db, user, document).items():
        if here is not None:
            continue
        label = labels.get(ref)
        name = label.get("name") if isinstance(label, dict) else None
        name = " ".join(name.split())[:100] if isinstance(name, str) else ""
        rows = db.scalars(select(VisualizerPreset.id).where(presets.visible(user), VisualizerPreset.name == name).limit(2)).all() if name else []  # fmt: skip
        if len(rows) == 1:
            document = _renamed(document, ref, refs.to_row(rows[0]))
            notes.append(Note("tracks", "preset_by_name", f"It uses your preset “{name}”, which has the same name as the one it was made with."))  # fmt: skip
        else:
            gone.append(ref)
            what = f"“{name}”" if name else ref
            notes.append(Note("tracks", "missing_preset", f"The preset {what} isn't here, so its places were left out."))  # fmt: skip
    return documents.Checked(documents.without_presets(document, gone), notes)


def _renamed(document: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    """The document with one preset in the place of another."""
    return {**document, "tracks": [
        {**t, "keys": [{**k, "value": new} if k["value"] == old else k for k in t["keys"]]} if t["target"] == "preset" else t
        for t in document["tracks"]
    ]}  # fmt: skip


def import_file(db: Session, user: User, raw: dict[str, Any], *, track_id: uuid.UUID | None = None,
                name: str | None = None) -> Imported:  # fmt: skip
    """Keep a file as a timeline of this person, linked to the song it was made for when that is here. ``track_id``: they say
    which one it is."""
    said = documents.claimed(raw)
    checked = documents.check(_named(raw, name), name=said.title[:100] or "Untitled")
    checked = _presets_here(db, user, raw, checked)
    row = T(user_id=user.id, recording=recordings.of_claim(said), origin="import")
    _fill(row, checked)
    if track_id is not None:
        track = _track(db, track_id)
        _link(db, row, track)
        match = recordings.Match("check" if row.needs_check else "linked", track)
    else:
        match = recordings.find(db, said)
        _take(db, row, match)
    _add(db, user, row)
    return Imported(Found(row, match.track), match, checked.notes)


def _take(db: Session, row: VisualizerTimeline, match: recordings.Match) -> None:
    """The song that was found for it. A sure one is the recording from now on; a doubtful one is only looked at."""
    row.track_id = match.track.id if match.track is not None else None
    row.needs_check = match.state == "check"
    if match.state == "linked" and match.track is not None:
        row.recording = recordings.identity(db, match.track)


# --- proposals from the stored analysis -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Proposal:
    """A marker the server worked out from the sound: always ``estimated``, never a verse or a chorus."""

    marker: dict[str, Any]
    confidence: float
    energy: float


_KINDS = {"section": ("section", "Section {n}"), "quiet": ("quiet", "Quiet part"), "rise": ("energy", "Gets louder"),
          "drop": ("drop", "Drop")}  # fmt: skip


def proposals(db: Session, user: User, track_id: uuid.UUID) -> tuple[envelope.Answer, list[Proposal]]:
    """Markers for the parts of a song, from its stored analysis (made now when there is none: ``Answer.stored`` is None
    then, and the event says when to ask again)."""
    from sonara.services.library import browse

    answer = envelope.request(db, user, browse.get_track(db, track_id))
    if answer.stored is None:
        return answer, []
    out, count = [], 0
    for index, part in enumerate(answer.stored.head["sections"], start=1):
        kind, label = _KINDS.get(part["kind"], _KINDS["section"])
        count += kind == "section"
        marker = {"id": f"estimated-{index}", "time": part["start"], "end": part["end"], "kind": kind,
                  "label": label.format(n=count), "basis": "estimated"}  # fmt: skip
        out.append(Proposal(marker, part["confidence"], part["energy"]))
    return answer, out


# --- packages ---------------------------------------------------------------------------------------------------------------


def _published(content: dict[str, Any]) -> tuple[documents.Checked, documents.Claimed]:
    at = "template.content"
    checked, said = documents.check(content, at=at), documents.claimed(content)
    problems: dict[str, list[str]] = {}
    if said.nothing:
        problems[f"{at}.recording"] = [
            "has to say which recording it's for: title and artist, ISRC or MusicBrainz id"
        ]
    if any(refs.preset_id(ref) for ref in documents.preset_refs(checked.document)):
        problems[f"{at}.tracks"] = ["can only name presets that come with Sonara (builtin:…): others aren't on other servers"]  # fmt: skip
    if problems:
        raise ValidationFailed(problems)
    return checked, said


def check_package(content: dict[str, Any]) -> None:
    """ValidationFailed for a published timeline this server doesn't take."""
    _published(content)


def facts(content: dict[str, Any]) -> dict[str, Any]:
    """What somebody wants to know before installing one."""
    checked, said = _published(content)
    document = checked.document
    return {"flashing": documents.flashing(document), "motion": "still", "requirements": {},
            "recording": {k: v for k, v in _recording(recordings.of_claim(said)).items() if k in ("title", "artist", "duration")},
            "markers": len(document["markers"]), "tracks": len(document["tracks"])}  # fmt: skip


def install_package(db: Session, user: User, content: dict[str, Any], package: templates.Package, *,
                    origin: str = "template") -> dict[str, Any]:  # fmt: skip
    """The person's row of a package, new or refreshed. The name it has here and a song they linked by hand stay."""
    checked, said = _published(content)
    match = recordings.find(db, said)
    presets.lock_person(db, user.id)
    stmt = select(T).where(T.user_id == user.id, T.ref == package.ref).with_for_update()
    row = db.scalar(stmt.execution_options(populate_existing=True))
    checked.document["meta"]["name"] = package.name if row is None else row.name
    if row is None:
        row = T(user_id=user.id, recording=recordings.of_claim(said), origin=origin, ref=package.ref,
                ref_version=package.version)  # fmt: skip
        _fill(row, checked)
        _take(db, row, match)
        _add(db, user, row)
    else:
        _fill(row, checked)
        chosen = db.get(Track, row.track_id) if row.track_id is not None else None
        row.recording = recordings.of_claim(said)
        if chosen is None or match.state == "linked":
            _take(db, row, match)
        else:
            _link(db, row, chosen)
        row.origin, row.ref_version = origin, package.version
        row.version += 1
        db.flush()
        _told(db, row)
    return {"timeline_id": str(row.id), "name": row.name, "track_id": str(row.track_id) if row.track_id else None,
            "needs_check": row.needs_check}  # fmt: skip


def installed(db: Session, user: User, packages: Collection[str] | None = None) -> list[VisualizerTimeline]:
    """The person's rows of packages (of ``packages`` only)."""
    where: list[ColumnElement[bool]] = [T.user_id == user.id, T.ref.is_not(None)]
    if packages is not None:
        where.append(T.ref.in_(packages))
    return list(db.scalars(select(T).where(*where).order_by(T.name, T.id)))


def remove_package(db: Session, user: User, package_id: str) -> int:
    """Take away what a package installed. One the person changed is their own by now and stays."""
    rows: Iterable[VisualizerTimeline] = installed(db, user, [package_id])
    ids = [row.id for row in rows]
    for ident in ids:
        delete(db, user, ident)
    return len(ids)


def _listed(db: Session, user: User) -> list[templates.Installed]:
    # ``changed`` stays false: a timeline the person changed is theirs and no longer the package's (``detached``).
    return [templates.Installed(row.ref, row.ref_version, "visualizer_timeline", row.name, {"timeline_id": str(row.id)})
            for row in installed(db, user) if row.ref]  # fmt: skip


templates.register("visualizer_timeline", check=check_package, install=install_package, facts=facts, installed=_listed,
                   remove=remove_package)  # fmt: skip
