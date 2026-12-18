"""Read views over recording relationships: a track's other versions, an artist's version sections, and
composition-level listening statistics."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Composition,
    ListeningEvent,
    RecordingArtistCredit,
    RecordingRelationship,
    RecordingVersionAssignment,
    Track,
    TrackArtist,
    User,
)
from sonara.services.versions import service


@dataclass(slots=True)
class VersionEntry:
    track: Track
    types: list[str]
    relation: str  # original | version | derived_from | derivative
    status: str  # confirmed | suggested
    relationship_id: uuid.UUID | None = None
    confidence: float | None = None


@dataclass(slots=True)
class TrackVersions:
    track_id: uuid.UUID
    types: list[RecordingVersionAssignment]
    compositions: list[tuple[Composition, RecordingRelationship]]
    derived_from: list[tuple[RecordingRelationship, Track]]
    derivatives: list[tuple[RecordingRelationship, Track]]
    others: list[VersionEntry]
    original: Track | None
    original_missing: bool
    original_title: str | None
    original_artist: str | None
    credits: list[RecordingArtistCredit] = field(default_factory=list)
    credits_locked: bool = False


def _live(db: Session, track_id: uuid.UUID | None) -> Track | None:
    """A track by id, None when it's gone or in the recycle bin (Phase 40)."""
    track = db.get(Track, track_id) if track_id is not None else None
    return track if track is not None and track.deleted_at is None else None


def track_versions(db: Session, track: Track) -> TrackVersions:
    types = list(db.scalars(select(RecordingVersionAssignment).where(RecordingVersionAssignment.track_id == track.id)
                            .order_by(RecordingVersionAssignment.status, RecordingVersionAssignment.version_slug)))  # fmt: skip
    rels = list(db.scalars(select(RecordingRelationship).where(RecordingRelationship.track_id == track.id,
                                                               RecordingRelationship.status != "rejected")))  # fmt: skip
    comps = [(db.get(Composition, r.composition_id), r) for r in rels if r.kind == "recording_of"]
    compositions = [(c, r) for c, r in comps if c is not None]
    compositions.sort(key=lambda item: (item[1].status != "confirmed", -item[1].confidence))
    derived_from = [(r, _live(db, r.related_track_id)) for r in rels if r.kind == "derived_from"]
    derivatives_rels = list(db.scalars(select(RecordingRelationship).where(
        RecordingRelationship.related_track_id == track.id, RecordingRelationship.kind == "derived_from",
        RecordingRelationship.status != "rejected")))  # fmt: skip
    derivatives = [(r, _live(db, r.track_id)) for r in derivatives_rels]

    members = service.composition_members(db, [c.id for c, _ in compositions])
    other_ids: dict[uuid.UUID, RecordingRelationship] = {}
    for comp, _ in compositions:
        for rel in members.get(comp.id, []):
            if rel.track_id != track.id and rel.track_id not in other_ids:
                other_ids[rel.track_id] = rel
    tracks = (
        {
            t.id: t
            for t in db.scalars(
                select(Track).where(Track.id.in_(list(other_ids)), Track.deleted_at.is_(None))
            )
        }
        if other_ids
        else {}
    )
    other_types = service.active_types(db, list(other_ids))
    originals = {c.original_track_id for c, _ in compositions if c.original_track_id}
    others = []
    for track_id, rel in other_ids.items():
        if track_id not in tracks:
            continue
        kinds = other_types.get(track_id, [])
        relation = "original" if track_id in originals else "version"
        others.append(VersionEntry(track=tracks[track_id], types=kinds, relation=relation, status=rel.status,
                                   relationship_id=rel.id, confidence=rel.confidence))  # fmt: skip
    others.sort(key=lambda e: (e.relation != "original", e.status != "confirmed", e.track.title.casefold()))

    lead = compositions[0][0] if compositions else None
    original = _live(db, lead.original_track_id) if lead and lead.original_track_id else None
    mine = {a.version_slug for a in types if a.status != "rejected"}
    known = service.types_map(db)
    is_version = bool(mine) and not all(known[s].category == "original" for s in mine if s in known)
    original_missing = is_version and original is None and (lead is None or lead.original_track_id is None)
    named = next((c.name for c in db.scalars(select(RecordingArtistCredit).where(
        RecordingArtistCredit.track_id == track.id, RecordingArtistCredit.role == "original_artist"))), None)  # fmt: skip
    return TrackVersions(
        track_id=track.id, types=types, compositions=compositions,
        derived_from=[(r, t) for r, t in derived_from if t is not None],
        derivatives=[(r, t) for r, t in derivatives if t is not None], others=others, original=original,
        original_missing=original_missing, original_title=lead.title if lead else None,
        original_artist=(lead.original_artist_name if lead and lead.original_artist_name else named),
        credits=service.credits(db, [track.id]).get(track.id, []),
        credits_locked=service._locked(db, track.id, "credits"),
    )  # fmt: skip


def artist_versions(db: Session, artist_id: uuid.UUID, *, limit: int = 100) -> dict[str, list[uuid.UUID]]:
    """An artist's recordings split into: own recordings, remixes by them, songs they covered, covers of their
    songs by others, and other related versions of their songs (nightcore, sped up, …)."""
    types = service.types_map(db)
    performed = list(db.scalars(select(TrackArtist.track_id).where(TrackArtist.artist_id == artist_id,
                                                                   TrackArtist.role == "primary")))  # fmt: skip
    remixed = list(db.scalars(select(RecordingArtistCredit.track_id).where(RecordingArtistCredit.artist_id == artist_id,
                                                                           RecordingArtistCredit.role == "remixer")))  # fmt: skip
    kinds = service.active_types(db, performed + remixed)
    own: list[uuid.UUID] = []
    covers_by: list[uuid.UUID] = []
    remixes_by: list[uuid.UUID] = []
    related: list[uuid.UUID] = []
    remixer_of = set(remixed)
    for track_id in performed:
        slugs = set(kinds.get(track_id, []))
        if "cover" in slugs:
            covers_by.append(track_id)
        elif slugs & {"remix", "mashup"}:
            # Their own remix (they are credited as the remixer), or someone's remix of their song.
            (remixes_by if track_id in remixer_of else related).append(track_id)
        else:
            own.append(track_id)
    for track_id in remixed:
        if track_id not in remixes_by:
            remixes_by.append(track_id)
    # Compositions whose original is this artist's recording (or credits them as the original artist).
    from sonara.models import CompositionArtist

    comps = set(db.scalars(select(RecordingRelationship.composition_id).where(
        RecordingRelationship.track_id.in_(own), RecordingRelationship.kind == "recording_of",
        RecordingRelationship.status == "confirmed"))) if own else set()  # fmt: skip
    comps |= set(db.scalars(select(CompositionArtist.composition_id).where(CompositionArtist.artist_id == artist_id,
                                                                           CompositionArtist.role == "original_artist")))  # fmt: skip
    comps.discard(None)
    others = list(db.scalars(select(RecordingRelationship.track_id).where(
        RecordingRelationship.composition_id.in_(comps), RecordingRelationship.kind == "recording_of",
        RecordingRelationship.status == "confirmed", RecordingRelationship.track_id.notin_(performed or [uuid.uuid4()]))
    )) if comps else []  # fmt: skip
    other_kinds = service.active_types(db, others)
    covers_of: list[uuid.UUID] = []
    for track_id in dict.fromkeys(others):
        if track_id in remixer_of:
            continue
        slugs = set(other_kinds.get(track_id, []))
        (covers_of if slugs & {"cover"} or any(types[s].category in ("performance", "arrangement") for s in slugs
                                                if s in types) else related).append(track_id)  # fmt: skip
    return {"own": own[:limit], "remixes_by": remixes_by[:limit], "covers_by": covers_by[:limit],
            "covers_of": covers_of[:limit], "related": related[:limit]}  # fmt: skip


def composition_plays(db: Session, user: User, composition_id: uuid.UUID) -> dict[uuid.UUID, int]:
    """Counted plays of each recording of a composition for one listener."""
    members = list(db.scalars(select(RecordingRelationship.track_id).where(
        RecordingRelationship.composition_id == composition_id, RecordingRelationship.status != "rejected")))  # fmt: skip
    if not members:
        return {}
    from sonara.services import imported_history
    from sonara.services.timemachine import counting, sealing

    rows = db.execute(select(ListeningEvent.track_id, func.count()).where(
        *imported_history.mine(db, user), counting.is_play(), ListeningEvent.track_id.in_(members))
        .group_by(ListeningEvent.track_id)).all()  # fmt: skip
    plays = {track_id: int(count) for track_id, count in rows if track_id is not None}
    for row in sealing.recordings(db, user, tracks=members, imported=imported_history.current_scope()):
        if row.track_id is not None and row.plays:
            plays[row.track_id] = plays.get(row.track_id, 0) + row.plays
    return plays


def top_compositions(db: Session, played: Mapping[uuid.UUID, tuple[int, int]], *, limit: int = 50
                     ) -> list[dict[str, Any]]:  # fmt: skip
    """Compositions ranked by plays across all their recordings (with the per-recording breakdown), then by listening
    time. ``played``: the plays and listening time of each recording (a statistics period's)."""
    from sonara.services import statistics

    per: dict[uuid.UUID, dict[uuid.UUID, int]] = defaultdict(dict)
    time: dict[uuid.UUID, int] = defaultdict(int)
    for track_id, works in statistics.confirmed_compositions(
        db, [t for t, (n, _) in played.items() if n > 0]
    ).items():
        for comp in works:
            per[comp][track_id], listened = played[track_id]
            time[comp] += listened
    ranked = sorted(per.items(), key=lambda item: (-sum(item[1].values()), -time[item[0]], str(item[0])))[
        :limit
    ]
    comps = (
        {c.id: c for c in db.scalars(select(Composition).where(Composition.id.in_([c for c, _ in ranked])))}
        if ranked
        else {}
    )
    return [{"composition": comps[c], "plays": sum(tracks.values()),
             "recordings": sorted(tracks.items(), key=lambda kv: (-kv[1], str(kv[0])))}
            for c, tracks in ranked if c in comps]  # fmt: skip
