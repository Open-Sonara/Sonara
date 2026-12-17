"""B1 (identity): collection requirements (§51.5, §51.13). Requirements are built from a collection's definition
(``definitions``) and the catalog, keyed by ``keys.requirement_key`` (stable per collection, so rebuilds update
rows in place), and satisfied through ``recording_matches`` and identifier joins. Excluded and ignored requirements
stay as rows (exclusions, B2). Owns job kind ``scan`` (``@jobs.handler("scan")`` in this module).

What each kind needs:

* ``artist``: every recording of the artist's release groups of the chosen types, once (a single's recording that is
  also on the album is one requirement, satisfied by one owned track); each group stands for the edition the person
  owns, else its standard official edition. With ``include_appearances``, owned tracks of the artist on other
  artists' albums.
* ``release``: every position of the album's edition (or the given edition); without a catalog tracklist, the
  positions the album's own tags promise (provisional; unknown for multi-disc albums, trap T7).
* ``release_group``: every position of the preferred edition (else the owned one, else the standard one) and of each
  further edition monitored on its own: editions are tracked independently (§51.8).
* ``recording_set`` / ``custom``: what people, imports and workflows add.
* ``version_set``: owned recordings of the chosen version types (by artist, composition or library-wide), and with
  ``include_missing_originals`` their originals (``role`` original).
* ``video_set``: a music video of the chosen kinds for each owned recording in scope (separate from audio
  completeness).
* ``dynamic``: owned recordings that match the smart playlist rules now.

A rebuild that couldn't see the whole catalog (a provider failed, the request budget ran out, a tracklist isn't
known) never removes catalog requirements: the collection is marked provisional instead.
"""

from __future__ import annotations

import contextlib
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, func, or_, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Collection,
    CollectionJob,
    CollectionRequirement,
    Composition,
    ExternalRecording,
    MissingOriginalRecord,
    MusicVideo,
    RecordingRelationship,
    RecordingVersionAssignment,
    ReleaseEdition,
    ReleaseEditionTrack,
    ReleaseGroup,
    Track,
    TrackArtist,
    TrackVideoLink,
    User,
)
from sonara.services.collections import jobs, keys, matching
from sonara.services.collections.base import NotSupported, settings

CATALOG_SOURCES = ("catalog", "rule")
HAND_SOURCES = ("user", "import", "module", "flow", "blend")
_JOB_KEY = "scan:{}"
QUALITY_LABELS = {"preferred": "Preferred quality", "acceptable": "Acceptable quality",
                  "temporary": "Temporary fallback", "below_quality": "Below the quality wanted",
                  "not_assessable": "Quality unknown", "not_applicable": "Not applicable"}  # fmt: skip


@dataclass(slots=True)
class Spec:
    """A requirement as a rebuild wants it."""

    key: str
    identity: str
    kind: str
    title: str | None = None
    artist_name: str | None = None
    release_title: str | None = None
    disc_number: int | None = None
    position: int | None = None
    length_ms: int | None = None
    edition_id: uuid.UUID | None = None
    edition_track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    composition_id: uuid.UUID | None = None
    track_id: uuid.UUID | None = None
    artist_id: uuid.UUID | None = None
    version_constraint: dict[str, Any] = field(default_factory=dict)
    quality_constraint: dict[str, Any] = field(default_factory=dict)
    source: str = "catalog"


@dataclass(slots=True)
class Build:
    specs: list[Spec] = field(default_factory=list)
    complete: bool = True  # the whole catalog was seen: catalog requirements that are gone may go
    capped: bool = False
    keys: set[str] = field(default_factory=set)

    def add(self, spec: Spec, limit: int) -> None:
        if spec.key in self.keys:
            return
        if len(self.specs) >= limit:
            self.capped = True
            return
        self.keys.add(spec.key)
        self.specs.append(spec)


# --- building per kind ---------------------------------------------------------------------------------------------


def _position_spec(
    row: ReleaseEditionTrack, edition: ReleaseEdition, *, kind: str, artist_id: uuid.UUID | None
) -> Spec:
    key = keys.requirement_key("edition_track", edition_id=edition.id, disc_number=row.disc_number, position=row.position) \
        if kind == "edition_track" else keys.requirement_key("recording", identity=row.identity_key)  # fmt: skip
    return Spec(key=key, identity=row.identity_key, kind=kind, title=row.title,
                artist_name=row.artist_name or edition.artist_name, release_title=edition.title,
                disc_number=row.disc_number, position=row.position, length_ms=row.length_ms, edition_id=edition.id,
                edition_track_id=row.id, external_recording_id=row.external_recording_id, artist_id=artist_id)  # fmt: skip


def _edition_specs(db: Session, edition: ReleaseEdition, build: Build, limit: int, *, kind: str = "edition_track",
                   artist_id: uuid.UUID | None = None) -> None:  # fmt: skip
    rows = list(db.scalars(select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id)
                           .order_by(ReleaseEditionTrack.disc_number, ReleaseEditionTrack.position)))  # fmt: skip
    if rows:
        for row in rows:
            build.add(_position_spec(row, edition, kind=kind, artist_id=artist_id), limit)
        if edition.catalog_state != "complete":
            build.complete = False
        return
    build.complete = False
    album = db.get(Album, edition.album_id) if edition.album_id else None
    total = edition.track_count or (album.total_tracks if album else None)
    discs = edition.disc_count or (album.total_discs if album else None) or 1
    if not total or discs > 1:
        return  # the expectation is unknown: nothing to require until the catalog knows the tracklist
    owned: dict[int, Track] = {}
    if album is not None:
        for track in db.scalars(select(Track).where(Track.album_id == album.id)):
            if track.track_number and (track.disc_number or 1) == 1:
                owned.setdefault(track.track_number, track)
    for number in range(1, int(total) + 1):
        identity = keys.position_key(edition.id, 1, number)
        known = owned.get(number)
        build.add(Spec(key=identity, identity=identity, kind=kind,
                       title=known.title if known else None, artist_name=edition.artist_name, release_title=edition.title,
                       disc_number=1, position=number, length_ms=known.duration_ms if known else None,
                       edition_id=edition.id, artist_id=artist_id), limit)  # fmt: skip


def _group_included(group: ReleaseGroup, types: set[str]) -> bool:
    secondary = set(group.secondary_types or [])
    primary = group.primary_type or "other"
    return (primary in types and secondary <= types) or bool(secondary & types)


def _chosen_edition(db: Session, group: ReleaseGroup, *, include_unofficial: bool) -> ReleaseEdition | None:
    editions = list(db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == group.id)))
    if not include_unofficial:
        editions = [e for e in editions if e.status in (None, "official")]
    owned = [e for e in editions if e.album_id]
    if owned:
        return owned[0]
    from sonara.services.collections import catalog

    return catalog._default_edition(editions)


def _artist_groups(db: Session, collection: Collection) -> tuple[Artist | None, list[ReleaseGroup]]:
    definition = collection.definition or {}
    artist = db.get(Artist, collection.artist_id) if collection.artist_id else None
    mbid = keys.norm_uuid(definition.get("musicbrainz_artist_id")) or (str(artist.musicbrainz_id)
                                                                       if artist and artist.musicbrainz_id else None)  # fmt: skip
    conditions = []
    if artist is not None:
        conditions.append(ReleaseGroup.artist_id == artist.id)
    if mbid:
        conditions.append(ReleaseGroup.musicbrainz_artist_id == uuid.UUID(mbid))
    if not conditions:
        return artist, []
    groups = list(db.scalars(select(ReleaseGroup).where(or_(*conditions))
                             .order_by(ReleaseGroup.first_release_date.nulls_last(), ReleaseGroup.title)))  # fmt: skip
    return artist, groups


def _build_artist(db: Session, collection: Collection, build: Build, limit: int) -> None:
    definition = collection.definition or {}
    types = set(definition.get("release_types") or ["album"])
    artist, groups = _artist_groups(db, collection)
    if not groups:
        build.complete = False
    for group in groups:
        if not _group_included(group, types):
            continue
        edition = _chosen_edition(db, group, include_unofficial=bool(definition.get("include_unofficial")))
        if edition is None:
            build.complete = False
            continue
        _edition_specs(db, edition, build, limit, kind="recording", artist_id=artist.id if artist else None)
    if artist is not None and definition.get("include_appearances"):
        rows = db.execute(select(Track).join(TrackArtist, TrackArtist.track_id == Track.id).join(
            Album, Album.id == Track.album_id).where(TrackArtist.artist_id == artist.id,
                                                     TrackArtist.role.in_(("primary", "featured")),
                                                     Album.album_artist_id != artist.id).limit(limit)).scalars()  # fmt: skip
        for track in rows:
            build.add(_owned_spec(track, source="catalog", artist_id=artist.id), limit)


def _owned_spec(track: Track, *, source: str, artist_id: uuid.UUID | None = None,
                constraint: dict[str, Any] | None = None) -> Spec:  # fmt: skip
    identity = keys.identity_key(musicbrainz_recording_id=track.musicbrainz_recording_id, isrc=track.isrc,
                                 track_id=track.id)  # fmt: skip
    return Spec(key=keys.requirement_key("recording", identity=identity), identity=identity, kind="recording",
                title=track.title, artist_name=", ".join(a.name for a in track.display_artists)[:500] or None,
                release_title=track.album.title if track.album else None, disc_number=track.disc_number,
                position=track.track_number, length_ms=track.duration_ms, track_id=track.id,
                artist_id=artist_id or (track.primary_artists[0].id if track.primary_artists else None),
                version_constraint=constraint or {}, source=source)  # fmt: skip


def _build_release(db: Session, collection: Collection, build: Build, limit: int) -> None:
    from sonara.services.collections import catalog

    edition = db.get(ReleaseEdition, collection.edition_id) if collection.edition_id else None
    if edition is None and collection.album_id:
        album = db.get(Album, collection.album_id)
        edition = catalog.link_album(db, album) if album else None
    if edition is None:
        build.complete = False
        return
    if collection.edition_id is None:
        collection.edition_id = edition.id
    _edition_specs(db, edition, build, limit, artist_id=collection.artist_id)


def _build_release_group(db: Session, collection: Collection, build: Build, limit: int) -> None:
    from sonara.services.collections import catalog

    definition = collection.definition or {}
    group = db.get(ReleaseGroup, collection.release_group_id) if collection.release_group_id else None
    if group is None:
        build.complete = False
        return
    preferred = db.get(ReleaseEdition, collection.edition_id) if collection.edition_id else None
    first = preferred or catalog.default_edition(db, group)
    editions = [first] if first else []
    for raw in definition.get("edition_ids") or []:
        extra = db.get(ReleaseEdition, uuid.UUID(str(raw)))
        if extra is not None and extra not in editions:
            editions.append(extra)
    if not editions:
        build.complete = False
    for edition in editions:
        _edition_specs(db, edition, build, limit, artist_id=group.artist_id)


def _build_version_set(db: Session, collection: Collection, build: Build, limit: int) -> None:
    definition = collection.definition or {}
    slugs = list(definition.get("version_types") or [])
    stmt = select(Track).join(RecordingVersionAssignment, RecordingVersionAssignment.track_id == Track.id).where(
        RecordingVersionAssignment.version_slug.in_(slugs), RecordingVersionAssignment.status != "rejected")  # fmt: skip
    if definition.get("artist_id"):
        stmt = stmt.where(Track.id.in_(select(TrackArtist.track_id).where(
            TrackArtist.artist_id == uuid.UUID(str(definition["artist_id"])))))  # fmt: skip
    if definition.get("composition_id"):
        stmt = stmt.where(Track.id.in_(select(RecordingRelationship.track_id).where(
            RecordingRelationship.kind == "recording_of", RecordingRelationship.status != "rejected",
            RecordingRelationship.composition_id == uuid.UUID(str(definition["composition_id"])))))  # fmt: skip
    tracks = list(db.scalars(stmt.distinct().order_by(Track.title_normalized).limit(limit + 1)))
    for track in tracks:
        versions = sorted(set(slugs) & set(_slugs_of(db, track.id)))
        build.add(
            _owned_spec(track, source="rule", constraint={"allowed": versions, "role": "alternative"}), limit
        )
    if definition.get("include_missing_originals") and tracks:
        rows = db.scalars(select(MissingOriginalRecord).where(
            in_values(MissingOriginalRecord.track_id, [t.id for t in tracks]),
            MissingOriginalRecord.status.notin_(("ignored", "rejected"))))  # fmt: skip
        for row in rows:
            spec = _original_spec(db, row)
            if spec is not None:
                build.add(spec, limit)


def _slugs_of(db: Session, track_id: uuid.UUID) -> list[str]:
    return list(db.scalars(select(RecordingVersionAssignment.version_slug).where(
        RecordingVersionAssignment.track_id == track_id, RecordingVersionAssignment.status != "rejected")))  # fmt: skip


def _original_spec(db: Session, row: MissingOriginalRecord) -> Spec | None:
    """The original of an owned version (Phase 33's missing originals), as a requirement."""
    try:
        identity = keys.identity_key(musicbrainz_recording_id=row.musicbrainz_recording_id,
                                     external_recording_id=row.candidate_recording_id,
                                     composition_id=row.composition_id, versions=("original",)
                                     if row.composition_id and not row.musicbrainz_recording_id and not row.candidate_recording_id else ())  # fmt: skip
    except ValueError:
        return None
    kind = "composition" if keys.kind_of(identity) == "comp" else "recording"
    return Spec(key=keys.requirement_key(kind, identity=identity), identity=identity, kind=kind,
                title=row.original_title, artist_name=row.original_artist,
                external_recording_id=row.candidate_recording_id, composition_id=row.composition_id,
                version_constraint={"role": "original"}, source="rule")  # fmt: skip


def _build_video_set(db: Session, collection: Collection, build: Build, limit: int) -> None:
    definition = collection.definition or {}
    kinds = list(definition.get("video_kinds") or ["official"])
    stmt = select(Track)
    if definition.get("album_id"):
        stmt = stmt.where(Track.album_id == uuid.UUID(str(definition["album_id"])))
    elif definition.get("artist_id"):
        stmt = stmt.where(Track.id.in_(select(TrackArtist.track_id).where(
            TrackArtist.artist_id == uuid.UUID(str(definition["artist_id"])), TrackArtist.role == "primary")))  # fmt: skip
    video_kind = kinds[0] if len(kinds) == 1 else "any"
    for track in db.scalars(stmt.order_by(Track.album_id, Track.disc_number, Track.track_number, Track.title_normalized)
                            .limit(limit + 1)):  # fmt: skip
        spec = _owned_spec(track, source="rule")
        spec.kind = "video"
        spec.key = keys.requirement_key("video", identity=spec.identity, video_kind=video_kind)
        spec.version_constraint = {"video_kinds": kinds}
        build.add(spec, limit)


def _build_dynamic(db: Session, collection: Collection, build: Build, limit: int) -> None:
    from sonara.services.discovery import rules as rule_engine

    owner = collection.owner_id or collection.created_by_id
    if owner is None:
        return
    condition = rule_engine.compile_rules(db, (collection.definition or {}).get("rules") or {}, owner)
    for track in db.scalars(
        select(Track).where(condition).order_by(Track.added_at.desc(), Track.id).limit(limit + 1)
    ):
        build.add(_owned_spec(track, source="rule"), limit)


BUILDERS = {"artist": _build_artist, "release": _build_release, "release_group": _build_release_group,
            "version_set": _build_version_set, "video_set": _build_video_set, "dynamic": _build_dynamic}  # fmt: skip


# --- satisfaction ---------------------------------------------------------------------------------------------------


def _derivatives(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    return matching._versions_of(db, track_ids)


def satisfy(db: Session, collection: Collection, reqs: list[CollectionRequirement] | None = None) -> int:
    """Re-check what satisfies a collection's requirements (stored matches, chosen tracks, compositions, videos) with
    its playability, replication and quality; returns how many changed. Ownership never depends on availability or
    on quality."""
    from sonara.services.collections import completeness
    from sonara.services.quality import collections as quality_collections

    if reqs is None:
        reqs = list(
            db.scalars(
                select(CollectionRequirement).where(CollectionRequirement.collection_id == collection.id)
            )
        )
    if not reqs:
        return 0
    matches = matching.matches_for(
        db, [r.identity_key for r in reqs if r.kind in ("recording", "edition_track")]
    )
    chosen = {r.track_id for r in reqs if r.track_id}
    existing = set(db.scalars(select(Track.id).where(in_values(Track.id, list(chosen))))) if chosen else set()
    composition = _composition_tracks(db, [r for r in reqs if r.kind == "composition"])
    videos = _video_links(db, [r for r in reqs if r.kind == "video" and r.track_id])
    decided: dict[uuid.UUID, tuple[str, uuid.UUID | None, uuid.UUID | None]] = {}
    for r in reqs:
        if r.kind == "video":
            state = videos.get((r.track_id, tuple((r.version_constraint or {}).get("video_kinds") or ())))
            decided[r.id] = (state or "missing", None, None)
            continue
        if r.kind == "composition":
            found = composition.get(r.identity_key)
            decided[r.id] = (found[0], found[1], None) if found else ("missing", None, None)
            continue
        if r.track_id and r.track_id in existing:
            decided[r.id] = ("owned", r.track_id, None)
            continue
        allowed = set((r.version_constraint or {}).get("allowed") or [])
        candidates = matches.get(r.identity_key, [])
        if allowed and candidates:
            versions = _derivatives(db, [f.track_id for f in candidates])
            candidates = [f for f in candidates if versions.get(f.track_id, set()) <= allowed or (
                (r.version_constraint or {}).get("substitution"))]  # fmt: skip
        best = matching.best(candidates)
        if best is not None and best.state in matching.OWNING:
            decided[r.id] = ("owned", best.track_id, best.match_id)
        elif best is not None and best.state in matching.UNVERIFIED:
            decided[r.id] = ("unverified", None, best.match_id)
        else:
            decided[r.id] = ("missing", None, None)
    owned_tracks = [t for (s, t, _) in decided.values() if s == "owned" and t]
    playable = completeness.playable_map(db, owned_tracks)
    replicated = completeness.replicated_map(db, owned_tracks)
    # Sonara Quality's compliance of each owned recording (decisions 10): stored in ``quality_state``; below the
    # quality wanted stays owned (``owned_quality_fail`` is kept as its satisfaction for compatibility).
    states = quality_collections.requirement_states(db, collection, [
        (r.id, track_id, r.quality_constraint) for r in reqs
        if decided[r.id][0] == "owned" and (track_id := decided[r.id][1]) is not None and r.kind != "video"])  # fmt: skip
    changed = 0
    now = utcnow()
    for r in reqs:
        satisfaction, track_id, match_id = decided[r.id]
        quality_state = states.get(r.id) if satisfaction == "owned" else None
        if quality_state == "below_quality":
            satisfaction = "owned_quality_fail"
        values = (satisfaction, track_id if satisfaction in ("owned", "owned_quality_fail") else None, match_id,
                  playable.get(track_id) if track_id else None, replicated.get(track_id) if track_id else None)  # fmt: skip
        moved = r.quality_state != quality_state
        r.quality_state = quality_state
        if (r.satisfaction, r.satisfied_track_id, r.match_id, r.playable, r.replicated) != values:
            if satisfaction in ("owned", "owned_quality_fail") and r.satisfaction not in (
                "owned",
                "owned_quality_fail",
            ):
                r.satisfied_at = now
            r.satisfaction, r.satisfied_track_id, r.match_id, r.playable, r.replicated = values
            moved = True
        changed += int(moved)
        r.checked_at = now
    db.flush()
    return changed


def _composition_tracks(db: Session, reqs: list[CollectionRequirement]) -> dict[str, tuple[str, uuid.UUID]]:
    """Owned recordings of compositions (``comp:<id>[:v=…]``): confirmed links own it, suggested ones are unverified;
    with versions, the recording must have one of them; without, it must not be another version (unless the
    requirement allows substitution)."""
    out: dict[str, tuple[str, uuid.UUID]] = {}
    ids = [r.composition_id for r in reqs if r.composition_id]
    if not ids:
        return out
    rows = db.execute(select(RecordingRelationship.composition_id, RecordingRelationship.track_id,
                             RecordingRelationship.status).join(Track, Track.id == RecordingRelationship.track_id)
                      .where(in_values(RecordingRelationship.composition_id, ids),
                             RecordingRelationship.kind == "recording_of",
                             RecordingRelationship.status != "rejected")).all()  # fmt: skip
    by_comp: dict[uuid.UUID, list[tuple[uuid.UUID, str]]] = defaultdict(list)
    for comp, track, status in rows:
        if comp is not None:
            by_comp[comp].append((track, status))
    versions = _derivatives(db, [t for t, _ in (x for v in by_comp.values() for x in v)])
    originals = dict(
        db.execute(
            select(Composition.id, Composition.original_track_id).where(in_values(Composition.id, ids))
        ).all()
    )
    for r in reqs:
        if not r.composition_id:
            continue
        wanted = set(r.identity_key.split(":v=", 1)[1].split("+")) if ":v=" in r.identity_key else set()
        wanted.discard("original")
        substitution = bool((r.version_constraint or {}).get("substitution"))
        best: tuple[str, uuid.UUID] | None = None
        original = originals.get(r.composition_id)
        if not wanted and original and db.scalar(select(Track.id).where(Track.id == original)):
            best = ("owned", original)
        for track, status in by_comp.get(r.composition_id, []):
            have = versions.get(track, set())
            fits = (have & wanted) if wanted else (not have or substitution)
            if not fits:
                continue
            state = "owned" if status == "confirmed" else "unverified"
            if best is None or (best[0] == "unverified" and state == "owned"):
                best = (state, track)
        if best is not None:
            out[r.identity_key] = best
    return out


def _video_links(db: Session, reqs: list[CollectionRequirement]) -> dict[tuple[Any, tuple[str, ...]], str]:
    """Whether owned recordings have a music video of the wanted kinds: a confirmed link owns it, a suggested one is
    unverified."""
    out: dict[tuple[Any, tuple[str, ...]], str] = {}
    track_ids = list({r.track_id for r in reqs if r.track_id})
    if not track_ids:
        return out
    rows = db.execute(select(TrackVideoLink.track_id, TrackVideoLink.status, MusicVideo.kind)
                      .join(MusicVideo, MusicVideo.id == TrackVideoLink.video_id)
                      .where(in_values(TrackVideoLink.track_id, track_ids), TrackVideoLink.status != "rejected")).all()  # fmt: skip
    links: dict[uuid.UUID, list[tuple[str, str]]] = defaultdict(list)
    for track_id, status, kind in rows:
        links[track_id].append((status, kind))
    for r in reqs:
        kinds = tuple((r.version_constraint or {}).get("video_kinds") or ())
        state = "missing"
        for status, kind in links.get(r.track_id, []):  # type: ignore[arg-type]
            if kinds and kind not in kinds:
                continue
            if status == "confirmed":
                state = "owned"
                break
            state = "unverified"
        out[(r.track_id, kinds)] = state
    return out


def refresh_identities(
    db: Session, identity_keys: Iterable[str], *, max_collections: int = 200
) -> set[uuid.UUID]:
    """The requirements of these recordings in every collection are checked again and their collections'
    statistics recomputed (after matches changed). Returns the collections touched."""
    from sonara.services.collections import completeness

    wanted = list(dict.fromkeys(identity_keys))
    if not wanted:
        return set()
    reqs = list(
        db.scalars(select(CollectionRequirement).where(in_values(CollectionRequirement.identity_key, wanted)))
    )
    by_collection: dict[uuid.UUID, list[CollectionRequirement]] = defaultdict(list)
    for r in reqs:
        by_collection[r.collection_id].append(r)
    touched: set[uuid.UUID] = set()
    for collection_id, rows in list(by_collection.items())[:max_collections]:
        collection = db.get(Collection, collection_id)
        if collection is None:
            continue
        before = {r.id: r.satisfaction for r in rows}
        if satisfy(db, collection, rows):
            completeness.recompute(db, collection)
            newly = [r for r in rows if r.satisfaction in ("owned", "owned_quality_fail")
                     and before.get(r.id) not in ("owned", "owned_quality_fail")]  # fmt: skip
            if newly:
                from sonara.services.collections import history

                history.record(db, collection, "requirement_matched", merge=True,
                               verified=all(r.match_id is None or _verified_match(db, r.match_id) for r in newly),
                               details={"count": len(newly), "requirement_ids": [str(r.id) for r in newly[:100]]})  # fmt: skip
        touched.add(collection_id)
    return touched


def _verified_match(db: Session, match_id: uuid.UUID) -> bool:
    from sonara.models import RecordingMatch

    return db.scalar(select(RecordingMatch.state).where(RecordingMatch.id == match_id)) == "verified"


# --- the contract ---------------------------------------------------------------------------------------------------


def on_definition_changed(db: Session, collection: Collection, *, created: bool) -> None:
    """Called by the core after a collection is created or its definition changed (inside that transaction).
    Schedules a rebuild of its requirements (a ``scan`` job), cheaply."""
    if collection.state == "archived":
        return
    jobs.create(db, "scan", collection=collection, user=None, job_key=_JOB_KEY.format(collection.id),
                params={"reason": "created" if created else "definition"})  # fmt: skip


def _req_out(r: CollectionRequirement, track: Track | None, hidden: bool,
             upgrades: set[uuid.UUID] | None = None) -> dict[str, Any]:  # fmt: skip
    owned = r.satisfaction in ("owned", "owned_quality_fail") and r.state == "eligible"
    return {
        "quality_state": r.quality_state if owned else None,
        "quality_label": QUALITY_LABELS.get(r.quality_state or "") if owned else None,
        "upgrade_available": bool(owned and r.satisfied_track_id and upgrades and r.satisfied_track_id in upgrades
                                  and not hidden),
        "id": str(r.id), "requirement_key": r.requirement_key, "identity_key": r.identity_key, "kind": r.kind,
        "title": r.title, "artist_name": r.artist_name, "release_title": r.release_title,
        "disc_number": r.disc_number, "position": r.position, "length_ms": r.length_ms, "state": r.state,
        "exclusion_reason": r.exclusion_reason, "satisfaction": r.satisfaction, "playable": r.playable,
        "replicated": r.replicated, "source": r.source, "edition_id": str(r.edition_id) if r.edition_id else None,
        "edition_track_id": str(r.edition_track_id) if r.edition_track_id else None,
        "composition_id": str(r.composition_id) if r.composition_id else None,
        "track": {"id": str(track.id), "title": track.title, "artists": [a.name for a in track.display_artists],
                  "album_id": str(track.album_id) if track.album_id else None,
                  "album": track.album.title if track.album else None, "duration_ms": track.duration_ms,
                  "available": track.available} if track else None,
        "track_hidden": hidden, "match_id": str(r.match_id) if r.match_id else None,
        "missing_recording_id": str(r.missing_recording_id) if r.missing_recording_id else None,
        "priority_override": r.priority_override, "version_constraint": r.version_constraint,
        "quality_constraint": r.quality_constraint, "chosen_track_id": str(r.track_id) if r.track_id else None,
        "satisfied_at": r.satisfied_at.isoformat() if r.satisfied_at else None,
        "checked_at": r.checked_at.isoformat() if r.checked_at else None,
    }  # fmt: skip


def page(db: Session, user: User, collection: Collection, *, state: str | None = None,
         satisfaction: str | None = None, q: str | None = None, edition_id: uuid.UUID | None = None,
         quality: str | None = None, limit: int = 50,
         cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /collections/{id}/requirements``: requirements in ``sort_key`` order with their match, satisfaction,
    availability (``playable``), quality state and missing recording. Filters ``state`` (eligible, excluded,
    ignored), ``satisfaction`` (owned, owned_quality_fail, unverified, missing), ``quality`` (§52.29: preferred,
    acceptable, temporary, below_minimum, unknown, upgrade_available, unavailable, review), ``q``, ``edition_id``.
    Cursor pagination. A recording a restricted person may not see is shown without its track (``track_hidden``)."""
    from sonara.services.quality import collections as quality_collections

    stmt = select(CollectionRequirement).where(CollectionRequirement.collection_id == collection.id)
    if quality:
        if quality not in quality_collections.FILTERS:
            raise ValidationFailed({"quality": [f"one of {', '.join(quality_collections.FILTERS)}"]})
        stmt = stmt.where(quality_collections.filter_clause(quality))
    if state:
        stmt = stmt.where(CollectionRequirement.state == state)
    if satisfaction:
        stmt = stmt.where(CollectionRequirement.satisfaction == satisfaction)
    if edition_id:
        stmt = stmt.where(CollectionRequirement.edition_id == edition_id)
    if q and q.strip():
        needle = q.strip().replace("\\", "").replace("%", "").replace("_", " ")[:100]
        stmt = stmt.where(or_(CollectionRequirement.title.ilike(f"%{needle}%"),
                              CollectionRequirement.artist_name.ilike(f"%{needle}%"),
                              CollectionRequirement.release_title.ilike(f"%{needle}%")))  # fmt: skip
    if cursor:
        sort_key, ident = decode_cursor(cursor, 2)
        try:
            stmt = stmt.where(tuple_(CollectionRequirement.sort_key, CollectionRequirement.id)
                              > tuple_(int(sort_key), uuid.UUID(str(ident))))  # fmt: skip
        except (TypeError, ValueError) as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = list(
        db.scalars(stmt.order_by(CollectionRequirement.sort_key, CollectionRequirement.id).limit(limit + 1))
    )
    nxt = encode_cursor([rows[limit - 1].sort_key, str(rows[limit - 1].id)]) if len(rows) > limit else None
    rows = rows[:limit]
    tracks = matching._load_tracks(db, [r.satisfied_track_id for r in rows if r.satisfied_track_id])
    upgrades = quality_collections.upgrade_flags(
        db, [r.satisfied_track_id for r in rows if r.satisfied_track_id]
    )
    return [_req_out(r, tracks.get(r.satisfied_track_id) if r.satisfied_track_id else None,
                     bool(r.satisfied_track_id and r.satisfied_track_id not in tracks), upgrades) for r in rows], nxt  # fmt: skip


def _count(db: Session, collection: Collection) -> int:
    return int(db.scalar(select(func.count()).select_from(CollectionRequirement)
                         .where(CollectionRequirement.collection_id == collection.id)) or 0)  # fmt: skip


def _spec_from_item(db: Session, item: dict[str, Any], source: str) -> Spec:
    versions = [v for v in item.get("versions") or [] if isinstance(v, str)]
    title, artist = item.get("title"), item.get("artist")
    constraint = dict(item.get("version_constraint") or {})
    quality = dict(item.get("quality_constraint") or {})
    if item.get("track_id"):
        track = db.scalar(select(Track).where(Track.id == item["track_id"]))
        if track is None:
            raise NotFound("Track not found.", details={"field": "track_id"})
        spec = _owned_spec(track, source=source, constraint=constraint)
        spec.quality_constraint = quality
        return spec
    if item.get("edition_track_id"):
        row = db.get(ReleaseEditionTrack, item["edition_track_id"])
        if row is None:
            raise NotFound("Tracklist position not found.", details={"field": "edition_track_id"})
        edition = db.get(ReleaseEdition, row.edition_id)
        assert edition is not None
        spec = _position_spec(row, edition, kind="recording", artist_id=None)
        spec.source, spec.version_constraint, spec.quality_constraint = source, constraint, quality
        return spec
    if item.get("composition_id"):
        if db.get(Composition, item["composition_id"]) is None:
            raise NotFound("Composition not found.", details={"field": "composition_id"})
        identity = keys.identity_key(composition_id=item["composition_id"], versions=versions)
        composition = db.get(Composition, item["composition_id"])
        return Spec(key=keys.requirement_key("composition", identity=identity), identity=identity, kind="composition",
                    title=title or (composition.title if composition else None), artist_name=artist,
                    composition_id=item["composition_id"], version_constraint=constraint,
                    quality_constraint=quality, source=source)  # fmt: skip
    external = (
        db.get(ExternalRecording, item["external_recording_id"])
        if item.get("external_recording_id")
        else None
    )
    if item.get("external_recording_id") and external is None:
        raise NotFound("Recording not found.", details={"field": "external_recording_id"})
    mbid = keys.norm_uuid(item.get("musicbrainz_recording_id"))
    isrc = keys.norm_isrc(item.get("isrc"))
    if item.get("isrc") and isrc is None:
        raise ValidationFailed({"isrc": ["an ISRC such as GBAYE0601498"]})
    if not (mbid or isrc or external):
        raise ValidationFailed({"items": ["name a track, a recording (MusicBrainz id, ISRC or external recording), "
                                          "a tracklist position or a composition"]})  # fmt: skip
    identity = keys.identity_key(musicbrainz_recording_id=mbid, isrc=isrc or (external.isrc if external else None),
                                 external_recording_id=external.id if external else None)  # fmt: skip
    if title is None:
        known = db.scalar(
            select(ReleaseEditionTrack).where(ReleaseEditionTrack.identity_key == identity).limit(1)
        )
        title = known.title if known else (external.title if external else None)
        artist = artist or (
            known.artist_name if known else (", ".join(external.artists) if external else None)
        )
    return Spec(key=keys.requirement_key("recording", identity=identity), identity=identity, kind="recording",
                title=(title or "")[:500] or None, artist_name=(artist or "")[:500] or None,
                external_recording_id=external.id if external else None, version_constraint=constraint,
                quality_constraint=quality, source=source)  # fmt: skip


def _insert(
    db: Session, collection: Collection, specs: list[Spec], start_sort: int
) -> list[CollectionRequirement]:
    rows = []
    for offset, spec in enumerate(specs):
        row = CollectionRequirement(collection_id=collection.id, requirement_key=spec.key, identity_key=spec.identity,
                                    kind=spec.kind, sort_key=start_sort + offset, source=spec.source)  # fmt: skip
        _apply(row, spec)
        db.add(row)
        rows.append(row)
    db.flush()
    return rows


def _apply(row: CollectionRequirement, spec: Spec) -> bool:
    """Bring a row's description in line with its spec (decisions and satisfaction stay); returns whether it
    changed."""
    changed = False
    for attr in (
        "identity_key",
        "title",
        "artist_name",
        "release_title",
        "disc_number",
        "position",
        "length_ms",
        "edition_id",
        "edition_track_id",
        "external_recording_id",
        "composition_id",
        "artist_id",
    ):
        value = spec.identity if attr == "identity_key" else getattr(spec, attr)
        if attr in ("title", "artist_name", "release_title") and value is not None:
            value = str(value)[:500]
        if getattr(row, attr) != value and (value is not None or attr in ("edition_track_id",)):
            setattr(row, attr, value)
            changed = True
    if spec.track_id is not None and row.track_id is None and spec.source in CATALOG_SOURCES:
        row.track_id = spec.track_id
        changed = True
    if (
        spec.version_constraint
        and row.version_constraint != spec.version_constraint
        and row.source in CATALOG_SOURCES
    ):
        row.version_constraint = spec.version_constraint
        changed = True
    if spec.quality_constraint and not row.quality_constraint:
        row.quality_constraint = spec.quality_constraint
        changed = True
    return changed


def _finish(db: Session, collection: Collection, new_rows: list[CollectionRequirement], source: str) -> None:
    """After requirements changed: matching, exclusions (B2), satisfaction, missing recordings (B3), statistics."""
    from sonara.services.collections import completeness, events, exclusions, history, missing

    if new_rows:
        matching.match_identities(
            db, [r.identity_key for r in new_rows if r.kind in ("recording", "edition_track")]
        )
    with contextlib.suppress(
        NotSupported
    ):  # exclusion rules not built on this server yet: nothing excluded by rule
        exclusions.evaluate(db, collection)
    satisfy(db, collection)
    with contextlib.suppress(NotSupported):  # the missing recordings manager isn't built yet: no record
        missing.for_collection(db, collection)
    completeness.recompute(db, collection)
    if new_rows:
        ids = [r.id for r in new_rows]
        events.emit(db, "collection.requirement_discovered", collection, {"count": len(new_rows),
                                                                           "requirement_ids": ids, "source": source})  # fmt: skip
        history.record(db, collection, "requirement_discovered", merge=True,
                       details={"count": len(new_rows), "source": source})  # fmt: skip


def add(db: Session, user: User, collection: Collection, items: list[dict[str, Any]], *,
        source: str = "user") -> list[CollectionRequirement]:  # fmt: skip
    """``POST /collections/{id}/requirements``: add requirements by hand, from an import or a workflow. An item names
    ``track_id``, ``external_recording_id``, ``musicbrainz_recording_id``, ``isrc``, ``edition_track_id`` or
    ``composition_id`` (+ ``versions``), with optional ``version_constraint`` / ``quality_constraint``. Existing keys
    are left as they are; ``max_requirements_per_collection`` applies."""
    from sonara.services.collections import base

    base.require_enabled(db)
    if collection.state == "archived":
        raise Conflict("Restore the collection before changing it.", details={"state": "archived"})
    if collection.kind == "dynamic":
        raise Conflict("A rule-based collection takes what its rules match; change the rules instead.",
                       details={"kind": collection.kind})  # fmt: skip
    if source not in HAND_SOURCES:
        raise ValidationFailed({"source": [f"one of {', '.join(HAND_SOURCES)}"]})
    specs: dict[str, Spec] = {}
    for item in items:
        spec = _spec_from_item(db, item, source)
        specs.setdefault(spec.key, spec)
    fresh = _not_yet_in(db, collection, specs)
    limit = settings(db).max_requirements_per_collection
    count = _count(db, collection)
    if count + len(fresh) > limit:
        raise Conflict(f"A collection can have at most {limit} requirements.",
                       details={"limit": "max_requirements_per_collection", "maximum": limit, "value": count})  # fmt: skip
    rows = _append(db, collection, fresh)
    _finish(db, collection, rows, source)
    return rows


def _not_yet_in(db: Session, collection: Collection, specs: dict[str, Spec]) -> list[Spec]:
    present = set(db.scalars(select(CollectionRequirement.requirement_key).where(
        CollectionRequirement.collection_id == collection.id, CollectionRequirement.requirement_key.in_(list(specs)))))  # fmt: skip
    return [s for k, s in specs.items() if k not in present]


def _append(db: Session, collection: Collection, fresh: list[Spec]) -> list[CollectionRequirement]:
    start = int(db.scalar(select(func.max(CollectionRequirement.sort_key)).where(
        CollectionRequirement.collection_id == collection.id)) or 0) + 1  # fmt: skip
    rows = _insert(db, collection, fresh, start)
    for row, spec in zip(rows, fresh, strict=True):
        if row.track_id is None and spec.track_id is not None:
            row.track_id = spec.track_id
    db.flush()
    return rows


def fill(db: Session, collection: Collection, items: list[dict[str, Any]], *,
         source: str) -> tuple[list[CollectionRequirement], bool]:  # fmt: skip
    """Add what something else keeps finding (Sonara Blend's shared favorites and discoveries; items as in
    :func:`add`): what isn't there yet and can be found, as far as ``max_requirements_per_collection`` allows. Returns
    the new requirements and whether something didn't fit.

    For callers that can't wait or fail: only the rows are written, with the collection's row locked; a ``scan`` job
    matches them and counts afterwards. The caller checks that Collections is on and the collection isn't archived."""
    if source not in HAND_SOURCES or collection.kind == "dynamic":
        raise ValueError("only collections that people fill, from a known source")
    db.execute(select(Collection.id).where(Collection.id == collection.id).with_for_update())
    specs: dict[str, Spec] = {}
    for item in items:
        with contextlib.suppress(NotFound):
            spec = _spec_from_item(db, item, source)
            specs.setdefault(spec.key, spec)
    fresh = _not_yet_in(db, collection, specs)
    room = max(0, settings(db).max_requirements_per_collection - _count(db, collection))
    rows = _append(db, collection, fresh[:room]) if fresh and room else []
    if rows:
        jobs.create(db, "scan", collection=collection, user=None, job_key=_JOB_KEY.format(collection.id),
                    params={"reason": source, "fetch": False})  # fmt: skip
    return rows, len(fresh) > room


def remove(db: Session, user: User | None, collection: Collection, requirement_id: uuid.UUID) -> None:
    """``DELETE /collections/{id}/requirements/{rid}``: remove a requirement added by hand (catalog requirements are
    excluded instead, so a rebuild doesn't bring them back). Never touches media. ``user``: who the collection's
    history names (None: nobody, for Sonara Blend, where people may be anonymous)."""
    from sonara.services.collections import base, completeness, history

    base.require_enabled(db)
    row = db.get(CollectionRequirement, requirement_id)
    if row is None or row.collection_id != collection.id:
        raise NotFound("Requirement not found.")
    if row.source in CATALOG_SOURCES:
        raise Conflict("This requirement comes from the catalog or the collection's rules: exclude or ignore it "
                       "instead.", details={"source": row.source})  # fmt: skip
    details = {"requirement_key": row.requirement_key, "title": row.title}
    db.delete(row)
    db.flush()
    history.record(db, collection, "requirement_removed", actor_id=user.id if user else None, details=details,
                   merge=True)  # fmt: skip
    completeness.recompute(db, collection)


def scan(db: Session, user: User | None, collection: Collection) -> CollectionJob:
    """``POST /collections/{id}/scan``: a ``scan`` job that rebuilds the requirements from stored catalog data and
    re-checks satisfaction (deduplicated per collection: ``job_key`` ``scan:<collection id>``). It also fetches what
    the catalog is missing (a discography, editions, tracklists) within the catalog request budget."""
    from sonara.services.collections import base

    base.require_enabled(db)
    if collection.state == "archived":
        raise Conflict("Restore the collection before scanning it.", details={"state": "archived"})
    job, _ = jobs.create(db, "scan", collection=collection, user=user, job_key=_JOB_KEY.format(collection.id),
                         params={"reason": "requested", "fetch": True})  # fmt: skip
    return job


def scan_album(db: Session, user: User, album_id: uuid.UUID) -> CollectionJob:
    """``POST /albums/{id}/completeness/refresh``: link the album to its edition, fetch the edition's tracklist when
    a provider knows it (budgeted) and recompute its completeness (a ``scan`` job without a collection)."""
    from sonara.services.collections import base

    base.require_enabled(db)
    if db.scalar(select(Album.id).where(Album.id == album_id)) is None:
        raise NotFound("Album not found.")
    job, _ = jobs.create(db, "scan", collection=None, user=user, job_key=f"scan:album:{album_id}",
                         params={"album_id": str(album_id), "fetch": True})  # fmt: skip
    return job


def scan_albums(db: Session, user: User) -> CollectionJob:
    """``POST /library/album-completeness/check``: evaluate every owned album (link editions, compute statistics;
    no provider requests) as one ``scan`` job."""
    from sonara.services.collections import base

    base.require_enabled(db)
    job, _ = jobs.create(
        db, "scan", collection=None, user=user, job_key="scan:albums", params={"scope": "albums"}
    )
    return job


def rebuild(db: Session, collection: Collection) -> dict[str, int]:
    """Bring a collection's requirements in line with its definition and the stored catalog; returns counts
    (``added``, ``updated``, ``kept``, ``removed``). A catalog that failed or was cut short never removes
    requirements."""
    limit = settings(db).max_requirements_per_collection
    build = Build()
    builder = BUILDERS.get(collection.kind)
    if builder is not None:
        builder(db, collection, build, limit)
    existing = {r.requirement_key: r for r in db.scalars(select(CollectionRequirement).where(
        CollectionRequirement.collection_id == collection.id))}  # fmt: skip
    added: list[CollectionRequirement] = []
    updated = kept = removed = 0
    new_specs = []
    for order, spec in enumerate(build.specs):
        row = existing.get(spec.key)
        if row is None:
            new_specs.append((order, spec))
            continue
        changed = _apply(row, spec)
        if row.source in CATALOG_SOURCES and row.sort_key != order:
            row.sort_key = order
            changed = True
        updated += int(changed)
        kept += int(not changed)
    hand_max = max((r.sort_key for r in existing.values() if r.source in HAND_SOURCES), default=-1)
    base_sort = max(len(build.specs), hand_max + 1)
    for order, spec in new_specs:
        row = CollectionRequirement(collection_id=collection.id, requirement_key=spec.key, identity_key=spec.identity,
                                    kind=spec.kind, sort_key=order if builder else base_sort + order, source=spec.source)  # fmt: skip
        _apply(row, spec)
        db.add(row)
        added.append(row)
    db.flush()
    if builder is not None and build.complete and not build.capped:
        stale = [r.id for k, r in existing.items() if k not in build.keys and r.source in CATALOG_SOURCES]
        if stale:
            db.execute(delete(CollectionRequirement).where(in_values(CollectionRequirement.id, stale))
                       .execution_options(synchronize_session=False))  # fmt: skip
            removed = len(stale)
    stats = dict(collection.stats or {})
    stats["catalog_incomplete"] = builder is not None and not build.complete
    stats["capped"] = build.capped
    collection.stats = stats
    if removed:
        db.expire_all()
    rows_now = list(
        db.scalars(select(CollectionRequirement).where(CollectionRequirement.collection_id == collection.id))
    )
    # match what isn't owned yet (owned recordings keep their stored matches; new tracks are matched as they
    # arrive, by the reconcile pass)
    added_ids = {r.id for r in added}
    due = [r.identity_key for r in rows_now if r.kind in ("recording", "edition_track")
           and (r.id in added_ids or r.satisfaction not in ("owned", "owned_quality_fail"))]  # fmt: skip
    matching.match_identities(db, due)
    collection.refreshed_at = utcnow()
    _finish(db, collection, [], "catalog")
    if added:
        from sonara.services.collections import events, history

        events.emit(db, "collection.requirement_discovered", collection, {"count": len(added),
                                                                           "requirement_ids": [r.id for r in added],
                                                                           "source": "catalog"})  # fmt: skip
        history.record(db, collection, "requirement_discovered", merge=True,
                       details={"count": len(added), "source": "catalog"})  # fmt: skip
    return {"added": len(added), "updated": updated, "kept": kept, "removed": removed,
            "provisional": int(not build.complete), "capped": int(build.capped)}  # fmt: skip


# --- the scan job ---------------------------------------------------------------------------------------------------


def _fetch_catalog(db: Session, collection: Collection, job: CollectionJob) -> int:
    """Fetch what the collection's catalog is missing, within the request budget: an artist's discography (when
    never fetched), release groups' editions, the chosen editions' tracklists. Returns the editions or groups
    fetched. Stops when the job is cancelled."""
    from sonara.services.collections import catalog

    budget = catalog.budget(db)
    fetched = 0
    definition = collection.definition or {}
    editions: list[ReleaseEdition] = []
    if collection.kind == "artist":
        artist = db.get(Artist, collection.artist_id) if collection.artist_id else None
        mbid = catalog.mb_uuid(definition.get("musicbrainz_artist_id"))
        artist_obj, groups = _artist_groups(db, collection)
        refs = catalog.artist_references(db, artist, mbid)
        never = not any(catalog._reference(db, p, "artist", x) and catalog._reference(db, p, "artist", x).fetched_at  # type: ignore[union-attr]
                        for p, x in refs)  # fmt: skip
        if never and refs:
            result = catalog.fetch_discography(db, artist=artist, musicbrainz_artist_id=mbid, budget=budget)
            fetched += result["groups"]
            _, groups = _artist_groups(db, collection)
            if not jobs.heartbeat(db, job):
                return fetched
        types = set(definition.get("release_types") or ["album"])
        for group in groups:
            if not _group_included(group, types):
                continue
            edition = _chosen_edition(
                db, group, include_unofficial=bool(definition.get("include_unofficial"))
            )
            if edition is None:
                if catalog.fetch_group(db, group, budget=budget):
                    fetched += 1
                    edition = _chosen_edition(
                        db, group, include_unofficial=bool(definition.get("include_unofficial"))
                    )
                if not jobs.heartbeat(db, job):
                    return fetched
            if edition is not None:
                editions.append(edition)
        del artist_obj
    elif collection.kind == "release":
        edition = db.get(ReleaseEdition, collection.edition_id) if collection.edition_id else None
        if edition is None and collection.album_id:
            album = db.get(Album, collection.album_id)
            edition = catalog.link_album(db, album) if album else None
        if edition is not None:
            editions.append(edition)
    elif collection.kind == "release_group" and collection.release_group_id:
        release_group = db.get(ReleaseGroup, collection.release_group_id)
        if release_group is not None:
            if not db.scalar(
                select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == release_group.id).limit(1)
            ):
                fetched += int(catalog.fetch_group(db, release_group, budget=budget))
            first = (db.get(ReleaseEdition, collection.edition_id) if collection.edition_id else None) or \
                catalog.default_edition(db, release_group)  # fmt: skip
            editions += [e for e in [first] if e]
            for raw in definition.get("edition_ids") or []:
                extra = db.get(ReleaseEdition, uuid.UUID(str(raw)))
                if extra is not None:
                    editions.append(extra)
    for edition in editions:
        if edition.catalog_state == "complete":
            continue
        if catalog.fetch_release(db, edition, budget=budget):
            fetched += 1
        if not jobs.heartbeat(db, job):
            return fetched
    return fetched


@jobs.handler("scan")
def run_scan(db: Session, job: CollectionJob) -> dict[str, Any]:
    """The ``scan`` job: a collection (fetch what the catalog lacks, rebuild, match, recompute), one album
    (``params.album_id``) or every album (``params.scope`` ``albums``)."""
    from sonara.services.collections import base

    if job.collection_id is None:
        if job.params.get("album_id"):
            return _scan_album(db, job, uuid.UUID(str(job.params["album_id"])))
        if job.params.get("scope") == "albums":
            return _scan_all_albums(db, job)
        return {"skipped": "nothing_to_scan"}
    collection = db.get(Collection, job.collection_id)
    if collection is None:
        return {"skipped": "gone"}
    fetched = 0
    if job.params.get("fetch", True) and base.settings(db).enabled and collection.state != "archived":
        fetched = _fetch_catalog(db, collection, job)
        db.refresh(job, ["state"])
        if job.state != "running":
            return {"catalog_fetched": fetched}
    jobs.set_progress(db, job, 0.5, catalog_fetched=fetched)
    counts = rebuild(db, collection)
    return {**counts, "catalog_fetched": fetched}


def _scan_album(db: Session, job: CollectionJob, album_id: uuid.UUID) -> dict[str, Any]:
    from sonara.services.collections import catalog, completeness

    album = db.get(Album, album_id)
    if album is None:
        return {"skipped": "gone"}
    edition = catalog.link_album(db, album)
    fetched = False
    if edition is not None and edition.catalog_state != "complete" and job.params.get("fetch", True):
        fetched = catalog.fetch_release(db, edition, budget=catalog.budget(db))
        edition = db.scalar(select(ReleaseEdition).where(ReleaseEdition.album_id == album.id))
    if edition is not None:
        completeness.mark_editions_dirty(db, [edition.id])
    completeness.refresh_edition_stats(db, limit=10)
    return {"edition_id": str(edition.id) if edition else None, "catalog_fetched": int(fetched),
            "catalog_state": edition.catalog_state if edition else None}  # fmt: skip


def _scan_all_albums(db: Session, job: CollectionJob) -> dict[str, Any]:
    from sonara.services.collections import completeness

    done = 0
    total = int(db.scalar(select(func.count()).select_from(Album)) or 0)
    for _ in range(10_000):
        n = completeness.refresh_edition_stats(db, limit=200)
        done += n
        jobs.set_progress(db, job, min(0.99, done / total) if total else 0.99, albums=done)
        if not jobs.heartbeat(db, job) or n == 0:
            break
    return {"albums": done}
