"""A Blend's playlists as people see them, now and from before (decisions §7.5, §5.2; builder BG).

:func:`view` shows a list of entries to one person: what they may see (``items.resolve``), with another recording they can
play in place of one they can't (``substitute`` says so), and who got which part (:func:`shares`). Saving a playlist keeps
it as it is (:func:`save`) or copies it into an ordinary playlist (:func:`save_playlist`), as that person sees it.

Every answer is made when it's read: names, reasons and tracks follow the switches and restrictions of this moment, also
for playlists from long ago.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import (
    Blend,
    BlendEntry,
    BlendMember,
    BlendSnapshot,
    ExternalRecording,
    Playlist,
    RecordingRelationship,
    Track,
    User,
)
from sonara.services import playlists
from sonara.services.blend import config, generate, items, naming, reconstruct, registry, signals, voting
from sonara.services.blend.generate_facts import Catalog
from sonara.services.blend.generate_filters import Filters
from sonara.services.blend.naming import People
from sonara.services.timemachine import identity, keys
from sonara.services.versions import prefs as version_prefs

__all__ = [
    "View",
    "changes",
    "entries",
    "equivalents",
    "get",
    "head",
    "playable",
    "previous",
    "save",
    "save_playlist",
    "shares",
    "view",
]

MAX_SAVED = 100  # playlists people marked to keep, per Blend
SUBSTITUTES = {
    "same": "The same recording from another release, because you can't play the one in this Blend",
    "version": "Another version of this song, because you can't play the one in this Blend",
}


@dataclass
class View:
    """``hidden``: tracks this person may not see; ``skipped``: ones they can't play, where the Blend leaves them out."""

    items: list[dict[str, Any]] = field(default_factory=list)
    hidden: int = 0
    skipped: int = 0

    def out(self) -> dict[str, Any]:
        warnings = [registry.warning("restricted_hidden")] if self.hidden else []
        return {"items": self.items, "hidden": self.hidden, "skipped": self.skipped, "warnings": warnings}


def get(db: Session, blend: Blend, snapshot_id: uuid.UUID) -> BlendSnapshot:
    """One of this Blend's playlists (NotFound otherwise)."""
    snapshot = db.get(BlendSnapshot, snapshot_id)
    if snapshot is None or snapshot.blend_id != blend.id:
        raise NotFound("This playlist doesn't exist anymore.")
    return snapshot


def entries(db: Session, snapshot_id: uuid.UUID) -> list[BlendEntry]:
    """The entries of any playlist as it ended (without what was taken out of it by hand)."""
    return list(
        db.scalars(
            select(BlendEntry)
            .where(BlendEntry.snapshot_id == snapshot_id, BlendEntry.removed_at.is_(None))
            .order_by(BlendEntry.position, BlendEntry.id)
        )
    )


def previous(db: Session, snapshot: BlendSnapshot) -> BlendSnapshot | None:
    """The playlist the Blend had before this one."""
    if snapshot.current_from is None:
        return None
    return db.scalar(
        select(BlendSnapshot)
        .where(
            BlendSnapshot.blend_id == snapshot.blend_id, BlendSnapshot.current_from < snapshot.current_from
        )
        .order_by(BlendSnapshot.current_from.desc())
        .limit(1)
    )


# --- what one person sees ---------------------------------------------------------------------------------------------


def view(
    db: Session,
    viewer: User,
    blend: Blend,
    rows: Iterable[BlendEntry | items.EntryRow],
    *,
    people: People | None = None,
    since: Any = None,
    unplayable: Literal["reference", "skip"] = "reference",
) -> View:
    """These entries for ``viewer``. ``since``: tracks added from then on are marked ``new``. ``unplayable="skip"``: leave
    out what they can't play (Blends where everyone sees what they can play)."""
    asked = [r if isinstance(r, items.EntryRow) else items.EntryRow.of(r) for r in rows]
    people = people if people is not None else naming.people(db, blend, viewer)
    found = items.resolve(db, viewer, blend, asked, people=people)
    missing = {i.index: i.key for i in found.items if not i.playable}
    other = equivalents(db, viewer, blend, missing.values())
    instead = [(index, other[key]) for index, key in missing.items() if key in other]
    swapped = items.resolve(
        db, viewer, blend, [replace(asked[index], key=f"t:{track_id}") for index, (track_id, _) in instead],
        people=people,
    )  # fmt: skip
    better = {instead[i.index][0]: (i, instead[i.index][1][1]) for i in swapped.items if i.playable}
    out = View(hidden=found.hidden)
    for item in found.items:
        substitute = None
        shown = item
        if item.index in better:
            shown, kind = better[item.index]
            substitute = {"kind": kind, "label": SUBSTITUTES[kind]}
        if not shown.playable and unplayable == "skip":
            out.skipped += 1
            continue
        row = asked[item.index]
        out.items.append({
            **shown.out(),
            "key": item.key,  # what people vote on stays the recording in the Blend
            "substitute": substitute,
            "new": bool(since is not None and row.added_at is not None and row.added_at >= since),
        })  # fmt: skip
    return out


def equivalents(
    db: Session, viewer: User, blend: Blend, wanted: Iterable[str]
) -> dict[str, tuple[uuid.UUID, str]]:
    """For recordings the viewer may see but can't play: a library track they can play that is the same recording
    (``same``: MusicBrainz recording or ISRC) or a confirmed version of the same song (``version``), the one that suits
    their own version preferences best. Never one the Blend excludes."""
    asked = list(dict.fromkeys(wanted))
    tracks = {i: key for key in asked if (i := keys.track_id(key)) is not None}
    outside = {i: key for key in asked if (i := keys.external_id(key)) is not None}
    if not tracks and not outside:
        return {}
    same: dict[uuid.UUID, set[str]] = defaultdict(set)  # candidate → keys
    version: dict[uuid.UUID, set[str]] = defaultdict(set)
    table = Track.__table__
    ids: dict[str, set[str]] = defaultdict(set)  # identifier → keys
    for row in db.execute(
        select(table.c.id, table.c.isrc, table.c.musicbrainz_recording_id).where(
            in_values(table.c.id, list(tracks))
        )
    ):
        _identified(ids, tracks[row.id], row.isrc, row.musicbrainz_recording_id)
    for ext in db.scalars(select(ExternalRecording).where(in_values(ExternalRecording.id, list(outside)))):
        _identified(ids, outside[ext.id], ext.isrc, ext.musicbrainz_recording_id)
    isrcs = [i[5:] for i in ids if i.startswith("isrc:")]
    mbids = [uuid.UUID(i[3:]) for i in ids if i.startswith("mb:")]
    matches: list[tuple[Any, list[Any], str]] = [
        (table.c.isrc, isrcs, "isrc:"),
        (table.c.musicbrainz_recording_id, mbids, "mb:"),
    ]
    for column, values, prefix in matches:
        if values:
            for track_id, value in db.execute(select(table.c.id, column).where(column.in_(values))):
                same[track_id] |= ids[f"{prefix}{value}"]
    works: dict[uuid.UUID, set[str]] = defaultdict(set)
    confirmed = (RecordingRelationship.kind == "recording_of", RecordingRelationship.status == "confirmed")
    for work_id, track_id in db.execute(
        select(RecordingRelationship.composition_id, RecordingRelationship.track_id).where(
            *confirmed, in_values(RecordingRelationship.track_id, list(tracks))
        )
    ):
        if work_id is not None and track_id is not None:
            works[work_id].add(tracks[track_id])
    if works:
        for work_id, track_id in db.execute(
            select(RecordingRelationship.composition_id, RecordingRelationship.track_id).where(
                *confirmed, RecordingRelationship.composition_id.in_(list(works))
            )
        ):
            if work_id is not None and track_id is not None:
                version[track_id] |= works[work_id]
    info = identity.library_info(db, viewer, [*same, *version])
    can = [i for i, track in info.items() if track.visible and track.playable]
    if not can:
        return {}
    catalog = Catalog(db, sound=False)
    catalog.load(f"t:{i}" for i in can)
    allowed = Filters(config.load(blend).rules, voting.blocked(db, blend), utcnow())
    mine = version_prefs.load(db, viewer)
    best: dict[str, tuple[tuple[Any, ...], uuid.UUID, str]] = {}
    for track_id in can:
        facts = catalog.get(f"t:{track_id}")
        if facts is None or allowed.content(facts) is not None:
            continue
        rank = mine.rank(facts.versions, facts.explicit)
        for kind, order, offered in (("same", 0, same), ("version", 1, version)):
            for key in offered.get(track_id, ()):
                if tracks.get(track_id) == key or (kind == "version" and rank[0] >= 99):
                    continue
                offer = ((order, *rank, str(track_id)), track_id, kind)
                if key not in best or offer[0] < best[key][0]:
                    best[key] = offer
    return {key: (track_id, kind) for key, (_, track_id, kind) in best.items()}


def _identified(ids: dict[str, set[str]], key: str, isrc: str | None, mbid: uuid.UUID | None) -> None:
    if isrc:
        ids[f"isrc:{isrc}"].add(key)
    if mbid:
        ids[f"mb:{mbid}"].add(key)


def playable(db: Session, blend: Blend, viewer: User, rows: Iterable[BlendEntry]) -> list[uuid.UUID]:
    """The library tracks ``viewer`` can play of these entries, in order, each once (what their kept copy holds)."""
    nobody = naming.people(db, blend, viewer, names=False)  # (no reasons are read from it)
    plain = [replace(items.EntryRow.of(r), reason=None) for r in rows]
    shown = view(db, viewer, blend, plain, people=nobody, unplayable="skip")
    return list(dict.fromkeys(uuid.UUID(i["track"]["id"]) for i in shown.items if i["track"] is not None))


# --- who got which part -----------------------------------------------------------------------------------------------


def shares(participants: Iterable[Mapping[str, Any]] | None, people: People) -> dict[str, Any]:
    """``{people: [{member_id, name, color, you, share, weight}], hidden}``: the part of the generated tracks that was
    for each person, in whole percent, for those who show their statistics and their name (and the viewer). ``hidden``:
    how many aren't shown. With one person missing the rest would give their part away, so then nobody is shown."""
    shown: list[dict[str, Any]] = []
    hidden = 0
    for row in participants or []:
        if row.get("share") is None:
            continue
        member_id = _uuid(row.get("member_id"))
        person = people.present.get(member_id) if member_id is not None else None
        if person is None or not (person.you or (person.name and "statistics" in person.sharing)):
            hidden += 1
            continue
        shown.append({
            "member_id": str(person.member_id),
            "name": "You" if person.you else person.name,
            "color": person.color,
            "you": person.you,
            "share": round(100 * float(row["share"])),
            "weight": round(100 * float(row.get("weight") or 0)),
        })  # fmt: skip
    if hidden == 1:
        hidden += len(shown)
        shown = []
    return {"people": sorted(shown, key=lambda p: (not p["you"], -p["share"], p["name"])), "hidden": hidden}


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


# --- what is told about a playlist ------------------------------------------------------------------------------------


def head(blend: Blend, snapshot: BlendSnapshot) -> dict[str, Any]:
    """A playlist in a list: when it was made, why, and how big it is. Counts that could tell what someone can't see
    (hidden or blocked tracks) aren't kept at all."""
    counts = snapshot.counts or {}
    mode = str((snapshot.config or {}).get("mode") or "")
    return {
        "id": str(snapshot.id),
        "number": snapshot.number,
        "kind": snapshot.kind,
        "title": snapshot.title,
        "trigger": snapshot.trigger,
        "trigger_label": registry.TRIGGER_LABELS.get(snapshot.trigger),
        "mode": mode or None,
        "weighting": (snapshot.config or {}).get("weighting"),
        "created_at": utc_iso(snapshot.created_at),
        "current": snapshot.id == blend.current_snapshot_id,
        "current_from": utc_iso(snapshot.current_from),
        "current_to": utc_iso(snapshot.current_to),
        "keep": snapshot.keep,
        "period": snapshot.period,
        "coverage": reconstruct.coverage_out(snapshot),
        "tracks": counts.get("tracks", 0),
        "new": counts.get("new"),
        "left": counts.get("left"),
        "duration_ms": counts.get("duration_ms"),
        "warnings": _warnings(snapshot),
    }


def _warnings(snapshot: BlendSnapshot) -> list[dict[str, str]]:
    out = []
    for stored in snapshot.warnings or []:
        try:
            out.append(registry.warning(str(stored.get("code"))))
        except ValueError:
            continue  # a code this version doesn't know
    return out


def changes(
    db: Session, viewer: User, blend: Blend, snapshot: BlendSnapshot, *, people: People
) -> dict[str, Any]:
    """What this playlist changed against the one before it: ``{previous, added, left}`` (both lists as the viewer may
    see them; ``previous`` null: there was none, or it isn't kept anymore)."""
    before = previous(db, snapshot)
    now = entries(db, snapshot.id)
    earlier = entries(db, before.id) if before is not None else []
    here, there = {e.recording_key for e in now}, {e.recording_key for e in earlier}
    added = [e for e in now if e.recording_key not in there] if before is not None else []
    left = [e for e in earlier if e.recording_key not in here]
    return {
        "previous": head(blend, before) if before is not None else None,
        "added": view(db, viewer, blend, added, people=people).out(),
        "left": view(db, viewer, blend, left, people=people).out(),
    }


# --- saving -------------------------------------------------------------------------------------------------------------


def save(
    db: Session, blend: Blend, *, title: str | None, snapshot: BlendSnapshot | None = None,
    actor: User | None = None,
) -> BlendSnapshot:  # fmt: skip
    """Keep a playlist for good (the Blend's row is locked). The current one is copied as it is at this moment, since it
    goes on changing; an older one is marked to be kept. Conflict without a playlist or beyond :data:`MAX_SAVED`."""
    title = (title or "").strip()[:200] or None
    if snapshot is None or snapshot.id == blend.current_snapshot_id:
        snapshot = db.get(BlendSnapshot, blend.current_snapshot_id) if blend.current_snapshot_id else None
        if snapshot is None:
            raise Conflict("This Blend has no playlist to save yet.")
        _room(db, blend)
        return _copy(db, blend, snapshot, title, actor)
    if not snapshot.keep:
        _room(db, blend)
    snapshot.keep, snapshot.title = True, title or snapshot.title
    db.flush()
    return snapshot


def _room(db: Session, blend: Blend) -> None:
    kept = db.scalar(
        select(func.count(BlendSnapshot.id)).where(
            BlendSnapshot.blend_id == blend.id, BlendSnapshot.keep.is_(True)
        )
    )
    if (kept or 0) >= MAX_SAVED:
        raise Conflict(f"A Blend keeps at most {MAX_SAVED} saved playlists. Delete one first.")


def _copy(
    db: Session, blend: Blend, source: BlendSnapshot, title: str | None, actor: User | None
) -> BlendSnapshot:
    rows = entries(db, source.id)
    copy = BlendSnapshot(
        blend_id=blend.id, number=generate.next_number(db, blend.id), kind="saved", title=title, trigger=source.trigger,
        config=source.config, seed=source.seed, algorithm_version=source.algorithm_version,
        participants=source.participants, coverage=source.coverage,
        counts={**(source.counts or {}), "tracks": len(rows), "duration_ms": sum(r.duration_ms or 0 for r in rows),
                "copied_from": str(source.id)},
        warnings=source.warnings, keep=True, created_at=utcnow(),
    )  # fmt: skip
    db.add(copy)
    db.flush()
    for position, row in enumerate(rows):
        db.add(
            BlendEntry(
                snapshot_id=copy.id, position=position, section=row.section, pinned=row.pinned, reason=row.reason,
                sources=row.sources, first_added_at=row.first_added_at, recording_key=row.recording_key,
                track_id=row.track_id, external_recording_id=row.external_recording_id, title=row.title,
                artist=row.artist, album=row.album, duration_ms=row.duration_ms,
            )
        )  # fmt: skip
    db.flush()
    signals.send(
        db, blend, "snapshot_created", snapshot_id=copy.id, kind="saved", actor_id=actor.id if actor else None
    )
    return copy


def save_playlist(
    db: Session, user: User, blend: Blend, snapshot: BlendSnapshot, *, name: str | None = None
) -> dict[str, Any]:
    """Copy a playlist into an ordinary private playlist of ``user``, as they see it: order kept, an empty slot for each
    recording outside the library (it fills when that arrives), what can't be placed listed. ``{playlist_id, name, added,
    substituted, unmatched, skipped: [{title, artist, reason}], hidden}``. It never changes with the Blend."""
    seen = view(db, user, blend, entries(db, snapshot.id))
    placed: list[playlists.BulkEntry] = []
    skipped: list[dict[str, Any]] = []
    added = unmatched = substituted = 0
    known = _known(db, [i["key"] for i in seen.items])
    for item in seen.items:
        track, reference = item["track"], item["reference"] or {}
        if track is not None:
            placed.append(playlists.BulkEntry(track_id=uuid.UUID(track["id"])))
            added += 1
            substituted += item["substitute"] is not None
            continue
        title, artist = reference.get("title"), reference.get("artist")
        external_id = keys.external_id(item["key"])
        if external_id in known and external_id is not None:
            placed.append(playlists.BulkEntry(track_id=None, title=title, artist=artist,
                                              external_recording_id=external_id))  # fmt: skip
            unmatched += 1
        else:
            skipped.append({"title": title, "artist": artist, "reason": "not_in_library"})
    playlist = _new_playlist(db, user, blend, snapshot, name, placed)
    return {"playlist_id": str(playlist.id), "name": playlist.name, "added": added, "substituted": substituted,
            "unmatched": unmatched, "skipped": skipped, "hidden": seen.hidden}  # fmt: skip


def _known(db: Session, wanted: Collection[str]) -> set[uuid.UUID]:
    ids = [i for key in wanted if (i := keys.external_id(key)) is not None]
    if not ids:
        return set()
    return set(db.scalars(select(ExternalRecording.id).where(in_values(ExternalRecording.id, ids))))


def _new_playlist(
    db: Session, user: User, blend: Blend, snapshot: BlendSnapshot, name: str | None,
    placed: Sequence[playlists.BulkEntry],
) -> Playlist:  # fmt: skip
    day = snapshot.created_at.date().isoformat()
    playlist = playlists.create_playlist(
        db, user, name=(name or snapshot.title or blend.name)[:200],
        description=f"Saved from the Blend {blend.name[:200]} (playlist of {day}).",
    )  # fmt: skip
    if placed:
        playlists.bulk_add_entries(db, playlist, list(placed)[: playlists.MAX_ENTRIES], added_by_id=user.id)
        details: dict[str, object] = {"count": len(placed), "source": "blend"}
        playlists.record_activity(db, playlist, user, "tracks_added", details)
    playlists._recount(db, playlist)
    db.flush()
    return playlist


def votes(states: Mapping[str, voting.VoteState], key: str) -> dict[str, Any]:
    """How a recording stands, in totals (never who)."""
    state = states.get(key) or voting.VoteState()
    return {"state": state.state, "likes": state.likes + state.loves, "dislikes": state.dislikes,
            "eligible": state.eligible}  # fmt: skip


def member(db: Session, blend: Blend, user: User) -> BlendMember:
    """The person's own membership, locked after the Blend's row."""
    row = db.scalar(
        select(BlendMember)
        .where(BlendMember.blend_id == blend.id, BlendMember.user_id == user.id, BlendMember.status == "active")
        .with_for_update()
        .execution_options(populate_existing=True)
    )  # fmt: skip
    if row is None:
        raise NotFound("This Blend doesn't exist or you're not in it.")
    return row
